"""EhParkLeh as tools for AI assistants: a read-only MCP server at /mcp.

Two tools, ``find_carparks`` and ``carpark_details``, let an assistant such as
Claude or ChatGPT answer a parking question from EhParkLeh's own data. See
docs/agent-tools.md.

Nothing about parking is worked out here. main.py passes in the website's own
search, forecast and place lookup, and the ranking is the Telegram bot's
``best_bet``. This module turns their answers into words an assistant can pass
on: every count carries its freshness label and the time it was read, and a
number EhParkLeh does not have is reported as missing, never as zero.

The endpoint is public, so it is bounded: request size, radius, result count,
calls per caller and in total, OneMap lookups, and new forecast times. It is
stateless (nothing links one request to the next), so a restart loses nothing.
The logs name the tool and the outcome, never a place, a position or a caller.
"""

from __future__ import annotations

import ipaddress
import logging
import math
import re
import time
from collections import OrderedDict, deque
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from typing import Annotated, Any, Awaitable, Callable, Literal, Optional

from fastapi import HTTPException, Response
from mcp.server import MCPServer
from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field
from starlette.requests import Request
from starlette.responses import JSONResponse

import prices
import telegram_bot as tg

logger = logging.getLogger("ehparkleh.agent_tools")

_PLACE_IN_URL = re.compile(r"(searchVal=)[^&\s\"']*")


class _RedactPlace(logging.Filter):
    """httpx logs every request's address, and a OneMap search has the place in it."""

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        if "searchVal=" in message:
            record.msg = _PLACE_IN_URL.sub(r"\1<redacted>", message)
            record.args = None
        return True


for _name in ("httpx", "httpcore"):
    logging.getLogger(_name).addFilter(_RedactPlace())

MCP_PATH = "/mcp"
SGT = tg.SGT

# The search.
DEFAULT_RADIUS_M = 1000
DEFAULT_RESULTS = 5
MAX_RESULTS = 10
DETAIL_RADIUS_M = 50
MAX_PLACE_CHARS = tg.MAX_TEXT_CHARS
MAX_ID_CHARS = 64

# Arrival times. The model forecasts at most this far past the latest live
# snapshot; /api/forecast enforces it, and this only saves asking.
FORECAST_HORIZON = timedelta(hours=2)
# An arrival this far in the past still means "now".
PAST_TOLERANCE = timedelta(minutes=5)
MAX_ARRIVAL_AHEAD = timedelta(days=366)

# The website's labels (frontend/src/freshness.ts): Live until the feed's
# snapshot expires, Recent for two minutes after that, then Saved.
RECENT_AFTER_EXPIRY_SECONDS = 2 * 60

# Bounds on a public endpoint. Claude and ChatGPT call from their own servers,
# so many people can share one address: the caller limit is generous, and the
# totals are what protect this server and the feeds behind it.
MAX_BODY_BYTES = 64 * 1024
WINDOW_SECONDS = 60.0
CALLER_REQUESTS = 120
TOTAL_REQUESTS = 600
# OneMap place lookups that miss the cache below. The website and the Telegram
# bot use the same OneMap account, so the tools take a small share of it.
CALLER_PLACE_LOOKUPS = 20
TOTAL_PLACE_LOOKUPS = 60
PLACE_CACHE_SECONDS = 10 * 60
PLACE_CACHE_MAX = 500
# A forecast time nobody asked for lately costs about 3 feed requests, and the
# feed is paced at one a second for everyone, drivers in the app included.
TOTAL_NEW_FORECAST_TIMES = 8
MAX_CALLERS = 5000

# Browsers must come from one of these. Claude and ChatGPT call from their
# servers and normally send no Origin at all.
ALLOWED_ORIGINS = ["https://claude.ai", "https://claude.com", "https://chatgpt.com"]

