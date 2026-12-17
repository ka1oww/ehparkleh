"""Web push for Trip mode: the server watches a trip while the app is closed.

The app's Trip panel can only warn while EhParkLeh is on screen. A phone that
allows notifications also hands each trip to this module: the trip's carpark,
its expected arrival time and a push subscription (the anonymous address that
Apple's, Google's or Mozilla's push service gives the browser). Once a minute
the watcher checks each trip with the same rule the app uses
(frontend/src/trip.ts), and sends at most one notification per trip:

* the forecast for the arrival time is nearly full (5 lots or fewer), and
* a carpark within 500 m has 20 or more live lots and is not forecast to fall
  below 20 by then: the nearest one is offered ("switch"), or
* there is no such carpark: one heads-up that carparks nearby are filling up
  too ("crowded").

A trip is forgotten when it has warned, when the app ends it, 15 minutes after
the expected arrival, or when the push service says the subscription is gone.
Nothing is written to disk: a restart forgets every trip, and the app hands its
trip back the next time it is opened. No location is ever received.

The data fetches and the sending are passed in, so the rule and the lifecycle
are tested without the network (tests/test_trip_watch.py). main.py wires them
to the same carpark and forecast code that /api/carparks and /api/forecast use.
"""

from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass, field
from typing import Awaitable, Callable, Literal, Optional
from urllib.parse import urlsplit

logger = logging.getLogger("ehparkleh.trip_watch")

# The rule, kept in step with frontend/src/trip.ts.
OUTLOOK_GOOD_LOTS = 20
OUTLOOK_FULL_LOTS = 5
ALTERNATIVE_RADIUS_M = 500
ALTERNATIVE_CANDIDATES = 8
# The forecast is asked for no further ahead than the app asks (arrival.ts).
MAX_ARRIVAL_SECONDS = 100 * 60
# A trip ends itself this long after the expected arrival (trip.ts).
TRIP_GRACE_SECONDS = 15 * 60
# How often the watcher checks every trip.
CHECK_INTERVAL_SECONDS = 60.0

# Bounds on what a phone may register, so the store cannot be used to fill
# memory or to make the server post to arbitrary hosts.
MAX_TRIPS = 2000
MAX_TRIPS_PER_CLIENT = 20
MAX_TITLE_CHARS = 120
TRIP_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
# Push services the browsers that support Web Push use. The server only ever
# posts to these, never to an address a client makes up.
PUSH_HOST_SUFFIXES = (
    ".push.apple.com",  # Safari, iOS and macOS
    "fcm.googleapis.com",  # Chrome, Edge on Android, Samsung Internet
    ".push.services.mozilla.com",  # Firefox
    ".notify.windows.com",  # Edge on Windows
)

NavApp = Literal["gmaps", "waze"]
SendResult = Literal["sent", "gone", "failed"]


class TripRejected(ValueError):
    """A registration the store will not hold. The message is safe to show."""


def push_endpoint_allowed(endpoint: str) -> bool:
    """Whether ``endpoint`` is an https address at a known push service."""
    try:
        parts = urlsplit(endpoint)
    except ValueError:
        return False
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or not host:
        return False
    return any(host == s.lstrip(".") or host.endswith(s) for s in PUSH_HOST_SUFFIXES)


@dataclass
class Place:
    id: str
    title: str
    lat: float
    lon: float


@dataclass
class WatchedTrip:
    id: str
    subscription: dict
    carpark: Place
    nav: NavApp
    # Expected arrival, epoch seconds.
    arrive: float
    # Who registered it (client IP), so one client cannot fill the store.
    client: str = ""

    @property
    def ends_at(self) -> float:
        return self.arrive + TRIP_GRACE_SECONDS


@dataclass
class Alternative(Place):
    lots: int
    total: Optional[int]
    distance_m: float


@dataclass
class Warning:
    kind: Literal["switch", "crowded"]
    alternative: Optional[Alternative] = None


