"""The MCP endpoint: transport rules, bounds, honest data and what it keeps to itself."""

import json
import logging

import pytest

import agent_tools
import main
from tests import agent_world

BISHAN = {"latitude": 1.35101889777846, "longitude": 103.8500572086081}
PING = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
HEADERS = {"accept": "application/json, text/event-stream", "mcp-protocol-version": "2025-11-25"}


@pytest.fixture
def world(monkeypatch):
    return agent_world.install(monkeypatch)


async def find(client, **arguments):
    return await client.call_tool("find_carparks", {**BISHAN, **arguments})


# ---------------------------------------------------------------------------
# What an assistant sees
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("mode", ["auto", "legacy"])
async def test_both_tools_are_listed_as_read_only(world, mode):
    async with main.lifespan(main.app), world.client(mode) as client:
        tools = (await client.list_tools()).tools
        assert not (await find(client)).is_error
    assert [t.name for t in tools] == ["find_carparks", "carpark_details"]
    for tool in tools:
        assert tool.annotations.read_only_hint is True
        assert tool.annotations.destructive_hint is False
        assert tool.output_schema
        assert "Live, Recent or Saved" in tool.description or "Live is current, Recent" in tool.description
        assert "zero" in tool.description


async def test_the_first_512_characters_of_the_instructions_carry_the_rules(world):
    # ChatGPT asks for this much to stand on its own.
    init = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-11-25", "capabilities": {},
                       "clientInfo": {"name": "test", "version": "1"}}}
    async with main.lifespan(main.app), world.http() as http:
        reply = await http.post("/mcp", json=init,
                                headers={"Accept": "application/json, text/event-stream"})
    assert reply.status_code == 200
    body = reply.text
    if reply.headers["content-type"].startswith("text/event-stream"):
        body = next(l[5:] for l in body.splitlines() if l.startswith("data:"))
    start = json.loads(body)["result"]["instructions"][:512]
    for rule in ("find_carparks", "Live, Recent or Saved", "the time it was read", "not zero and not full",
                 "Forecasts reach about 2 hours ahead"):
        assert rule in start


async def test_the_order_is_the_websites(world):
    async with main.lifespan(main.app), world.client() as client, world.http() as http:
        shown = (await find(client, limit=10)).structured_content["carparks"]
        site = (await http.get("/api/carparks", params={"lat": BISHAN["latitude"], "lon": BISHAN["longitude"],
                                                        "radius": 1000})).json()
    best = main.tg.best_bet(site)
    assert [c["id"] for c in shown] == [c["id"] for c in best]
    assert [c["distance_m"] for c in shown] == [c["distance_m"] for c in best]


# ---------------------------------------------------------------------------
# Honest data
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("past_expiry, label", [(-1, "Live"), (0, "Recent"), (119, "Recent"), (120, "Saved")])
def test_labels_change_when_the_websites_do(past_expiry, label):
    assert agent_tools.freshness(1000.0, 1000.0 + past_expiry) == label


async def test_an_expired_count_is_read_again_before_answering(world):
    async with main.lifespan(main.app), world.client() as client:
        await find(client)
        world.ahead = 3600
        lots = (await find(client, limit=1)).structured_content["carparks"][0]["lots"]
    assert (lots["freshness"], lots["read_at"]) == ("Live", "Tue 22 Dec 2026, 7.21pm")


async def test_no_feed_at_all_is_no_count_not_zero(world):
    world.feeds_down = True
    async with main.lifespan(main.app), world.client() as client:
        result = (await find(client, limit=10)).structured_content
    assert result["total_found"] == 10
    for card in result["carparks"]:
        assert (card["lots"]["free"], card["lots"]["freshness"], card["lots"]["read_at"]) == (None, None, None)
        assert card["ev_charging"]["points_free"] is None
        assert card["forecast"]["free"] is None


def test_price_says_season_parking_only():
    card = {"rate": main.resolve_rate(None, season_only=True).model_dump(), "free_parking_info": "NO"}
    price = agent_tools._price(card, 0.0)
    assert (price.known, price.season_only, price.summary) == (False, True, "Season parking only.")


