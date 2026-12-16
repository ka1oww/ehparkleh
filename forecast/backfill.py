"""Backfill HDB carpark availability history from the public data.gov.sg feed.

The live feed the app reads (``/v1/transport/carpark-availability``) also
answers for past times through its ``date_time`` parameter. This script walks a
grid of time slots, keeps car lots (``lot_type`` C) only, and stores the result
as compressed Parquet.

Two subcommands::

    python forecast/backfill.py fetch --start 2025-12-15 --end 2026-12-15 \
        --step 15 --out <dir>
    python forecast/backfill.py consolidate --out <dir> --to <file.parquet>

``fetch`` is resumable: it writes small Parquet part files into ``<dir>/parts``
as it goes, and on restart skips every slot already stored there or already
recorded as a feed gap in ``<dir>/gaps.jsonl``. It visits slots coarse-first
(every :00 of the whole range, then every :30, then :15 and :45), so a
partial run already holds an evenly spaced, usable history.

Politeness: requests start at most ``--rate`` per second in total (default 1),
a few at a time so the feed's 1.5 to 2 s response time does not cut the rate.
Failed requests are retried with exponential backoff, and the run stops after
``--max-consecutive-errors`` slots in a row fail for network or HTTP reasons.

Times are Singapore local time (UTC+8, no daylight saving), stored as naive
timestamps, the same way the feed takes ``date_time``.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from pathlib import Path
from typing import Callable, Iterable, Optional

FEED_URL = "https://api.data.gov.sg/v1/transport/carpark-availability"

# The feed answers with the latest snapshot at or before ``date_time`` on the
# same calendar day, so asking for exactly 00:00:00 returns nothing. Asking 59 s
# into each slot returns the snapshot published at the start of that minute
# (the feed publishes about :36 past every minute), and works at midnight too.
QUERY_OFFSET = dt.timedelta(seconds=59)

USER_AGENT = "ehparkleh-forecast-backfill/1.0 (+https://github.com/ka1oww/EHPARKLEH-)"

COLUMNS = ("slot", "snapshot_ts", "carpark", "lots_available", "total_lots", "update_age_s")


class FeedError(Exception):
    """A request failed for network or HTTP reasons (counts toward stopping)."""


class EmptySnapshot(Exception):
    """The feed answered but held no snapshot for this slot (a feed gap)."""


# ---------------------------------------------------------------------------
# Slots
# ---------------------------------------------------------------------------
def slot_rank(slot: dt.datetime) -> int:
    """Coarse-first pass number for a slot: :00 is 0, :30 is 1, :15/:45 is 2."""
    for rank, every in enumerate((60, 30, 15, 5, 1)):
        if slot.minute % every == 0 and slot.second == 0:
            return rank
    return 5


def slot_grid(start: dt.datetime, end: dt.datetime, step_minutes: int) -> list[dt.datetime]:
    """All slots in ``[start, end)`` at ``step_minutes``, in coarse-first order."""
    if step_minutes <= 0 or 60 % step_minutes:
        raise ValueError("step must divide 60 minutes")
    step = dt.timedelta(minutes=step_minutes)
    slots = []
    t = start
    while t < end:
        slots.append(t)
        t += step
    return sorted(slots, key=lambda s: (slot_rank(s), s))


def query_url(slot: dt.datetime) -> str:
    return f"{FEED_URL}?date_time={(slot + QUERY_OFFSET).strftime('%Y-%m-%dT%H:%M:%S')}"


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------
def _parse_local(ts: str) -> dt.datetime:
    """Parse a feed timestamp into naive Singapore local time."""
    t = dt.datetime.fromisoformat(ts)
    if t.tzinfo is not None:
        t = t.astimezone(dt.timezone(dt.timedelta(hours=8))).replace(tzinfo=None)
    return t


def parse_snapshot(payload: dict, slot: dt.datetime) -> list[tuple]:
    """Turn one feed response into rows of ``COLUMNS`` (car lots only).

    A carpark can appear more than once (the feed splits some carparks into one
    entry per lot type); if two entries both carry car lots, the most recently
    updated one wins. Entries whose counts are not integers are skipped.
    """
    items = payload.get("items") or []
    if not items or not items[0].get("carpark_data"):
        raise EmptySnapshot(slot.isoformat())
    snapshot_ts = _parse_local(items[0]["timestamp"])
    best: dict[str, tuple] = {}
    for entry in items[0]["carpark_data"]:
        number = entry.get("carpark_number")
        if not number:
            continue
        try:
            updated = _parse_local(entry["update_datetime"])
        except (KeyError, TypeError, ValueError):
            updated = None
        for lot in entry.get("carpark_info") or []:
            if lot.get("lot_type") != "C":
                continue
            try:
                free = int(lot["lots_available"])
                total = int(lot["total_lots"])
            except (KeyError, TypeError, ValueError):
                continue
            age = int((snapshot_ts - updated).total_seconds()) if updated else -1
            row = (slot, snapshot_ts, number, free, total, age)
            prev = best.get(number)
            if prev is None or (age >= 0 and (prev[5] < 0 or age < prev[5])):
                best[number] = row
    return list(best.values())


# ---------------------------------------------------------------------------
# Fetching
# ---------------------------------------------------------------------------
class RateLimiter:
    """At most ``rate`` request starts per second, shared across threads."""

    def __init__(self, rate: float, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep):
        self.interval = 1.0 / rate
        self._next = 0.0
        self._lock = threading.Lock()
        self._clock = clock
        self._sleep = sleep

    def wait(self) -> None:
        with self._lock:
            now = self._clock()
            start = max(now, self._next)
            self._next = start + self.interval
        if start > now:
            self._sleep(start - now)


def http_get_json(url: str, timeout: float = 30.0) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.load(resp)
    except urllib.error.HTTPError as e:
        raise FeedError(f"HTTP {e.code}") from e
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as e:
        raise FeedError(f"{type(e).__name__}: {e}") from e


def fetch_slot(slot: dt.datetime, limiter: RateLimiter, attempts: int = 5,
               backoff: float = 2.0, get: Callable[[str], dict] = http_get_json,
               sleep: Callable[[float], None] = time.sleep) -> list[tuple]:
    """Fetch and parse one slot, retrying failures with exponential backoff.

    Raises ``FeedError`` once every attempt failed for network or HTTP reasons,
    or ``EmptySnapshot`` when the feed kept answering with no data.
    """
    last: Exception = FeedError("no attempt made")
    for attempt in range(attempts):
        if attempt:
            sleep(backoff * (2 ** (attempt - 1)))
        limiter.wait()
        try:
            return parse_snapshot(get(query_url(slot)), slot)
        except (FeedError, EmptySnapshot) as e:
            last = e
    raise last


# ---------------------------------------------------------------------------
# Storage
# ---------------------------------------------------------------------------
def _arrow_table(rows: list[tuple]):
    import pyarrow as pa

    cols = list(zip(*rows)) if rows else [[] for _ in COLUMNS]
    schema = pa.schema([
        ("slot", pa.timestamp("s")),
        ("snapshot_ts", pa.timestamp("s")),
        ("carpark", pa.string()),
        ("lots_available", pa.int16()),
        ("total_lots", pa.int16()),
        ("update_age_s", pa.int32()),
    ])
    return pa.Table.from_arrays([pa.array(c, type=f.type) for c, f in zip(cols, schema)],
                                schema=schema)


def write_part(parts_dir: Path, rows: list[tuple]) -> Path:
    """Write rows to the next numbered part file, atomically (tmp then rename)."""
    import pyarrow.parquet as pq

    parts_dir.mkdir(parents=True, exist_ok=True)
    existing = sorted(parts_dir.glob("part-*.parquet"))
    n = int(existing[-1].stem.split("-")[1]) + 1 if existing else 0
    path = parts_dir / f"part-{n:06d}.parquet"
    tmp = path.with_suffix(".tmp")
    pq.write_table(_arrow_table(rows), tmp, compression="zstd")
    os.replace(tmp, path)
    return path


def done_slots(out_dir: Path) -> set[dt.datetime]:
    """Slots already stored in part files or recorded as feed gaps."""
    import pyarrow.parquet as pq

    done: set[dt.datetime] = set()
    for part in sorted((out_dir / "parts").glob("part-*.parquet")):
        col = pq.read_table(part, columns=["slot"]).column("slot").unique()
        done.update(v.as_py() for v in col)
    gaps = out_dir / "gaps.jsonl"
    if gaps.exists():
        for line in gaps.read_text().splitlines():
            if line.strip():
                done.add(dt.datetime.fromisoformat(json.loads(line)["slot"]))
    return done


def log(msg: str) -> None:
    print(f"[{dt.datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)


def run_fetch(slots: Iterable[dt.datetime], out_dir: Path, rate: float = 1.0,
              workers: int = 3, flush_every: int = 100, max_consecutive_errors: int = 10,
              fetch: Optional[Callable[[dt.datetime, RateLimiter], list[tuple]]] = None) -> int:
    """Fetch every slot not already done. Returns a process exit code."""
    fetch = fetch or (lambda s, lim: fetch_slot(s, lim))
    out_dir.mkdir(parents=True, exist_ok=True)
    done = done_slots(out_dir)
    todo = [s for s in slots if s not in done]
    log(f"{len(done)} slots already done, {len(todo)} to fetch")
    limiter = RateLimiter(rate)
    buffer: list[tuple] = []
    buffered_slots = 0
    stored = gaps = 0
    consecutive_errors = 0
    errors: list[str] = []
    t0 = time.monotonic()

    def flush() -> None:
        nonlocal buffer, buffered_slots
        if buffer:
            write_part(out_dir / "parts", buffer)
        buffer, buffered_slots = [], 0

    pending = iter(todo)
    in_flight: dict[Future, dt.datetime] = {}
    stop = False
    with ThreadPoolExecutor(max_workers=workers) as pool:
        try:
            while True:
                while not stop and len(in_flight) < workers * 2:
                    slot = next(pending, None)
                    if slot is None:
                        break
                    in_flight[pool.submit(fetch, slot, limiter)] = slot
                if not in_flight:
                    break
                finished, _ = wait(in_flight, return_when=FIRST_COMPLETED)
                for fut in finished:
                    slot = in_flight.pop(fut)
                    try:
                        rows = fut.result()
                    except EmptySnapshot:
                        gaps += 1
                        consecutive_errors = 0
                        with open(out_dir / "gaps.jsonl", "a") as f:
                            f.write(json.dumps({"slot": slot.isoformat(), "reason": "empty"}) + "\n")
                        continue
                    except FeedError as e:
                        consecutive_errors += 1
                        errors.append(f"{slot.isoformat()} {e}")
                        log(f"error at {slot.isoformat()}: {e} ({consecutive_errors} in a row)")
                        if consecutive_errors >= max_consecutive_errors:
                            stop = True
                        continue
                    consecutive_errors = 0
                    buffer.extend(rows)
                    buffered_slots += 1
                    stored += 1
                    if buffered_slots >= flush_every:
                        flush()
                    if stored % 500 == 0:
                        rate_now = stored / max(time.monotonic() - t0, 1e-9)
                        left = len(todo) - stored - gaps - len(errors)
                        log(f"stored {stored}, gaps {gaps}, errors {len(errors)}, "
                            f"{rate_now:.2f} slots/s, about {left / max(rate_now, 1e-9) / 3600:.1f} h left")
        finally:
            for fut in in_flight:
                fut.cancel()
            flush()
    log(f"finished: stored {stored}, gaps {gaps}, errors {len(errors)}")
    if stop:
        log(f"stopped after {max_consecutive_errors} errors in a row; rerun to resume")
        return 2
    return 0


# ---------------------------------------------------------------------------
# Consolidation
# ---------------------------------------------------------------------------
def consolidate(out_dir: Path, target: Path) -> int:
    """Merge part files into one Parquet, deduplicated and sorted by carpark, slot."""
    import pyarrow as pa
    import pyarrow.compute as pc
    import pyarrow.parquet as pq

    parts = sorted((out_dir / "parts").glob("part-*.parquet"))
    if not parts:
        log("no part files to consolidate")
        return 1
    table = pa.concat_tables(pq.read_table(p) for p in parts)
    table = table.sort_by([("carpark", "ascending"), ("slot", "ascending")])
    # Drop repeated (carpark, slot) pairs, which only a rerun over a crashed
    # flush could create; keep the first of each.
    keys = pc.binary_join_element_wise(
        table["carpark"], pc.cast(pc.cast(table["slot"], pa.int64()), pa.string()), "|")
    first = pc.not_equal(keys.slice(1), keys.slice(0, len(keys) - 1)) if len(keys) > 1 else None
    if first is not None:
        mask = pa.concat_arrays([pa.array([True]), first.combine_chunks()])
        table = table.filter(mask)
    table = table.set_column(table.schema.get_field_index("carpark"), "carpark",
                             pc.dictionary_encode(table["carpark"]))
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".tmp")
    pq.write_table(table, tmp, compression="zstd", compression_level=9, row_group_size=1 << 20)
    os.replace(tmp, target)
    log(f"wrote {target} ({table.num_rows} rows, {target.stat().st_size / 1e6:.1f} MB)")
    return 0


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def main(argv: Optional[list[str]] = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fetch", help="fetch history into <out>/parts (resumable)")
    f.add_argument("--start", required=True, help="first slot, Singapore time, e.g. 2025-12-15")
    f.add_argument("--end", required=True, help="end of range (exclusive)")
    f.add_argument("--step", type=int, default=15, help="minutes between slots (default 15)")
    f.add_argument("--out", required=True, type=Path)
    f.add_argument("--rate", type=float, default=1.0, help="max requests per second (default 1)")
    f.add_argument("--workers", type=int, default=3)
    f.add_argument("--flush-every", type=int, default=100, help="snapshots per part file")
    f.add_argument("--max-consecutive-errors", type=int, default=10)
    c = sub.add_parser("consolidate", help="merge part files into one Parquet")
    c.add_argument("--out", required=True, type=Path)
    c.add_argument("--to", required=True, type=Path)
    a = p.parse_args(argv)
    if a.cmd == "fetch":
        slots = slot_grid(dt.datetime.fromisoformat(a.start), dt.datetime.fromisoformat(a.end), a.step)
        return run_fetch(slots, a.out, rate=a.rate, workers=a.workers, flush_every=a.flush_every,
                         max_consecutive_errors=a.max_consecutive_errors)
    return consolidate(a.out, a.to)


if __name__ == "__main__":
    sys.exit(main())
