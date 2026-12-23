"""The Telegram bot: reading messages, the replies, trips and the webhook."""

import asyncio
import json
import logging
import re
import sys
from datetime import datetime
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import main  # noqa: E402
import telegram_bot as tg  # noqa: E402
import trip_watch  # noqa: E402

# 17 Dec 2026, 6.20pm in Singapore.
NOW = 1_797_502_800.0
CHAT = 4242
TOKEN = "123456789:AAH-fake_token_for_tests_only_0123456789"
HOME = tg.Spot(1.3500, 103.8480, "Junction 8")


def private(**fields):
    return {"message_id": 10, "date": int(NOW), "chat": {"id": CHAT, "type": "private"}, **fields}


def card(cid, lots, distance, name=None, category="HDB", sources=("hdb",), lat=1.3505, lon=103.8485, **extra):
    return {
        "id": cid,
        "name": name,
        "address": name or f"BLK {cid} BISHAN STREET 22",
        "lat": lat,
        "lon": lon,
        "distance_m": distance,
        "lots_available": lots,
        "total_lots": 300,
        "category": category,
        "sources": list(sources),
        "rate": {"known": True, "summary": "$0.60 per 1/2 hour"},
        "free_parking_info": "SUN & PH FR 7AM-10.30PM",
        **extra,
    }


class Clock:
    def __init__(self, t=NOW):
        self.t = t

    def __call__(self):
        return self.t


class World:
    """Stand-ins for the place search, the live counts, the forecast and Telegram."""

    def __init__(self, cards=(), forecasts=None, places=None, watch=None):
        # None stands for live counts still loading.
        self.cards = list(cards) if cards is not None else None
        self.forecast_answer = forecasts or {}
        self.places = places or {}
        self.watch = watch
        self.calls: list[tuple[str, dict]] = []
        self.searches: list[str] = []
        self.clock = Clock()
        self.next_message_id = 100
        self.api_fails = False

    async def api(self, method, payload):
        self.calls.append((method, payload))
        if self.api_fails:
            return None
        self.next_message_id += 1
        return {"message_id": self.next_message_id}

    async def find_place(self, text, is_postcode):
        self.searches.append(text)
        return self.places.get(text.lower())

    async def nearby(self, lat, lon, radius, flt):
        if self.cards is None:
            return None
        if flt == "h":
            return [c for c in self.cards if c.get("category") == "HDB"]
        if flt == "m":
            return [c for c in self.cards if c.get("category") == "Mall"]
        return list(self.cards)

    async def forecasts(self, ids, arrive):
        return {i: self.forecast_answer[i] for i in ids if i in self.forecast_answer}

    async def watch_nearby(self, lat, lon, radius):
        return self.watch if self.watch is not None else list(self.cards)

    def bot(self, names=None):
        return tg.Bot(
            api=self.api,
            find_place=self.find_place,
            nearby=self.nearby,
            forecasts=self.forecasts,
            count_age=lambda c: 120.0,
            card_at=lambda cid: next(((c["lat"], c["lon"]) for c in self.cards if c["id"] == cid), None),
            names=names or tg.NameIndex([("Junction 8 car park", 1.3501, 103.8486)]),
            watch_nearby=self.watch_nearby,
            clock_fn=self.clock,
        )

    def said(self):
        return [p["text"] for m, p in self.calls if m in ("sendMessage", "editMessageText")]

    def last(self, method=None):
        return next(p for m, p in reversed(self.calls) if method is None or m == method)


async def text(bot, words, **extra):
    await bot.handle({"update_id": 1, "message": private(text=words, **extra)})


def buttons(markup):
    return [b for row in markup["inline_keyboard"] for b in row]


# ---------------------------------------------------------------------------
# Reading a message
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "fields, kind, value",
    [
        ({"text": "Junction 8"}, "place", "Junction 8"),
        ({"text": "  jnction8   carpak  pls "}, "place", "jnction8 carpak pls"),
        ({"text": "570246"}, "postcode", "570246"),
        ({"text": "S570246"}, "postcode", "570246"),
        ({"text": "Singapore 570246"}, "postcode", "570246"),
        ({"text": "57024"}, "place", "57024"),
        ({"text": "/start"}, "start", ""),
        ({"text": "/start@EhParkLehBot"}, "start", ""),
        ({"text": "/help"}, "help", ""),
        ({"text": "/end"}, "end", ""),
        ({"text": "/whatever"}, "help", ""),
        ({"voice": {"file_id": "x"}}, "voice", ""),
        ({"audio": {"file_id": "x"}}, "voice", ""),
        ({"sticker": {"file_id": "x"}}, "other", ""),
        ({"text": "   "}, "other", ""),
    ],
)
def test_parse_text_commands_and_voice(fields, kind, value):
    incoming = tg.parse_message(private(**fields))
    assert incoming.kind == kind
    assert incoming.text == value