@dataclass
class TripStore:
    """The trips being watched, in memory only."""

    trips: dict[str, WatchedTrip] = field(default_factory=dict)
    # Trips that have already warned, until they would have ended, so the app
    # handing the same trip back cannot make it warn twice.
    warned_until: dict[str, float] = field(default_factory=dict)
    max_trips: int = MAX_TRIPS
    max_per_client: int = MAX_TRIPS_PER_CLIENT

    def put(self, trip: WatchedTrip, now: float) -> bool:
        """Watch ``trip``, replacing any trip with the same id.

        Returns False, and stores nothing, for a trip that has already warned.
        """
        self.sweep(now)
        if not TRIP_ID_RE.match(trip.id):
            raise TripRejected("Invalid trip id.")
        if not push_endpoint_allowed(str(trip.subscription.get("endpoint", ""))):
            raise TripRejected("Unsupported push service.")
        if trip.ends_at <= now:
            raise TripRejected("This trip has already ended.")
        if trip.arrive - now > 2 * 3600:
            raise TripRejected("The arrival time is too far ahead.")
        if trip.id in self.warned_until:
            return False
        if trip.id not in self.trips and len(self.trips) >= self.max_trips:
            raise TripRejected("Too many trips are being watched right now.")
        if trip.client and sum(
            1 for t in self.trips.values() if t.client == trip.client and t.id != trip.id
        ) >= self.max_per_client:
            raise TripRejected("Too many trips from this connection.")
        self.trips[trip.id] = trip
        return True

    def remove(self, trip_id: str) -> bool:
        return self.trips.pop(trip_id, None) is not None

    def mark_warned(self, trip: WatchedTrip) -> None:
        self.trips.pop(trip.id, None)
        self.warned_until[trip.id] = trip.ends_at

    def sweep(self, now: float) -> list[str]:
        """Forget trips past their end time. Returns the ids that ended."""
        ended = [tid for tid, t in self.trips.items() if t.ends_at <= now]
        for tid in ended:
            del self.trips[tid]
        for tid in [tid for tid, until in self.warned_until.items() if until <= now]:
            del self.warned_until[tid]
        return ended


# What main.py supplies. ``Nearby`` returns the /api/carparks answer around a
# point (dicts with id, address, lat, lon, lots_available, total_lots,
# distance_m), or None when the live counts are too old to warn from.
Nearby = Callable[[float, float, int], Awaitable[Optional[list[dict]]]]
# ``Forecasts`` returns forecast lots at the arrival time by carpark id, for
# the carparks the model covers; any it cannot answer are left out.
Forecasts = Callable[[list[str], float], Awaitable[dict[str, int]]]
Sender = Callable[[WatchedTrip, dict], Awaitable[SendResult]]


def alternative_candidates(trip_carpark_id: str, nearby: list[dict]) -> list[dict]:
    """Nearby carparks with plenty of live lots, nearest first (trip.ts)."""
    out = [
        c
        for c in nearby
        if c.get("id") != trip_carpark_id
        and isinstance(c.get("lots_available"), int)
        and c["lots_available"] >= OUTLOOK_GOOD_LOTS
    ]
    out.sort(key=lambda c: c.get("distance_m", float("inf")))
    return out[:ALTERNATIVE_CANDIDATES]


def pick_alternative(candidates: list[dict], forecasts: dict[str, int]) -> Optional[Alternative]:
    """The nearest candidate not forecast to fall below plenty (trip.ts).

    One with no forecast, such as a mall, goes on its live count.
    """
    for c in candidates:
        f = forecasts.get(c["id"])
        if f is not None and f < OUTLOOK_GOOD_LOTS:
            continue
        return Alternative(
            id=c["id"],
            title=str(c.get("address") or c["id"])[:MAX_TITLE_CHARS],
            lat=float(c["lat"]),
            lon=float(c["lon"]),
            lots=int(c["lots_available"]),
            total=c.get("total_lots") if isinstance(c.get("total_lots"), int) else None,
            distance_m=float(c.get("distance_m", 0.0)),
        )
    return None


