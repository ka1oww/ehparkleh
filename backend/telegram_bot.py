"""The EhParkLeh Telegram bot: car parks by chat, and one warning on the way.

A driver sends the bot a place, a postcode or a pin and gets the best 3 car
parks near it, one line each. Tapping one shows its details (price, how fresh
the count is, the forecast, Google Maps and Waze). "Warn me on the way" plus
Telegram's live location starts a watched trip: the same rule as Trip mode
(trip_watch.py) sends at most one warning, and the trip ends on arrival, when
sharing stops, on /end, or after 2 hours. A voice note is turned into words
(voice_notes.py) and searched as if typed. A place shared from Google Maps is
read from its link (maps_links.py). See docs/telegram-bot.md.

Telegram posts every update to /api/telegram/webhook (main.py), which checks
Telegram's secret header before anything else. The bot token is read from the
environment only (TELEGRAM_BOT_TOKEN) and is never logged: it is part of every
Bot API address, so the API client logs the method name only. The webhook's
secret is derived from the token, so there is no second secret to set.

What the bot keeps: nothing between searches (each button carries its own
search), and for a trip only the chat, the car park, the latest position and
the arrival estimate, in memory, until the trip ends. A voice clip is held in
memory until its words are back. The logs hold counts only: no places,
positions, names, chat ids, links, audio or words heard.

The search, live counts, forecasts and the Telegram API are passed in, so the
parsing, the replies and the trip lifecycle are tested without the network
(tests/test_telegram_bot.py). main.py wires them to the website's own code.
"""

from __future__ import annotations

import asyncio
import difflib
import hashlib
import hmac
import html
import logging
import math
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Awaitable, Callable, Literal, Optional

import maps_links
import prices
import trip_watch
from voice_notes import VoiceDown

logger = logging.getLogger("ehparkleh.telegram")

SGT = timezone(timedelta(hours=8))
API_BASE = "https://api.telegram.org"
WEBHOOK_PATH = "/api/telegram/webhook"
SECRET_HEADER = "X-Telegram-Bot-Api-Secret-Token"
ALLOWED_UPDATES = ["message", "edited_message", "callback_query"]
COMMANDS = [
    {"command": "start", "description": "What I do"},
    {"command": "help", "description": "How to ask"},
    {"command": "end", "description": "Stop a watched trip"},
]

# The search.
SEARCH_RADIUS_M = 1000
PAGE_SIZE = 3
MAX_RESULTS = 12
MAX_TEXT_CHARS = 100
# Until the bot knows where the driver is, the dot is for this far ahead
# (the captain's call, 17 Dec 2026), rounded up to the forecast's 5 minutes.
DEFAULT_ARRIVAL_MINUTES = 15
ARRIVAL_STEP_SECONDS = 5 * 60
# A count read longer ago than this reads "recent", as on the website.
LIVE_MAX_AGE_SECONDS = 3 * 60

# The best guess for a misspelt place: how close a car park's name must be.
GUESS_MIN_SCORE = 0.8
# A second name this close to the best, and far from it, makes the guess a
# question with two buttons instead.
GUESS_TIE_MARGIN = 0.04
GUESS_TIE_MIN_APART_M = 300

# Trips.
ARRIVED_RADIUS_M = 150
PENDING_SECONDS = 15 * 60
TRIP_MAX_SECONDS = 2 * 3600
# Telegram updates a live location as the phone moves. A trip that hears
# nothing for this long is treated as sharing having stopped.
STALE_SECONDS = 15 * 60
# Driving minutes per km of straight line, as the website's arrival.ts.
MIN_PER_KM = 2.6
# Telegram's live_period for "until I turn it off".
LIVE_FOREVER = 0x7FFFFFFF
MAX_TRIPS = 2000
MAX_QUIET = 5000

# A chat may ask this many times a minute, so one chat cannot use up the
# place search.
RATE_LIMIT = 30
RATE_WINDOW_SECONDS = 60.0

# Voice notes: long enough to say a place. Telegram's clips run well under
# 10 KB a second, so the size cap only stops something odd.
VOICE_MAX_SECONDS = 20
VOICE_MAX_BYTES = 300_000
# Downloading and hearing a clip together may take this long.
VOICE_TIMEOUT_SECONDS = 25.0
HEARD_MARK = "🎤"

Filter = Literal["a", "h", "m", "s"]
FILTER_LABEL = {"h": "HDB", "m": "Malls", "s": "Free Sun"}
FILTER_QUERY: dict[str, dict] = {
    "a": {},
    "h": {"category": "HDB"},
    "m": {"category": "Mall"},
    "s": {"free_sun_ph": True},
}
KIND_LABEL = {"HDB": "HDB", "Mall": "Mall", "Street": "Street parking", "Private": "Private"}

TEXT_START = "Hi! Send a place, a postcode or a pin 📍 and I'll find car parks with lots free."
TEXT_HELP = (
    "Send a place (Junction 8), a postcode (570246), or a pin with 📎 then Location.\n"
    "Tap a car park for its price and directions.\n"
    "In Google Maps, tap a place, then Share, and send it here."
)
TEXT_NOT_FOUND = "Can't find that. Try a postcode or a pin 📍"
TEXT_VOICE = "I can't hear voice notes. Type a place or send a pin."
TEXT_HELP_VOICE = f"\nOr send a voice note, up to {VOICE_MAX_SECONDS} seconds. Cloudflare turns the clip into words."
TEXT_VOICE_LONG = f"That's too long. Keep it under {VOICE_MAX_SECONDS} seconds, or type a place."
TEXT_VOICE_EMPTY = "I didn't catch that. Type a place or send a pin 📍"
TEXT_VOICE_NOT_FOUND = "Can't find that. Type the place or send a pin 📍"
TEXT_VOICE_DOWN = "I can't hear voice notes right now. Type a place or send a pin 📍"
TEXT_LINK_UNREADABLE = "I can't tell where that link goes. Send a pin 📍 or type the place."
TEXT_OTHER = "Send a place, a postcode or a pin 📍"
TEXT_SEARCH_DOWN = "Place search is down right now. Send a pin instead 📍"
TEXT_COUNTS_DOWN = "Live counts are loading. Try again in a moment."
TEXT_PICK_FIRST = "Pick a car park first. Send a place, tap a car park, then Warn me on the way."
TEXT_LOST = "I lost track of your trip. Tap Warn me on the way again."
TEXT_ABROAD = "That pin is outside Singapore. Send a place or a pin in Singapore."

# Singapore, as main.py bounds it.
SG_LAT = (1.13, 1.50)
SG_LON = (103.55, 104.15)


