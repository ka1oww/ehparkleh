"""Google Maps links to the Telegram bot: reading them, following them safely, the logs."""

import asyncio
import json
import logging
import sys
import time
from pathlib import Path

import httpx
import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import main  # noqa: E402
import maps_links  # noqa: E402
import telegram_bot as tg  # noqa: E402
from tests.test_telegram_bot import CHAT, HOME, TOKEN, World, card, private, text  # noqa: E402

REAL = json.loads((Path(__file__).parent / "fixtures" / "google_maps_redirects.json").read_text())
SHORT = "https://maps.app.goo.gl/5kXBsWLDbmMsxt6R8"


class Links:
    """Stands in for the short links: where each one goes, and what was asked."""

    def __init__(self, goes=None):
        self.goes = goes
        self.asked = []

    async def __call__(self, link):
        self.asked.append(link)
        return self.goes

    def bot(self, world):
        bot = world.bot()
        bot.follow_link = self
        return bot


def follower(handler):
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return maps_links.Follower(lambda: client)


# ---------------------------------------------------------------------------
# Finding a link
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "message, link",
    [
        (SHORT, SHORT),
        (f"Junction 8\n9 Bishan Pl, Singapore 579837\n\n{SHORT}?g_st=it", f"{SHORT}?g_st=it"),
        (f"meet here ({SHORT}).", SHORT),
        ("maps.app.goo.gl/5kXBsWLDbmMsxt6R8", SHORT),
        ("http://maps.app.goo.gl/5kXBsWLDbmMsxt6R8", SHORT),
        (f"https://example.com/a {SHORT}", SHORT),
        ("https://www.google.com/maps?q=1.35,103.84", "https://www.google.com/maps?q=1.35,103.84"),
        ("https://google.com.sg/maps/place/Junction+8", "https://google.com.sg/maps/place/Junction+8"),
        ("https://maps.google.com?q=1.35,103.84", "https://maps.google.com?q=1.35,103.84"),
    ],
)
def test_find_link(message, link):
    assert maps_links.find_link(message) == link


@pytest.mark.parametrize(
    "message",
    [
        "Junction 8",
        "https://www.google.com/search?q=maps",
        "https://www.google.com/mapsy/place/x",
        "https://maps.app.goo.gl.evil.com/abc",
        "https://evil.com/https://maps.app.goo.gl/abc",
        "https://evilmaps.app.goo.gl/abc",
        "https://maps.app.goo.gl/?link=https://evil.com",
        "https://maps.app.goo.gl/a/b",
        "https://maps.app.goo.gl:8443/abc",
        "https://goo.gl/abc",
        "https://127.0.0.1/maps",
        "https://waze.com/ul?ll=1.35,103.84",
        "https://maps.apple.com/?ll=1.35,103.84",
    ],
)
def test_other_links_are_not_maps_links(message):
    assert maps_links.find_link(message) is None


def test_a_hostile_message_is_read_quickly():
    started = time.perf_counter()
    for part in ("a.", "a", "a-", "https://", "maps.app.goo.gl"):
        maps_links.find_link((part * 4096)[:4096])
    assert time.perf_counter() - started < 1.0


# ---------------------------------------------------------------------------
# Reading a full link
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "link, coords, name, postcode, searches",
    [
        # The app shares a name and address only.
        (REAL["iphone"], None, "Molly Malone's Irish Pub", "049411", ["Molly Malone's Irish Pub", "56 Circular Rd"]),
        (REAL["iphone_unit"], None, "Casa Yun", "408733", ["Casa Yun", "73 Ubi Rd 1"]),
        # The Android app's form (android_abroad), with a Singapore address.
        (
            "https://www.google.com/maps/place/Junction+8,+9+Bishan+Pl,+Singapore+579837/data=!4m2!3m1!1s0x31da:0x1?entry=gps",
            None,
            "Junction 8",
            "579837",
            ["Junction 8", "9 Bishan Pl"],
        ),
        (REAL["iphone_pin"], (41.1581545, 1.1058577), "", "", []),
        # The place's own point, not the middle of the map 26 km away.
        (REAL["web"], (1.3087217, 103.9118061), "Prince of Hokkien Mee", "", ["Prince of Hokkien Mee"]),
        # The place, not the postcode around it.
        (REAL["web_two_points"], (1.3021634, 103.7899688), "Jimmy Monkey", "", ["Jimmy Monkey"]),
        (REAL["web_pin"], (1.2947911, 103.7740084), "", "", []),
        # A place without its own point: the map's middle is not it.
        ("https://www.google.com/maps/place/Junction+8/@1.39,103.67,17z", None, "Junction 8", "", ["Junction 8"]),
        ("https://www.google.com/maps/search/?api=1&query=Junction+8", None, "Junction 8", "", ["Junction 8"]),
        ("https://www.google.com/maps/search/1.35,+103.84", (1.35, 103.84), "", "", []),
        ("https://maps.google.com/?q=loc:1.35,103.84", (1.35, 103.84), "", "", []),
        ("https://www.google.com/maps/place/99+Old+Trees+Durian/", None, "99 Old Trees Durian", "", ["99 Old Trees Durian"]),
        ("https://maps.google.com/?q=Singapore+579837", None, "", "579837", []),
        ("https://maps.google.com/?q=140+Hill+St,+Singapur+179369", None, "140 Hill St", "179369", ["140 Hill St"]),
        # Only a map: its middle, when close in.
        ("https://www.google.com/maps/@1.35,103.84,17z", (1.35, 103.84), "", "", []),
        ("https://www.google.com/maps/@1.35,103.84,3a,75y,90h/data=!3m1!1e1", (1.35, 103.84), "", "", []),
        ("https://www.google.com/maps/@1.35,103.84,11z", None, "", "", []),
        (REAL["directions"], None, "", "", []),
        (REAL["app_directions"], None, "", "", []),
        (REAL["saved_list"], None, "", "", []),
        ("https://maps.google.com/?q=951.35,103.84", None, "", "", []),
        ("https://example.com/maps/place/x/data=!3d1.35!4d103.84", None, "", "", []),
    ],
)
def test_parse(link, coords, name, postcode, searches):
    shared = maps_links.parse(link)
    assert (shared.coords, shared.name, shared.postcode, shared.searches) == (coords, name, postcode, searches)