def test_parse_a_pin_and_a_live_location():
    pin = tg.parse_message(private(location={"latitude": 1.35, "longitude": 103.85}))
    assert (pin.kind, pin.lat, pin.lon, pin.live_period) == ("pin", 1.35, 103.85, None)
    live = tg.parse_message(private(location={"latitude": 1.35, "longitude": 103.85, "live_period": 3600}))
    assert (live.kind, live.live_period) == ("live", 3600)
    assert tg.parse_message(private(location={"latitude": "x"})).kind == "other"


def test_long_text_is_cut_short():
    assert len(tg.parse_message(private(text="a" * 500)).text) == tg.MAX_TEXT_CHARS


@pytest.mark.parametrize(
    "words, place",
    [
        ("jnction8 carpak pls", "jnction8"),
        ("any carpark near bishan?", "bishan"),
        ("Junction 8 car park", "Junction 8"),
        ("parking at tampines mall leh", "tampines mall"),
        ("nex", "nex"),
    ],
)
def test_strip_filler_keeps_only_the_place(words, place):
    assert tg.strip_filler(words) == place


def test_names_read_like_the_website():
    assert tg.nice_name("BLK 514 BISHAN STREET 13") == "Blk 514 Bishan St 13"
    assert tg.nice_name("Junction 8 car park") == "Junction 8"
    assert tg.nice_name("NEX Carpark") == "NEX"
    assert tg.short_name("Blk 514 Bishan St 13") == "Blk 514"
    assert tg.short_name("Thomson Plaza Shopping Centre") == "Thomson Plaza…"


@pytest.fixture(scope="module")
def real_names():
    records = main.load_carpark_records()
    return tg.NameIndex([(str(r.get("name") or r.get("address") or ""), r["lat"], r["lon"]) for r in records])


def test_the_best_guess_finds_a_misspelt_mall_in_the_real_dataset(real_names):
    guess = real_names.guess("jnction8")
    assert guess.best is not None and guess.best.title == "Junction 8"
    assert real_names.guess("qwzxv kplm").best is None
    assert real_names.guess("ab").best is None


def test_two_close_names_far_apart_become_a_question():
    names = tg.NameIndex([("Bedok Mall", 1.3249, 103.9294), ("Bedok Mail", 1.4400, 103.8000)])
    guess = names.guess("bedok mal")
    assert guess.best is None
    assert sorted(c.title for c in guess.choices) == ["Bedok Mail", "Bedok Mall"]


# ---------------------------------------------------------------------------
# The replies
# ---------------------------------------------------------------------------
def test_dots_follow_the_trip_mode_thresholds():
    assert [tg.dot(v) for v in (None, 64, 20, 19, 6, 5, 0)] == ["⚪", "🟢", "🟢", "🟡", "🟡", "🔴", "🔴"]


def test_best_bet_puts_room_first_then_no_count_then_full():
    cards = [card("A", 0, 50), card("B", None, 80), card("C", 12, 300), card("D", 40, 120)]
    assert [c["id"] for c in tg.best_bet(cards)] == ["D", "C", "B", "A"]


def test_clock_and_default_arrival_are_singapore_time():
    assert tg.clock(NOW) == "6.20pm"
    assert tg.default_arrival(NOW) == NOW + 15 * 60
    assert tg.clock(tg.default_arrival(NOW + 60)) == "6.40pm"


def test_list_text_is_one_line_per_car_park():
    shown = [card("BE1", 86, 250), card("BE2", None, 400, name="Junction 8 car park", category="Mall")]
    text = tg.list_text(HOME, "a", 0, shown, {"BE1": 14}, NOW + 900)
    assert text.splitlines() == [
        "🅿️ <b>Near Junction 8</b>",
        "<i>Lots free now. Dot is for 6.35pm.</i>",
        "",
        "🟡 <b>86</b>  Blk BE1 Bishan St 22 · 250 m",
        "⚪ <b>?</b>  Junction 8 · 400 m",
    ]


def test_list_text_escapes_what_the_driver_typed():
    text = tg.list_text(tg.Spot(1.35, 103.85, "<b>x</b> & co"), "a", 0, [], {}, NOW)
    assert "&lt;b&gt;x&lt;/b&gt; &amp; co" in text and "No car parks within 1 km" in text


def test_list_buttons_names_then_more_and_filter():
    shown = [card(f"C{i}", 30, 100 * i) for i in range(1, 4)]
    markup = tg.list_markup(HOME, "a", 0, shown, total=7)
    rows = markup["inline_keyboard"]
    assert [b["text"] for b in rows[0]] == ["Blk C1", "Blk C2", "Blk C3"]
    assert [b["text"] for b in rows[1]] == ["More", "Filter"]
    for b in buttons(markup):
        assert len(b["callback_data"].encode()) <= 64


