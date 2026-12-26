"""
Collect one year of repository and per-user data over the DSpace REST API, read-only.

Everything comes from endpoints a site administrator can call on DSpace 7.6, 8 and 9:

* counts, monthly deposits, topics and authors: discovery search (/discover/search/objects
  and /discover/facets), whose `query` parameter accepts Solr syntax such as
  `dc.date.accessioned_dt:[2026-01-01T00:00:00Z TO 2027-01-01T00:00:00Z}`;
* who deposited and who approved: the item's dc.description.provenance lines ("Submitted by
  Name (email) on ...", "Approved for entry into archive by Name (email) on ..."), which an
  administrator can read; they come with the search results;
* collections and embargoes: embedded in the same search results (embed=owningCollection,
  embed=accessStatus), so no request per item;
* drafts, review queue and tasks: the supervision and workflowAdmin discovery configurations
  and the workspace/workflow/task endpoints.

Usage (views, downloads, countries) only comes in when Atmire's Content and Usage Analysis
module is enabled (see cua.py): standard DSpace's REST statistics endpoints only give
all-time totals per object, not a year.

Every request is paced by :class:`.polite.PoliteThrottle` and runs one at a time.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
from rich.console import Console

from dspace_client import DSpaceClient
from dspace_client.exceptions import DSpaceAPIError

from .answers import SavedAnswers, answer_key
from .cua import AVAILABLE, ERROR, ID_CHUNK, Cua
from .model import ItemRef, RepositoryYear, UserYear
from .polite import MAX_PER_MINUTE, MIN_GAP

PAGE = 100
#: Page sizes tried in turn when the server is too slow; each divides the one before, so
#: the read can continue at the same offset after shrinking.
PAGE_SIZES = (100, 50, 25, 5)
#: The year is read in date ranges of at most this many items: paging deep into one long
#: result list gets slower with every page on some servers (the search engine re-sorts all
#: earlier hits for each page), so no request goes further than this into a list.
WINDOW_MAX = 1000
#: Date ranges are not split below this, however many items share it (one batch import).
MIN_WINDOW = timedelta(seconds=1)
#: Waits before retrying a request whose connection was dropped (not a timeout).
RETRY_WAITS = (2, 10, 30, 60)
#: Items read in an earlier run are reused for this long (a rerun after a failure).
CACHE_HOURS = 24
#: Usage look-ups per 100 items of a person (2 tables, ID_CHUNK = 50 ids per request).
USAGE_REQUESTS_PER_PAGE = 4
SUBMITTED = re.compile(
    r"Submitted by (?P<name>.+?) \((?P<email>[^()\s]+@[^()\s]+)\) on (?P<date>\d{4}-\d{2}-\d{2})"
)
APPROVED = re.compile(
    r"Approved for entry into archive by (?P<name>.+?) \((?P<email>[^()\s]+@[^()\s]+)\) "
    r"on (?P<date>\d{4}-\d{2}-\d{2})"
)
NOT_AVAILABLE = (400, 404, 422)
#: Discovery field with each item's access status (DSpace 8+; absent on DSpace 7).
ACCESS_FIELD = "access_status_keyword"


class ScanNotConfirmedError(Exception):
    """A long read of the year's items needs a yes, and nobody could give one."""


def is_timeout(exc: BaseException) -> bool:
    """The server (or a proxy in front of it) gave up, or we stopped waiting."""
    if isinstance(exc, httpx.TimeoutException) or isinstance(exc.__cause__, httpx.TimeoutException):
        return True
    return isinstance(exc, DSpaceAPIError) and exc.status_code in (502, 504)


def is_dropped(exc: BaseException) -> bool:
    """The connection broke (reset, closed without answer): worth another try."""
    cause = exc.__cause__ or exc
    return isinstance(cause, httpx.TransportError) and not isinstance(cause, httpx.TimeoutException)


def item_to_json(item: ScannedItem) -> dict[str, Any]:
    data = asdict(item)
    data["approvers"] = sorted(item.approvers)
    return data


def item_from_json(data: dict[str, Any]) -> ScannedItem:
    data = dict(data)
    data["approvers"] = set(data.get("approvers") or [])
    if data.get("collection"):
        data["collection"] = tuple(data["collection"])
    return ScannedItem(**data)


def parse_stamp(value: str) -> datetime | None:
    """An accession date ("2026-01-12T09:45:00Z") as an aware datetime; None if unreadable."""
    try:
        stamp = datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    return stamp if stamp.tzinfo else stamp.replace(tzinfo=UTC)


def explain(exc: BaseException) -> str:
    """A one-line reason that is never empty (str() of an httpx timeout is "")."""
    cause = exc.__cause__ or exc
    text = str(cause).strip()
    name = type(cause).__name__
    if isinstance(exc, DSpaceAPIError) and exc.status_code:
        return f"HTTP {exc.status_code}"
    return f"{name}: {text}" if text else name


#: Discovery filter for Person profiles; the same field in DSpace 7.6 and 9.
PERSON = "entityType_keyword:Person"


def accessioned_in(year: int) -> str:
    return f"dc.date.accessioned_dt:[{year}-01-01T00:00:00Z TO {year + 1}-01-01T00:00:00Z}}"


def accessioned_between(start: datetime, end: datetime) -> str:
    """Items deposited from ``start`` (inclusive) to ``end`` (exclusive)."""
    fmt_ = "%Y-%m-%dT%H:%M:%SZ"
    return f"dc.date.accessioned_dt:[{start.strftime(fmt_)} TO {end.strftime(fmt_)}}}"


def eperson_name(eperson: dict) -> str:
    """Full name from EPerson metadata, else the ``name`` field (often the email)."""
    md = eperson.get("metadata") or {}

    def first(key: str) -> str:
        values = md.get(key) or []
        return str(values[0].get("value", "")).strip() if values else ""

    full = " ".join(p for p in (first("eperson.firstname"), first("eperson.lastname")) if p)
    return full or str(eperson.get("name") or eperson.get("email") or "Unknown user")


def md_values(obj: dict, key: str) -> list[str]:
    return [str(v.get("value", "")) for v in (obj.get("metadata") or {}).get(key) or []]


def leading_year(value: str) -> int | None:
    m = re.match(r"\s*(\d{4})", value)
    return int(m.group(1)) if m else None


@dataclass
class ScannedItem:
    """What the report needs from one item, parsed from a search result."""

    uuid: str
    title: str
    month: int | None = None  # 0-based month of accession within the year
    submitter: str | None = None  # email, lower case, from provenance
    approvers: set[str] = field(default_factory=set)  # emails that approved it in the year
    collection: tuple[str, str] | None = None  # (uuid, name)
    access: str | None = None  # accessStatus: open.access, embargo, restricted, metadata.only
    embargo_date: str | None = None
    issued: int | None = None  # year of dc.date.issued
    accessioned: list[str] = field(default_factory=list)  # dc.date.accessioned values
    entity: str | None = None  # dspace.entity.type (Person, Publication, ...), if any