# ---------------------------------------------------------------------------
# Webhook secret
# ---------------------------------------------------------------------------
def webhook_secret(token: str) -> str:
    """The secret Telegram sends with every update, made from the token.

    Telegram allows 1 to 256 of A-Z, a-z, 0-9, _ and -, so hex suits.
    """
    return hmac.new(token.encode(), b"ehparkleh-telegram-webhook", hashlib.sha256).hexdigest()


def secret_ok(sent: Optional[str], expected: str) -> bool:
    return bool(sent) and hmac.compare_digest(sent.encode(), expected.encode())


# ---------------------------------------------------------------------------
# Reading a message
# ---------------------------------------------------------------------------
@dataclass
class Incoming:
    kind: Literal["start", "help", "end", "postcode", "place", "pin", "live", "voice", "link", "other"]
    text: str = ""
    # A Google Maps link only; ``text`` is then the whole message.
    link: str = ""
    lat: float = 0.0
    lon: float = 0.0
    # Live location only: how long it is shared for, seconds (None once it stops).
    live_period: Optional[int] = None
    # Voice notes only.
    file_id: str = ""
    seconds: int = 0
    size: int = 0


_POSTCODE_RE = re.compile(r"^\s*(?:s(?:ingapore)?\s*\(?)?(\d{6})\)?\s*$", re.IGNORECASE)
_COMMAND_RE = re.compile(r"^/([a-z]+)(?:@\w+)?(?:\s|$)", re.IGNORECASE)


def parse_message(message: dict) -> Incoming:
    """What a driver sent: a command, a postcode, a place, a pin, a Maps link, live location."""
    location = message.get("location")
    if isinstance(location, dict):
        try:
            lat, lon = float(location["latitude"]), float(location["longitude"])
        except (KeyError, TypeError, ValueError):
            return Incoming("other")
        period = location.get("live_period")
        if isinstance(period, int) and period > 0:
            return Incoming("live", lat=lat, lon=lon, live_period=period)
        return Incoming("pin", lat=lat, lon=lon)
    voice = message.get("voice")
    if isinstance(voice, dict):
        seconds, size = voice.get("duration"), voice.get("file_size")
        return Incoming(
            "voice",
            file_id=str(voice.get("file_id") or ""),
            seconds=seconds if isinstance(seconds, int) else 0,
            size=size if isinstance(size, int) else 0,
        )
    if any(k in message for k in ("audio", "video_note")):
        return Incoming("voice")
    text = message.get("text")
    if not isinstance(text, str) or not text.strip():
        return Incoming("other")
    whole, text = text, " ".join(text.split())[:MAX_TEXT_CHARS]
    command = _COMMAND_RE.match(text)
    if command:
        name = command.group(1).lower()
        if name in ("start", "help", "end"):
            return Incoming(name)  # type: ignore[arg-type]
        return Incoming("help")
    link = maps_links.find_link(whole)
    if link:
        return Incoming("link", text=whole, link=link)
    postcode = _POSTCODE_RE.match(text)
    if postcode:
        return Incoming("postcode", text=postcode.group(1))
    return Incoming("place", text=text)


def parse_heard(words: str) -> Optional[Incoming]:
    """What a voice note said, read as typed text. None when it said nothing.

    Whisper writes sentences: "Junction 8." and a postcode as "57 02 46".
    """
    text = " ".join(words.split()).strip(" .,!?\"'")[:MAX_TEXT_CHARS]
    if not re.search(r"\w", text):
        return None
    postcode = _POSTCODE_RE.match(re.sub(r"[\s.,-]", "", text))
    if postcode:
        return Incoming("postcode", text=postcode.group(1))
    return Incoming("place", text=text)


# Words that are not the place: "jnction8 carpak pls" is "jnction8".
_FILLER_RE = re.compile(
    r"\b(?:car\s*-?\s*parks?|car\s*paks?|carpaks?|carpks?|parking|cp|pls|plz|please|"
    r"thanks|thx|leh|lah|lor|ah|eh|ar)\b",
    re.IGNORECASE,
)
_LEAD_RE = re.compile(r"^(?:(?:any|got|where|find|me|the|nearest|near|nearby|at|around|to|for|in)\s+)+", re.IGNORECASE)


def strip_filler(text: str) -> str:
    """The place in a message, with chat words like 'carpark' and 'pls' dropped."""
    out = _FILLER_RE.sub(" ", text)
    out = re.sub(r"[?!.,]+", " ", out)
    out = " ".join(out.split())
    out = _LEAD_RE.sub("", out)
    return out.strip()


# ---------------------------------------------------------------------------
# Names
# ---------------------------------------------------------------------------
_ABBREV = {
    "STREET": "St", "AVENUE": "Ave", "ROAD": "Rd", "DRIVE": "Dr", "CRESCENT": "Cres",
    "BLOCK": "Blk", "BLK": "Blk", "NORTH": "Nth", "SOUTH": "Sth", "CENTRAL": "Ctrl",
    "MRT": "MRT", "LRT": "LRT", "HDB": "HDB", "MSCP": "MSCP", "URA": "URA", "PH": "PH",
}
_SUFFIX_RE = re.compile(r"\s*(?:-\s*)?\b(?:car\s*park|carpark|parking)\s*$", re.IGNORECASE)


def nice_name(raw: Optional[str]) -> str:
    """'BLK 514 BISHAN STREET 13' -> 'Blk 514 Bishan St 13', 'Junction 8 car park' -> 'Junction 8'."""
    name = " ".join(str(raw or "").split())
    if not name:
        return "Car park"
    shouting = name.upper() == name
    trimmed = _SUFFIX_RE.sub("", name).strip()
    name = trimmed or name
    if shouting:
        words = []
        for word in name.split(" "):
            words.append(_ABBREV.get(word, word.capitalize() if word.isalpha() else word))
        name = " ".join(words)
    return name.replace("|", "/")


def short_name(name: str, limit: int = 18) -> str:
    """A button-sized name: 'Blk 514' for a block, else the name cut short."""
    block = re.match(r"^(Blk \S+)", name)
    if block:
        return block.group(1)
    if len(name) <= limit:
        return name
    cut = name[: limit - 1]
    if " " in cut:
        cut = cut[: cut.rindex(" ")]
    return cut.rstrip() + "…"


def name_key(text: str) -> str:
    """Letters and digits only, lower case: what the best guess compares."""
    return re.sub(r"[^a-z0-9]", "", _SUFFIX_RE.sub("", text).lower())


@dataclass
class Spot:
    lat: float
    lon: float
    title: str


@dataclass
class Guess:
    best: Optional[Spot] = None
    choices: list[Spot] = field(default_factory=list)