def test_second_page_goes_back_and_more_stops_at_the_end():
    shown = [card(f"C{i}", 30, 100 * i) for i in range(4, 7)]
    rows = tg.list_markup(HOME, "a", 1, shown, total=6)["inline_keyboard"]
    assert [b["text"] for b in rows[1]] == ["‹ 1 to 3"]
    assert tg.list_title(HOME, "a", 1).endswith("· 4 to 6")


def test_a_filter_shows_on_its_button_and_clears_with_a_tap():
    rows = tg.list_markup(HOME, "h", 0, [card("C1", 30, 100)], total=1)["inline_keyboard"]
    clear = rows[1][0]
    assert clear["text"] == "Filter: HDB ✕"
    spot, flt, page = tg._parse_list(clear["callback_data"])
    assert (flt, page, spot.title) == ("a", 0, "Junction 8")
    choices = tg.filter_markup(HOME, "a")["inline_keyboard"]
    assert [b["text"] for b in choices[0]] == ["HDB", "Malls", "Free Sun"]
    assert choices[1][0]["text"] == "‹ Back"


def test_callback_data_cuts_a_long_place_name_to_fit():
    data = tg.list_data(1.35, 103.85, "a", 0, "Ang Mo Kio Avenue 3 Hub " * 5)
    assert len(data.encode()) <= 64
    spot, _, _ = tg._parse_list(data)
    assert spot.title.startswith("Ang Mo Kio")


def test_detail_text_has_count_age_forecast_and_price():
    text = tg.detail_text(card("BE1", 86, 250), HOME, 14, NOW + 1200, 120.0)
    assert text.splitlines() == [
        "<b>Blk BE1 Bishan St 22</b>",
        "<i>HDB · 250 m from Junction 8</i>",
        "<b>86</b> lots free, live, 2 min ago",
        "🟡 About 14 by 6.40pm",
        "$0.60 per 1/2 hour, free Sun and PH",
    ]


def test_detail_text_says_recent_and_no_price_honestly():
    mall = card("M1", None, 90, name="Junction 8 car park", category="Mall", rate={"known": False}, free_parking_info=None)
    text = tg.detail_text(mall, HOME, None, NOW, None)
    assert "No live count" in text and "Price not published" in text and "About" not in text
    assert tg.freshness(400.0) == "recent, 7 min ago"


def test_price_line_says_season_parking_only():
    rate = {"known": False, "season_only": True, "summary": "Season parking only"}
    assert tg.price_line(card("PP3", 12, 90, rate=rate, free_parking_info="NO"), NOW) == "Season parking only"


def test_price_line_leads_with_the_price_on_arrival():
    rate = main.resolve_rate(
        {"rates": {
            "weekday_1": {"raw": "12am-5.59pm - $1.07 for 1st hr; $0.32 for sub. 15 mins", "first_hour": 1.07},
            "weekday_2": {"raw": "6pm-11.59pm: $2.14 per entry"},
        }}
    ).model_dump()
    mall = card("M1", 12, 90, rate=rate, free_parking_info=None)
    both = "12am-5.59pm: $1.07 first hour, then $0.32 per 15 min; 6pm-11.59pm: $2.14 per entry (weekday)"

    def at(day, hour):
        return tg.price_line(mall, datetime(2026, 12, day, hour, 40, tzinfo=tg.SGT).timestamp())

    assert at(23, 17) == f"$1.07 first hr at 5.40pm\n{both}"
    assert at(23, 18) == f"$2.14 per entry at 6.40pm\n{both}"
    assert at(26, 18) == both  # Saturday: neither weekday price is claimed


# ---------------------------------------------------------------------------
# Conversations
# ---------------------------------------------------------------------------
async def test_start_help_voice_and_anything_else():
    world = World()
    bot = world.bot()
    await text(bot, "/start")
    await bot.handle({"message": private(voice={"file_id": "v"})})
    await bot.handle({"message": private(sticker={"file_id": "s"})})
    assert world.said() == [tg.TEXT_START, tg.TEXT_VOICE, tg.TEXT_OTHER]


async def test_a_place_gets_the_top_three_best_bet_first():
    cards = [card("A", 0, 50), card("B", 30, 300), card("C", 12, 200), card("D", None, 90), card("E", 4, 600)]
    world = World(cards=cards, forecasts={"B": 25, "C": 3}, places={"junction 8": HOME})
    await text(world.bot(), "Junction 8")
    sent = world.last("sendMessage")
    lines = sent["text"].splitlines()
    assert lines[0] == "🅿️ <b>Near Junction 8</b>"
    assert [line.split("  ")[1].split(" ·")[0] for line in lines[3:]] == [
        "Blk C Bishan St 22",
        "Blk B Bishan St 22",
        "Blk E Bishan St 22",
    ]
    assert lines[3].startswith("🔴 <b>12</b>") and lines[4].startswith("🟢 <b>30</b>")
    assert [b["text"] for b in sent["reply_markup"]["inline_keyboard"][1]] == ["More", "Filter"]
    assert sent["parse_mode"] == "HTML"


