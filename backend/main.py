import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from uuid import uuid4

from fastapi import FastAPI, Query, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from typing import Optional, Literal
import httpx
import math
import json
import os
import re
import sys
import time
import logging
from pathlib import Path

from restricted import RestrictedDataError, load_restricted_areas
import agent_tools
import arrival_forecast
import forecast_core
import maps_links
import prices
import telegram_bot as tg
import voice_notes
import trip_watch

# One definition of the cross-layer dedup radius for the build and the live
# /api/parking/osm layer alike (see backend/restricted.py for the precedent):
# the build folds Google/OSM candidates into a served record within
# DEDUPE_HARD_M on proximity alone, so a live Overpass pin that close to a
# served card is the same physical carpark by the codebase's own rule and is
# suppressed server-side rather than trusting every browser to redo it.
_ENRICH_DIR = Path(__file__).parent / "enrich"
if str(_ENRICH_DIR) not in sys.path:
    sys.path.append(str(_ENRICH_DIR))
from build_enriched import DEDUPE_HARD_M as OSM_DEDUP_M, pin_positions  # noqa: E402

# Load backend/.env for local dev if python-dotenv is installed. In production
# (e.g. Render) config comes from real environment variables and python-dotenv
# may be absent, so this is best-effort and must never crash startup.
try:
    from dotenv import load_dotenv

    load_dotenv(Path(__file__).parent / ".env")
except ModuleNotFoundError:
    pass

# Structured logging instead of silent except/pass + bare print().
logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger("ehparkleh")

# Per-process correlation values. They contain no host/account data and let
# runtime logs distinguish a normal cache refresh from a real process boot.
PROCESS_BOOT_ID = uuid4().hex[:12]
PROCESS_BOOTED_AT = datetime.now(timezone.utc).isoformat()
PROCESS_BOOT_MONOTONIC = time.monotonic()

# The commit this process was built from, reported by /health so a deploy can
# be verified from outside. Render sets RENDER_GIT_COMMIT on a Git-backed
# service; it is empty anywhere else (local dev, tests, a non-Git deploy), and
# an empty value must be read as "unknown", never as "up to date". The deploy
# workflow treats it that way - see .github/workflows/deploy-backend.yml.
DEPLOYED_COMMIT = os.getenv("RENDER_GIT_COMMIT", "")

# One upstream client is shared for the whole application lifetime so repeated
# cache refreshes reuse connections. Tests may still inject a purpose-built
# client into the cache accessors.
_upstream_client: Optional[httpx.AsyncClient] = None

# The arrival forecast (backend/arrival_forecast.py), or None when its model
# artefact is missing or unreadable: then /api/forecast answers 503 and the app
# shows no forecast line, and everything else is served as before.
_forecast_service: Optional[arrival_forecast.ForecastService] = None
# Web push for Trip mode (trip_watch.py): the trips being watched, in memory
# only, and the task that checks them once a minute.
_trip_store = trip_watch.TripStore()
_trip_watch_task: Optional[asyncio.Task] = None
# The Telegram bot (telegram_bot.py): None until TELEGRAM_BOT_TOKEN is set.
_telegram_bot: Optional[tg.Bot] = None
_telegram_tasks: list[asyncio.Task] = []

# Google Places API config (used by the Phase 1 enrichment crawler).
GOOGLE_PLACES_API_KEY = os.getenv("GOOGLE_PLACES_API_KEY", "")
GOOGLE_PLACES_MAX_CALLS = int(os.getenv("GOOGLE_PLACES_MAX_CALLS", "4000"))

# data.gov.sg live availability feed (keyless).
AVAILABILITY_URL = "https://api.data.gov.sg/v1/transport/carpark-availability"
# How long a fetched availability snapshot is reused before re-fetching.
# The feed refreshes about once a minute, so ~60s avoids hammering it while
# staying fresh enough.
AVAILABILITY_TTL_SECONDS = int(os.getenv("AVAILABILITY_TTL_SECONDS", "60"))

# LTA DataMall EV Charging Points (Batch) for live per-connector availability.
# EVCBatch returns a short-lived link to a JSON of every charger + its status.
# Needs a free DataMall AccountKey; without it, EV *filtering* still works from
# the static flag and only the live "N/M free" count is omitted.
LTA_DATAMALL_KEY = os.getenv("LTA_DATAMALL_KEY", "")
EVC_BATCH_URL = "https://datamall2.mytransport.sg/ltaodataservice/EVCBatch"
EV_AVAILABILITY_TTL_SECONDS = int(os.getenv("EV_AVAILABILITY_TTL_SECONDS", "60"))

# LTA DataMall Carpark Availability, the same AccountKey as EV. data.gov.sg above
# carries HDB only; this feed adds URA carparks and the LTA set of "major
# shopping malls and developments within Orchard, Marina, HarbourFront, Jurong
# Lake District" (DataMall API User Guide v6.11, section 2.12). It pages at 500
# rows per call via $skip and carries no total-lots figure.
DATAMALL_CARPARK_URL = "https://datamall2.mytransport.sg/ltaodataservice/CarParkAvailabilityv2"
DATAMALL_PAGE_SIZE = 500
# Bound on pages per refresh (10,000 rows, a few times the feed's size), so a
# misbehaving upstream that never returns a short page cannot loop forever.
DATAMALL_MAX_PAGES = 20
DATAMALL_AVAILABILITY_TTL_SECONDS = int(os.getenv("DATAMALL_AVAILABILITY_TTL_SECONDS", "60"))
# A cold process waits at most this long for its first DataMall snapshot. The
# HDB feed already gates the first search; mall counts are worth a short wait,
# not an unbounded one, and the refresh keeps running in the background after.
DATAMALL_EMPTY_WAIT_SECONDS = float(os.getenv("DATAMALL_EMPTY_WAIT_SECONDS", "4"))
# An LTA development's feed point is the building, a served record's point is
# often a carpark entrance off to one side, so the two can sit well apart for a
# large development. A name match is always required as well (see
# match_datamall_rows), so this radius only bounds how far apart they may be.
MALL_MATCH_RADIUS_M = 300.0
# An LTA development that joins no served record is served as a record of its
# own (ION Orchard, Paragon, JEM and other flagship malls the static dataset
# lacks), unless a served record of the same name already sits within this
# distance: then it is that record under another entrance, and a second card
# would show one mall twice. Wider than the join radius on purpose, as a
# duplicate card is worse than a mall left without one.
DATAMALL_DEDUP_RADIUS_M = 500.0
# Served ids of DataMall-only records. LTA's CarParkID is stable per development,
# so a card keeps its id from one refresh to the next. No dataset id uses this
# prefix.
DATAMALL_RECORD_ID_PREFIX = "datamall_lta_"

# OneMap place search (/api/geocode, /api/suggestions). OneMap's search answers
# 401 without a token, so the backend logs in with a free OneMap account
# (ONEMAP_EMAIL, ONEMAP_PASSWORD) and sends the token on every search. Both are
# secrets, set in the Render dashboard (see render.yaml), and are read at each
# login rather than at import, so tests and a redeploy pick them up. Never log
# them.
ONEMAP_SEARCH_URL = "https://www.onemap.gov.sg/api/common/elastic/search"
ONEMAP_TOKEN_URL = "https://www.onemap.gov.sg/api/auth/post/getToken"
# A token lasts 3 days (OneMap API docs, Authentication). Renew it this long
# before its stated expiry so a request never goes out with a dying token.
ONEMAP_TOKEN_REFRESH_MARGIN_SECONDS = 3600.0
# OneMap warns that repeated getToken calls can get an account rate-limit
# banned, so a failed login is not retried for this long: searches in the
# meantime answer 503 at once instead of each trying to log in again.
ONEMAP_LOGIN_RETRY_SECONDS = 60.0
# Used only if a login reply carries no readable expiry. The 401 retry still
# covers a token that dies sooner.
ONEMAP_FALLBACK_TOKEN_LIFETIME_SECONDS = 24 * 3600.0
PLACE_SEARCH_UNAVAILABLE = "Place search is temporarily unavailable"

# Input bounds. Rejecting coordinates outside Singapore (and capping radius) also
# keeps inf/nan out of the distance math and the Overpass query, and stops an
# oversized radius from turning into an expensive/abusive upstream request.
SG_LAT_MIN, SG_LAT_MAX = 1.13, 1.50
SG_LON_MIN, SG_LON_MAX = 103.55, 104.15
MIN_RADIUS_M, MAX_RADIUS_M = 50, 2000

@asynccontextmanager
async def lifespan(_app: FastAPI):
    # Load the static carpark dataset once at startup.
    global _carpark_cache, _upstream_client
    global _avail_refresh_task, _ev_refresh_task, _datamall_refresh_task
    global _forecast_service, _trip_watch_task, _telegram_bot, _telegram_tasks
    _carpark_cache = load_carpark_records()
    # Load the restricted-area polygons up front so a missing or truncated set
    # aborts the boot instead of silently serving unfiltered results.
    restricted_areas = get_restricted_areas()
    _upstream_client = httpx.AsyncClient(timeout=httpx.Timeout(20.0, connect=10.0))
    _forecast_service = load_forecast_service()
    logger.info(
        "process_boot boot_id=%s booted_at=%s carparks=%d data_file=%s restricted_areas=%d",
        PROCESS_BOOT_ID,
        PROCESS_BOOTED_AT,
        len(_carpark_cache),
        _data_file().name,
        len(restricted_areas),
    )
    try:
        # Seed last-good live snapshots without delaying application readiness.
        # The same single-flight helper is used by /health, so a scheduled
        # health ping repairs an empty/expired cache before the next search.
        prime_live_feed_caches(trigger="startup")
        if _forecast_service is not None:
            _forecast_service.prime()
        if web_push_config() is not None:
            _trip_watch_task = asyncio.create_task(_trip_watch_loop(), name="trip-watch")
        logger.info("web_push configured=%s", web_push_config() is not None)
        _telegram_bot, _telegram_tasks = start_telegram_bot()
        logger.info("telegram configured=%s", _telegram_bot is not None)
        async with _agent_tools.run():
            yield
    finally:
        if _telegram_bot is not None:
            pending = _telegram_tasks + list(_telegram_bot._tasks)
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            _telegram_bot, _telegram_tasks = None, []
        if _trip_watch_task is not None:
            _trip_watch_task.cancel()
            await asyncio.gather(_trip_watch_task, return_exceptions=True)
            _trip_watch_task = None
        # A shutdown must not leave refresh tasks using a client that has just
        # been closed. Cancellation does not alter the last-good snapshots.
        refresh_tasks = [
            task
            for task in (_avail_refresh_task, _ev_refresh_task, _datamall_refresh_task)
            if task is not None and not task.done()
        ]
        for task in refresh_tasks:
            task.cancel()
        if refresh_tasks:
            await asyncio.gather(*refresh_tasks, return_exceptions=True)
        _avail_refresh_task = None
        _ev_refresh_task = None
        _datamall_refresh_task = None
        if _forecast_service is not None:
            await _forecast_service.close()
            _forecast_service = None
        await _upstream_client.aclose()
        _upstream_client = None


app = FastAPI(title="EhParkLeh API", version="2", lifespan=lifespan)

# CORS: the production frontend + local dev + native (Capacitor) origins are
# always allowed; add any extra web origin(s) via the ALLOWED_ORIGINS env var
# (comma-separated). No wildcard in production.
_PROD_ORIGINS = [
    "https://ehparkleh.vercel.app",                     # production frontend (Vercel)
]
_BASE_ORIGINS = [
    "http://localhost:5173", "http://localhost:4173",   # vite dev / preview
    "capacitor://localhost", "ionic://localhost",        # iOS Capacitor
    "http://localhost",                                  # Android Capacitor
]
_EXTRA_ORIGINS = [o.strip() for o in os.getenv("ALLOWED_ORIGINS", "").split(",") if o.strip()]
ALLOWED_ORIGINS = _PROD_ORIGINS + _BASE_ORIGINS + _EXTRA_ORIGINS

app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    # Read-only, except that Trip mode's web push registers and ends a trip.
    allow_methods=["GET", "PUT", "DELETE"],
    allow_headers=["*"],
    expose_headers=[
        "Server-Timing",
        "Timing-Allow-Origin",
        "X-EhParkLeh-Availability-State",
        "X-EhParkLeh-Availability-Fresh-Until",
        "X-EhParkLeh-Datamall-State",
        "X-EhParkLeh-Ev-State",
        "X-EhParkLeh-Ev-Fresh-Until",
        "X-EhParkLeh-Generated-At",
        "X-EhParkLeh-Osm-State",
    ],
)

# ---------------------------------------------------------------------------
# Category mapping
# ---------------------------------------------------------------------------
# The enriched dataset stores fine-grained categories; the UI filters by a
# small, stable set. This maps the dataset category -> the public filter value.
CategoryFilter = Literal["HDB", "Mall", "Street", "Private"]

_CATEGORY_MAP = {
    "HDB Estate": "HDB",
    "Mall": "Mall",
    "Street (URA)": "Street",
    "Commercial/Private": "Private",
}


def to_filter_category(dataset_category: Optional[str]) -> Optional[str]:
    """Collapse a dataset category into the public filter category."""
    if dataset_category is None:
        return None
    return _CATEGORY_MAP.get(dataset_category, dataset_category)


# ---------------------------------------------------------------------------
# Pydantic response models
# ---------------------------------------------------------------------------
class Suggestion(BaseModel):
    address: str
    lat: float
    lon: float


class GeocodeResult(BaseModel):
    lat: float
    lon: float
    address: str


class ResolvedRate(BaseModel):
    # The resolved, plain-English-ish price summary for a carpark.
    # Anything we cannot parse stays null / "unknown" rather than a faked value.
    known: bool = False
    summary: str = "unknown"
    # HDB lists no short-term parking here and we hold no rate. `known` stays
    # False: there is no price, and `summary` says why.
    season_only: bool = False
    # The year of a price known to be old; its text says so too.
    as_of: Optional[int] = None
    first_hour: Optional[float] = None
    # Only a price per half hour; subsequent_price and _minutes hold any step.
    subsequent_half_hour: Optional[float] = None
    subsequent_price: Optional[float] = None
    subsequent_minutes: Optional[int] = None
    # Where a carpark has a second weekday price (usually the evening one), the
    # one in force now, in a few words, and what its first hour costs. Null with
    # one weekday price, at a weekend or public holiday, or when no hours are given.
    now: Optional[str] = None
    now_first_hour: Optional[float] = None
    weekday_raw: Optional[str] = None
    weekday_other_raw: Optional[str] = None
    saturday_raw: Optional[str] = None
    sunday_ph_raw: Optional[str] = None


