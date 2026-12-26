"""Tests for examples/repository_wrapped: pacing, REST collection, insights, rendering."""

from __future__ import annotations

import json
import re
import sys
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from pathlib import Path
from typing import Any
from unittest import mock
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

_EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
if str(_EXAMPLES) not in sys.path:
    sys.path.insert(0, str(_EXAMPLES))

from repository_wrapped import cua as cua_mod
from repository_wrapped import polite
from repository_wrapped.answers import SavedAnswers, find_expired, remove_expired
from repository_wrapped.collect import (
    Collector,
    ScanNotConfirmedError,
    YearScan,
    accessioned_in,
    eperson_name,
    explain,
    is_timeout,
    parse_item,
)
from repository_wrapped.insights import (
    deposits_story,
    every,
    hints_lead,
    oldest_fact,
    peak_month,
    repo_hints,
    repo_persona,
    steady,
    thanks_text,
    tied,
    topic_fact,
    usage_drop,
    usage_hook,
    usage_story,
    user_hints,
    user_persona,
)
from repository_wrapped.main import default_year, read_emails, slug
from repository_wrapped.model import ItemRef, RepositoryYear, Usage, UserYear
from repository_wrapped.polite import PoliteThrottle, parse_retry_after
from repository_wrapped.render import link, render_repository, render_user, shorten

from dspace_client.exceptions import DSpaceAPIError

U1 = "11111111-1111-1111-1111-111111111111"
U2 = "22222222-2222-2222-2222-222222222222"

# Provenance lines exactly as DSpace 7.6 and 9.4 write them (XmlWorkflowServiceImpl and
# xmlworkflow Action.addApprovedProvenance).
SUBMITTED = (
    "Submitted by Jane Doe (jane@x.org) on 2026-03-01T10:00:00Z workflow start=Step: "
    "reviewstep - action:claimaction\nNo. of bitstreams: 1"
)
APPROVED = (
    "Step: reviewstep - action:reviewaction Approved for entry into archive by Bob Reviewer "
    "(Bob@X.org) on 2026-03-02T09:00:00Z (GMT) "
)
APPROVED_LAST_YEAR = APPROVED.replace("2026-03-02", "2025-12-30").replace("Bob", "Old")


def _item(uuid=U1, *, provenance=(), accessioned="2026-03-02T09:00:01Z", issued="1874", **emb):
    md = {
        "dc.date.accessioned": [{"value": accessioned}],
        "dc.date.issued": [{"value": issued}],
        "dc.description.provenance": [{"value": p} for p in provenance],
    }
    return {"uuid": uuid, "name": f"Item {uuid[:4]}", "metadata": md, "_embedded": emb}


# ---------------------------------------------------------------- pacing


def test_parse_retry_after_seconds_and_date():
    assert parse_retry_after("7") == 7.0
    assert parse_retry_after(" 0 ") == 0.0
    assert parse_retry_after(None) is None
    assert parse_retry_after("soon") is None
    when = datetime(2026, 12, 22, 12, 0, 30, tzinfo=UTC)
    now = datetime(2026, 12, 22, 12, 0, 0, tzinfo=UTC).timestamp()
    assert parse_retry_after(format_datetime(when, usegmt=True), now=now) == pytest.approx(30)


@pytest.mark.asyncio
async def test_throttle_honours_retry_after_and_slows_down(monkeypatch):
    waits: list[float] = []

    async def fake_sleep(seconds):
        waits.append(seconds)

    monkeypatch.setattr(polite.asyncio, "sleep", fake_sleep)
    monkeypatch.delenv("DSPACE_THROTTLE_MIN_DELAY", raising=False)
    monkeypatch.delenv("DSPACE_THROTTLE_MAX_DELAY", raising=False)
    throttle = PoliteThrottle(initial_delay=0.01, min_delay=0.01, max_delay=5.0)
    responses = iter([httpx.Response(429, headers={"Retry-After": "9999"}), httpx.Response(200)])
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _request: next(responses))
    ) as client:
        throttle.install(client)
        assert (await client.get("https://repo.example/server/api")).status_code == 429
        assert (await client.get("https://repo.example/server/api")).status_code == 200
    assert polite.RETRY_AFTER_CAP in waits  # capped, not 9999 s
    assert throttle.current_delay == pytest.approx(4.0)  # doubled at once, from the 2 s floor
    assert throttle.stats.requests == 2
    assert throttle.stats.load_signals == 1


# ---------------------------------------------------------------- parsing


def test_accessioned_in_is_end_exclusive():
    assert accessioned_in(2026) == (
        "dc.date.accessioned_dt:[2026-01-01T00:00:00Z TO 2027-01-01T00:00:00Z}"
    )


def test_parse_item_reads_provenance_dates_and_embeds():
    obj = _item(
        provenance=[SUBMITTED, APPROVED, APPROVED_LAST_YEAR],
        owningCollection={"uuid": U2, "name": "Theses"},
        accessStatus={"status": "embargo", "embargoDate": "2027-05-01"},
    )
    item = parse_item(obj, 2026)
    assert item.submitter == "jane@x.org"
    assert item.approvers == {"bob@x.org"}  # lower-cased; last year's approval ignored
    assert item.month == 2
    assert item.issued == 1874
    assert item.collection == (U2, "Theses")
    assert (item.access, item.embargo_date) == ("embargo", "2027-05-01")


def test_parse_item_without_provenance_or_embeds():
    item = parse_item({"uuid": U1, "name": "Bare", "metadata": {}}, 2026)
    assert item.submitter is None and not item.approvers
    assert item.month is None and item.collection is None and item.access is None


def test_hidden_submitter_is_not_counted():
    hidden = "Submitted by unknown (probably automated or submitter hidden) on 2026-03-01T10:00Z"
    assert parse_item(_item(provenance=[hidden]), 2026).submitter is None


def test_year_scan_counts_people():
    a = parse_item(_item(U1, provenance=[SUBMITTED, APPROVED]), 2026)
    b = parse_item(_item(U2, provenance=[SUBMITTED]), 2026)
    scan = YearScan([a, b], total=3)
    assert scan.capped
    assert scan.submitters() == {"jane@x.org": 2}
    assert scan.approvals() == {"bob@x.org": 1}


def test_eperson_name_prefers_metadata():
    ep = {
        "name": "jane@example.org",
        "metadata": {
            "eperson.firstname": [{"value": "Jane"}],
            "eperson.lastname": [{"value": "Doe"}],
        },
    }
    assert eperson_name(ep) == "Jane Doe"
    assert eperson_name({"email": "x@y.z"}) == "x@y.z"


# ---------------------------------------------------------------- REST collection


def _search_json(objects, total=None):
    return {
        "_embedded": {
            "searchResult": {
                "_embedded": {"objects": [{"_embedded": {"indexableObject": o}} for o in objects]},
                "page": {"totalElements": len(objects) if total is None else total},
            }
        }
    }


def _collector(request):
    client = MagicMock()
    client._request = AsyncMock(side_effect=request)
    return Collector(client, year=2026, ui_url="https://ui/", console=MagicMock()), client


