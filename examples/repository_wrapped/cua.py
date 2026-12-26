"""
Year-scoped usage from Atmire's Content and Usage Analysis (CUA) module, when it is enabled.

Standard DSpace has no REST endpoint for usage in a given year. CUA does:
``/api/statistics/usagestatisticstables/search/{dso,date,visitors}``, admin only (or the
group in ``atmire-cua.statistics.permissions.group``). Checked against CUA 5.1.5 for DSpace
7.6 and 9.0, whose API is identical. Parameters used:

* ``rowType``: ``item`` / ``bitstream`` (search/dso), ``Year-Month`` (search/date),
  ``countryCode`` (search/visitors);
* filters ``f.data.type=item`` (views) or ``bitstream`` (downloads),
  ``f.visitor.isBot=false``, ``f.visitor.isInternal=false``,
  ``f.date.Year-Month=2026-01 TO 2026-12``, ``f.dso.item=<uuid>||<uuid>...``;
* ``group.type=date.Year-Month`` with ``group.start``/``group.end`` for month columns.

Whether the Usage Analysis bundle is enabled shows in the reports the repository offers its
visitors: with the bundle, the Site has a page of standalone reports
(``statlets/search/object?position=standAloneSite``); without it that list is empty. The check
asks this as an anonymous visitor.

The response of the tables holds ``rowHeaders`` (headerId, headerName), ``columnHeaders`` and
``statisticsRows[rowId].columnValues[columnId]``.
"""

from __future__ import annotations

import base64
import re
from collections import Counter
from collections.abc import Awaitable, Callable
from typing import Any

from dspace_client.exceptions import DSpaceAPIError

from .model import ItemRef, Usage

CONFIG = "statistics/usagestatisticstablesearchlists/config"
TABLES = "statistics/usagestatisticstables/search/"
SITES = "core/sites"
#: The reports a repository shows its visitors; the UI builds its statistics page from this.
STATLETS = "statistics/statlets/search/object"
SITE_REPORTS = "standAloneSite"
#: Item ids per request when filtering on a person's items (``||``-joined in the URL).
ID_CHUNK = 50
MONTH = re.compile(r"(\d{4})-(\d{2})")

AVAILABLE = "available"
NOT_INSTALLED = "not_installed"
NOT_ENABLED = "not_enabled"  # the Usage Analysis bundle is not enabled
NO_ACCESS = "no_access"
ERROR = "error"


def month_index(key: str, year: int) -> int | None:
    m = MONTH.search(key or "")
    if not m or int(m.group(1)) != year:
        return None
    return int(m.group(2)) - 1


def country_code(row_id: str, name: str) -> str:
    """
    ISO country code of a visitors row. The module sends row ids as the value in base64
    without padding ("VVM" is "US"); decode it, else fall back to the name.
    """
    for candidate in (name, row_id):
        if len(candidate) == 2 and candidate.isalpha() and candidate.isupper():
            return candidate
    try:
        decoded = base64.b64decode(row_id + "=" * (-len(row_id) % 4), validate=True).decode()
    except (ValueError, UnicodeDecodeError):
        return name or row_id
    if len(decoded) == 2 and decoded.isalpha() and decoded.isupper():
        return decoded
    return name or row_id


def rows_of(table: dict) -> list[tuple[str, str, dict[str, int]]]:
    """(row id, row name, {column id: count}) in the order the server returned."""
    values = table.get("statisticsRows") or {}
    out = []
    for header in table.get("rowHeaders") or []:
        rid = str(header.get("headerId", ""))
        columns = (values.get(rid) or {}).get("columnValues") or {}
        out.append(
            (
                rid,
                str(header.get("headerName") or rid),
                {k: int(v or 0) for k, v in columns.items()},
            )
        )
    return out


