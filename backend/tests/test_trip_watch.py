"""Web push for Trip mode: the trip watcher's rule, lifecycle and endpoints."""

import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import main  # noqa: E402
import trip_watch as tw  # noqa: E402

NOW = 1_800_000_000.0
APPLE = {"endpoint": "https://web.push.apple.com/QGuQyavXutnMH", "keys": {"p256dh": "BPk", "auth": "a1"}}


def make_trip(trip_id="trip-0001", arrive_in=30 * 60, subscription=None, client=""):
    return tw.WatchedTrip(
        id=trip_id,
        subscription=dict(subscription or APPLE),
        carpark=tw.Place(id="BE1", title="BLK 246-256 BISHAN STREET 22", lat=1.36, lon=103.85),
        nav="gmaps",
        arrive=NOW + arrive_in,
        client=client,
    )


def carpark(cid, lots, distance, address=None, total=200):
    return {
        "id": cid,
        "address": address or f"BLK {cid}",
        "lat": 1.36,
        "lon": 103.85,
        "lots_available": lots,
        "total_lots": total,
        "distance_m": distance,
    }


class World:
    """Stand-ins for the live counts, the forecast and the push service."""

    def __init__(self, nearby, forecasts, send_results=("sent",)):
        self.nearby_answer = nearby
        self.forecast_answer = forecasts
        self.send_results = list(send_results)
        self.sent: list[tuple[str, dict]] = []
        self.forecast_calls: list[list[str]] = []

    async def nearby(self, lat, lon, radius):
        assert radius == tw.ALTERNATIVE_RADIUS_M
        return self.nearby_answer

    async def forecasts(self, ids, arrive):
        self.forecast_calls.append(list(ids))
        return {i: self.forecast_answer[i] for i in ids if i in self.forecast_answer}

    async def send(self, trip, payload):
        self.sent.append((trip.id, payload))
        return self.send_results.pop(0) if self.send_results else "sent"


def full_with_alternative():
    return World(
        nearby=[carpark("BE1", 3, 0), carpark("BE2", 134, 79, "BLK 246A BISHAN STREET 22"), carpark("BE3", 87, 238)],
        forecasts={"BE1": 2, "BE2": 132, "BE3": 86},
    )


# ---------------------------------------------------------------------------
# The rule
# ---------------------------------------------------------------------------
async def test_nearly_full_offers_the_nearest_carpark_with_plenty():
    world = full_with_alternative()
    warning = await tw.evaluate(make_trip(), NOW, world.nearby, world.forecasts)
    assert warning.kind == "switch"
    assert warning.alternative.id == "BE2"
    payload = tw.build_payload(make_trip(), warning)
    assert payload["title"] == "BLK 246-256 BISHAN STREET 22 likely full"
    assert payload["body"] == "BLK 246A BISHAN STREET 22 has 134 lots, 79 m away. Tap to go there instead."
    assert payload["to"]["id"] == "BE2" and payload["nav"] == "gmaps"


async def test_filling_up_is_not_a_warning():
    world = full_with_alternative()
    world.forecast_answer["BE1"] = 6  # one above nearly full
    assert await tw.evaluate(make_trip(), NOW, world.nearby, world.forecasts) is None


async def test_a_candidate_forecast_to_drop_below_plenty_is_skipped():
    world = full_with_alternative()
    world.forecast_answer["BE2"] = 19
    warning = await tw.evaluate(make_trip(), NOW, world.nearby, world.forecasts)
    assert warning.alternative.id == "BE3"


async def test_a_candidate_with_no_forecast_goes_on_its_live_count():
    world = World(nearby=[carpark("BE1", 3, 0), carpark("MALL1", 60, 120)], forecasts={"BE1": 1})
    warning = await tw.evaluate(make_trip(), NOW, world.nearby, world.forecasts)
    assert warning.alternative.id == "MALL1"


async def test_nothing_better_nearby_sends_one_heads_up():
    world = World(nearby=[carpark("BE1", 3, 0), carpark("BE2", 12, 80), carpark("BE3", 40, 200)], forecasts={"BE1": 2, "BE3": 10})
    warning = await tw.evaluate(make_trip(), NOW, world.nearby, world.forecasts)
    assert warning.kind == "crowded" and warning.alternative is None
    payload = tw.build_payload(make_trip(), warning)
    assert payload["body"] == "Car parks nearby are filling up too. Allow extra time to find a lot."
    assert "to" not in payload