class NameIndex:
    """The car parks' own names, for the best guess at a misspelt place."""

    def __init__(self, entries: list[tuple[str, float, float]]):
        seen: dict[str, tuple[str, float, float]] = {}
        for raw, lat, lon in entries:
            name = nice_name(raw)
            key = name_key(name)
            if len(key) >= 3 and key not in seen:
                seen[key] = (name, lat, lon)
        self.entries = [(key, name, lat, lon) for key, (name, lat, lon) in seen.items()]

    def guess(self, text: str) -> Guess:
        key = name_key(text)
        if len(key) < 4:
            return Guess()
        matcher = difflib.SequenceMatcher(autojunk=False)
        matcher.set_seq2(key)
        scored: list[tuple[float, str, float, float]] = []
        for other, name, lat, lon in self.entries:
            matcher.set_seq1(other)
            if matcher.real_quick_ratio() < GUESS_MIN_SCORE or matcher.quick_ratio() < GUESS_MIN_SCORE:
                continue
            score = matcher.ratio()
            if score >= GUESS_MIN_SCORE:
                scored.append((score, name, lat, lon))
        if not scored:
            return Guess()
        scored.sort(key=lambda s: (-s[0], s[1]))
        top = scored[0]
        best = Spot(top[2], top[3], top[1])
        for score, name, lat, lon in scored[1:]:
            if top[0] - score > GUESS_TIE_MARGIN:
                break
            if distance_m(top[2], top[3], lat, lon) >= GUESS_TIE_MIN_APART_M:
                return Guess(choices=[best, Spot(lat, lon, name)])
        return Guess(best=best)


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------
def distance_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6_371_000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def in_singapore(lat: float, lon: float) -> bool:
    return SG_LAT[0] <= lat <= SG_LAT[1] and SG_LON[0] <= lon <= SG_LON[1]


def clock(t: float) -> str:
    """'6.40pm', Singapore time."""
    local = datetime.fromtimestamp(t, SGT)
    hour = local.hour % 12 or 12
    return f"{hour}.{local.minute:02d}{'am' if local.hour < 12 else 'pm'}"


def default_arrival(now: float) -> float:
    t = now + DEFAULT_ARRIVAL_MINUTES * 60
    return math.ceil(t / ARRIVAL_STEP_SECONDS) * ARRIVAL_STEP_SECONDS


def driving_arrival(distance: float, now: float) -> float:
    """When a driver this far away gets there, from where they are now."""
    return now + max(1.0, distance / 1000 * MIN_PER_KM) * 60


def dot(forecast: Optional[int]) -> str:
    if forecast is None:
        return "⚪"
    if forecast >= trip_watch.OUTLOOK_GOOD_LOTS:
        return "🟢"
    if forecast > trip_watch.OUTLOOK_FULL_LOTS:
        return "🟡"
    return "🔴"


def best_bet(cards: list[dict]) -> list[dict]:
    """The website's default order: room first, then no count, then full."""

    def tier(c: dict) -> int:
        lots = c.get("lots_available")
        if not isinstance(lots, int):
            return 1
        return 0 if lots > 0 else 2

    return sorted(cards, key=lambda c: (tier(c), c.get("distance_m", 0)))


def maps_url(lat: float, lon: float) -> str:
    return f"https://www.google.com/maps/dir/?api=1&destination={lat:.6f},{lon:.6f}"


def waze_url(lat: float, lon: float) -> str:
    return f"https://www.waze.com/ul?ll={lat:.6f},{lon:.6f}&navigate=yes"


def card_name(card: dict) -> str:
    return nice_name(card.get("name") or card.get("address") or card.get("id"))


def _fit(prefix: str, title: str) -> str:
    """``prefix`` plus as much of ``title`` as fits Telegram's 64-byte callback data."""
    room = 64 - len(prefix.encode())
    cut = title.encode()[: max(room, 0)].decode("utf-8", "ignore")
    return prefix + cut


def list_data(lat: float, lon: float, flt: str, page: int, title: str) -> str:
    return _fit(f"L|{lat:.5f},{lon:.5f}|{flt}|{page}|", title)


def filter_data(lat: float, lon: float, flt: str, title: str) -> str:
    return _fit(f"F|{lat:.5f},{lon:.5f}|{flt}|", title)


def detail_data(card_id: str, lat: float, lon: float, flt: str, page: int) -> Optional[str]:
    data = f"D|{card_id}|{lat:.5f},{lon:.5f}|{flt}|{page}"
    return data if len(data.encode()) <= 64 else None


def button(text: str, data: Optional[str] = None, url: Optional[str] = None) -> dict:
    return {"text": text, "url": url} if url else {"text": text, "callback_data": data}


def keyboard(rows: list[list[dict]]) -> dict:
    return {"inline_keyboard": [r for r in rows if r]}


# ---------------------------------------------------------------------------
# Trips
# ---------------------------------------------------------------------------
@dataclass
class ChatTrip:
    chat_id: int
    carpark: trip_watch.Place
    created: float
    # Set once live location is on.
    live_message_id: Optional[int] = None
    live_until: Optional[float] = None
    started: Optional[float] = None
    last_update: Optional[float] = None
    position: Optional[tuple[float, float]] = None
    # Expected arrival, epoch seconds, from the latest position.
    arrive: float = 0.0
    warned: bool = False
    # The car park the warning offered: arriving there ends the trip too.
    offered: Optional[trip_watch.Place] = None

    @property
    def live(self) -> bool:
        return self.live_message_id is not None


# What main.py supplies.
FindPlace = Callable[[str, bool], Awaitable[Optional[Spot]]]  # (text, is_postcode)
Nearby = Callable[[float, float, int, str], Awaitable[Optional[list[dict]]]]
Forecasts = Callable[[list[str], float], Awaitable[dict[str, int]]]
CountAge = Callable[[dict], Optional[float]]
CardAt = Callable[[str], Optional[tuple[float, float]]]
Api = Callable[[str, dict], Awaitable[Optional[dict]]]
FetchFile = Callable[[str, int], Awaitable[Optional[bytes]]]  # (file_id, max_bytes)
Transcribe = Callable[[bytes], Awaitable[str]]  # raises VoiceDown
FollowLink = Callable[[str], Awaitable[Optional[str]]]  # short Maps link -> full one


class PlaceSearchDown(Exception):
    """The place search cannot answer right now."""


class CountsDown(Exception):
    """The live counts are not loaded yet."""


