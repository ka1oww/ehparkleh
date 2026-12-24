# Arrival forecast: the line on the card

Each HDB card can show one more line under its live count: **About 358 at 5.40pm**, tagged FORECAST. It is the number of free lots the model expects when the driver gets there. The live count stays the big number; the forecast is never shown as live, and where there is no forecast the line is not there at all.

This note covers how the line is made. How good the model is, and why it is worth showing, is in [`forecast-backtest.md`](forecast-backtest.md).

## What the driver sees, and when

1. A search returns the cards with their live counts at once. The forecast does not hold them up.
2. For every HDB card with a live count, the app estimates the arrival time **once**, from the distance (below), and asks the backend for the forecast at that time.
3. The line appears when the answer comes back. It reads the model's median, rounded to whole lots, and the arrival time rounded to 5 minutes.

No line is shown when:

- the carpark is not an HDB carpark in the data.gov.sg feed (malls, URA street parking, private carparks), so there is no history for it;
- the model excludes it (fewer than 20 lots, a frozen count, or too little history in the year it learnt from);
- it has no usable live count right now;
- the estimated trip is more than 100 minutes, so the rounded arrival stays inside the two-hour limit from the latest live snapshot;
- the backend, the model or the feed history is unavailable, or the answer does not come back within 30 seconds.

## The order of the list

"Best bet first" (`frontend/src/bestBet.ts`) lists carparks with lots free, then ones with no live count, then FULL ones, each nearest first. Among those with lots free, a carpark moves down when it is **nearly full** now, or may be on arrival, and another one **close by** has **plenty** of lots. It goes just below the nearest such carpark. With none, the nearest still comes first.

| Word | Meaning |
|---|---|
| Nearly full | 5 lots or fewer, or 10 or fewer in a carpark of 100 lots or more. Either the live count or the forecast is enough. |
| Close by | At most 150 m further from the searched place. |
| Plenty | 20 lots or more now, and in the forecast when there is one. |

With no forecast, or one that is malformed or past, only the live count is used. The forecast can be wrong, so it only changes the order inside the group with lots free: a carpark with no data, or one that is FULL, never moves above one with room.

The levels come from 1,770 carparks on the 44 evenings from 1 November to 14 December 2026, with the lower of the live count and the forecast compared with the lots really there 30 and 60 minutes later:

| Lots | Chance of 2 or fewer on arrival, under 100 lots | 100 lots or more |
|---|---|---|
| 3 to 5 | 24 % | 38 % |
| 6 to 10 | 7 % | 23 % |
| 11 to 15 | 2 % | 7 % |
| 20 to 29 | 0.4 % | 1.4 % |

They were then checked on the nine evenings from 15 to 23 December, which neither the model nor the choice of levels had seen: 400 places, 43,200 lists. The first carpark changed in 1.8 % of them. Where it did, the old first choice had 2 lots or fewer on arrival 52 % of the time, and the new one 0.4 %, for a median 60 m more. About one in three of the carparks moved down still had more than 5 lots.

The forecasts arrive a moment after the live counts, so the list can reorder once then. That happened in 2.6 % of the lists, and moved the first carpark in 0.25 %. The list does not reorder by itself later, when a forecast's time passes.

## Arrival time, version 1

`frontend/src/arrival.ts`: 5 minutes to set off and find the entrance, plus 2.6 minutes for every kilometre of straight-line distance (roads run about 1.3 times the straight line, at about 30 km/h in town), rounded up to the next 5 minutes. The distance is from the driver's last **Near me** fix when there is one, otherwise from the searched place. The app does not track location: it uses the one fix the driver asked for. [Trip mode](trip-mode.md) estimates a trip's arrival the same way, once, at Go. A live arrival time from the driver's position during a trip is a later step.

## The backend: `GET /api/forecast`

```
GET /api/forecast?carpark=BE3&carpark=BE4&arrive=2026-12-16T17:38:00%2B08:00
```

```json
{
  "origin": "2026-12-16T16:35:00+08:00",
  "at": "2026-12-16T17:40:00+08:00",
  "forecasts": [
    {"carpark": "BE3", "lots_available": 143, "p10": 134, "p90": 151, "at": "2026-12-16T17:40:00+08:00"}
  ],
  "unavailable": [{"carpark": "BE4", "reason": "no_live_reading"}],
  "model_version": 1,
  "history_to": "2026-12-14 23:45:00"
}
```