@pytest.mark.parametrize("key", ["iphone_johor", "android_abroad"])
def test_an_address_abroad_is_not_searched(key):
    shared = maps_links.parse(REAL[key])
    assert shared.abroad and not shared.searches and not shared.postcode


# ---------------------------------------------------------------------------
# Following a short link
# ---------------------------------------------------------------------------
async def test_a_short_link_is_followed_by_its_id_alone():
    asked = []

    def handler(request):
        asked.append(str(request.url))
        return httpx.Response(302, headers={"location": REAL["iphone"]})

    assert await follower(handler)(f"{SHORT}?g_st=it&next=https://evil.com#x") == REAL["iphone"]
    assert asked == [SHORT]  # the page behind the redirect is never opened


@pytest.mark.parametrize(
    "location",
    [
        "https://evil.com/maps/place/x",
        "http://www.google.com/maps/place/x",
        "https://www.google.com/url?q=https://evil.com",
        "https://www.google.com:8443/maps/place/x",
        "https://user:pass@www.google.com/maps/place/x",
        "https://www.google.com.evil.com/maps/place/x",
        "https://127.0.0.1/maps/place/x",
        "https://169.254.169.254/latest/meta-data",
        "https://[::1]/maps",
        "https://[bad/maps",
        "https://localhost/maps",
        "file:///etc/passwd",
        "//10.0.0.1/maps",
    ],
)
@pytest.mark.parametrize("hop", [1, 2])
async def test_a_redirect_off_the_list_is_refused_on_every_hop(location, hop):
    asked = []

    def handler(request):
        asked.append(request.url.host)
        return httpx.Response(302, headers={"location": location if len(asked) == hop else "/next"})

    assert await follower(handler)(SHORT) is None
    assert asked == ["maps.app.goo.gl"] * hop


async def test_a_redirect_loop_stops():
    asked = []

    def handler(request):
        asked.append(request.url)
        return httpx.Response(302, headers={"location": SHORT})

    assert await follower(handler)(SHORT) is None
    assert len(asked) == maps_links.MAX_HOPS


async def test_a_page_a_dead_link_and_a_failure_are_all_none():
    class Unread(httpx.AsyncByteStream):
        async def __aiter__(self):
            raise AssertionError("the body was read")
            yield b""

    assert await follower(lambda r: httpx.Response(200, stream=Unread()))(SHORT) is None
    assert await follower(lambda r: httpx.Response(404))(SHORT) is None
    assert await follower(lambda r: httpx.Response(302))(SHORT) is None
    assert await maps_links.Follower(lambda: None)(SHORT) is None

    def broken(request):
        raise httpx.ConnectError("no network")

    assert await follower(broken)(SHORT) is None


async def test_a_slow_link_is_given_up_on(monkeypatch):
    monkeypatch.setattr(maps_links, "FOLLOW_TIMEOUT_SECONDS", 0.01)

    async def slow(request):
        await asyncio.sleep(5)

    assert await follower(slow)(SHORT) is None


# ---------------------------------------------------------------------------
# The bot's answer
# ---------------------------------------------------------------------------
async def test_a_link_with_coordinates_gets_the_pins_list():
    world, links = World([card("A", 30, 100)]), Links(REAL["web"])
    await text(links.bot(world), f"Prince of Hokkien Mee\n{SHORT}")
    assert links.asked == [SHORT] and world.searches == []
    assert "Near Prince of Hokkien Mee" in world.said()[0]
    data = [b["callback_data"] for row in world.last()["reply_markup"]["inline_keyboard"] for b in row]
    assert data[0] == "D|A|1.30872,103.91181|a|0"


async def test_a_full_link_is_read_without_asking_google():
    world, links = World([card("A", 30, 100)]), Links()
    await text(links.bot(world), REAL["web"])
    assert links.asked == [] and "Near Prince of Hokkien Mee" in world.said()[0]