class Carpark(BaseModel):
    id: str
    name: Optional[str] = None
    address: str
    lat: float
    lon: float
    distance_m: int
    lots_available: Optional[int] = None
    total_lots: Optional[int] = None
    type: Optional[str] = None
    category: Optional[str] = None
    rate: ResolvedRate
    free_parking_info: Optional[str] = None
    sources: list[str] = []
    # EV charging (LTA DataMall). ev_available is live (null when the feed is
    # unavailable or no key is configured); the rest is static from the dataset.
    ev: bool = False
    ev_total: Optional[int] = None
    ev_available: Optional[int] = None
    ev_operators: list[str] = []
    ev_max_power_kw: Optional[float] = None
    # Self-service car wash (Beaver / QE) inside the carpark, from Google Places.
    carwash: bool = False
    carwash_operator: Optional[str] = None


class ForecastItem(BaseModel):
    carpark: str
    # The model's median: the line on the card reads "About <lots_available>".
    lots_available: int
    # The 80 % range: the 10th and 90th percentiles.
    p10: int
    p90: int
    # The time the forecast is for, Singapore time (ISO 8601).
    at: str


class ForecastGap(BaseModel):
    carpark: str
    # not_modelled: no history for it (not an HDB feed carpark, or one the
    #   model excludes); no_live_reading: no usable count right now.
    reason: str


class ForecastResponse(BaseModel):
    # The live snapshot the forecast starts from, and the time it is for.
    origin: str
    at: str
    forecasts: list[ForecastItem]
    unavailable: list[ForecastGap]
    model_version: int
    history_to: str


class OsmParking(BaseModel):
    id: str
    name: str
    lat: float
    lon: float
    distance_m: int
    source: str = "osm"
    fee: Optional[str] = None
    parking_type: Optional[str] = None
    capacity: Optional[str] = None


# Carpark locations are static: loaded once at startup, never re-fetched.
_carpark_cache: list[dict] = []

# Restricted-area polygons (army camps, air/naval bases, prisons) are static too.
# Loaded once and reused; see restricted.py for why this layer, the static
# dataset loader and the build share one definition.
_restricted_areas = None


def get_restricted_areas():
    """Return the shared restricted-area index, loading it on first use.

    Raises RestrictedDataError if the polygons are missing or implausibly small.
    Failing is deliberate: serving with no filter is what put carparks inside
    Kranji Camp in front of users, so an absent polygon set must never degrade
    quietly into "nothing is restricted".
    """
    global _restricted_areas
    if _restricted_areas is None:
        _restricted_areas = load_restricted_areas()
    return _restricted_areas


# ---------------------------------------------------------------------------
# Geometry helpers
# ---------------------------------------------------------------------------
def haversine(lat1, lon1, lat2, lon2):
    """Great-circle distance in metres (accounts for Earth's curvature)."""
    R = 6371000
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * R * math.atan2(math.sqrt(a), math.sqrt(1 - a))


# Degrees-per-metre at Singapore latitudes, used only to draw a generous
# bounding box around a batch of points. Latitude is near-constant; longitude
# shrinks with cos(lat), so the box is sized off the widest cosine in the batch
# and is therefore never narrower than the true circle.
_M_PER_DEG_LAT = 111_195.0
_M_PER_DEG_LON_EQ = 111_320.0


def _served_records() -> list[dict]:
    """Every record a search can return: the static dataset, then the malls the
    last DataMall snapshot serves as records of their own (see
    datamall_only_records). The OSM overlay dedups against both, so a mall pin
    is not shown again beside its DataMall card."""
    extra = _datamall_cache.get("records") or []
    return _carpark_cache + extra if extra else _carpark_cache


def served_near(points: list[tuple[float, float]], margin_m: float) -> list[dict]:
    """Served records that could sit within margin_m of any of `points`.

    A cheap one-pass bounding-box prefilter over the whole dataset, so the
    per-point proximity test that follows walks a handful of neighbours instead
    of all ~3,500 served records. The box is deliberately loose: it may admit a
    record the exact test then rejects, but it never drops one that is genuinely
    within margin_m.
    """
    if not _carpark_cache or not points:
        return []
    records = _served_records()
    lats = [p[0] for p in points]
    lons = [p[1] for p in points]
    lat_min, lat_max = min(lats), max(lats)
    lon_min, lon_max = min(lons), max(lons)
    d_lat = margin_m / _M_PER_DEG_LAT
    widest_lat = max(abs(lat_min), abs(lat_max))
    d_lon = margin_m / (_M_PER_DEG_LON_EQ * max(math.cos(math.radians(widest_lat)), 0.01))
    lat_min, lat_max = lat_min - d_lat, lat_max + d_lat
    lon_min, lon_max = lon_min - d_lon, lon_max + d_lon
    return [
        cp
        for cp in records
        if any(
            lat_min <= lat <= lat_max and lon_min <= lon <= lon_max
            for lat, lon in pin_positions(cp)
        )
    ]


def merges_with_served(
    lat: float, lon: float, candidates: Optional[list[dict]] = None
) -> bool:
    """True when a live OSM pin is the same physical carpark as some served card.

    The build already folds crawled OSM/Google candidates into served records
    within OSM_DEDUP_M on proximity alone; without this check the live Overpass
    layer re-pinned those same carparks in the 60-90m band the browser's own net
    lets through. Suppression here is what makes one physical carpark appear at
    most once. With the dataset not yet loaded it suppresses nothing rather than
    everything.

    `candidates` is the served subset a caller has already narrowed down for a
    batch of pins (see served_near); it must contain every served record within
    OSM_DEDUP_M of (lat, lon). Omitted, every served record is scanned.
    """
    records = _served_records() if candidates is None else candidates
    if not records:
        return False
    return any(
        haversine(lat, lon, pin_lat, pin_lon) <= OSM_DEDUP_M
        for cp in records
        for pin_lat, pin_lon in pin_positions(cp)
    )


# ---------------------------------------------------------------------------
# Rates resolution (replaces the lat/lon bounding-box pricing hack)
# ---------------------------------------------------------------------------
SEASON_ONLY_SUMMARY = "Season parking only"


def resolve_rate(
    rates: Optional[dict], season_only: bool = False, at: Optional[datetime] = None
) -> ResolvedRate:
    """Turn a parsed LTA-style rates blob into a ResolvedRate, for the time `at`
    (Singapore time; now when omitted).

    Returns an "unknown" rate (known=False) when there is nothing usable,
    so callers never see a fabricated price. With no price, a carpark HDB lists
    without short-term parking reads "Season parking only" instead.
    """
    no_price = (
        ResolvedRate(summary=SEASON_ONLY_SUMMARY, season_only=True)
        if season_only
        else ResolvedRate()
    )
    if not rates or not isinstance(rates, dict):
        return no_price

    inner = rates.get("rates") if isinstance(rates.get("rates"), dict) else rates

    weekday = inner.get("weekday_1") if isinstance(inner.get("weekday_1"), dict) else {}
    saturday = inner.get("saturday") if isinstance(inner.get("saturday"), dict) else {}
    sunday = (
        inner.get("sunday_publicholiday")
        if isinstance(inner.get("sunday_publicholiday"), dict)
        else {}
    )

    first_hour = weekday.get("first_hour")
    sub_half = weekday.get("subsequent_half_hour")
    sub_price = weekday.get("subsequent_price", sub_half)
    sub_minutes = weekday.get("subsequent_minutes", 30 if sub_half is not None else None)
    weekday_raw = weekday.get("raw")
    other = inner.get("weekday_2") if isinstance(inner.get("weekday_2"), dict) else {}
    both = prices.weekday_prices(weekday_raw, other.get("raw"), saturday.get("raw"))
    in_force = both.at(at or datetime.fromtimestamp(time.time(), arrival_forecast.SGT)) if both else None
    as_of = rates.get("as_of")

    summary = "unknown"
    if both or (isinstance(first_hour, (int, float)) and isinstance(sub_price, (int, float))):
        one = prices.Price(first=first_hour, block=sub_price, minutes=sub_minutes)
        summary = f"{both or prices.sentence(one)} (weekday)"
        if as_of:
            summary += f" ({as_of} price)"
    elif weekday_raw:
        summary = weekday_raw

    known = bool(weekday_raw or first_hour is not None or sub_half is not None)

    if not known:
        return no_price

    return ResolvedRate(
        known=True,
        summary=summary,
        as_of=as_of,
        first_hour=first_hour if isinstance(first_hour, (int, float)) else None,
        subsequent_half_hour=sub_half if isinstance(sub_half, (int, float)) else None,
        subsequent_price=sub_price if isinstance(sub_price, (int, float)) else None,
        subsequent_minutes=sub_minutes,
        now=prices.short(in_force) if in_force else None,
        now_first_hour=in_force.price.one_hour if in_force else None,
        weekday_raw=weekday_raw,
        weekday_other_raw=other.get("raw") if both else None,
        saturday_raw=saturday.get("raw"),
        sunday_ph_raw=sunday.get("raw"),
    )


# ---------------------------------------------------------------------------
# Data loading
# ---------------------------------------------------------------------------
def _data_file() -> Path:
    """Prefer the enriched dataset; fall back to the geocoded snapshot."""
    base = Path(__file__).parent
    enriched = base / "carparks_enriched.json"
    if enriched.exists():
        return enriched
    return base / "carparks_geocoded.json"


def load_carpark_records() -> list[dict]:
    """Load and normalise carpark records from disk into the cache shape.

    The restricted filter is applied here, not only in the build. /api/carparks
    used to trust enrich/build_enriched.py to have voided camp/base/prison rows
    already, which held for carparks_enriched.json but not for the
    carparks_geocoded.json fallback _data_file() drops to when that artifact is
    missing: ten of its SVY21-fallback coordinates land inside camp land, and
    each was served with a working navigation deep link. Filtering the records
    as they load makes the rule hold for whichever dataset backs the deploy.

    Raises RestrictedDataError (via get_restricted_areas) rather than loading an
    unfiltered dataset, which is the same fail-closed contract restricted.py and
    /api/parking/osm keep.
    """
    restricted_areas = get_restricted_areas()
    data_file = _data_file()
    with open(data_file) as f:
        records = json.load(f)

    excluded = 0
    out: list[dict] = []
    for cp in records:
        if restricted_areas.contains(cp["lat"], cp["lon"]):
            excluded += 1
            continue
        # Enriched records carry richer fields; geocoded fallback records do
        # not. Use .get() throughout so both shapes load cleanly.
        out.append(
            {
                "id": cp["id"],
                "name": cp.get("name") or cp.get("address"),
                "address": cp.get("address") or cp.get("name") or "Unnamed carpark",
                "lat": cp["lat"],
                "lon": cp["lon"],
                "type": cp.get("type"),
                "category": to_filter_category(cp.get("category")),
                "rates": cp.get("rates"),
                # HDB's own answer to "is there short-term parking here".
                "season_only": str(
                    (cp.get("hdb_info") or {}).get("short_term_parking")
                ).upper()
                == "NO",
                # Where a second pin of this carpark was folded into it.
                "merged_pins": cp.get("merged_pins", []),
                "free_parking_info": cp.get("free_parking", cp.get("free_parking_info")),
                # Key used against the live availability feed.
                "availability_key": cp.get("availability_key", cp["id"]),
                "sources": cp.get("sources", []),
                # Google's name for the place, a second name the DataMall
                # development matcher may recognise (e.g. "Tang Plaza").
                "google_name": cp.get("google_name"),
                # URA's own car-lot count, the denominator for a live URA count.
                "ura_car_lots": ((cp.get("ura_info") or {}).get("lot_counts") or {}).get(
                    "Car Lots"
                ),
                # EV charging (static layer; ev_cp_ids join the live feed).
                "ev": bool(cp.get("ev")),
                "ev_cp_ids": cp.get("ev_cp_ids", []),
                "ev_total": cp.get("ev_total"),
                "ev_operators": cp.get("ev_operators", []),
                "ev_max_power_kw": cp.get("ev_max_power_kw"),
                "carwash": bool(cp.get("carwash")),
                "carwash_operator": cp.get("carwash_operator"),
            }
        )
    if excluded:
        logger.info(
            "dataset_restricted_excluded data_file=%s excluded=%d kept=%d",
            data_file.name,
            excluded,
            len(out),
        )
    return out


# ---------------------------------------------------------------------------
# Availability fetch with an in-memory TTL cache
# ---------------------------------------------------------------------------
# _avail_cache holds the most recent parsed snapshot and its freshness window.
_avail_cache: dict = {"data": None, "fetched_at": 0.0}
_avail_refresh_task: Optional[asyncio.Task[bool]] = None


@dataclass
class CacheTiming:
    """Request-local cache metadata used for logs and Server-Timing."""

    state: str = "empty"
    refresh: str = "none"
    duration_ms: float = 0.0
    fresh_until: Optional[float] = None


def _live_feed_snapshot(data: dict, ttl_seconds: int) -> dict:
    snapshot_at = time.time()
    return {
        "data": data,
        "fetched_at": time.monotonic(),
        "fresh_until": snapshot_at + ttl_seconds,
    }


def _active_upstream_client(client: Optional[httpx.AsyncClient] = None):
    if client is not None:
        return client
    if _upstream_client is None:
        raise RuntimeError("Upstream client is unavailable outside application lifespan")
    return _upstream_client


def _parse_availability(payload: dict) -> dict:
    """Flatten the data.gov.sg payload into {carpark_number: {...}} for car lots."""
    avail: dict = {}
    for item in payload["items"][0]["carpark_data"]:
        for lot in item["carpark_info"]:
            if lot["lot_type"] == "C":  # car lots only
                avail[item["carpark_number"]] = {
                    "lots_available": int(lot["lots_available"]),
                    "total_lots": int(lot["total_lots"]),
                }
    return avail


async def _refresh_availability(client: Optional[httpx.AsyncClient] = None) -> bool:
    """Fetch and atomically publish a new availability snapshot."""
    global _avail_cache

    started = time.perf_counter()
    retained_snapshot = _avail_cache["data"] is not None
    try:
        upstream = _active_upstream_client(client)
        resp = await upstream.get(AVAILABILITY_URL, timeout=15.0)
        resp.raise_for_status()
        avail = _parse_availability(resp.json())
        # Replace the cache object only after fetch + parse both succeed, so a
        # reader can observe either the complete old snapshot or complete new
        # snapshot, never a partially updated pair of fields.
        _avail_cache = _live_feed_snapshot(avail, AVAILABILITY_TTL_SECONDS)
        logger.info(
            "upstream_refresh phase=availability result=success duration_ms=%.1f "
            "records=%d boot_id=%s",
            (time.perf_counter() - started) * 1000,
            len(avail),
            PROCESS_BOOT_ID,
        )
        return True
    except asyncio.CancelledError:
        logger.info(
            "upstream_refresh phase=availability result=cancelled duration_ms=%.1f boot_id=%s",
            (time.perf_counter() - started) * 1000,
            PROCESS_BOOT_ID,
        )
        raise
    except Exception as exc:
        # Log only the exception class so upstream request details cannot leak
        # into telemetry.
        logger.warning(
            "upstream_refresh phase=availability result=failure duration_ms=%.1f "
            "cache_retained=%s error_type=%s boot_id=%s",
            (time.perf_counter() - started) * 1000,
            retained_snapshot,
            type(exc).__name__,
            PROCESS_BOOT_ID,
        )
        return False