class Bot:
    def __init__(
        self,
        *,
        api: Api,
        find_place: FindPlace,
        nearby: Nearby,
        forecasts: Forecasts,
        count_age: CountAge,
        card_at: CardAt,
        names: NameIndex,
        watch_nearby: trip_watch.Nearby,
        fetch_file: Optional[FetchFile] = None,
        transcribe: Optional[Transcribe] = None,
        follow_link: Optional[FollowLink] = None,
        clock_fn: Callable[[], float] = time.time,
    ):
        self.api = api
        self.fetch_file = fetch_file
        # None while voice notes are off.
        self.transcribe = transcribe
        self.follow_link = follow_link
        self.find_place = find_place
        self.nearby = nearby
        self.forecasts = forecasts
        self.count_age = count_age
        self.card_at = card_at
        self.names = names
        self.watch_nearby = watch_nearby
        self.now = clock_fn
        self.trips: dict[int, ChatTrip] = {}
        # Live locations the bot has already answered and will not answer
        # again: (chat, message) -> until when.
        self.quiet: dict[tuple[int, int], float] = {}
        self._asks: dict[int, list[float]] = {}
        self._locks: dict[int, asyncio.Lock] = {}
        self._tasks: set[asyncio.Task] = set()

    # -- the webhook -------------------------------------------------------
    def dispatch(self, update: dict) -> None:
        """Handle ``update`` in the background, so Telegram gets its answer at once."""
        task = asyncio.create_task(self.handle(update))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def handle(self, update: dict) -> None:
        chat_id = _chat_of(update)
        if chat_id is None:
            return
        lock = self._locks.setdefault(chat_id, asyncio.Lock())
        try:
            async with lock:
                await self._handle(update)
        except Exception as exc:  # one bad update must not stop the bot
            logger.warning("telegram update result=error error_type=%s", type(exc).__name__)
        finally:
            if not lock.locked() and len(self._locks) > MAX_TRIPS:
                self._locks.pop(chat_id, None)

    async def _handle(self, update: dict) -> None:
        if "callback_query" in update:
            await self.on_callback(update["callback_query"])
            return
        edited = "edited_message" in update
        message = update.get("edited_message") if edited else update.get("message")
        if not isinstance(message, dict) or (message.get("chat") or {}).get("type") != "private":
            return
        chat_id = int(message["chat"]["id"])
        incoming = parse_message(message)
        if edited:
            if incoming.kind in ("live", "pin") and "location" in message:
                await self.on_live_update(chat_id, message, incoming)
            return
        logger.info("telegram update kind=%s", incoming.kind)
        if incoming.kind == "start":
            await self.say(chat_id, TEXT_START)
        elif incoming.kind == "help":
            await self.say(chat_id, TEXT_HELP + (TEXT_HELP_VOICE if self.transcribe else ""))
        elif incoming.kind == "end":
            trip = self.trips.pop(chat_id, None)
            if trip and trip.live_message_id is not None:
                self._quiet(chat_id, trip.live_message_id, trip.live_until)
            await self.say(chat_id, "Trip over." if trip else "No trip running.")
        elif incoming.kind == "voice":
            await self.on_voice(chat_id, incoming)
        elif incoming.kind == "other":
            await self.say(chat_id, TEXT_OTHER)
        elif incoming.kind == "live":
            await self.on_live_start(chat_id, message, incoming)
        elif not self._allow(chat_id):
            return
        elif incoming.kind == "pin" and not in_singapore(incoming.lat, incoming.lon):
            await self.say(chat_id, TEXT_ABROAD)
        elif incoming.kind == "pin":
            await self.send_list(chat_id, Spot(incoming.lat, incoming.lon, "your pin"))
        elif incoming.kind == "link":
            await self.on_link(chat_id, incoming)
        else:
            await self.on_text(chat_id, incoming)

    def _allow(self, chat_id: int) -> bool:
        now = self.now()
        asks = [t for t in self._asks.get(chat_id, []) if now - t < RATE_WINDOW_SECONDS]
        if len(asks) >= RATE_LIMIT:
            self._asks[chat_id] = asks
            return False
        asks.append(now)
        self._asks[chat_id] = asks
        if len(self._asks) > MAX_QUIET:
            for cid in [c for c, ts in self._asks.items() if not ts or now - ts[-1] >= RATE_WINDOW_SECONDS]:
                del self._asks[cid]
        return True

    # -- searching ----------------------------------------------------------
    async def on_voice(self, chat_id: int, incoming: Incoming) -> None:
        """Turn a voice note into words and search them as if they were typed."""
        if self.transcribe is None or self.fetch_file is None:
            await self.say(chat_id, TEXT_VOICE)
            return
        if not self._allow(chat_id):
            return
        if not incoming.file_id:  # a music file or a video message
            await self.say(chat_id, TEXT_OTHER)
            return
        if incoming.seconds > VOICE_MAX_SECONDS or incoming.size > VOICE_MAX_BYTES:
            await self.say(chat_id, TEXT_VOICE_LONG)
            return
        try:
            words = await asyncio.wait_for(self._hear(incoming.file_id), VOICE_TIMEOUT_SECONDS)
        except (VoiceDown, asyncio.TimeoutError) as exc:
            logger.warning("telegram voice result=failed error_type=%s", type(exc).__name__)
            await self.say(chat_id, TEXT_VOICE_DOWN)
            return
        said = parse_heard(words)
        logger.info("telegram voice result=%s", "heard" if said else "empty")
        if said is None:
            await self.say(chat_id, TEXT_VOICE_EMPTY)
            return
        heard = f"{HEARD_MARK} <i>{html.escape(said.text)}</i>\n"
        await self.on_text(chat_id, said, heard)

    async def _hear(self, file_id: str) -> str:
        audio = await self.fetch_file(file_id, VOICE_MAX_BYTES)  # type: ignore[misc]
        if not audio:
            raise VoiceDown()
        return await self.transcribe(audio)  # type: ignore[misc]

    async def on_text(self, chat_id: int, incoming: Incoming, heard: str = "") -> None:
        """Answer a place or a postcode. ``heard`` is the line a voice note's reply opens with."""
        try:
            spot = await self.locate(incoming)
        except PlaceSearchDown:
            await self.say(chat_id, heard + TEXT_SEARCH_DOWN)
            return
        await self.answer(chat_id, spot, heard + TEXT_VOICE_NOT_FOUND if heard else TEXT_NOT_FOUND, heard)

    async def answer(self, chat_id: int, spot: "Spot | Guess", not_found: str, heard: str = "") -> None:
        """The list for a place, two buttons for a close guess, else ``not_found``."""
        if isinstance(spot, Spot):
            await self.send_list(chat_id, spot, heard)
        elif spot.choices:
            rows = [[button(c.title, list_data(c.lat, c.lon, "a", 0, c.title))] for c in spot.choices]
            await self.say(chat_id, heard + "Did you mean:", keyboard(rows))
        else:
            await self.say(chat_id, not_found)

    async def on_link(self, chat_id: int, incoming: Incoming) -> None:
        """Answer a place shared from Google Maps as if it were a pin there."""
        link: Optional[str] = incoming.link
        if maps_links.is_short(incoming.link):
            link = await self.follow_link(incoming.link) if self.follow_link else None
        shared = maps_links.parse(link) if link else maps_links.Shared()
        if shared.coords is not None:
            logger.info("telegram link result=coordinates")
            lat, lon = shared.coords
            if not in_singapore(lat, lon):
                await self.say(chat_id, TEXT_ABROAD)
                return
            await self.send_list(chat_id, Spot(lat, lon, shared.name or "your pin"))
            return
        if not shared:  # the link told nothing, so the words sent with it
            shared = maps_links.words_beside(incoming.text)
        try:
            spot = await self.locate_shared(shared)
        except PlaceSearchDown:
            await self.say(chat_id, TEXT_SEARCH_DOWN)
            return
        logger.info("telegram link result=%s", "named" if isinstance(spot, Spot) else "not_found")
        await self.answer(chat_id, spot, TEXT_LINK_UNREADABLE)

    async def locate_shared(self, shared: maps_links.Shared) -> "Spot | Guess":
        """A shared name and address. The postcode first: it is the building itself."""
        if shared.postcode:
            try:
                spot = await self.locate(Incoming("postcode", text=shared.postcode))
            except PlaceSearchDown:
                if not shared.searches:
                    raise
                spot = Guess()  # a car park's own name still works below
            if isinstance(spot, Spot):
                return Spot(spot.lat, spot.lon, shared.name or spot.title)
        guess = Guess()
        for words in shared.searches:
            found = await self.locate(Incoming("place", text=words[:MAX_TEXT_CHARS]))
            if isinstance(found, Spot):
                return found
            guess = guess if guess.choices else found
        return guess

    async def locate(self, incoming: Incoming) -> "Spot | Guess":
        """The place a message names. A Guess when the search found nothing.

        The car parks' own names are the last resort, and also the stand-in
        while the place search is down.
        """
        is_postcode = incoming.kind == "postcode"
        cleaned = strip_filler(incoming.text) or incoming.text
        try:
            spot = await self.find_place(incoming.text, is_postcode)
            if spot is not None or is_postcode:
                return spot if spot is not None else Guess()
            if cleaned.lower() != incoming.text.lower():
                spot = await self.find_place(cleaned, False)
                if spot is not None:
                    return spot
        except PlaceSearchDown:
            guess = Guess() if is_postcode else self.names.guess(cleaned)
            if guess.best is None:
                raise
            return guess.best
        guess = self.names.guess(cleaned)
        return guess.best if guess.best is not None else guess

    async def results(self, spot: Spot, flt: str) -> list[dict]:
        cards = await self.nearby(spot.lat, spot.lon, SEARCH_RADIUS_M, flt)
        if cards is None:
            raise CountsDown()
        return best_bet(cards)[:MAX_RESULTS]

    async def send_list(self, chat_id: int, spot: Spot, heard: str = "") -> None:
        try:
            text, markup = await self.render_list(spot, "a", 0)
        except CountsDown:
            await self.say(chat_id, heard + TEXT_COUNTS_DOWN)
            return
        await self.say(chat_id, heard + text, markup)

    async def render_list(self, spot: Spot, flt: str, page: int) -> tuple[str, dict]:
        cards = await self.results(spot, flt)
        pages = max(1, math.ceil(len(cards) / PAGE_SIZE))
        page = min(max(page, 0), pages - 1)
        shown = cards[page * PAGE_SIZE : (page + 1) * PAGE_SIZE]
        arrive = default_arrival(self.now())
        counted = [c["id"] for c in shown if isinstance(c.get("lots_available"), int)]
        found = await self.forecasts(counted, arrive) if counted else {}
        return list_text(spot, flt, page, shown, found, arrive), list_markup(spot, flt, page, shown, len(cards))

    async def render_detail(self, card_id: str, spot: Spot, flt: str, page: int) -> Optional[tuple[str, dict]]:
        cards = await self.results(spot, flt)
        card = next((c for c in cards if c.get("id") == card_id), None)
        if card is None:
            return None
        arrive = default_arrival(self.now())
        forecast = None
        if isinstance(card.get("lots_available"), int):
            forecast = (await self.forecasts([card_id], arrive)).get(card_id)
        text = detail_text(card, spot, forecast, arrive, self.count_age(card))
        lat, lon = float(card["lat"]), float(card["lon"])
        markup = keyboard(
            [
                [button("Google Maps", url=maps_url(lat, lon)), button("Waze", url=waze_url(lat, lon))],
                [button("🚗 Warn me on the way", f"W|{card_id}")] if len(f"W|{card_id}".encode()) <= 64 else [],
                [button("‹ Back to list", list_data(spot.lat, spot.lon, flt, page, spot.title))],
            ]
        )
        return text, markup

    # -- buttons ------------------------------------------------------------
    async def on_callback(self, query: dict) -> None:
        data = str(query.get("data") or "")
        message = query.get("message") or {}
        chat = message.get("chat") or {}
        await self.api("answerCallbackQuery", {"callback_query_id": query.get("id")})
        if chat.get("type") != "private" or not data:
            return
        chat_id, message_id = int(chat["id"]), message.get("message_id")
        kind = data[:1]
        logger.info("telegram update kind=button_%s", kind if kind in "LFDWXK" else "other")
        if kind in ("L", "F", "D") and not self._allow(chat_id):
            return
        try:
            if kind == "L":
                spot, flt, page = _parse_list(data)
                text, markup = await self.render_list(spot, flt, page)
                await self.edit(chat_id, message_id, text, markup)
            elif kind == "F":
                spot, flt = _parse_filter(data)
                await self.api(
                    "editMessageReplyMarkup",
                    {"chat_id": chat_id, "message_id": message_id, "reply_markup": filter_markup(spot, flt)},
                )
            elif kind == "D":
                card_id, lat, lon, flt, page = _parse_detail(data)
                spot = Spot(lat, lon, title_from_list(str(message.get("text") or "")))
                shown = await self.render_detail(card_id, spot, flt, page)
                if shown is None:
                    text, markup = await self.render_list(spot, flt, page)
                    shown = (text, markup)
                await self.edit(chat_id, message_id, *shown)
            elif kind == "W":
                await self.on_warn_me(chat_id, data[2:])
            elif kind == "X":
                trip = self.trips.pop(chat_id, None)
                if trip and trip.live_message_id is not None:
                    self._quiet(chat_id, trip.live_message_id, trip.live_until)
                await self.edit(chat_id, message_id, "Trip cancelled.", None)
            elif kind == "K":
                await self.api(
                    "editMessageReplyMarkup",
                    {"chat_id": chat_id, "message_id": message_id, "reply_markup": keyboard([])},
                )
        except CountsDown:
            await self.say(chat_id, TEXT_COUNTS_DOWN)
        except (ValueError, IndexError):
            logger.info("telegram update result=bad_button")

    # -- trips ----------------------------------------------------------------
    async def on_warn_me(self, chat_id: int, card_id: str) -> None:
        place = await self._place(card_id)
        if place is None:
            await self.say(chat_id, TEXT_NOT_FOUND)
            return
        old = self.trips.get(chat_id)
        if old is not None and old.live_message_id is not None:
            self._quiet(chat_id, old.live_message_id, old.live_until)
        self._make_room()
        self.trips[chat_id] = ChatTrip(chat_id=chat_id, carpark=place, created=self.now())
        text = (
            f"🚗 <b>{html.escape(place.title)}</b>\n"
            "Share your live location and I'll warn you if it fills up.\n"
            "<i>📎 › Location › Share My Live Location</i>"
        )
        markup = keyboard(
            [
                [button("Google Maps", url=maps_url(place.lat, place.lon)), button("Waze", url=waze_url(place.lat, place.lon))],
                [button("Cancel", "X")],
            ]
        )
        await self.say(chat_id, text, markup)

    async def _place(self, card_id: str) -> Optional[trip_watch.Place]:
        """The car park behind a button, from the live search around itself."""
        found = [c for c in await self._around_ids(card_id) if c.get("id") == card_id]
        if not found:
            return None
        card = found[0]
        return trip_watch.Place(
            id=card_id, title=card_name(card)[: trip_watch.MAX_TITLE_CHARS], lat=float(card["lat"]), lon=float(card["lon"])
        )

    async def _around_ids(self, card_id: str) -> list[dict]:
        spot = self.card_at(card_id)
        if spot is None:
            return []
        cards = await self.nearby(spot[0], spot[1], 100, "a")
        if cards is None:
            raise CountsDown()
        return cards

    def _make_room(self) -> None:
        if len(self.trips) < MAX_TRIPS:
            return
        oldest = min(self.trips.values(), key=lambda t: t.created)
        self.trips.pop(oldest.chat_id, None)

    def _quiet(self, chat_id: int, message_id: int, until: Optional[float]) -> None:
        now = self.now()
        if len(self.quiet) >= MAX_QUIET:
            for key in [k for k, u in self.quiet.items() if u <= now]:
                del self.quiet[key]
            while len(self.quiet) >= MAX_QUIET:
                self.quiet.pop(next(iter(self.quiet)))
        self.quiet[(chat_id, message_id)] = min(until or now + 8 * 3600, now + 8 * 3600)

    def _is_quiet(self, chat_id: int, message_id: int) -> bool:
        until = self.quiet.get((chat_id, message_id))
        if until is None:
            return False
        if until <= self.now():
            del self.quiet[(chat_id, message_id)]
            return False
        return True

    async def on_live_start(self, chat_id: int, message: dict, incoming: Incoming) -> None:
        message_id = int(message.get("message_id") or 0)
        now = self.now()
        trip = self.trips.get(chat_id)
        live_until = _live_until(message, incoming, now)
        if trip is None or trip.live or now - trip.created > PENDING_SECONDS:
            if trip is not None and not trip.live:
                self.trips.pop(chat_id, None)
            self._quiet(chat_id, message_id, live_until)
            await self.say(chat_id, TEXT_PICK_FIRST)
            return
        trip.live_message_id = message_id
        trip.live_until = live_until
        trip.started = now
        if await self._move(trip, incoming.lat, incoming.lon):
            return
        arrive = trip.arrive
        line = f"👀 Watching. About {clock(arrive)} there"
        if arrive - now > trip_watch.MAX_ARRIVAL_SECONDS:
            line += ". I'll start checking when you're closer."
        else:
            forecast = (await self.forecasts([trip.carpark.id], arrive)).get(trip.carpark.id)
            if forecast is not None:
                line += f", {dot(forecast)} about {forecast} lots. I'll only message if it fills up."
            else:
                line += ". There's no forecast for this car park, so I can't warn about it."
        await self.say(chat_id, line)

    async def on_live_update(self, chat_id: int, message: dict, incoming: Incoming) -> None:
        message_id = int(message.get("message_id") or 0)
        trip = self.trips.get(chat_id)
        if trip is None or trip.live_message_id != message_id:
            if incoming.kind == "live" and not self._is_quiet(chat_id, message_id):
                now = self.now()
                self._quiet(chat_id, message_id, _live_until(message, incoming, now))
                await self.say(chat_id, TEXT_LOST)
            return
        if incoming.kind != "live":
            # A live location without a sharing period has stopped.
            await self.end(trip, "🛑 Sharing stopped. Trip over.")
            return
        await self._move(trip, incoming.lat, incoming.lon)

    async def _move(self, trip: ChatTrip, lat: float, lon: float) -> bool:
        """Record a new position. Returns True when that ended the trip (arrived)."""
        now = self.now()
        trip.position = (lat, lon)
        trip.last_update = now
        targets = [trip.carpark] + ([trip.offered] if trip.offered else [])
        if any(distance_m(lat, lon, p.lat, p.lon) <= ARRIVED_RADIUS_M for p in targets):
            await self.end(trip, "✅ You're there. Trip over.")
            return True
        trip.arrive = driving_arrival(distance_m(lat, lon, trip.carpark.lat, trip.carpark.lon), now)
        return False

    async def end(self, trip: ChatTrip, text: str) -> None:
        if self.trips.get(trip.chat_id) is trip:
            del self.trips[trip.chat_id]
        if trip.live_message_id is not None:
            self._quiet(trip.chat_id, trip.live_message_id, trip.live_until)
        logger.info("telegram trip result=ended")
        await self.say(trip.chat_id, text)

    async def check_trips(self) -> list[tuple[int, str]]:
        """One pass of the watcher: end finished trips, send due warnings."""
        now = self.now()
        outcomes: list[tuple[int, str]] = []
        for trip in list(self.trips.values()):
            if not trip.live:
                if now - trip.created > PENDING_SECONDS:
                    self.trips.pop(trip.chat_id, None)
                    outcomes.append((trip.chat_id, "expired"))
                continue
            if trip.live_until is not None and now >= trip.live_until:
                await self.end(trip, "🛑 Live location ended. Trip over.")
                outcomes.append((trip.chat_id, "ended"))
                continue
            if now - (trip.started or now) >= TRIP_MAX_SECONDS:
                await self.end(trip, "Trip over.")
                outcomes.append((trip.chat_id, "ended"))
                continue
            if now - (trip.last_update or now) >= STALE_SECONDS:
                await self.end(trip, "🛑 Sharing stopped. Trip over.")
                outcomes.append((trip.chat_id, "ended"))
                continue
            if trip.warned:
                continue
            try:
                warning = await trip_watch.evaluate(trip, now, self.watch_nearby, self.forecasts)
            except Exception as exc:  # one bad check must not stop the others
                logger.warning("telegram trip check_failed error_type=%s", type(exc).__name__)
                continue
            if warning is None or self.trips.get(trip.chat_id) is not trip:
                continue
            text, markup = warning_message(trip, warning)
            if await self.say(trip.chat_id, text, markup) is None:
                outcomes.append((trip.chat_id, f"{warning.kind}:failed"))
                continue
            trip.warned = True
            trip.offered = warning.alternative
            logger.info("telegram trip result=warned kind=%s", warning.kind)
            outcomes.append((trip.chat_id, f"{warning.kind}:sent"))
        return outcomes

    async def run(self) -> None:
        while True:
            try:
                if self.trips:
                    await self.check_trips()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("telegram trip loop_error error_type=%s", type(exc).__name__)
            await asyncio.sleep(trip_watch.CHECK_INTERVAL_SECONDS)

    # -- talking ------------------------------------------------------------
    async def say(self, chat_id: int, text: str, markup: Optional[dict] = None) -> Optional[dict]:
        payload: dict = {"chat_id": chat_id, "text": text, "parse_mode": "HTML", "link_preview_options": {"is_disabled": True}}
        if markup is not None:
            payload["reply_markup"] = markup
        return await self.api("sendMessage", payload)

    async def edit(self, chat_id: int, message_id: Optional[int], text: str, markup: Optional[dict]) -> Optional[dict]:
        payload: dict = {
            "chat_id": chat_id,
            "message_id": message_id,
            "text": text,
            "parse_mode": "HTML",
            "link_preview_options": {"is_disabled": True},
        }
        if markup is not None:
            payload["reply_markup"] = markup
        return await self.api("editMessageText", payload)


