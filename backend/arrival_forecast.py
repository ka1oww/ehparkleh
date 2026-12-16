"""Live arrival forecasts: recent history from the public feed, then the model.

The model (``forecast_core``) reads a few snapshots around a forecast: now,
15 to 120 minutes ago, and the same stretch yesterday, one week and two weeks
ago. They come from the same keyless data.gov.sg feed the app already reads,
which answers for any past time through its ``date_time`` parameter. Nothing
is stored on disk: snapshots are cached in memory, and a past snapshot never
changes, so each one is fetched once.

Politeness: requests to the feed start at most ``FEED_RATE_PER_S`` a second
across the whole process, a few at a time, as the backfill did
(``forecast/backfill.py``). Forecast times are rounded to 5 minutes, so every
request in the same 5 minutes shares the same snapshots, and a target can only
be up to two hours ahead, which bounds the snapshots any caller can ask for.

A forecast is withheld, never guessed, when the model does not know the
carpark, the carpark has no live reading now, or a snapshot the features need
could not be fetched.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Awaitable, Callable, Optional

import httpx
import numpy as np

import forecast_core as fc

logger = logging.getLogger("ehparkleh.forecast")

FEED_URL = "https://api.data.gov.sg/v1/transport/carpark-availability"
USER_AGENT = "EhParkLeh/1.0 (+https://ehparkleh.vercel.app)"
SGT = dt.timezone(dt.timedelta(hours=8))

# The feed answers with the latest snapshot at or before ``date_time``, and
# publishes about 36 s past each minute. Asking 59 s into a slot returns the
# snapshot of that minute (see forecast/backfill.py's QUERY_OFFSET).
QUERY_OFFSET = dt.timedelta(seconds=59)
# Forecast origins and targets sit on a 5-minute grid, so requests share
# snapshots. The origin is the latest grid slot the feed has certainly
# published for (its minute plus QUERY_OFFSET, plus a margin).
GRID_MINUTES = 5
ORIGIN_DELAY = dt.timedelta(seconds=90)

FEED_RATE_PER_S = 1.0
FEED_MAX_IN_FLIGHT = 3
FEED_ATTEMPTS = 2
FEED_TIMEOUT_S = 15.0
# After a slot fails to fetch, do not ask for it again for this long.
FAILED_SLOT_COOLDOWN_S = 60.0
# Snapshots kept in memory. One is about 14 KB for the model's 1,770
# carparks; a forecast needs at most 11, and the 5-minute grid plus the
# two-hour limit bound the distinct slots any 5 minutes can ask for to about 80.
SNAPSHOT_CACHE_MAX = 512
# A request waits this long for its snapshots before giving up (no forecast).
REQUEST_BUDGET_S = 25.0
MAX_CARPARKS_PER_REQUEST = 60


class ForecastUnavailable(Exception):
    """The history a forecast needs could not be fetched in time."""


@dataclass
class CarparkForecast:
    carpark: str
    lots_available: int  # median
    p10: int
    p90: int


@dataclass
class ForecastResult:
    origin: dt.datetime  # naive Singapore time
    target: dt.datetime
    forecasts: list[CarparkForecast]
    unavailable: dict[str, str]  # carpark -> reason


def to_sgt_naive(t: dt.datetime) -> dt.datetime:
    """A time as naive Singapore time (naive input is taken as Singapore time)."""
    if t.tzinfo is not None:
        t = t.astimezone(SGT).replace(tzinfo=None)
    return t


def floor_grid(t: dt.datetime) -> dt.datetime:
    t = t.replace(second=0, microsecond=0)
    return t - dt.timedelta(minutes=t.minute % GRID_MINUTES)


def round_grid(t: dt.datetime) -> dt.datetime:
    return floor_grid(t + dt.timedelta(minutes=GRID_MINUTES / 2))


def origin_for(now: dt.datetime) -> dt.datetime:
    """The forecast origin for a request made at ``now`` (naive Singapore time)."""
    return floor_grid(now - ORIGIN_DELAY)


class AsyncRateLimiter:
    """At most ``rate`` request starts per second, shared by every caller."""

    def __init__(self, rate: float, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep):
        self.interval = 1.0 / rate
        self._next = 0.0
        self._clock = clock
        self._sleep = sleep

    async def wait(self) -> None:
        now = self._clock()
        start = max(now, self._next)
        self._next = start + self.interval
        if start > now:
            await self._sleep(start - now)


class SnapshotCache:
    """Feed snapshots by slot: fetched once, single-flight, politely paced."""

    def __init__(self, model: fc.ForecastModel, client: Callable[[], httpx.AsyncClient],
                 limiter: Optional[AsyncRateLimiter] = None, max_size: int = SNAPSHOT_CACHE_MAX,
                 clock: Callable[[], float] = time.monotonic):
        self.model = model
        self._client = client
        self._limiter = limiter or AsyncRateLimiter(FEED_RATE_PER_S)
        self._sem = asyncio.Semaphore(FEED_MAX_IN_FLIGHT)
        self._max = max_size
        self._clock = clock
        # slot -> Snapshot, or None for a slot the feed holds nothing for.
        self._cache: OrderedDict[dt.datetime, Optional[fc.Snapshot]] = OrderedDict()
        self._inflight: dict[dt.datetime, asyncio.Task] = {}
        self._failed_until: dict[dt.datetime, float] = {}
        self.fetches = 0

    def cached(self, slot: dt.datetime) -> bool:
        return slot in self._cache

    def peek(self, slot: dt.datetime) -> Optional[fc.Snapshot]:
        return self._cache.get(slot)

    async def get(self, slot: dt.datetime) -> Optional[fc.Snapshot]:
        """The snapshot for ``slot``; None for a feed gap. Raises ForecastUnavailable on failure."""
        if slot in self._cache:
            self._cache.move_to_end(slot)
            return self._cache[slot]
        if self._failed_until.get(slot, 0.0) > self._clock():
            raise ForecastUnavailable(f"slot {slot} failed recently")
        task = self._inflight.get(slot)
        if task is None:
            task = asyncio.create_task(self._fetch(slot), name=f"forecast-snapshot-{slot:%H%M}")
            self._inflight[slot] = task
            task.add_done_callback(lambda t, s=slot: self._settled(s, t))
        # Shield: one caller giving up must not cancel a fetch others wait on.
        return await asyncio.shield(task)

    def _settled(self, slot: dt.datetime, task: asyncio.Task) -> None:
        self._inflight.pop(slot, None)
        # Retrieve the outcome, so a fetch every waiter gave up on does not
        # log "exception was never retrieved". _fetch already logged it.
        if not task.cancelled():
            task.exception()

    async def _fetch(self, slot: dt.datetime) -> Optional[fc.Snapshot]:
        params = {"date_time": (slot + QUERY_OFFSET).strftime("%Y-%m-%dT%H:%M:%S")}
        last_error: Optional[Exception] = None
        for attempt in range(FEED_ATTEMPTS):
            if attempt:
                await asyncio.sleep(1.0)
            try:
                async with self._sem:
                    await self._limiter.wait()
                    self.fetches += 1
                    resp = await self._client().get(FEED_URL, params=params, timeout=FEED_TIMEOUT_S,
                                                    headers={"User-Agent": USER_AGENT})
                resp.raise_for_status()
                snap = fc.snapshot_from_feed(resp.json(), slot, self.model.index)
                self._store(slot, snap)
                return snap
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # network, HTTP or payload error
                last_error = exc
        self._failed_until[slot] = self._clock() + FAILED_SLOT_COOLDOWN_S
        logger.warning("forecast_snapshot result=failure slot=%s error_type=%s",
                       slot.isoformat(), type(last_error).__name__)
        raise ForecastUnavailable(f"slot {slot} could not be fetched")

    def _store(self, slot: dt.datetime, snap: Optional[fc.Snapshot]) -> None:
        self._cache[slot] = snap
        self._cache.move_to_end(slot)
        self._failed_until.pop(slot, None)
        while len(self._cache) > self._max:
            self._cache.popitem(last=False)


class ForecastService:
    def __init__(self, model: fc.ForecastModel, client: Callable[[], httpx.AsyncClient],
                 now: Callable[[], dt.datetime] = lambda: dt.datetime.now(SGT),
                 cache: Optional[SnapshotCache] = None):
        self.model = model
        self.cache = cache or SnapshotCache(model, client)
        self._now = now
        self._prime_task: Optional[asyncio.Task] = None

    def now(self) -> dt.datetime:
        return to_sgt_naive(self._now())

    def plan(self, arrive: dt.datetime) -> tuple[dt.datetime, dt.datetime]:
        """``(origin, target)`` for an arrival time; ValueError if it is out of range."""
        now = self.now()
        origin = origin_for(now)
        target = round_grid(to_sgt_naive(arrive))
        if target <= now:
            raise ValueError("the arrival time has already passed")
        if (target - origin) > dt.timedelta(minutes=self.model.max_horizon_min):
            raise ValueError(f"the arrival time is more than {self.model.max_horizon_min} minutes ahead")
        return origin, target

    async def forecast(self, carparks: list[str], arrive: dt.datetime) -> ForecastResult:
        origin, target = self.plan(arrive)
        unavailable: dict[str, str] = {}
        known: list[str] = []
        for cp in dict.fromkeys(carparks):
            if cp in self.model.index:
                known.append(cp)
            else:
                unavailable[cp] = "not_modelled"
        if not known:
            return ForecastResult(origin, target, [], unavailable)

        slots = sorted(set(fc.slots_needed(origin, target)))
        try:
            snaps = await asyncio.wait_for(asyncio.gather(*(self.cache.get(s) for s in slots)),
                                           timeout=REQUEST_BUDGET_S)
        except asyncio.TimeoutError as exc:
            raise ForecastUnavailable("history fetch timed out") from exc
        by_slot = dict(zip(slots, snaps))
        if by_slot[origin] is None:
            raise ForecastUnavailable("the feed holds no snapshot for now")

        ci = np.array([self.model.index[cp] for cp in known])
        X, now_lots, cap = fc.build_features(by_slot.get, ci, origin, target, self.model.holidays)
        live = np.isfinite(now_lots) & np.isfinite(cap)
        forecasts: list[CarparkForecast] = []
        if live.any():
            q = self.model.predict_lots(X[live], now_lots[live], cap[live])
            for k, cp in enumerate(np.array(known)[live]):
                forecasts.append(CarparkForecast(
                    carpark=str(cp),
                    lots_available=int(round(q[0.5][k])),
                    p10=int(round(q[0.1][k])),
                    p90=int(round(q[0.9][k])),
                ))
        for cp in np.array(known)[~live]:
            unavailable[str(cp)] = "no_live_reading"
        return ForecastResult(origin, target, forecasts, unavailable)

    def prime(self) -> str:
        """Fetch the slots every forecast in the next few minutes will need, in the background.

        Called from /health (the keep-warm ping), so a driver's first forecast
        only waits for the few slots tied to their own arrival time.
        """
        if self._prime_task is not None and not self._prime_task.done():
            return "inflight"
        origin = origin_for(self.now())
        recent = [origin, *(origin - dt.timedelta(minutes=m) for m in fc.RECENT_LAGS_MIN),
                  origin - fc.DAY, origin - fc.WEEK, origin - 2 * fc.WEEK]
        missing = [s for s in recent if not self.cache.cached(s)]
        if not missing:
            return "hit"

        async def run() -> None:
            # A failed slot is retried by the next request or ping.
            await asyncio.gather(*(self.cache.get(s) for s in missing), return_exceptions=True)

        self._prime_task = asyncio.create_task(run(), name="forecast-prime")
        return "scheduled"

    async def close(self) -> None:
        tasks = [t for t in [self._prime_task, *self.cache._inflight.values()] if t and not t.done()]
        for t in tasks:
            t.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