async def test_a_misspelt_place_lands_on_the_best_guess_without_saying_so():
    world = World(cards=[card("J8", 40, 20, name="Junction 8 car park", category="Mall")])
    await text(world.bot(), "jnction8 carpak pls")
    # The search runs as typed, then with the chat words dropped, then the guess.
    assert world.searches == ["jnction8 carpak pls", "jnction8"]
    sent = world.last("sendMessage")["text"]
    assert sent.startswith("🅿️ <b>Near Junction 8</b>")
    assert "guess" not in sent.lower()


async def test_gibberish_and_an_unknown_postcode_get_the_hint():
    world = World()
    bot = world.bot()
    await text(bot, "qwzxv kplm")
    await text(bot, "999999")
    assert world.said() == [tg.TEXT_NOT_FOUND, tg.TEXT_NOT_FOUND]
    # A postcode is never guessed at.
    assert world.searches == ["qwzxv kplm", "999999"]


async def test_two_close_guesses_ask_which_one():
    names = tg.NameIndex([("Bedok Mall", 1.3249, 103.9294), ("Bedok Mail", 1.4400, 103.8000)])
    world = World()
    await text(world.bot(names), "bedok mal")
    sent = world.last("sendMessage")
    assert sent["text"] == "Did you mean:"
    assert sorted(b["text"] for b in buttons(sent["reply_markup"])) == ["Bedok Mail", "Bedok Mall"]


async def test_a_pin_searches_right_there_and_a_foreign_pin_is_refused():
    world = World(cards=[card("A", 30, 40)])
    bot = world.bot()
    await bot.handle({"message": private(location={"latitude": 1.35, "longitude": 103.85})})
    assert world.last("sendMessage")["text"].startswith("🅿️ <b>Near your pin</b>")
    await bot.handle({"message": private(location={"latitude": 51.5, "longitude": -0.12})})
    assert world.last("sendMessage")["text"] == tg.TEXT_ABROAD
    assert world.searches == []


async def test_search_down_and_counts_loading_say_so():
    world = World(cards=None, places={"bishan": HOME})
    bot = world.bot()
    await text(bot, "bishan")
    assert world.said()[-1] == tg.TEXT_COUNTS_DOWN

    async def down(text, is_postcode):
        raise tg.PlaceSearchDown()

    bot.find_place = down
    await text(bot, "bishan")
    assert world.said()[-1] == tg.TEXT_SEARCH_DOWN
    # A car park's own name still works while the search is down.
    world.cards = [card("J8", 40, 20, name="Junction 8 car park", category="Mall")]
    await text(bot, "jnction 8")
    assert world.said()[-1].startswith("🅿️ <b>Near Junction 8</b>")


async def test_a_chat_is_limited_to_thirty_searches_a_minute():
    world = World(cards=[card("A", 30, 40)], places={"bishan": HOME})
    bot = world.bot()
    for _ in range(tg.RATE_LIMIT + 5):
        await text(bot, "bishan")
    assert len(world.searches) == tg.RATE_LIMIT
    world.clock.t += tg.RATE_WINDOW_SECONDS
    await text(bot, "bishan")
    assert len(world.searches) == tg.RATE_LIMIT + 1


async def test_groups_are_ignored():
    world = World(places={"bishan": HOME})
    await world.bot().handle({"message": {**private(text="bishan"), "chat": {"id": -5, "type": "group"}}})
    assert world.calls == []


# ---------------------------------------------------------------------------
# Buttons edit the same message
# ---------------------------------------------------------------------------
def tap(data, text="🅿️ Near Junction 8\nLots free now."):
    return {
        "callback_query": {
            "id": "q1",
            "data": data,
            "message": {"message_id": 55, "text": text, "chat": {"id": CHAT, "type": "private"}},
        }
    }


async def test_tapping_a_car_park_shows_its_details_in_place():
    world = World(cards=[card("BE1", 86, 250)], forecasts={"BE1": 14})
    bot = world.bot()
    await bot.handle(tap(tg.detail_data("BE1", HOME.lat, HOME.lon, "a", 0)))
    assert world.calls[0] == ("answerCallbackQuery", {"callback_query_id": "q1"})
    method, edit = world.calls[-1]
    assert method == "editMessageText" and edit["message_id"] == 55
    assert edit["text"].startswith("<b>Blk BE1 Bishan St 22</b>\n<i>HDB · 250 m from Junction 8</i>")
    labels = [b["text"] for b in buttons(edit["reply_markup"])]
    assert labels == ["Google Maps", "Waze", "🚗 Warn me on the way", "‹ Back to list"]
    urls = [b.get("url") for b in buttons(edit["reply_markup"])][:2]
    assert urls == [
        "https://www.google.com/maps/dir/?api=1&destination=1.350500,103.848500",
        "https://www.waze.com/ul?ll=1.350500,103.848500&navigate=yes",
    ]


