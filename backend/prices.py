"""Read an operator's price: its numbers, its hours, and which one applies when.

A rate row keeps the operator's own words, such as "6pm-2am: $1.50 per entry;
Aft 2am: $20 per entry". Up to two cells cover weekdays, the second usually the
evening. This module turns them into numbers and hours, so the website, the
Telegram bot and the agent tools show both prices and pick the same one for a
given time. What it cannot read stays in the operator's words: never a guess.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, replace
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Optional

DAY = 24 * 60

_MONEY = r"\$\s*(\d+(?:\.\d+)?)"
_LENGTH = r"(½|1/2|half|\d+)?\s*(?:an?\s*)?-?\s*(hours?|hrs?|min)"
_NEXT = re.compile(rf"{_MONEY}\s*(?:for|per|/)?\s*(?:next\s*)?sub(?:seq\w*|q)?\.?\s*(?:{_LENGTH})?")
_FIRST = re.compile(rf"{_MONEY}\s*(?:for|/)?\s*(?:the\s*)?(?:1st|first)\s*(\d+)?\s*-?\s*(?:hr|hour)")
_BLOCK = re.compile(rf"{_MONEY}\s*(?:/|per|for)\s*(?:per\s*)?{_LENGTH}")
_ENTRY = re.compile(rf"{_MONEY}\s*(?:/|per)\s*entry")


def _minutes(count: Optional[str], unit: str) -> int:
    size = 60 if unit.startswith("h") else 1
    return size // 2 if count in ("½", "1/2", "half") else size * int(count or 1)


def next_block(text: str) -> Optional[tuple[float, Optional[int]]]:
    """The price after the first hour and the minutes it buys: "$0.32 for sub. 15
    mins" is (0.32, 15), not a half-hour price. Minutes are None when not said."""
    m = _NEXT.search(text.lower())
    if not m:
        return None
    return float(m.group(1)), _minutes(m.group(2), m.group(3)) if m.group(3) else None


@dataclass(frozen=True)
class Price:
    """The numbers in one price. All None: only its words are known."""

    first: Optional[float] = None  # for the first `first_hours`
    first_hours: int = 1
    block: Optional[float] = None  # for every `minutes`, after `first` if there is one
    minutes: Optional[int] = None
    entry: Optional[float] = None

    @property
    def one_hour(self) -> Optional[float]:
        """What the first hour costs, the one unit every price can be sorted in."""
        if self.first is not None:
            return self.first
        if self.entry is not None:
            return self.entry
        return self.block * 60 / self.minutes if self.block is not None and self.minutes else None


def read_price(text: str) -> Price:
    # Remarks and caps: "$5 per entry (Capped at $12)" is one price.
    low = re.sub(r"\([^)]*\)", " ", text.lower())
    if low.startswith("free"):
        return Price(block=0.0, minutes=60)
    first = _FIRST.search(low)
    if first:
        after = next_block(low)
        block, minutes = after if after and after[1] else (None, None)
        return Price(float(first.group(1)), int(first.group(2) or 1), block, minutes)
    entry, block = _ENTRY.search(low), _BLOCK.search(low)
    # "$1.20 per hr for 1st 2hrs; ..." starts at $1.20 an hour.
    if low.count("$") != 1 and not (block and re.match(r"\s*for (?:the )?1st", low[block.end() :])):
        return Price()
    if entry:
        return Price(entry=float(entry.group(1)))
    if block:
        return Price(block=float(block.group(1)), minutes=_minutes(block.group(2), block.group(3)))
    return Price()


def per(minutes: int) -> str:
    return {30: "per 1/2 hour", 60: "per hour", 1: "per min"}.get(minutes, f"per {minutes} min")


def sentence(price: Price) -> Optional[str]:
    """"$1.07 first hour, then $0.32 per 15 min", when both are known."""
    if price.first is None or price.block is None or not price.minutes:
        return None
    hours = "first hour" if price.first_hours == 1 else f"first {price.first_hours} hours"
    return f"${price.first:.2f} {hours}, then ${price.block:.2f} {per(price.minutes)}"


def said(text: str) -> str:
    """The price as a sentence with its daily cap, or the operator's own words."""
    plain = sentence(read_price(text))
    cap = re.search(r"\([^)]*\bcap[^)]*\)", text, re.I)
    return f"{plain} {cap.group()}" if plain and cap else plain or text


# ---------------------------------------------------------------------------
# Hours
# ---------------------------------------------------------------------------
_TIME = r"(?:\d{4}(?!\d)|\d{1,2}(?:[.:]\d{2})?\s*(?:am|pm|midnight|noon)?)"
_WEEKDAY = r"(?:mon|tue|wed|thu|fri|sat|sun)[a-z]*"
_MARK = re.compile(
    rf"(?P<days>\b(?:daily|{_WEEKDAY}(?:\s*[-/&]\s*(?:{_WEEKDAY}|(?:eve of )?ph))*))"
    rf"|\b(?P<start>{_TIME})\s*(?:-|–|to)\s*(?P<end>{_TIME})"
    rf"|\b(?:aft(?:er)?|from)\s+(?P<open>{_TIME})",
    re.I,
)
_FREE_BETWEEN = re.compile(rf"free parking between\s+({_TIME})\s*(?:-|–|to)\s*({_TIME})", re.I)
# The builder's own notes at the end of a price; every surface adds them back.
_NOTE = re.compile(r"\s*\((?:\d{4} price|indicative)\)$")
_DAY_NAMES = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