def _chat_of(update: dict) -> Optional[int]:
    for key in ("message", "edited_message"):
        msg = update.get(key)
        if isinstance(msg, dict) and isinstance(msg.get("chat"), dict) and "id" in msg["chat"]:
            return int(msg["chat"]["id"])
    query = update.get("callback_query")
    if isinstance(query, dict):
        chat = (query.get("message") or {}).get("chat")
        if isinstance(chat, dict) and "id" in chat:
            return int(chat["id"])
    return None


def _live_until(message: dict, incoming: Incoming, now: float) -> Optional[float]:
    period = incoming.live_period
    if not period or period >= LIVE_FOREVER:
        return None
    sent = message.get("date")
    start = float(sent) if isinstance(sent, (int, float)) else now
    return start + period


def _parse_spot(text: str) -> tuple[float, float]:
    lat_s, lon_s = text.split(",")
    lat, lon = float(lat_s), float(lon_s)
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise ValueError("bad spot")
    return lat, lon


def _parse_filter_value(value: str) -> str:
    if value not in FILTER_QUERY:
        raise ValueError("bad filter")
    return value


def _parse_list(data: str) -> tuple[Spot, str, int]:
    _, spot, flt, page, title = data.split("|", 4)
    lat, lon = _parse_spot(spot)
    return Spot(lat, lon, title or "your spot"), _parse_filter_value(flt), int(page)


