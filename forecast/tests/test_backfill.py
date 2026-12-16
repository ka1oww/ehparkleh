"""Backfill: slot order, feed parsing, retries, pacing, resume and consolidation."""

import datetime as dt
import json

import pandas as pd
import pytest

from forecast import backfill as bf

T = dt.datetime


def payload(ts="2026-01-05T10:00:36+08:00", carparks=None):
    carparks = carparks if carparks is not None else [
        {"carpark_number": "A1", "update_datetime": "2026-01-05T09:59:36",
         "carpark_info": [{"lot_type": "C", "lots_available": "40", "total_lots": "100"},
                          {"lot_type": "Y", "lots_available": "5", "total_lots": "10"}]},
    ]
    return {"items": [{"timestamp": ts, "carpark_data": carparks}]}


def test_slot_grid_is_coarse_first_and_complete():
    slots = bf.slot_grid(T(2026, 1, 5, 0, 0), T(2026, 1, 5, 2, 0), 15)
    assert len(slots) == len(set(slots)) == 8
    assert slots[:2] == [T(2026, 1, 5, 0, 0), T(2026, 1, 5, 1, 0)]  # every :00 first
    assert slots[2:4] == [T(2026, 1, 5, 0, 30), T(2026, 1, 5, 1, 30)]  # then :30
    assert {s.minute for s in slots[4:]} == {15, 45}
    with pytest.raises(ValueError):
        bf.slot_grid(T(2026, 1, 5), T(2026, 1, 6), 7)


def test_query_asks_59_seconds_into_the_slot_so_midnight_works():
    assert bf.query_url(T(2026, 1, 5, 0, 0)).endswith("date_time=2026-01-05T00:00:59")


def test_parse_keeps_car_lots_only_with_ages():
    rows = bf.parse_snapshot(payload(), T(2026, 1, 5, 10, 0))
    assert rows == [(T(2026, 1, 5, 10, 0), T(2026, 1, 5, 10, 0, 36), "A1", 40, 100, 60)]


def test_parse_converts_utc_timestamps_to_singapore_time():
    rows = bf.parse_snapshot(payload(ts="2026-01-05T02:00:36+00:00"), T(2026, 1, 5, 10, 0))
    assert rows[0][1] == T(2026, 1, 5, 10, 0, 36)


def test_parse_duplicate_carpark_keeps_freshest_and_skips_bad_counts():
    cps = [
        {"carpark_number": "D", "update_datetime": "2026-01-05T09:00:00",
         "carpark_info": [{"lot_type": "C", "lots_available": "1", "total_lots": "50"}]},
        {"carpark_number": "D", "update_datetime": "2026-01-05T10:00:00",
         "carpark_info": [{"lot_type": "C", "lots_available": "7", "total_lots": "50"}]},
        {"carpark_number": "E", "update_datetime": "2026-01-05T10:00:00",
         "carpark_info": [{"lot_type": "C", "lots_available": "NA", "total_lots": "50"}]},
        {"carpark_number": "F", "update_datetime": "2026-01-05T10:00:00",
         "carpark_info": [{"lot_type": "Y", "lots_available": "3", "total_lots": "9"}]},
    ]
    rows = bf.parse_snapshot(payload(carparks=cps), T(2026, 1, 5, 10, 0))
    assert [(r[2], r[3]) for r in rows] == [("D", 7)]


@pytest.mark.parametrize("body", [{"items": []}, {"items": [{"timestamp": "x", "carpark_data": []}]}, {}])
def test_parse_empty_snapshot_is_a_gap(body):
    with pytest.raises(bf.EmptySnapshot):
        bf.parse_snapshot(body, T(2026, 1, 5))


class FakeClock:
    def __init__(self):
        self.now = 0.0
        self.sleeps = []

    def clock(self):
        return self.now

    def sleep(self, s):
        self.sleeps.append(s)
        self.now += s


