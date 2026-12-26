"""
Turn collected numbers into the friendly bits of a wrapped report: a persona, fun facts and
the "make next year even better" suggestions. Pure functions, no I/O, easy to test.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime

from .model import ItemRef, RepositoryYear, Usage, UserYear

MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August",
          "September", "October", "November", "December"]  # fmt: skip


@dataclass
class Hint:
    title: str
    text: str
    items: list[ItemRef] = field(default_factory=list)
    more: int = 0  # how many more than listed


def fmt(n: float) -> str:
    return f"{round(n):,}"


def word(n: int, one: str, many: str | None = None) -> str:
    """The singular or plural form for a count."""
    return one if n == 1 else (many or f"{one}s")


def plural(n: int, one: str, many: str | None = None) -> str:
    """'1 item', '3 items'."""
    return f"{fmt(n)} {word(n, one, many)}"


def months_elapsed(year: int, now: datetime | None = None) -> int:
    """Months of the year that have (at least partly) passed: 12 for a past year."""
    now = now or datetime.now(UTC)
    if now.year > year:
        return 12
    if now.year < year:
        return 0
    return now.month


@dataclass
class Spread:
    """How a monthly series is distributed, so the text describing it can match the data."""

    total: int
    active_months: int  # months with at least one
    peak: str | None  # the single busiest month; None on a tie or with no data
    peak_share: float  # share of the total in the busiest month, 0..1
    second_half_change: float | None  # % change of Jul-Dec over Jan-Jun (full years only)


def spread(counts: list[int], year: int, now: datetime | None = None) -> Spread:
    total = sum(counts)
    active = sum(1 for c in counts if c)
    top = max(counts) if counts else 0
    peak = MONTHS[counts.index(top)] if total and counts.count(top) == 1 else None
    change = None
    first, second = sum(counts[:6]), sum(counts[6:])
    if months_elapsed(year, now) == 12 and first > 0 and active >= 4:
        change = 100.0 * (second - first) / first
    return Spread(total, active, peak, top / total if total else 0.0, change)


def minutes_in_period(year: int, now: datetime | None = None) -> float:
    """Minutes of the year that have passed (all of it for a past year)."""
    now = now or datetime.now(UTC)
    start = datetime(year, 1, 1, tzinfo=UTC)
    end = min(datetime(year + 1, 1, 1, tzinfo=UTC), now)
    return max((end - start).total_seconds() / 60, 1.0)


def every(count: int, year: int, now: datetime | None = None) -> str | None:
    """'every 4 minutes' style pacing for a yearly count, or None when it is too rare."""
    if count <= 0:
        return None
    minutes = minutes_in_period(year, now) / count
    if minutes < 1:
        return f"{fmt(count / minutes_in_period(year, now))} every minute"
    if minutes < 90:
        return f"one every {fmt(minutes)} minutes"
    hours = minutes / 60
    if hours < 36:
        return f"one every {fmt(hours)} hours"
    days = hours / 24
    if days <= 31:
        return f"one every {fmt(days)} days"
    return None


def peak_month(counts: list[int]) -> str | None:
    """The single busiest month, or None when there is no clear winner (no data, a tie, or
    everything in one month, where "busiest" says nothing)."""
    if sum(1 for c in counts if c) < 2:
        return None
    top = max(counts)
    return MONTHS[counts.index(top)] if counts.count(top) == 1 else None


def human_day(day: str) -> str:
    try:
        d = datetime.strptime(day, "%Y-%m-%d")
    except ValueError:
        return day
    return f"{d.strftime('%A')} {d.day} {MONTHS[d.month - 1]}"


def steady(counts: list[int], year: int, now: datetime | None = None) -> bool:
    """True when a monthly series is spread out enough for an "on average, one every ..."
    line to be honest: no batch import or one-off spike behind the total."""
    s = spread(counts, year, now)
    elapsed = months_elapsed(year, now)
    return bool(s.total) and s.active_months >= max(3, (elapsed + 1) // 2) and s.peak_share < 0.35


def _and(parts: list[str]) -> str:
    return parts[0] if len(parts) == 1 else f"{', '.join(parts[:-1])} and {parts[-1]}"


def oldest_fact(ref: ItemRef | None, year: int, who: str) -> str | None:
    """'The oldest work ... dates from 1874' — only when it is genuinely old."""
    if not ref or not ref.count or ref.count > year - 25:
        return None
    return f"The oldest work {who} added in {year} dates from {ref.count}: {ref.title.rstrip('.')}."


def topic_fact(topics: list[tuple[str, int]], total: int, who: str) -> str | None:
    """Only when one subject really stands out: at least 3 items and a fifth of the total."""
    if not topics or total <= 0:
        return None
    label, n = topics[0]
    if n < 3 or n / total < 0.2 or (len(topics) > 1 and topics[1][1] == n):
        return None
    return f"{label} was {who} most frequent subject ({plural(n, 'item')})."


def user_persona(u: UserYear) -> tuple[str, str]:
    approvals = u.approvals or 0
    if approvals >= 20 and approvals >= u.deposited:
        return (
            "The Gatekeeper",
            f"You approved {plural(approvals, 'submission')}, keeping the quality bar high for "
            "everyone who deposits.",
        )
    if u.usage and u.usage.downloads >= 500:
        return (
            "The Crowd Pleaser",
            f"The files you deposited in {u.year} were downloaded {fmt(u.usage.downloads)} times "
            "that year.",
        )
    if u.deposited >= 50:
        return (
            "The Powerhouse",
            f"{plural(u.deposited, 'new item')}. The repository grew because of you.",
        )
    if u.deposited > 0 and u.openness_total == 0 and u.openness_scanned is None:
        return (
            "The Open Access Champion",
            "Every item you deposited has open files, for the world to read.",
        )
    if u.deposited > 0:
        return ("The Steady Contributor", "Item by item, you made the repository richer.")
    if u.drafts_total or u.tasks_total or u.in_review_total:
        return ("The Work in Progress", "Great things take time, and yours are on their way.")
    return ("The Quiet Force", "Your repository is ready whenever you are.")


def user_highlights(u: UserYear) -> list[str]:
    out: list[str] = []
    if u.depositor_rank and u.depositors_in_year >= 5:
        pct = max(1, round(100 * u.depositor_rank / u.depositors_in_year))
        if u.depositor_rank <= 3:
            out.append(
                f"You were the #{u.depositor_rank} depositor of {u.year}, out of "
                f"{fmt(u.depositors_in_year)}."
            )
        elif pct <= 25:
            out.append(f"You were in the top {pct}% of depositors in {u.year}.")
    if u.approvals:
        out.append(f"You approved {plural(u.approvals, 'submission')} in the review workflow.")
    pace = every(u.deposited, u.year)
    if pace and steady(u.monthly_deposited, u.year):
        out.append(f"{plural(u.deposited, 'deposit')}: on average {pace}.")
    for fact in (topic_fact(u.topics, u.deposited, "your"), oldest_fact(u.oldest, u.year, "you")):
        if fact:
            out.append(fact)
    return out


def user_hints(u: UserYear) -> list[Hint]:
    hints: list[Hint] = []
    if u.openness:
        total = u.openness_total or len(u.openness)
        more_text = (
            f" (embargoes were checked on your {fmt(u.openness_scanned)} most recent items "
            "with files)"
            if u.openness_scanned is not None
            else ""
        )
        hints.append(
            Hint(
                "Open up your content",
                f"{'This item has' if total == 1 else 'These items have'} no files attached, "
                f"or {'its' if total == 1 else 'their'} files are under embargo"
                f"{more_text}. Any opportunity to make the content of these items more openly "
                "available? Open files are read, downloaded and cited far more often.",
                u.openness,
                max(0, total - len(u.openness)),
            )
        )
    if u.drafts_total:
        hints.append(
            Hint(
                "Finish your drafts",
                f"You have {plural(u.drafts_total, 'submission')} still in your workspace. "
                + (
                    "A few minutes and it is on its way."
                    if u.drafts_total == 1
                    else "A few minutes each and they are on their way."
                ),
                u.drafts,
                max(0, u.drafts_total - len(u.drafts)),
            )
        )
    if u.tasks_total:
        hints.append(
            Hint(
                "Review tasks waiting for you",
                f"{fmt(u.tasks_total)} workflow task{'s are' if u.tasks_total != 1 else ' is'} "
                "waiting in your pool or claimed by you. Somebody will be glad to see their "
                "work go live.",
                u.tasks,
                max(0, u.tasks_total - len(u.tasks)),
            )
        )
    if u.in_review_total:
        hints.append(
            Hint(
                "Already on its way",
                f"{fmt(u.in_review_total)} of your submissions "
                f"{'are' if u.in_review_total != 1 else 'is'} with the reviewers right now.",
                u.in_review_now,
                max(0, u.in_review_total - len(u.in_review_now)),
            )
        )
    return hints


def growth_pct(r: RepositoryYear) -> float | None:
    before = r.items_live - r.new_items
    if before <= 0 or r.new_items <= 0:
        return None
    return 100.0 * r.new_items / before


def full_text_share(r: RepositoryYear) -> float | None:
    if r.new_items <= 0:
        return None
    return 100.0 * (r.new_items - r.new_without_files) / r.new_items


def repo_persona(r: RepositoryYear) -> tuple[str, str]:
    growth = growth_pct(r)
    share = full_text_share(r)
    if growth is not None and growth >= 10:
        return ("The Growth Engine", f"The collection grew by {growth:.0f}% in a single year.")
    if r.new_items >= 20 and share is not None and share >= 90:
        return (
            "The Open Library",
            f"{share:.0f}% of this year's new items came with their files.",
        )
    if r.approvals >= 100:
        return (
            "The Quality Keeper",
            f"{plural(r.approvals, 'submission')} passed through careful review.",
        )
    if r.collections_grown >= 10:
        return (
            "The Busy Hub",
            f"{fmt(r.collections_grown)} collections welcomed new items this year.",
        )
    return ("The Trusted Archive", "Steady, safe and open: everything a repository should be.")


def repo_highlights(r: RepositoryYear) -> list[str]:
    out: list[str] = []
    pace = every(r.new_items, r.year)
    if pace and steady(r.monthly_new, r.year):
        out.append(f"{plural(r.new_items, 'new item')}: on average {pace}.")
    s = spread(r.monthly_new, r.year)
    if s.peak and s.peak_share >= 0.5 and s.active_months > 1:
        out.append(f"{s.peak} alone brought {s.peak_share * 100:.0f}% of the year's new items.")
    elif s.peak and s.active_months > 1:
        out.append(f"{s.peak} was the busiest month for new deposits.")
    if r.approvals:
        out.append(
            f"{plural(r.approvals, 'submission')} {'was' if r.approvals == 1 else 'were'} "
            f"approved by {plural(r.approvers, 'reviewer')}."
        )
    for fact in (
        topic_fact(r.topics, r.new_items, "the year's"),
        oldest_fact(r.oldest, r.year, "the repository"),
    ):
        if fact:
            out.append(fact)
    return out


def repo_hints(r: RepositoryYear) -> list[Hint]:
    hints: list[Hint] = []
    if r.new_items and r.new_without_files:
        pct = 100 * r.new_without_files / r.new_items
        hints.append(
            Hint(
                "Get the full text in",
                f"{fmt(r.new_without_files)} of this year's {plural(r.new_items, 'new item')} "
                f"({pct:.0f}%) {'has' if r.new_without_files == 1 else 'have'} no files. Asking "
                "depositors for the accepted manuscript is often all it takes.",
            )
        )
    if r.new_embargoed:
        sample = (
            f" (among the {fmt(r.embargo_checked)} most recent with files)"
            if r.embargo_checked
            else ""
        )
        hints.append(
            Hint(
                "Plan the embargo lifts",
                f"{plural(r.new_embargoed, 'new item')} "
                f"{'is' if r.new_embargoed == 1 else 'are'} under embargo{sample}. Check that "
                "the embargo periods match what publishers actually require.",
            )
        )
    if r.drafts_stale:
        hints.append(
            Hint(
                "Tidy up old drafts",
                f"{fmt(r.drafts_stale)} of {plural(r.drafts_total, 'workspace draft')} "
                f"{'has' if r.drafts_stale == 1 else 'have'} not been touched for more than six "
                "months. A friendly reminder to their owners can bring them home.",
            )
        )
    if r.review_backlog:
        hints.append(
            Hint(
                "Clear the review queue",
                f"{plural(r.review_backlog, 'submission')} "
                f"{'is' if r.review_backlog == 1 else 'are'} waiting in the review workflow. "
                f"Starting {r.year + 1} with an empty queue is a great feeling.",
            )
        )
    return hints


# --- Sentences that describe the shape of the data -------------------------------------
# Every sentence below is picked from what the numbers actually show: no "grew month by
# month" over a year without growth, or with everything in a single month.


def _only_month(counts: list[int]) -> str:
    return MONTHS[next(i for i, c in enumerate(counts) if c)]


def deposits_story(counts: list[int], year: int, now: datetime | None = None) -> str | None:
    s = spread(counts, year, now)
    if not s.total:
        return None
    if s.total == 1:
        return f"One new item arrived in {year}, in {_only_month(counts)}."
    if s.active_months == 1:
        return f"All {fmt(s.total)} new items arrived in {_only_month(counts)}."
    if s.peak and s.peak_share >= 0.5:
        return (
            f"{s.peak} alone brought {s.peak_share * 100:.0f}% of the year's "
            f"{fmt(s.total)} new items."
        )
    text = f"New items arrived in {s.active_months} of {months_elapsed(year, now)} months"
    if s.peak:
        text += f", with {s.peak} the busiest"
    if s.second_half_change is not None and s.second_half_change >= 10:
        text += f", and the second half of the year was {s.second_half_change:.0f}% busier"
    return text + "."


def growth_lead(r: RepositoryYear, now: datetime | None = None) -> str:
    story = deposits_story(r.monthly_new, r.year, now)
    return story or f"No new items were deposited in {r.year}."


def repo_lead(r: RepositoryYear) -> str:
    growth = growth_pct(r)
    if (growth is not None and growth >= 10) or r.new_items >= 1000:
        return f"What a year for {r.name}. Here is how it went."
    return f"Here is how {r.year} went for {r.name}."


def user_lead(u: UserYear, repo_name: str) -> str:
    first = u.name.split(" ")[0] if u.name else "there"
    if u.deposited or u.approvals:
        return f"Hi {first}! Here is what you made happen in {repo_name} in {u.year}."
    return f"Hi {first}! Here is your {u.year} in {repo_name}."


NUMBER_WORDS = ["No", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine"]


def hints_lead(count: int, next_year: int) -> str:
    if count == 1:
        return f"One thing worth picking up as {next_year} starts."
    number = NUMBER_WORDS[count] if count < len(NUMBER_WORDS) else f"{count:,}"
    return f"{number} things worth picking up as {next_year} starts."


def user_all_good(u: UserYear) -> str:
    parts = ["no drafts", "no open review tasks"]
    if u.items_all_time:
        if u.openness_scanned is None:
            parts.append("every item you deposited has open files")
        else:
            parts.append(
                "every item you deposited has files, and none of your "
                f"{fmt(u.openness_scanned)} most recent ones is under embargo"
            )
    text = f"Nothing left on your to-do list: {_and(parts)}."
    if u.items_all_time:
        text += " That is rare, and impressive."
    return text


def repo_all_good(r: RepositoryYear) -> str:
    parts = ["no stale drafts", "no review backlog"]
    if r.new_items:
        parts.append(f"every one of this year's {plural(r.new_items, 'new item')} has files")
        if r.scanned >= r.new_items:
            parts.append("none of them is under embargo")
    return f"No loose ends: {_and(parts)}. Your repository is in great shape for {r.year + 1}."


def thanks_text(name: str, year: int, *, items: bool, reviews: bool) -> str:
    present = (("deposit", items), ("review", reviews))
    nouns = [noun for noun, shown in present if shown]
    if not nouns:
        return f"Thank you for being part of {name} in {year}. Here's to an even better {year + 1}."
    return (
        f"Behind every {_and(nouns)} in this report is somebody's work, shared with the world. "
        f"Here's to an even better {year + 1}."
    )


# --- Usage (only with Atmire's Content and Usage Analysis module) ----------------------


def usage_story(usage: Usage, year: int, now: datetime | None = None) -> str | None:
    """One sentence on the shape of the year's views and downloads, true to the data."""
    combined = [v + d for v, d in zip(usage.monthly_views, usage.monthly_downloads, strict=False)]
    s = spread(combined, year, now)
    if not s.total:
        return None
    if s.active_months == 1:
        return f"All recorded views and downloads fall in {_only_month(combined)}."
    if s.peak and s.peak_share >= 0.5:
        return (
            f"Usage spiked in {s.peak}, which brought {s.peak_share * 100:.0f}% of the year's "
            "views and downloads."
        )
    lead = next(i for i, c in enumerate(combined) if c)
    if lead:
        # Nothing before this month: the items may be newer, or recording started then. A
        # first-half/second-half comparison would only measure that gap.
        busiest = f", with {s.peak} the busiest month" if s.peak and s.peak != MONTHS[lead] else ""
        return f"Views and downloads were recorded from {MONTHS[lead]} onwards{busiest}."
    if s.second_half_change is not None and s.second_half_change >= 10:
        return (
            "Readers kept coming: the second half of the year saw "
            f"{s.second_half_change:.0f}% more views and downloads than the first."
        )
    if s.peak:
        return f"Views and downloads peaked in {s.peak}."
    return None