@pytest.mark.asyncio
async def test_search_sends_discovery_params_and_parses_results():
    collector, client = _collector([httpx.Response(200, json=_search_json([_item()], total=42))])
    found = await collector.search(
        "submitter_authority:x", size=5, embed=("owningCollection", "accessStatus")
    )
    assert found is not None
    objects, total = found
    assert (len(objects), total) == (1, 42)
    endpoint = client._request.call_args.args[1]
    params = client._request.call_args.kwargs["params"]
    assert endpoint == "discover/search/objects"
    assert params["query"] == "(submitter_authority:x) AND NOT entityType_keyword:Person"
    assert params["dsoType"] == "ITEM"
    assert params["embed"] == ["owningCollection", "accessStatus"]
    assert params["sort"] == "dc.date.accessioned,DESC"


@pytest.mark.asyncio
async def test_search_returns_none_when_configuration_is_missing():
    collector, _ = _collector(DSpaceAPIError("unknown configuration", status_code=400))
    assert await collector.search("*:*", configuration="supervision") is None


@pytest.mark.asyncio
async def test_read_items_pages_until_total():
    page1 = [_item(f"{i:04d}" + U1[4:]) for i in range(100)]
    page2 = [_item(U2)]
    collector, client = _collector(
        [
            httpx.Response(200, json=_search_json(page1, total=101)),
            httpx.Response(200, json=_search_json(page2, total=101)),
        ]
    )
    items, total = await collector.read_items("q", cap=1000)
    assert (len(items), total) == (101, 101)
    assert [c.kwargs["params"]["page"] for c in client._request.call_args_list] == [0, 1]


@pytest.mark.asyncio
async def test_openness_lists_items_without_files_and_embargoes():
    no_files = {"uuid": U1, "name": "No files", "metadata": {}}
    embargoed = _item(U2, accessStatus={"status": "embargo", "embargoDate": "2027-05-01"})
    open_item = _item("33" + U2[2:], accessStatus={"status": "open.access"})
    collector, client = _collector(
        [
            httpx.Response(200, json=_search_json([no_files], total=1)),
            httpx.Response(200, json=_search_json([], total=0)),  # no access_status in index (7)
            httpx.Response(200, json=_search_json([embargoed, open_item], total=2)),
        ]
    )
    refs, total, checked = await collector.openness(U1)
    assert [r.note for r in refs] == ["no files attached", "embargoed until 2027-05-01"]
    assert total == 2
    assert checked is None  # every item with files was checked
    assert client._request.call_args_list[2].kwargs["params"]["embed"] == ["accessStatus"]


@pytest.mark.asyncio
async def test_openness_uses_the_access_status_index_on_dspace_8_and_later():
    no_files = {"uuid": U1, "name": "No files", "metadata": {}}
    embargoed = _item(U2, accessStatus={"status": "embargo", "embargoDate": "2027-05-01"})
    collector, client = _collector(
        [
            httpx.Response(200, json=_search_json([no_files], total=1)),
            httpx.Response(200, json=_search_json([no_files], total=900)),  # field is indexed
            httpx.Response(200, json=_search_json([embargoed], total=7)),
        ]
    )
    refs, total, checked = await collector.openness(U1)
    assert [r.note for r in refs] == ["no files attached", "embargoed until 2027-05-01"]
    assert total == 1 + 7 and checked is None
    assert (
        "access_status_keyword:embargo"
        in client._request.call_args_list[2].kwargs["params"]["query"]
    )


@pytest.mark.asyncio
async def test_read_items_shrinks_pages_on_timeout_and_keeps_the_offset():
    first = [_item(f"{i:08d}" + U1[8:]) for i in range(100)]
    rest = [_item(f"{i:08d}" + U2[8:]) for i in range(50)]
    timeout = DSpaceAPIError("Request failed: GET x: ReadTimeout")
    timeout.__cause__ = httpx.ReadTimeout("")
    collector, client = _collector(
        [
            httpx.Response(200, json=_search_json(first, total=150)),
            timeout,
            httpx.Response(200, json=_search_json(rest, total=150)),
        ]
    )
    items, total = await collector.read_items("q", cap=1000)
    assert (len(items), total) == (150, 150)
    pages = [
        (c.kwargs["params"]["page"], c.kwargs["params"]["size"])
        for c in client._request.call_args_list
    ]
    assert pages == [(0, 100), (1, 100), (2, 50)]  # offset 100 = page 2 of 50


@pytest.mark.asyncio
async def test_read_items_gives_up_with_the_real_error_when_not_a_timeout():
    collector, _ = _collector(DSpaceAPIError("boom", status_code=500))
    with pytest.raises(DSpaceAPIError):
        await collector.read_items("q", cap=10)


def test_explain_never_returns_an_empty_reason():
    exc = DSpaceAPIError("Request failed: GET x: ReadTimeout")
    exc.__cause__ = httpx.ReadTimeout("")
    assert explain(exc) == "ReadTimeout"
    assert is_timeout(exc)
    assert explain(DSpaceAPIError("x", status_code=504)) == "HTTP 504"


@pytest.mark.asyncio
async def test_user_report_skips_the_year_read_on_a_large_year():
    collector, client = _collector([httpx.Response(200, json=_search_json([], total=7106))])
    assert await collector.user_scan() is None
    assert client._request.await_count == 1  # only the count, no 72 pages
    assert "depositor ranking are left out" in collector.scan_notes()[0]


@pytest.mark.asyncio
async def test_rest_page_treats_forbidden_as_empty():
    collector, _ = _collector(DSpaceAPIError("no", status_code=403))
    assert await collector.rest_page("x", "y", {}, "m", 5) == ([], 0)


# ---------------------------------------------------------------- insights


def _user(**kw):
    return UserYear(email="j@x.org", name="Jane Doe", uuid=U1, year=2026, **kw)