async def test_an_app_share_is_found_by_postcode_and_keeps_its_name():
    world = World([card("A", 30, 100)], places={"049411": tg.Spot(1.28595, 103.8493, "Boat Quay Conservation Area")})
    await text(Links(REAL["iphone"]).bot(world), f"Molly Malone's\n{SHORT}")
    assert world.searches == ["049411"]
    assert "Near Molly Malone&#x27;s Irish Pub" in world.said()[0]


async def test_the_name_then_the_street_stand_in_for_the_postcode():
    world = World([card("A", 30, 100)], places={"56 circular rd": HOME})
    await text(Links(REAL["iphone"]).bot(world), SHORT)
    assert world.searches == ["049411", "Molly Malone's Irish Pub", "56 Circular Rd"]
    assert "Near Junction 8" in world.said()[0]


async def test_the_words_beside_a_dead_link_are_searched():
    world = World([card("A", 30, 100)], places={"579837": HOME})
    await text(Links(None).bot(world), f"Junction 8\n9 Bishan Pl, Singapore 579837\n\n{SHORT}")
    assert world.searches == ["579837"] and "Near Junction 8" in world.said()[0]
    world = World([card("A", 30, 100)], places={"junction 8": HOME})
    await text(Links(None).bot(world), f"Junction 8\n{SHORT}")
    assert world.searches == ["Junction 8"] and "Near Junction 8" in world.said()[0]


@pytest.mark.parametrize("goes", [None, REAL["directions"], REAL["saved_list"], REAL["iphone_johor"]])
async def test_a_link_to_nowhere_asks_for_a_pin_or_a_name(goes):
    world = World([card("A", 30, 100)])
    await text(Links(goes).bot(world), SHORT)
    assert world.said() == [tg.TEXT_LINK_UNREADABLE] and world.searches == []


async def test_a_name_nobody_knows_asks_for_a_pin_or_a_name():
    world = World([card("A", 30, 100)])
    await text(Links(REAL["iphone"]).bot(world), SHORT)
    assert world.said() == [tg.TEXT_LINK_UNREADABLE]


async def test_a_place_abroad_is_refused():
    world = World([card("A", 30, 100)])
    await text(Links(REAL["iphone_pin"]).bot(world), SHORT)
    assert world.said() == [tg.TEXT_ABROAD]


async def test_place_search_down_asks_for_a_pin_unless_the_name_is_a_car_park():
    async def down(words, is_postcode):
        raise tg.PlaceSearchDown()

    for goes, answer in (
        (REAL["iphone"], tg.TEXT_SEARCH_DOWN),
        ("https://maps.google.com/?q=Singapore+579837", tg.TEXT_SEARCH_DOWN),
        ("https://maps.google.com/?q=Junction+8,+9+Bishan+Pl,+Singapore+579837", "Near Junction 8"),
    ):
        world = World([card("A", 30, 100)])
        bot = Links(goes).bot(world)
        bot.find_place = down
        await text(bot, SHORT)
        assert answer in world.said()[0]


async def test_links_share_the_chats_rate_limit_and_skip_groups():
    world, links = World([card("A", 30, 100)]), Links(REAL["web"])
    bot = links.bot(world)
    for _ in range(tg.RATE_LIMIT + 5):
        await text(bot, SHORT)
    assert len(links.asked) == tg.RATE_LIMIT
    world, links = World([]), Links(REAL["web"])
    await links.bot(world).handle({"message": {**private(text=SHORT), "chat": {"id": CHAT, "type": "group"}}})
    assert links.asked == [] and world.calls == []


async def test_help_mentions_google_maps():
    world = World([])
    await text(world.bot(), "/help")
    assert "Google Maps" in world.said()[0]


async def test_a_real_run_logs_no_link_place_or_position(monkeypatch, caplog):
    """main.py's own wiring end to end, with only the network faked."""
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", TOKEN)
    monkeypatch.delenv("RENDER_EXTERNAL_URL", raising=False)
    monkeypatch.setattr(main, "_carpark_cache", [])
    goes = iter([REAL["iphone"], REAL["web"], "https://evil.com/secret-spot"])

    def handler(request):
        if request.url.host == "maps.app.goo.gl":
            return httpx.Response(302, headers={"location": next(goes)})
        if "onemap" in request.url.host:
            return httpx.Response(200, json={"found": 0, "results": []})
        return httpx.Response(200, json={"ok": True, "result": {}})

    async def token(client):
        return "token"

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(main, "_upstream_client", client)
    monkeypatch.setattr(main._onemap_tokens, "get_token", token)
    with caplog.at_level(logging.INFO):
        bot, tasks = main.start_telegram_bot()
        try:
            for _ in range(3):
                await text(bot, f"Molly's\n{SHORT}?g_st=it")
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
    logged = "\n".join(r.getMessage() for r in caplog.records)
    assert "maps.app.goo.gl/<redacted>" in logged and "searchVal=<redacted>" in logged
    assert "telegram update kind=link" in logged and "maps link result=refused" in logged
    for private_bit in ("5kXBs", "Molly", "049411", "Circular", "Hokkien", "1.30", "103.9", "secret-spot", str(CHAT)):
        assert private_bit not in logged