@pytest.mark.parametrize(
    "nearby, forecasts",
    [
        ([carpark("BE1", None, 0), carpark("BE2", 134, 79)], {"BE1": 0}),  # no live count
        ([carpark("BE2", 134, 79)], {"BE1": 0}),  # carpark missing from the answer
        ([carpark("BE1", 3, 0), carpark("BE2", 134, 79)], {}),  # no forecast (a mall, URA)
        (None, {"BE1": 0}),  # live counts too old to warn from
    ],
)
async def test_no_forecast_or_no_live_count_never_warns(nearby, forecasts):
    world = World(nearby=nearby, forecasts=forecasts)
    assert await tw.evaluate(make_trip(), NOW, world.nearby, world.forecasts) is None


async def test_arrival_beyond_the_forecast_window_waits():
    world = full_with_alternative()
    trip = make_trip(arrive_in=tw.MAX_ARRIVAL_SECONDS + 300)
    assert await tw.evaluate(trip, NOW, world.nearby, world.forecasts) is None
    assert world.forecast_calls == []


def test_distance_reads_like_the_panel():
    assert tw.format_distance(79.4) == "79 m"
    assert tw.format_distance(1200) == "1.2 km"
    assert tw.format_distance(2000) == "2 km"


# ---------------------------------------------------------------------------
# One warning per trip, expiry, cleanup
# ---------------------------------------------------------------------------
async def test_a_trip_warns_once_and_is_then_forgotten():
    store, world = tw.TripStore(), full_with_alternative()
    assert store.put(make_trip(), NOW)
    assert await tw.run_once(store, world.nearby, world.forecasts, world.send, now=NOW) == [("trip-0001", "switch:sent")]
    assert store.trips == {}
    # The next minute, and the app handing the same trip back, send nothing.
    assert await tw.run_once(store, world.nearby, world.forecasts, world.send, now=NOW + 60) == []
    assert store.put(make_trip(), NOW + 120) is False
    await tw.run_once(store, world.nearby, world.forecasts, world.send, now=NOW + 180)
    assert len(world.sent) == 1


async def test_a_heads_up_also_uses_the_one_warning():
    store = tw.TripStore()
    world = World(nearby=[carpark("BE1", 3, 0)], forecasts={"BE1": 0})
    store.put(make_trip(), NOW)
    await tw.run_once(store, world.nearby, world.forecasts, world.send, now=NOW)
    await tw.run_once(store, world.nearby, world.forecasts, world.send, now=NOW + 60)
    assert [p["kind"] for _, p in world.sent] == ["crowded"]


async def test_a_trip_ends_fifteen_minutes_after_arrival():
    store, world = tw.TripStore(), World(nearby=[carpark("BE1", 80, 0)], forecasts={"BE1": 70})
    store.put(make_trip(arrive_in=10 * 60), NOW)
    end = NOW + 10 * 60 + tw.TRIP_GRACE_SECONDS
    assert await tw.run_once(store, world.nearby, world.forecasts, world.send, now=end - 1) == []
    assert "trip-0001" in store.trips
    assert await tw.run_once(store, world.nearby, world.forecasts, world.send, now=end) == [("trip-0001", "ended")]
    assert store.trips == {} and world.sent == []


async def test_warned_marks_expire_with_the_trip():
    store, world = tw.TripStore(), full_with_alternative()
    store.put(make_trip(arrive_in=10 * 60), NOW)
    await tw.run_once(store, world.nearby, world.forecasts, world.send, now=NOW)
    assert "trip-0001" in store.warned_until
    store.sweep(NOW + 10 * 60 + tw.TRIP_GRACE_SECONDS)
    assert store.warned_until == {}


async def test_a_dropped_subscription_is_deleted():
    store = tw.TripStore()
    world = full_with_alternative()
    world.send_results = ["gone"]
    store.put(make_trip(), NOW)
    assert await tw.run_once(store, world.nearby, world.forecasts, world.send, now=NOW) == [("trip-0001", "switch:gone")]
    assert store.trips == {} and store.warned_until == {}


async def test_a_failed_send_is_retried_next_minute():
    store = tw.TripStore()
    world = full_with_alternative()
    world.send_results = ["failed", "sent"]
    store.put(make_trip(), NOW)
    await tw.run_once(store, world.nearby, world.forecasts, world.send, now=NOW)
    assert "trip-0001" in store.trips
    await tw.run_once(store, world.nearby, world.forecasts, world.send, now=NOW + 60)
    assert store.trips == {} and len(world.sent) == 2