def test_every_paces_a_full_past_year():
    assert every(525_600 // 4, 2025, now=datetime(2026, 6, 1, tzinfo=UTC)) == "one every 4 minutes"
    assert every(0, 2025) is None
    assert every(3, 2025, now=datetime(2026, 6, 1, tzinfo=UTC)) is None  # too rare to be fun


def test_personas():
    assert user_persona(_user(approvals=40, deposited=3))[0] == "The Gatekeeper"
    assert user_persona(_user(deposited=80))[0] == "The Powerhouse"
    assert user_persona(_user(deposited=2, openness_total=0))[0] == "The Open Access Champion"
    # only a sample was checked for embargoes: no "every item is open" claim
    sampled = _user(deposited=2, openness_total=0, openness_scanned=500)
    assert user_persona(sampled)[0] == "The Steady Contributor"
    assert user_persona(_user())[0] == "The Quiet Force"
    grown = RepositoryYear(name="R", url="u", year=2026, new_items=200, items_live=1000)
    assert repo_persona(grown)[0] == "The Growth Engine"


def test_user_hints_ask_to_open_up_content():
    refs = [ItemRef(uuid=U1, title="Closed", note="no files attached")]
    hints = user_hints(_user(openness=refs, openness_total=14, drafts_total=2, tasks_total=1))
    assert [h.title for h in hints] == [
        "Open up your content",
        "Finish your drafts",
        "Review tasks waiting for you",
    ]
    assert "more openly available" in hints[0].text
    assert hints[0].more == 13


def test_repo_hints_mention_partial_scan():
    r = RepositoryYear(
        name="R", url="u", year=2026, new_items=100, new_embargoed=2, embargo_checked=50
    )
    assert "among the 50 most recent with files" in repo_hints(r)[0].text


def test_oldest_and_topic_facts_only_when_they_mean_something():
    old = ItemRef(U1, "Principia", count=1687)
    assert (
        oldest_fact(old, 2026, "you")
        == "The oldest work you added in 2026 dates from 1687: Principia."
    )
    assert oldest_fact(ItemRef(U1, "Recent", count=2019), 2026, "you") is None
    assert topic_fact([("Physics", 30), ("Maths", 5)], 50, "your") is not None
    assert topic_fact([("Physics", 2)], 3, "your") is None  # too few items
    assert topic_fact([("Physics", 9), ("Maths", 9)], 20, "your") is None  # tie
    assert topic_fact([("Physics", 5)], 100, "your") is None  # does not stand out


# ---------------------------------------------------------------- rendering


def test_render_user_escapes_titles_and_shows_hints():
    u = _user(deposited=3)
    u.collections = [ItemRef(uuid=U1, title="<script>x</script>", count=3)]
    u.collections_total = 1
    u.monthly_deposited = [0, 3] + [0] * 10
    u.openness = [ItemRef(uuid=U2, title="Closed item", note="no files attached")]
    html = render_user(u, repo_name="Repo", notes=[])
    assert "<script>x</script>" not in html
    assert "&lt;script&gt;" in html
    assert "Make 2027 even better" in html
    assert "Closed item" in html
    assert "This report could have been much richer" in html  # no CUA: the hook page
    assert "Content and Usage Analysis" in html


def test_render_repository_lists_top_users():
    r = RepositoryYear(name="Repo", url="https://ui", year=2026, new_items=5, items_live=50)
    r.top_users = [_user(deposited=5, approvals=2)]
    html = render_repository(r, notes=["a note"])
    assert "Hall of fame" in html
    assert "Jane Doe" in html
    assert "a note" in html
    assert "deposited and approved the most" in html


# ---------------------------------------------------------------- cli helpers


def test_read_emails_skips_comments_blanks_and_duplicates(tmp_path):
    p = tmp_path / "people.txt"
    p.write_text("# staff\njane@x.org\n\nJANE@x.org\nbob@x.org  # reviewer\n", encoding="utf-8")
    assert read_emails(p) == ["jane@x.org", "bob@x.org"]


def test_default_year_and_slug():
    assert default_year(datetime(2027, 1, 10, tzinfo=UTC)) == 2026
    assert default_year(datetime(2026, 12, 22, tzinfo=UTC)) == 2026
    assert slug("Jane.Doe@Example.org") == "jane-doe-example-org"


FULL_YEAR = datetime(2027, 3, 1, tzinfo=UTC)


def test_deposits_story_matches_the_shape_of_the_data():
    assert deposits_story([0] * 12, 2026, FULL_YEAR) is None
    assert deposits_story([0, 0, 0, 1] + [0] * 8, 2026, FULL_YEAR) == (
        "One new item arrived in 2026, in April."
    )
    assert (
        deposits_story([0, 0, 40] + [0] * 9, 2026, FULL_YEAR)
        == "All 40 new items arrived in March."
    )
    lumpy = [2, 2, 90, 2, 2, 2, 0, 0, 0, 0, 0, 0]
    assert deposits_story(lumpy, 2026, FULL_YEAR).startswith("March alone brought 90%")
    rising = [5, 5, 5, 5, 5, 5, 9, 9, 9, 9, 9, 10]
    text = deposits_story(rising, 2026, FULL_YEAR)
    assert "12 of 12 months" in text and "December the busiest" in text
    assert "second half of the year was 83% busier" in text
    flat = [5] * 12  # no single busiest month and no growth: claim neither
    assert deposits_story(flat, 2026, FULL_YEAR) == "New items arrived in 12 of 12 months."


def test_peak_month_needs_a_clear_winner():
    assert peak_month([0] * 12) is None
    assert peak_month([0, 7] + [0] * 10) is None  # one month only: "busiest" says nothing
    assert peak_month([3, 3] + [0] * 10) is None  # tie
    assert peak_month([3, 4] + [0] * 10) == "February"


def test_leads_and_thanks_follow_the_data():
    assert hints_lead(1, 2027).startswith("One thing")
    assert hints_lead(3, 2027) == "Three things worth picking up as 2027 starts."
    assert hints_lead(12, 2027).startswith("12 things")
    assert "review" not in thanks_text("Repo", 2026, items=True, reviews=False)
    assert thanks_text("Repo", 2026, items=False, reviews=False).startswith(
        "Thank you for being part of Repo"
    )


def test_no_average_pace_over_a_batch_import():
    batch = [0] * 9 + [5000, 0, 0]
    assert not steady(batch, 2026, FULL_YEAR)
    assert steady([400] * 12, 2026, FULL_YEAR)


# --- Atmire CUA usage -------------------------------------------------------------------


def _table(rows: dict[str, tuple[str, dict[str, int]]]) -> MagicMock:
    """A CUA usagestatisticstable response: rowHeaders + statisticsRows[id].columnValues."""
    body = {
        "rowHeaders": [{"headerId": rid, "headerName": name} for rid, (name, _) in rows.items()],
        "statisticsRows": {rid: {"columnValues": cols} for rid, (_, cols) in rows.items()},
    }
    response = MagicMock()
    response.content = b"x"
    response.json.return_value = body
    return response


def _cua(request: AsyncMock) -> cua_mod.Cua:
    async def describe(uuid: str, count: int) -> ItemRef:
        return ItemRef(uuid, f"item of {uuid}", None, count=count, note="paper.pdf")

    return cua_mod.Cua(
        request, year=2026, item_url=lambda u: f"https://r/items/{u}", describe_file=describe
    )


def test_month_index_only_counts_the_report_year() -> None:
    assert cua_mod.month_index("2026-03", 2026) == 2
    assert cua_mod.month_index("2025-12", 2026) is None
    assert cua_mod.month_index("any", 2026) is None


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (None, cua_mod.AVAILABLE),
        (404, cua_mod.NOT_INSTALLED),
        (403, cua_mod.NO_ACCESS),
        (500, cua_mod.ERROR),
    ],
)
async def test_probe_tells_installed_missing_and_forbidden_apart(
    status: int | None, expected: str
) -> None:
    request = AsyncMock()
    if status:
        request.side_effect = DSpaceAPIError("x", status_code=status)
    c = _cua(request)
    assert await c.probe() == expected
    assert request.await_args.args[0] == cua_mod.CONFIG


def _public(reports: Any) -> AsyncMock:
    """The anonymous answers: the Site, then its standalone reports (or an error)."""
    site = MagicMock()
    href = "https://r/server/api/core/sites/s1"
    site.json.return_value = {"_embedded": {"sites": [{"_links": {"self": {"href": href}}}]}}
    if isinstance(reports, Exception):
        return AsyncMock(side_effect=[site, reports])
    answer = MagicMock()
    answer.json.return_value = reports
    return AsyncMock(side_effect=[site, answer])


@pytest.mark.parametrize(
    ("reports", "config_error", "expected", "bundle"),
    [
        ({"page": {"totalElements": 6}}, None, cua_mod.AVAILABLE, True),
        ({"page": {"totalElements": 0}}, None, cua_mod.NOT_ENABLED, False),
        ({"page": {"totalElements": 0}}, 403, cua_mod.NOT_ENABLED, False),
        ({"page": {"totalElements": 6}}, 403, cua_mod.NO_ACCESS, True),
        # No clear answer: never claim that the bundle is missing.
        ({}, None, cua_mod.AVAILABLE, None),
        (DSpaceAPIError("x", status_code=404), None, cua_mod.AVAILABLE, None),
        (DSpaceAPIError("x", status_code=503), None, cua_mod.AVAILABLE, None),
    ],
)
async def test_probe_tells_whether_the_bundle_is_enabled(
    reports: Any, config_error: int | None, expected: str, bundle: bool | None
) -> None:
    request = AsyncMock()
    if config_error:
        request.side_effect = DSpaceAPIError("x", status_code=config_error)
    c = _cua(request)
    c._public_request = _public(reports)
    assert await c.probe() == expected
    assert c.bundle is bundle
    params = c._public_request.await_args.args[1]
    assert params["uri"] == "https://r/server/api/core/sites/s1"
    assert params["position"] == "standAloneSite"