def _clear_availability_refresh(task: asyncio.Task[bool]) -> None:
    global _avail_refresh_task
    if _avail_refresh_task is task:
        _avail_refresh_task = None
    try:
        task.result()
    except asyncio.CancelledError:
        pass
    except Exception:
        # _refresh_availability handles expected failures. Keep this guard so
        # an unexpected programming error is still retrieved and visible.
        logger.exception("Availability refresh task failed unexpectedly")


def _start_availability_refresh(
    client: Optional[httpx.AsyncClient] = None,
) -> tuple[asyncio.Task[bool], str]:
    """Return the one in-flight refresh task, creating it if needed."""
    global _avail_refresh_task
    if _avail_refresh_task is not None and not _avail_refresh_task.done():
        return _avail_refresh_task, "inflight"
    task = asyncio.create_task(
        _refresh_availability(client), name="refresh-carpark-availability"
    )
    _avail_refresh_task = task
    task.add_done_callback(_clear_availability_refresh)
    return task, "scheduled"


async def get_availability(
    client: Optional[httpx.AsyncClient] = None,
    timing: Optional[CacheTiming] = None,
) -> dict:
    """Return availability with stale-while-revalidate and single-flight fetches.

    A cache hit is returned directly. An expired last-good snapshot is returned
    immediately while one background task refreshes it. Only an empty cache
    awaits the shared refresh task, preserving the cold-process behavior.
    """
    phase = timing if timing is not None else CacheTiming()
    started = time.perf_counter()
    try:
        now = time.monotonic()
        cache = _avail_cache
        cached = cache["data"]
        if (
            cached is not None
            and (now - cache["fetched_at"]) < AVAILABILITY_TTL_SECONDS
        ):
            phase.state = "hit"
            phase.fresh_until = cache.get("fresh_until")
            return cached

        task, refresh_state = _start_availability_refresh(client)
        if cached is not None:
            phase.state = "stale"
            phase.refresh = f"background-{refresh_state}"
            phase.fresh_until = cache.get("fresh_until")
            return cached

        phase.state = "empty"
        phase.refresh = f"awaited-{refresh_state}"
        await task
        cache = _avail_cache
        phase.fresh_until = cache.get("fresh_until")
        return cache["data"] or {}
    finally:
        phase.duration_ms = (time.perf_counter() - started) * 1000


# EV charger availability: {evCpId: status}, "0" occupied / "1" available /
# "" | "100" not available. TTL-cached like the carpark feed.
_ev_avail_cache: dict = {"data": None, "fetched_at": 0.0}
_ev_refresh_task: Optional[asyncio.Task[bool]] = None


def _parse_ev_availability(payload: dict) -> dict:
    """Flatten the EVC batch file into {evCpId: status}."""
    status: dict = {}
    for loc in payload.get("evLocationsData") or []:
        for cp in loc.get("chargingPoints") or []:
            for pt in cp.get("plugTypes") or []:
                for ev in pt.get("evIds") or []:
                    cpid = ev.get("evCpId")
                    if cpid:
                        status[cpid] = ev.get("status")
    return status


async def _refresh_ev_availability(client: Optional[httpx.AsyncClient] = None) -> bool:
    """Fetch and atomically publish a new EV connector snapshot."""
    global _ev_avail_cache

    started = time.perf_counter()
    retained_snapshot = _ev_avail_cache["data"] is not None
    try:
        upstream = _active_upstream_client(client)
        meta = await upstream.get(
            EVC_BATCH_URL,
            headers={"AccountKey": LTA_DATAMALL_KEY, "accept": "application/json"},
            timeout=20.0,
        )
        meta.raise_for_status()
        value = meta.json().get("value") or []
        link = value[0]["Link"] if value and value[0].get("Link") else None
        if not link:
            raise RuntimeError("EVCBatch returned no download link")
        # The link is a short-lived (5 min) pre-signed S3 URL; download at once.
        file_resp = await upstream.get(link, timeout=20.0)
        file_resp.raise_for_status()
        status_map = _parse_ev_availability(file_resp.json())
        _ev_avail_cache = _live_feed_snapshot(status_map, EV_AVAILABILITY_TTL_SECONDS)
        logger.info(
            "upstream_refresh phase=ev result=success duration_ms=%.1f connectors=%d boot_id=%s",
            (time.perf_counter() - started) * 1000,
            len(status_map),
            PROCESS_BOOT_ID,
        )
        return True
    except asyncio.CancelledError:
        logger.info(
            "upstream_refresh phase=ev result=cancelled duration_ms=%.1f boot_id=%s",
            (time.perf_counter() - started) * 1000,
            PROCESS_BOOT_ID,
        )
        raise
    except Exception as exc:
        # Do not emit exception text or tracebacks here: failures downloading a
        # signed batch URL can otherwise place that short-lived secret in logs.
        logger.warning(
            "upstream_refresh phase=ev result=failure duration_ms=%.1f "
            "cache_retained=%s error_type=%s boot_id=%s",
            (time.perf_counter() - started) * 1000,
            retained_snapshot,
            type(exc).__name__,
            PROCESS_BOOT_ID,
        )
        return False


def _clear_ev_refresh(task: asyncio.Task[bool]) -> None:
    global _ev_refresh_task
    if _ev_refresh_task is task:
        _ev_refresh_task = None
    try:
        task.result()
    except asyncio.CancelledError:
        pass
    except Exception:
        logger.exception("EV refresh task failed unexpectedly")


def _start_ev_refresh(
    client: Optional[httpx.AsyncClient] = None,
) -> tuple[asyncio.Task[bool], str]:
    """Return the one in-flight EV refresh task, creating it if needed."""
    global _ev_refresh_task
    if _ev_refresh_task is not None and not _ev_refresh_task.done():
        return _ev_refresh_task, "inflight"
    task = asyncio.create_task(_refresh_ev_availability(client), name="refresh-ev-availability")
    _ev_refresh_task = task
    task.add_done_callback(_clear_ev_refresh)
    return task, "scheduled"


async def get_ev_availability(
    client: Optional[httpx.AsyncClient] = None,
    timing: Optional[CacheTiming] = None,
) -> dict:
    """Return EV status with stale-while-revalidate and single-flight fetches."""
    phase = timing if timing is not None else CacheTiming()
    started = time.perf_counter()
    try:
        if not LTA_DATAMALL_KEY:
            phase.state = "disabled"
            return {}

        now = time.monotonic()
        cache = _ev_avail_cache
        cached = cache["data"]
        if (
            cached is not None
            and (now - cache["fetched_at"]) < EV_AVAILABILITY_TTL_SECONDS
        ):
            phase.state = "hit"
            phase.fresh_until = cache.get("fresh_until")
            return cached

        task, refresh_state = _start_ev_refresh(client)
        if cached is not None:
            phase.state = "stale"
            phase.refresh = f"background-{refresh_state}"
            phase.fresh_until = cache.get("fresh_until")
            return cached

        phase.state = "empty"
        phase.refresh = f"awaited-{refresh_state}"
        await task
        cache = _ev_avail_cache
        phase.fresh_until = cache.get("fresh_until")
        return cache["data"] or {}
    finally:
        phase.duration_ms = (time.perf_counter() - started) * 1000


# ---------------------------------------------------------------------------
# LTA DataMall Carpark Availability: URA and major-mall counts
# ---------------------------------------------------------------------------
# The published snapshot is already joined to served records:
# {served carpark id: {"lots_available": int, "total_lots": int | None}}, and
# under "records" it carries the malls served as records of their own (see
# datamall_only_records), published with their counts in one swap.
# Joining once per refresh keeps the matcher off the per-search path.
_datamall_cache: dict = {"data": None, "fetched_at": 0.0}
_datamall_refresh_task: Optional[asyncio.Task[bool]] = None
# The unmatched and added LTA development names last logged, so each log line
# repeats only when its set changes instead of once a minute.
_datamall_unmatched_logged: Optional[frozenset] = None
_datamall_added_logged: Optional[frozenset] = None


@dataclass(frozen=True)
class DatamallRow:
    """One car-lot row of CarParkAvailabilityv2."""

    carpark_id: str
    agency: str
    development: str
    lat: Optional[float]
    lon: Optional[float]
    lots_available: int


def _parse_datamall_rows(rows: list) -> list[DatamallRow]:
    """Keep the URA and LTA car-lot rows of one or more feed pages.

    HDB rows are dropped on purpose: data.gov.sg stays the one HDB source, with
    the total-lots figure this feed lacks. Motorcycle (Y) and heavy-vehicle (H)
    rows are dropped as the data.gov.sg path drops non-car lots. A row that does
    not parse is skipped rather than failing the whole snapshot. AvailableLots is
    documented as a number but tolerated as a numeric string.
    """
    out: list[DatamallRow] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        agency = str(row.get("Agency") or "").strip().upper()
        if agency not in {"URA", "LTA"} or str(row.get("LotType") or "").strip() != "C":
            continue
        carpark_id = str(row.get("CarParkID") or "").strip()
        try:
            lots = int(str(row.get("AvailableLots")).strip())
        except (TypeError, ValueError):
            continue
        if not carpark_id or lots < 0:
            continue
        lat = lon = None
        parts = str(row.get("Location") or "").split()
        if len(parts) == 2:
            try:
                lat, lon = float(parts[0]), float(parts[1])
            except ValueError:
                lat = lon = None
        if lat is not None and not (math.isfinite(lat) and math.isfinite(lon)):
            lat = lon = None
        out.append(
            DatamallRow(
                carpark_id=carpark_id,
                agency=agency,
                development=str(row.get("Development") or "").strip(),
                lat=lat,
                lon=lon,
                lots_available=lots,
            )
        )
    return out


# Words that say "this is a carpark" rather than which one it is.
_NAME_STOPWORDS = frozenset(
    {
        "car", "park", "carpark", "carparks", "parking", "the", "entrance",
        "multi", "storey", "mscp", "basement", "lobby", "at", "of", "and", "near",
        "to", "cp",
    }
)
# Words that name a district or a kind of building. One of these alone
# ("Orchard", "Plaza") is too vague to stand as a match.
_NAME_GENERIC = frozenset(
    {
        "orchard", "marina", "bay", "harbourfront", "harbfront", "jurong", "lake",
        "district", "east", "west", "city", "plaza", "centre", "center", "square",
        "mall", "tower", "towers", "building", "road", "street", "point", "hub",
        "shopping",
    }
)


def _name_words(name: Optional[str]) -> list[str]:
    """The identifying words of a name, in order, carpark boilerplate removed."""
    if not name:
        return []
    return [w for w in re.findall(r"[a-z0-9]+", name.lower()) if w not in _NAME_STOPWORDS]


def _names_match(development: str, record: dict) -> bool:
    """True when an LTA development name and a served record name the same place.

    One name's words must all appear in the other's ("Suntec City" and "Suntec
    City Carpark A"), checked against the record's name, address and Google
    name; or, ignoring spaces, one must contain the other ("VivoCity" and "Vivo
    City P3"). A one-word shorter name must be a specific word, so "Orchard"
    alone never matches "Orchard Central".
    """
    dev_words = _name_words(development)
    if not dev_words:
        return False
    dev = frozenset(dev_words)
    for name in (record.get("name"), record.get("address"), record.get("google_name")):
        rec_words = _name_words(name)
        if not rec_words:
            continue
        rec = frozenset(rec_words)
        smaller = dev if len(dev) <= len(rec) else rec
        if len(smaller) < 2 and not (smaller - _NAME_GENERIC):
            continue
        if dev <= rec or rec <= dev:
            return True
        short, long = sorted(("".join(dev_words), "".join(rec_words)), key=len)
        if len(short) >= 6 and short in long:
            return True
    return False


def match_datamall_rows(
    rows: list[DatamallRow], records: list[dict]
) -> tuple[dict, list[str]]:
    """Join feed rows to listed records; return (counts by record id, unmatched).

    The unmatched LTA development names are every mall row that joined no
    listed record; join_datamall_feed serves the ones it can as records of
    their own.
    """
    out, lta_rows, matched_rows = _join_datamall_rows(rows, records)
    unmatched = sorted(
        row.development or row.carpark_id
        for row_id, row in lta_rows.items()
        if row_id not in matched_rows
    )
    return out, unmatched


def _join_datamall_rows(
    rows: list[DatamallRow], records: list[dict]
) -> tuple[dict, dict[str, DatamallRow], set[str]]:
    """Join feed rows to listed records.

    Returns (counts by record id, the LTA rows by CarParkID, the CarParkIDs of
    the LTA rows that joined a record).

    URA rows join by code: a URA CarParkID is the same parking-place code the
    dataset keeps as a URA record's availability_key, and the denominator is
    URA's own car-lot count for that place when the live count fits inside it.

    LTA rows (the malls) carry no code the dataset knows, so they join a record
    that both sits within MALL_MATCH_RADIUS_M of the development and shares its
    name. Only records without a government (HDB/URA) source are candidates, as
    those already have their own feed. The join is one-to-one, closest pairs
    first, so one development never lights up two cards and one card never takes
    two developments' counts. The mall feed has no total, so total_lots is None.
    """
    out: dict = {}
    ura_by_code = {
        str(cp["availability_key"]): cp
        for cp in records
        if "ura" in (cp.get("sources") or []) and cp.get("availability_key")
    }
    lta_rows: dict[str, DatamallRow] = {}
    for row in rows:
        if row.agency == "URA":
            cp = ura_by_code.get(row.carpark_id)
            if cp is None:
                continue
            total = cp.get("ura_car_lots")
            if not isinstance(total, int) or total <= 0 or row.lots_available > total:
                total = None
            out[cp["id"]] = {"lots_available": row.lots_available, "total_lots": total}
        else:
            lta_rows[row.carpark_id] = row

    candidates = [
        cp
        for cp in records
        if not {"hdb", "ura"} & set(cp.get("sources") or []) and cp["id"] not in out
    ]
    # A cheap box prefilter before haversine, sized at Singapore's northern edge
    # (1.5 degrees), where a degree of longitude is shortest, so it never cuts
    # off a record that is genuinely within the radius.
    d_lat = MALL_MATCH_RADIUS_M / _M_PER_DEG_LAT
    d_lon = MALL_MATCH_RADIUS_M / (_M_PER_DEG_LON_EQ * math.cos(math.radians(SG_LAT_MAX)))
    pairs: list[tuple[float, str, str]] = []
    for row in lta_rows.values():
        if row.lat is None or row.lon is None:
            continue
        for cp in candidates:
            if abs(cp["lat"] - row.lat) > d_lat or abs(cp["lon"] - row.lon) > d_lon:
                continue
            dist = haversine(row.lat, row.lon, cp["lat"], cp["lon"])
            if dist <= MALL_MATCH_RADIUS_M and _names_match(row.development, cp):
                pairs.append((dist, row.carpark_id, cp["id"]))

    matched_rows: set[str] = set()
    for _dist, row_id, record_id in sorted(pairs):
        if row_id in matched_rows or record_id in out:
            continue
        matched_rows.add(row_id)
        out[record_id] = {
            "lots_available": lta_rows[row_id].lots_available,
            "total_lots": None,
        }
    return out, lta_rows, matched_rows


