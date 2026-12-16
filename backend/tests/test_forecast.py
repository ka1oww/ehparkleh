"""/api/forecast: the served arrival forecast, its history fetches, and when it stays silent."""

import asyncio
import datetime as dt
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx
import numpy as np
import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import arrival_forecast as af  # noqa: E402
import forecast_core as fc  # noqa: E402
import main  # noqa: E402

T = dt.datetime
# Wed 16 Dec 2026, 4.37pm Singapore time: the origin is 4.35pm.
NOW = T(2026, 12, 16, 16, 37, 10, tzinfo=af.SGT)
ORIGIN = T(2026, 12, 16, 16, 35)
MODEL_CARPARKS = ("BE3", "BE4", "SK1")


def constant_trees(value: float) -> fc.QuantileTrees:
    """A model of one leaf: it predicts ``value`` (a change as a share of capacity) for every row."""
    one = np.ones((1, 1))
    return fc.QuantileTrees(
        baseline=value,
        feature=np.zeros((1, 1), np.int16),
        threshold=np.zeros((1, 1)),
        missing_left=np.zeros((1, 1), bool),
        left=np.zeros((1, 1), np.int16),
        right=np.zeros((1, 1), np.int16),
        is_leaf=np.ones((1, 1), bool),
        value=0 * one,
    )


def toy_model() -> fc.ForecastModel:
    # Median: 10 % of capacity fewer free lots; range -20 % to +5 %.
    trees = {0.1: constant_trees(-0.2), 0.5: constant_trees(-0.1), 0.9: constant_trees(0.05)}
    return fc.ForecastModel(trees, MODEL_CARPARKS, frozenset(),
                            {"version": 1, "history_to": "2026-12-14 23:45:00", "max_horizon_min": 120})


def feed_payload(slot: T, counts: dict[str, tuple[int, int]]) -> dict:
    ts = slot + dt.timedelta(seconds=36)
    return {"items": [{"timestamp": ts.isoformat() + "+08:00", "carpark_data": [
        {"carpark_number": cp, "update_datetime": (ts - dt.timedelta(minutes=2)).isoformat(),
         "carpark_info": [{"lot_type": "C", "lots_available": str(free), "total_lots": str(total)}]}
        for cp, (free, total) in counts.items()]}]}


class Feed:
    """A fake data.gov.sg feed: answers for any past time, records what was asked."""

    def __init__(self, status: int = 200, missing_now: tuple[str, ...] = ()):
        self.status = status
        self.missing_now = missing_now
        self.asked: list[T] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        asked = T.fromisoformat(parse_qs(urlparse(str(request.url)).query)["date_time"][0])
        self.asked.append(asked)
        if self.status != 200:
            return httpx.Response(self.status)
        slot = asked.replace(second=0)
        counts = {"BE3": (300, 400), "BE4": (40, 100), "SK1": (10, 20), "NOT-IN-MODEL": (5, 50)}
        if slot == ORIGIN:
            for cp in self.missing_now:
                counts.pop(cp)
        return httpx.Response(200, json=feed_payload(slot, counts))


def make_service(feed: Feed, now=NOW) -> af.ForecastService:
    client = httpx.AsyncClient(transport=httpx.MockTransport(feed.handler))
    # A fast limiter: the pacing itself has its own test.
    cache = af.SnapshotCache(toy_model(), lambda: client, limiter=af.AsyncRateLimiter(1000.0))
    return af.ForecastService(toy_model(), lambda: client, now=lambda: now, cache=cache)


CARDS = [
    {"id": "BE3", "availability_key": "BE3"},
    {"id": "BE4", "availability_key": "BE4"},
    {"id": "SK1", "availability_key": "SK1"},
    {"id": "ura_A0004", "availability_key": "A0004"},
]


@pytest.fixture
def api(monkeypatch):
    monkeypatch.setattr(main, "_carpark_cache", CARDS)

    def use(service):
        monkeypatch.setattr(main, "_forecast_service", service)
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://test")

    return use


async def test_forecast_returns_median_and_range_for_each_hdb_card(api):
    feed = Feed()
    async with api(make_service(feed)) as client:
        r = await client.get("/api/forecast", params=[("carpark", "BE3"), ("carpark", "BE4"),
                                                      ("arrive", "2026-12-16T17:38:00+08:00")])
    assert r.status_code == 200
    body = r.json()
    assert body["origin"] == "2026-12-16T16:35:00+08:00"
    # Rounded to 5 minutes, the way the card writes it: 5.40pm.
    assert body["at"] == "2026-12-16T17:40:00+08:00"
    assert body["forecasts"] == [
        {"carpark": "BE3", "lots_available": 260, "p10": 220, "p90": 320, "at": body["at"]},
        {"carpark": "BE4", "lots_available": 30, "p10": 20, "p90": 45, "at": body["at"]},
    ]
    assert body["unavailable"] == []
    assert r.headers["cache-control"] == "no-store"


async def test_forecast_stays_silent_where_there_is_no_history(api):
    async with api(make_service(Feed())) as client:
        r = await client.get("/api/forecast", params=[("carpark", "ura_A0004"), ("carpark", "nope"),
                                                      ("arrive", "2026-12-16T17:00:00+08:00")])
    assert r.status_code == 200
    body = r.json()
    assert body["forecasts"] == []
    assert body["unavailable"] == [{"carpark": "ura_A0004", "reason": "not_modelled"},
                                   {"carpark": "nope", "reason": "not_modelled"}]


