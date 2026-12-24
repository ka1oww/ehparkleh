# EhParkLeh

I built EhParkLeh to find a car park in Singapore. Search a destination or use Near me, then compare nearby car parks by availability, rates, rules, and amenities on a map.

[Open the live app](https://ehparkleh.vercel.app).

## Data pipeline

The current dataset contains **3,520 carparks** tagged across seven sources: HDB, URA, Google, OSM, LTA, OneMotoring, and manual. A carpark can carry more than one source tag. The build records **4,465 dedupe merges**, then voids **65** records inside restricted areas, **90** outside Singapore, and **93** non-car-parking POIs. It then folds **46** Google copies of HDB car parks into the HDB record. These figures are from [`backend/enrich/STATS.md`](backend/enrich/STATS.md).

```text
HDB + URA + Google + OSM + LTA + OneMotoring + manual
                            |
                  normalise and geocode
                            v
                 spatial and name deduplication
                            v
      apply restricted, boundary, and non-parking exclusions
                            v
             attach amenities, classify, and resolve rates
                            v
                 carparks_enriched.json
```

HDB and URA form the government spine. Google discovers additional locations. OSM corroborates records during deduplication and supplies a separate on-demand parking layer. LTA supplies rate and EV data, OneMotoring supplies indicative commercial rates, and manual entries cover hand-verified rates.

`fetch_gov.py` downloads HDB, URA, and LTA data. The crawlers collect Google, OSM, EV, OneMotoring, and geofence data. `build_enriched.py` preserves government IDs, folds Google and OSM records into existing records within 90 metres, or within 150 metres when names match, folds a Google pin named by an HDB car park number ("C5 (Surface Car Park)") into that car park, applies the restricted, boundary, and non-parking exclusions, attaches amenity flags, classifies records, resolves rates, and writes `carparks_enriched.json` and `STATS.md`.

Rates are attached in order: matched LTA rates, HDB/URA standard rates for eligible government car parks, OneMotoring indicative rates, then hand-curated indicative rates. Therefore the pipeline marks guide and manual rates as indicative. HDB car parks take the HDB standard rate or none.

A rate row matches a listing by name. When one name sits inside the other, whole words must match and the shorter name must start the longer one (or a part of it) and identify a place, so "Central" does not price "Alexandra Central Mall" (`names_same_place` in `build_enriched.py`). Similar spelling is never enough: Middle Road does not take Neil Road's price. What only a person can confirm is in `enrich/checked_listings.json`, with the reason and date for each entry: Google pins more than 150 metres from the HDB car park they copy, LTA prices for listings under another name (shown as "2018 price"), and car parks an official page says are free. An HDB car park with no short-term parking and no rate reads "Season parking only".

Standalone OSM records are dropped from the served dataset because they produced construction-site and private noise. OSM still corroborates during deduplication, and `/api/parking/osm` supplies on-demand OSM parking at search time for unfiltered searches. That endpoint suppresses any live pin within the same 90-metre proximity radius the build merges at, reusing the build's own constant, so a carpark already in the served dataset is never pinned twice. While any category or amenity filter is active, the frontend excludes that unverified OSM layer from the list, map, and nearby count because OSM entries do not carry the data needed to verify those filters.

### Restricted areas

Parking inside an army camp, air or naval base, or prison exists but no driver can use it, and routing to one sends the driver to a guarded gate. [`backend/restricted.py`](backend/restricted.py) holds the single definition of restricted land. The build, the static dataset as `/api/carparks` serves it, and the live `/api/parking/osm` layer all filter through it, so none of the three can disagree — including when a deploy falls back to the unenriched `carparks_geocoded.json`, which never passed through the build's own void. It unions two polygon sources: URA Master Plan `SPECIAL USE` parcels from data.gov.sg (`crawl_restricted.py`), which are authoritative for MINDEF and SAF land, and OpenStreetMap `landuse=military`, `military=*` and `amenity=prison` areas (`crawl_military.py`), which cover the Home Team and police sites URA zones differently. Loading fails closed: a missing or truncated polygon set aborts the build and the boot rather than quietly filtering nothing.

Run the enrichment pipeline from `backend/` with the virtual environment active:

```bash
python enrich/fetch_gov.py
python enrich/crawl_google.py       # needs GOOGLE_PLACES_API_KEY
python enrich/crawl_osm.py
python enrich/crawl_ev.py           # needs LTA_DATAMALL_KEY
python enrich/crawl_onemotoring.py
python enrich/crawl_military.py
python enrich/crawl_restricted.py
python enrich/crawl_central_area.py
python enrich/crawl_sg_boundary.py
python enrich/build_enriched.py
```

## Honest data

Availability and EV status use stale-while-revalidate caches with a default 60-second freshness window. A fresh snapshot returns immediately. An expired last-good snapshot also returns immediately while one single-flight background refresh runs for that feed. Concurrent requests share that refresh. A failed refresh keeps the last good snapshot.

The backend sends cache state and freshness deadlines in response headers. The frontend labels values **Live** within the freshness window, **Recent** for two minutes after expiry, and **Saved** after that or while it shows retained or offline results. Hence the app never presents aged data as Live. `/api/carparks` responses use `no-store`, and saved results are labelled explicitly.

## Features

- Search by destination or Near me. Location permission is requested only when Near me is tapped.
- Address lookup failures are labelled and retryable instead of appearing as no matches; a valid search with no results stays neutral.
- Main carpark results do not wait for the supplemental OpenStreetMap layer and remain available with a quiet notice when that layer fails.
- Filter by HDB, malls, street, or private car parks, then narrow by free Sunday and public holiday parking, available lots, EV charging, car wash, or radius. Live lot counts come from data.gov.sg for HDB car parks and, when `LTA_DATAMALL_KEY` is set, from LTA DataMall for the URA car parks it reports and the Orchard, Marina, HarbourFront and Jurong Lake District malls. A mall is matched to a listed car park by name within 300 metres; a mall with no listed car park (ION Orchard, Paragon or JEM, for example) gets a card of its own, with its live count and no rate. Mall counts carry no total, so their board shows lots free without "of N". The available-lots filter drops a car park only when its count is known to be zero; an uncounted car park stays in the results and its card carries a **No live data** chip.
- Show resolved rates, parsed free-parking rules, lot counts, EV connector counts, and self-service car wash operators. EV site flags come from LTA DataMall, each charging site attributed to its single nearest car park within 75 metres, with live connector counts when the feed is configured. Car wash flags come from Beaver and QE Car Care published lists.
- Live OSM parking entries are shown for unfiltered searches; they are hidden from the list, map, and nearby count whenever a filter is active because they do not carry the filter data needed to verify a match.
- Cluster dense map markers, frame a new result set, and preserve manual map movement when availability refreshes or the supplemental OSM layer lands later. Selecting a card opens its map popup, which carries the same number as the list card.
- On phone widths the map fills the screen, with filters floating over it as one chip row (All, HDB, Has lots, EV, Malls) and the rest behind a Filters button. Results sit in a draggable pull-up sheet (half, full list, or full map). Each card leads with the live lot count as a large number, tagged LIVE (lit, with a green dot), RECENT or SAVED; its second line is the distance and one short price such as $1.20/hr (the one in force now where a car park has two weekday prices, or "Season parking only"), with the full rate, Share and Waze appearing once a card is opened. Results default to "best bet first": car parks with live lots come before ones with no data, and one that is nearly full, or may be on arrival, sits below one close by with plenty of lots ([how](docs/arrival-forecast.md#the-order-of-the-list)). HDB cards add a forecast line under the live count, such as "About 358 at 5.40pm", always tagged FORECAST: the free lots the model expects when you arrive, with the arrival time estimated once from the distance. Where there is no forecast, the line is not shown. On desktop the map fills the window and the search, filters and results float over it as a translucent liquid-glass rail (a smoked night glass in dark mode), using the same cards as the phone sheet.
- Trip mode: Go on a card (or Confirm ah, or Waze) still opens the directions, and also starts a trip to that car park. A compact panel follows it: the live count, the forecast for the arrival time, and a stripe that turns green, amber or red as that forecast falls. It refreshes about once a minute while the app is open, survives leaving for Maps and a reload, and ends itself 15 minutes after the expected arrival or on End. If the car park is forecast to be nearly full, it offers one nearby car park with live lots, once per trip; one tap switches the trip and opens directions there. With nothing better nearby, it gives one heads-up that car parks nearby are filling up too. Where the phone allows notifications (an iPhone needs EhParkLeh on its Home Screen, iOS 16.4 or later), the server watches the trip too and sends that one warning as a notification while the driver is in Maps; tapping it switches the trip and opens directions to the other car park. How it works is in [`docs/trip-mode.md`](docs/trip-mode.md).
- Telegram bot: send it a place, a postcode, a pin, a Google Maps link or a voice note and it answers with the best 3 car parks nearby, their live lots and a forecast dot, with details, Google Maps and Waze a tap away. With live location on, it watches the trip and sends Trip mode's one warning. Setup is under Deployment, how it works in [`docs/telegram-bot.md`](docs/telegram-bot.md).
- Tools for AI assistants: a read-only MCP server at `/mcp` lets Claude or ChatGPT answer a parking question from the same data, saying whether each count is Live, Recent or Saved. How to connect, and its limits, are in [`docs/agent-tools.md`](docs/agent-tools.md).
- Keep recent searches, saved favourites, shareable result URLs, and the last results for offline use. The app is an installable PWA with iOS and Android wrappers through Capacitor.

EhParkLeh finds parking. It does not handle payment, booking, or accounts.

## Arrival forecast

The app shows the live lot count, and for HDB car parks a forecast of the count on arrival. [`forecast/`](forecast/) holds the research behind it: a backfill of a year of data.gov.sg history, and a walk-forward backtest of naive baselines against a first model, 30 and 60 minutes ahead. Results and limits are in [`docs/forecast-backtest.md`](docs/forecast-backtest.md). The backend serves that model live through `/api/forecast`; how, and when a card shows no forecast, is in [`docs/arrival-forecast.md`](docs/arrival-forecast.md).

## Run locally

### Backend

```bash
cd backend
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
uvicorn main:app --reload --port 8000
```

The API runs at `http://localhost:8000`. `data.gov.sg` is keyless. The committed `carparks_enriched.json` serves the static dataset. Set `LTA_DATAMALL_KEY` in `backend/.env` to add live EV connector counts and live URA and mall lot counts. Place search (`/api/geocode` and `/api/suggestions`) needs a free OneMap account: set `ONEMAP_EMAIL` and `ONEMAP_PASSWORD` in `backend/.env`, or it answers 503 and the app says place search is down while Near me keeps working.

### Frontend

```bash
cd frontend
npm install
VITE_API_BASE=http://localhost:8000 npm run dev
```

The dev server runs at `http://localhost:5173`. Run the local checks with `npm run lint`, `npm run typecheck`, `npm run test`, and `npm run build` from `frontend/`, or `python -m pytest` from `backend/`. Run `python scripts/test_keep_warm_workflow.py` from the repository root to check the keep-warm workflow contract, or `python scripts/test_deploy_backend_workflow.py` to check the deploy-on-merge workflow contract.

## Deployment

The frontend deploys to Vercel and the backend to Render. [`render.yaml`](render.yaml) records the backend service, and [`backend/build.sh`](backend/build.sh) is its build command: it installs dependencies and regenerates `carparks_enriched.json` from the committed source layers. GitHub Actions runs lint, typecheck, tests, and the frontend build, plus the backend test suite.

[`.github/workflows/deploy-backend.yml`](.github/workflows/deploy-backend.yml) deploys the backend on every merge to `main`, and can be run by hand from the Actions tab. It calls a Render deploy hook, then polls the live `/health` until it reports the commit being deployed; the job fails if the new code is not serving traffic. It needs one repository secret, `RENDER_DEPLOY_HOOK`, and fails with instructions if it is missing.

### Switching on automatic backend deploys (once)

1. **Create the deploy hook and add it to GitHub.** In Render, open the `ehparkleh-backend` service, go to its settings and copy the **Deploy Hook** URL. In GitHub, go to *Settings > Secrets and variables > Actions > New repository secret*, name it exactly `RENDER_DEPLOY_HOOK`, and paste the URL. Treat it as a password: anyone holding it can trigger a deploy. This is the path the workflow uses, and it is all that is strictly required.
2. **Turn on auto-deploy in Render as a second path.** In the same service's settings, set auto-deploy to deploy on every push to `main`. Because the service was created by hand rather than from a blueprint, this may first require connecting the GitHub repository to the service. This is belt and braces: with it on, a merge deploys even if the workflow is disabled, and the workflow still provides the verification Render does not report back to GitHub.

### Turn on place search

Searching by place name goes through OneMap, which needs an account login. The backend logs in with a free OneMap account and renews the token by itself (each token lasts 3 days). Until both values below are set, typing a place shows "Place search is down right now. Try Near me or a recent search." Near me, recent searches and the map keep working. Never paste the password into chat, an issue or a commit.

1. **Register a free OneMap account.** Open <https://www.onemap.gov.sg/apidocs/register>. Fill in First Name, Last Name, Company (your own name is fine), Email, one User Group (for example *Others*), the type of application (*Website*), a line on the proposed use (for example "Address search for a carpark finder app"), and how you heard of OneMap. Tick the box accepting the Privacy Statement and API Terms of Use, then click **Register**.
2. **Verify the email and set the password.** OneMap emails a confirmation code. Open the link in that email, or go to <https://www.onemap.gov.sg/apidocs/registerconfirm>. On *Confirm your OneMap API Account*, enter the email, the confirmation code, and a new password twice. The password must be 12 to 60 characters and meet at least 3 of: a lowercase letter, an uppercase letter, a number, a special character. Submit. This email and password are the two values for the next step.
3. **Add both values to Render.** Sign in at <https://dashboard.render.com>, click the `ehparkleh-backend` service, then **Environment** in the left menu. Click **Add Environment Variable**. For the key type `ONEMAP_EMAIL` and for the value the account email. Click **Add Environment Variable** again: key `ONEMAP_PASSWORD`, value the account password. Click **Save, rebuild, and deploy** (if the button reads **Save Changes**, click that). Saving redeploys the backend.
4. **Check it works** once the deploy shows *Live* (a few minutes):

   ```bash
   curl -s "https://ehparkleh-backend.onrender.com/api/geocode?q=ION%20Orchard"
   ```

   A JSON reply with `lat`, `lon` and `address` means place search is on. `{"detail":"Place search is temporarily unavailable"}` means the backend could not log in: check the email and password in Render for typos. After a failed login, or a search OneMap rejects even with a fresh token, the backend waits a minute before logging in again. The backend log names the reason (for example "OneMap login failed (HTTP 404)") and never the email, password or token.

### Turn on web push

Trip mode's warning reaches a driver who is in Maps by web push. It needs a VAPID key pair: the public half goes to the phone (the web app asks the backend for it, so Vercel needs nothing), and the private half signs each notification. Until both values are set, `/api/push/key` answers 503 and Trip mode warns only while the app is open, as before. Never paste the private key into chat, an issue or a commit.

1. **Get a key pair.** The pair made for this deploy is in a file kept outside the repository (ask whoever set up web push). To make a new one, with the backend's packages installed:

   ```bash
   python -c "import base64;from cryptography.hazmat.primitives.asymmetric import ec;from cryptography.hazmat.primitives import serialization as s;k=ec.generate_private_key(ec.SECP256R1());b=lambda x:base64.urlsafe_b64encode(x).rstrip(b'=').decode();print('VAPID_PUBLIC_KEY='+b(k.public_key().public_bytes(s.Encoding.X962,s.PublicFormat.UncompressedPoint)));print('VAPID_PRIVATE_KEY='+b(k.private_numbers().private_value.to_bytes(32,'big')))"
   ```

   A new pair cuts off every phone that subscribed with the old one, until it next starts a trip.
2. **Add both values to Render.** Sign in at <https://dashboard.render.com>, click the `ehparkleh-backend` service, then **Environment** in the left menu. Click **Add Environment Variable**: key `VAPID_PUBLIC_KEY`, value the public half. Click **Add Environment Variable** again: key `VAPID_PRIVATE_KEY`, value the private half. Click **Save, rebuild, and deploy** (or **Save Changes**). `VAPID_SUBJECT` is optional: the contact the push services see, `https://ehparkleh.vercel.app` by default.
3. **Check it works** once the deploy shows *Live*:

   ```bash
   curl -s "https://ehparkleh-backend.onrender.com/api/push/key"
   ```

   `{"public_key":"B..."}` means web push is on. The backend log says `web_push configured=True` at start-up. It logs each send by outcome only (sent, gone, failed), never the subscription, the keys or the trip.

Trips are kept in the backend's memory only. A redeploy or restart forgets them; the app hands its trip back the next time it is opened.

### Turn on the Telegram bot

The bot answers in Telegram with the same car parks, counts and forecasts as the website, and can watch a trip by live location (how it works: [`docs/telegram-bot.md`](docs/telegram-bot.md)). It needs one value, the bot's token. Never paste the token into chat, an issue or a commit.

1. **Make the bot.** In Telegram, open a chat with **@BotFather** and send `/newbot`. For the name, send `EhParkLeh`. For the username, send `EhParkLehBot`. If it is taken, try `EhParkLeh_bot`, then `EhParkLehSGBot`, then `EhParkLehSG_bot`. BotFather answers with the token, a line like `123456789:AA...`. Optionally send `/setuserpic` and `/setdescription` to give it the logo and a line about what it does.
2. **Add the token to Render.** Sign in at <https://dashboard.render.com>, click the `ehparkleh-backend` service, then **Environment** in the left menu. Click **Add Environment Variable**: key `TELEGRAM_BOT_TOKEN`, value the token. Click **Save, rebuild, and deploy** (or **Save Changes**).
3. **Nothing to register by hand.** When the deploy starts, the backend tells Telegram its webhook address (Render's own `RENDER_EXTERNAL_URL` plus `/api/telegram/webhook`) and the secret Telegram must send with every update. The secret is made from the token, so there is no second value. This repeats on every start.
4. **Check it works** once the deploy shows *Live*: send the bot `/start`, then a postcode such as `570246`. The backend log says `telegram configured=True` and `telegram webhook result=registered` at start-up. It logs only the kind of each message (place, postcode, pin, link, button) and trip outcomes, never what was typed, a position, a chat or the token.

To turn the bot off, delete `TELEGRAM_BOT_TOKEN` from Render. To replace a leaked token, send `/revoke` to @BotFather, then put the new token in Render: the webhook secret changes with it.

### Turn on voice notes

With two more values, the Telegram bot also takes voice notes. Each clip goes to Cloudflare Workers AI to be turned into words (what it does with the audio, the limits and the free allowance: [`docs/telegram-bot.md`](docs/telegram-bot.md#voice-notes)). Without both values the bot says it can't hear voice notes, and everything else works. Never paste the token into chat, an issue or a commit.

1. **Get the values.** Sign in at <https://dash.cloudflare.com>, go to **Workers AI**, and choose **Use REST API**. Click **Create a Workers AI API Token**, then **Create API Token**, then **Copy API Token**. The same page shows the **Account ID**. An account on the free Workers plan cannot be billed for this.
2. **Add them to Render.** In the `ehparkleh-backend` service, under **Environment**, add `CLOUDFLARE_ACCOUNT_ID` (the account ID, 32 letters and digits) and `CLOUDFLARE_API_TOKEN` (the token). Click **Save, rebuild, and deploy**.
3. **Check it works** once the deploy shows *Live*: the backend log says `telegram voice configured=True`. Send the bot a voice note saying "Junction 8". The reply opens with 🎤 and the words it heard. If it says it can't hear voice notes right now, the log's `voice result=failed status=... code=...` line has Cloudflare's error code.

To turn voice notes off, delete either value from Render.

### Checking which commit the backend is actually running

Render publishes no deployment records to GitHub, so a backend left behind on an older commit looks identical from the PR, from CI and from the commit status — on 2026-08-27 the live backend was found two merges behind `main` while every check was green. Do not infer the running backend version from `main`. Ask the backend directly:

```bash
curl -s https://ehparkleh-backend.onrender.com/health
```

`commit` is the commit the running process was built from, taken from `RENDER_GIT_COMMIT`. Compare it with `git rev-parse origin/main`. An empty `commit` means the service did not supply that variable, which is *unknown*, not up to date — the deploy workflow treats it as a failure for the same reason.

The older data-layer fingerprint remains useful as a second check, because it proves the *dataset* is current rather than only the code:

```bash
curl -s "https://ehparkleh-backend.onrender.com/api/carparks?lat=1.3694027&lon=103.8753456&radius=60" \
  | python3 -c "import json,sys; print([c['free_parking_info'] for c in json.load(sys.stdin) if c['id']=='SE5L'])"
```

`'NO'` means the build includes PR #12 (`313d872`) or later; `'SUN & PH FR 7AM-10.30PM'` means it predates it. When that stops separating the commits you care about, pick a new discriminator the same way: diff `backend/enrich/gov_hdb.json` (or another committed layer) between the two commits and find a record whose value changed. This holds whether Render serves the committed `carparks_enriched.json` or regenerates it via `build.sh`, because both derive from files fixed by the deployed commit.

### Backend keep-warm

Render's free plan idles the backend when it receives no traffic. [`.github/workflows/keep-warm.yml`](.github/workflows/keep-warm.yml) keeps it active with four-minute `/health` pings from a long-running job, then relaunches itself; the GitHub Actions cron is only a recovery backstop. See [`docs/keep-warm-cadence.md`](docs/keep-warm-cadence.md) for the measured failure of the former cron-only approach, the current workflow contract and resource-hour tradeoff, and the checks that remain.

## Stack

React 19, TypeScript, Vite, Leaflet, vite-plugin-pwa, Capacitor, and Vitest on the frontend. FastAPI, Pydantic, httpx, and the MCP Python SDK on the backend. The data sources are data.gov.sg, OpenStreetMap, Google Places API, LTA DataMall, LTA OneMotoring, and OneMap.
