"""
Saved answers: every read-only request of a run, kept for 24 hours, so a rerun asks the
server only for what it does not know yet.

One JSON line per answer in ``wrapped-reports/.cache/<server>-<year>-answers.jsonl``, written
as the run goes (an interrupted run keeps what it fetched). The year's items have their own,
smarter cache (see Collector.read_year) and are not stored here twice.
"""

from __future__ import annotations

import contextlib
import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from dspace_client.exceptions import DSpaceAPIError

CACHE_HOURS = 24
#: Error answers worth remembering: "not offered here" / "not allowed", which stay true.
#: Never 401 (an expired login), 429/5xx (a busy server) or timeouts.
KEEP_ERRORS = (400, 403, 404, 422)


class SavedResponse:
    """Enough of an httpx.Response for the report code: status_code, content, json()."""

    def __init__(self, status_code: int, text: str) -> None:
        self.status_code = status_code
        self.text = text
        self.content = text.encode("utf-8")

    def json(self) -> Any:
        return json.loads(self.text)


def answer_key(endpoint: str, params: dict[str, Any]) -> str:
    """The same request always gives the same key (parameter order does not matter)."""
    return endpoint + "?" + json.dumps(params, sort_keys=True, default=str)


class SavedAnswers:
    def __init__(self, path: Path | None, *, fresh: bool = False) -> None:
        self.path = path
        self.answers: dict[str, dict[str, Any]] = {}
        self.reused = 0
        self.oldest: float | None = None  # when the oldest reused answer was fetched
        if path is None:
            return
        if fresh:
            path.unlink(missing_ok=True)
            return
        self._load()

    def _load(self) -> None:
        assert self.path is not None
        if not self.path.exists():
            return
        now = time.time()
        dropped = 0
        try:
            lines = self.path.read_text(encoding="utf-8").splitlines()
        except OSError:
            return
        for line in lines:
            try:
                entry = json.loads(line)
                if now - float(entry["t"]) > CACHE_HOURS * 3600:
                    dropped += 1
                    continue
                self.answers[str(entry["k"])] = entry
            except (ValueError, KeyError, TypeError):
                dropped += 1
        if dropped:  # keep the file small: rewrite it without the stale lines
            with contextlib.suppress(OSError):
                self.path.write_text(
                    "".join(json.dumps(e) + "\n" for e in self.answers.values()), encoding="utf-8"
                )

    def _note_reuse(self, entry: dict[str, Any]) -> None:
        self.reused += 1
        t = float(entry["t"])
        self.oldest = t if self.oldest is None else min(self.oldest, t)

    def get(self, key: str) -> Any | None:
        """A saved answer: a SavedResponse, a stored value, or raises the saved error."""
        entry = self.answers.get(key)
        if entry is None:
            return None
        self._note_reuse(entry)
        if "error" in entry:
            raise DSpaceAPIError(str(entry.get("message") or "saved error"), int(entry["error"]))
        if "value" in entry:
            return entry["value"]
        return SavedResponse(int(entry["status"]), str(entry["body"]))

    def has(self, key: str) -> bool:
        return key in self.answers

    def _add(self, entry: dict[str, Any]) -> None:
        entry["t"] = time.time()
        self.answers[entry["k"]] = entry
        if self.path is None:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(entry) + "\n")
        except OSError:
            pass  # saving is a convenience; the run goes on without it

    def put_response(self, key: str, status_code: int, text: str) -> None:
        self._add({"k": key, "status": status_code, "body": text})

    def put_error(self, key: str, exc: DSpaceAPIError) -> None:
        if exc.status_code in KEEP_ERRORS:
            self._add({"k": key, "error": exc.status_code, "message": str(exc)[:300]})

    def put_value(self, key: str, value: Any) -> None:
        self._add({"k": key, "value": value})

    def describe(self) -> str:
        """One line for the console about what was reused."""
        if not self.reused or self.oldest is None:
            return ""
        hours = (time.time() - self.oldest) / 3600
        age = "less than an hour" if hours < 1 else f"{hours:.0f} hour{'s' if hours >= 1.5 else ''}"
        return (
            f"{self.reused:,} answers reused from an earlier run (the oldest {age} old); "
            "use --fresh to ask the server again."
        )


# ------------------------------------------------------------- expired saved data


@dataclass
class Expired:
    """Saved data older than CACHE_HOURS in the cache folder: no longer used by any run."""

    files: list[Path] = field(default_factory=list)  # nothing recent inside: delete the file
    trims: dict[Path, int] = field(default_factory=dict)  # answers files: old lines to drop
    size: int = 0  # bytes that would be freed

    def __bool__(self) -> bool:
        return bool(self.files or self.trims)

    def describe(self) -> str:
        parts = []
        if self.files:
            parts.append(f"{len(self.files)} file{'s' if len(self.files) != 1 else ''}")
        if self.trims:
            lines = sum(self.trims.values())
            parts.append(f"{lines:,} older answer{'s' if lines != 1 else ''} in other files")
        mb = self.size / 1_000_000
        return " and ".join(parts) + (f" ({mb:.1f} MB)" if mb >= 0.1 else "")


def _saved_at(path: Path) -> float | None:
    """When an items file was last saved (None if unreadable)."""
    try:
        return float(json.loads(path.read_text(encoding="utf-8")).get("saved", 0))
    except (OSError, ValueError, TypeError, AttributeError):
        return None


def find_expired(cache_dir: Path, now: float | None = None) -> Expired:
    """
    Whole files whose content is all older than 24 hours, and the old lines of answers
    files that also hold recent answers (only those lines go; recent answers stay).
    """
    now = time.time() if now is None else now
    limit = CACHE_HOURS * 3600
    found = Expired()
    if not cache_dir.is_dir():
        return found
    for path in sorted(cache_dir.iterdir()):
        if not path.is_file():
            continue
        size = path.stat().st_size
        if path.suffix == ".jsonl":
            old = old_bytes = total = 0
            try:
                lines = path.read_text(encoding="utf-8").splitlines()
            except OSError:
                continue
            for line in lines:
                total += 1
                try:
                    fresh = now - float(json.loads(line)["t"]) <= limit
                except (ValueError, KeyError, TypeError):
                    fresh = False
                if not fresh:
                    old += 1
                    old_bytes += len(line.encode("utf-8")) + 1
            if old and old == total:
                found.files.append(path)
                found.size += size
            elif old:
                found.trims[path] = old
                found.size += old_bytes
        elif path.suffix == ".json":
            saved = _saved_at(path)
            if saved is None or now - saved > limit:
                found.files.append(path)
                found.size += size
        elif now - path.stat().st_mtime > limit:  # leftovers such as an interrupted .tmp
            found.files.append(path)
            found.size += size
    return found


def remove_expired(found: Expired, now: float | None = None) -> None:
    now = time.time() if now is None else now
    for path in found.files:
        path.unlink(missing_ok=True)
    for path in found.trims:
        keep = []
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                if now - float(json.loads(line)["t"]) <= CACHE_HOURS * 3600:
                    keep.append(line + "\n")
            except (ValueError, KeyError, TypeError):
                continue
        tmp = path.with_suffix(".tmp")
        tmp.write_text("".join(keep), encoding="utf-8")
        tmp.replace(path)