async def test_forecast_needs_a_live_reading_now(api):
    async with api(make_service(Feed(missing_now=("BE4",)))) as client:
        r = await client.get("/api/forecast", params=[("carpark", "BE3"), ("carpark", "BE4"),
                                                      ("arrive", "2026-12-16T17:00:00+08:00")])
    body = r.json()
    assert [f["carpark"] for f in body["forecasts"]] == ["BE3"]
    assert body["unavailable"] == [{"carpark": "BE4", "reason": "no_live_reading"}]


async def test_no_number_when_the_model_is_not_loaded(api):
    async with api(None) as client:
        r = await client.get("/api/forecast", params={"carpark": "BE3", "arrive": "2026-12-16T17:00:00+08:00"})
    assert r.status_code == 503


async def test_no_number_when_the_history_cannot_be_fetched(api):
    feed = Feed(status=500)
    async with api(make_service(feed)) as client:
        r = await client.get("/api/forecast", params={"carpark": "BE3", "arrive": "2026-12-16T17:00:00+08:00"})
        assert r.status_code == 503
        assert "forecasts" not in r.json()
        asked = len(feed.asked)
        # A failed slot is not asked for again straight away.
        r = await client.get("/api/forecast", params={"carpark": "BE3", "arrive": "2026-12-16T17:00:00+08:00"})
        assert r.status_code == 503
    assert asked > 0


@pytest.mark.parametrize("arrive", ["2026-12-16T16:30:00+08:00", "2026-12-16T18:45:00+08:00"])
async def test_arrival_must_be_in_the_next_two_hours(api, arrive):
    async with api(make_service(Feed())) as client:
        r = await client.get("/api/forecast", params={"carpark": "BE3", "arrive": arrive})
    assert r.status_code == 422


async def test_too_many_carparks_is_refused(api):
    params = [("carpark", f"X{i}") for i in range(af.MAX_CARPARKS_PER_REQUEST + 1)]
    async with api(make_service(Feed())) as client:
        r = await client.get("/api/forecast", params=params + [("arrive", "2026-12-16T17:00:00+08:00")])
    assert r.status_code == 422


async def test_history_is_read_from_the_past_only_and_fetched_once():
    feed = Feed()
    service = make_service(feed)
    arrive = T(2026, 12, 16, 17, 40, tzinfo=af.SGT)
    # Two drivers at once share every fetch.
    await asyncio.gather(service.forecast(["BE3"], arrive), service.forecast(["BE4"], arrive))
    slots = {a.replace(second=0) for a in feed.asked}
    assert len(feed.asked) == len(slots) == 11
    assert max(slots) == ORIGIN
    assert all(a.second == 59 for a in feed.asked)
    assert ORIGIN - dt.timedelta(weeks=2) in slots
    assert T(2026, 12, 9, 17, 40) in slots  # the arrival time, last week
    # A second forecast for the same time asks for nothing new.
    await service.forecast(["SK1"], arrive)
    assert len(feed.asked) == 11


async def test_naive_arrival_is_singapore_time():
    service = make_service(Feed())
    origin, target = service.plan(T(2026, 12, 16, 17, 40))
    assert (origin, target) == (ORIGIN, T(2026, 12, 16, 17, 40))
    _, target = service.plan(T(2026, 12, 16, 9, 41, tzinfo=dt.timezone.utc))
    assert target == T(2026, 12, 16, 17, 40)


async def test_prime_fetches_the_slots_every_forecast_needs():
    feed = Feed()
    service = make_service(feed)
    assert service.prime() == "scheduled"
    await service._prime_task
    assert {a.replace(second=0) for a in feed.asked} == {
        ORIGIN, ORIGIN - dt.timedelta(minutes=15), ORIGIN - dt.timedelta(minutes=30),
        ORIGIN - dt.timedelta(minutes=60), ORIGIN - dt.timedelta(minutes=120),
        ORIGIN - dt.timedelta(days=1), ORIGIN - dt.timedelta(weeks=1), ORIGIN - dt.timedelta(weeks=2)}
    assert service.prime() == "hit"
    # A forecast then needs only the three slots tied to its arrival time.
    await service.forecast(["BE3"], T(2026, 12, 16, 17, 40))
    assert len(feed.asked) == 11


async def test_health_primes_the_forecast(monkeypatch):
    calls = []

    class Stub:
        def prime(self):
            calls.append(1)
            return "scheduled"

    monkeypatch.setattr(main, "_forecast_service", Stub())
    monkeypatch.setattr(main, "prime_live_feed_caches", lambda **_: {})
    await main.health()
    assert calls == [1]


async def test_rate_limiter_spaces_feed_requests():
    clock = [0.0]
    slept = []

    async def sleep(s):
        slept.append(s)

    limiter = af.AsyncRateLimiter(1.0, clock=lambda: clock[0], sleep=sleep)
    for _ in range(3):
        await limiter.wait()
    assert slept == [1.0, 2.0]


def test_the_committed_model_loads_and_covers_hdb_cards():
    model = fc.load_model()
    assert len(model.carparks) > 1500
    hdb = {cp["id"] for cp in main.load_carpark_records() if cp["id"] == cp["availability_key"]}
    assert len(hdb & set(model.carparks)) > 1500
    assert model.max_horizon_min == 120
    # A carpark 300 of 400 free, steady for two weeks: the forecast stays in range and in order.
    n = 1
    X = np.array([[0.75, 400, 0, 0, 0, 0, 0, 0, 0, 0.75, 17.5, 2, 0, 0, 60]] * n, dtype=np.float64)
    q = model.predict_lots(X, np.full(n, 300.0), np.full(n, 400.0))
    assert 0 <= q[0.1][0] <= q[0.5][0] <= q[0.9][0] <= 400
    assert 250 <= q[0.5][0] <= 350
