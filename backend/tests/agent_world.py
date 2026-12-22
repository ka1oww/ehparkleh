"""A fixed Singapore for the agent tools: 22 real car parks, set counts, a set clock.

The whole app runs, from the MCP endpoint down to its upstream requests. Only
the far end is fake: data.gov.sg, DataMall and OneMap answer from
fixtures/agent_questions.json, and a request to anywhere else fails the test.
"""

import datetime as dt
import json
import sys
import time as real_time
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx
import httpx2
import numpy as np

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import arrival_forecast as af  # noqa: E402
import forecast_core as fc  # noqa: E402
import main  # noqa: E402
from mcp import Client  # noqa: E402
from mcp.client.streamable_http import streamable_http_client  # noqa: E402

FIXTURES = Path(__file__).parent / "fixtures"
EVALUATION = json.loads((FIXTURES / "agent_questions.json").read_text())
WORLD = EVALUATION["world"]
NOW = dt.datetime.fromisoformat(WORLD["now"])
URL = "http://localhost:8000/mcp"


def forecast_model() -> fc.ForecastModel:
    """Every car park loses 10 % of its capacity in free lots; the range is -20 % to +5 %."""

    def always(value: float) -> fc.QuantileTrees:
        small, big = np.zeros((1, 1), np.int16), np.zeros((1, 1))
        return fc.QuantileTrees(
            baseline=value, feature=small, threshold=big, missing_left=np.zeros((1, 1), bool),
            left=small, right=small, is_leaf=np.ones((1, 1), bool), value=big,
        )

    trees = {0.1: always(-0.2), 0.5: always(-0.1), 0.9: always(0.05)}
    meta = {"version": 1, "history_to": "2026-12-20 23:45:00", "max_horizon_min": 120}
    return fc.ForecastModel(trees, tuple(WORLD["forecast_covers"]), frozenset(), meta)


class World:
    """The clock and the upstream services. ``client`` talks to the app over MCP."""

    def __init__(self):
        self.ahead = 0.0
        self.feeds_down = False
        self.onemap_down = False
        self.asked: list[str] = []
        self.unexpected: list[str] = []

    # main.py's ``time`` module, with the clock set.
    def time(self) -> float:
        return NOW.timestamp() + self.ahead

    def monotonic(self) -> float:
        return real_time.monotonic() + self.ahead

    perf_counter = staticmethod(real_time.perf_counter)

    def now(self) -> dt.datetime:
        return NOW + dt.timedelta(seconds=self.ahead)

    def answer(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        query = parse_qs(urlparse(url).query)
        self.asked.append(url)
        if url.startswith(main.ONEMAP_SEARCH_URL):
            if self.onemap_down:
                return httpx.Response(500, text="secret upstream detail")
            return httpx.Response(200, json={"results": WORLD["places"].get(query["searchVal"][0], [])})
        if url.startswith((main.AVAILABILITY_URL, main.DATAMALL_CARPARK_URL, main.EVC_BATCH_URL)) and self.feeds_down:
            return httpx.Response(503)
        if url.startswith(main.AVAILABILITY_URL):
            at = dt.datetime.fromisoformat(query["date_time"][0]) if "date_time" in query else self.now()
            stamp = at.replace(tzinfo=None, second=36, microsecond=0)
            return httpx.Response(200, json={"items": [{"timestamp": f"{stamp.isoformat()}+08:00", "carpark_data": [
                {"carpark_number": cp, "update_datetime": (stamp - dt.timedelta(minutes=2)).isoformat(),
                 "carpark_info": [{"lot_type": "C", "lots_available": str(free), "total_lots": str(total)}]}
                for cp, (free, total) in WORLD["hdb_free_and_total"].items()]}]})
        if url.startswith(main.DATAMALL_CARPARK_URL):
            return httpx.Response(200, json={"value": WORLD["datamall"]})
        if url.startswith(main.EVC_BATCH_URL):
            return httpx.Response(200, json={"value": [{"Link": "https://ev.test/batch"}]})
        if url == "https://ev.test/batch":
            points = [{"evCpId": cp, "status": status} for cp, status in WORLD["ev_points"].items()]
            return httpx.Response(200, json={"evLocationsData": [{"chargingPoints": [{"plugTypes": [{"evIds": points}]}]}]})
        self.unexpected.append(url)
        return httpx.Response(599)

    @asynccontextmanager
    async def http(self, **options):
        """Plain HTTP to the running app."""
        transport = httpx2.ASGITransport(app=main.app, client=("203.0.113.7", 5000))
        async with httpx2.AsyncClient(transport=transport, base_url="http://localhost:8000", **options) as client:
            yield client

    @asynccontextmanager
    async def client(self, mode="auto", **options):
        async with self.http(**options) as http:
            async with Client(streamable_http_client(URL, http_client=http), mode=mode) as client:
                yield client


def install(monkeypatch) -> World:
    """Point main.py at a fresh World. The app still has to be started (``main.lifespan``)."""
    world = World()

    class Upstream(httpx.AsyncClient):
        def __init__(self, **options):
            super().__init__(**{**options, "transport": httpx.MockTransport(world.answer)})

    def service():
        model = forecast_model()
        cache = af.SnapshotCache(model, main._active_upstream_client, limiter=af.AsyncRateLimiter(1000.0))
        return af.ForecastService(model, main._active_upstream_client, now=world.now, cache=cache)

    tokens = main.OneMapTokenManager()
    tokens._token, tokens._refresh_at = "test-token", float("inf")
    monkeypatch.delenv("RENDER_EXTERNAL_URL", raising=False)
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.setattr(main, "time", world)
    monkeypatch.setattr(main, "_onemap_tokens", tokens)
    monkeypatch.setattr(main, "LTA_DATAMALL_KEY", "test-key")
    monkeypatch.setattr(main, "_data_file", lambda: FIXTURES / "agent_carparks.json")
    monkeypatch.setattr(main, "load_forecast_service", service)
    monkeypatch.setattr(main.httpx, "AsyncClient", Upstream)
    monkeypatch.setattr(main._agent_tools, "now", world.time)
    monkeypatch.setattr(main, "_carpark_cache", [])
    for cache in ("_avail_cache", "_ev_avail_cache", "_datamall_cache"):
        monkeypatch.setattr(main, cache, {"data": None, "fetched_at": 0.0, "records": []})
    return world