async def test_bundle_check_is_anonymous_paced_and_saved(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"page": {"totalElements": 0}})

    real = httpx.AsyncClient
    monkeypatch.setattr(
        httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(answer), **kw)
    )
    client = MagicMock(base_url="https://r", timeout=5)
    client._http.headers = {"User-Agent": "wrapped-test", "Authorization": "Bearer secret"}
    pace = MagicMock()
    collector = Collector(client, year=2026, ui_url="https://r", console=MagicMock(), pace=pace)
    for _ in range(2):
        await collector._public_get(cua_mod.STATLETS, {"position": "standAloneSite"})
    assert len(seen) == 1 and pace.call_count == 1  # the second one came from saved answers
    assert "Authorization" not in seen[0].headers
    assert seen[0].headers["User-Agent"] == "wrapped-test"


async def test_repository_usage_is_year_scoped_robot_free_and_ranked() -> None:
    responses = [
        _table({"2026-01": ("January", {"any": 10}), "2026-02": ("February", {"any": 30})}),
        _table({"2026-02": ("February", {"any": 5})}),
        _table({U1: ("Top item", {"any": 7}), U2: ("Second", {"any": 3})}),
        _table({"b1": ("paper.pdf", {"any": 4})}),
        _table(
            {
                "BE": ("Belgium", {"any": 9}),
                "NL": ("Netherlands", {"any": 20}),
                "": ("?", {"any": 1}),
            }
        ),
    ]
    request = AsyncMock(side_effect=responses)
    c = _cua(request)
    c.status = cua_mod.AVAILABLE
    usage = await c.repository()
    assert usage is not None
    assert (usage.views, usage.downloads) == (40, 5)
    assert usage.monthly_views[:3] == [10, 30, 0]
    assert [i.title for i in usage.top_items] == ["Top item", "Second"]
    assert usage.top_files[0].note == "paper.pdf"
    assert usage.countries == [("NL", 20), ("BE", 9)]
    for call in request.await_args_list:
        params = call.args[1]
        assert params["f.visitor.isBot"] == "false"
        if "rowType" in params and params["rowType"] != "Year-Month":
            assert params["f.date.Year-Month"] == "2026-01 TO 2026-12"


async def test_person_usage_chunks_item_ids_and_sums_months() -> None:
    ids = [f"{i:08d}-0000-0000-0000-000000000000" for i in range(cua_mod.ID_CHUNK + 1)]
    views = _table({ids[0]: ("A", {"2026-01": 2, "2026-05": 3, "2025-12": 99})})
    downloads = _table({"b1": ("a.pdf", {"2026-05": 4})})
    empty = _table({})
    request = AsyncMock(side_effect=[views, downloads, empty, empty])
    c = _cua(request)
    c.status = cua_mod.AVAILABLE
    usage = await c.items(ids, {ids[0]: "Paper A"})
    assert usage is not None
    assert request.await_count == 4  # 2 chunks x (views, downloads)
    first = request.await_args_list[0].args[1]["f.dso.item"]
    assert first.count("||") == cua_mod.ID_CHUNK - 1
    assert (usage.views, usage.downloads) == (5, 4)  # December 2025 left out
    assert usage.top_items[0].title == "Paper A"
    assert usage.top_files[0].count == 4


async def test_usage_failure_mid_way_reports_an_error_not_half_numbers() -> None:
    request = AsyncMock(side_effect=DSpaceAPIError("boom", status_code=413))
    c = _cua(request)
    c.status = cua_mod.AVAILABLE
    assert await c.items([U1], {}) is None
    assert c.status == cua_mod.ERROR and "413" in (c.detail or "")


def test_usage_story_fits_the_shape_of_the_year() -> None:
    now = datetime(2027, 1, 5, tzinfo=UTC)
    spike = Usage(monthly_views=[1, 1, 1, 1, 1, 1, 1, 1, 1, 100, 1, 1])
    assert "spiked in October" in (usage_story(spike, 2026, now) or "")
    single = Usage(monthly_views=[0] * 11 + [7])
    assert "All recorded views and downloads fall in December" in (
        usage_story(single, 2026, now) or ""
    )
    assert usage_story(Usage(), 2026, now) is None


def test_tied_most_viewed_is_not_called_most_viewed() -> None:
    a, b = ItemRef(U1, "A", None, count=2), ItemRef(U2, "B", None, count=2)
    assert tied([a, b])
    assert not tied([a])


@pytest.mark.parametrize(
    ("status", "title"),
    [
        ("not_installed", "This report could have been much richer"),
        ("not_enabled", "This report could have been much richer"),
        (None, "This report could have been much richer"),
        ("no_access", "Usage figures did not come through"),
        ("error", "Usage figures did not come through"),
        ("available", "No views or downloads recorded yet"),
    ],
)
def test_usage_hook_names_the_module_and_the_reason(status: str | None, title: str) -> None:
    got_title, text = usage_hook(
        status, "HTTP 500" if status == "error" else None, 2026, personal=True
    )
    assert got_title == title
    if status == "not_enabled":
        assert "The Atmire Usage Analysis bundle is not enabled for this repository." in text
    elif status in ("no_access", "error"):
        assert "The Atmire Usage Analysis figures could not be retrieved" in text
    else:
        assert "Content and Usage Analysis" in text
    assert "is installed" not in text
    if status == "error":
        assert "HTTP 500" in text


def test_usage_hook_for_a_repository_without_recorded_usage() -> None:
    title, text = usage_hook("available", None, 2026, personal=False)
    assert title == "Usage figures did not come through"
    assert text.startswith("No views or downloads were found for this repository in 2026.")
    assert "is installed" not in text


def test_repository_report_shows_usage_when_cua_delivers() -> None:
    r = RepositoryYear(year=2026, name="Repo", url="https://r")
    r.items_live, r.new_items = 100, 10
    r.monthly_new = [1] * 10 + [0, 0]
    r.usage = Usage(views=120, downloads=40, countries=[("BE", 50), ("NL", 10)])
    r.usage.monthly_views = [10] * 12
    r.usage.monthly_downloads = [0] * 8 + [10] * 4
    r.usage.top_items = [ItemRef(U1, "Star paper", "https://r/items/1", count=30)]
    r.usage_status = cua_mod.AVAILABLE
    html = render_repository(r, notes=[])
    assert "Readers and reach" in html and "Star paper" in html
    assert "Most visitors came from" in html and 'data-cc="BE"' in html
    assert "could have been much richer" not in html