def _parse_filter(data: str) -> tuple[Spot, str]:
    _, spot, flt, title = data.split("|", 3)
    lat, lon = _parse_spot(spot)
    return Spot(lat, lon, title or "your spot"), _parse_filter_value(flt)


def _parse_detail(data: str) -> tuple[str, float, float, str, int]:
    _, card_id, spot, flt, page = data.split("|")
    lat, lon = _parse_spot(spot)
    return card_id, lat, lon, _parse_filter_value(flt), int(page)


def title_from_list(text: str) -> str:
    """The place a list message is about, from its first line ('🅿️ Near Junction 8 · HDB').

    A voice note's list opens with the words heard, so that line is skipped.
    """
    if text.startswith(HEARD_MARK):
        text = text.partition("\n")[2]
    first = text.split("\n", 1)[0]
    match = re.search(r"Near (.+)$", first)
    if not match:
        return "your spot"
    return match.group(1).split(" · ")[0].strip() or "your spot"


# ---------------------------------------------------------------------------
# The replies
# ---------------------------------------------------------------------------
def list_title(spot: Spot, flt: str, page: int) -> str:
    title = f"🅿️ <b>Near {html.escape(spot.title)}"
    if flt in FILTER_LABEL:
        title += f" · {FILTER_LABEL[flt]}"
    title += "</b>"
    if page:
        title += f" · {page * PAGE_SIZE + 1} to {page * PAGE_SIZE + PAGE_SIZE}"
    return title


