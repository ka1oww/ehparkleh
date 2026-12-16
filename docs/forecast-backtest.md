# Arrival forecast: a backtest on a year of history

EhParkLeh shows the live lot count. A driver 30 minutes away really wants the count when they arrive. This note asks whether that count can be forecast better than by assuming it stays the same, using one year of public history. The app now shows this model's forecast on each HDB card; how it is served is in [`arrival-forecast.md`](arrival-forecast.md).

## Bottom line

Over 317 test days (February to mid-December 2026), across 1,770 HDB carparks, with one forecast for every carpark every 15 minutes:

| Mean absolute error, free lots | 30 minutes ahead | 60 minutes ahead |
|---|---|---|
| Same as now (what the app shows today) | 5.64 | 9.71 |
| Same time last week | 13.07 | 13.06 |
| Now plus last week's change | 4.86 (14 % lower) | 6.36 (34 % lower) |
| **Model, median** | **3.70 (34 % lower)** | **4.82 (50 % lower)** |

1. **The first model halves the error one hour ahead.** It beats the best naive baseline in every one of the 11 test months, at both horizons, by 22 to 26 % at 30 minutes and 22 to 27 % at 60 minutes.
2. **Its 80 % range is calibrated.** The truth fell inside the 10th to 90th percentile range 80.6 % of the time at 30 minutes and 80.2 % at 60 minutes, and between 78.2 % and 81.3 % in every month. The range is 11 lots wide on average at 30 minutes and 15 lots at 60 minutes.
3. **Public holidays break the weekly baselines, and the model holds up.** On arrivals that fall on a public holiday, "now plus last week's change" is worse than the live count (8.98 against 7.47 lots at 60 minutes), because last week was an ordinary day. The model, which knows the day is a holiday, stays ahead (5.77), and its range still holds the truth 79.5 % of the time.
4. **Warning of a full carpark is the hard part.** A carpark showing 10 or more free lots that has 2 or fewer on arrival is rare and abrupt. The range-based rule, "warn when the model's 10th percentile is 2 or fewer", catches 51 % of those cases one hour ahead, and 31 % of its warnings come true. That beats "now plus last week's change" on both counts (33 % caught, 25 % true), but most warnings are still false alarms. Where to set the warning is a product choice, not settled here.

These numbers match the four-week scout check that came before this work (hourly data, 16 Nov to 13 Dec 2026): it found 9.84 lots for "same as now" and 6.39 for "now plus last week's change" one hour ahead, against 9.71 and 6.36 here.

## Results

All four methods are scored on exactly the same forecasts. "Tight" means under 25 % of lots free on arrival. "Week after holiday" means the same day last week was a public holiday, so "last week" is misleading. The last column compares each method's error on all forecasts with "same as now".

Surprises and warnings are counted once per forecast, and there is one forecast per carpark every 15 minutes. So one carpark filling up over half an hour counts as two surprises, and "a day" rates are per day of forecasts across all 1,770 carparks, not distinct events. The December 2026 fold covers 1 to 14 December only.

### 30 minutes ahead (317 test days, 52,066,001 forecasts per method)

Mean absolute error, free lots:

| Method | All | Tight | Holiday arrival | Week after holiday | Ordinary days | Change vs same as now |
|---|---|---|---|---|---|---|
| Same as now | 5.64 | 3.52 | 4.61 | 5.66 | 5.68 | +0 % |
| Same time last week | 13.07 | 11.07 | 27.51 | 26.81 | 11.92 | +132 % |
| Now plus last week's change | 4.86 | 3.53 | 5.99 | 5.94 | 4.77 | -14 % |
| Model (median) | 3.70 | 2.85 | 4.03 | 3.89 | 3.67 | -34 % |

Surprises (10+ free now, 2 or fewer on arrival): 60,766, about 192 a day.

| Warning rule | Catch rate | Warnings a day | Warnings that came true |
|---|---|---|---|
| Same as now is 5 or fewer | 0 % | 0 | - |
| Same time last week is 5 or fewer | 46 % | 1479 | 6 % |
| Now plus last week's change is 5 or fewer | 24 % | 273 | 17 % |
| Model (median) is 5 or fewer | 5 % | 19 | 48 % |
| Model 10th percentile is 2 or fewer | 34 % | 259 | 25 % |