INSTRUCTIONS = (
    "EhParkLeh finds car parks in Singapore, with live lot counts. Call find_carparks with a place, "
    "then carpark_details for one car park. When you quote a lot count, always say its label (Live, "
    "Recent or Saved) and the time it was read. A missing count means unknown, not zero and not full. "
    "Counts are for now, not for a later arrival. Forecasts reach about 2 hours ahead: for a later time, "
    "such as Saturday, say no forecast is available that far ahead. All times are Singapore time. "
    "The tools are read-only: they cannot book or pay for parking."
)

FIND_DESCRIPTION = """Find car parks near a place in Singapore, best bet first.

Use this when someone asks where to park. Give either `place` or both `latitude` and `longitude`.

Order: car parks with lots free now, then ones with no live count, then full ones, nearest first within each. The order is always by the counts now, even when `arrive_at` is later.

When you answer:
- Check that `searched.name` is the place they meant. If it is not, search again with a landmark or postcode.
- Say the label and time with every count, for example "86 lots free (Live, read 6.20pm)". Live is current, Recent is a few minutes old, Saved is older and may be wrong now. Each `summary` is written to be passed on.
- `free` is null when there is no count. Say there is no live count. Never say it has zero lots or is full.
- `forecast` is the lots expected on arrival, at most about 2 hours ahead and for HDB car parks only. If `arrival.forecast_possible` is false, tell the person no forecast is available that far ahead, and do not present the counts now as the counts then.
- A price or rule marked unknown is unknown: do not fill it in. A price that names its year, such as "(2018 price)", is old: say so.
- When a price has `season_only` true, tell the person it is for season parking holders, and offer another car park."""

DETAILS_DESCRIPTION = """Get one car park's prices, live lot count, EV charging, car wash and map links.

Use this after find_carparks, with the `id` it returned. The same rules apply: say the label (Live, Recent or Saved) and time with every count, treat null as unknown and never as zero, and say when no forecast is available for the arrival time."""


# ---------------------------------------------------------------------------
# What the tools return
# ---------------------------------------------------------------------------
Freshness = Literal["Live", "Recent", "Saved"]


class Lots(BaseModel):
    free: Optional[int] = Field(description="Lots free at read_at. Null means unknown, not zero.")
    total: Optional[int] = Field(description="Total car lots. Null means unknown.")
    freshness: Optional[Freshness] = Field(description="How current the count is. Say this with the count.")
    read_at: Optional[str] = Field(description="When EhParkLeh read the count, Singapore time.")
    summary: str


class LotForecast(BaseModel):
    status: Literal["available", "not_covered", "no_live_count", "too_far_ahead", "unavailable"]
    free: Optional[int] = Field(description="Lots expected at for_time. Null means no forecast.")
    low: Optional[int] = Field(description="Low end of the 80% range.")
    high: Optional[int] = Field(description="High end of the 80% range.")
    for_time: Optional[str]
    summary: str


class Price(BaseModel):
    known: bool
    season_only: bool = Field(
        description="True means HDB lists season parking only: no short-term parking for visitors."
    )
    weekday: Optional[str]
    weekday_other_hours: Optional[str] = Field(description="A second weekday price, usually the evening one.")
    weekday_at_arrival: Optional[str] = Field(
        description="Which weekday price applies on arrival, where there are two. Null when there is one, "
        "on a weekend or public holiday, or when the hours are not known."
    )
    saturday: Optional[str] = Field(description="Null means EhParkLeh has no separate Saturday price.")
    sunday_and_public_holiday: Optional[str] = Field(description="Null means no separate price is listed.")
    free_sunday_and_public_holiday: Literal["yes", "no", "unknown"]
    free_hours: Optional[str]
    summary: str


class EvCharging(BaseModel):
    listed: bool = Field(description="Whether EhParkLeh lists EV charging here.")
    points_total: Optional[int]
    points_free: Optional[int] = Field(description="Points free at read_at. Null means unknown, not zero.")
    freshness: Optional[Freshness]
    read_at: Optional[str]
    operators: list[str]
    max_power_kw: Optional[float]
    summary: str


class CarWash(BaseModel):
    listed: bool = Field(description="Whether EhParkLeh lists a self-service car wash here.")
    operator: Optional[str]


