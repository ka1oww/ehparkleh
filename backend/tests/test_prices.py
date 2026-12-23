"""Reading an operator's price: units, hours, and which of two prices is in force."""

import sys
from datetime import datetime
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import main  # noqa: E402
import prices  # noqa: E402

J8 = (
    "12am-5.59pm - $1.07 for 1st hr; $0.32 for sub. 15 mins",
    "Mon-Thu: 6pm-11.59pm: $2.14 per entry; Fri/Eve of PH: 6pm-2.59am: $2.14 per entry",
)


def at(day, hour, minute=0):
    """A time in December 2026: the 21st is a Monday, the 25th Christmas Day."""
    return datetime(2026, 12, day, hour, minute, tzinfo=main.arrival_forecast.SGT)


def in_force(weekday, other, when, saturday=None):
    part = prices.weekday_prices(weekday, other, saturday).at(when)
    return part and prices.short(part)


@pytest.mark.parametrize(
    "text, after",
    [
        ("$1.07 for 1st hr; $0.32 for sub. 15 mins", (0.32, 15)),
        ("$1.07 for 1st hr; $0.37 for sub. 10mins", (0.37, 10)),
        ("$6 for 1st hr; $1 for sub. hr; (Capped at $26 every 24hrs)", (1.0, 60)),
        ("$1.20 for 1st hr; $0.60 for sub.½ hr or part thereof.", (0.6, 30)),
        ("$1.60 for 1st hr, $1.00 for next sub  ½ hr", (1.0, 30)),
        ("$2 for 1st hr; $1.50 per sub. ½ hr", (1.5, 30)),
        ("$1 for 1st hr; $0.40 for sub. 30 mins", (0.4, 30)),
        ("$3.50 per entry", None),
    ],
)
def test_the_step_after_the_first_hour_keeps_its_own_length(text, after):
    assert prices.next_block(text) == after


def test_only_a_half_hour_is_stored_as_one():
    sys.path.insert(0, str(BACKEND_DIR / "enrich"))
    from fetch_gov import parse_rate_field

    quarter = parse_rate_field("$1.07 for 1st hr; $0.32 for sub. 15 mins")
    assert "subsequent_half_hour" not in quarter
    assert (quarter["subsequent_price"], quarter["subsequent_minutes"]) == (0.32, 15)
    half = parse_rate_field("$1.20 for 1st hr; $0.60 for sub. ½ hr")
    assert (half["subsequent_half_hour"], half["subsequent_minutes"]) == (0.6, 30)


def test_the_api_says_15_minutes_and_gives_no_half_hour_price():
    cell = {"raw": "$1.50 for 1st hr, $0.40 for sub. 15 mins", "first_hour": 1.5,
            "subsequent_price": 0.4, "subsequent_minutes": 15}
    rate = main.resolve_rate({"rates": {"weekday_1": cell}})
    assert rate.summary == "$1.50 first hour, then $0.40 per 15 min (weekday)"
    assert (rate.subsequent_half_hour, rate.subsequent_price, rate.subsequent_minutes) == (None, 0.4, 15)


@pytest.mark.parametrize(
    "when, now, first_hour",
    [
        (at(23, 17, 59), "$1.07 first hr", 1.07),
        (at(23, 18), "$2.14 per entry", 2.14),
        (at(18, 23), "$2.14 per entry", 2.14),  # Friday
        (at(24, 1), "$1.07 first hr", 1.07),
        (at(26, 13), None, None),  # Saturday
        (at(25, 13), None, None),  # Christmas Day, a Friday
    ],
)
def test_the_api_gives_the_price_in_force(when, now, first_hour):
    rate = main.resolve_rate({"rates": {"weekday_1": {"raw": J8[0]}, "weekday_2": {"raw": J8[1]}}}, at=when)
    assert (rate.now, rate.now_first_hour) == (now, first_hour)
    assert rate.weekday_other_raw == J8[1]
    assert rate.summary == (
        "12am-5.59pm: $1.07 first hour, then $0.32 per 15 min; Mon-Thu: 6pm-11.59pm: $2.14 per entry; "
        "Fri/Eve of PH: 6pm-2.59am: $2.14 per entry (weekday)"
    )


