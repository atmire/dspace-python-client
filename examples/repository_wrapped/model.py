"""Plain data collected for one wrapped report. Everything here ends up in the JSON dump too."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class ItemRef:
    """An item, collection or submission worth naming in the report."""

    uuid: str
    title: str
    url: str | None = None
    count: int = 0
    note: str | None = None  # e.g. "embargoed until 2027-03-01", "draft, last changed ..."


@dataclass
class Usage:
    """Robot-free views and downloads in one calendar year (Atmire CUA module only)."""

    views: int = 0
    downloads: int = 0
    monthly_views: list[int] = field(default_factory=lambda: [0] * 12)
    monthly_downloads: list[int] = field(default_factory=lambda: [0] * 12)
    countries: list[tuple[str, int]] = field(default_factory=list)  # ISO code, hits; sorted
    top_items: list[ItemRef] = field(default_factory=list)
    top_files: list[ItemRef] = field(default_factory=list)
    items_covered: int | None = None  # person: set when only the newest N deposits were looked up

    @property
    def any(self) -> bool:
        return bool(self.views or self.downloads)


@dataclass
class UserYear:
    email: str
    name: str
    uuid: str
    year: int
    deposited: int = 0  # live items accessioned during the year with this person as submitter
    monthly_deposited: list[int] = field(default_factory=lambda: [0] * 12)
    collections: list[ItemRef] = field(default_factory=list)  # where the deposits went
    collections_total: int = 0
    topics: list[tuple[str, int]] = field(default_factory=list)  # subject facet of deposits
    oldest: ItemRef | None = None  # oldest work (by dc.date.issued) deposited this year
    items_all_time: int = 0
    items_read: int | None = None  # set when only the newest N of the year's deposits were read
    approvals: int | None = None  # submissions approved in the year; None: not scanned
    depositor_rank: int | None = None  # 1 = most items deposited in the year
    depositors_in_year: int = 0
    in_review_now: list[ItemRef] = field(default_factory=list)
    in_review_total: int = 0
    drafts: list[ItemRef] = field(default_factory=list)
    drafts_total: int = 0
    tasks: list[ItemRef] = field(default_factory=list)  # pooled + claimed workflow tasks
    tasks_total: int = 0
    openness: list[ItemRef] = field(default_factory=list)  # no files or embargoed (max N)
    openness_total: int | None = None  # a lower bound when openness_scanned is set
    openness_scanned: int | None = None  # set when only the newest N items were checked
    usage: Usage | None = None
    usage_status: str | None = None  # available / not_installed / not_enabled / no_access / error
    usage_detail: str | None = None
    notes: list[str] = field(default_factory=list)
    #: Person profiles (dspace.entity.type = Person): "left out" or "included", and how many.
    person_profiles: str | None = None
    person_profiles_total: int | None = None


@dataclass
class RepositoryYear:
    name: str
    url: str
    year: int
    dspace_version: str | None = None
    items_live: int = 0
    new_items: int = 0
    monthly_new: list[int] = field(default_factory=lambda: [0] * 12)
    top_collections: list[ItemRef] = field(default_factory=list)
    collections_grown: int = 0  # collections that received at least one new item
    topics: list[tuple[str, int]] = field(default_factory=list)
    authors: list[tuple[str, int]] = field(default_factory=list)
    oldest: ItemRef | None = None
    new_without_files: int = 0
    new_embargoed: int = 0
    embargo_checked: int | None = None  # DSpace 7: only the newest N items with files checked
    approvals: int = 0  # submissions approved in the year (from provenance)
    approvers: int = 0
    active_depositors: int = 0
    top_users: list[UserYear] = field(default_factory=list)
    drafts_total: int = 0
    drafts_stale: int | None = None  # untouched for more than 6 months; None: unknown
    review_backlog: int = 0
    scanned: int = 0  # new items read in full (provenance, collection, access status)
    usage: Usage | None = None
    usage_status: str | None = None  # available / not_installed / not_enabled / no_access / error
    usage_detail: str | None = None
    notes: list[str] = field(default_factory=list)
    #: Person profiles (dspace.entity.type = Person): "left out" or "included", and how many.
    person_profiles: str | None = None
    person_profiles_total: int | None = None