def _feed_id_order(carpark_id: str) -> tuple[int, int, str]:
    """Sort key for CarParkIDs: numeric ones ("2" before "10") first."""
    if carpark_id.isdigit():
        return (0, int(carpark_id), "")
    return (1, 0, carpark_id)


def _same_place_named(row: DatamallRow, records: list[dict]) -> Optional[dict]:
    """A record within DATAMALL_DEDUP_RADIUS_M of the row that shares its name."""
    d_lat = DATAMALL_DEDUP_RADIUS_M / _M_PER_DEG_LAT
    d_lon = DATAMALL_DEDUP_RADIUS_M / (
        _M_PER_DEG_LON_EQ * math.cos(math.radians(SG_LAT_MAX))
    )
    for cp in records:
        if abs(cp["lat"] - row.lat) > d_lat or abs(cp["lon"] - row.lon) > d_lon:
            continue
        if haversine(
            row.lat, row.lon, cp["lat"], cp["lon"]
        ) <= DATAMALL_DEDUP_RADIUS_M and _names_match(row.development, cp):
            return cp
    return None


def datamall_only_records(
    rows: list[DatamallRow], records: list[dict], restricted_areas=None
) -> list[dict]:
    """Serve LTA developments that joined no listed record as records of their own.

    `rows` are the LTA rows the join left over. A row becomes a record when it
    has a name and a position, is outside restricted land, and no listed record
    (of any source, HDB and URA included) nor an earlier row of this feed has
    its name within DATAMALL_DEDUP_RADIUS_M: one physical mall is one card.
    Rows are taken in CarParkID order, so which of two same-named rows wins is
    stable from one refresh to the next.

    The record carries only what the feed knows: name, place and the agency's
    own category for this set of developments. No rate, free-parking window,
    EV or car-wash data exists for it, so those stay unknown. Its live count is
    joined by id like any other DataMall count.
    """
    added: list[dict] = []
    for row in sorted(rows, key=lambda r: _feed_id_order(r.carpark_id)):
        if row.agency != "LTA" or not row.development:
            continue
        if row.lat is None or row.lon is None:
            continue
        if restricted_areas is not None and restricted_areas.contains(row.lat, row.lon):
            continue
        if _same_place_named(row, records) or _same_place_named(row, added):
            continue
        added.append(
            {
                "id": f"{DATAMALL_RECORD_ID_PREFIX}{row.carpark_id}",
                "name": row.development,
                "address": row.development,
                "lat": row.lat,
                "lon": row.lon,
                "type": None,
                # LTA publishes this set as "major shopping malls and
                # developments"; the public filter's nearest value is Mall.
                "category": "Mall",
                "rates": None,
                "free_parking_info": None,
                # Not an HDB carpark number: the data.gov.sg feed never keys it.
                "availability_key": None,
                "sources": ["datamall"],
                "google_name": None,
                "ura_car_lots": None,
                "ev": False,
                "ev_cp_ids": [],
                "ev_total": None,
                "ev_operators": [],
                "ev_max_power_kw": None,
                "carwash": False,
                "carwash_operator": None,
            }
        )
    return added


@dataclass(frozen=True)
class DatamallJoin:
    """One feed snapshot joined to the served set.

    counts: live counts by served id, DataMall-only records included.
    records: the DataMall-only records (see datamall_only_records).
    matched: how many listed records took a DataMall count, URA and malls.
    unmatched: LTA developments that still have no card: no position,
        restricted land, or a same-named listed record nearby that the
        one-to-one join had already given another row.
    added: LTA developments now served as records of their own.
    """

    counts: dict
    records: list[dict]
    matched: int
    unmatched: list[str]
    added: list[str]


def join_datamall_feed(
    rows: list[DatamallRow], records: list[dict], restricted_areas=None
) -> DatamallJoin:
    """Join a parsed feed to the listed records, then serve the malls left over."""
    counts, lta_rows, matched_rows = _join_datamall_rows(rows, records)
    matched = len(counts)
    leftover = [row for row_id, row in lta_rows.items() if row_id not in matched_rows]
    new_records = datamall_only_records(leftover, records, restricted_areas)
    served_ids = {rec["id"] for rec in new_records}
    added: list[str] = []
    unmatched: list[str] = []
    for row in leftover:
        record_id = f"{DATAMALL_RECORD_ID_PREFIX}{row.carpark_id}"
        if record_id in served_ids:
            counts[record_id] = {"lots_available": row.lots_available, "total_lots": None}
            added.append(row.development)
        else:
            unmatched.append(row.development or row.carpark_id)
    return DatamallJoin(
        counts=counts,
        records=new_records,
        matched=matched,
        unmatched=sorted(unmatched),
        added=sorted(added),
    )


async def _fetch_datamall_rows(upstream: httpx.AsyncClient) -> list:
    """Every row of the feed, walking $skip pages until a short page."""
    rows: list = []
    for page in range(DATAMALL_MAX_PAGES):
        resp = await upstream.get(
            f"{DATAMALL_CARPARK_URL}?$skip={page * DATAMALL_PAGE_SIZE}",
            headers={"AccountKey": LTA_DATAMALL_KEY, "accept": "application/json"},
            timeout=20.0,
        )
        resp.raise_for_status()
        value = resp.json().get("value")
        if not isinstance(value, list):
            raise TypeError("CarParkAvailabilityv2 value must be a list")
        rows.extend(value)
        if len(value) < DATAMALL_PAGE_SIZE:
            return rows
    raise RuntimeError("CarParkAvailabilityv2 did not end within the page bound")


async def _refresh_datamall(client: Optional[httpx.AsyncClient] = None) -> bool:
    """Fetch, join and atomically publish a new DataMall carpark snapshot."""
    global _datamall_cache, _datamall_unmatched_logged, _datamall_added_logged

    started = time.perf_counter()
    retained_snapshot = _datamall_cache["data"] is not None
    try:
        upstream = _active_upstream_client(client)
        rows = _parse_datamall_rows(await _fetch_datamall_rows(upstream))
        joined = join_datamall_feed(rows, _carpark_cache, get_restricted_areas())
        _datamall_cache = {
            **_live_feed_snapshot(joined.counts, DATAMALL_AVAILABILITY_TTL_SECONDS),
            "records": joined.records,
        }
        lta_rows = sum(1 for row in rows if row.agency == "LTA")
        # matched: listed records given a count. lta_added: malls served as
        # records of their own. lta_unmatched: mall rows still without a card.
        logger.info(
            "upstream_refresh phase=datamall result=success duration_ms=%.1f "
            "ura_rows=%d lta_rows=%d matched=%d lta_unmatched=%d lta_added=%d "
            "boot_id=%s",
            (time.perf_counter() - started) * 1000,
            len(rows) - lta_rows,
            lta_rows,
            joined.matched,
            len(joined.unmatched),
            len(joined.added),
            PROCESS_BOOT_ID,
        )
        unmatched_set = frozenset(joined.unmatched)
        if unmatched_set != _datamall_unmatched_logged:
            _datamall_unmatched_logged = unmatched_set
            if joined.unmatched:
                logger.info(
                    "datamall_lta_unmatched developments=%s", "; ".join(joined.unmatched)
                )
        added_set = frozenset(joined.added)
        if added_set != _datamall_added_logged:
            _datamall_added_logged = added_set
            if joined.added:
                logger.info("datamall_lta_added developments=%s", "; ".join(joined.added))
        return True
    except asyncio.CancelledError:
        logger.info(
            "upstream_refresh phase=datamall result=cancelled duration_ms=%.1f boot_id=%s",
            (time.perf_counter() - started) * 1000,
            PROCESS_BOOT_ID,
        )
        raise
    except Exception as exc:
        # Exception class only: the request carries the AccountKey header.
        logger.warning(
            "upstream_refresh phase=datamall result=failure duration_ms=%.1f "
            "cache_retained=%s error_type=%s boot_id=%s",
            (time.perf_counter() - started) * 1000,
            retained_snapshot,
            type(exc).__name__,
            PROCESS_BOOT_ID,
        )
        return False


def _clear_datamall_refresh(task: asyncio.Task[bool]) -> None:
    global _datamall_refresh_task
    if _datamall_refresh_task is task:
        _datamall_refresh_task = None
    try:
        task.result()
    except asyncio.CancelledError:
        pass
    except Exception:
        logger.exception("DataMall carpark refresh task failed unexpectedly")


def _start_datamall_refresh(
    client: Optional[httpx.AsyncClient] = None,
) -> tuple[asyncio.Task[bool], str]:
    """Return the one in-flight DataMall refresh task, creating it if needed."""
    global _datamall_refresh_task
    if _datamall_refresh_task is not None and not _datamall_refresh_task.done():
        return _datamall_refresh_task, "inflight"
    task = asyncio.create_task(_refresh_datamall(client), name="refresh-datamall-carparks")
    _datamall_refresh_task = task
    task.add_done_callback(_clear_datamall_refresh)
    return task, "scheduled"


async def get_datamall_availability(
    client: Optional[httpx.AsyncClient] = None,
    timing: Optional[CacheTiming] = None,
) -> dict:
    """URA and mall counts by served carpark id, stale-while-revalidate.

    Like the EV feed it is disabled without a DataMall key, and like both other
    feeds an expired last-good snapshot is served while one refresh runs. Unlike
    them, an empty cache waits only DATAMALL_EMPTY_WAIT_SECONDS for the first
    snapshot: past that the search goes out with today's counts alone.
    """
    phase = timing if timing is not None else CacheTiming()
    started = time.perf_counter()
    try:
        if not LTA_DATAMALL_KEY:
            phase.state = "disabled"
            return {}

        now = time.monotonic()
        cache = _datamall_cache
        cached = cache["data"]
        if (
            cached is not None
            and (now - cache["fetched_at"]) < DATAMALL_AVAILABILITY_TTL_SECONDS
        ):
            phase.state = "hit"
            phase.fresh_until = cache.get("fresh_until")
            return cached

        task, refresh_state = _start_datamall_refresh(client)
        if cached is not None:
            phase.state = "stale"
            phase.refresh = f"background-{refresh_state}"
            phase.fresh_until = cache.get("fresh_until")
            return cached

        phase.state = "empty"
        phase.refresh = f"awaited-{refresh_state}"
        try:
            # shield: a timed-out wait must not cancel the shared refresh.
            await asyncio.wait_for(asyncio.shield(task), DATAMALL_EMPTY_WAIT_SECONDS)
        except asyncio.TimeoutError:
            phase.refresh = f"timeout-{refresh_state}"
        cache = _datamall_cache
        phase.fresh_until = cache.get("fresh_until")
        return cache["data"] or {}
    finally:
        phase.duration_ms = (time.perf_counter() - started) * 1000


def _cache_state(cache: dict, ttl_seconds: int) -> str:
    """Describe a live-feed snapshot without exposing its contents."""
    if cache["data"] is None:
        return "empty"
    if (time.monotonic() - cache["fetched_at"]) < ttl_seconds:
        return "hit"
    return "stale"


def prime_live_feed_caches(
    *,
    trigger: str,
    client: Optional[httpx.AsyncClient] = None,
) -> dict[str, str]:
    """Refresh empty/expired feed caches in the background, single-flight.

    Startup and the public health check call this helper. It never awaits an
    upstream service, so neither application readiness nor health monitoring is
    turned into another blocking user-facing dependency.
    """
    availability_state = _cache_state(_avail_cache, AVAILABILITY_TTL_SECONDS)
    ev_state = (
        _cache_state(_ev_avail_cache, EV_AVAILABILITY_TTL_SECONDS)
        if LTA_DATAMALL_KEY
        else "disabled"
    )
    datamall_state = (
        _cache_state(_datamall_cache, DATAMALL_AVAILABILITY_TTL_SECONDS)
        if LTA_DATAMALL_KEY
        else "disabled"
    )
    refreshes: list[str] = []

    if availability_state != "hit":
        _, refresh_state = _start_availability_refresh(client)
        refreshes.append(f"availability-{refresh_state}")
    if ev_state not in {"hit", "disabled"}:
        _, refresh_state = _start_ev_refresh(client)
        refreshes.append(f"ev-{refresh_state}")
    if datamall_state not in {"hit", "disabled"}:
        _, refresh_state = _start_datamall_refresh(client)
        refreshes.append(f"datamall-{refresh_state}")

    logger.info(
        "cache_prime trigger=%s availability_state=%s ev_state=%s datamall_state=%s "
        "refreshes=%s boot_id=%s",
        trigger,
        availability_state,
        ev_state,
        datamall_state,
        ",".join(refreshes) if refreshes else "none",
        PROCESS_BOOT_ID,
    )
    return {"availability": availability_state, "ev": ev_state, "datamall": datamall_state}


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------
@app.get("/health")
async def health():
    prime_live_feed_caches(trigger="health")
    if _forecast_service is not None:
        _forecast_service.prime()
    return {
        "status": "ok",
        "carparks_loaded": len(_carpark_cache),
        "commit": DEPLOYED_COMMIT,
    }


# ---------------------------------------------------------------------------
# OneMap search authentication
# ---------------------------------------------------------------------------
class OneMapUnavailable(Exception):
    """Place search cannot authenticate with OneMap: no account configured, or
    the login failed. The endpoints turn it into a 503."""