def test_rate_limiter_spaces_request_starts():
    c = FakeClock()
    lim = bf.RateLimiter(2.0, clock=c.clock, sleep=c.sleep)
    for _ in range(3):
        lim.wait()
    assert c.sleeps == [0.5, 0.5]


def test_fetch_slot_retries_with_backoff_then_succeeds():
    calls, waits = [], []

    def get(url):
        calls.append(url)
        if len(calls) < 3:
            raise bf.FeedError("HTTP 503")
        return payload()

    lim = bf.RateLimiter(1000.0)
    rows = bf.fetch_slot(T(2026, 1, 5, 10, 0), lim, attempts=5, backoff=2.0, get=get, sleep=waits.append)
    assert len(rows) == 1 and len(calls) == 3
    assert waits == [2.0, 4.0]


def test_fetch_slot_gives_up_after_all_attempts():
    def get(url):
        raise bf.FeedError("HTTP 429")

    with pytest.raises(bf.FeedError):
        bf.fetch_slot(T(2026, 1, 5), bf.RateLimiter(1000.0), attempts=3, get=get, sleep=lambda s: None)


def fake_rows(slot):
    return [(slot, slot + dt.timedelta(seconds=36), cp, 10, 50, 30) for cp in ("A", "B")]


def test_run_fetch_resumes_and_records_gaps(tmp_path):
    slots = bf.slot_grid(T(2026, 1, 5, 0, 0), T(2026, 1, 5, 3, 0), 60)
    gap = slots[1]
    seen = []

    def fetch(slot, lim):
        seen.append(slot)
        if slot == gap:
            raise bf.EmptySnapshot(slot.isoformat())
        return fake_rows(slot)

    assert bf.run_fetch(slots, tmp_path, workers=2, flush_every=1, fetch=fetch) == 0
    assert sorted(seen) == sorted(slots)
    assert json.loads((tmp_path / "gaps.jsonl").read_text())["slot"] == gap.isoformat()
    seen.clear()
    # A second run finds every slot stored or recorded as a gap and fetches nothing.
    assert bf.run_fetch(slots, tmp_path, fetch=fetch) == 0
    assert seen == []


def test_run_fetch_stops_after_repeated_errors_and_resumes_later(tmp_path):
    slots = bf.slot_grid(T(2026, 1, 5, 0, 0), T(2026, 1, 5, 12, 0), 60)

    def broken(slot, lim):
        if slot >= T(2026, 1, 5, 2, 0):
            raise bf.FeedError("HTTP 500")
        return fake_rows(slot)

    code = bf.run_fetch(slots, tmp_path, workers=1, flush_every=1, max_consecutive_errors=3, fetch=broken)
    assert code == 2
    stored = bf.done_slots(tmp_path)
    assert stored == {T(2026, 1, 5, 0, 0), T(2026, 1, 5, 1, 0)}
    # The failed slots were not recorded as gaps, so a later run fetches them.
    fetched = []

    def ok(slot, lim):
        fetched.append(slot)
        return fake_rows(slot)

    assert bf.run_fetch(slots, tmp_path, fetch=ok) == 0
    assert sorted(fetched) == sorted(set(slots) - stored)


def test_consolidate_sorts_and_drops_repeated_pairs(tmp_path):
    a, b = T(2026, 1, 5, 1, 0), T(2026, 1, 5, 0, 0)
    bf.write_part(tmp_path / "parts", fake_rows(a))
    bf.write_part(tmp_path / "parts", fake_rows(b) + fake_rows(a))  # a repeated
    target = tmp_path / "all.parquet"
    assert bf.consolidate(tmp_path, target) == 0
    df = pd.read_parquet(target)
    assert len(df) == 4
    assert list(zip(df["carpark"].astype(str), df["slot"])) == [
        ("A", pd.Timestamp(b)), ("A", pd.Timestamp(a)), ("B", pd.Timestamp(b)), ("B", pd.Timestamp(a))]