class FakeDiscovery:
    """Answers discovery searches by date range, like a server holding ``n`` items."""

    RANGE = re.compile(r"\[(\S+) TO (\S+)\}")

    def __init__(self, stamps: list[datetime]) -> None:
        self.stamps = sorted(stamps, reverse=True)  # newest first, like sort=accessioned DESC
        self.deepest = 0
        self.item_pages = 0

    def __call__(self, method, endpoint, params=None, method_name=None):
        lo, hi = (
            datetime.strptime(v, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
            for v in self.RANGE.search(params["query"]).groups()
        )
        hits = [s for s in self.stamps if lo <= s < hi]
        size, page = params["size"], params["page"]
        if size > 1:
            self.item_pages += 1
            self.deepest = max(self.deepest, page * size)
        chunk = hits[page * size : (page + 1) * size] if size > 1 else hits[:1]
        objects = [
            _item(
                f"{i + page * size:08d}-{lo:%m%d}-0000-0000-{s:%H%M%S}000000",
                accessioned=f"{s:%Y-%m-%dT%H:%M:%SZ}",
            )
            for i, s in enumerate(chunk)
        ]
        return httpx.Response(200, json=_search_json(objects, total=len(hits)))


def _fake_collector(stamps: list[datetime]) -> tuple[Collector, FakeDiscovery]:
    fake = FakeDiscovery(stamps)
    client = MagicMock()
    client._request = AsyncMock(side_effect=fake)
    return Collector(client, year=2026, ui_url="https://ui/", console=MagicMock()), fake


def _spread(n: int) -> list[datetime]:
    start = datetime(2026, 1, 1, tzinfo=UTC)
    return [start + timedelta(minutes=73 * i) for i in range(n)]


@pytest.mark.asyncio
async def test_year_is_read_in_short_date_ranges_without_deep_pages():
    collector, fake = _fake_collector(_spread(5000))
    collector.assume_yes = True
    scan = await collector.year_scan()
    assert (len(scan.items), scan.total) == (5000, 5000)
    assert len({i.uuid for i in scan.items}) == 5000  # nothing read twice
    assert fake.deepest < 1000  # no page deeper than one date range
    assert fake.item_pages == 50  # 100 per page, no wasted reads


@pytest.mark.asyncio
async def test_one_huge_batch_import_still_reads_everything():
    stamp = datetime(2026, 10, 1, 12, tzinfo=UTC)
    collector, _ = _fake_collector([stamp] * 1500)  # one moment: cannot be split
    collector.assume_yes = True
    scan = await collector.year_scan()
    assert len(scan.items) == 1500


@pytest.mark.asyncio
async def test_long_year_read_stops_without_a_terminal_to_confirm():
    collector, fake = _fake_collector(_spread(7106))
    with pytest.raises(ScanNotConfirmedError, match="--yes"):
        await collector.year_scan()
    assert fake.item_pages == 1  # it asked after the first page


@pytest.mark.asyncio
async def test_long_year_read_can_stop_after_the_first_page():
    collector, fake = _fake_collector(_spread(7106))
    collector.ask = lambda *_: "3"
    scan = await collector.year_scan()
    assert (len(scan.items), scan.total, scan.capped) == (100, 7106, True)
    assert fake.item_pages == 1
    assert "based on the 100 most recent" in collector.scan_notes()[0]


@pytest.mark.asyncio
async def test_long_year_read_reads_only_the_newest_n_when_asked():
    collector, fake = _fake_collector(_spread(7106))
    answers = iter(["2", "250"])
    collector.ask = lambda *_: next(answers)
    scan = await collector.year_scan()
    assert len(scan.items) == 250
    assert fake.item_pages == 3  # 100 + 100 + 50, all from the newest range


@pytest.mark.asyncio
async def test_small_year_is_read_without_asking():
    collector, _ = _fake_collector(_spread(50))
    scan = await collector.year_scan()  # no ask set, no --yes: fine below the threshold
    assert len(scan.items) == 50


@pytest.mark.asyncio
async def test_dropped_connection_is_retried_after_a_pause(monkeypatch):
    slept: list[float] = []

    async def fake_sleep(s):
        slept.append(s)

    monkeypatch.setattr("repository_wrapped.collect.asyncio.sleep", fake_sleep)
    dropped = DSpaceAPIError("Request failed: GET x: RemoteProtocolError")
    dropped.__cause__ = httpx.RemoteProtocolError("Server disconnected without sending a response.")
    collector, client = _collector([dropped, httpx.Response(200, json=_search_json([], total=3))])
    assert await collector.count("q") == 3
    assert slept == [2] and client._request.await_count == 2


@pytest.mark.asyncio
async def test_not_found_is_not_retried():
    collector, client = _collector(DSpaceAPIError("nope", status_code=404))
    assert await collector.search("q") is None
    assert client._request.await_count == 1


@pytest.mark.asyncio
async def test_a_rerun_reuses_the_date_ranges_already_read(tmp_path):
    stamps = _spread(2500)
    cache = tmp_path / "items.json"
    first, fake1 = _fake_collector(stamps)
    first.assume_yes, first.cache_path = True, cache
    one = await first.year_scan()
    again, fake2 = _fake_collector(stamps)
    again.assume_yes, again.cache_path = True, cache
    two = await again.year_scan()
    assert fake1.item_pages == 25 and fake2.item_pages == 0  # only count queries the second time
    printed = " ".join(str(c.args[0]) for c in again.console.print.call_args_list if c.args)
    assert "all 2,500 saved by an earlier run" in printed and "no requests are needed" in printed
    first_said = " ".join(str(c.args[0]) for c in first.console.print.call_args_list if c.args)
    assert "reading them takes about 25 requests" in first_said
    assert sorted(i.uuid for i in one.items) == sorted(i.uuid for i in two.items)
    assert {type(i.approvers) for i in two.items} == {set}


@pytest.mark.asyncio
async def test_a_changed_range_is_read_again(tmp_path):
    cache = tmp_path / "items.json"
    first, _ = _fake_collector(_spread(2500))
    first.assume_yes, first.cache_path = True, cache
    await first.year_scan()
    newer = [*_spread(2500), datetime(2026, 12, 30, tzinfo=UTC)]  # one new deposit since
    again, fake = _fake_collector(newer)
    again.assume_yes, again.cache_path = True, cache
    scan = await again.year_scan()
    assert len(scan.items) == 2501
    assert 0 < fake.item_pages < 25  # only the range with the new item
    printed = " ".join(str(c.args[0]) for c in again.console.print.call_args_list if c.args)
    assert "saved by an earlier run" in printed and "reading the other" in printed


@pytest.mark.asyncio
async def test_an_expired_login_is_renewed_and_the_request_repeated():
    expired = DSpaceAPIError("Authentication is required", status_code=401)
    collector, client = _collector([expired, httpx.Response(200, json=_search_json([], total=3))])
    collector.keep_session = AsyncMock()
    assert await collector.count("q") == 3
    assert mock.call(True) in collector.keep_session.await_args_list
    assert client._request.await_count == 2


@pytest.mark.asyncio
async def test_the_session_is_checked_before_every_request():
    collector, _ = _collector([httpx.Response(200, json=_search_json([], total=3))])
    collector.keep_session = AsyncMock()
    await collector.count("q")
    collector.keep_session.assert_awaited_with(False)


class StaleIndex(FakeDiscovery):
    """Leaves one item out of the first page, as DSpace does for a stale index entry."""

    def __call__(self, method, endpoint, params=None, method_name=None):
        response = super().__call__(method, endpoint, params, method_name)
        if params["size"] > 1 and params["page"] == 0:
            data = response.json()
            data["_embedded"]["searchResult"]["_embedded"]["objects"].pop()
            return httpx.Response(200, json=data)
        return response


@pytest.mark.asyncio
async def test_a_short_page_does_not_end_the_date_range_early():
    fake = StaleIndex(_spread(300))
    client = MagicMock()
    client._request = AsyncMock(side_effect=fake)
    collector = Collector(client, year=2026, ui_url="https://ui/", console=MagicMock())
    scan = await collector.year_scan()
    assert len(scan.items) == 299  # only the stale entry is missing
    assert fake.item_pages == 3


def test_country_rows_are_decoded_from_the_modules_base64_ids():
    from repository_wrapped.cua import country_code

    assert [country_code(i, "") for i in ("VVM", "WkE", "Q04", "U0c", "R0I")] == [
        "US",
        "ZA",
        "CN",
        "SG",
        "GB",
    ]
    assert country_code("whatever", "NL") == "NL"


def test_person_profiles_are_left_out_of_item_queries_unless_asked():
    collector, _ = _collector([])
    assert collector.scoped("*:*") == "(*:*) AND NOT entityType_keyword:Person"
    assert collector.scoped("entityType_keyword:Person") == "entityType_keyword:Person"
    collector.exclude_persons = False
    assert collector.scoped("*:*") == "*:*"


@pytest.mark.asyncio
async def test_most_viewed_items_skip_person_profiles():
    from repository_wrapped import cua as cua_mod

    def table(rows):
        return {
            "rowHeaders": [{"headerId": r, "headerName": r.upper()} for r, _ in rows],
            "statisticsRows": {r: {"columnValues": {"c": n}} for r, n in rows},
        }

    async def request(endpoint, params):
        if endpoint.endswith("search/dso") and params["rowType"] == "item":
            assert params["size"] == 100  # room for profiles that get dropped
            return table([("p1", 900), ("a", 50), ("p2", 40), ("b", 30)])
        if endpoint.endswith("search/dso"):
            return table([("f1", 7), ("f2", 5)])
        return table([])

    async def person_ids(ids):
        return {"p1", "p2"}

    async def describe_file(uuid, n):
        return None if uuid == "f1" else ItemRef(uuid, "Paper", None, count=n)

    c = cua_mod.Cua(
        request,
        year=2026,
        item_url=lambda u: u,
        describe_file=describe_file,
        person_ids=person_ids,
    )
    c.status = cua_mod.AVAILABLE
    c._table = lambda kind, params: request(f"search/{kind}", params)
    usage = await c.repository(top=2)
    assert [r.uuid for r in usage.top_items] == ["a", "b"]
    assert [r.uuid for r in usage.top_files] == ["f2"]


@pytest.mark.asyncio
async def test_progress_saved_with_profiles_serves_a_run_without_them(tmp_path):
    cache = tmp_path / "items.json"
    first, _ = _fake_collector(_spread(2500))
    first.assume_yes, first.cache_path, first.exclude_persons = True, cache, False
    await first.year_scan()
    data = json.loads(cache.read_text())
    person = next(iter(data["items"]))
    data["items"][person]["entity"] = "Person"
    cache.write_text(json.dumps(data))
    stamps = [
        datetime.fromisoformat(d["accessioned"][0]) for u, d in data["items"].items() if u != person
    ]
    again, fake = _fake_collector(stamps)  # the server, with the profile left out
    again.assume_yes, again.cache_path = True, cache
    scan = await again.year_scan()
    assert len(scan.items) == 2499 and person not in {i.uuid for i in scan.items}
    assert fake.item_pages == 0  # everything came from the saved progress


@pytest.mark.asyncio
async def test_saved_progress_that_does_not_fit_is_reported(tmp_path):
    cache = tmp_path / "items.json"
    first, _ = _fake_collector(_spread(2500))
    first.assume_yes, first.cache_path = True, cache
    await first.year_scan()
    again, _ = _fake_collector(_spread(2500))
    again.assume_yes, again.cache_path, again.exclude_persons = True, cache, False
    await again.year_scan()
    printed = " ".join(str(c.args[0]) for c in again.console.print.call_args_list if c.args)
    assert "does not fit" in printed


def test_requests_are_always_at_least_two_seconds_apart(monkeypatch):
    monkeypatch.setenv("DSPACE_THROTTLE_MIN_DELAY", "0.1")
    throttle = PoliteThrottle(initial_delay=0.1, min_delay=0.1, max_delay=1.0)
    assert throttle.controller.config.min_delay == polite.MIN_GAP == 2.0
    assert throttle.current_delay >= 2.0
    assert throttle.controller.config.max_delay >= 2.0


@pytest.mark.asyncio
async def test_never_more_than_twenty_requests_a_minute(monkeypatch):
    clock = [1000.0]
    starts: list[float] = []

    async def fake_sleep(seconds):
        clock[0] += seconds

    monkeypatch.setattr(polite.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(polite, "_clock", lambda: clock[0])
    monkeypatch.setattr(polite, "MIN_GAP", 0.0)  # isolate the per-minute cap

    def answer(_request):
        starts.append(clock[0])
        return httpx.Response(200)

    throttle = PoliteThrottle(initial_delay=0.0, min_delay=0.0, max_delay=1.0)
    throttle.controller.current_delay = 0.0
    async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
        throttle.install(client)
        for _ in range(45):
            await client.get("https://repo.example/server/api")
    for i, t in enumerate(starts):
        assert sum(1 for s in starts[i:] if s < t + 60) <= polite.MAX_PER_MINUTE


@pytest.mark.asyncio
async def test_three_busy_answers_in_a_row_stop_the_run(monkeypatch):
    async def fake_sleep(_seconds):
        return None

    monkeypatch.setattr(polite.asyncio, "sleep", fake_sleep)
    answers = iter([503, 200, 503, 429, 503, 200])
    throttle = PoliteThrottle()
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _r: httpx.Response(next(answers)))
    ) as client:
        throttle.install(client)
        await client.get("https://repo.example/a")  # busy 1
        await client.get("https://repo.example/b")  # fine: the count starts again
        await client.get("https://repo.example/c")  # busy 1
        await client.get("https://repo.example/d")  # busy 2
        with pytest.raises(polite.ServerBusyError, match="3 times in a row"):
            await client.get("https://repo.example/e")  # busy 3: stop