def _clock(text: str, other: str = "") -> Optional[int]:
    """Minutes after midnight. "12-11.59pm" lends its pm to the 12."""
    t = re.sub(r"\s", "", text.lower())
    if re.fullmatch(r"\d{4}", t):
        return int(t[:2]) * 60 + int(t[2:])
    half = re.search(r"am|pm|midnight|noon", t) or re.search(r"am|pm|midnight|noon", other.lower())
    if not half:
        return None
    hour, minute = (re.findall(r"\d+", t) + ["0"])[:2]
    return (int(hour) % 12 + (12 if half.group() in ("pm", "noon") else 0)) * 60 + int(minute)


def _window(start: str, end: Optional[str]) -> Optional[tuple[int, Optional[int]]]:
    """Start and end minutes; an end past midnight is over 1440, an open one None.
    "5.59pm" and "6.01pm" both mean 6pm. "7pm-6pm" is a slip for 7am: not read."""
    a = _clock(start, end or "")
    b = _clock(end, start) if end else None
    if a is None or (end and b is None) or (b is not None and DAY / 2 <= b < a):
        return None
    a -= a % 60 == 1
    if b is None:
        return a, None
    b += b % 60 == 59
    return a, b if b > a else b + DAY


def _days(text: str) -> Optional[frozenset[int]]:
    """The days a marker names, Monday 0. None is every day."""
    names = [_DAY_NAMES.index(d[:3]) for d in re.findall(_WEEKDAY, text.lower())]
    if not names:
        return None
    if "-" in text and len(names) == 2:
        return frozenset(range(names[0], names[1] + 1))
    return frozenset(names)


def say(minute: int) -> str:
    """1020 is "5pm"."""
    hour, rest = divmod(minute % DAY, 60)
    return f"{hour % 12 or 12}{f'.{rest:02d}' if rest else ''}{'am' if hour < 12 else 'pm'}"


@dataclass(frozen=True)
class Part:
    """One price in a cell, with when it applies. No windows: the cell gives no hours."""

    text: str
    label: str = ""  # the days and hours as the operator wrote them
    windows: tuple[tuple[int, Optional[int]], ...] = ()
    days: Optional[frozenset[int]] = None

    @property
    def price(self) -> Price:
        return read_price(self.text)

    def covers(self, day: int, minute: int) -> bool:
        def on(which: int) -> bool:
            return self.days is None or which % 7 in self.days

        return any(
            (a <= minute < b and on(day)) or (a <= minute + DAY < b and on(day - 1))
            for a, b in self.windows
            if b is not None
        )

    def __str__(self) -> str:
        text = said(self.text)
        return f"{self.label}: {text}" if self.label else text


def _bare(raw: Optional[str]) -> str:
    return _NOTE.sub("", raw or "").strip()


@lru_cache(maxsize=2048)
def read_cell(raw: str) -> tuple[Part, ...]:
    """A cell's prices in order, each with its hours."""
    text = _bare(raw)
    # Hours inside brackets are remarks ("B2 closed from 12am-6am"), bar the free ones.
    searched = re.sub(r"\([^)]*\)", lambda m: " " * len(m.group()), text)
    parts: list[Part] = []
    days: Optional[frozenset[int]] = None
    windows: list[tuple[int, Optional[int]]] = []
    last: tuple[tuple[int, Optional[int]], ...] = ()
    marks = [m for m in _MARK.finditer(searched) if m["days"] or _window(m["start"] or m["open"], m["end"])]
    lead = text[: marks[0].start()] if marks else text
    if "$" in lead:
        parts.append(Part(lead.strip(" ;,.")))
    label_from = marks[0].start() if marks else 0
    for i, m in enumerate(marks):
        if m["days"]:
            days = _days(m["days"])
        else:
            windows.append(_window(m["start"] or m["open"], m["end"]))
        tail = text[m.end() : marks[i + 1].start() if i + 1 < len(marks) else len(text)]
        words = re.sub(r"^[\s):,–-]*(?:\(?the (?:next|following) day\)?)?[\s):,–-]*", "", tail).strip(" ;,.")
        # "Mon-Thu" and "7am-11.59am; 3pm-4.59pm" run on to the price they share.
        if not re.search(r"\w", words):
            continue
        last = tuple(windows) or last  # "Fri: $2.50" keeps the hours said for Mon-Thu
        label = re.sub(r"^Daily\W*", "", text[label_from : m.end()], flags=re.I)
        parts.append(Part(words, label.strip(), last, days))
        windows = []
        label_from = marks[i + 1].start() if i + 1 < len(marks) else len(text)
    free = _FREE_BETWEEN.search(text)
    if free:
        window = _window(*free.groups())
        if window:
            parts.append(Part("Free parking", _hours([window]), (window,)))
    return tuple(parts) or ((Part(text),) if text else ())