async def test_end_removes_the_trip_and_its_subscription():
    store = tw.TripStore()
    store.put(make_trip(), NOW)
    assert store.remove("trip-0001") is True
    assert store.trips == {}
    assert store.remove("trip-0001") is False


async def test_a_failing_check_does_not_stop_the_others():
    store = tw.TripStore()
    good = full_with_alternative()

    async def nearby(lat, lon, radius):
        if lat == 1.0:
            raise RuntimeError("boom")
        return await good.nearby(lat, lon, radius)

    bad_trip = make_trip("trip-bad-01")
    bad_trip.carpark.lat = 1.0
    store.put(bad_trip, NOW)
    store.put(make_trip("trip-good-1"), NOW)
    out = await tw.run_once(store, nearby, good.forecasts, good.send, now=NOW)
    assert out == [("trip-good-1", "switch:sent")]
    assert "trip-bad-01" in store.trips


# ---------------------------------------------------------------------------
# What the store accepts
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "endpoint, ok",
    [
        ("https://web.push.apple.com/abc", True),
        ("https://fcm.googleapis.com/fcm/send/abc", True),
        ("https://updates.push.services.mozilla.com/wpush/v2/abc", True),
        ("https://wns2-sg2p.notify.windows.com/w/?token=abc", True),
        ("http://web.push.apple.com/abc", False),
        ("https://evil.example.com/abc", False),
        ("https://push.apple.com.evil.example/abc", False),
        ("https://169.254.169.254/latest", False),
        ("not a url", False),
    ],
)
def test_only_known_push_services_are_accepted(endpoint, ok):
    assert tw.push_endpoint_allowed(endpoint) is ok


@pytest.mark.parametrize(
    "trip, message",
    [
        (make_trip(trip_id="short"), "Invalid trip id."),
        (make_trip(subscription={"endpoint": "https://evil.example.com/x", "keys": {}}), "Unsupported push service."),
        (make_trip(arrive_in=-tw.TRIP_GRACE_SECONDS), "This trip has already ended."),
        (make_trip(arrive_in=3 * 3600), "The arrival time is too far ahead."),
    ],
)
def test_bad_registrations_are_refused(trip, message):
    with pytest.raises(tw.TripRejected, match=message):
        tw.TripStore().put(trip, NOW)


def test_the_store_is_bounded():
    store = tw.TripStore(max_trips=2)
    store.put(make_trip("trip-0001"), NOW)
    store.put(make_trip("trip-0002"), NOW)
    with pytest.raises(tw.TripRejected):
        store.put(make_trip("trip-0003"), NOW)
    # Replacing a trip already watched is still fine.
    assert store.put(make_trip("trip-0002"), NOW)


def test_one_client_holds_twenty_trips():
    assert tw.MAX_TRIPS_PER_CLIENT == 20
    store = tw.TripStore()
    for i in range(20):
        store.put(make_trip(f"trip-{i:04d}", client="1.2.3.4"), NOW)
    with pytest.raises(tw.TripRejected):
        store.put(make_trip("trip-9999", client="1.2.3.4"), NOW)
    assert store.put(make_trip("trip-0001", client="1.2.3.4"), NOW)
    assert store.put(make_trip("trip-9999", client="5.6.7.8"), NOW)


def test_a_full_store_makes_room_by_dropping_expired_trips():
    store = tw.TripStore(max_trips=2)
    store.put(make_trip("trip-0001", arrive_in=60), NOW)
    store.put(make_trip("trip-0002"), NOW)
    later = NOW + 60 + tw.TRIP_GRACE_SECONDS + 1
    fresh = make_trip("trip-0003", arrive_in=30 * 60)
    fresh.arrive = later + 1800
    assert store.put(fresh, later)
    assert set(store.trips) == {"trip-0002", "trip-0003"}


# ---------------------------------------------------------------------------
# The endpoints
# ---------------------------------------------------------------------------
def fake_request(forwarded=None, host="9.9.9.9"):
    from fastapi import Request

    headers = [(b"x-forwarded-for", forwarded.encode())] if forwarded else []
    return Request({"type": "http", "headers": headers, "client": (host, 1234)})


@pytest.fixture
def push_configured(monkeypatch):
    monkeypatch.setenv("VAPID_PUBLIC_KEY", "BPublicKeyForTests")
    monkeypatch.setenv("VAPID_PRIVATE_KEY", "private-key-for-tests")
    monkeypatch.setattr(main, "_trip_store", tw.TripStore())
    monkeypatch.setattr(main, "_carpark_cache", [{"id": "BE1", "address": "BLK 1 TEST ROAD", "lat": 1.36, "lon": 103.85}])