@pytest.mark.parametrize(
    "arrive_at, applies",
    [
        ("2026-12-23T17:30:00+08:00", "12am-5.59pm: $1.07 for 1st hr; $0.32 for sub. 15 mins"),
        ("2026-12-23T18:30:00+08:00", "Mon-Thu: 6pm-11.59pm: $2.14 per entry"),
        ("2026-12-26T18:30:00+08:00", None),  # a Saturday
    ],
)
async def test_the_price_that_applies_on_arrival(world, arrive_at, applies):
    async with main.lifespan(main.app), world.client() as client:
        result = await client.call_tool("carpark_details", {"carpark_id": "GOOG_00436", "arrive_at": arrive_at})
    price = result.structured_content["carpark"]["price"]
    assert price["weekday"] == "12am-5.59pm - $1.07 for 1st hr; $0.32 for sub. 15 mins"
    assert price["weekday_other_hours"].startswith("Mon-Thu: 6pm-11.59pm: $2.14 per entry")
    assert price["weekday_at_arrival"] == applies
    assert ("On arrival at" in price["summary"]) is (applies is not None)


async def test_a_mall_known_only_from_the_live_feed_has_details(world):
    async with main.lifespan(main.app), world.client() as client:
        result = await client.call_tool("carpark_details", {"carpark_id": "datamall_lta_9"})
    card = result.structured_content["carpark"]
    assert (card["name"], card["lots"]["free"], card["price"]["known"]) == ("ION Orchard", 260, False)


@pytest.mark.parametrize(
    "arrive_at, status",
    [
        ("2026-12-22T18:21:00+08:00", "available"),  # now
        ("2026-12-22T10:45:00Z", "available"),  # 6.45pm in Singapore
        # The newest usable snapshot is 6.15pm, so forecasts stop at 8.15pm. 8.20pm is
        # within 2 hours of now, and still refused: the forecast's own rule wins.
        ("2026-12-22T20:15:00+08:00", "available"),
        ("2026-12-22T20:20:00+08:00", "too_far_ahead"),
        ("2026-12-22T20:22:00+08:00", "too_far_ahead"),
        ("2026-12-23T18:21:00+08:00", "too_far_ahead"),
    ],
)
async def test_forecast_horizon(world, arrive_at, status):
    async with main.lifespan(main.app), world.client() as client:
        result = (await find(client, arrive_at=arrive_at, limit=1)).structured_content
    assert result["carparks"][0]["forecast"]["status"] == status
    assert result["arrival"]["forecast_possible"] is (status == "available")


# ---------------------------------------------------------------------------
# Inputs
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "arguments, words",
    [
        ({}, "Give either place, or both"),
        ({"place": "Bishan", **BISHAN}, "Give either place, or both"),
        ({"latitude": 1.35}, "Give both latitude and longitude"),
        ({"latitude": 3.139, "longitude": 101.6869}, "outside Singapore"),
        ({**BISHAN, "radius_m": 2001}, "less than or equal to 2000"),
        ({**BISHAN, "limit": 11}, "less than or equal to 10"),
        ({"place": "x" * 101}, "at most 100 characters"),
        ({**BISHAN, "category": "Zoo"}, "'HDB', 'Mall', 'Street' or 'Private'"),
        ({**BISHAN, "arrive_at": "Saturday"}, "arrive_at"),
        ({**BISHAN, "arrive_at": "2026-12-21T19:00:00"}, "It is now Tue 22 Dec 2026, 6.21pm in Singapore."),
        ({**BISHAN, "arrive_at": "2028-12-21T19:00:00"}, "more than a year ahead"),
        ({**BISHAN, "arrive_at": "9999-12-31T23:59:59-23:00"}, "arrive_at"),
        ({"latitude": "NaN", "longitude": "NaN"}, "outside Singapore"),
    ],
)
async def test_bad_input_is_refused_in_words(world, arguments, words):
    async with main.lifespan(main.app), world.client() as client:
        result = await client.call_tool("find_carparks", arguments)
    assert result.is_error
    assert words in result.content[0].text