class Directions(BaseModel):
    google_maps: str
    waze: str


class CarparkInfo(BaseModel):
    id: str = Field(description="Pass this to carpark_details.")
    name: str
    address: str
    category: Optional[str]
    structure: Optional[str] = Field(description="For example MULTI-STOREY CAR PARK. Null means unknown.")
    distance_m: Optional[int] = Field(description="Straight-line metres from the searched place.")
    lots: Lots
    forecast: LotForecast
    price: Price
    ev_charging: EvCharging
    car_wash: CarWash
    directions: Directions


class Arrival(BaseModel):
    time: str
    assumed: bool = Field(description="True when no arrive_at was given and 15 minutes from now is used.")
    forecast_possible: bool = Field(description="False when the time is beyond the forecast's reach.")
    summary: str


class SearchedPlace(BaseModel):
    name: str = Field(description="The place found and searched around. Check it is the one they meant.")
    latitude: float
    longitude: float
    radius_m: int


class FindCarparksResult(BaseModel):
    now: str
    searched: SearchedPlace
    arrival: Arrival
    total_found: int
    carparks: list[CarparkInfo]
    summary: str


class CarparkDetailsResult(BaseModel):
    now: str
    arrival: Arrival
    carpark: CarparkInfo


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------
def when(t: float) -> str:
    """'Sat 26 Dec 2026, 7.00pm', Singapore time: the weekday lets an assistant check itself."""
    local = datetime.fromtimestamp(t, SGT)
    return f"{local:%a} {local.day} {local:%b %Y}, {tg.clock(t)}"


def freshness(fresh_until: float, now: float) -> Freshness:
    if now < fresh_until:
        return "Live"
    return "Recent" if now < fresh_until + RECENT_AFTER_EXPIRY_SECONDS else "Saved"


def caller_of(request: Any, fallback: Callable[[Any], str]) -> str:
    """Who to count a request against.

    Render serves through Cloudflare, which names the visitor in
    CF-Connecting-IP. One IPv6 home or phone holds a whole /64, so that is one
    caller. The header could be forged by anything that reaches this server
    another way, which is why every limit also has a total.
    """
    address = request.headers.get("cf-connecting-ip", "").strip() or fallback(request)
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return address[:64]
    if ip.version == 6:
        return str(ipaddress.ip_network((ip, 64), strict=False))
    return str(ip)


class Budget:
    """At most ``limit`` uses per key in any ``WINDOW_SECONDS``."""

    def __init__(self, limit: int, clock: Callable[[], float]):
        self.limit = limit
        self._clock = clock
        self._uses: OrderedDict[str, deque[float]] = OrderedDict()

    def take(self, key: str = "") -> bool:
        now = self._clock()
        uses = self._uses.setdefault(key, deque())
        self._uses.move_to_end(key)
        while len(self._uses) > MAX_CALLERS:
            self._uses.popitem(last=False)
        while uses and now - uses[0] >= WINDOW_SECONDS:
            uses.popleft()
        if len(uses) >= self.limit:
            return False
        uses.append(now)
        return True


class Feed(BaseModel):
    """When the counts from one feed were read, and until when they are fresh."""

    read_at: float
    fresh_until: float

    @classmethod
    def from_header(cls, value: Optional[str], ttl: float) -> Optional["Feed"]:
        if not value:
            return None
        fresh_until = datetime.fromisoformat(value).timestamp()
        return cls(read_at=fresh_until - ttl, fresh_until=fresh_until)