class Cua:
    def __init__(
        self,
        request: Callable[[str, dict[str, Any]], Awaitable[Any]],
        *,
        year: int,
        item_url: Callable[[str], str],
        describe_file: Callable[[str, int], Awaitable[ItemRef | None]],
        person_ids: Callable[[list[str]], Awaitable[set[str]]] | None = None,
        public_request: Callable[[str, dict[str, Any]], Awaitable[Any]] | None = None,
    ) -> None:
        #: GET without a login: an administrator might be shown more than visitors are.
        self._public_request = public_request
        #: Is the Usage Analysis bundle enabled? None: not checked, or no clear answer.
        self.bundle: bool | None = None
        #: When set, Person profiles are dropped from the most viewed items and files.
        self.person_ids = person_ids
        self._request = request
        self.year = year
        self.item_url = item_url
        self.describe_file = describe_file
        self.status: str | None = None
        self.detail: str | None = None

    # ------------------------------------------------------------------ plumbing

    def _base(self, data_type: str) -> dict[str, Any]:
        return {
            "f.data.type": data_type,
            "f.visitor.isBot": "false",
            "f.visitor.isInternal": "false",
        }

    def _year_filter(self) -> dict[str, str]:
        return {"f.date.Year-Month": f"{self.year}-01 TO {self.year}-12"}

    def _month_group(self) -> dict[str, str]:
        return {
            "group.type": "date.Year-Month",
            "group.start": f"{self.year}-01",
            "group.end": f"{self.year}-12",
        }

    async def _table(self, search: str, params: dict[str, Any]) -> dict:
        response = await self._request(TABLES + search, params)
        data: dict = response.json() if response.content else {}
        return data

    async def probe(self) -> str:
        """Is CUA there, enabled, and may this account use it? Sets status and detail."""
        try:
            await self._request(CONFIG, {})
            self.status = AVAILABLE
        except DSpaceAPIError as exc:
            if exc.status_code == 404:
                self.status = NOT_INSTALLED
            elif exc.status_code in (401, 403):
                self.status = NO_ACCESS
                self.detail = (
                    "the account running the report may not use the usage statistics "
                    "(atmire-cua.statistics.permissions.group)"
                )
            else:
                self.status = ERROR
                self.detail = f"the usage statistics answered with HTTP {exc.status_code}"
        if self.status in (AVAILABLE, NO_ACCESS):
            self.bundle = await self._bundle_enabled()
            if self.bundle is False:
                self.status, self.detail = NOT_ENABLED, None
        return self.status

    async def _bundle_enabled(self) -> bool | None:
        """
        Does the Site have standalone reports for visitors? None when that cannot be told:
        the tables themselves then decide, rather than telling a client with the bundle that
        it is missing.
        """
        if self._public_request is None:
            return None
        try:
            sites = (await self._public_request(SITES, {})).json()
            uri = sites["_embedded"]["sites"][0]["_links"]["self"]["href"]
            reports = await self._public_request(
                STATLETS, {"uri": uri, "position": SITE_REPORTS, "excludePoints": "true"}
            )
            return int(reports.json()["page"]["totalElements"]) > 0
        except (DSpaceAPIError, ValueError, KeyError, IndexError, TypeError):
            return None

    def _fail(self, exc: Exception) -> None:
        self.status = ERROR
        code = getattr(exc, "status_code", None)
        self.detail = f"the usage statistics answered with HTTP {code}" if code else str(exc)[:200]

    # ------------------------------------------------------------------ repository

    async def repository(self, top: int = 5) -> Usage | None:
        if self.status != AVAILABLE:
            return None
        try:
            usage = Usage()
            for data_type, months in (
                ("item", usage.monthly_views),
                ("bitstream", usage.monthly_downloads),
            ):
                table = await self._table(
                    "date",
                    {
                        **self._base(data_type),
                        "rowType": "Year-Month",
                        "start": f"{self.year}-01",
                        "end": f"{self.year}-12",
                        "size": 12,
                    },
                )
                for rid, _name, columns in rows_of(table):
                    m = month_index(rid, self.year)
                    if m is not None:
                        months[m] += sum(columns.values())
            usage.views = sum(usage.monthly_views)
            usage.downloads = sum(usage.monthly_downloads)

            # Profiles can fill most of the top rows: ask for plenty, then drop them.
            wide = 100 if self.person_ids else top
            items = await self._table(
                "dso",
                {**self._base("item"), **self._year_filter(), "rowType": "item", "size": wide},
            )
            rows = [(rid, name, sum(cols.values())) for rid, name, cols in rows_of(items)]
            persons = await self.person_ids([r for r, _, _ in rows]) if self.person_ids else set()
            usage.top_items = [
                ItemRef(rid, name, self.item_url(rid), count=n)
                for rid, name, n in rows
                if n and rid not in persons
            ][:top]
            files = await self._table(
                "dso",
                {
                    **self._base("bitstream"),
                    **self._year_filter(),
                    "rowType": "bitstream",
                    "size": wide,
                },
            )
            for rid, _name, cols in rows_of(files):
                if len(usage.top_files) >= top:
                    break
                if sum(cols.values()):
                    ref = await self.describe_file(rid, sum(cols.values()))
                    if ref is not None:
                        usage.top_files.append(ref)

            countries = await self._table(
                "visitors",
                {
                    **self._base("item||bitstream"),
                    **self._year_filter(),
                    "rowType": "countryCode",
                    "size": 300,
                },
            )
            usage.countries = [
                (country_code(rid, name), sum(cols.values()))
                for rid, name, cols in rows_of(countries)
                if rid and sum(cols.values())
            ]
            usage.countries.sort(key=lambda kv: (-kv[1], kv[0]))
            return usage
        except DSpaceAPIError as exc:
            self._fail(exc)
            return None

    # ------------------------------------------------------------------ one person

    async def items(
        self, item_ids: list[str], titles: dict[str, str], top: int = 4
    ) -> Usage | None:
        """Views and downloads in the year of the given items (a person's deposits)."""
        if self.status != AVAILABLE:
            return None
        usage = Usage()
        if not item_ids:
            return usage
        per_item: Counter[str] = Counter()
        per_file: Counter[str] = Counter()
        try:
            for i in range(0, len(item_ids), ID_CHUNK):
                ids = "||".join(item_ids[i : i + ID_CHUNK])
                for data_type, row_type, months, counter in (
                    ("item", "item", usage.monthly_views, per_item),
                    ("bitstream", "bitstream", usage.monthly_downloads, per_file),
                ):
                    table = await self._table(
                        "dso",
                        {
                            **self._base(data_type),
                            **self._month_group(),
                            "f.dso.item": ids,
                            "rowType": row_type,
                            "size": 1000,
                        },
                    )
                    for rid, _name, columns in rows_of(table):
                        for col, n in columns.items():
                            m = month_index(col, self.year)
                            if m is not None:
                                months[m] += n
                                counter[rid] += n
        except DSpaceAPIError as exc:
            self._fail(exc)
            return None
        usage.views = sum(usage.monthly_views)
        usage.downloads = sum(usage.monthly_downloads)
        ranked = sorted(per_item.items(), key=lambda kv: (-kv[1], kv[0]))
        usage.top_items = [
            ItemRef(u, titles.get(u, "Untitled"), self.item_url(u), count=n)
            for u, n in ranked[:top]
            if n
        ]
        for uuid, n in sorted(per_file.items(), key=lambda kv: (-kv[1], kv[0]))[:1]:
            if n:
                ref = await self.describe_file(uuid, n)
                if ref is not None:
                    usage.top_files.append(ref)
        return usage