def list_text(spot: Spot, flt: str, page: int, shown: list[dict], forecasts: dict[str, int], arrive: float) -> str:
    head = list_title(spot, flt, page)
    if not shown:
        return f"{head}\nNo car parks within 1 km. Try another place, or send a pin."
    lines = [head, f"<i>Lots free now. Dot is for {clock(arrive)}.</i>", ""]
    for card in shown:
        lots = card.get("lots_available")
        count = str(lots) if isinstance(lots, int) else "?"
        lines.append(
            f"{dot(forecasts.get(card['id']))} <b>{count}</b>  {html.escape(card_name(card))} · "
            f"{trip_watch.format_distance(float(card.get('distance_m', 0)))}"
        )
    return "\n".join(lines)


def list_markup(spot: Spot, flt: str, page: int, shown: list[dict], total: int) -> dict:
    cards = []
    for card in shown:
        data = detail_data(str(card["id"]), spot.lat, spot.lon, flt, page)
        if data:
            cards.append(button(short_name(card_name(card)), data))
    nav: list[dict] = []
    if page > 0:
        start = (page - 1) * PAGE_SIZE
        nav.append(button(f"‹ {start + 1} to {start + PAGE_SIZE}", list_data(spot.lat, spot.lon, flt, page - 1, spot.title)))
    if (page + 1) * PAGE_SIZE < total:
        nav.append(button("More", list_data(spot.lat, spot.lon, flt, page + 1, spot.title)))
    if flt in FILTER_LABEL:
        nav.append(button(f"Filter: {FILTER_LABEL[flt]} ✕", list_data(spot.lat, spot.lon, "a", 0, spot.title)))
    elif page == 0:
        nav.append(button("Filter", filter_data(spot.lat, spot.lon, flt, spot.title)))
    return keyboard([cards, nav])