# ---------------------------------------------------------------------------
# The server
# ---------------------------------------------------------------------------
class AgentTools:
    """The MCP server, as one ASGI endpoint. main.py supplies the website's code."""

    def __init__(
        self,
        *,
        find_place: Callable[[str, bool], Awaitable[Optional[tg.Spot]]],
        search: Callable[..., Awaitable[list]],
        forecast: Callable[..., Awaitable[Any]],
        card_at: Callable[[str], Optional[tuple[float, float]]],
        refresh_counts: Callable[[], Awaitable[None]],
        record: Callable[[str], dict],
        ev_status: Callable[[], dict],
        feed_ttls: dict[str, float],
        client_ip: Callable[[Any], str],
        public_host: Callable[[], Optional[str]],
        clock: Callable[[], float] = time.time,
    ):
        self.find_place = find_place
        self.search = search
        self.forecast = forecast
        self.card_at = card_at
        self.refresh_counts = refresh_counts
        self.record = record
        self.ev_status = ev_status
        self.feed_ttls = feed_ttls
        self.client_ip = client_ip
        self.public_host = public_host
        self.now = clock
        self._app: Any = None
        self._start_fresh()

    def _start_fresh(self) -> None:
        """Everything kept between requests. All of it can be lost without harm."""

        def budget(limit: int) -> Budget:
            return Budget(limit, lambda: self.now())

        self._places: OrderedDict[tuple[str, bool], tuple[float, Optional[tg.Spot]]] = OrderedDict()
        self._forecast_times: dict[int, float] = {}
        self._caller_requests = budget(CALLER_REQUESTS)
        self._total_requests = budget(TOTAL_REQUESTS)
        self._caller_lookups = budget(CALLER_PLACE_LOOKUPS)
        self._total_lookups = budget(TOTAL_PLACE_LOOKUPS)
        self._new_forecast_times = budget(TOTAL_NEW_FORECAST_TIMES)

    # -- serving -------------------------------------------------------------
    @asynccontextmanager
    async def run(self):
        """Serve while the app is up. The SDK's session manager runs only once,
        so each start builds a new server."""
        self._start_fresh()
        server = self.build()
        host = self.public_host()
        app = server.streamable_http_app(
            streamable_http_path=MCP_PATH,
            stateless_http=True,
            json_response=True,
            max_request_body_size=MAX_BODY_BYTES,
            transport_security=TransportSecuritySettings(
                allowed_hosts=[host, f"{host}:*"] if host else ["localhost:*", "127.0.0.1:*", "[::1]:*"],
                allowed_origins=ALLOWED_ORIGINS
                + ([] if host else ["http://localhost:*", "http://127.0.0.1:*", "http://[::1]:*"]),
            ),
        )
        async with server.session_manager.run():
            self._app = app
            try:
                yield
            finally:
                self._app = None

    async def __call__(self, scope, receive, send) -> None:
        if self._app is None:
            await JSONResponse({"detail": "Not ready. Try again in a moment."}, 503)(scope, receive, send)
            return
        if scope["method"] == "POST":
            caller = caller_of(Request(scope), self.client_ip)
            if not self._caller_requests.take(caller) or not self._total_requests.take():
                logger.info("agent_tools result=rate_limited")
                await JSONResponse(
                    {"detail": "Too many requests. Try again in a minute."},
                    429,
                    headers={"Retry-After": str(int(WINDOW_SECONDS))},
                )(scope, receive, send)
                return
        # /mcp/ is served too: a redirect behind Render's proxy would point at http.
        await self._app({**scope, "path": MCP_PATH}, receive, send)

    def build(self) -> MCPServer:
        server = MCPServer(
            "ehparkleh",
            title="EhParkLeh",
            description="Car parks in Singapore, with live lot counts.",
            instructions=INSTRUCTIONS,
            website_url="https://ehparkleh.vercel.app",
            version="1.0.0",
            log_level=None,  # main.py owns logging
            subscriptions=False,
        )
        read_only = ToolAnnotations(
            read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False
        )
        server.tool(title="Find car parks", description=FIND_DESCRIPTION, annotations=read_only)(self.find_carparks)
        server.tool(title="Car park details", description=DETAILS_DESCRIPTION, annotations=read_only)(
            self.carpark_details
        )
        return server

    # -- the tools -------------------------------------------------------------
    async def find_carparks(
        self,
        ctx: Context,
        place: Annotated[
            Optional[str],
            Field(
                max_length=MAX_PLACE_CHARS,
                description="A landmark, address or 6-digit postcode in Singapore, for example 'Junction 8' or "
                "'570246'. For a town, name its MRT station, for example 'Bishan MRT Station': a town's name "
                "alone can land on a park or a road.",
            ),
        ] = None,
        latitude: Annotated[Optional[float], Field(description="Use with longitude, instead of place.")] = None,
        longitude: Annotated[Optional[float], Field(description="Use with latitude, instead of place.")] = None,
        radius_m: Annotated[
            int, Field(ge=50, le=2000, description="How far to search, in straight-line metres.")
        ] = DEFAULT_RADIUS_M,
        arrive_at: Annotated[
            Optional[datetime],
            Field(
                description="When they will arrive, ISO 8601, for example 2026-12-26T19:00:00+08:00. "
                "Without an offset it is Singapore time. Leave out for now."
            ),
        ] = None,
        category: Annotated[
            Optional[Literal["HDB", "Mall", "Street", "Private"]], Field(description="Only this kind of car park.")
        ] = None,
        ev_charging: Annotated[bool, Field(description="Only car parks listed with EV charging.")] = False,
        car_wash: Annotated[bool, Field(description="Only car parks listed with a self-service car wash.")] = False,
        free_sunday_ph: Annotated[
            bool, Field(description="Only car parks known to have free hours on Sundays and public holidays.")
        ] = False,
        hide_full: Annotated[
            bool, Field(description="Leave out car parks known to be full now. Ones with no count stay in.")
        ] = False,
        limit: Annotated[int, Field(ge=1, le=MAX_RESULTS, description="How many car parks to return.")] = (
            DEFAULT_RESULTS
        ),
    ) -> FindCarparksResult:
        now = self.now()
        arrive, arrival = self._arrival(arrive_at, now)
        spot = await self._spot(ctx, place, latitude, longitude)
        cards, feeds = await self._cards(
            spot.lat,
            spot.lon,
            radius_m,
            category=category,
            free_sun_ph=free_sunday_ph,
            has_lots=hide_full,
            has_ev=ev_charging,
            has_carwash=car_wash,
        )
        shown = tg.best_bet(cards)[:limit]
        forecasts = await self._forecasts(shown, arrive, arrival)
        now = self.now()
        logger.info("agent_tools tool=find_carparks result=ok found=%d shown=%d", len(cards), len(shown))
        return FindCarparksResult(
            now=when(now),
            searched=SearchedPlace(name=spot.title, latitude=spot.lat, longitude=spot.lon, radius_m=radius_m),
            arrival=arrival,
            total_found=len(cards),
            carparks=[self._info(c, feeds, forecasts[c["id"]], now, arrive, c["distance_m"]) for c in shown],
            summary=(
                f"{len(cards)} car park{'s match' if len(cards) > 1 else ' matches'} within {radius_m} m. Showing {len(shown)}, best bet now first."
                if cards
                else f"EhParkLeh lists no car park within {radius_m} m that matches. "
                "Try a larger radius (up to 2000 m) or fewer filters."
            ),
        )

    async def carpark_details(
        self,
        carpark_id: Annotated[
            str, Field(min_length=1, max_length=MAX_ID_CHARS, description="The id from find_carparks.")
        ],
        arrive_at: Annotated[
            Optional[datetime],
            Field(description="When they will arrive, as in find_carparks. Leave out for now."),
        ] = None,
    ) -> CarparkDetailsResult:
        now = self.now()
        arrive, arrival = self._arrival(arrive_at, now)
        # First, because some malls are served from the live feed alone.
        await self.refresh_counts()
        at = self.card_at(carpark_id)
        cards, feeds = await self._cards(*at, DETAIL_RADIUS_M, refresh=False) if at else ([], {})
        card = next((c for c in cards if c["id"] == carpark_id), None)
        if card is None:
            raise ToolError("EhParkLeh has no car park with that id right now. Use an id from find_carparks.")
        forecasts = await self._forecasts([card], arrive, arrival)
        now = self.now()
        logger.info("agent_tools tool=carpark_details result=ok")
        return CarparkDetailsResult(
            now=when(now), arrival=arrival, carpark=self._info(card, feeds, forecasts[carpark_id], now, arrive, None)
        )

    # -- inputs ------------------------------------------------------------------
    def _arrival(self, arrive_at: Optional[datetime], now: float) -> tuple[float, Arrival]:
        if arrive_at is None:
            arrive = tg.default_arrival(now)
            return arrive, Arrival(
                time=when(arrive),
                assumed=True,
                forecast_possible=True,
                summary=f"No arrival time was given, so forecasts are for {when(arrive)}.",
            )
        if arrive_at.tzinfo is None:
            arrive_at = arrive_at.replace(tzinfo=SGT)
        ahead = arrive_at - datetime.fromtimestamp(now, SGT)
        if ahead < -PAST_TOLERANCE:
            raise ToolError(f"arrive_at is in the past. It is now {when(now)} in Singapore.")
        if ahead > MAX_ARRIVAL_AHEAD:
            raise ToolError(f"arrive_at is more than a year ahead. It is now {when(now)} in Singapore.")
        if ahead > FORECAST_HORIZON:
            return arrive_at.timestamp(), self._too_far(arrive_at.timestamp())
        # "Now" is the next 5 minutes, the soonest time there is a forecast for.
        step = tg.ARRIVAL_STEP_SECONDS
        arrive = max(arrive_at.timestamp(), math.ceil((now + 60) / step) * step)
        return arrive, Arrival(
            time=when(arrive),
            assumed=False,
            forecast_possible=True,
            summary=f"Forecasts are for arriving at {when(arrive)}. Lot counts are for now.",
        )

    @staticmethod
    def _too_far(arrive: float) -> Arrival:
        return Arrival(
            time=when(arrive),
            assumed=False,
            forecast_possible=False,
            summary=(
                f"No forecast is available for {when(arrive)}: EhParkLeh forecasts about 2 hours ahead at most. "
                "The lot counts here are for now, not for that time. Check again within 2 hours of arriving."
            ),
        )

    async def _spot(
        self, ctx: Context, place: Optional[str], latitude: Optional[float], longitude: Optional[float]
    ) -> tg.Spot:
        place = " ".join((place or "").split())
        if bool(place) == (latitude is not None or longitude is not None):
            raise ToolError("Give either place, or both latitude and longitude.")
        if place:
            return await self._lookup(ctx, place)
        if latitude is None or longitude is None:
            raise ToolError("Give both latitude and longitude.")
        if not tg.in_singapore(latitude, longitude):
            raise ToolError("Those coordinates are outside Singapore. EhParkLeh covers Singapore only.")
        return tg.Spot(latitude, longitude, "the given coordinates")

    async def _lookup(self, ctx: Context, place: str) -> tg.Spot:
        asked = tg.parse_message({"text": place})
        is_postcode = asked.kind == "postcode"
        text = asked.text if is_postcode else place
        key = (text.casefold(), is_postcode)
        now = self.now()
        cached = self._places.get(key)
        if cached is not None and now < cached[0]:
            spot = cached[1]
        else:
            caller = caller_of(ctx.request_context.request, self.client_ip)
            if not self._caller_lookups.take(caller) or not self._total_lookups.take():
                raise ToolError("Too many place searches. Try again in a minute, or give latitude and longitude.")
            try:
                spot = await self.find_place(text, is_postcode)
            except tg.PlaceSearchDown as exc:
                raise ToolError("Place search is down right now. Give latitude and longitude instead.") from exc
            self._places[key] = (now + PLACE_CACHE_SECONDS, spot)
            self._places.move_to_end(key)
            while len(self._places) > PLACE_CACHE_MAX:
                self._places.popitem(last=False)
        if spot is None:
            raise ToolError("No such place found in Singapore. Try a nearby landmark, a street or a postcode.")
        return spot

    # -- the website's answers -----------------------------------------------------
    async def _cards(
        self, lat: float, lon: float, radius: int, *, refresh: bool = True, **filters
    ) -> tuple[list[dict], dict[str, Optional[Feed]]]:
        """The /api/carparks answer, and when each feed behind it was read."""
        if refresh:
            await self.refresh_counts()
        response = Response()
        query = {"category": None, "free_sun_ph": False, "has_lots": False, "has_ev": False, "has_carwash": False}
        try:
            found = await self.search(response, lat=lat, lon=lon, radius=radius, **{**query, **filters})
        except HTTPException as exc:
            raise ToolError("EhParkLeh is still starting. Try again in a moment.") from exc
        cards = [c.model_dump() for c in found]
        for card in cards:
            # The HDB feed reports a few car parks as 0 of 0 lots: that is no count.
            if card["total_lots"] == 0:
                card["lots_available"] = card["total_lots"] = None
        feeds = {
            name: Feed.from_header(response.headers.get(f"X-EhParkLeh-{name}-Fresh-Until"), ttl)
            for name, ttl in self.feed_ttls.items()
        }
        return cards, feeds

    async def _forecasts(self, cards: list[dict], arrive: float, arrival: Arrival) -> dict[str, LotForecast]:
        """One forecast, or the reason there is none, for every card."""

        def none(status: str, summary: str) -> LotForecast:
            return LotForecast(status=status, free=None, low=None, high=None, for_time=None, summary=summary)  # type: ignore[arg-type]

        not_covered = none("not_covered", "No forecast: EhParkLeh forecasts HDB car parks only, and not all of them.")
        no_count = none("no_live_count", "No forecast: this car park has no usable live count right now.")
        down = none("unavailable", "Forecasts are not available right now.")
        out: dict[str, LotForecast] = {}
        ask: list[str] = []
        for card in cards:
            if not arrival.forecast_possible:
                out[card["id"]] = none("too_far_ahead", arrival.summary)
            elif "hdb" not in card["sources"]:
                out[card["id"]] = not_covered
            elif card["lots_available"] is None:
                out[card["id"]] = no_count
            else:
                ask.append(card["id"])
        if not ask:
            return out
        if not self._may_forecast(arrive):
            return {**out, **{cid: down for cid in ask}}
        try:
            answer = await self.forecast(Response(), carpark=ask, arrive=datetime.fromtimestamp(arrive, SGT))
        except HTTPException as exc:
            if exc.status_code == 422:
                # Inside 2 hours of now, but past 2 hours from the latest snapshot.
                late = self._too_far(arrive)
                arrival.forecast_possible, arrival.summary = late.forecast_possible, late.summary
                return {cid: none("too_far_ahead", late.summary) for cid in [*out, *ask]}
            return {**out, **{cid: down for cid in ask}}
        at = when(datetime.fromisoformat(answer.at).timestamp())
        for item in answer.forecasts:
            out[item.carpark] = LotForecast(
                status="available",
                free=item.lots_available,
                low=item.p10,
                high=item.p90,
                for_time=at,
                summary=f"About {item.lots_available} lots expected at {at} (forecast, likely {item.p10} to {item.p90}).",
            )
        for gap in answer.unavailable:
            out[gap.carpark] = no_count if gap.reason == "no_live_reading" else not_covered
        return out

    def _may_forecast(self, arrive: float) -> bool:
        """Bound the new arrival times asked of the forecast's history feed."""
        now = self.now()
        slot = round(arrive / tg.ARRIVAL_STEP_SECONDS)
        self._forecast_times = {s: until for s, until in self._forecast_times.items() if until > now}
        if slot not in self._forecast_times:
            if not self._new_forecast_times.take():
                return False
            self._forecast_times[slot] = now + PLACE_CACHE_SECONDS
        return True

    # -- the words -------------------------------------------------------------------
    def _info(
        self,
        card: dict,
        feeds: dict[str, Optional[Feed]],
        forecast: LotForecast,
        now: float,
        arrive: float,
        distance_m: Optional[int],
    ) -> CarparkInfo:
        lat, lon = card["lat"], card["lon"]
        record, status = self.record(card["id"]), self.ev_status()
        # With none of its chargers in the feed, 0 free is missing data, not a full house.
        ev_reported = any(status.get(point) in ("0", "1") for point in record.get("ev_cp_ids", []))
        return CarparkInfo(
            id=card["id"],
            name=tg.card_name(card),
            address=card["address"],
            category=card["category"],
            structure=card["type"],
            distance_m=distance_m,
            lots=_lots(card, feeds["Availability" if "hdb" in card["sources"] else "Datamall"], now),
            forecast=forecast,
            price=_price(card, arrive),
            ev_charging=_ev(card, feeds["Ev"], ev_reported, now),
            car_wash=CarWash(listed=card["carwash"], operator=card["carwash_operator"]),
            directions=Directions(google_maps=tg.maps_url(lat, lon), waze=tg.waze_url(lat, lon)),
        )