async def test_more_and_filter_edit_the_list():
    cards = [card(f"C{i}", 30, 100 * i, category="HDB" if i % 2 else "Mall") for i in range(1, 8)]
    world = World(cards=cards)
    bot = world.bot()
    await bot.handle(tap(tg.list_data(HOME.lat, HOME.lon, "a", 1, "Junction 8")))
    edit = world.last("editMessageText")
    assert "· 4 to 6" in edit["text"].splitlines()[0]
    await bot.handle(tap(tg.filter_data(HOME.lat, HOME.lon, "a", "Junction 8")))
    assert world.calls[-1][0] == "editMessageReplyMarkup"
    await bot.handle(tap(tg.list_data(HOME.lat, HOME.lon, "h", 0, "Junction 8")))
    edit = world.last("editMessageText")
    assert edit["text"].splitlines()[0] == "🅿️ <b>Near Junction 8 · HDB</b>"
    assert "Mall" not in edit["text"]


async def test_a_forged_button_is_dropped():
    world = World(cards=[card("A", 30, 40)])
    await world.bot().handle(tap("L|999,999|a|0|x"))
    await world.bot().handle(tap("L|1.3,103.8|zz|0|x"))
    assert [m for m, _ in world.calls] == ["answerCallbackQuery", "answerCallbackQuery"]


# ---------------------------------------------------------------------------
# Trips: one warning, then quiet, and the trip ends when sharing does
# ---------------------------------------------------------------------------
TARGET = card("BE1", 8, 0, lat=1.3600, lon=103.8500)
ALT = card("BE2", 64, 180, lat=1.3610, lon=103.8510)


def live(lat, lon, period=3600, edited=False, message_id=77):
    location = {"latitude": lat, "longitude": lon}
    if period:
        location["live_period"] = period
    key = "edited_message" if edited else "message"
    return {key: {**private(location=location), "message_id": message_id}}


async def start_trip(world, forecasts=None):
    world.forecast_answer = forecasts if forecasts is not None else {"BE1": 2, "BE2": 40}
    bot = world.bot()
    await bot.handle(tap("W|BE1"))
    # About 4 km away: arrival in about 11 minutes.
    await bot.handle(live(1.3960, 103.8500))
    return bot


async def test_warn_me_asks_for_live_location_then_watches():
    world = World(cards=[TARGET, ALT])
    bot = await start_trip(world, forecasts={"BE1": 14})
    prompt, watching = world.said()
    assert prompt.splitlines()[1:] == [
        "Share your live location and I'll warn you if it fills up.",
        "<i>📎 › Location › Share My Live Location</i>",
    ]
    assert watching.startswith("👀 Watching. About ") and "🟡 about 14 lots" in watching
    trip = bot.trips[CHAT]
    assert trip.live and 10 * 60 < trip.arrive - NOW < 12 * 60


async def test_one_warning_per_trip_then_quiet():
    world = World(cards=[TARGET, ALT])
    bot = await start_trip(world)
    assert await bot.check_trips() == [(CHAT, "switch:sent")]
    warning = world.last("sendMessage")
    assert warning["text"].startswith("⚠️ <b>Blk BE1 likely full by ")
    assert "Blk BE2 has 64 free, 180 m away." in warning["text"]
    assert [b["text"] for b in buttons(warning["reply_markup"])] == ["Switch: Maps", "Switch: Waze", "Keep going"]
    # Still filling up a minute later, and closer: no second message.
    world.clock.t += 60
    await bot.handle(live(1.3800, 103.8500, edited=True))
    assert await bot.check_trips() == []
    assert len([m for m, _ in world.calls if m == "sendMessage"]) == 3


async def test_a_heads_up_when_nothing_nearby_is_better():
    world = World(cards=[TARGET, card("BE2", 3, 180)])
    bot = await start_trip(world, forecasts={"BE1": 2, "BE2": 1})
    assert await bot.check_trips() == [(CHAT, "crowded:sent")]
    assert world.last("sendMessage")["text"].endswith("Nearby is filling up too. Allow extra time.")


async def test_no_forecast_or_far_away_stays_quiet():
    world = World(cards=[TARGET, ALT])
    bot = await start_trip(world, forecasts={})
    assert "no forecast" in world.said()[-1]
    assert await bot.check_trips() == []
    world.forecast_answer = {"BE1": 2, "BE2": 40}
    # 60 km of straight line is more than 100 minutes away.
    await bot.handle(live(1.3600, 104.40, edited=True))
    assert await bot.check_trips() == []