async def test_push_key_is_503_until_both_values_are_set(monkeypatch):
    from fastapi import HTTPException, Response

    monkeypatch.delenv("VAPID_PUBLIC_KEY", raising=False)
    monkeypatch.setenv("VAPID_PRIVATE_KEY", "x")
    with pytest.raises(HTTPException) as exc:
        await main.get_push_key(Response())
    assert exc.value.status_code == 503


async def test_push_key_gives_the_public_half_only(push_configured):
    from fastapi import Response

    answer = await main.get_push_key(Response())
    assert answer.model_dump() == {"public_key": "BPublicKeyForTests"}


async def test_put_then_delete_a_trip(push_configured):
    body = main.TripWatchIn(
        subscription=APPLE, carpark="BE1", arrive=int((main.time.time() + 1800) * 1000), nav="waze"
    )
    answer = await main.put_trip_watch("trip-0001", body, fake_request())
    assert answer.watching is True
    stored = main._trip_store.trips["trip-0001"]
    # The carpark's name and place come from the dataset, not from the phone.
    assert stored.carpark.title == "BLK 1 TEST ROAD" and stored.nav == "waze"
    await main.delete_trip_watch("trip-0001")
    assert main._trip_store.trips == {}


async def test_put_refuses_an_unknown_carpark_and_a_foreign_push_host(push_configured):
    from fastapi import HTTPException

    arrive = int((main.time.time() + 1800) * 1000)
    with pytest.raises(HTTPException) as exc:
        await main.put_trip_watch("trip-0001", main.TripWatchIn(subscription=APPLE, carpark="NOPE", arrive=arrive), fake_request())
    assert exc.value.status_code == 404
    evil = {"endpoint": "https://evil.example.com/x", "keys": {"p256dh": "a", "auth": "b"}}
    with pytest.raises(HTTPException) as exc:
        await main.put_trip_watch("trip-0001", main.TripWatchIn(subscription=evil, carpark="BE1", arrive=arrive), fake_request())
    assert exc.value.status_code == 422


async def test_send_maps_push_service_answers(monkeypatch, push_configured):
    trip = make_trip(arrive_in=600)
    for status, result in ((201, "sent"), (410, "gone"), (404, "gone"), (429, "failed"), (0, "failed")):
        monkeypatch.setattr(main, "_send_web_push", lambda *a, s=status: s)
        assert await main._trip_watch_send(trip, {"kind": "switch"}) == result


async def test_nearby_refuses_old_live_counts(monkeypatch):
    async def fake_get_carparks(response, **kwargs):
        return [{"id": "BE1", "lots_available": 3}]

    monkeypatch.setattr(main, "get_carparks", fake_get_carparks)
    monkeypatch.setattr(main, "_avail_cache", {"data": {}, "fetched_at": main.time.monotonic()})
    assert await main._trip_watch_nearby(1.36, 103.85, 500) == [{"id": "BE1", "lots_available": 3}]
    old = main.time.monotonic() - main.TRIP_WATCH_MAX_DATA_AGE_SECONDS - 1
    monkeypatch.setattr(main, "_avail_cache", {"data": {}, "fetched_at": old})
    assert await main._trip_watch_nearby(1.36, 103.85, 500) is None


async def test_endpoint_cap_keys_on_the_proxy_appended_address(push_configured):
    from fastapi import HTTPException

    arrive = int((main.time.time() + 1800) * 1000)

    def body():
        return main.TripWatchIn(subscription=APPLE, carpark="BE1", arrive=arrive)

    for i in range(20):
        await main.put_trip_watch(f"trip-{i:04d}", body(), fake_request(f"spoof-{i}, 1.1.1.1"))
    with pytest.raises(HTTPException) as exc:
        await main.put_trip_watch("trip-9999", body(), fake_request("another-spoof, 1.1.1.1"))
    assert exc.value.status_code == 422
    assert (await main.put_trip_watch("trip-0001", body(), fake_request("x, 1.1.1.1"))).watching is True
    await main.put_trip_watch("trip-9998", body(), fake_request("1.1.1.1, 2.2.2.2"))
    for i in range(20):
        await main.put_trip_watch(f"trip-10{i:02d}", body(), fake_request(host="7.7.7.7"))
    with pytest.raises(HTTPException):
        await main.put_trip_watch("trip-1999", body(), fake_request(host="7.7.7.7"))