def _lots(card: dict, feed: Optional[Feed], now: float) -> Lots:
    free, total = card["lots_available"], card["total_lots"]
    if free is None or feed is None:
        return Lots(
            free=None,
            total=total,
            freshness=None,
            read_at=None,
            summary="No live count for this car park. It may have lots or be full: EhParkLeh cannot tell.",
        )
    label = freshness(feed.fresh_until, now)
    of = f" of {total}" if total is not None else ""
    return Lots(
        free=free,
        total=total,
        freshness=label,
        read_at=when(feed.read_at),
        summary=f"{free}{of} lots free ({label}, read {tg.clock(feed.read_at)}).",
    )


def _ev(card: dict, feed: Optional[Feed], reported: bool, now: float) -> EvCharging:
    base = {
        "listed": card["ev"],
        "points_total": card["ev_total"],
        "operators": card["ev_operators"],
        "max_power_kw": card["ev_max_power_kw"],
    }
    free = card["ev_available"]
    if not card["ev"]:
        summary = "EhParkLeh lists no EV charging here."
    elif free is None or feed is None or not reported:
        summary = f"{card['ev_total']} EV charging points. No live count of free ones."
    else:
        label = freshness(feed.fresh_until, now)
        return EvCharging(
            **base,
            points_free=free,
            freshness=label,
            read_at=when(feed.read_at),
            summary=f"{free} of {card['ev_total']} EV charging points free ({label}, read {tg.clock(feed.read_at)}).",
        )
    return EvCharging(**base, points_free=None, freshness=None, read_at=None, summary=summary)