async def test_a_failed_send_tries_again_next_minute():
    world = World(cards=[TARGET, ALT])
    bot = await start_trip(world)
    world.api_fails = True
    assert await bot.check_trips() == [(CHAT, "switch:failed")]
    world.api_fails = False
    assert await bot.check_trips() == [(CHAT, "switch:sent")]


async def test_the_trip_ends_when_sharing_stops_and_later_updates_are_ignored():
    world = World(cards=[TARGET, ALT])
    bot = await start_trip(world)
    # Telegram's last edit of a stopped live location has no live_period.
    await bot.handle(live(1.3900, 103.8500, period=None, edited=True))
    assert world.said()[-1] == "🛑 Sharing stopped. Trip over."
    assert bot.trips == {}
    before = len(world.calls)
    await bot.handle(live(1.3890, 103.8500, edited=True))
    assert await bot.check_trips() == []
    assert len(world.calls) == before


async def test_the_trip_ends_when_the_shared_time_runs_out():
    world = World(cards=[TARGET, ALT])
    bot = await start_trip(world, forecasts={})
    world.clock.t += 3600
    assert await bot.check_trips() == [(CHAT, "ended")]
    assert world.said()[-1] == "🛑 Live location ended. Trip over."


async def test_silence_for_fifteen_minutes_ends_the_trip():
    world = World(cards=[TARGET, ALT])
    bot = await start_trip(world, forecasts={})
    bot.trips[CHAT].live_until = None
    world.clock.t += tg.STALE_SECONDS
    assert await bot.check_trips() == [(CHAT, "ended")]


async def test_arriving_ends_the_trip_and_so_does_slash_end():
    world = World(cards=[TARGET, ALT])
    bot = await start_trip(world, forecasts={})
    await bot.handle(live(1.3601, 103.8501, edited=True))
    assert world.said()[-1] == "✅ You're there. Trip over."
    assert bot.trips == {}
    bot = await start_trip(world, forecasts={})
    await text(bot, "/end")
    assert world.said()[-1] == "Trip over." and bot.trips == {}


async def test_arriving_at_the_offered_car_park_ends_the_trip_too():
    world = World(cards=[TARGET, ALT])
    bot = await start_trip(world)
    await bot.check_trips()
    await bot.handle(live(1.3610, 103.8510, edited=True))
    assert world.said()[-1] == "✅ You're there. Trip over."


async def test_live_location_without_warn_me_asks_to_pick_first():
    world = World(cards=[TARGET])
    bot = world.bot()
    await bot.handle(live(1.39, 103.85))
    assert world.said() == [tg.TEXT_PICK_FIRST]
    await bot.handle(live(1.38, 103.85, edited=True))
    assert world.said() == [tg.TEXT_PICK_FIRST]


async def test_after_a_restart_the_driver_is_told_once():
    world = World(cards=[TARGET])
    bot = world.bot()
    await bot.handle(live(1.39, 103.85, edited=True))
    await bot.handle(live(1.38, 103.85, edited=True))
    assert world.said() == [tg.TEXT_LOST]


async def test_cancel_before_sharing_and_an_unused_ask_expires():
    world = World(cards=[TARGET])
    bot = world.bot()
    await bot.handle(tap("W|BE1"))
    await bot.handle(tap("X"))
    assert bot.trips == {} and world.said()[-1] == "Trip cancelled."
    await bot.handle(tap("W|BE1"))
    world.clock.t += tg.PENDING_SECONDS + 1
    assert await bot.check_trips() == [(CHAT, "expired")]


async def test_the_warning_reuses_the_trip_mode_rule(monkeypatch):
    seen = []

    async def spy(trip, now, nearby, forecasts):
        seen.append((trip.carpark.id, round(trip.arrive - now)))
        return None

    monkeypatch.setattr(trip_watch, "evaluate", spy)
    world = World(cards=[TARGET, ALT])
    bot = await start_trip(world)
    await bot.check_trips()
    assert seen and seen[0][0] == "BE1" and 600 < seen[0][1] < 720


# ---------------------------------------------------------------------------
# The webhook
# ---------------------------------------------------------------------------
def webhook_request(body, secret=None):
    from fastapi import Request

    raw = json.dumps(body).encode() if not isinstance(body, bytes) else body
    headers = [(b"content-type", b"application/json")]
    if secret is not None:
        headers.append((tg.SECRET_HEADER.lower().encode(), secret.encode()))

    async def receive():
        return {"type": "http.request", "body": raw, "more_body": False}

    return Request({"type": "http", "method": "POST", "headers": headers, "path": tg.WEBHOOK_PATH}, receive)


class SpyBot:
    def __init__(self):
        self.updates = []

    def dispatch(self, update):
        self.updates.append(update)