def usage_drop(usage: Usage, year: int, now: datetime | None = None) -> str | None:
    """
    A sentence for a sudden, lasting drop in views and downloads (a month below half of the
    three before it, and every later complete month too), or None. After a major DSpace
    upgrade, better bot filtering often causes exactly this.
    """
    combined = [v + d for v, d in zip(usage.monthly_views, usage.monthly_downloads, strict=False)]
    elapsed = months_elapsed(year, now)
    complete = combined[: elapsed if elapsed == 12 else max(elapsed - 1, 0)]
    for m in range(3, len(complete) - 1):
        base = sum(complete[m - 3 : m]) / 3
        if base > 0 and all(c < base / 2 for c in complete[m:]):
            return (
                f"Usage dropped sharply from {MONTHS[m]}. If this coincides with the go-live of "
                "a major DSpace upgrade, improved bot filtering is likely at least part of the "
                "cause. If you have concerns about the integrity of your usage statistics, "
                "please file a ticket with Atmire support."
            )
    return None


def competition_ranks(refs: list[ItemRef]) -> list[int]:
    """1, 2, 2, 4 style ranks by count: equal counts share a rank."""
    return [1 + sum(1 for o in refs if o.count > r.count) for r in refs]


def usage_facts(usage: Usage, year: int, now: datetime | None = None) -> list[str]:
    facts: list[str] = []
    pace = every(usage.downloads, year, now)
    starts_late = not usage.monthly_downloads[0] and not usage.monthly_views[0]
    # A late start would spread the count over months without data: no pace then.
    if pace and not starts_late and steady(usage.monthly_downloads, year, now):
        facts.append(f"{plural(usage.downloads, 'download')}: on average {pace}.")
    return facts