def _price(card: dict, arrive: float) -> Price:
    """The published prices, in the operator's own words.

    Where there are two weekday prices, it also says which one applies at `arrive`.
    """
    rate, info = card["rate"], card["free_parking_info"]
    weekday = rate["weekday_raw"] or (rate["summary"] if rate["known"] else None)
    other, saturday, sunday = rate["weekday_other_raw"], rate["saturday_raw"], rate["sunday_ph_raw"]
    part = prices.price_at(rate, datetime.fromtimestamp(arrive, SGT))
    applies = f"{part.label}: {part.text}" if part and part.label else part and part.text
    free: Literal["yes", "no", "unknown"] = "unknown" if not info else "no" if info.upper() == "NO" else "yes"
    parts = [f"Weekdays: {'; then '.join(p for p in (weekday, other) if p)}"] if weekday or other else []
    parts += [f"On arrival at {tg.clock(arrive)}: {applies}"] if applies else []
    parts += [f"Saturdays: {saturday}"] if saturday else []
    parts += [f"Sundays and public holidays: {sunday}"] if sunday else []
    # The free hours come as "SUN & PH FR 7AM-10.30PM".
    parts += [f"Free hours: {info}"] if free == "yes" else []
    if not rate["known"]:
        parts.insert(0, rate["summary"] if rate["season_only"] else "Price not published")
    return Price(
        known=rate["known"],
        season_only=rate["season_only"],
        weekday=weekday,
        weekday_other_hours=other,
        weekday_at_arrival=applies,
        saturday=saturday,
        sunday_and_public_holiday=sunday,
        free_sunday_and_public_holiday=free,
        free_hours=info if free == "yes" else None,
        summary=". ".join(p.rstrip(". ") for p in parts) + ".",
    )