class OneMapTokenManager:
    """Logs in to OneMap with ONEMAP_EMAIL / ONEMAP_PASSWORD and caches the
    token in memory until shortly before it expires.

    One lock guards the login, so a burst of searches on a cold or expiring
    token logs in once and the rest reuse that token. Nothing here logs,
    returns or raises the email, password or token.
    """

    def __init__(self, *, clock=time.time):
        self._clock = clock
        self._token: Optional[str] = None
        self._refresh_at = 0.0
        self._login_blocked_until = 0.0
        self._warned_missing = False
        self._lock = asyncio.Lock()

    def invalidate(self, token: str) -> None:
        """Drop `token` after OneMap rejected it. A newer token, already fetched
        by a concurrent request, is kept."""
        if self._token == token:
            self._token = None
            self._refresh_at = 0.0

    def reject_fresh(self, token: str) -> None:
        """OneMap rejected a token it had just issued: logging in again will not
        help, so hold off further logins for the retry window."""
        self.invalidate(token)
        self._login_blocked_until = self._clock() + ONEMAP_LOGIN_RETRY_SECONDS

    def _cached(self) -> Optional[str]:
        if self._token is not None and self._clock() < self._refresh_at:
            return self._token
        return None

    async def get_token(self, client: httpx.AsyncClient) -> str:
        token = self._cached()
        if token is not None:
            return token
        async with self._lock:
            # Another request may have logged in while this one waited.
            token = self._cached()
            if token is not None:
                return token
            return await self._login(client)

    async def _login(self, client: httpx.AsyncClient) -> str:
        email = os.getenv("ONEMAP_EMAIL", "").strip()
        password = os.getenv("ONEMAP_PASSWORD", "")
        if not email or not password:
            if not self._warned_missing:
                logger.warning(
                    "OneMap place search is off: ONEMAP_EMAIL and ONEMAP_PASSWORD are not both set"
                )
                self._warned_missing = True
            raise OneMapUnavailable()
        self._warned_missing = False

        now = self._clock()
        if now < self._login_blocked_until:
            raise OneMapUnavailable()
        try:
            resp = await client.post(
                ONEMAP_TOKEN_URL, json={"email": email, "password": password}
            )
            status = resp.status_code
            body = resp.json() if status == 200 else None
        except Exception as exc:
            # The type only: an exception's text could echo the request.
            self._login_failed(f"request error {type(exc).__name__}")
            raise OneMapUnavailable() from None
        token = body.get("access_token") if isinstance(body, dict) else None
        if status != 200 or not isinstance(token, str) or not token:
            self._login_failed(f"HTTP {status}" if status != 200 else "no token in reply")
            raise OneMapUnavailable()

        expires_at = _onemap_expiry(body.get("expiry_timestamp"), now)
        # Never schedule the next login sooner than a minute away, so a reply
        # whose expiry is already inside the margin cannot cause a login per
        # request.
        self._refresh_at = max(
            expires_at - ONEMAP_TOKEN_REFRESH_MARGIN_SECONDS, now + ONEMAP_LOGIN_RETRY_SECONDS
        )
        self._token = token
        self._login_blocked_until = 0.0
        logger.info(
            "OneMap login ok; token renews at %s",
            datetime.fromtimestamp(self._refresh_at, timezone.utc).isoformat(),
        )
        return token

    def _login_failed(self, reason: str) -> None:
        self._token = None
        self._refresh_at = 0.0
        self._login_blocked_until = self._clock() + ONEMAP_LOGIN_RETRY_SECONDS
        logger.warning(
            "OneMap login failed (%s); place search answers 503 for %ds before trying again",
            reason,
            int(ONEMAP_LOGIN_RETRY_SECONDS),
        )


def _onemap_expiry(raw, now: float) -> float:
    """OneMap's expiry_timestamp as epoch seconds. The docs show a string of
    UNIX seconds; milliseconds are accepted too, and anything unreadable falls
    back to a fixed lifetime."""
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return now + ONEMAP_FALLBACK_TOKEN_LIFETIME_SECONDS
    if not math.isfinite(value) or value <= 0:
        return now + ONEMAP_FALLBACK_TOKEN_LIFETIME_SECONDS
    if value > 1e12:
        value /= 1000.0
    return value


def _onemap_rejected_token(resp) -> bool:
    """True when OneMap refused the token: HTTP 401, or the documented
    expired-token reply that carries an "error" about the token."""
    if resp.status_code == 401:
        return True
    if resp.status_code != 200:
        return False
    try:
        body = resp.json()
    except Exception:
        return False
    error = body.get("error") if isinstance(body, dict) else None
    return isinstance(error, str) and "token" in error.lower()


_onemap_tokens = OneMapTokenManager()


class _RedactPlaceSearch(logging.Filter):
    """httpx logs each request line, and OneMap's holds the place searched for."""

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        if "searchVal=" in message:
            record.msg = re.sub(r"searchVal=[^&\s\"']*", "searchVal=<redacted>", message)
            record.args = None
        return True


logging.getLogger("httpx").addFilter(_RedactPlaceSearch())


async def onemap_search(client: httpx.AsyncClient, q: str):
    """One OneMap search with the account token. A rejected token is dropped
    and the search is retried once with a fresh one. Raises OneMapUnavailable
    when no token can be had."""
    params = {"searchVal": q, "returnGeom": "Y", "getAddrDetails": "Y", "pageNum": 1}
    token = await _onemap_tokens.get_token(client)
    resp = await client.get(ONEMAP_SEARCH_URL, params=params, headers={"Authorization": token})
    if not _onemap_rejected_token(resp):
        return resp
    _onemap_tokens.invalidate(token)
    token = await _onemap_tokens.get_token(client)
    resp = await client.get(ONEMAP_SEARCH_URL, params=params, headers={"Authorization": token})
    if _onemap_rejected_token(resp):
        _onemap_tokens.reject_fresh(token)
        logger.warning("OneMap search rejected a freshly issued token")
        raise OneMapUnavailable()
    return resp


@app.get("/api/suggestions", response_model=list[Suggestion])
async def suggestions(q: str = Query(...)):
    if len(q.strip()) < 2:
        return []
    try:
        async with httpx.AsyncClient() as client:
            resp = await search_place(client, q)
        resp.raise_for_status()
        data = resp.json()
    except OneMapUnavailable as exc:
        raise HTTPException(status_code=503, detail=PLACE_SEARCH_UNAVAILABLE) from exc
    except httpx.TimeoutException as exc:
        logger.exception("OneMap suggestions request timed out")
        raise HTTPException(status_code=504, detail="Address service timed out") from exc
    except Exception as exc:
        logger.exception("OneMap suggestions request failed")
        raise HTTPException(status_code=502, detail="Address service unavailable") from exc
    raw_results = data.get("results") if isinstance(data, dict) else None
    if not isinstance(raw_results, list):
        logger.error("OneMap suggestions returned malformed results: %r", raw_results)
        raise HTTPException(status_code=502, detail="Address service unavailable")

    out: list[Suggestion] = []
    for r in raw_results:
        try:
            out.append(Suggestion(address=r["ADDRESS"], lat=float(r["LATITUDE"]), lon=float(r["LONGITUDE"])))
        except (KeyError, ValueError, TypeError):
            logger.warning("Skipping malformed OneMap suggestion: %r", r)
        if len(out) == 6:
            break
    if raw_results and not out:
        logger.error("OneMap suggestions returned no usable matches")
        raise HTTPException(status_code=502, detail="Address service unavailable")
    return out


def _place_words(text) -> str:
    """Upper-case words of `text`, punctuation dropped, so "Jurong Point",
    "jurong  point" and "JURONG-POINT" all compare equal."""
    if not isinstance(text, str):
        return ""
    return " ".join(re.findall(r"[A-Z0-9]+", text.upper()))


def _place_match_tier(query_words: str, result: dict) -> int:
    """How well a OneMap result names the searched place: 0 when its SEARCHVAL
    or BUILDING (or the TOWN search_place() found it for) is the query itself, 1
    when one of them holds the query as whole words, 2 otherwise. OneMap writes
    "NIL" for a missing BUILDING."""
    names = [_place_words(result.get(key)) for key in ("TOWN", "SEARCHVAL", "BUILDING")]
    names = [name for name in names if name and name != "NIL"]
    if query_words in names:
        return 0
    if any(f" {query_words} " in f" {name} " for name in names):
        return 1
    return 2


# A plain town name means the town centre, but OneMap lists a town's places by
# name, so its first can be 2 km away: "Bishan" was Bishan-Ang Mo Kio Park. These
# are searched as their MRT station, which stands in the centre. Towns without a
# station of their own name keep the plain search.
PLAIN_NAME_SEARCH = {
    town: f"{town} MRT STATION"
    for town in (
        "ANG MO KIO", "BEDOK", "BISHAN", "BOON LAY", "BUKIT BATOK", "BUKIT PANJANG",
        "CHOA CHU KANG", "CLEMENTI", "HOUGANG", "JURONG EAST", "KALLANG", "MARINE PARADE",
        "NOVENA", "ORCHARD", "PASIR RIS", "PUNGGOL", "QUEENSTOWN", "SEMBAWANG", "SENGKANG",
        "SERANGOON", "SIMEI", "TAMPINES", "TIONG BAHRU", "TOA PAYOH", "WOODLANDS", "YISHUN",
    )
} | {
    "BUKIT MERAH": "BUKIT MERAH BUS INTERCHANGE",
    # Not a town, but the same slip: the plain search finds a condominium.
    "BISHAN PARK": "BISHAN ANG MO KIO PARK",
}


async def search_place(client: httpx.AsyncClient, q: str) -> httpx.Response:
    """onemap_search(), with a plain town name's centre put first. A failed
    centre search leaves the plain answer as it was."""
    centre = PLAIN_NAME_SEARCH.get(_place_words(q))
    if centre is None:
        return await onemap_search(client, q)
    resp, found = await asyncio.gather(
        onemap_search(client, q), onemap_search(client, centre), return_exceptions=True
    )
    if isinstance(resp, BaseException):
        raise resp
    try:
        body, results = resp.json(), found.json()["results"]
        first = next(
            r for r in results
            if centre in _place_words(r.get("SEARCHVAL")) or centre in _place_words(r.get("ADDRESS"))
        )
        others = [r for r in body["results"] if r.get("ADDRESS") != first["ADDRESS"]]
    except (AttributeError, KeyError, StopIteration, TypeError, ValueError):
        logger.warning("town_centre result=unavailable")
        return resp
    # Named as asked, so best_place_match() takes it as the exact match.
    return httpx.Response(
        resp.status_code,
        json={**body, "results": [{**first, "TOWN": _place_words(q)}, *others]},
        request=httpx.Request("GET", ONEMAP_SEARCH_URL),
    )


def best_place_match(q: str, usable: list[tuple[dict, GeocodeResult]]) -> GeocodeResult:
    """Pick the result the searcher meant from OneMap's usable results, in
    OneMap's order. OneMap's own first hit can be a loose match: for "Jurong
    Point" it is a clinic in Taman Jurong Shopping Centre, with the Jurong Point
    mall third. So a named-place search takes the first result whose name is
    the query, else the first whose name holds it, else OneMap's first.
    A query with a digit in it (a postcode, a block or a street address) keeps
    OneMap's first result untouched."""
    query_words = _place_words(q)
    if not query_words or any(ch.isdigit() for ch in query_words):
        return usable[0][1]
    return min(usable, key=lambda pair: _place_match_tier(query_words, pair[0]))[1]


@app.get("/api/geocode", response_model=GeocodeResult)
async def geocode(q: str = Query(...)):
    try:
        async with httpx.AsyncClient() as client:
            resp = await search_place(client, q)
        resp.raise_for_status()
        data = resp.json()
    except OneMapUnavailable as exc:
        raise HTTPException(status_code=503, detail=PLACE_SEARCH_UNAVAILABLE) from exc
    except Exception:
        # Upstream unreachable / non-200 / unparseable: a service problem (502),
        # distinct from a valid search that simply found nothing (404 below).
        logger.exception("OneMap geocode request failed")
        raise HTTPException(status_code=502, detail="Geocoding service unavailable")
    raw_results = data.get("results") if isinstance(data, dict) else None
    if not isinstance(raw_results, list):
        logger.error("OneMap geocode returned malformed results: %r", raw_results)
        raise HTTPException(status_code=502, detail="Geocoding service unavailable")

    usable: list[tuple[dict, GeocodeResult]] = []
    for r in raw_results:
        try:
            usable.append(
                (r, GeocodeResult(lat=float(r["LATITUDE"]), lon=float(r["LONGITUDE"]), address=r["ADDRESS"]))
            )
        except (KeyError, ValueError, TypeError):
            continue
    if usable:
        return best_place_match(q, usable)
    if raw_results:
        logger.error("OneMap geocode returned no usable matches")
        raise HTTPException(status_code=502, detail="Geocoding service unavailable")
    raise HTTPException(status_code=404, detail="Location not found")


def filter_carparks(
    lat: float,
    lon: float,
    radius: int,
    availability: dict,
    category: Optional[str] = None,
    free_sun_ph: bool = False,
    has_lots: bool = False,
    has_ev: bool = False,
    ev_availability: Optional[dict] = None,
    has_carwash: bool = False,
    datamall_availability: Optional[dict] = None,
    datamall_records: Optional[list[dict]] = None,
) -> list[Carpark]:
    """Server-side spatial + category + flag filtering. Pure, so it is testable.

    `availability` is the data.gov.sg HDB feed, keyed by carpark number, and it
    wins wherever it has a count. `datamall_availability` is the DataMall URA and
    mall join, keyed by served carpark id, and fills only carparks the HDB feed
    has no count for. A carpark in neither keeps a null count.
    `datamall_records` are the malls DataMall serves as records of their own,
    searched after the static dataset under the same filters.
    """
    ev_availability = ev_availability or {}
    datamall_availability = datamall_availability or {}
    records = _carpark_cache + datamall_records if datamall_records else _carpark_cache
    results: list[Carpark] = []
    for cp in records:
        dist = haversine(lat, lon, cp["lat"], cp["lon"])
        if dist > radius:
            continue

        if category and cp.get("category") != category:
            continue

        if has_ev and not cp.get("ev"):
            continue

        if has_carwash and not cp.get("carwash"):
            continue

        avail = availability.get(cp["availability_key"]) or datamall_availability.get(
            cp["id"], {}
        )
        lots_available = avail.get("lots_available")
        total_lots = avail.get("total_lots")

        # "Has lots" means counted-and-positive. The live feeds cover HDB, the
        # URA carparks DataMall reports and the malls it could be matched to, so
        # a record missing from both is uncounted, not full (most URA street
        # carparks, most malls and Google/OSM-only records): unknown passes, a
        # known 0 is a real full house and goes.
        if has_lots and isinstance(lots_available, int) and lots_available <= 0:
            continue

        # The HDB dataset's only free-parking windows are "SUN & PH FR ...", so
        # a non-"NO" value always means free on Sundays & public holidays.
        free_info = cp.get("free_parking_info")
        is_free = bool(free_info) and str(free_info).upper() != "NO"
        if free_sun_ph and not is_free:
            continue

        # Live EV count: how many of this carpark's connectors report available.
        # Only meaningful when we actually have a feed snapshot; else leave null.
        ev_available = None
        if cp.get("ev") and ev_availability:
            ev_available = sum(
                1 for cid in cp.get("ev_cp_ids", []) if ev_availability.get(cid) == "1"
            )

        try:
            results.append(
                Carpark(
                    id=cp["id"],
                    name=cp.get("name"),
                    address=cp["address"],
                    lat=cp["lat"],
                    lon=cp["lon"],
                    distance_m=round(dist),
                    lots_available=lots_available,
                    total_lots=total_lots,
                    type=cp.get("type"),
                    category=cp.get("category"),
                    rate=resolve_rate(cp.get("rates"), cp.get("season_only", False)),
                    free_parking_info=free_info,
                    sources=cp.get("sources", []),
                    ev=bool(cp.get("ev")),
                    ev_total=cp.get("ev_total"),
                    ev_available=ev_available,
                    ev_operators=cp.get("ev_operators", []),
                    ev_max_power_kw=cp.get("ev_max_power_kw"),
                    carwash=bool(cp.get("carwash")),
                    carwash_operator=cp.get("carwash_operator"),
                )
            )
        except Exception:
            # One malformed record must never 500 the whole search.
            logger.warning("Skipping malformed carpark record %s", cp.get("id"))
            continue

    results.sort(key=lambda c: c.distance_m)
    return results