def filter_markup(spot: Spot, flt: str) -> dict:
    return keyboard(
        [
            [button(label, list_data(spot.lat, spot.lon, key, 0, spot.title)) for key, label in FILTER_LABEL.items()],
            [button("‹ Back", list_data(spot.lat, spot.lon, flt, 0, spot.title))],
        ]
    )


def freshness(age: Optional[float]) -> str:
    if age is None:
        return ""
    minutes = max(0, round(age / 60))
    when = "just now" if minutes == 0 else f"{minutes} min ago"
    return f"live, {when}" if age <= LIVE_MAX_AGE_SECONDS else f"recent, {when}"


def price_line(card: dict, arrive: float) -> str:
    """The published price. With two weekday prices, the one on arrival comes first."""
    rate = card.get("rate") or {}
    said = rate.get("summary") if rate.get("known") or rate.get("season_only") else None
    price = str(said) if said else "Price not published"
    free = card.get("free_parking_info")
    if free and str(free).upper() != "NO":
        price += ", free Sun and PH"
    applies = prices.price_at(rate, datetime.fromtimestamp(arrive, SGT))
    return f"{prices.short(applies)} at {clock(arrive)}\n{price}" if applies else price


def detail_text(card: dict, spot: Spot, forecast: Optional[int], arrive: float, age: Optional[float]) -> str:
    kind = KIND_LABEL.get(str(card.get("category")))
    where = f"{trip_watch.format_distance(float(card.get('distance_m', 0)))} from {html.escape(spot.title)}"
    lines = [f"<b>{html.escape(card_name(card))}</b>", f"<i>{kind + ' · ' if kind else ''}{where}</i>"]
    lots = card.get("lots_available")
    if isinstance(lots, int):
        fresh = freshness(age)
        lines.append(f"<b>{lots}</b> lots free" + (f", {fresh}" if fresh else ""))
    else:
        lines.append("No live count")
    if forecast is not None:
        lines.append(f"{dot(forecast)} About {forecast} by {clock(arrive)}")
    lines.append(html.escape(price_line(card, arrive)))
    return "\n".join(lines)


def warning_message(trip: ChatTrip, warning: trip_watch.Warning) -> tuple[str, Optional[dict]]:
    head = f"⚠️ <b>{html.escape(short_name(trip.carpark.title, 30))} likely full by {clock(trip.arrive)}</b>"
    alt = warning.alternative
    if warning.kind == "switch" and alt is not None:
        text = (
            f"{head}\n{html.escape(short_name(nice_name(alt.title), 30))} has {alt.lots} free, "
            f"{trip_watch.format_distance(alt.distance_m)} away."
        )
        markup = keyboard(
            [
                [button("Switch: Maps", url=maps_url(alt.lat, alt.lon)), button("Switch: Waze", url=waze_url(alt.lat, alt.lon))],
                [button("Keep going", "K")],
            ]
        )
        return text, markup
    return f"{head}\nNearby is filling up too. Allow extra time.", None


# ---------------------------------------------------------------------------
# The Bot API
# ---------------------------------------------------------------------------
_TOKEN_IN_URL = re.compile(r"/bot\d+:[^/\s\"']+")
# A download address: the token, then the path of a driver's file.
_FILE_URL = re.compile(r"/file/bot\d+:[^\s\"']+")


class _RedactToken(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        if "/bot" in message:
            message = _FILE_URL.sub("/file/bot<redacted>", message)
            record.msg = _TOKEN_IN_URL.sub("/bot<redacted>", message)
            record.args = None
        return True


for _name in ("httpx", "httpcore"):
    logging.getLogger(_name).addFilter(_RedactToken())


class TelegramApi:
    """Calls to api.telegram.org. The token is in every address, so only the
    method name and the outcome are ever logged."""

    def __init__(self, token: str, client_fn: Callable[[], object]):
        self._token = token
        self._client_fn = client_fn

    async def __call__(self, method: str, payload: dict) -> Optional[dict]:
        client = self._client_fn()
        if client is None:
            return None
        try:
            resp = await client.post(f"{API_BASE}/bot{self._token}/{method}", json=payload, timeout=15.0)  # type: ignore[attr-defined]
            body = resp.json()
        except Exception as exc:
            logger.warning("telegram api method=%s result=error error_type=%s", method, type(exc).__name__)
            return None
        if not isinstance(body, dict) or not body.get("ok"):
            # "message is not modified" is a harmless double tap.
            desc = str(body.get("description", "")) if isinstance(body, dict) else ""
            if "not modified" not in desc:
                logger.warning("telegram api method=%s result=failed status=%s", method, resp.status_code)
            return None
        result = body.get("result")
        return result if isinstance(result, dict) else {"ok": True}

    async def download(self, file_id: str, max_bytes: int) -> Optional[bytes]:
        """A file a driver sent, in memory only. None when it fails or is over ``max_bytes``."""
        info = await self("getFile", {"file_id": file_id})
        client = self._client_fn()
        path = info.get("file_path") if info else None
        if client is None or not isinstance(path, str) or not path:
            return None
        data = bytearray()
        try:
            async with client.stream("GET", f"{API_BASE}/file/bot{self._token}/{path}", timeout=15.0) as resp:  # type: ignore[attr-defined]
                if resp.status_code != 200:
                    logger.warning("telegram download result=failed status=%s", resp.status_code)
                    return None
                async for chunk in resp.aiter_bytes():
                    data += chunk
                    if len(data) > max_bytes:
                        logger.warning("telegram download result=too_big")
                        return None
        except Exception as exc:
            logger.warning("telegram download result=error error_type=%s", type(exc).__name__)
            return None
        return bytes(data)


async def register_webhook(api: Api, url: str, secret: str, attempts: int = 3, delay: float = 10.0) -> bool:
    """Tell Telegram where to post updates. Safe to repeat on every start."""
    for attempt in range(attempts):
        ok = await api(
            "setWebhook",
            {"url": url, "secret_token": secret, "allowed_updates": ALLOWED_UPDATES, "max_connections": 20},
        )
        if ok is not None:
            await api("setMyCommands", {"commands": COMMANDS})
            logger.info("telegram webhook result=registered")
            return True
        if attempt + 1 < attempts:
            await asyncio.sleep(delay)
    logger.warning("telegram webhook result=not_registered")
    return False