@pytest.mark.parametrize(
    "weekday, other, when, expected",
    [
        # "Aft 5pm" runs until the first price starts again.
        ("8am-5pm: $2.14 for 1st hr; $1.07 for sub. ½ hr.", "Aft 5pm: $3.53 per entry.", at(23, 3), "$3.53 per entry"),
        ("8am-5pm: $2.14 for 1st hr; $1.07 for sub. ½ hr.", "Aft 5pm: $3.53 per entry.", at(23, 8), "$2.14 first hr"),
        # Two evening prices in one cell.
        ("6am-6pm: $1 for 1st hr;  $0.40 for sub. ½ hr", "6pm-2am: $1.50 per entry; Aft 2am: $20 per entry", at(23, 1), "$1.50 per entry"),
        ("6am-6pm: $1 for 1st hr;  $0.40 for sub. ½ hr", "6pm-2am: $1.50 per entry; Aft 2am: $20 per entry", at(23, 3), "$20.00 per entry"),
        # 24-hour clock, a price with no hours, a price an hour.
        ("$0.80 / 30 mins", "1800-2200: $2.50 per entry. 2200-0700: $4.00 per entry", at(23, 12), "$1.60/hr"),
        ("$0.80 / 30 mins", "1800-2200: $2.50 per entry. 2200-0700: $4.00 per entry", at(23, 23), "$4.00 per entry"),
        # The first cell covers all day; the evening is the special case.
        ("Daily: $1.30 for 1st hr; $0.50 for sub. 15 mins", "6pm - 11.59pm: $2.50 per entry", at(23, 20), "$2.50 per entry"),
        # Friday differs from the other evenings, and keeps their hours.
        ("8am-5pm: $1.07 for 1st hr; $0.37 for sub. 10mins", "Mon-Thu: Aft 5pm: $2.50 per entry. Fri: $2.50 for 1st 2hrs; $0.37 for sub. 10 mins", at(18, 20), "$2.50 first 2 hrs"),
        # Free lunch hours inside the day price.
        ("7am-11.59am; 3pm-4.59pm: $2.14 for 1st 2hrs; $1.07 for sub. hr (Free parking between 12pm-2.59pm)", "Aft 5pm: $2.14 for 1st hr; $1.07 for sub. hr", at(23, 13), "Free"),
        # Valet parking is not the price of parking there.
        ("8am-5.59am :$2.20 for 1st hr; $0.55 for sub. 15 mins.", "6pm-5.59am: (Valet Parking Only) Valet Charge $4 per entry", at(23, 20), "$2.20 first hr"),
        # A slip for 7am: "7pm-6pm" is not read as 23 hours.
        ("7pm-6pm: $2.20 for 1st hr; $1.10 for sub. hr", "Aft 6pm: $2 per entry", at(23, 21), "$2.00 per entry"),
        # Closed: no price applies.
        ("7am-5pm: $2.50 per ½ hr", "5pm-10pm: $3 per entry (The car park closed at 10pm daily)", at(23, 23), None),
    ],
)
def test_the_right_weekday_price_for_the_time(weekday, other, when, expected):
    assert in_force(weekday, other, when) == expected


def test_two_prices_without_hours_are_both_shown_and_neither_is_picked():
    both = prices.weekday_prices("$1.00 per 30 mins", "$0.50 per 30 mins")
    assert str(both) == "$1.00 per 30 mins or $0.50 per 30 mins"
    assert both.at(at(23, 12)) is None


def test_saturdays_hours_date_the_same_two_weekday_prices():
    saturday = "0700-1700: $1.00 per 30 mins. 1700-0700: $0.50 per 30 mins"
    assert in_force("$1.00 per 30 mins", "$0.50 per 30 mins", at(23, 12), saturday) == "$2.00/hr"
    assert in_force("$1.00 per 30 mins", "$0.50 per 30 mins", at(23, 20), saturday) == "$1.00/hr"
    other = "0700-1700: $1.00 per 30 mins. 1700-0700: $0.80 per 30 mins"
    assert in_force("$1.00 per 30 mins", "$0.50 per 30 mins", at(23, 12), other) is None


def test_one_price_said_twice_is_one_price():
    assert prices.weekday_prices("$0.04 per min", "$0.04 per min") is None
    assert prices.weekday_prices("7am-12am: $1 for 1st hr", "7am-12am: $1 for 1st hr") is None
    assert prices.weekday_prices("$1.00 per entry", None) is None


def test_a_daily_cap_stays_in_the_words():
    text = "$6 for 1st hr; $1 for sub. hr; (Capped at $26 every 24hrs)"
    assert prices.said(text) == "$6.00 first hour, then $1.00 per hour (Capped at $26 every 24hrs)"
