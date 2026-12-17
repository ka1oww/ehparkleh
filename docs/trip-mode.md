# Trip mode: following one trip in the app

Trip mode is the in-app half of step 4. The driver taps Go, and the app follows the trip to that one car park: its live count, the forecast for the arrival time, and one early warning if the car park is likely to be full. The Dynamic Island and Lock Screen version (a Live Activity) comes after and needs the native iPhone app; it is not built yet.

The goal, from the plan: make sure there is a lot when the driver arrives, or warn early enough to pick another, without the driver having to do anything while driving.

## The four moments

1. **Go.** Go on a card, Confirm ah or Waze in the opened card starts a trip to that car park. The link still opens Google Maps or Waze for the directions, as before. The arrival time is estimated once, at Go, from the distance, the same way the forecast line on the card does it (see [`arrival-forecast.md`](arrival-forecast.md#arrival-time-version-1)). There is no location tracking. Tapping Go on another car park starts a new trip in its place.
2. **On the way.** A compact Trip panel shows the car park, its live count, and the forecast for the arrival time. On a phone it floats over the map under the search pill, and the results sheet stops below it so it stays in sight. On desktop it sits in the rail under the filter chips. The panel checks the trip about once a minute while the app is open, and at once when the driver comes back to the app if the last check is a minute old. A stripe on its left edge is green, amber or red by the forecast (thresholds below).
3. **Only if it matters.** If the forecast says nearly full and there is a better car park nearby, the panel shows one warning: "Likely full when you arrive", the other car park, its live lots and how far away it is. **Switch** moves the trip there and opens directions to it in the same app the trip started with. **Keep going** puts the warning away. A trip warns once at most: after the warning has been shown, it never comes back, and the app stops looking for alternatives. A warning still on screen is taken down if the forecast recovers or the offered car park fills up.
4. **It ends itself** 15 minutes after the expected arrival time, or when the driver taps **End**.

Inside the app there are no sounds, no vibrations and no repeated alerts. The one warning can also arrive as a notification while the driver is in Maps: see [Warnings while the app is closed](#warnings-while-the-app-is-closed).

## The outlook thresholds

The stripe and the word beside the forecast follow the forecast's median free lots at the arrival time:

| Forecast free lots on arrival | Outlook | Colour |
|---|---|---|
| 20 or more | Looking good | Green |
| 6 to 19 | Filling up | Amber |
| 5 or fewer | Nearly full (this is what can trigger the warning) | Red |

The served model's typical error is about 4.5 lots at 30 to 60 minutes ahead (3.53 and 4.57 lots mean absolute error on the December holdout). So 5 or fewer is within the error of none left, and 20 is several times the error.

With no forecast the panel shows the live count only, with a neutral stripe and no outlook line, and it never warns, however low the live count. That covers car parks the model does not cover (malls, URA, private, small or frozen HDB car parks), a car park with no live count, an arrival more than 100 minutes away (the forecast appears once the arrival is close enough), and the time after the expected arrival.

## The alternative

The alternative is chosen when the trip's own forecast is nearly full and the trip has not warned yet:

- the car parks within 500 m of the trip's car park, from the same `/api/carparks` call the check already makes;
- with a live count of 20 lots or more right now;
- not itself forecast to fall below 20 lots by the arrival time (one with no forecast, such as a mall, goes on its live count);
- the nearest of those wins. Ranking by forecast is out of scope.

If there is none, the panel turns red and the trip's one warning is a heads-up instead: "Likely full when you arrive. Car parks nearby are filling up too. Allow extra time to find a lot." **OK** puts it away. It counts as the trip's warning: an alternative that turns up later is not offered.

Switching keeps the arrival time, unless the drive from the old car park to the new one, estimated from now, would end later.

## What one check does

`frontend/src/trip.ts`, `checkTrip`:

1. `GET /api/carparks?lat=..&lon=..&radius=500`, centred on the trip's car park. This gives the trip's live count and the nearby car parks in one request.
2. When the car park has a live count and the arrival is within the forecast window, `GET /api/forecast` for it at the trip's arrival time.
3. Only when that says nearly full and the trip has not warned: one more `/api/forecast` call for up to 8 candidates at the same arrival time.

So a trip costs two small requests a minute, and at most one more, once. No backend change was needed. A failed check leaves the panel with what it last knew; the count's tag reads RECENT instead of LIVE once the last good reading is more than 3 minutes old.

## Warnings while the app is closed

A web page cannot run while the driver is in Maps, so the server watches the trip as well and sends the warning as a web push notification. It works on Android, on desktop browsers, and on an iPhone or iPad with EhParkLeh added to the Home Screen (iOS 16.4 or later). Everywhere else, and wherever notifications are refused, Trip mode works in the page exactly as above.

**Asking.** The first Go ever, on a phone that can receive notifications, holds the directions back for one card: "Warn me in Maps?", with **Turn on warnings** and **Not now**. Only Turn on warnings brings up the phone's own dialog; then the directions open. It never asks again. After Not now, a small **Warn me in Maps** link stays on the Trip panel. On an iPhone in a Safari tab the first Go instead says how to add EhParkLeh to the Home Screen. Where notifications are refused or impossible, the panel says "Warnings show only while EhParkLeh is open." Nothing is asked if the backend has no keys.

**Handing the trip over.** After Go, the app sends the trip to `PUT /api/trips/{id}`: the push subscription, the car park's id, the arrival time and the directions app. The id is random, made at Go. Nothing else is sent, and no location. The backend takes the car park's name and place from its own dataset. It accepts subscriptions only from the Apple, Google, Mozilla and Microsoft push services, refuses arrivals already past their end or more than 2 hours ahead, and holds at most 2,000 trips, and at most 20 for one client. A client is the last address in `X-Forwarded-For`, which is the one Render's proxy adds (the caller cannot set it), else the connection's own address. Drivers sharing one network address share the 20; past it the app falls back to in-page warnings. Trips live in the server's memory only; the app hands its trip back whenever it is opened with the trip unwarned. `DELETE /api/trips/{id}` takes it back on End, on a new Go, and as soon as the app shows the warning itself.

**The rule is the same.** `backend/trip_watch.py` checks every watched trip once a minute with the rule above: 5 or fewer forecast on arrival, then the nearest car park within 500 m with 20 or more live lots, not forecast to fall below 20. It reads the backend's own live counts and forecast, in process, so a watched trip costs no extra calls to data.gov.sg. It stays quiet when the live counts are more than 5 minutes old, when there is no forecast, and while the arrival is more than 100 minutes away.

**One warning per trip.** The notification is one of:

- *"Blk 246-256 Bishan St 22 likely full"*, *"Blk 246A Bishan St 22 has 134 lots, 79 m away. Tap to go there instead."* Tapping it switches the trip and opens directions to the other car park in the same app the trip started with, without opening EhParkLeh first where the phone allows it. Where it does not, EhParkLeh opens on one large "Open directions to ..." button. Ignoring it means keep going.
- *"Blk 246-256 Bishan St 22 likely full"*, *"Car parks nearby are filling up too. Allow extra time to find a lot."* when there is nothing better nearby. Tapping it opens the trip in EhParkLeh.

Once sent, the trip is dropped and its id is remembered until the trip would have ended, so handing it back cannot warn again. A forecast that recovers afterwards does not take the notification back. A push service that answers 404 or 410 (the phone unsubscribed) drops the trip; any other failure is tried again the next minute. The trip ends 15 minutes after the expected arrival on the server too.

**Keeping the app in step.** The service worker (`frontend/public/push-sw.js`, loaded into the generated one) shows the notification and leaves a record of it, and of the tap, in Cache Storage. When EhParkLeh is next opened, `useTrip` applies it: a tapped switch moves the trip, an untapped one shows the same offer on the panel, and a heads-up shows the same heads-up. Either way the trip has had its one warning, so the panel and the notification never disagree and never repeat.

**Setting it up.** The backend reads `VAPID_PUBLIC_KEY` and `VAPID_PRIVATE_KEY` (and optionally `VAPID_SUBJECT`); see the README, "Turn on web push". The frontend fetches the public key from `GET /api/push/key`.

**Still to try on a real iPhone.** Whether tapping a notification opens Google Maps or Waze straight away, and whether Driving Focus holds the notification back until the drive ends.

## Persistence

The trip is kept in `localStorage` under `ehparkleh:trip` (version 1): its random id, the car park, the directions app, the start and arrival times, the last reading, and the warning state. A trip stored before web push gets an id when it is read. It survives leaving the app for Maps or Waze and a reload. A stored trip that ended while the app was closed is cleared on the next open. The code is `frontend/src/trip.ts` (the logic) and `frontend/src/useTrip.ts` (the timers and storage), with the panel in `frontend/src/components/TripPanel.tsx`.

## Limits and next steps

- **No location tracking (v2).** The arrival time is a one-off estimate from the distance at Go, so a slow drive or a stop on the way makes the forecast's time wrong. The panel always names the time it is for. Version 2 could use the driver's position during a trip, behind a clear permission prompt.
- **The panel updates only while the app is open.** A web page cannot update itself while the driver is in Maps. The one warning can still arrive by notification (above), and the panel catches up the moment the app is opened again. Updates on the Lock Screen and Dynamic Island need the native Live Activity, which is the next part of step 4.
- **Starting a trip without opening the app** (share from Google Maps, Siri, a widget) is step 5.

## Screenshots

Phone (390 by 844), 16 Dec 2026 at about 10.25pm, live data from the deployed backend. Before, the app has no trip. After, a trip to Blk 514 Bishan St 13 is running, restored after a reload. The warning is real: the model forecast Blk 246-256 Bishan St 22 at 1 to 2 lots, and the app offered Blk 246A next door with 134 lots. Switched is the same trip after tapping Switch.

| | Light | Dark |
|---|---|---|
| Before | ![Before, light](screenshots/trip-mode/before-light.jpg) | ![Before, dark](screenshots/trip-mode/before-dark.jpg) |
| Trip panel | ![Trip, light](screenshots/trip-mode/after-light.jpg) | ![Trip, dark](screenshots/trip-mode/after-dark.jpg) |
| Warning | ![Warning, light](screenshots/trip-mode/warning-light.jpg) | ![Warning, dark](screenshots/trip-mode/warning-dark.jpg) |

| Switched (light) | Desktop rail (light) | Desktop rail (dark) |
|---|---|---|
| ![Switched](screenshots/trip-mode/switched-light.jpg) | ![Desktop, light](screenshots/trip-mode/desktop-trip-light.jpg) | ![Desktop, dark](screenshots/trip-mode/desktop-trip-dark.jpg) |