@lru_cache(maxsize=1)
def _public_holidays() -> frozenset[str]:
    """The holidays the lot forecast was exported with, as "2026-12-25"."""
    try:
        meta = json.loads((Path(__file__).with_name("forecast_model") / "meta.json").read_text())
        return frozenset(meta["holidays"])
    except (OSError, ValueError, KeyError):
        return frozenset()


def _same(a: tuple[Part, ...], b: tuple[Part, ...]) -> bool:
    return [re.sub(r"\W", "", p.text.lower()) for p in a] == [re.sub(r"\W", "", p.text.lower()) for p in b]


def _closed(parts: tuple[Part, ...], starts: list[int]) -> tuple[Part, ...]:
    """"Aft 6pm" runs until the next price starts, or to midnight if none does."""

    def close(window):
        a, b = window
        if b is not None:
            return window
        later = [s if s > a else s + DAY for s in starts if s != a]
        return a, min(later, default=DAY)

    return tuple(replace(p, windows=tuple(map(close, p.windows))) for p in parts)


@dataclass(frozen=True)
class WeekdayPrices:
    """Two different weekday prices with their hours."""

    first: tuple[Part, ...]
    second: tuple[Part, ...]
    friday: tuple[Part, ...] = ()  # a Friday price given in the Saturday cell

    def at(self, when: datetime) -> Optional[Part]:
        """The price in force, or None at a weekend or when the hours do not say."""
        day, minute = when.weekday(), when.hour * 60 + when.minute
        if day > 4 or when.date().isoformat() in _public_holidays():
            return None
        # A second price with no hours could apply at any time.
        if any(not p.windows for p in self.second):
            return None
        # Where the two overlap, the second is the special case: the evening price.
        for part in (*self.second, *(self.friday if day == 4 else ()), *self.first):
            if part.covers(day, minute) and "valet" not in part.text.lower():
                return part
        # A first price with no hours is the one for all other times.
        return next((p for p in self.first if not p.windows and p.days is None), None)

    def __str__(self) -> str:
        first, second = "; ".join(map(str, self.first)), "; ".join(map(str, self.second))
        return f"{first}{'; ' if any(p.windows for p in self.second) else ' or '}{second}"


@lru_cache(maxsize=2048)
def weekday_prices(
    weekday: Optional[str], other: Optional[str], saturday: Optional[str] = None
) -> Optional[WeekdayPrices]:
    """Both weekday prices, or None when there is only one (or one said twice)."""
    first, second = read_cell(weekday or ""), read_cell(other or "")
    if not first or not second or _same(first, second):
        return None
    sat = read_cell(saturday or "")
    if len(first) == len(second) == 1 and not (first[0].windows or second[0].windows):
        # Neither weekday cell gives hours, but Saturday's has the same two prices with them.
        if [p.price for p in sat] == [first[0].price, second[0].price] and all(p.windows for p in sat):
            first, second = (
                (replace(own[0], windows=s.windows, label=_hours(s.windows)),)
                for own, s in zip((first, second), sat)
            )
    starts = [a for p in (*first, *second) for a, _ in p.windows]
    open_ended = any(b is None for p in second for _, b in p.windows)
    first, second = _closed(first, starts), _closed(second, starts)
    if len(first) == 1 and not first[0].windows and any(p.windows for p in second):
        first = (replace(first[0], label=_other_hours(second, open_ended)),)
    return WeekdayPrices(first, second, tuple(p for p in sat if p.days and 4 in p.days and p.windows))


def _hours(windows) -> str:
    return ", ".join(f"{say(a)}-{say(b)}" for a, b in windows)


def _other_hours(parts: tuple[Part, ...], open_ended: bool) -> str:
    """The hours `parts` leave over, when they run on without a gap."""
    windows = sorted(w for p in parts for w in p.windows)
    if any(b != a for (_, b), (a, _) in zip(windows, windows[1:])):
        return ""
    start, end = windows[0][0], windows[-1][1]
    return f"Before {say(start)}" if open_ended else f"{say(end)}-{say(start)}"


def short(part: Part) -> str:
    """The few words a list card has room for: "$1.07 first hr", "$2.14 per entry"."""
    price = part.price
    if price.first is not None:
        return f"${price.first:.2f} first {'hr' if price.first_hours == 1 else f'{price.first_hours} hrs'}"
    if price.entry is not None:
        return f"${price.entry:.2f} per entry"
    if price.one_hour is not None:
        return f"${price.one_hour:.2f}/hr" if price.one_hour else "Free"
    return re.sub(r"\s*\([^)]*\)", "", part.text)


def price_at(rate: dict, when: datetime) -> Optional[Part]:
    """Which of a resolved rate's two weekday prices is in force. None when it
    has only one, at a weekend or public holiday, or when the hours do not say."""
    both = weekday_prices(rate.get("weekday_raw"), rate.get("weekday_other_raw"), rate.get("saturday_raw"))
    return both.at(when) if both else None