def parse_item(obj: dict, year: int) -> ScannedItem:
    item = ScannedItem(uuid=str(obj.get("uuid", "")), title=str(obj.get("name") or "Untitled"))
    months = [
        int(v[5:7]) - 1
        for v in md_values(obj, "dc.date.accessioned")
        if v.startswith(f"{year}-") and v[5:7].isdigit()
    ]
    item.month = min(months) if months else None
    item.accessioned = md_values(obj, "dc.date.accessioned")
    entity = obj.get("entityType") or next(iter(md_values(obj, "dspace.entity.type")), None)
    item.entity = str(entity) if entity else None
    for line in md_values(obj, "dc.description.provenance"):
        sub = SUBMITTED.search(line)
        if sub and item.submitter is None:
            item.submitter = sub.group("email").lower()
        for app in APPROVED.finditer(line):
            if app.group("date").startswith(f"{year}-"):
                item.approvers.add(app.group("email").lower())
    issued = [y for y in (leading_year(v) for v in md_values(obj, "dc.date.issued")) if y]
    item.issued = min(issued) if issued else None
    embedded = obj.get("_embedded") or {}
    coll = embedded.get("owningCollection") or {}
    if coll.get("uuid"):
        item.collection = (str(coll["uuid"]), str(coll.get("name") or "Collection"))
    access = embedded.get("accessStatus") or {}
    item.access = access.get("status")
    item.embargo_date = access.get("embargoDate")
    return item


@dataclass
class YearScan:
    """The year's new items, read in full once per run (shared by every report)."""

    items: list[ScannedItem]
    total: int

    @property
    def capped(self) -> bool:
        return len(self.items) < self.total

    def submitters(self) -> Counter[str]:
        return Counter(i.submitter for i in self.items if i.submitter)

    def approvals(self) -> Counter[str]:
        out: Counter[str] = Counter()
        for i in self.items:
            out.update(i.approvers)
        return out


def ranked(counter: Counter[str]) -> list[tuple[str, int]]:
    return sorted(counter.items(), key=lambda kv: (-kv[1], kv[0]))