def _datamall_records_with_counts(datamall_availability: dict) -> list[dict]:
    """The DataMall-only records whose count this search is serving.

    A refresh can land between reading the counts and reading the records, so
    the two may come from adjacent snapshots. Keeping only records the counts
    cover means a DataMall-only mall is never shown without its live count;
    one missed by the race returns on the next search. With no feed (no key,
    failure before a first snapshot) the counts are empty and so is this.
    """
    if not datamall_availability:
        return []
    return [
        record
        for record in _datamall_cache.get("records") or []
        if record["id"] in datamall_availability
    ]


@app.get("/api/carparks", response_model=list[Carpark])
async def get_carparks(
    response: Response,
    lat: float = Query(..., ge=SG_LAT_MIN, le=SG_LAT_MAX),
    lon: float = Query(..., ge=SG_LON_MIN, le=SG_LON_MAX),
    radius: int = Query(500, ge=MIN_RADIUS_M, le=MAX_RADIUS_M),
    category: Optional[CategoryFilter] = Query(None, description="HDB | Mall | Street | Private"),
    free_sun_ph: bool = Query(False, description="Only carparks free on Sundays & public holidays"),
    has_lots: bool = Query(False, description="Only carparks with live lots available"),
    has_ev: bool = Query(False, description="Only carparks with EV charging"),
    has_carwash: bool = Query(False, description="Only carparks with a self-service car wash"),
):
    request_started = time.perf_counter()
    if not _carpark_cache:
        # Startup loads the cache asynchronously; guard against an empty cache.
        raise HTTPException(
            status_code=503, detail="Carpark data not loaded yet. Try again in a moment."
        )

    availability_timing = CacheTiming()
    ev_timing = CacheTiming()
    datamall_timing = CacheTiming()
    # On an empty process the independent feeds may need a blocking first
    # snapshot. Start them together instead of serialising their latency. Once
    # populated, expired snapshots return immediately and refresh in the
    # background through the same calls.
    availability, ev_availability, datamall_availability = await asyncio.gather(
        get_availability(timing=availability_timing),
        get_ev_availability(timing=ev_timing),
        get_datamall_availability(timing=datamall_timing),
    )

    filter_started = time.perf_counter()
    results = filter_carparks(
        lat=lat,
        lon=lon,
        radius=radius,
        availability=availability,
        category=category,
        free_sun_ph=free_sun_ph,
        has_lots=has_lots,
        has_ev=has_ev,
        ev_availability=ev_availability,
        has_carwash=has_carwash,
        datamall_availability=datamall_availability,
        datamall_records=_datamall_records_with_counts(datamall_availability),
    )
    filter_ms = (time.perf_counter() - filter_started) * 1000
    total_ms = (time.perf_counter() - request_started) * 1000

    # Cache state and phase durations are intentionally visible to the browser
    # so production latency can be attributed without exposing credentials or
    # upstream URLs. Timing-Allow-Origin makes the header readable cross-origin.
    response.headers["Server-Timing"] = ", ".join(
        [
            (
                f'process_uptime;dur={(time.monotonic() - PROCESS_BOOT_MONOTONIC) * 1000:.1f};'
                f'desc="{PROCESS_BOOT_ID}@{PROCESS_BOOTED_AT}"'
            ),
            (
                f'availability;dur={availability_timing.duration_ms:.1f};desc="'
                f'{availability_timing.state}:{availability_timing.refresh}"'
            ),
            (
                f'ev;dur={ev_timing.duration_ms:.1f};desc="'
                f'{ev_timing.state}:{ev_timing.refresh}"'
            ),
            (
                f'datamall;dur={datamall_timing.duration_ms:.1f};desc="'
                f'{datamall_timing.state}:{datamall_timing.refresh}"'
            ),
            f'local_filter;dur={filter_ms:.1f}',
            f'total;dur={total_ms:.1f}',
        ]
    )
    response.headers["Timing-Allow-Origin"] = "*"
    response.headers["X-EhParkLeh-Availability-State"] = availability_timing.state
    response.headers["X-EhParkLeh-Ev-State"] = ev_timing.state
    response.headers["X-EhParkLeh-Datamall-State"] = datamall_timing.state
    if availability_timing.fresh_until is not None:
        response.headers["X-EhParkLeh-Availability-Fresh-Until"] = datetime.fromtimestamp(
            availability_timing.fresh_until, timezone.utc
        ).isoformat()
    if ev_timing.fresh_until is not None:
        response.headers["X-EhParkLeh-Ev-Fresh-Until"] = datetime.fromtimestamp(
            ev_timing.fresh_until, timezone.utc
        ).isoformat()
    if datamall_timing.fresh_until is not None:
        response.headers["X-EhParkLeh-Datamall-Fresh-Until"] = datetime.fromtimestamp(
            datamall_timing.fresh_until, timezone.utc
        ).isoformat()
    response.headers["X-EhParkLeh-Generated-At"] = datetime.now(timezone.utc).isoformat()
    # Live search responses must not be silently replayed by browser or edge
    # caches. The app has an explicit, visibly labelled saved-results fallback.
    response.headers["Cache-Control"] = "no-store"
    logger.info(
        "request_timing endpoint=carparks boot_id=%s "
        "availability_state=%s availability_refresh=%s availability_ms=%.1f "
        "ev_state=%s ev_refresh=%s ev_ms=%.1f "
        "datamall_state=%s datamall_refresh=%s datamall_ms=%.1f local_filter_ms=%.1f "
        "total_ms=%.1f results=%d",
        PROCESS_BOOT_ID,
        availability_timing.state,
        availability_timing.refresh,
        availability_timing.duration_ms,
        ev_timing.state,
        ev_timing.refresh,
        ev_timing.duration_ms,
        datamall_timing.state,
        datamall_timing.refresh,
        datamall_timing.duration_ms,
        filter_ms,
        total_ms,
        len(results),
    )
    return results


def load_forecast_service() -> Optional[arrival_forecast.ForecastService]:
    """The forecast service, or None (logged) when the model cannot be loaded."""
    try:
        model = forecast_core.load_model()
    except Exception as exc:
        logger.warning("forecast_model result=unavailable error_type=%s", type(exc).__name__)
        return None
    logger.info(
        "forecast_model result=loaded version=%s carparks=%d history_to=%s",
        model.meta.get("version"),
        len(model.carparks),
        model.meta.get("history_to"),
    )
    return arrival_forecast.ForecastService(model, _active_upstream_client)


def _forecast_keys(card_ids: list[str]) -> dict[str, Optional[str]]:
    """The data.gov.sg carpark number behind each served card id, if it has one.

    HDB cards are keyed by their feed number. URA and DataMall cards carry a
    prefixed id (their live counts come from elsewhere), so they have no
    history and no forecast; nor has an id the dataset does not serve.
    """
    wanted = dict.fromkeys(card_ids)
    keys: dict[str, Optional[str]] = {cid: None for cid in wanted}
    for cp in _carpark_cache:
        cid = cp["id"]
        if cid in wanted and cp.get("availability_key") == cid:
            keys[cid] = cid
    return keys


def _sgt_iso(t: datetime) -> str:
    return t.replace(tzinfo=arrival_forecast.SGT).isoformat()


@app.get("/api/forecast", response_model=ForecastResponse)
async def get_forecast(
    response: Response,
    carpark: list[str] = Query(..., description="Card ids, repeated: ?carpark=BE3&carpark=BE4"),
    arrive: datetime = Query(..., description="Arrival time, ISO 8601; no offset means Singapore time"),
):
    """Forecast free lots at ``arrive`` for each carpark: the median and the 80 % range.

    Only HDB carparks in the data.gov.sg feed have history; any other carpark,
    or one with no live count now, is listed under ``unavailable`` and gets no
    number. The arrival time is rounded to 5 minutes and must be in the next
    two hours.
    """
    if len(carpark) > arrival_forecast.MAX_CARPARKS_PER_REQUEST:
        raise HTTPException(
            status_code=422,
            detail=f"At most {arrival_forecast.MAX_CARPARKS_PER_REQUEST} carparks per request.",
        )
    service = _forecast_service
    if service is None:
        raise HTTPException(status_code=503, detail="Forecasts are not available right now.")
    started = time.perf_counter()
    keys = _forecast_keys(carpark)
    try:
        result = await service.forecast([k for k in keys.values() if k], arrive)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except arrival_forecast.ForecastUnavailable as exc:
        logger.warning("request_timing endpoint=forecast result=unavailable reason=%s", exc)
        raise HTTPException(
            status_code=503, detail="Forecasts are not available right now."
        ) from exc
    at = _sgt_iso(result.target)
    gaps = [
        ForecastGap(carpark=cid, reason="not_modelled" if key is None else result.unavailable[key])
        for cid, key in keys.items()
        if key is None or key in result.unavailable
    ]
    response.headers["Cache-Control"] = "no-store"
    logger.info(
        "request_timing endpoint=forecast boot_id=%s total_ms=%.1f carparks=%d forecasts=%d "
        "horizon_min=%.0f snapshot_fetches=%d",
        PROCESS_BOOT_ID,
        (time.perf_counter() - started) * 1000,
        len(keys),
        len(result.forecasts),
        (result.target - result.origin).total_seconds() / 60,
        service.cache.fetches,
    )
    return ForecastResponse(
        origin=_sgt_iso(result.origin),
        at=at,
        forecasts=[
            ForecastItem(carpark=f.carpark, lots_available=f.lots_available, p10=f.p10, p90=f.p90, at=at)
            for f in result.forecasts
        ],
        unavailable=gaps,
        model_version=int(service.model.meta.get("version", 0)),
        history_to=str(service.model.meta.get("history_to", "")),
    )



# ---------------------------------------------------------------------------
# Web push for Trip mode
# ---------------------------------------------------------------------------
# After Go, a phone that allows notifications hands its trip here, and the
# watcher (trip_watch.py) sends one notification if the carpark is likely to
# be full on arrival. The VAPID key pair identifies this server to the push
# services. Both halves live only in the environment (Render), never in the
# repo or a log; until both are set, the endpoints answer 503 and the app
# behaves as it did before web push.
VAPID_DEFAULT_SUBJECT = "https://ehparkleh.vercel.app"
# Live counts older than this are not good enough to warn from.
TRIP_WATCH_MAX_DATA_AGE_SECONDS = 5 * 60
WEB_PUSH_UNAVAILABLE = "Web push is not set up on this server."


@dataclass(frozen=True)
class WebPushConfig:
    public_key: str
    private_key: str
    subject: str


def web_push_config() -> Optional[WebPushConfig]:
    public = os.getenv("VAPID_PUBLIC_KEY", "").strip()
    private = os.getenv("VAPID_PRIVATE_KEY", "").strip()
    if not public or not private:
        return None
    return WebPushConfig(public, private, os.getenv("VAPID_SUBJECT", "").strip() or VAPID_DEFAULT_SUBJECT)


class PushKeys(BaseModel):
    p256dh: str = Field(..., min_length=1, max_length=200)
    auth: str = Field(..., min_length=1, max_length=100)


class PushSubscriptionIn(BaseModel):
    endpoint: str = Field(..., min_length=1, max_length=1024)
    keys: PushKeys


class TripWatchIn(BaseModel):
    subscription: PushSubscriptionIn
    carpark: str = Field(..., min_length=1, max_length=64)
    # Expected arrival, epoch milliseconds, as the app's trip keeps it.
    arrive: int
    nav: Literal["gmaps", "waze"] = "gmaps"


class TripWatchOut(BaseModel):
    watching: bool


class PushKeyOut(BaseModel):
    public_key: str


async def _trip_watch_nearby(lat: float, lon: float, radius: int) -> Optional[list[dict]]:
    """The /api/carparks answer around a point, or None when it is too old to warn from."""
    fetched_at = _avail_cache.get("fetched_at") or 0.0
    try:
        found = await get_carparks(
            Response(),
            lat=lat,
            lon=lon,
            radius=radius,
            category=None,
            free_sun_ph=False,
            has_lots=False,
            has_ev=False,
            has_carwash=False,
        )
    except HTTPException:
        return None
    fetched_at = _avail_cache.get("fetched_at") or fetched_at
    if not fetched_at or time.monotonic() - fetched_at > TRIP_WATCH_MAX_DATA_AGE_SECONDS:
        return None
    return [c if isinstance(c, dict) else c.model_dump() for c in found]


async def _trip_watch_forecasts(ids: list[str], arrive: float) -> dict[str, int]:
    """Forecast lots at ``arrive`` (epoch seconds) for the carparks the model covers."""
    if not ids or _forecast_service is None:
        return {}
    try:
        answer = await get_forecast(
            Response(), carpark=ids, arrive=datetime.fromtimestamp(arrive, timezone.utc)
        )
    except HTTPException:
        return {}
    return {f.carpark: f.lots_available for f in answer.forecasts}


def _send_web_push(config: WebPushConfig, subscription: dict, payload: dict, ttl: int) -> int:
    """Post one notification. Returns the push service's HTTP status (0: no answer)."""
    from pywebpush import WebPushException, webpush

    try:
        response = webpush(
            subscription_info=subscription,
            data=json.dumps(payload),
            vapid_private_key=config.private_key,
            vapid_claims={"sub": config.subject},
            ttl=ttl,
            timeout=10,
            headers={"Urgency": "high"},
        )
    except WebPushException as exc:
        return getattr(getattr(exc, "response", None), "status_code", 0) or 0
    return getattr(response, "status_code", 201)