# --------------------------------------------------------------------- saved answers


def _cached_collector(path, request, *, fresh=False, exclude_persons=True):
    client = MagicMock()
    client._request = AsyncMock(side_effect=request)
    collector = Collector(
        client,
        year=2026,
        ui_url="https://ui/",
        console=MagicMock(),
        answers=SavedAnswers(path, fresh=fresh),
        exclude_persons=exclude_persons,
    )
    return collector, client


@pytest.mark.asyncio
async def test_a_rerun_asks_the_server_nothing_it_already_answered(tmp_path):
    path = tmp_path / "answers.jsonl"
    first, client1 = _cached_collector(
        path,
        [
            httpx.Response(200, json=_search_json([], total=42)),
            httpx.Response(200, json={"_embedded": {"values": [{"label": "AI", "count": 7}]}}),
            DSpaceAPIError("no such configuration", status_code=400),
        ],
    )
    assert await first.count("*:*") == 42
    assert await first.facet("subject", "*:*") == [("AI", 7)]
    assert await first.search("*:*", configuration="supervision") is None
    assert client1._request.call_count == 3

    again, client2 = _cached_collector(path, [])
    assert await again.count("*:*") == 42
    assert await again.facet("subject", "*:*") == [("AI", 7)]
    assert await again.search("*:*", configuration="supervision") is None  # saved error
    client2._request.assert_not_called()
    assert again.answers.reused == 3
    assert "3 answers reused" in again.answers.describe()