Model 80 % range (10th to 90th percentile):

| | All | Tight | Holiday arrival | Week after holiday | Ordinary days |
|---|---|---|---|---|---|
| Truth inside | 80.6 % | 84.3 % | 80.3 % | 80.4 % | 80.7 % |
| Below 10th percentile | 9.6 % | 10.2 % | 9.5 % | 9.6 % | 9.6 % |
| Above 90th percentile | 9.7 % | 5.5 % | 10.2 % | 10.0 % | 9.7 % |
| Mean width, lots | 11.4 | 7.8 | 12.3 | 12.0 | 11.3 |

By test month (mean absolute error):

| Month | Public holidays | Same as now | Same time last week | Now plus last week's change | Model | 80 % range holds truth |
|---|---|---|---|---|---|---|
| 2026-02 | Chinese New Year (17 Feb), Chinese New Year (18 Feb) | 5.80 | 20.15 | 5.41 | 3.99 | 79.7 % |
| 2026-03 | Hari Raya Puasa (21 Mar) | 5.73 | 13.94 | 4.93 | 3.79 | 80.4 % |
| 2026-04 | Good Friday (3 Apr) | 5.74 | 13.08 | 4.81 | 3.74 | 81.1 % |
| 2026-05 | Labour Day (1 May), Hari Raya Haji (27 May), Vesak Day (31 May) | 5.62 | 14.38 | 4.88 | 3.72 | 81.3 % |
| 2026-06 | Vesak Day (Observed) (1 Jun) | 5.46 | 14.00 | 4.80 | 3.58 | 81.1 % |
| 2026-07 | - | 5.77 | 11.69 | 4.74 | 3.62 | 80.1 % |
| 2026-08 | National Day (9 Aug), National Day (Observed) (10 Aug) | 5.67 | 13.08 | 4.85 | 3.68 | 80.5 % |
| 2026-09 | - | 5.65 | 10.94 | 4.75 | 3.67 | 80.5 % |
| 2026-10 | - | 5.67 | 10.27 | 4.79 | 3.66 | 80.9 % |
| 2026-11 | Deepavali (8 Nov), Deepavali (Observed) (9 Nov) | 5.47 | 11.33 | 4.79 | 3.61 | 80.4 % |
| 2026-12 | - | 5.30 | 9.96 | 4.62 | 3.55 | 81.1 % |

### 60 minutes ahead (317 test days, 51,958,646 forecasts per method)

Mean absolute error, free lots:

| Method | All | Tight | Holiday arrival | Week after holiday | Ordinary days | Change vs same as now |
|---|---|---|---|---|---|---|
| Same as now | 9.71 | 5.46 | 7.47 | 9.70 | 9.80 | +0 % |
| Same time last week | 13.06 | 11.08 | 27.57 | 26.81 | 11.91 | +34 % |
| Now plus last week's change | 6.36 | 4.50 | 8.98 | 8.89 | 6.15 | -34 % |
| Model (median) | 4.82 | 3.71 | 5.77 | 5.34 | 4.76 | -50 % |

Surprises (10+ free now, 2 or fewer on arrival): 119,893, about 379 a day.

| Warning rule | Catch rate | Warnings a day | Warnings that came true |
|---|---|---|---|
| Same as now is 5 or fewer | 0 % | 0 | - |
| Same time last week is 5 or fewer | 53 % | 1615 | 12 % |
| Now plus last week's change is 5 or fewer | 33 % | 498 | 25 % |
| Model (median) is 5 or fewer | 17 % | 125 | 51 % |
| Model 10th percentile is 2 or fewer | 51 % | 610 | 31 % |

Model 80 % range (10th to 90th percentile):

| | All | Tight | Holiday arrival | Week after holiday | Ordinary days |
|---|---|---|---|---|---|
| Truth inside | 80.2 % | 82.6 % | 79.5 % | 79.6 % | 80.2 % |
| Below 10th percentile | 9.8 % | 12.2 % | 9.9 % | 10.2 % | 9.8 % |
| Above 90th percentile | 10.0 % | 5.2 % | 10.6 % | 10.2 % | 9.9 % |
| Mean width, lots | 14.9 | 10.2 | 17.4 | 16.3 | 14.8 |