def tied(refs: list[ItemRef]) -> bool:
    """A "most viewed" claim is only true when nothing else has the same count."""
    return len(refs) > 1 and refs[0].count == refs[1].count


def usage_hook(
    status: str | None, detail: str | None, year: int, *, personal: bool
) -> tuple[str, str]:
    """
    (title, text) for the page shown when there is no usage data: a clear pointer to what
    the report would have shown with Atmire's Content and Usage Analysis module.
    """
    your = "your new" if personal else "the repository's"  # a person: the year's deposits
    if status in (None, "not_installed"):
        return (
            "This report could have been much richer",
            f"With Atmire's Content and Usage Analysis module, this page would show how "
            f"{your} items were read in {year}: views and downloads month by month, the "
            "greatest hits, and the countries the readers came from. Ask Atmire about adding "
            "it, and next year's Wrapped tells the full story.",
        )
    if status == "not_enabled":
        return (
            "This report could have been much richer",
            "The Atmire Usage Analysis bundle is not enabled for this repository. With the "
            f"bundle, this page would show how {your} items were read in {year}: views and "
            "downloads month by month, the most viewed items, and the countries the readers "
            "came from. Contact Atmire to learn more about the Usage Analysis bundle.",
        )
    if status == "available" and personal:  # quite normal for items added late in the year
        return (
            "No views or downloads recorded yet",
            f"Atmire's Content and Usage Analysis module holds no views or downloads in {year} "
            "of the items you deposited that year.",
        )
    if status == "available":  # reachable, but nothing recorded for the year
        return (
            "Usage figures did not come through",
            f"No views or downloads were found for this repository in {year}. Atmire support "
            "can check that usage is being recorded, so next year's Wrapped tells the full "
            "story.",
        )
    reason = f" ({detail})" if detail else ""
    return (
        "Usage figures did not come through",
        f"The Atmire Usage Analysis figures could not be retrieved{reason}. Atmire support can "
        "help get them flowing, so next year's Wrapped tells the full story.",
    )