async def _trip_watch_send(trip: trip_watch.WatchedTrip, payload: dict) -> trip_watch.SendResult:
    config = web_push_config()
    if config is None:
        return "failed"
    ttl = max(60, int(trip.ends_at - time.time()))
    try:
        status = await asyncio.to_thread(_send_web_push, config, trip.subscription, payload, ttl)
    except Exception as exc:
        logger.warning("web_push result=error error_type=%s", type(exc).__name__)
        return "failed"
    # The log names the outcome only: never the endpoint, the keys or the trip.
    if 200 <= status < 300:
        logger.info("web_push result=sent kind=%s", payload.get("kind"))
        return "sent"
    if status in (404, 410):
        logger.info("web_push result=gone status=%d", status)
        return "gone"
    logger.warning("web_push result=failed status=%d", status)
    return "failed"


async def _trip_watch_loop() -> None:
    while True:
        try:
            if _trip_store.trips:
                await trip_watch.run_once(
                    _trip_store, _trip_watch_nearby, _trip_watch_forecasts, _trip_watch_send
                )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("trip_watch loop_error error_type=%s", type(exc).__name__)
        await asyncio.sleep(trip_watch.CHECK_INTERVAL_SECONDS)


def _require_web_push() -> WebPushConfig:
    config = web_push_config()
    if config is None:
        raise HTTPException(status_code=503, detail=WEB_PUSH_UNAVAILABLE)
    return config


@app.get("/api/push/key", response_model=PushKeyOut)
async def get_push_key(response: Response):
    """The public half of the VAPID key pair, for the browser's push subscription."""
    config = _require_web_push()
    response.headers["Cache-Control"] = "no-store"
    return PushKeyOut(public_key=config.public_key)


def _client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for", "").split(",")[-1].strip()
    if forwarded:
        return forwarded
    return request.client.host if request.client else ""


@app.put("/api/trips/{trip_id}", response_model=TripWatchOut)
async def put_trip_watch(trip_id: str, body: TripWatchIn, request: Request):
    """Watch a trip: start one, or hand one back after the server restarted.

    ``watching`` is false for a trip that has already sent its warning.
    """
    _require_web_push()
    place = next((cp for cp in _carpark_cache if cp.get("id") == body.carpark), None)
    if place is None:
        raise HTTPException(status_code=404, detail="Unknown carpark.")
    trip = trip_watch.WatchedTrip(
        id=trip_id,
        subscription=body.subscription.model_dump(),
        carpark=trip_watch.Place(
            id=place["id"],
            title=str(place.get("address") or place["id"])[: trip_watch.MAX_TITLE_CHARS],
            lat=float(place["lat"]),
            lon=float(place["lon"]),
        ),
        nav=body.nav,
        arrive=body.arrive / 1000,
        client=_client_ip(request),
    )
    try:
        watching = _trip_store.put(trip, time.time())
    except trip_watch.TripRejected as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return TripWatchOut(watching=watching)


@app.delete("/api/trips/{trip_id}", status_code=204)
async def delete_trip_watch(trip_id: str):
    """Stop watching a trip: it ended, or the app showed its warning itself."""
    _trip_store.remove(trip_id)
    return Response(status_code=204)


# ---------------------------------------------------------------------------
# Telegram bot (telegram_bot.py, docs/telegram-bot.md)
# ---------------------------------------------------------------------------
# Telegram tokens are "<bot id>:<35 letters>". Anything else is a typo in the
# Render setting, and the bot stays off rather than calling Telegram with it.
TELEGRAM_TOKEN_RE = re.compile(r"^\d{5,15}:[A-Za-z0-9_-]{30,64}$")


def telegram_token() -> Optional[str]:
    """The bot token, from the environment only. Never logged."""
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    return token if TELEGRAM_TOKEN_RE.match(token) else None


def _onemap_title(raw: dict, fallback: str) -> str:
    """What the reply calls a OneMap place: its building, else its block and road."""
    building = str(raw.get("BUILDING") or "").strip()
    if building and building.upper() != "NIL":
        return tg.nice_name(building)
    block = str(raw.get("BLK_NO") or "").strip()
    road = str(raw.get("ROAD_NAME") or "").strip()
    if road and road.upper() != "NIL":
        return tg.nice_name(f"BLK {block} {road}" if block and block.upper() != "NIL" else road)
    return fallback


async def _telegram_find_place(text: str, is_postcode: bool) -> Optional[tg.Spot]:
    """The bot's place search: the website's OneMap search and its best match."""
    try:
        resp = await search_place(_active_upstream_client(), text)
        resp.raise_for_status()
        data = resp.json()
    except Exception as exc:
        raise tg.PlaceSearchDown() from exc
    raw_results = data.get("results") if isinstance(data, dict) else None
    if not isinstance(raw_results, list):
        raise tg.PlaceSearchDown()
    usable: list[tuple[dict, GeocodeResult]] = []
    for r in raw_results:
        try:
            result = GeocodeResult(lat=float(r["LATITUDE"]), lon=float(r["LONGITUDE"]), address=r["ADDRESS"])
        except (KeyError, ValueError, TypeError):
            continue
        if SG_LAT_MIN <= result.lat <= SG_LAT_MAX and SG_LON_MIN <= result.lon <= SG_LON_MAX:
            usable.append((r, result))
    if not usable:
        return None
    best = best_place_match(text, usable)
    raw = next(r for r, result in usable if result is best)
    return tg.Spot(best.lat, best.lon, _onemap_title(raw, text))


async def _telegram_nearby(lat: float, lon: float, radius: int, flt: str) -> Optional[list[dict]]:
    """The /api/carparks answer for the bot, or None while the data is loading."""
    query = tg.FILTER_QUERY.get(flt, {})
    try:
        found = await get_carparks(
            Response(),
            lat=lat,
            lon=lon,
            radius=radius,
            category=query.get("category"),
            free_sun_ph=bool(query.get("free_sun_ph", False)),
            has_lots=False,
            has_ev=False,
            has_carwash=False,
        )
    except HTTPException as exc:
        # Outside Singapore is an empty answer, a cold start is "try again".
        return None if exc.status_code >= 500 else []
    return [c if isinstance(c, dict) else c.model_dump() for c in found]


def _telegram_count_age(card: dict) -> Optional[float]:
    """Seconds since the feed behind this card's live count was read."""
    cache = _avail_cache if "hdb" in (card.get("sources") or []) else _datamall_cache
    fetched_at = cache.get("fetched_at") or 0.0
    return max(0.0, time.monotonic() - fetched_at) if fetched_at else None


def _telegram_card_at(card_id: str) -> Optional[tuple[float, float]]:
    """Where a car park a button names is, from the served dataset."""
    records = _carpark_cache
    if card_id.startswith(DATAMALL_RECORD_ID_PREFIX):
        records = _datamall_records_with_counts(_datamall_cache.get("data") or {})
    record = next((cp for cp in records if cp.get("id") == card_id), None)
    return (float(record["lat"]), float(record["lon"])) if record else None


def _telegram_names() -> tg.NameIndex:
    """The car parks' names, for the best guess at a misspelt place."""
    return tg.NameIndex(
        [
            (str(cp.get("name") or cp.get("address") or ""), float(cp["lat"]), float(cp["lon"]))
            for cp in _carpark_cache
        ]
    )


def start_telegram_bot() -> tuple[Optional[tg.Bot], list[asyncio.Task]]:
    """Start the bot when TELEGRAM_BOT_TOKEN is set: the trip watcher, and the
    webhook registration when Render says where this server lives."""
    token = telegram_token()
    if token is None:
        if os.getenv("TELEGRAM_BOT_TOKEN", "").strip():
            logger.warning("telegram configured=false reason=token_format")
        return None, []
    api = tg.TelegramApi(token, lambda: _upstream_client)
    bot = tg.Bot(
        api=api,
        find_place=_telegram_find_place,
        nearby=_telegram_nearby,
        forecasts=_trip_watch_forecasts,
        count_age=_telegram_count_age,
        card_at=_telegram_card_at,
        names=_telegram_names(),
        watch_nearby=_trip_watch_nearby,
        fetch_file=api.download,
        transcribe=voice_notes.from_env(lambda: _upstream_client),
        follow_link=maps_links.Follower(lambda: _upstream_client),
    )
    logger.info("telegram voice configured=%s", bot.transcribe is not None)
    tasks = [asyncio.create_task(bot.run(), name="telegram-trips")]
    base = os.getenv("RENDER_EXTERNAL_URL", "").strip().rstrip("/")
    if base.startswith("https://"):
        tasks.append(
            asyncio.create_task(
                tg.register_webhook(api, base + tg.WEBHOOK_PATH, tg.webhook_secret(token)),
                name="telegram-webhook",
            )
        )
    else:
        logger.warning("telegram webhook result=skipped reason=no_public_url")
    return bot, tasks


@app.post(tg.WEBHOOK_PATH, include_in_schema=False)
async def telegram_webhook(request: Request):
    """Updates from Telegram. Only a call carrying the webhook's secret header
    is read; the reply goes out in the background, so Telegram gets its 200
    at once."""
    bot = _telegram_bot
    token = telegram_token()
    if bot is None or token is None:
        raise HTTPException(status_code=404, detail="Not Found")
    if not tg.secret_ok(request.headers.get(tg.SECRET_HEADER), tg.webhook_secret(token)):
        raise HTTPException(status_code=403, detail="Forbidden")
    try:
        update = await request.json()
    except ValueError:
        update = None
    if isinstance(update, dict):
        bot.dispatch(update)
    return Response(status_code=200)

# Short TTL cache for the live OSM/Overpass layer, keyed by rounded coords +
# radius (~110m granularity). Overpass enforces strict fair-use and blocks
# abusive IPs; this endpoint is otherwise uncached and hit on every search, so
# caching spares Overpass, lets us serve a stale snapshot on error, and (with the
# radius clamp) blunts hammering / use as a free proxy. It can only ever cover an
# outage that starts *after* a successful fetch, though; the floor for everything
# else is the committed crawl (see OSM_SNAPSHOT_FILE).
#
# The cache stores elements WITHOUT distances. A key cell spans up to ~110 m,
# so distances computed for whoever warmed the cell would be served — wrong —
# to later requesters up to ~78 m away. Only the upstream fetch is shared:
# `distance_m` and the sort order are recomputed per request from the caller's
# exact coordinates.
OSM_TTL_SECONDS = int(os.getenv("OSM_TTL_SECONDS", "120"))
OSM_CACHE_MAX = 256
OVERPASS_USER_AGENT = "EhParkLeh/1.0 (+https://ehparkleh.vercel.app)"
_osm_cache: dict = {}  # {(rlat, rlon, radius): (fetched_at, list[_OsmElement])}

# Public Overpass endpoints, tried in order until one answers usably.
# overpass-api.de allows ~2 concurrent slots per IP, and this backend's Render
# egress IP is shared with other tenants, so the primary endpoint rejects it
# with an instant 429/error whenever the shared IP is over budget even though
# the service itself is up (verified 2026-08-27: consistent sub-second 502s
# from the deployed host while the same query returned 200 from a residential
# IP). The crawler (enrich/crawl_osm.py) already rotates mirrors for the same
# reason; this is the live path's equivalent. All mirrors serve the full
# planet. Env-overridable so a dead mirror can be dropped without a deploy.
#
# Order is by OPERATOR, not by preference: overpass.kumi.systems and
# overpass.private.coffee both resolved to 193.219.97.30 on 2026-08-27, so they
# are one operator wearing two names and one sick host takes out both. Keeping
# a different operator between them (as this order already does) means the list
# is never two dead entries deep in a row; the guard test holds it that way.
OVERPASS_ENDPOINTS = [
    endpoint.strip()
    for endpoint in os.getenv(
        "OVERPASS_LIVE_ENDPOINTS",
        "https://overpass-api.de/api/interpreter,"
        "https://overpass.kumi.systems/api/interpreter,"
        "https://maps.mail.ru/osm/tools/overpass/api/interpreter,"
        "https://overpass.private.coffee/api/interpreter",
    ).split(",")
    if endpoint.strip()
]
# Per-endpoint attempt timeout; the in-query [timeout:OVERPASS_QUERY_TIMEOUT]
# stays under it so Overpass aborts server-side before the client gives up.
#
# Sized so at least two endpoints fit inside OVERPASS_TOTAL_BUDGET. At the old
# 10s-per-attempt against a 12s budget only ONE attempt ever fitted: a single
# hung endpoint spent the whole budget and every mirror behind it was skipped,
# which is the opposite of what a fallback list is for.
OVERPASS_ATTEMPT_TIMEOUT = float(os.getenv("OVERPASS_ATTEMPT_TIMEOUT", "6"))
OVERPASS_QUERY_TIMEOUT = int(os.getenv("OVERPASS_QUERY_TIMEOUT", "5"))
# Stop starting further fallback attempts once this much wall time is spent:
# the frontend abandons the optional OSM layer after its own timeout (15s), so
# late answers only warm the cache for the next search.
OVERPASS_TOTAL_BUDGET = float(os.getenv("OVERPASS_TOTAL_BUDGET", "13"))
# Below this much remaining budget an attempt cannot finish anything useful, so
# the walk stops rather than opening a connection it will have to abandon.
OVERPASS_MIN_ATTEMPT = float(os.getenv("OVERPASS_MIN_ATTEMPT", "2"))
# A live user request cannot sleep out a Retry-After the way the crawler's
# exponential backoff does, so fair-use backoff is remembered *between*
# requests instead: a failing endpoint is skipped for a cooldown period
# rather than re-hit on every search.
OVERPASS_RATE_LIMIT_COOLDOWN = 60.0  # 429/504: Overpass load-shedding codes
OVERPASS_ERROR_COOLDOWN = 30.0  # other failures (5xx, timeout, bad payload)
OVERPASS_COOLDOWN_MAX = 300.0  # cap for absurd Retry-After values
_overpass_cooldown: dict = {}  # {endpoint: monotonic deadline to skip until}

# Rounded cache-key centres sit up to ~78 m from the true fetch centre, so a
# cached disc must be allowed that much slack when judging whether it covers a
# requested one.
OSM_CACHE_COVER_TOLERANCE_M = 150.0


def _overpass_cooldown_seconds(exc: Exception) -> float:
    """How long to skip an endpoint after `exc`, honouring Retry-After."""
    if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code in (429, 504):
        retry_after = exc.response.headers.get("retry-after")
        if retry_after:
            try:
                return min(float(retry_after), OVERPASS_COOLDOWN_MAX)
            except ValueError:
                pass
        return OVERPASS_RATE_LIMIT_COOLDOWN
    return OVERPASS_ERROR_COOLDOWN


class OverpassCoolingDown(RuntimeError):
    """Every endpoint is inside its failure cooldown, so none was contacted."""