class Collector:
    def __init__(
        self,
        client: DSpaceClient,
        *,
        year: int,
        ui_url: str,
        console: Console,
        hint_limit: int = 10,
        list_limit: int = 10,
        access_scan: int = 500,
        scan_limit: int = 20_000,
        usage_item_cap: int | None = None,
        scan_for_users: bool = False,
        user_scan_limit: int = 3000,
        confirm_above: int = 1000,
        assume_yes: bool = False,
        ask: Callable[[str, str | None], str] | None = None,
        cache_path: Path | None = None,
        keep_session: Callable[[bool], Awaitable[None]] | None = None,
        exclude_persons: bool = True,
        answers: SavedAnswers | None = None,
        fresh: bool = False,
        pace: Callable[[httpx.AsyncClient], None] | None = None,
    ) -> None:
        self.client = client
        #: Puts an extra connection under the run's throttle; without it, none is opened.
        self.pace = pace
        #: Every read of earlier runs (24 h), so a rerun only asks for what it lacks.
        self.answers = answers if answers is not None else SavedAnswers(None)
        #: --fresh: ignore saved progress (but save this run's, for the next one).
        self.fresh = fresh
        self._told_reuse = False
        #: Leave Person profiles (dspace.entity.type = Person) out of every item count.
        self.exclude_persons = exclude_persons
        self.persons_total: int | None = None  # Person profiles in the repository, when known
        #: Re-login hook: called before each request (refreshes an ageing session) and with
        #: force=True after a 401, so a run of several hours never loses its login.
        self.keep_session = keep_session
        self.year = year
        self.ui_url = ui_url.rstrip("/")
        self.console = console
        self.hint_limit = hint_limit
        self.list_limit = list_limit
        self.access_scan = access_scan
        self.scan_limit = scan_limit
        self.in_year = accessioned_in(year)
        self._scan: YearScan | None = None
        self._scan_skipped: int | None = None  # items in the year, when the read was skipped
        self._access_indexed: bool | None = None
        self.scan_for_users = scan_for_users
        self.confirm_above = confirm_above
        self.assume_yes = assume_yes
        self.ask = ask  # None when there is no terminal to answer
        self.cache_path = cache_path
        self.user_scan_limit = user_scan_limit
        #: What the run is doing, and its last request: shown when something fails.
        self._step = "starting"
        self.last_request = ""
        self.usage_item_cap = usage_item_cap
        self.cua = Cua(
            self._cua_get,
            year=year,
            item_url=self.item_url,
            describe_file=self.describe_file,
            person_ids=self.person_ids if exclude_persons else None,
            public_request=self._public_get if pace else None,
        )

    @property
    def step(self) -> str:
        """What the run is doing: printed when it starts, shown again if something fails."""
        return self._step

    @step.setter
    def step(self, value: str) -> None:
        if value != self._step and not value.startswith(("reading ", "splitting ")):
            self.console.print(f"  {value[0].upper()}{value[1:]}…")
        self._step = value

    async def fresh_session(self, *, force: bool = False) -> None:
        if self.keep_session is not None:
            await self.keep_session(force)

    # ------------------------------------------------------------------ usage via Atmire CUA

    async def _cua_get(self, endpoint: str, params: dict[str, Any]) -> Any:
        self.last_request = f"GET {endpoint}"
        return await self._send(endpoint, params, "search_items")

    async def _public_get(self, endpoint: str, params: dict[str, Any]) -> Any:
        """One paced GET as an anonymous visitor, saved apart from the logged-in answers."""
        key = "public:" + answer_key(endpoint, params)
        if self.answers.has(key):
            self._tell_reuse()
            return self.answers.get(key)
        assert self.pace is not None
        self.last_request = f"GET {endpoint} (without login)"
        url = f"{self.client.base_url}/server/api/{endpoint}"
        headers = {
            "User-Agent": self.client._http.headers.get("User-Agent", "dspace-python-client")
        }
        try:
            async with httpx.AsyncClient(timeout=self.client.timeout, headers=headers) as visitor:
                self.pace(visitor)
                response = await visitor.get(url, params=params)
        except httpx.RequestError as exc:
            raise DSpaceAPIError(f"GET {url} failed: {exc}") from exc
        if response.status_code != 200:
            error = DSpaceAPIError(
                f"GET {url} failed with status {response.status_code}",
                status_code=response.status_code,
            )
            self.answers.put_error(key, error)
            raise error
        self.answers.put_response(key, response.status_code, response.text)
        return response

    async def usage_status(self) -> str:
        if self.cua.status is None:
            await self.cua.probe()
            self.console.print(f"Usage statistics (Atmire CUA): {self.cua.status}")
            if self.cua.bundle is None and self.cua.status == AVAILABLE:
                self.console.print(
                    "[yellow]  Could not check whether the Usage Analysis bundle is "
                    "enabled; trying its figures anyway.[/yellow]"
                )
        return self.cua.status or ERROR

    async def describe_file(self, uuid: str, count: int) -> ItemRef | None:
        """The file's item and name; None for a file of a Person profile (when left out)."""
        key = f"file:{uuid}"
        if self.answers.has(key):
            self._tell_reuse()
            info = self.answers.get(key) or {}
        else:
            await self.fresh_session()
            try:
                bitstream = await self.client.get_bitstream(uuid)
                item = await self.client.get_bitstream_item(uuid)
                info = {
                    "item": str(item.get("uuid", "")),
                    "title": str(item.get("name") or "Untitled item"),
                    "entity": item.get("entityType"),
                    "file": str(bitstream.get("name") or "file"),
                }
            except DSpaceAPIError:
                info = {"removed": True}
            self.answers.put_value(key, info)
        if info.get("removed"):
            return ItemRef(uuid=uuid, title="A file that has since been removed", count=count)
        if self.exclude_persons and info.get("entity") == "Person":
            return None
        item_uuid = str(info.get("item") or "")
        return ItemRef(
            uuid=item_uuid or uuid,
            title=str(info.get("title") or "Untitled item"),
            url=self.item_url(item_uuid) if item_uuid else None,
            count=count,
            note=str(info.get("file") or "file"),
        )

    async def find_eperson(self, email: str) -> dict | None:
        """The account with this email (None if there is none), remembered for 24 h."""
        key = f"eperson:{email.strip().lower()}"
        if self.answers.has(key):
            self._tell_reuse()
            found: dict | None = self.answers.get(key)
            return found
        await self.fresh_session()
        eperson = await self.client.find_eperson_by_email(email)
        self.answers.put_value(key, eperson or None)
        return eperson or None

    # ------------------------------------------------------------------ REST helpers

    def item_url(self, uuid: str) -> str:
        return f"{self.ui_url}/items/{uuid}"

    async def _send(
        self, endpoint: str, params: dict[str, Any], method_name: str, *, cache: bool = True
    ) -> Any:
        """
        One GET, answered from saved answers when an earlier run (within 24 h) asked the
        same; otherwise sent, and its answer saved.
        """
        key = answer_key(endpoint, params)
        if cache and self.answers.has(key):
            self._tell_reuse()
            return self.answers.get(key)  # raises the saved error, if that was the answer
        try:
            response = await self._fetch(endpoint, params, method_name)
        except DSpaceAPIError as exc:
            if cache:
                self.answers.put_error(key, exc)
            raise
        if cache:
            self.answers.put_response(key, response.status_code, response.text)
        return response

    def _tell_reuse(self) -> None:
        if not self._told_reuse:
            self._told_reuse = True
            self.console.print(
                "  Reusing answers saved by an earlier run (less than 24 hours ago); "
                "use --fresh to ask the server again."
            )

    async def _fetch(self, endpoint: str, params: dict[str, Any], method_name: str) -> Any:
        """One GET; a dropped connection is retried after a pause (10, 30, 60 s)."""
        relogged = False
        for attempt, wait in enumerate((*RETRY_WAITS, None), 1):
            await self.fresh_session()
            try:
                return await self.client._request(
                    "GET", endpoint, params=params, method_name=method_name
                )
            except DSpaceAPIError as exc:
                if exc.status_code == 401 and self.keep_session is not None and not relogged:
                    relogged = True
                    self.console.print("[yellow]  The login expired; logging in again.[/yellow]")
                    await self.fresh_session(force=True)
                    return await self.client._request(
                        "GET", endpoint, params=params, method_name=method_name
                    )
                if wait is None or not is_dropped(exc):
                    raise
                self.console.print(
                    f"[yellow]  The connection dropped ({explain(exc)}); waiting {wait}s and "
                    f"trying again ({attempt} of {len(RETRY_WAITS)}).[/yellow]"
                )
                await asyncio.sleep(wait)
        raise AssertionError("unreachable")

    async def _get(
        self, endpoint: str, params: dict[str, Any], *, cache: bool = True
    ) -> dict | None:
        """GET returning JSON; None when the server does not offer it (400/404/422)."""
        self.last_request = f"GET {endpoint} {params.get('query') or ''}".strip()
        try:
            response = await self._send(endpoint, params, "search_items", cache=cache)
        except DSpaceAPIError as exc:
            if exc.status_code in NOT_AVAILABLE:
                return None
            raise
        if response.status_code == 204 or not response.content:
            return {}
        data: dict = response.json()
        return data

    async def search(
        self,
        query: str,
        *,
        size: int = 1,
        page: int = 0,
        configuration: str | None = None,
        sort: str | None = "dc.date.accessioned,DESC",
        embed: tuple[str, ...] = (),
        dso_type: str | None = "ITEM",
        cache: bool = True,
    ) -> tuple[list[dict], int] | None:
        """(indexable objects, total) of one discovery page; None if not available."""
        if dso_type == "ITEM" and configuration is None:
            query = self.scoped(query)
        params: dict[str, Any] = {"query": query, "size": size, "page": page}
        if configuration:
            params["configuration"] = configuration
        if sort:
            params["sort"] = sort
        if dso_type:
            params["dsoType"] = dso_type
        if embed:
            params["embed"] = list(embed)
        data = await self._get("discover/search/objects", params, cache=cache)
        if data is None:
            return None
        result = (data.get("_embedded") or {}).get("searchResult") or {}
        objects = [
            (o.get("_embedded") or {}).get("indexableObject") or {}
            for o in (result.get("_embedded") or {}).get("objects") or []
        ]
        total = int((result.get("page") or {}).get("totalElements", len(objects)))
        return objects, total

    def scoped(self, query: str) -> str:
        """The query without Person profiles, when those are left out."""
        if not self.exclude_persons or PERSON in query:
            return query
        return f"({query}) AND NOT {PERSON}"

    async def count_persons(self) -> int:
        """Person profiles in the repository (0 when entities are not used)."""
        self.step = "checking for Person profiles"
        self.persons_total = await self.count(PERSON)
        return self.persons_total

    async def person_ids(self, ids: list[str]) -> set[str]:
        """Which of these items are Person profiles (one search)."""
        if not ids:
            return set()
        found = await self.search(
            f"search.resourceid:({' OR '.join(ids)}) AND {PERSON}", size=len(ids), sort=None
        )
        return {str(o.get("uuid")) for o in (found[0] if found else [])}

    async def count(self, query: str, **kwargs: Any) -> int:
        found = await self.search(query, size=1, sort=None, **kwargs)
        return found[1] if found else 0

    async def facet(self, name: str, query: str, size: int = 5) -> list[tuple[str, int]]:
        data = await self._get(
            f"discover/facets/{name}", {"query": self.scoped(query), "size": size}
        )
        values = ((data or {}).get("_embedded") or {}).get("values") or []
        return [(str(v.get("label")), int(v.get("count", 0))) for v in values][:size]

    async def rest_page(
        self, endpoint: str, key: str, params: dict[str, Any], method_name: str, size: int
    ) -> tuple[list[dict], int]:
        """First ``size`` objects of a HAL list plus its total, in one request."""
        self.last_request = f"GET {endpoint}"
        try:
            response = await self._send(
                endpoint, {**params, "page": 0, "size": max(size, 1)}, method_name
            )
        except DSpaceAPIError as exc:
            if exc.status_code in (403, 404):
                return [], 0
            raise
        if response.status_code == 204 or not response.content:
            return [], 0
        data = response.json()
        objs = list((data.get("_embedded") or {}).get(key) or [])
        total = int((data.get("page") or {}).get("totalElements", len(objs)))
        return objs[:size], total

    async def read_items(
        self,
        query: str,
        cap: int,
        *,
        embed: tuple[str, ...] = ("owningCollection",),
        label: str | None = None,
        after_first: Callable[[int, int, float, int], Awaitable[int]] | None = None,
        cache: bool = True,
    ) -> tuple[list[ScannedItem], int]:
        """
        Page through matching items, newest first. Pages shrink (100, 50, 25, 5) when the
        server times out, instead of giving up or hammering it. With a ``label``, progress
        is printed. Keep result lists short (see WINDOW_MAX): deep pages get slow.
        """
        items: list[ScannedItem] = []
        total = 0
        offset = 0
        sizes = list(PAGE_SIZES)
        last_print = 0.0
        while len(items) < cap:
            size = sizes[0]
            if label:
                self.step = f"reading {label} (items {offset + 1:,} to {offset + size:,})"
            started = time.perf_counter()
            try:
                found = await self.search(
                    query, size=size, page=offset // size, embed=embed, cache=cache
                )
            except DSpaceAPIError as exc:
                if not is_timeout(exc) or len(sizes) == 1:
                    raise
                sizes.pop(0)
                self.console.print(
                    f"[yellow]  No answer for {size} items at once ({explain(exc)}); "
                    f"asking for {sizes[0]} at a time.[/yellow]"
                )
                continue
            took = time.perf_counter() - started
            if not found:
                break
            objects, total = found
            items += [parse_item(o, self.year) for o in objects]
            # A page can hold fewer than `size` objects when the search index lists items the
            # server then leaves out (stale or unreadable entries): move on by whole pages,
            # or the rest of the list would be skipped.
            offset += size
            done = not objects or offset >= total
            if label and (done or time.perf_counter() - last_print > 30):
                last_print = time.perf_counter()
                self.console.print(
                    f"  {label}: {min(offset, total, cap):,} of {min(total, cap):,} "
                    f"(last {len(objects)} took {took:.1f}s)"
                )
            if done:
                break
            if after_first is not None:
                cap = await after_first(len(items), total, took, size)
                after_first = None
        return items[:cap], total

    async def access_indexed(self) -> bool:
        """Does the search index hold each item's access status (DSpace 8+)?"""
        if self._access_indexed is None:
            self._access_indexed = await self.count(f"{ACCESS_FIELD}:*") > 0
        return self._access_indexed

    # ------------------------------------------------------------------ the year

    async def year_scan(self) -> YearScan:
        """
        Every item deposited in the year, read once per run (provenance gives depositors and
        approvers, which no search facet offers). Only the owning collection is embedded.
        """
        if self._scan is None:
            total = await self.count(self.in_year)
            items = await self.read_year(total)  # says how much it can reuse and has to read
            self._scan = YearScan(items, total)
        return self._scan

    async def date_ranges(
        self,
        total: int,
        extra: str = "",
    ) -> list[tuple[datetime, datetime, int]]:
        """
        Split the year into date ranges of at most WINDOW_MAX items, newest
        first, using cheap count queries (no item is read twice, no page goes deep).
        ``extra`` narrows every count (e.g. " AND submitter_authority:...").
        """
        start = datetime(self.year, 1, 1, tzinfo=UTC)
        end = datetime(self.year + 1, 1, 1, tzinfo=UTC)
        out: list[tuple[datetime, datetime, int]] = []
        todo = [(start, end, total)]  # a stack: the newest range is popped first
        while todo:
            a, b, n = todo.pop()
            if n == 0:
                continue
            if n <= WINDOW_MAX or b - a <= MIN_WINDOW:
                out.append((a, b, n))
                continue
            mid = a + (b - a) / 2
            mid = mid.replace(microsecond=0)
            self.step = f"splitting into date ranges ({a:%d %b %Y} to {b:%d %b %Y})"
            older = await self.count(accessioned_between(a, mid) + extra)
            # Count the newer half too: an item can have several accession dates, so
            # n - older is not always right.
            newer = await self.count(accessioned_between(mid, b) + extra)
            todo += [(a, mid, older), (mid, b, newer)]
        return out

    def _load_cache(self) -> dict[str, Any]:
        """
        Progress saved by earlier runs (within CACHE_HOURS): every item read, with its
        accession dates and entity type, and the date ranges that were read in full
        (marked with whether Person profiles were part of that read). A run with other
        settings or other date ranges can still reuse it.
        """
        empty: dict[str, Any] = {"items": {}, "covered": [], "legacy": {}}
        if self.fresh or self.cache_path is None or not self.cache_path.exists():
            return empty
        try:
            data = json.loads(self.cache_path.read_text(encoding="utf-8"))
            age = time.time() - float(data.get("saved", 0))
            if data.get("year") != self.year or age > CACHE_HOURS * 3600:
                return empty
            return {
                "items": dict(data.get("items") or {}),
                "covered": list(data.get("covered") or []),
                # Saved by an older version: whole date ranges, reused on an exact match.
                "legacy": dict(data.get("ranges") or {}),
            }
        except (OSError, ValueError, TypeError, AttributeError):
            return empty

    def _save_cache(self, cache: dict[str, Any]) -> None:
        if self.cache_path is None:
            return
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.cache_path.with_suffix(".tmp")
        payload = {
            "year": self.year,
            "saved": time.time(),
            "items": cache["items"],
            "covered": cache["covered"],
            "ranges": cache["legacy"],
        }
        tmp.write_text(json.dumps(payload), encoding="utf-8")
        tmp.replace(self.cache_path)

    def _covered_until(self, cache: dict[str, Any], a: datetime) -> datetime:
        """How far from ``a`` the saved progress covers the year without a gap."""
        # Reads that left Person profiles out cannot stand in for a run that counts them.
        spans = sorted(
            (parse_stamp(c["start"]), parse_stamp(c["end"]))
            for c in cache["covered"]
            if c.get("persons") or self.exclude_persons
        )
        reach = a
        for start, end in spans:
            if start is None or end is None or start > reach:
                continue
            reach = max(reach, end)
        return reach

    def saved_year_complete(self) -> bool:
        """Did an earlier run (within CACHE_HOURS) read the whole year? Then reusing it is free."""
        cache = self._load_cache()
        if not cache["covered"]:
            return False
        start = datetime(self.year, 1, 1, tzinfo=UTC)
        return self._covered_until(cache, start) >= datetime(self.year + 1, 1, 1, tzinfo=UTC)

    def _from_cache(
        self, cache: dict[str, Any], a: datetime, b: datetime, n: int
    ) -> list[ScannedItem] | None:
        """The items of [a, b) from saved progress, if it covers that range completely."""
        legacy = cache["legacy"].get(f"{a:%Y-%m-%dT%H:%M:%S}|{b:%Y-%m-%dT%H:%M:%S}")
        if legacy and legacy.get("n") == n:
            return [item_from_json(d) for d in legacy["items"]]
        if self._covered_until(cache, a) < b:
            return None
        found = []
        for data in cache["items"].values():
            if self.exclude_persons and data.get("entity") == "Person":
                continue
            stamps = [parse_stamp(v) for v in data.get("accessioned") or []]
            if any(s is not None and a <= s < b for s in stamps):
                found.append(item_from_json(data))
        return found if len(found) == n else None

    async def read_year(self, total: int) -> list[ScannedItem]:
        items: list[ScannedItem] = []
        cap = min(total, self.scan_limit)
        ranges = await self.date_ranges(total)
        cache = self._load_cache()
        reusable: dict[tuple[datetime, datetime], list[ScannedItem]] = {}
        for a, b, n in ranges:
            hit = self._from_cache(cache, a, b, n)
            if hit is not None:
                reusable[(a, b)] = hit
        reused = sum(len(v) for v in reusable.values())
        saved = len(cache["items"]) + sum(
            len(r.get("items") or []) for r in cache["legacy"].values()
        )
        # Only what is not saved yet costs requests (pages of PAGE items).
        to_read = max(0, min(total, self.scan_limit) - reused)
        requests = -(-to_read // PAGE)
        head = f"The {total:,} items deposited in {self.year}: "
        if reused and not to_read:
            self.console.print(
                head + f"all {reused:,} saved by an earlier run (less than {CACHE_HOURS} hours "
                "ago), so no requests are needed. Use --fresh to read them again."
            )
        elif reused:
            self.console.print(
                head + f"{reused:,} saved by an earlier run (less than {CACHE_HOURS} hours "
                f"ago); reading the other {to_read:,} takes about {requests} "
                f"request{'s' if requests != 1 else ''}."
            )
        else:
            self.console.print(
                head + f"reading them takes about {requests} request{'s' if requests != 1 else ''}"
                f", in date ranges of at most {WINDOW_MAX:,} items…"
            )
            if saved:
                self.console.print(
                    f"[yellow]Saved progress from an earlier run ({saved:,} items) does not "
                    "fit this run: the items changed since, or it was read with other settings "
                    "(such as Person profiles counted or left out).[/yellow]"
                )
        must_ask = total - reused > self.confirm_above
        label = f"items deposited in {self.year}"
        last_print = time.perf_counter()

        for a, b, n in ranges:
            if len(items) >= cap:
                break
            if (a, b) in reusable:
                items += reusable[(a, b)][: cap - len(items)]
                continue

            async def first_page(read: int, _n: int, took: float, size: int) -> int:
                nonlocal cap, must_ask
                if must_ask:
                    must_ask = False
                    cap = min(
                        cap, await self.confirm_long_read(len(items) + read, total, took, size)
                    )
                return cap - len(items)

            self.step = f"reading {label} ({a:%d %b} to {b - timedelta(seconds=1):%d %b})"
            started = time.perf_counter()
            room = cap - len(items)
            found, _ = await self.read_items(
                # The year's items have their own cache (below), not the saved answers.
                accessioned_between(a, b),
                room,
                after_first=first_page,
                cache=False,
            )
            items += found
            if len(found) >= n or len(found) < cap - (len(items) - len(found)):  # whole range
                for i in found:
                    cache["items"][i.uuid] = item_to_json(i)
                cache["covered"].append(
                    {
                        "start": f"{a:%Y-%m-%dT%H:%M:%SZ}",
                        "end": f"{b:%Y-%m-%dT%H:%M:%SZ}",
                        "persons": not self.exclude_persons,
                    }
                )
                self._save_cache(cache)
            if must_ask and len(items) < cap:  # a short range: ask after it instead
                pages = max(1, -(-len(found) // PAGE))
                took = (time.perf_counter() - started) / pages
                must_ask = False
                cap = min(
                    cap,
                    await self.confirm_long_read(len(items), total, took, PAGE, timed=len(found)),
                )
            now = time.perf_counter()
            if now - last_print > 30 or len(items) >= cap or (a, b, n) == ranges[-1]:
                last_print = now
                self.console.print(
                    f"  {label}: {min(len(items), cap):,} of {cap:,} "
                    f"(back to {a:%d %b}; the last {len(found)} took "
                    f"{now - started:.1f}s)"
                )
        if cap >= total and ranges:
            # Read in full: mark the whole year, empty stretches included, as covered, so a
            # later run can tell the saved year is complete.
            cache["covered"].append(
                {
                    "start": f"{datetime(self.year, 1, 1, tzinfo=UTC):%Y-%m-%dT%H:%M:%SZ}",
                    "end": f"{datetime(self.year + 1, 1, 1, tzinfo=UTC):%Y-%m-%dT%H:%M:%SZ}",
                    "persons": not self.exclude_persons,
                }
            )
            self._save_cache(cache)
        seen: set[str] = set()
        unique = [i for i in items if not (i.uuid in seen or seen.add(i.uuid))]
        return unique[:cap]

    async def confirm_long_read(
        self, read: int, total: int, took: float, size: int, timed: int | None = None
    ) -> int:
        """
        After the first page of a big year: estimate the time at this server's pace and ask
        before going on. Returns how many items to read in all.
        """
        return await self.confirm_read(
            read,
            total,
            took,
            size,
            timed=timed,
            limit=self.scan_limit,
            headline=f"{total:,} items were deposited in {self.year}.",
            purpose="This full read is what gives approvals, the hall of fame and the busiest "
            "collections.",
            refuse=f"{total:,} items in {self.year} need a confirmation, and there is no terminal "
            "to answer. Run again with --yes, or limit the read with --scan-limit.",
        )

    async def confirm_read(
        self,
        read: int,
        total: int,
        took: float,
        size: int,
        *,
        headline: str,
        purpose: str,
        refuse: str,
        limit: int | None = None,
        timed: int | None = None,
        extra_per_page: int = 0,
    ) -> int:
        """
        After the first page of a long read: estimate the time at this server's pace and ask
        before going on. Returns how many items to read in all. extra_per_page: further
        requests each page of items brings (usage look-ups).
        """
        limit = total if limit is None else limit
        target = min(total, limit)
        requests = -(-(target - read) // size) * (1 + extra_per_page)
        low = requests * max(took + MIN_GAP, 60 / MAX_PER_MINUTE) / 60
        estimate = (
            f"about {requests:,} more requests; at this server's pace (the first "
            f"{timed or size} items took {took:.1f}s) roughly {max(low, 1):.0f} to {max(low * 2, 2):.0f} minutes"
        )
        self.console.print(
            f"[bold yellow]{headline} Reading them all means {estimate}.[/bold yellow]\n"
            f"{purpose} Everything is read-only and paced, but it keeps the server busy.\n"
            "  [bold]1[/bold] read them all\n"
            "  [bold]2[/bold] read only the newest ones (you choose how many)\n"
            f"  [bold]3[/bold] stop here and use the {read:,} already read"
        )
        if self.assume_yes:
            self.console.print("Reading them all (--yes).")
            return limit
        if self.ask is None:
            raise ScanNotConfirmedError(refuse)
        choice = self.ask("Choice", "1")
        if choice == "2":
            n = self.ask("How many of the newest items?", "1000")
            try:
                return max(read, int(n.replace(",", "")))
            except ValueError:
                return max(read, 1000)
        if choice == "3":
            return read
        return limit

    async def read_ranged(
        self,
        extra: str,
        total: int,
        *,
        label: str,
        headline: str,
        purpose: str,
        extra_per_page: int = 0,
    ) -> list[ScannedItem]:
        """
        Every item matching ``extra`` deposited in the year, newest first, in date ranges of
        at most WINDOW_MAX items so no page goes deep. Asks before reading more than
        confirm_above items. Answers are saved for reruns.
        """
        limit = total
        if not limit:
            return []
        ranges = await self.date_ranges(total, extra=extra)
        must_ask = total > self.confirm_above
        items: list[ScannedItem] = []
        last_print = time.perf_counter()
        refuse = (
            f"{headline} Reading them all needs a confirmation, and there is no terminal to "
            "answer. Run again with --yes."
        )

        async def ask(read: int, took: float, size: int, timed: int | None = None) -> int:
            return await self.confirm_read(
                read,
                total,
                took,
                size,
                headline=headline,
                purpose=purpose,
                refuse=refuse,
                limit=limit,
                timed=timed,
                extra_per_page=extra_per_page,
            )

        for a, b, n in ranges:
            if len(items) >= limit:
                break

            async def first_page(read: int, _total: int, took: float, size: int) -> int:
                nonlocal limit, must_ask
                if must_ask:
                    must_ask = False
                    limit = min(limit, await ask(len(items) + read, took, size))
                return limit - len(items)

            self.step = f"reading {label} ({a:%d %b %Y} to {b - timedelta(seconds=1):%d %b %Y})"
            started = time.perf_counter()
            found, _ = await self.read_items(
                accessioned_between(a, b) + extra,
                limit - len(items),
                embed=("owningCollection",),
                after_first=first_page,
            )
            items += found
            if must_ask and len(items) < limit:  # a short range: ask after it instead
                pages = max(1, -(-len(found) // PAGE))
                took = (time.perf_counter() - started) / pages
                must_ask = False
                limit = min(limit, await ask(len(items), took, PAGE, timed=len(found)))
            now = time.perf_counter()
            if now - last_print > 30 or len(items) >= limit or (a, b, n) == ranges[-1]:
                last_print = now
                self.console.print(f"  {label}: {min(len(items), limit):,} of {limit:,}")
        seen: set[str] = set()
        unique = []
        for i in items:
            if i.uuid not in seen:
                seen.add(i.uuid)
                unique.append(i)
        return unique[:limit]

    async def user_scan(self) -> YearScan | None:
        """
        The year scan for a user report: only worth it when the year is small, or when it
        is shared by several reports (users-file). Otherwise approvals and the depositor
        ranking are left out, and the report says so.
        """
        if self._scan is not None:
            return self._scan
        if self._scan_skipped is not None:
            return None
        total = await self.count(self.in_year)
        if self.saved_year_complete():
            self.console.print(
                f"The repository's {self.year} items were read by an earlier run: they give "
                "approvals, the depositor ranking and this account's own items."
            )
            return await self.year_scan()
        if self.scan_for_users or total <= self.user_scan_limit:
            return await self.year_scan()
        self._scan_skipped = total
        self.console.print(
            f"Not reading all {total:,} items deposited in {self.year}: that is only "
            "needed for approval counts and the depositor ranking (use --full-scan to "
            "include them)."
        )
        return None

    def scan_notes(self) -> list[str]:
        notes: list[str] = []
        scan = self._scan
        if self._scan_skipped is not None:
            notes.append(
                f"Approvals and the depositor ranking are left out: they need all "
                f"{self._scan_skipped:,} items deposited in {self.year} to be read."
            )
        if self.exclude_persons and self.persons_total:
            note = (
                f"Person profiles ({self.persons_total:,}) are left out of the item counts and "
                "lists."
            )
            if self.cua.status == AVAILABLE:
                note += " Total views and downloads still include visits to profile pages."
            notes.append(note)
        elif self.persons_total:
            notes.append(
                f"Person profiles ({self.persons_total:,}) are included in the item counts "
                "and lists."
            )
        if scan is None:
            return notes
        if scan.capped:
            notes.append(
                f"Depositor, approval and collection figures are based on the {len(scan.items):,} most "
                f"recent of the {scan.total:,} items deposited in {self.year}."
            )
        if scan.items and not scan.submitters():
            notes.append(
                "The items carry no submitter details in their provenance, so depositors "
                "could not be ranked."
            )
        return notes

    def oldest(self, items: list[ScannedItem]) -> ItemRef | None:
        dated = [i for i in items if i.issued]
        if not dated:
            return None
        best = min(dated, key=lambda i: (i.issued or 0, i.title))
        return ItemRef(best.uuid, best.title, self.item_url(best.uuid), count=best.issued or 0)

    def top_collections(self, items: list[ScannedItem], limit: int) -> tuple[list[ItemRef], int]:
        counts: Counter[tuple[str, str]] = Counter(i.collection for i in items if i.collection)
        order = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0][1]))[:limit]
        refs = [
            ItemRef(uuid, name, f"{self.ui_url}/collections/{uuid}", count=n)
            for (uuid, name), n in order
        ]
        return refs, len(counts)

    async def monthly(self, items: list[ScannedItem], total: int, extra: str = "") -> list[int]:
        """Deposits per month: from the items read, or 12 counts when there were too many."""
        if len(items) >= total:
            months = [0] * 12
            for i in items:
                if i.month is not None:
                    months[i.month] += 1
            return months
        out = []
        for m in range(12):
            start = f"{self.year}-{m + 1:02d}-01T00:00:00Z"
            end = (
                f"{self.year}-{m + 2:02d}-01T00:00:00Z"
                if m < 11
                else f"{self.year + 1}-01-01T00:00:00Z"
            )
            out.append(await self.count(f"dc.date.accessioned_dt:[{start} TO {end}}}{extra}"))
        return out

    # ------------------------------------------------------------------ openness

    async def openness(self, uid: str) -> tuple[list[ItemRef], int, int | None]:
        """
        A person's live items without files, or with embargoed files.
        Returns (listed items, total, checked): ``checked`` is set when only the newest
        items with files could be checked for embargoes (DSpace 7), making ``total`` a
        lower bound.
        """
        self.step = "looking for items without files or under embargo"
        refs: list[ItemRef] = []
        found = await self.search(
            f"submitter_authority:{uid} AND has_content_in_original_bundle:false",
            size=self.hint_limit,
        )
        objects, total = found or ([], 0)
        for o in objects:
            uuid = str(o.get("uuid", ""))
            title = str(o.get("name") or "Untitled")
            refs.append(ItemRef(uuid, title, self.item_url(uuid), note="no files attached"))

        def add_embargoed(items: list[ScannedItem]) -> None:
            for i in items:
                if i.access == "embargo" and len(refs) < self.hint_limit:
                    note = (
                        f"embargoed until {i.embargo_date}" if i.embargo_date else "under embargo"
                    )
                    refs.append(ItemRef(i.uuid, i.title, self.item_url(i.uuid), note=note))

        if await self.access_indexed():
            query = f"submitter_authority:{uid} AND {ACCESS_FIELD}:embargo"
            room = max(self.hint_limit - len(refs), 1)
            shown, embargoed = await self.read_items(query, room, embed=("accessStatus",))
            add_embargoed(shown)
            return refs, total + embargoed, None
        with_files, files_total = await self.read_items(
            f"submitter_authority:{uid} AND has_content_in_original_bundle:true",
            self.access_scan,
            embed=("accessStatus",),
            label="checking embargoes",
        )
        add_embargoed(with_files)
        total += sum(1 for i in with_files if i.access == "embargo")
        checked = len(with_files) if len(with_files) < files_total else None
        return refs, total, checked

    # ------------------------------------------------------------------ user

    async def user_year(self, eperson: dict, *, light: bool = False) -> UserYear:
        """
        Everything about one account. ``light`` (used for the repository's top users)
        fetches totals only: no listings.
        """
        uid = str(eperson["uuid"])
        email = str(eperson.get("email") or "").lower()
        user = UserYear(email=email, name=eperson_name(eperson), uuid=uid, year=self.year)
        self.step = f"collecting the year of {email}"
        scan = self._scan if light else await self.user_scan()
        user.approvals = scan.approvals().get(email, 0) if scan else 0
        mine = f"submitter_authority:{uid} AND {self.in_year}"
        if light:
            user.deposited = await self.count(mine)
        else:
            user.usage_status = await self.usage_status()
            items, user.deposited = await self.user_items(
                uid, email, scan, usage=user.usage_status == AVAILABLE
            )
            if len(items) < user.deposited:
                user.items_read = len(items)
                user.notes.append(
                    f"Collections and the oldest work are based on the {len(items):,} most "
                    f"recent of your {user.deposited:,} deposits in {self.year}."
                )
            user.monthly_deposited = await self.monthly(
                items, user.deposited, f" AND submitter_authority:{uid}"
            )
            user.collections, user.collections_total = self.top_collections(items, 5)
            user.oldest = self.oldest(items)
            if user.deposited:
                user.topics = await self.facet("subject", mine, 5)
            user.items_all_time = await self.count(f"submitter_authority:{uid}")
            if scan:
                board = ranked(scan.submitters())
                user.depositors_in_year = len(board)
                emails = [e for e, _ in board]
                if email in emails:
                    user.depositor_rank = emails.index(email) + 1

        size = 1 if light else self.list_limit
        wf, user.in_review_total = await self.rest_page(
            "workflow/workflowitems/search/findBySubmitter",
            "workflowitems",
            {"uuid": uid, "embed": "item"},
            "iter_workflow_items",
            size,
        )
        ws, user.drafts_total = await self.rest_page(
            "submission/workspaceitems/search/findBySubmitter",
            "workspaceitems",
            {"uuid": uid, "embed": "item"},
            "iter_workspace_items",
            size,
        )
        pool, pool_total = await self.rest_page(
            "workflow/pooltasks/search/findByUser",
            "pooltasks",
            {"uuid": uid, "embed": "workflowitem/item"},
            "iter_pool_tasks",
            size,
        )
        claimed, claimed_total = await self.rest_page(
            "workflow/claimedtasks/search/findByUser",
            "claimedtasks",
            {"uuid": uid, "embed": "workflowitem/item"},
            "iter_claimed_tasks",
            size,
        )
        user.tasks_total = pool_total + claimed_total
        if not light:
            user.in_review_now = [self._inprogress_ref(o, "waiting for review") for o in wf]
            user.drafts = [self._inprogress_ref(o, "draft") for o in ws]
            user.tasks = [self._task_ref(o, "claimed by you") for o in claimed] + [
                self._task_ref(o, "in your pool") for o in pool
            ]
            user.tasks = user.tasks[: self.list_limit]
            user.openness, user.openness_total, user.openness_scanned = await self.openness(uid)
            self.step = f"reading usage statistics for {email}"
            if user.usage_status == AVAILABLE and items:
                # Only the year's deposits: someone with decades of submissions would
                # otherwise need thousands of requests.
                titles = {i.uuid: i.title for i in items[: self.usage_item_cap]}
                requests = 2 * -(-len(titles) // ID_CHUNK)
                minutes = requests / MAX_PER_MINUTE
                self.console.print(
                    f"Looking up views and downloads of the items deposited in {self.year} "
                    f"({len(titles):,}): {requests:,} requests"
                    + (f", at least {minutes:.0f} minutes." if minutes >= 2 else ".")
                )
                user.usage = await self.cua.items(list(titles), titles)
                if user.usage is not None:
                    user.usage.items_covered = len(titles) if len(titles) < user.deposited else None
                else:
                    user.usage_status = ERROR
            user.usage_detail = self.cua.detail
        return user

    async def user_items(
        self, uid: str, email: str, scan: YearScan | None, *, usage: bool = False
    ) -> tuple[list[ScannedItem], int]:
        """
        This account's items deposited in the year, and how many there are. Taken from the
        year's items when those were read (no requests), if the numbers match the server's;
        otherwise read in date ranges, asking first when there are many. ``usage``: views and
        downloads are looked up afterwards, so the time estimate includes that.
        """
        mine = f"submitter_authority:{uid} AND {self.in_year}"
        total = await self.count(mine)
        if scan is not None and not scan.capped:
            own = [i for i in scan.items if i.submitter == email]
            if len(own) == total:
                self.console.print(
                    f"This account's {total:,} items deposited in {self.year}: taken from the "
                    "repository's items already read, so no requests are needed."
                )
                return own, total
            self.console.print(
                f"This account's items: the year's items name {len(own):,} with this email as "
                f"submitter, the server counts {total:,}; reading them from the server instead."
            )
        if not total:
            return [], 0
        pages = -(-total // PAGE)
        self.console.print(
            f"This account's {total:,} items deposited in {self.year}: reading them takes about "
            f"{pages} request{'s' if pages != 1 else ''}…"
        )
        items = await self.read_ranged(
            f" AND submitter_authority:{uid}",
            total,
            label=f"items {email} deposited in {self.year}",
            headline=f"{email} deposited {total:,} items in {self.year}.",
            purpose="Reading them all gives this person's collections and oldest work"
            + (", and the views and downloads of each item." if usage else "."),
            extra_per_page=USAGE_REQUESTS_PER_PAGE if usage and not self.usage_item_cap else 0,
        )
        return items, total

    def _inprogress_ref(self, obj: dict, label: str) -> ItemRef:
        item = (obj.get("_embedded") or {}).get("item") or {}
        # The submission's own lastModified is the time of the request on some versions;
        # the item's is the real last change.
        modified = str(item.get("lastModified") or "")[:10]
        note = f"{label}, last changed {modified}" if modified else label
        kind = "workspaceitems" if obj.get("type") == "workspaceitem" else "workflowitems"
        url = f"{self.ui_url}/{kind}/{obj['id']}/edit" if obj.get("id") is not None else None
        return ItemRef(
            url=url,
            uuid=str(item.get("uuid", "")),
            title=str(item.get("name") or "Untitled submission"),
            note=note,
        )

    def _task_ref(self, obj: dict, label: str) -> ItemRef:
        wfi = (obj.get("_embedded") or {}).get("workflowitem") or {}
        item = (wfi.get("_embedded") or {}).get("item") or {}
        return ItemRef(
            url=f"{self.ui_url}/mydspace?configuration=workflow",
            uuid=str(item.get("uuid", "")),
            title=str(item.get("name") or "Untitled submission"),
            note=label,
        )

    # ------------------------------------------------------------------ repository

    async def embargoed_in_year(self) -> tuple[int, int | None]:
        """
        New items under embargo, and how many were checked (None: all of them).
        DSpace 8+: one search query. DSpace 7: the newest ``access_scan`` items with files,
        each with its access status (the search index there has no such field).
        """
        self.step = "counting embargoed new items"
        if await self.access_indexed():
            return await self.count(f"{self.in_year} AND {ACCESS_FIELD}:embargo"), None
        items, total = await self.read_items(
            f"{self.in_year} AND has_content_in_original_bundle:true",
            self.access_scan,
            embed=("accessStatus",),
            label="checking embargoes",
        )
        embargoed = sum(1 for i in items if i.access == "embargo")
        return embargoed, (len(items) if len(items) < total else None)

    async def repository_year(self, root: dict, top_n: int) -> RepositoryYear:
        repo = RepositoryYear(
            name=str(root.get("dspaceName") or "Your repository"),
            url=self.ui_url,
            year=self.year,
            dspace_version=str(root.get("dspaceVersion") or "") or None,
        )
        self.step = "counting the repository's items"
        repo.items_live = await self.count("*:*")
        scan = await self.year_scan()
        self.step = "summarising the year"
        repo.new_items = scan.total
        repo.scanned = len(scan.items)
        repo.monthly_new = await self.monthly(scan.items, scan.total)
        repo.top_collections, repo.collections_grown = self.top_collections(scan.items, 5)
        repo.oldest = self.oldest(scan.items)
        repo.new_embargoed, repo.embargo_checked = await self.embargoed_in_year()
        repo.new_without_files = await self.count(
            f"{self.in_year} AND has_content_in_original_bundle:false"
        )
        if repo.new_items:
            repo.topics = await self.facet("subject", self.in_year, 5)
            repo.authors = await self.facet("author", self.in_year, 5)

        approvals = scan.approvals()
        repo.approvals = sum(1 for i in scan.items if i.approvers)
        repo.approvers = len(approvals)
        submitters = scan.submitters()
        repo.active_depositors = len(submitters)

        drafts = await self.search("*:*", configuration="supervision", sort=None, dso_type=None)
        if drafts is not None:
            repo.drafts_total = drafts[1]
            repo.drafts_stale = await self.count(
                "lastModified:[* TO NOW-6MONTHS]", configuration="supervision", dso_type=None
            )
        else:
            _, repo.drafts_total = await self.rest_page(
                "submission/workspaceitems", "workspaceitems", {}, "iter_workspace_items", 1
            )
        backlog = await self.search("*:*", configuration="workflowAdmin", sort=None, dso_type=None)
        if backlog is not None:
            repo.review_backlog = backlog[1]
        else:
            _, repo.review_backlog = await self.rest_page(
                "workflow/workflowitems", "workflowitems", {}, "iter_workflow_items", 1
            )

        self.step = "reading usage statistics"
        repo.usage_status = await self.usage_status()
        if repo.usage_status == AVAILABLE:
            repo.usage = await self.cua.repository()
            if repo.usage is None:
                repo.usage_status = ERROR
        repo.usage_detail = self.cua.detail

        # Most active people: deposits plus approvals in the year, by email.
        score: Counter[str] = Counter()
        for email, n in submitters.items():
            score[email] += n
        for email, n in approvals.items():
            score[email] += n
        self.step = "collecting the top users"
        for email, _ in ranked(score)[:top_n]:
            eperson = await self.find_eperson(email)
            if not eperson:
                continue  # account deleted or renamed since
            self.console.print(f"  top user: {email}")
            repo.top_users.append(await self.user_year(eperson, light=True))
        # Order the table by the figures it shows (deposits from the submitter field can
        # differ from the provenance used to pick the people).
        repo.top_users.sort(key=lambda u: -(u.deposited + (u.approvals or 0)))
        return repo