async def test_an_unknown_id_is_refused(world):
    async with main.lifespan(main.app), world.client() as client:
        result = await client.call_tool("carpark_details", {"carpark_id": "../../etc/passwd"})
    assert result.is_error
    assert "no car park with that id" in result.content[0].text


# ---------------------------------------------------------------------------
# Nothing internal gets out
# ---------------------------------------------------------------------------
async def test_an_upstream_failure_is_told_plainly(world):
    world.onemap_down = True
    async with main.lifespan(main.app), world.client() as client:
        result = await client.call_tool("find_carparks", {"place": "Junction 8"})
    assert result.content[0].text.endswith("Place search is down right now. Give latitude and longitude instead.")


async def test_a_bug_shows_no_detail(world, monkeypatch):
    async def broken(*_args, **_kwargs):
        raise RuntimeError("secret internal detail")

    monkeypatch.setattr(main._agent_tools, "search", broken)
    async with main.lifespan(main.app), world.client() as client:
        result = await find(client)
    assert result.is_error
    assert "secret" not in result.content[0].text


async def test_the_logs_hold_no_place_and_no_position(world, caplog):
    caplog.set_level(logging.DEBUG)
    async with main.lifespan(main.app), world.client() as client:
        await client.call_tool("find_carparks", {"place": "Bishan MRT Station"})
        await client.call_tool("find_carparks", {"place": "Hogwarts"})
        await find(client)
    # The SDK's test client logs what it sends. The server must not.
    said = "\n".join(r.getMessage() for r in caplog.records if not r.name.startswith(("mcp.client", "client")))
    assert "searchVal=<redacted>" in said
    for secret in ("Hogwarts", "MRT", "1.3510", "103.8500", "203.0.113.7"):
        assert secret not in said


# ---------------------------------------------------------------------------
# The transport
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "headers, status",
    [
        ({}, 200),
        ({"origin": "https://claude.ai"}, 200),
        ({"origin": "https://chatgpt.com"}, 200),
        ({"origin": "http://localhost:6274"}, 200),
        ({"origin": "https://evil.example"}, 403),
        ({"origin": "https://claude.ai.evil.example"}, 403),
        ({"origin": "null"}, 403),
        ({"host": "evil.example"}, 421),
    ],
)
async def test_host_and_origin_are_checked(world, headers, status):
    async with main.lifespan(main.app), world.http() as http:
        for path in ("/mcp", "/mcp/"):
            assert (await http.post(path, json=PING, headers={**HEADERS, **headers})).status_code == status


async def test_on_render_only_its_own_host_is_served(world, monkeypatch):
    monkeypatch.setenv("RENDER_EXTERNAL_URL", "https://ehparkleh-backend.onrender.com")
    async with main.lifespan(main.app), world.http() as http:
        async def status(**headers):
            return (await http.post("/mcp", json=PING, headers={**HEADERS, **headers})).status_code

        assert await status(host="ehparkleh-backend.onrender.com") == 200
        assert await status(host="localhost:8000") == 421
        assert await status(host="ehparkleh-backend.onrender.com", origin="http://localhost:6274") == 403


@pytest.mark.parametrize("method", ["GET", "DELETE", "PUT"])
async def test_only_post_is_served(world, method):
    async with main.lifespan(main.app), world.http() as http:
        response = await http.request(method, "/mcp", headers=HEADERS)
    assert response.status_code == 405
    assert "POST" in response.headers["allow"]


async def test_a_large_body_is_refused(world):
    async with main.lifespan(main.app), world.http() as http:
        body = {**PING, "params": {"_meta": {"x": "y" * agent_tools.MAX_BODY_BYTES}}}
        assert (await http.post("/mcp", json=body, headers=HEADERS)).status_code == 413


