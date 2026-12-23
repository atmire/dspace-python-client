"""
Polite pacing for every request the wrapped generator sends to DSpace.

The generator is read-only, but it can still put load on a repository: a users file with a
few hundred accounts means thousands of Solr and REST calls. So every request, without
exception, passes through one shared :class:`PoliteThrottle`:

* requests run strictly one at a time (the collectors never fan out),
* there are always at least :data:`MIN_GAP` seconds between two requests, and never more
  than :data:`MAX_PER_MINUTE` requests in any minute, whatever the options say,
* after :data:`BUSY_STOP_AFTER` "too busy" answers in a row (429, 502, 503, 504) the run
  stops with :class:`ServerBusyError` instead of trying again,
* a delay is slept before each request; it adapts to the server's latency via
  :class:`dspace_client.throttle.ThrottleController` (slower on high p95 latency, 429 or
  5xx; cautiously faster while the server answers quickly),
* a 429 or 503 doubles the delay at once, and a ``Retry-After`` header is honoured
  (capped at :data:`RETRY_AFTER_CAP` seconds) before the request is retried with
  exponential backoff (tenacity, in the REST client).

It is wired in as httpx event hooks, so it also covers the requests the library sends on
its own (login, CSRF, token refresh, paging).
"""

from __future__ import annotations

import asyncio
import time
from collections import deque
from dataclasses import dataclass
from email.utils import parsedate_to_datetime

import httpx
from rich.console import Console

from dspace_client.throttle import ThrottleConfig, ThrottleController

#: The least time between two requests, always: no option or speed-up goes below it.
MIN_GAP = 2.0

#: Never more than this many requests in any 60 seconds, whatever else the pacing does.
MAX_PER_MINUTE = 20

#: Stop the run when the server says it is too busy this many times in a row.
BUSY_STOP_AFTER = 3

#: Answers that mean the server is too busy (or a gateway in front of it gave up).
BUSY = (429, 502, 503, 504)

#: Clock for the per-minute cap (replaced in tests).
_clock = time.monotonic


class ServerBusyError(RuntimeError):
    """The server said it was too busy several times in a row: stop, and leave it alone."""


#: Never wait longer than this for a single Retry-After, whatever the server asks.
RETRY_AFTER_CAP = 120.0

#: Status codes that mean "you are going too fast" or "I am overloaded".
LOAD_SIGNALS = (429, 503)


def parse_retry_after(value: str | None, *, now: float | None = None) -> float | None:
    """Seconds to wait from a Retry-After header (delta-seconds or HTTP date), or None."""
    if not value:
        return None
    value = value.strip()
    try:
        return max(0.0, float(value))
    except ValueError:
        pass
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError):
        return None
    if when is None:
        return None
    return max(0.0, when.timestamp() - (time.time() if now is None else now))


@dataclass
class RequestStats:
    requests: int = 0
    load_signals: int = 0
    slept_seconds: float = 0.0


class PoliteThrottle:
    """One adaptive delay shared by all HTTP clients of a run."""

    def __init__(
        self,
        *,
        initial_delay: float = MIN_GAP,
        min_delay: float = MIN_GAP,
        max_delay: float = 15.0,
        console: Console | None = None,
    ) -> None:
        self.console = console or Console()
        min_delay = max(min_delay, MIN_GAP)
        initial_delay = max(initial_delay, min_delay)
        max_delay = max(max_delay, min_delay)
        self.controller = ThrottleController(
            ThrottleConfig(
                initial_delay=initial_delay,
                min_delay=min_delay,
                max_delay=max_delay,
                # Wrapped queries are facet queries; give Solr room before calling it slow.
                latency_good_threshold=0.75,
                latency_bad_threshold=2.5,
            )
        )
        # The library lets DSPACE_THROTTLE_MIN_DELAY lower the minimum: not below the floor.
        cfg = self.controller.config
        cfg.min_delay = max(cfg.min_delay, MIN_GAP)
        cfg.max_delay = max(cfg.max_delay, cfg.min_delay)
        self.controller.current_delay = max(self.controller.current_delay, cfg.min_delay)
        self.stats = RequestStats()
        self._started: dict[int, float] = {}
        self._recent: deque[float] = deque()  # start times within the last minute
        self.busy_in_a_row = 0

    @property
    def current_delay(self) -> float:
        return self.controller.current_delay

    def install(self, client: httpx.AsyncClient) -> None:
        """Route every request of ``client`` through this throttle."""
        client.event_hooks["request"].append(self._on_request)
        client.event_hooks["response"].append(self._on_response)

    async def _on_request(self, request: httpx.Request) -> None:
        delay = self.controller.current_delay
        await self.controller.before_call()
        self.stats.slept_seconds += delay
        await self._per_minute_cap()
        self.stats.requests += 1
        self._started[id(request)] = time.perf_counter()

    async def _per_minute_cap(self) -> None:
        """Wait, if needed, so that no 60 seconds hold more than MAX_PER_MINUTE requests."""
        now = _clock()
        while self._recent and now - self._recent[0] >= 60:
            self._recent.popleft()
        if len(self._recent) >= MAX_PER_MINUTE:
            wait = 60 - (now - self._recent[0])
            if wait > 0:
                await asyncio.sleep(wait)
                self.stats.slept_seconds += wait
            self._recent.popleft()
        self._recent.append(_clock())

    async def _on_response(self, response: httpx.Response) -> None:
        started = self._started.pop(id(response.request), None)
        duration = time.perf_counter() - started if started is not None else 0.0
        status = response.status_code
        await self.controller.after_call(duration, success=status < 400, status_code=status)
        if status in BUSY:
            self.busy_in_a_row += 1
            if self.busy_in_a_row >= BUSY_STOP_AFTER:
                raise ServerBusyError(
                    f"The server answered 'too busy' (HTTP {status}) {self.busy_in_a_row} "
                    "times in a row, so the run stopped to leave it alone."
                )
        elif status < 400:
            self.busy_in_a_row = 0
        if status not in LOAD_SIGNALS:
            return
        self.stats.load_signals += 1
        cfg = self.controller.config
        self.controller.current_delay = min(
            cfg.max_delay, max(cfg.min_delay, self.current_delay * 2)
        )
        wait = parse_retry_after(response.headers.get("Retry-After"))
        if wait is None:
            self.console.print(
                f"[yellow]Server answered {status}; slowing down to "
                f"{self.current_delay:.1f}s between requests.[/yellow]"
            )
            return
        wait = min(wait, RETRY_AFTER_CAP)
        self.console.print(
            f"[yellow]Server answered {status} with Retry-After; waiting {wait:.0f}s, "
            f"then continuing at {self.current_delay:.1f}s between requests.[/yellow]"
        )
        self.stats.slept_seconds += wait
        await asyncio.sleep(wait)
