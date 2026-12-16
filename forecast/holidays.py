"""Singapore public holidays, from the Ministry of Manpower lists on data.gov.sg.

``sg_public_holidays.csv`` was copied from the data.gov.sg "Singapore Public
Holidays" collection (2025, 2026 and 2027 datasets). Observed days (the Monday
after a holiday that falls on a Sunday) are listed as their own rows.
"""

from __future__ import annotations

import csv
import datetime as dt
from functools import lru_cache
from pathlib import Path

import numpy as np

HOLIDAYS_CSV = Path(__file__).with_name("sg_public_holidays.csv")


@lru_cache(maxsize=1)
def holiday_dates() -> frozenset[dt.date]:
    with open(HOLIDAYS_CSV, newline="") as f:
        return frozenset(dt.date.fromisoformat(r["date"]) for r in csv.DictReader(f))


def holiday_names() -> dict[dt.date, str]:
    with open(HOLIDAYS_CSV, newline="") as f:
        return {dt.date.fromisoformat(r["date"]): r["holiday"] for r in csv.DictReader(f)}


def is_holiday(times) -> np.ndarray:
    """Boolean array: is each timestamp's calendar date a public holiday?"""
    days = np.asarray(times, dtype="datetime64[D]")
    hol = np.array(sorted(holiday_dates()), dtype="datetime64[D]")
    return np.isin(days, hol)