async def test_a_restart_breaks_nothing(world):
    for _ in range(2):
        async with main.lifespan(main.app), world.http() as http:
            # No session was opened: any request stands alone, after a restart too.
            response = await http.post(
                "/mcp", headers=HEADERS,
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                      "params": {"name": "carpark_details", "arguments": {"carpark_id": "BE23"}}},
            )
            assert response.json()["result"]["structuredContent"]["carpark"]["id"] == "BE23"
            assert "mcp-session-id" not in response.headers
    async with world.http() as http:
        assert (await http.post("/mcp", json=PING, headers=HEADERS)).status_code == 503


# ---------------------------------------------------------------------------
# Bounds
# ---------------------------------------------------------------------------
async def test_one_caller_is_slowed_down_and_others_are_not(world, monkeypatch):
    monkeypatch.setattr(agent_tools, "CALLER_REQUESTS", 3)
    async with main.lifespan(main.app), world.http() as http:
        async def ask(ip):
            return await http.post("/mcp", json=PING, headers={**HEADERS, "cf-connecting-ip": ip})

        assert [(await ask("198.51.100.1")).status_code for _ in range(4)] == [200, 200, 200, 429]
        assert (await ask("198.51.100.1")).headers["retry-after"] == "60"
        assert (await ask("198.51.100.2")).status_code == 200
        world.ahead = 61
        assert (await ask("198.51.100.1")).status_code == 200


async def test_the_total_holds_however_many_callers_there_are(world, monkeypatch):
    monkeypatch.setattr(agent_tools, "TOTAL_REQUESTS", 5)
    async with main.lifespan(main.app), world.http() as http:
        codes = [
            (await http.post("/mcp", json=PING, headers={**HEADERS, "cf-connecting-ip": f"198.51.100.{i}"})).status_code
            for i in range(7)
        ]
    assert codes == [200] * 5 + [429] * 2


async def test_place_searches_are_shared_and_bounded(world, monkeypatch):
    monkeypatch.setattr(agent_tools, "TOTAL_PLACE_LOOKUPS", 2)
    async with main.lifespan(main.app), world.client() as client:
        async def ask(place):
            return await client.call_tool("find_carparks", {"place": place, "limit": 1})

        for place in ("Junction 8", "junction  8", "JUNCTION 8", "Hogwarts", "Hogwarts"):
            await ask(place)
        assert len([url for url in world.asked if "searchVal" in url]) == 2
        refused = await ask("Orchard MRT Station")
        assert "Too many place searches" in refused.content[0].text
        assert not (await ask("Junction 8")).is_error  # remembered
        assert not (await find(client)).is_error  # needs no lookup


async def test_new_forecast_times_are_bounded(world, monkeypatch):
    monkeypatch.setattr(agent_tools, "TOTAL_NEW_FORECAST_TIMES", 1)
    async with main.lifespan(main.app), world.client() as client:
        async def status(at):
            result = await find(client, limit=1, arrive_at=f"2026-12-22T{at}:00+08:00")
            return result.structured_content["carparks"][0]["forecast"]["status"]

        assert [await status(at) for at in ("19:00", "19:30", "19:00")] == ["available", "unavailable", "available"]


def test_callers_are_told_apart_by_address():
    class Request:
        def __init__(self, ip=""):
            self.headers = {"cf-connecting-ip": ip} if ip else {}

    def caller(ip=""):
        return agent_tools.caller_of(Request(ip), lambda _r: "192.0.2.9")

    assert caller("198.51.100.1") == "198.51.100.1"
    assert caller() == "192.0.2.9"
    # One IPv6 subscriber holds a whole /64.
    assert caller("2001:db8:1:2::1") == caller("2001:db8:1:2:ffff::9") != caller("2001:db8:1:3::1")
    assert len(caller("x" * 5000)) == 64


def test_the_list_of_callers_does_not_grow_without_end(monkeypatch):
    monkeypatch.setattr(agent_tools, "MAX_CALLERS", 10)
    budget = agent_tools.Budget(1, lambda: 0.0)
    for i in range(50):
        assert budget.take(str(i))
    assert len(budget._uses) == 10