@pytest.mark.asyncio
async def test_saved_answers_keep_person_choices_apart(tmp_path):
    path = tmp_path / "answers.jsonl"
    without, _ = _cached_collector(path, [httpx.Response(200, json=_search_json([], total=5))])
    assert await without.count("*:*") == 5
    counted, client = _cached_collector(
        path, [httpx.Response(200, json=_search_json([], total=9))], exclude_persons=False
    )
    assert await counted.count("*:*") == 9  # a different question, so asked again
    assert client._request.call_count == 1


@pytest.mark.asyncio
async def test_saved_answers_expire_and_fresh_ignores_them(tmp_path):
    path = tmp_path / "answers.jsonl"
    first, _ = _cached_collector(path, [httpx.Response(200, json=_search_json([], total=1))])
    await first.count("*:*")
    # --fresh: asked again, and the new answer replaces the old file
    fresh, client = _cached_collector(
        path, [httpx.Response(200, json=_search_json([], total=2))], fresh=True
    )
    assert await fresh.count("*:*") == 2
    assert client._request.call_count == 1
    # older than 24 hours: ignored
    lines = [json.loads(line) for line in path.read_text().splitlines()]
    path.write_text("".join(json.dumps({**e, "t": e["t"] - 25 * 3600}) + "\n" for e in lines))
    stale, client = _cached_collector(path, [httpx.Response(200, json=_search_json([], total=3))])
    assert await stale.count("*:*") == 3
    assert client._request.call_count == 1


@pytest.mark.asyncio
async def test_busy_and_login_errors_are_never_saved(tmp_path):
    path = tmp_path / "answers.jsonl"
    first, _ = _cached_collector(path, [DSpaceAPIError("busy", status_code=503)])
    with pytest.raises(DSpaceAPIError):
        await first._send("discover/search/objects", {"query": "x"}, "search_items")
    again, client = _cached_collector(path, [httpx.Response(200, json=_search_json([], total=4))])
    assert await again.count("x") == 4
    assert client._request.call_count == 1


@pytest.mark.asyncio
async def test_file_and_account_lookups_are_saved(tmp_path):
    path = tmp_path / "answers.jsonl"
    first, client = _cached_collector(path, [])
    client.get_bitstream = AsyncMock(return_value={"name": "paper.pdf"})
    client.get_bitstream_item = AsyncMock(
        return_value={"uuid": U1, "name": "A paper", "entityType": "Publication"}
    )
    client.find_eperson_by_email = AsyncMock(return_value={"uuid": U2, "email": "a@b.org"})
    ref = await first.describe_file(U2, 12)
    assert ref is not None and (ref.title, ref.note, ref.count) == ("A paper", "paper.pdf", 12)
    assert (await first.find_eperson("A@b.org"))["uuid"] == U2

    again, client2 = _cached_collector(path, [])
    client2.get_bitstream = AsyncMock()
    client2.get_bitstream_item = AsyncMock()
    client2.find_eperson_by_email = AsyncMock()
    ref = await again.describe_file(U2, 30)
    assert ref is not None and (ref.title, ref.count) == ("A paper", 30)
    assert (await again.find_eperson("a@b.org"))["uuid"] == U2
    client2.get_bitstream.assert_not_called()
    client2.find_eperson_by_email.assert_not_called()


def test_scan_notes_say_when_person_profiles_are_included():
    collector, _ = _collector([])
    collector.persons_total = 64110
    collector.exclude_persons = False
    assert any("are included in the item counts" in n for n in collector.scan_notes())
    collector.exclude_persons = True
    assert any("are left out of the item counts" in n for n in collector.scan_notes())


def test_long_titles_are_shortened_at_a_word_with_the_full_title_kept():
    title = "Between Surveillance and Security: The Protection from Online Falsehoods and Manipulation Bill"
    short = shorten(title, 55)
    assert len(short) <= 55 and short.endswith("…") and not short.endswith(" …")
    assert title.startswith(short[:-1])
    assert shorten("Short title", 55) == "Short title"
    html = link(ItemRef(U1, title, "https://ui/items/x"), 55)
    assert f'title="{title}"' in html and short in html


def test_expired_saved_data_is_found_and_only_old_parts_removed(tmp_path):
    now = 1_800_000_000.0
    day = 24 * 3600
    old_items = tmp_path / "a-2026-items.json"
    old_items.write_text(json.dumps({"year": 2026, "saved": now - day - 60, "items": {}}))
    new_items = tmp_path / "b-2026-items.json"
    new_items.write_text(json.dumps({"year": 2026, "saved": now - 60, "items": {}}))
    mixed = tmp_path / "b-2026-answers.jsonl"
    mixed.write_text(
        json.dumps({"k": "old", "t": now - day - 60, "value": 1})
        + "\n"
        + json.dumps({"k": "new", "t": now - 60, "value": 2})
        + "\n"
    )
    all_old = tmp_path / "a-2026-answers.jsonl"
    all_old.write_text(json.dumps({"k": "x", "t": now - 2 * day, "value": 1}) + "\n")

    found = find_expired(tmp_path, now=now)
    assert sorted(p.name for p in found.files) == ["a-2026-answers.jsonl", "a-2026-items.json"]
    assert found.trims == {mixed: 1}
    assert "2 files and 1 older answer" in found.describe()

    remove_expired(found, now=now)
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "b-2026-answers.jsonl",
        "b-2026-items.json",
    ]
    assert [json.loads(line)["k"] for line in mixed.read_text().splitlines()] == ["new"]
    assert not find_expired(tmp_path, now=now)


def test_no_cache_folder_means_nothing_to_clean(tmp_path):
    assert not find_expired(tmp_path / ".cache")


# ---------------------------------------------------------------- 2026-12-24 changes


def _jane_scan(n: int, total: int | None = None) -> YearScan:
    items = [parse_item(_item(f"{i:08d}" + U1[8:], provenance=[SUBMITTED]), 2026) for i in range(n)]
    return YearScan(items, total if total is not None else n)


@pytest.mark.asyncio
async def test_user_items_come_from_the_year_already_read():
    collector, client = _collector([httpx.Response(200, json=_search_json([], total=3))])
    items, total = await collector.user_items(U1, "jane@x.org", _jane_scan(3))
    assert (len(items), total) == (3, 3)
    assert client._request.await_count == 1  # the count only: no item pages
    printed = " ".join(str(c.args[0]) for c in collector.console.print.call_args_list if c.args)
    assert "no requests are needed" in printed


@pytest.mark.asyncio
async def test_user_items_are_read_when_the_year_list_does_not_match():
    collector, fake = _fake_collector(_spread(3))
    items, total = await collector.user_items(U1, "jane@x.org", _jane_scan(2))
    assert (len(items), total) == (3, 3)
    assert fake.item_pages == 1


@pytest.mark.asyncio
async def test_more_than_2000_user_items_are_all_read_in_short_ranges():
    collector, fake = _fake_collector(_spread(2500))
    collector.assume_yes = True
    items, total = await collector.user_items(U1, "jane@x.org", None)
    assert (len(items), total) == (2500, 2500)
    assert fake.deepest < 1000  # no deep pages