By test month (mean absolute error):

| Month | Public holidays | Same as now | Same time last week | Now plus last week's change | Model | 80 % range holds truth |
|---|---|---|---|---|---|---|
| 2026-02 | Chinese New Year (17 Feb), Chinese New Year (18 Feb) | 9.87 | 20.15 | 7.54 | 5.49 | 78.2 % |
| 2026-03 | Hari Raya Puasa (21 Mar) | 9.81 | 13.94 | 6.44 | 5.02 | 79.9 % |
| 2026-04 | Good Friday (3 Apr) | 9.88 | 13.07 | 6.28 | 4.74 | 80.6 % |
| 2026-05 | Labour Day (1 May), Hari Raya Haji (27 May), Vesak Day (31 May) | 9.60 | 14.38 | 6.42 | 4.81 | 81.0 % |
| 2026-06 | Vesak Day (Observed) (1 Jun) | 9.41 | 13.99 | 6.35 | 4.73 | 80.7 % |
| 2026-07 | - | 9.98 | 11.68 | 6.09 | 4.67 | 80.1 % |
| 2026-08 | National Day (9 Aug), National Day (Observed) (10 Aug) | 9.79 | 13.07 | 6.33 | 4.78 | 80.2 % |
| 2026-09 | - | 9.82 | 10.94 | 6.14 | 4.74 | 80.4 % |
| 2026-10 | - | 9.78 | 10.26 | 6.12 | 4.69 | 80.3 % |
| 2026-11 | Deepavali (8 Nov), Deepavali (Observed) (9 Nov) | 9.46 | 11.32 | 6.26 | 4.70 | 80.2 % |
| 2026-12 | - | 9.14 | 9.96 | 5.89 | 4.52 | 80.8 % |

## How it was run

**Data.** `forecast/backfill.py fetch` asked the public data.gov.sg feed for one snapshot every 15 minutes, from Mon 15 Dec 2025 00:00 to Mon 14 Dec 2026 23:45 (Singapore time): 35,040 slots. This is the same feed the app reads live (`/v1/transport/carpark-availability`), with its `date_time` parameter. The script kept car lots (`lot_type` C) only. Requests started at most once a second, three at a time, with exponential backoff on failure. It fetched every :00 slot first, then every :30, then :15 and :45, so a run that stops early still holds an evenly spaced history. The run took about 10 hours. 35,039 slots came back, with no request errors. One slot (17 May 2026, 04:00) was empty in the feed itself. The result is 69.9 million rows.

**Cleaning** (`forecast/features.py`). A reading is dropped in two cases:

- the snapshot the feed returned is more than 5 minutes older than its slot;
- the carpark's own reading is more than an hour old, because a frozen sensor repeats an old count.

A carpark is kept when all three hold:

- its median capacity is at least 20 lots;
- its count takes at least 4 different values;
- it has readings in at least half of the slots.

1,770 carparks pass.

**Methods.** Each method is scored only where the live count, the count on arrival, and both counts one week earlier are known.

- *Same as now*: the live count. This is what the app shows a driver today.
- *Same time last week*: the count at the arrival time, one week earlier.
- *Now plus last week's change*: the live count, plus how much the count moved over the same stretch one week earlier.
- *Model*: scikit-learn's `HistGradientBoostingRegressor` with quantile loss. There is one model each for the 10th, 50th and 90th percentile, and each predicts the change in free lots as a share of capacity, so one model serves carparks of every size. Its median is the point forecast. Its inputs:
  - the free share now, and capacity;
  - the change over the last 15, 30, 60 and 120 minutes;
  - the change over the same stretch one day, one week and two weeks earlier;
  - the free share at the arrival time last week;
  - the arrival hour and day of the week;
  - whether the arrival day, or the same day last week, was a public holiday.

  Settings: 300 iterations, learning rate 0.08, 63 leaves, at least 200 rows a leaf. They are not tuned.

**Walk-forward, no look-ahead** (`forecast/backtest.py`). Each calendar month from February 2026 is one test fold. The model for a fold is trained on 600,000 forecasts, sampled at random from all earlier data whose truth (origin plus horizon) was already known before the month began. Nothing from the test month, or after it, reaches training. Every input to a forecast made at time *t* reads only readings at or before *t*. The tests in `forecast/tests/` check both rules:

- one scrambles every reading after the forecast time and confirms no model input moves;
- another confirms that the latest training target is strictly before the first test slot.

**Metrics.**

- *Mean absolute error*, in lots.
- *Surprises*: the carpark showed 10 or more free lots when the forecast was made, and had 2 or fewer on arrival. A method *warns* when its forecast is 5 or fewer, or, for the range rule, when the model's 10th percentile is 2 or fewer. The *catch rate* is the share of surprises warned about. A method can catch more simply by warning more, so the tables also give warnings a day and the share of warnings that came true.
- *80 % range calibration*: how often the truth fell between the model's 10th and 90th percentiles. A calibrated range holds it about 80 % of the time, with about 10 % below and 10 % above.
- *Public holidays* come from the Ministry of Manpower lists on data.gov.sg (`forecast/sg_public_holidays.csv`), with observed Mondays included. The test months hold 12 holiday dates, about 1.95 million forecasts at each horizon.

## Honest limits

- **HDB only.** The history covers the roughly 2,000 HDB carparks in the data.gov.sg feed. Malls and URA carparks, whose live counts come from LTA DataMall, have no public history here and are not forecast.
- **One year, one region of time.** Every holiday appears once, and Chinese New Year falls in the first test month, when the model had only seven weeks of history and had never seen a Chinese New Year. The holiday results rest on 12 days. They show the model is not thrown by holidays, not that it understands them.
- **A first model, not a tuned one.** It has one set of settings and no weather, school holidays or events. It is trained on a sample of 600,000 forecasts per fold, with one random seed. The gap to the baselines is large and steady from month to month, so tuning would change the size of the win, not whether there is one.
- **Warnings are not solved.** No rule here catches most surprises without many false alarms. The warning threshold (5 lots, or a 10th percentile of 2) was fixed in advance, not chosen from the cost of a false alarm against a missed full carpark.
- **Calibration is overall, not per carpark.** The range holds the truth about 80 % of the time across all carparks and months. Single carparks may be better or worse calibrated. At tight moments the truth falls below the range more often (12 % at 60 minutes) than above it (5 %), so the range is a little optimistic there. That slice is chosen by its outcome, so it is not expected to hold exactly 80 %.
- **Carpark selection uses the whole year.** Which carparks count as live (enough readings, changing counts) is decided from the full year, which a live system would not know in advance. The same carparks are scored for every method, and the rule feeds no model input.
- **The truth is the feed.** A carpark whose sensor is wrong but not frozen is scored against its own wrong count.
- **Snapshots, not arrivals.** Forecasts are made at fixed 15-minute slots (about 36 seconds past each quarter hour, when the feed publishes). A real driver's arrival time is uncertain too, and that uncertainty is not included.

## Reproduce

The full history is a 416 MB Parquet file, too large for the repository, so it is not committed and is kept outside it. Rebuild it (about 10 hours at one request a second), then rerun the backtest (about 30 minutes and 5 GB of memory on an 11-core laptop):

```sh
python3 -m venv .venv && .venv/bin/pip install -r forecast/requirements.txt
.venv/bin/python forecast/backfill.py fetch --start 2025-12-15 --end 2026-12-15 --step 15 --out ~/ehparkleh-history
.venv/bin/python forecast/backfill.py consolidate --out ~/ehparkleh-history --to ~/ehparkleh-history/history.parquet
.venv/bin/python -m forecast.backtest --data ~/ehparkleh-history/history.parquet --out ~/ehparkleh-history/backtest
```

`fetch` can be stopped and rerun: it skips every slot already stored. The backtest writes `results.json` and the `results.md` tables reproduced above.

`forecast/tests/fixtures/sample_history.parquet` (144 KB) is a real slice of the same history: 12 carparks from 15 Dec 2025 to 25 Jan 2026, every 15 minutes. Six are the carparks with the most readings of 2 or fewer free lots in that window, and six were picked at random. The test suite runs the whole pipeline on it:

```sh
.venv/bin/python -m pytest forecast/tests -q
```