- `carpark` is the card id, repeated, up to 60. `arrive` is ISO 8601; without an offset it is Singapore time. It is rounded to 5 minutes and must be within two hours of the latest live snapshot (`origin`).
- `lots_available` is the median. `p10` and `p90` are the 80 % range.
- `unavailable` lists carparks with no forecast: `not_modelled` or `no_live_reading`. They get no number.
- `503` when the model is not loaded or the history cannot be fetched. `422` for an arrival time in the past or too far ahead.

### The model it serves

`backend/forecast_model/` holds the model: `model.npz` (1.1 MB, the trees as numpy arrays) and `meta.json` (inputs, the 1,770 carparks, public holidays, settings, and its own holdout check). The backend evaluates the trees with numpy alone (`backend/forecast_core.py`), so it carries no scikit-learn or pandas, and the year of history is never deployed.

It is the backtest's model with one more input, the horizon in minutes, so one model serves any arrival time from 15 to 120 minutes ahead. The features, quantile loss and settings are the backtest's. It was trained on the whole year (15 Dec 2025 to 14 Dec 2026), 200,000 forecasts for each of the horizons 15, 30, ... 120 minutes.

Before the final fit, `forecast/serving.py` checks the same recipe on the last two weeks of history (1 to 14 Dec 2026), training only on truth known before 1 Dec:

| Mean absolute error, free lots | 30 minutes ahead | 60 minutes ahead |
|---|---|---|
| Same as now | 5.32 | 9.18 |
| Now plus last week's change | 4.61 | 5.87 |
| **Served model, median** | **3.53** | **4.57** |
| 80 % range holds the truth | 80.8 % | 81.1 % |
| *Backtest's per-horizon model, December fold* | *3.55* | *4.52* |

So one model for every horizon does as well as the backtest's separate 30- and 60-minute models on the same days.

`forecast/tests/test_serving.py` holds the serving code to the training code: the backend's features are identical to `forecast/features.py`'s for the same readings, it cleans a feed snapshot exactly as the backtest cleaned its history, and its tree walker predicts exactly what scikit-learn predicts.

### Recent history, from the public feed

The model reads 11 snapshots for a forecast: now, 15, 30, 60 and 120 minutes ago, and both the start and the arrival time one day, one week and two weeks earlier. The backend fetches them from the same keyless data.gov.sg feed the app already reads, which answers for any past time (`date_time`). `backend/arrival_forecast.py`:

- caches snapshots in memory; a past snapshot never changes, so each is fetched once;
- puts every forecast origin and arrival on a 5-minute grid, so all requests in the same 5 minutes share snapshots;
- starts at most one feed request a second, three at a time, as the backfill did, and does not retry a failed slot for a minute;
- fetches the 8 snapshots tied to "now" in the background on every `/health` ping (the keep-warm), so a driver's first forecast waits only for the 3 tied to their own arrival time, about 3 seconds; after that a forecast takes milliseconds.

A snapshot is cleaned as the backtest cleaned its history: a reading is dropped when the feed's snapshot is more than 5 minutes older than the slot, or when the carpark's own reading is more than an hour old.

## Retraining

The history file is not in the repository (416 MB). With it rebuilt as in [`forecast-backtest.md`](forecast-backtest.md#reproduce):

```sh
.venv/bin/python -m forecast.serving --data ~/ehparkleh-history/history.parquet --out backend/forecast_model
```

It runs the holdout check, retrains on everything and rewrites both files, in about 4 minutes. The public holiday list (`forecast/sg_public_holidays.csv`, to the end of 2027) is copied into `meta.json`, so a new year's holidays need a retrain.

## Limits

- **Distance, not traffic.** The arrival time ignores traffic and road layout. A wrong arrival time gives a forecast for the wrong time; the line names the time it is for.
- **A searched place is not the driver.** Without a Near me fix, the distance is from the searched place, which is right when the driver is there and too short when they are planning from elsewhere.
- **The model is fixed.** It learnt from 2025 to 2026 and does not update itself. Its holiday list ends with 2027.
- **HDB only**, as in the backtest.

## Screenshots

Bishan, 500 m, on a phone, 16 Dec 2026 at 8.32pm, with live data. Before, the card has only the live count; after, the forecast line sits under it.

| | Light | Dark |
|---|---|---|
| Before | ![Before, light](screenshots/forecast-card/before-light.jpg) | ![Before, dark](screenshots/forecast-card/before-dark.jpg) |
| After | ![After, light](screenshots/forecast-card/after-light.jpg) | ![After, dark](screenshots/forecast-card/after-dark.jpg) |