def test_the_secret_is_made_from_the_token_in_telegrams_alphabet():
    secret = tg.webhook_secret(TOKEN)
    assert re.fullmatch(r"[A-Za-z0-9_-]{1,256}", secret)
    assert secret == tg.webhook_secret(TOKEN) != tg.webhook_secret(TOKEN + "x")
    assert TOKEN.split(":")[1] not in secret
    assert tg.secret_ok(secret, secret) and not tg.secret_ok(None, secret) and not tg.secret_ok("", secret)


async def test_webhook_refuses_a_missing_or_wrong_secret(monkeypatch):
    from fastapi import HTTPException

    spy = SpyBot()
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", TOKEN)
    monkeypatch.setattr(main, "_telegram_bot", spy)
    for secret in (None, "", "wrong", tg.webhook_secret(TOKEN)[:-1]):
        with pytest.raises(HTTPException) as exc:
            await main.telegram_webhook(webhook_request({"update_id": 1}, secret))
        assert exc.value.status_code == 403
    assert spy.updates == []


async def test_webhook_takes_an_update_with_the_right_secret(monkeypatch):
    spy = SpyBot()
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", TOKEN)
    monkeypatch.setattr(main, "_telegram_bot", spy)
    answer = await main.telegram_webhook(webhook_request({"update_id": 7}, tg.webhook_secret(TOKEN)))
    assert answer.status_code == 200 and spy.updates == [{"update_id": 7}]
    # A body that is not JSON is dropped, not retried.
    answer = await main.telegram_webhook(webhook_request(b"{nope", tg.webhook_secret(TOKEN)))
    assert answer.status_code == 200 and spy.updates == [{"update_id": 7}]


async def test_webhook_is_off_without_a_token(monkeypatch):
    from fastapi import HTTPException

    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.setattr(main, "_telegram_bot", SpyBot())
    with pytest.raises(HTTPException) as exc:
        await main.telegram_webhook(webhook_request({}, tg.webhook_secret(TOKEN)))
    assert exc.value.status_code == 404


async def test_a_malformed_token_keeps_the_bot_off_and_out_of_the_log(monkeypatch, caplog):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "not a token")
    with caplog.at_level(logging.INFO):
        assert main.start_telegram_bot() == (None, [])
    assert "not a token" not in caplog.text and "token_format" in caplog.text
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN")
    assert main.start_telegram_bot() == (None, [])


async def test_start_registers_the_webhook_on_renders_address(monkeypatch):
    calls = []

    async def fake_register(api, url, secret, **kwargs):
        calls.append((url, secret))
        return True

    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", TOKEN)
    monkeypatch.setenv("RENDER_EXTERNAL_URL", "https://ehparkleh-backend.onrender.com/")
    monkeypatch.setattr(tg, "register_webhook", fake_register)
    monkeypatch.setattr(main, "_carpark_cache", [{"id": "BE1", "name": "BLK 1", "lat": 1.36, "lon": 103.85}])
    bot, tasks = main.start_telegram_bot()
    try:
        await asyncio.sleep(0)
        assert isinstance(bot, tg.Bot) and len(tasks) == 2
        assert calls == [("https://ehparkleh-backend.onrender.com/api/telegram/webhook", tg.webhook_secret(TOKEN))]
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def test_register_webhook_sends_the_secret_and_the_commands():
    calls = []

    async def api(method, payload):
        calls.append((method, payload))
        return {"ok": True}

    assert await tg.register_webhook(api, "https://x.example/api/telegram/webhook", "s3cret") is True
    method, payload = calls[0]
    assert method == "setWebhook"
    assert payload["secret_token"] == "s3cret" and payload["url"].endswith(tg.WEBHOOK_PATH)
    assert payload["allowed_updates"] == ["message", "edited_message", "callback_query"]
    assert calls[1][0] == "setMyCommands"


class FakeResponse:
    def __init__(self, status, body):
        self.status_code = status
        self._body = body

    def json(self):
        return self._body


class FakeClient:
    def __init__(self, response):
        self.response = response
        self.urls = []

    async def post(self, url, json, timeout):
        self.urls.append(url)
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


async def test_the_api_client_never_logs_the_token(caplog):
    client = FakeClient(FakeResponse(401, {"ok": False, "description": "Unauthorized"}))
    api = tg.TelegramApi(TOKEN, lambda: client)
    with caplog.at_level(logging.INFO):
        assert await api("sendMessage", {"chat_id": 1, "text": "hi"}) is None
        client.response = RuntimeError(f"boom https://api.telegram.org/bot{TOKEN}/sendMessage")
        assert await api("sendMessage", {"chat_id": 1, "text": "hi"}) is None
    assert client.urls[0] == f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    assert TOKEN not in caplog.text and TOKEN.split(":")[1] not in caplog.text
    assert "method=sendMessage result=failed" in caplog.text
    client.response = FakeResponse(200, {"ok": True, "result": {"message_id": 9}})
    assert await api("sendMessage", {}) == {"message_id": 9}