async def evaluate(trip: WatchedTrip, now: float, nearby: Nearby, forecasts: Forecasts) -> Optional[Warning]:
    """The warning ``trip`` should send now, or None.

    Mirrors the app's checkTrip: no forecast means no warning, however low
    the live count, and so does a carpark with no live count.
    """
    if trip.arrive <= now or trip.arrive - now > MAX_ARRIVAL_SECONDS:
        return None
    around = await nearby(trip.carpark.lat, trip.carpark.lon, ALTERNATIVE_RADIUS_M)
    if around is None:
        return None
    own = next((c for c in around if c.get("id") == trip.carpark.id), None)
    if own is None or not isinstance(own.get("lots_available"), int):
        return None
    own_forecast = (await forecasts([trip.carpark.id], trip.arrive)).get(trip.carpark.id)
    if own_forecast is None or own_forecast > OUTLOOK_FULL_LOTS:
        return None
    candidates = alternative_candidates(trip.carpark.id, around)
    found = await forecasts([c["id"] for c in candidates], trip.arrive) if candidates else {}
    alternative = pick_alternative(candidates, found)
    if alternative is None:
        return Warning(kind="crowded")
    return Warning(kind="switch", alternative=alternative)


def format_distance(m: float) -> str:
    """'80 m' or '1.2 km', the way the Trip panel writes it."""
    if m >= 1000:
        return f"{m / 1000:.1f}".rstrip("0").rstrip(".") + " km"
    return f"{round(m)} m"


def build_payload(trip: WatchedTrip, warning: Warning) -> dict:
    """The notification the service worker shows (frontend/public/push-sw.js)."""
    title = f"{trip.carpark.title} likely full"
    payload: dict = {
        "v": 1,
        "trip": trip.id,
        "kind": warning.kind,
        "carpark": trip.carpark.id,
        "nav": trip.nav,
        "title": title,
    }
    alt = warning.alternative
    if warning.kind == "switch" and alt is not None:
        payload["body"] = (
            f"{alt.title} has {alt.lots} lots, {format_distance(alt.distance_m)} away. "
            "Tap to go there instead."
        )
        payload["to"] = {
            "id": alt.id,
            "title": alt.title,
            "lat": alt.lat,
            "lon": alt.lon,
            "lots": alt.lots,
            "total": alt.total,
            "distanceM": alt.distance_m,
        }
    else:
        payload["body"] = "Car parks nearby are filling up too. Allow extra time to find a lot."
    return payload


async def run_once(
    store: TripStore,
    nearby: Nearby,
    forecasts: Forecasts,
    send: Sender,
    now: Optional[float] = None,
) -> list[tuple[str, str]]:
    """Check every trip once. Returns (trip id, outcome) for each trip acted on.

    A sent warning retires the trip; a subscription the push service has
    dropped deletes it; a failed send leaves it for the next check.
    """
    now = time.time() if now is None else now
    outcomes: list[tuple[str, str]] = [(tid, "ended") for tid in store.sweep(now)]
    for trip in list(store.trips.values()):
        try:
            warning = await evaluate(trip, now, nearby, forecasts)
        except Exception as exc:  # one bad check must not stop the others
            logger.warning("trip_watch check_failed error_type=%s", type(exc).__name__)
            continue
        if warning is None:
            continue
        # The app may have ended or replaced the trip while this check ran.
        if store.trips.get(trip.id) is not trip:
            continue
        result = await send(trip, build_payload(trip, warning))
        if result == "sent":
            store.mark_warned(trip)
        elif result == "gone":
            store.remove(trip.id)
        outcomes.append((trip.id, f"{warning.kind}:{result}"))
    return outcomes