@pytest.mark.asyncio
async def test_a_long_user_read_can_be_limited_to_the_newest_n():
    collector, _ = _fake_collector(_spread(2500))
    answers = iter(["2", "250"])
    collector.ask = lambda *_: next(answers)
    items, total = await collector.user_items(U1, "jane@x.org", None)
    assert (len(items), total) == (250, 2500)


@pytest.mark.asyncio
async def test_a_user_report_reuses_a_whole_saved_year_even_when_it_is_large(tmp_path):
    cache = tmp_path / "items.json"
    first, _ = _fake_collector(_spread(3500))
    first.assume_yes, first.cache_path = True, cache
    await first.year_scan()
    again, fake = _fake_collector(_spread(3500))
    again.cache_path = cache
    assert again.saved_year_complete()
    scan = await again.user_scan()
    assert scan is not None and len(scan.items) == 3500
    assert fake.item_pages == 0


def test_draft_dates_come_from_the_item_not_the_request_time():
    collector, _ = _collector([])
    ref = collector._inprogress_ref(
        {
            "id": 7,
            "type": "workspaceitem",
            "lastModified": "2026-12-24T10:23:32.190+00:00",
            "_embedded": {"item": {"uuid": U1, "name": "Old draft",
                                   "lastModified": "2019-08-29T09:06:12.300+00:00"}},
        },
        "draft",
    )  # fmt: skip
    assert ref.note == "draft, last changed 2019-08-29"


def _usage_with_top(counts: list[int]) -> Usage:
    names = ["Alpha", "Bravo", "Charlie", "Delta"]
    u = Usage(views=sum(counts), downloads=0)
    u.monthly_views = [10] * 12
    u.top_items = [
        ItemRef(f"{i}" * 8 + U1[8:], names[i], f"https://r/items/{i}", count=c)
        for i, c in enumerate(counts)
    ]
    return u


def test_runners_up_start_at_two_and_the_top_item_is_shown_once():
    u = _user(deposited=5)
    u.usage, u.usage_status = _usage_with_top([30, 20, 10, 5]), cua_mod.AVAILABLE
    html = render_user(u, repo_name="Repo", notes=[])
    assert "Runners-up" in html and "Most viewed items" not in html
    assert [f'data-rank="{n}"' in html for n in (2, 3, 4)] == [True, True, True]
    assert html.count(">Alpha<") == 1  # the card only
    assert "in 2026, for what you deposited that year" in html
    assert "cover only the items you deposited in 2026" in html
    u.usage.items_covered = 1000
    capped = render_user(u, repo_name="Repo", notes=[])
    assert "for your 1,000 most recent deposits" in capped
    assert "what you deposited that year" not in capped


def test_a_tie_at_the_top_shares_rank_one():
    u = _user(deposited=5)
    u.usage, u.usage_status = _usage_with_top([30, 30, 10]), cua_mod.AVAILABLE
    html = render_user(u, repo_name="Repo", notes=[])
    assert "Also among the most viewed" in html and 'data-rank="1"' in html
    assert 'data-rank="3"' in html


def test_usage_that_starts_mid_year_is_not_called_growth():
    u = Usage(views=100, downloads=100)
    u.monthly_views = [0] * 5 + [20] * 7
    u.monthly_downloads = [0] * 5 + [10, 5, 5, 5, 5, 5, 25]
    story = usage_story(u, 2026, now=datetime(2027, 1, 5, tzinfo=UTC))
    assert story is not None and "recorded from June onwards" in story
    assert "second half" not in story


def test_a_lasting_drop_in_usage_gets_the_upgrade_note():
    u = Usage(views=1, downloads=1)
    u.monthly_views = [1000, 900, 1100, 1000, 950, 1000, 200, 150, 180, 160, 170, 150]
    u.monthly_downloads = [0] * 12
    note = usage_drop(u, 2026, now=datetime(2027, 1, 5, tzinfo=UTC))
    assert note is not None and "from July" in note and "Atmire support" in note
    u.monthly_views = [1000] * 12
    assert usage_drop(u, 2026, now=datetime(2027, 1, 5, tzinfo=UTC)) is None
    # A low current (unfinished) month is not a drop.
    u.monthly_views = [1000] * 11 + [10]
    assert usage_drop(u, 2026, now=datetime(2026, 12, 3, tzinfo=UTC)) is None


def test_all_time_card_says_these_are_your_items():
    u = _user(deposited=5, items_all_time=24938)
    html = render_user(u, repo_name="Repo", notes=[])
    assert "your items in the repository" in html and "all deposited by you" not in html


def test_partly_read_deposits_are_labelled_on_the_collections_list():
    u = _user(deposited=2500, items_read=250)
    u.monthly_deposited = [200] * 12
    u.collections, u.collections_total = [ItemRef(U2, "Theses", "https://r/c", count=200)], 1
    html = render_user(u, repo_name="Repo", notes=[])
    assert "Your 250 most recent deposits" in html


@pytest.mark.asyncio
async def test_person_usage_covers_only_the_deposits_of_the_year():
    collector, _ = _fake_collector(_spread(3))
    collector.cua.status = cua_mod.AVAILABLE
    collector.cua.items = AsyncMock(side_effect=lambda *_: Usage(views=5))
    collector.user_scan = AsyncMock(return_value=None)
    collector.count = AsyncMock(return_value=25_000)  # everything they ever deposited
    year_items = _jane_scan(3).items
    collector.user_items = AsyncMock(return_value=(year_items, 3))
    collector.monthly = AsyncMock(return_value=[0] * 12)
    collector.facet = AsyncMock(return_value=[])
    collector.rest_page = AsyncMock(return_value=([], 0))
    collector.openness = AsyncMock(return_value=([], 0, None))
    collector.read_ranged = AsyncMock()
    jane = {"uuid": U1, "email": "jane@x.org"}

    user = await collector.user_year(jane)
    assert collector.cua.items.await_args.args[0] == [i.uuid for i in year_items]
    collector.read_ranged.assert_not_called()
    assert user.items_all_time == 25_000 and user.usage.items_covered is None

    collector.usage_item_cap = 2
    capped = await collector.user_year(jane)
    assert len(collector.cua.items.await_args.args[0]) == 2 and capped.usage.items_covered == 2

    collector.cua.items.reset_mock()
    collector.user_items = AsyncMock(return_value=([], 0))
    nothing = await collector.user_year(jane)
    collector.cua.items.assert_not_called()
    assert nothing.usage is None and nothing.usage_status == cua_mod.AVAILABLE


def test_readers_page_is_left_out_without_deposits_in_the_year():
    u = _user(items_all_time=25_000)
    u.usage_status = cua_mod.AVAILABLE
    assert "Your readers" not in render_user(u, repo_name="Repo", notes=[])


def test_new_deposits_without_usage_are_not_called_a_failure():
    u = _user(deposited=2)
    u.usage, u.usage_status = Usage(), cua_mod.AVAILABLE
    html = render_user(u, repo_name="Repo", notes=[])
    assert "No views or downloads recorded yet" in html
    assert "did not come through" not in html and 'class="slots"' not in html


def test_fading_interest_in_new_items_is_not_blamed_on_an_upgrade():
    u = _user(deposited=5)
    u.usage, u.usage_status = _usage_with_top([30, 20]), cua_mod.AVAILABLE
    u.usage.monthly_views = [1000] * 6 + [100] * 6
    assert usage_drop(u.usage, 2026, now=datetime(2027, 1, 5, tzinfo=UTC))
    assert "bot filtering" not in render_user(u, repo_name="Repo", notes=[])