async def test_the_logs_carry_counts_not_places(caplog):
    world = World(cards=[card("A", 30, 40)], places={"secret street 9": HOME})
    with caplog.at_level(logging.INFO, logger="ehparkleh.telegram"):
        await text(world.bot(), "secret street 9")
    assert "secret" not in caplog.text.lower() and str(CHAT) not in caplog.text
    assert "kind=place" in caplog.text


# ---------------------------------------------------------------------------
# main.py's search for the bot
# ---------------------------------------------------------------------------
ONEMAP_J8 = {
    "found": 2,
    "results": [
        {
            "SEARCHVAL": "JUNCTION 8 SHOPPING CENTRE",
            "BLK_NO": "9",
            "ROAD_NAME": "BISHAN PLACE",
            "BUILDING": "JUNCTION 8 SHOPPING CENTRE",
            "ADDRESS": "9 BISHAN PLACE JUNCTION 8 SHOPPING CENTRE SINGAPORE 579837",
            "LATITUDE": "1.35025",
            "LONGITUDE": "103.84893",
        },
        {
            "SEARCHVAL": "570246",
            "BLK_NO": "246",
            "ROAD_NAME": "BISHAN STREET 22",
            "BUILDING": "NIL",
            "ADDRESS": "246 BISHAN STREET 22 SINGAPORE 570246",
            "LATITUDE": "1.35900",
            "LONGITUDE": "103.84600",
        },
    ],
}


async def test_find_place_uses_onemap_and_names_the_building(monkeypatch):
    async def fake_search(client, q):
        body = dict(ONEMAP_J8)
        if q == "570246":
            body = {"found": 1, "results": [ONEMAP_J8["results"][1]]}
        if q == "nothing":
            body = {"found": 0, "results": []}
        return FakeResponse(200, body) if not isinstance(body, Exception) else body

    FakeResponse.raise_for_status = lambda self: None
    monkeypatch.setattr(main, "onemap_search", fake_search)
    monkeypatch.setattr(main, "_upstream_client", object())
    spot = await main._telegram_find_place("junction 8", False)
    assert (spot.title, spot.lat) == ("Junction 8 Shopping Centre", 1.35025)
    spot = await main._telegram_find_place("570246", True)
    assert spot.title == "Blk 246 Bishan St 22"
    assert await main._telegram_find_place("nothing", False) is None


async def test_find_place_reports_onemap_down(monkeypatch):
    async def down(client, q):
        raise main.OneMapUnavailable("no token")

    monkeypatch.setattr(main, "onemap_search", down)
    monkeypatch.setattr(main, "_upstream_client", object())
    with pytest.raises(tg.PlaceSearchDown):
        await main._telegram_find_place("junction 8", False)


async def test_nearby_passes_the_filter_and_says_when_data_is_loading(monkeypatch):
    seen = []

    async def fake_get_carparks(response, **kwargs):
        seen.append(kwargs)
        return [{"id": "BE1"}]

    monkeypatch.setattr(main, "get_carparks", fake_get_carparks)
    assert await main._telegram_nearby(1.35, 103.85, 1000, "h") == [{"id": "BE1"}]
    await main._telegram_nearby(1.35, 103.85, 1000, "s")
    assert seen[0]["category"] == "HDB" and seen[1]["free_sun_ph"] is True and seen[1]["category"] is None

    async def cold(response, **kwargs):
        raise main.HTTPException(status_code=503, detail="loading")

    monkeypatch.setattr(main, "get_carparks", cold)
    assert await main._telegram_nearby(1.35, 103.85, 1000, "a") is None


def test_count_age_reads_the_feed_behind_the_card(monkeypatch):
    now = main.time.monotonic()
    monkeypatch.setattr(main, "_avail_cache", {"data": {}, "fetched_at": now - 90})
    monkeypatch.setattr(main, "_datamall_cache", {"data": None, "fetched_at": 0.0})
    assert 89 <= main._telegram_count_age({"sources": ["hdb", "osm"]}) <= 95
    assert main._telegram_count_age({"sources": ["datamall"]}) is None


async def test_the_token_never_reaches_the_logs(caplog):
    import httpx

    def handler(request):
        return httpx.Response(200, json={"ok": True, "result": {}})

    secret = TOKEN.split(":")[1]
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        api = tg.TelegramApi(TOKEN, lambda: client)
        with caplog.at_level(logging.INFO):
            await api("sendMessage", {"chat_id": CHAT, "text": "hi"})
    assert any("sendMessage" in r.getMessage() for r in caplog.records)
    logged = "\n".join(r.getMessage() for r in caplog.records)
    assert TOKEN not in logged and secret not in logged
    assert "/bot<redacted>/sendMessage" in logged