async def _fetch_overpass_elements(query: str) -> list:
    """POST `query` to the first Overpass endpoint that answers usably.

    Endpoints inside their failure cooldown are skipped. If every endpoint is
    cooling down this raises OverpassCoolingDown without contacting anyone: the
    caller has a shipped snapshot to fall back on, so making a user wait on a
    host we already know is failing buys nothing and spends someone else's fair
    -use budget. Cooldowns expire on their own, so live data resumes by itself.

    Each attempt is capped at OVERPASS_ATTEMPT_TIMEOUT and at whatever is left
    of OVERPASS_TOTAL_BUDGET, so the walk can never overrun the budget it is
    given — and, unlike the elapsed-so-far check this replaces, a slow first
    endpoint no longer silently consumes every later endpoint's turn.
    Raises the last failure when endpoints were tried and none answered.
    """
    now = time.monotonic()
    eligible = [ep for ep in OVERPASS_ENDPOINTS if _overpass_cooldown.get(ep, 0.0) <= now]
    if not eligible:
        raise OverpassCoolingDown("every Overpass endpoint is cooling down")

    deadline = now + OVERPASS_TOTAL_BUDGET
    last_exc: Exception = RuntimeError("no Overpass endpoint configured")
    async with httpx.AsyncClient(timeout=OVERPASS_ATTEMPT_TIMEOUT) as client:
        for endpoint in eligible:
            remaining = deadline - time.monotonic()
            if remaining < OVERPASS_MIN_ATTEMPT:
                break
            try:
                resp = await client.post(
                    endpoint,
                    data={"data": query},
                    headers={"User-Agent": OVERPASS_USER_AGENT},
                    timeout=min(OVERPASS_ATTEMPT_TIMEOUT, remaining),
                )
                resp.raise_for_status()
                payload = resp.json()
                if payload.get("remark"):
                    raise RuntimeError("Overpass returned an error remark")
                payload_elements = payload["elements"]
                if not isinstance(payload_elements, list):
                    raise TypeError("Overpass elements must be a list")
                _overpass_cooldown.pop(endpoint, None)
                return payload_elements
            except Exception as exc:
                last_exc = exc
                _overpass_cooldown[endpoint] = (
                    time.monotonic() + _overpass_cooldown_seconds(exc)
                )
                logger.warning(
                    "overpass_endpoint_failed endpoint=%s error=%r", endpoint, exc
                )
    raise last_exc


def _cached_snapshot_near(lat: float, lon: float, radius: int):
    """Newest cached snapshot whose fetch disc covers (lat, lon, radius),
    with the rounded-key tolerance, filtered to the requested radius.

    This is the second-tier fallback behind the exact-key entry: a user who
    widened their radius or nudged the map a cell over still gets the pins a
    recent nearby fetch already proved, instead of an error. Returns None when
    no cached disc covers the request.
    """
    best = None
    for (klat, klon, kradius), (fetched_at, elements) in _osm_cache.items():
        if haversine(lat, lon, klat, klon) + radius > kradius + OSM_CACHE_COVER_TOLERANCE_M:
            continue
        if best is None or fetched_at > best[0]:
            best = (fetched_at, elements)
    if best is None:
        return None
    return [
        el for el in best[1] if haversine(lat, lon, el["lat"], el["lon"]) <= radius
    ]


# The overlay's floor: the committed Overpass crawl (enrich/crawl_osm.py), which
# ships in every build exactly as restricted.py's polygon sets do.
#
# Both cache tiers above are populated ONLY by a successful Overpass fetch, so
# when Overpass fails from the moment the process starts — the very outage they
# exist to cover — they are empty by construction and the overlay 502s. Render's
# free plan makes that the normal case rather than the rare one: it spins the
# service down after ~15 min idle, so most searches land on a cold process with
# an empty cache. A file on disk has neither problem. OSM parking infrastructure
# changes on the order of weeks, so a crawl a few days old is real data; a barred
# "could not be loaded" strip over an empty map is not.
OSM_SNAPSHOT_FILE = Path(__file__).resolve().parent / "enrich" / "osm_parking.json"
# The shipped crawl holds 3,465 features. A floor well under that passes ordinary
# upstream churn but refuses a truncated or half-written file, which would
# otherwise read as "no parking here" — the same fail-closed stance restricted.py
# takes, for the same reason.
OSM_SNAPSHOT_MIN_FEATURES = int(os.getenv("OSM_SNAPSHOT_MIN_FEATURES", "2000"))
_osm_snapshot: Optional[list[dict]] = None
_osm_snapshot_loaded = False


def _load_osm_snapshot() -> Optional[list[dict]]:
    """The committed crawl, normalised to the element shape `_osm_cache` holds.

    Read once and remembered, failure included: a missing or truncated file is
    not going to fix itself mid-process, and re-reading it per request would put
    disk I/O on the path of every failing search. Returns None when the snapshot
    is unusable, which is the one case that still leaves the caller with a 502.
    """
    global _osm_snapshot, _osm_snapshot_loaded
    if _osm_snapshot_loaded:
        return _osm_snapshot

    _osm_snapshot_loaded = True
    try:
        with open(OSM_SNAPSHOT_FILE, encoding="utf-8") as handle:
            raw = json.load(handle)
        if not isinstance(raw, list) or len(raw) < OSM_SNAPSHOT_MIN_FEATURES:
            raise ValueError(
                f"expected a list of >= {OSM_SNAPSHOT_MIN_FEATURES} features, "
                f"got {type(raw).__name__} of length {len(raw) if isinstance(raw, list) else 'n/a'}"
            )
        _osm_snapshot = [
            element
            for element in (_snapshot_element(feature) for feature in raw)
            if element is not None
        ]
        logger.info("osm_snapshot_loaded features=%d", len(_osm_snapshot))
    except Exception:
        logger.exception("shipped OSM snapshot unusable; overlay has no floor")
        _osm_snapshot = None
    return _osm_snapshot


def _snapshot_element(feature: dict) -> Optional[dict]:
    """One crawl record in the shape the live Overpass path produces, or None.

    The crawl stores `osm_id` type-qualified ("node/247342708") where the live
    path builds its id from Overpass's bare numeric id. Reducing to the numeric
    part keeps one physical carpark on one id whichever tier served it, so a pin
    does not change identity — and with it its React key and its dedup against
    the served cards — when the overlay falls back. The crawl carries no
    `capacity`; the field is Optional and simply stays absent.
    """
    try:
        lat = float(feature["lat"])
        lon = float(feature["lon"])
        osm_id = str(feature["osm_id"]).rsplit("/", 1)[-1]
    except (KeyError, TypeError, ValueError):
        return None
    if not osm_id:
        return None
    return {
        "id": f"osm_{osm_id}",
        "name": feature.get("name") or "Parking",
        "lat": lat,
        "lon": lon,
        "fee": feature.get("fee"),
        "parking_type": feature.get("parking_type"),
        "capacity": feature.get("capacity"),
    }


def _shipped_snapshot_near(lat: float, lon: float, radius: int, restricted_areas):
    """Snapshot features within `radius`, filtered exactly as the live path is.

    Restricted-land exclusion and served-carpark dedup are applied here rather
    than once at load time because both depend on state a test (or a reload) can
    change under us, and because narrowing to the radius first leaves only a
    neighbourhood's worth of features to test. An empty list is a real answer —
    some places genuinely have no mapped parking — and is returned as one.
    Returns None only when the snapshot itself is unusable.
    """
    snapshot = _load_osm_snapshot()
    if snapshot is None:
        return None
    near = [
        element
        for element in snapshot
        if haversine(lat, lon, element["lat"], element["lon"]) <= radius
    ]
    dedup_candidates = served_near(
        [(element["lat"], element["lon"]) for element in near], OSM_DEDUP_M
    )
    return [
        element
        for element in near
        if not restricted_areas.contains(element["lat"], element["lon"])
        and not merges_with_served(element["lat"], element["lon"], dedup_candidates)
    ]


def _osm_results_for(elements: list[dict], lat: float, lon: float) -> list[OsmParking]:
    """Build one requester's response: each `distance_m` is measured from that
    requester's exact coordinates, never from the cache-warming request's."""
    results = [
        OsmParking(
            id=element["id"],
            name=element["name"],
            lat=element["lat"],
            lon=element["lon"],
            distance_m=round(haversine(lat, lon, element["lat"], element["lon"])),
            fee=element["fee"],
            parking_type=element["parking_type"],
            capacity=element["capacity"],
        )
        for element in elements
    ]
    results.sort(key=lambda x: x.distance_m)
    return results


@app.get("/api/parking/osm", response_model=list[OsmParking])
async def parking_osm(
    response: Response,
    lat: float = Query(..., ge=SG_LAT_MIN, le=SG_LAT_MAX),
    lon: float = Query(..., ge=SG_LON_MIN, le=SG_LON_MAX),
    radius: int = Query(500, ge=MIN_RADIUS_M, le=MAX_RADIUS_M),
):
    key = (round(lat, 3), round(lon, 3), radius)
    cached = _osm_cache.get(key)
    if cached and (time.monotonic() - cached[0]) < OSM_TTL_SECONDS:
        response.headers["X-EhParkLeh-Osm-State"] = "hit"
        return _osm_results_for(cached[1], lat, lon)

    # OSM records parking that physically exists inside army camps, air/naval
    # bases and prisons. It is real, but no driver can use it, and routing to one
    # sends the driver to a guarded gate, so it is dropped below. This is the
    # same definition the build applies to the static dataset (see
    # restricted.py). Resolved before the Overpass call so a missing polygon set
    # fails here rather than costing an upstream request and then serving
    # everything it returned.
    try:
        restricted_areas = get_restricted_areas()
    except RestrictedDataError as exc:
        logger.exception("restricted-area polygons unavailable")
        raise HTTPException(
            status_code=503, detail="Map parking service unavailable"
        ) from exc

    query = f"""
[out:json][timeout:{OVERPASS_QUERY_TIMEOUT}];
(
  node["amenity"="parking"](around:{radius},{lat},{lon});
  way["amenity"="parking"](around:{radius},{lat},{lon});
  relation["amenity"="parking"](around:{radius},{lat},{lon});
);
out center;
"""
    try:
        payload_elements = await _fetch_overpass_elements(query)
    except Exception as exc:
        if isinstance(exc, OverpassCoolingDown):
            # Not an error: a deliberate skip while the backoff runs.
            logger.info("overpass_all_endpoints_cooling; serving from snapshot")
        else:
            logger.exception("Overpass/OSM request failed on every endpoint")
        if cached:
            response.headers["X-EhParkLeh-Osm-State"] = "stale"
            return _osm_results_for(cached[1], lat, lon)
        nearby = _cached_snapshot_near(lat, lon, radius)
        if nearby is not None:
            response.headers["X-EhParkLeh-Osm-State"] = "stale"
            return _osm_results_for(nearby, lat, lon)
        shipped = _shipped_snapshot_near(lat, lon, radius, restricted_areas)
        if shipped is not None:
            response.headers["X-EhParkLeh-Osm-State"] = "snapshot"
            return _osm_results_for(shipped, lat, lon)
        status_code = 504 if isinstance(exc, httpx.TimeoutException) else 502
        raise HTTPException(status_code=status_code, detail="Map parking service unavailable") from exc

    located: list[tuple[dict, float, float]] = []
    for el in payload_elements:
        if el["type"] == "node":
            el_lat, el_lon = el["lat"], el["lon"]
        else:
            center = el.get("center")
            if not center:
                continue
            el_lat, el_lon = center["lat"], center["lon"]
        located.append((el, el_lat, el_lon))

    # Narrow the served dataset to this batch's neighbourhood once, instead of
    # re-scanning all served records for every Overpass element. A wide-radius
    # search in dense Singapore returns hundreds of elements, and the full
    # product ran to ~10^6 haversine calls with no await to yield on, blocking
    # the event loop for every other request in flight.
    dedup_candidates = served_near(
        [(el_lat, el_lon) for _, el_lat, el_lon in located], OSM_DEDUP_M
    )

    # Requester-independent fields are fixed at fetch time; distance is not
    # one of them (see _osm_results_for).
    elements: list[dict] = []
    excluded = 0
    deduped = 0
    for el, el_lat, el_lon in located:
        if restricted_areas.contains(el_lat, el_lon):
            excluded += 1
            continue

        if merges_with_served(el_lat, el_lon, dedup_candidates):
            deduped += 1
            continue

        tags = el.get("tags", {})
        elements.append(
            {
                "id": f"osm_{el['id']}",
                "name": tags.get("name") or tags.get("addr:street") or "Parking",
                "lat": el_lat,
                "lon": el_lon,
                "fee": tags.get("fee"),
                "parking_type": tags.get("parking") or tags.get("car_park_type"),
                "capacity": tags.get("capacity"),
            }
        )

    if excluded or deduped:
        logger.info(
            "osm_layer_filtered lat=%s lon=%s radius=%d restricted_excluded=%d "
            "merged_deduped=%d kept=%d",
            lat, lon, radius, excluded, deduped, len(elements),
        )

    # Cache the fetched elements (evict the oldest entry when full).
    if len(_osm_cache) >= OSM_CACHE_MAX:
        oldest = min(_osm_cache, key=lambda k: _osm_cache[k][0])
        _osm_cache.pop(oldest, None)
    _osm_cache[key] = (time.monotonic(), elements)
    response.headers["X-EhParkLeh-Osm-State"] = "fresh"
    return _osm_results_for(elements, lat, lon)


# ---------------------------------------------------------------------------
# Tools for AI assistants (agent_tools.py, docs/agent-tools.md)
# ---------------------------------------------------------------------------
# An assistant asks once, where the app asks again a moment later, so it waits
# this long for expired counts to be read again before it gets the old ones.
AGENT_REFRESH_WAIT_SECONDS = 4.0


async def _agent_refresh_counts() -> None:
    prime_live_feed_caches(trigger="agent_tools")
    tasks = [t for t in (_avail_refresh_task, _ev_refresh_task, _datamall_refresh_task) if t is not None]
    if tasks:
        await asyncio.wait(tasks, timeout=AGENT_REFRESH_WAIT_SECONDS)


_agent_tools = agent_tools.AgentTools(
    find_place=_telegram_find_place,
    search=get_carparks,
    forecast=get_forecast,
    card_at=_telegram_card_at,
    refresh_counts=_agent_refresh_counts,
    record=lambda card_id: next((cp for cp in _carpark_cache if cp["id"] == card_id), {}),
    ev_status=lambda: _ev_avail_cache["data"] or {},
    feed_ttls={
        "Availability": AVAILABILITY_TTL_SECONDS,
        "Ev": EV_AVAILABILITY_TTL_SECONDS,
        "Datamall": DATAMALL_AVAILABILITY_TTL_SECONDS,
    },
    client_ip=_client_ip,
    public_host=lambda: httpx.URL(os.getenv("RENDER_EXTERNAL_URL", "").strip()).host or None,
)
app.add_route(agent_tools.MCP_PATH, _agent_tools, include_in_schema=False)
app.add_route(agent_tools.MCP_PATH + "/", _agent_tools, include_in_schema=False)
