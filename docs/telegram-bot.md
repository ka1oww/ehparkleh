# The Telegram bot

EhParkLeh can be asked in Telegram. A driver sends the bot a place, a postcode, a pin, a Google Maps link or a voice note and gets the best 3 car parks near it, one line each. Tapping one shows its details. "Warn me on the way" plus Telegram's live location gives the same one early warning as Trip mode. The code is [`backend/telegram_bot.py`](../backend/telegram_bot.py), and the backend serves it at `POST /api/telegram/webhook`. Turning it on is in the README, "Turn on the Telegram bot".

## What a driver can send

| They send | The bot |
|---|---|
| A place, such as `Junction 8` or `any carpark near bishan pls` | Searches OneMap, as the website does. Chat words such as "carpark", "parking" and "pls" are dropped and the search runs again. If that finds nothing, the bot matches the car parks' own names, so `jnction8` lands on Junction 8. It does not say it guessed. Two close names far apart get two buttons to pick from. |
| A postcode, `570246` or `S570246` | Searches that postcode. A postcode is never guessed at. |
| A pin, with 📎 then Location | Searches right there. A pin outside Singapore is refused. |
| A Google Maps link | Finds the place it points to and searches there. See [Google Maps links](#google-maps-links). |
| A voice note, up to 20 seconds | Turns it into words and searches them exactly as if they were typed. See [Voice notes](#voice-notes). While voice notes are off: "I can't hear voice notes. Type a place or send a pin." |
| `/start`, `/help`, `/end` | A hello, how to ask, and ending a watched trip. |

When nothing matches: "Can't find that. Try a postcode or a pin 📍". When OneMap is down, a car park's own name still works, and anything else gets "Place search is down right now. Send a pin instead 📍".

A chat may ask 30 times a minute, voice notes and links included. Groups are ignored: the bot answers private chats only.

## The reply

```
🅿️ Near Junction 8
Lots free now. Dot is for 6.40pm.

🟢 86  Blk 514 Bishan St 13 · 250 m
🟡 31  Blk 503/504 Bishan St 11 · 300 m
⚪ ?   Junction 8 · 20 m
[Blk 514] [Blk 503/504] [Junction 8]
[More] [Filter]
```

- **Order**: best bet by the live count alone. Unlike the website, it does not use the forecast to order. Car parks with lots free come first, then the ones with no live count, then the full ones, each nearest first. The search covers 1 km.
- **The number** is the live count now. **The dot** is the forecast for 15 minutes from now, rounded up to 5 minutes, because the bot does not know where the driver is starting from. The time is stated on the second line. 🟢 is 20 or more, 🟡 is 6 to 19, 🔴 is 5 or fewer, the same thresholds as Trip mode. ⚪ means no forecast: a car park the model does not cover, or one with no live count.
- **More** shows 4 to 6, then 7 to 9, up to 12, in the same message. **Filter** swaps the buttons for HDB, Malls and Free Sun. With a filter on, its button reads "Filter: HDB ✕" and one tap clears it.
- **A car park's button** turns the message into its details: the name, its kind and distance, the lots free and how fresh the count is ("live" up to 3 minutes old, "recent" after that), the forecast, and the price ("Season parking only" where HDB lists no short-term parking, "Price not published" when there is none, both prices with their hours where a car park has two on weekdays, led by the one that applies on arrival, ", free Sun and PH" where it applies). Its buttons are Google Maps, Waze, 🚗 Warn me on the way, and ‹ Back to list.

Every button edits the same message, so the chat does not fill up. Each button carries its own search (the spot, the filter and the page) in its callback data, so the server keeps nothing between messages.

## Google Maps links

To start a trip from Google Maps: tap a place, then Share, then Telegram, then the bot. It answers with the car parks near that place. Pick one, tap 🚗 Warn me on the way, share live location, then tap Google Maps to drive.

The code is [`backend/maps_links.py`](../backend/maps_links.py). It takes the apps' short links (`maps.app.goo.gl`) and full links on `google.com/maps`, `google.com.sg/maps`, `maps.google.com` and `maps.google.com.sg`. A short link is a redirect, and the address it redirects to already names the place. The bot reads that address and never opens the page, so there is no Google key and no cost.

It uses the first of these the link has:

1. **The place's own coordinates.** Links from the website and dropped pins have them. The middle of the map on screen is in the link too and can be 20 km away, so it is used only for a link to a bare map or Street View with no place in it, zoomed in to 15 or closer.
2. **The postcode in the shared address.** The iPhone and Android apps share a name and address with no coordinates. A Singapore postcode is one building, and OneMap finds it where it does not know a shop's name.
3. **The name, then the street**, through the same search as a typed place.

When the link itself says nothing (it is broken, or Google is slow), the words sent with it are read the same way. A place whose coordinates are outside Singapore is refused like a pin there. An address that does not end in Singapore is not searched, so a place abroad is not mistaken for one of the same name here. When all of this fails: "I can't tell where that link goes. Send a pin 📍 or type the place."

The link's `ftid` is not used. It looks like a position, but against 68 real links that also had coordinates it was exact for some and up to 18 km off for others.

Directions links, saved lists and reviews name no single place, so they get that same line. Apple Maps and Waze links are not read.

## Voice notes

The bot downloads the clip from Telegram, sends it to OpenAI's Whisper model on Cloudflare Workers AI (`@cf/openai/whisper-large-v3-turbo`), and passes the words to the same search as a typed place. The code is [`backend/voice_notes.py`](../backend/voice_notes.py). It is on when `CLOUDFLARE_ACCOUNT_ID` and `CLOUDFLARE_API_TOKEN` are both set (README, "Turn on voice notes").

**Voice clips leave the bot.** Each clip goes to Cloudflare, an outside service, and `/help` says so. Cloudflare [says](https://developers.cloudflare.com/workers-ai/platform/data-usage/) it does not keep the audio or the words once the request is done, apart from safety and legal exceptions, and does not train on them. No chat id or name goes with the clip. The bot holds the clip in memory only and drops it once the words are back.

The reply opens with the words heard, so a wrong hearing shows at once:

```
🎤 Junction 8
🅿️ Near Junction 8
...
```

| When | The bot says |
|---|---|
| Nothing was heard | "I didn't catch that. Type a place or send a pin 📍" |
| Nothing matches | The words heard, then "Can't find that. Type the place or send a pin 📍" |
| The clip is over 20 seconds or 300 KB (refused before it is downloaded) | "That's too long. Keep it under 20 seconds, or type a place." |
| Cloudflare or the download fails, takes over 25 seconds, or the day's allowance is used up | "I can't hear voice notes right now. Type a place or send a pin 📍" |

- **Cost**: free. Cloudflare gives [10,000 neurons a day](https://developers.cloudflare.com/workers-ai/platform/pricing/), reset at 8am Singapore time, and this model uses 46.63 a minute of audio, so about 214 minutes a day. Anything else using Workers AI on the same account shares that. On Cloudflare's free plan, calls past the allowance fail and are not billed. The bot also stops itself at 200 notes a day, which fits the allowance even if each note counted as a full minute. That count is in memory, so a restart clears it.
- **Language**: Whisper is told to expect English, because place names are searched in English.
- **Format**: Telegram's OGG/Opus clip is sent as it is. Cloudflare's docs do not list the formats it takes.
- Music files and video messages are not sent to Cloudflare.

## Warn me on the way

1. **Warn me on the way** asks for live location: "Share your live location and I'll warn you if it fills up." with the steps, Google Maps and Waze, and Cancel. The ask lapses after 15 minutes.
2. **Live location on.** The bot answers "👀 Watching. About 6.40pm there, 🟡 about 14 lots. I'll only message if it fills up." With no forecast for that car park, it says it cannot warn about it. The arrival is estimated again from every position Telegram sends: 2.6 minutes a km of straight line, as the website's [`arrival.ts`](../frontend/src/arrival.ts) does it.
3. **Only if it matters.** Once a minute the bot runs Trip mode's own rule (`trip_watch.evaluate`, [`trip-mode.md`](trip-mode.md#the-outlook-thresholds)). If the car park is forecast at 5 lots or fewer, it sends one warning, "⚠️ Blk 514 likely full by 6.40pm" with the best car park within 500 m ("Blk 503 has 64 free, 180 m away.", Switch: Maps, Switch: Waze, Keep going). With nothing better nearby, it says "Nearby is filling up too. Allow extra time." A trip warns once at most. The bot stays quiet with no forecast, with live counts more than 5 minutes old, and while the arrival is more than 100 minutes away.
4. **It ends** on arrival (within 150 m of the car park, or of the one it offered), when sharing stops or runs out, on `/end`, after 15 minutes with no position, or after 2 hours.

Live location sent without tapping Warn me on the way first gets "Pick a car park first." After a restart the bot has forgotten its trips. The next position from a trip it no longer knows gets "I lost track of your trip. Tap Warn me on the way again.", once.

## What it keeps, and the logs

- Between searches: nothing. A voice clip and its words are dropped once answered.
- For a trip: the chat, the car park, the latest position and the arrival estimate, in memory only, until the trip ends. A restart forgets them. At most 2,000 trips at once.
- The logs say what kind of message came in (`kind=place`, `kind=pin`), when a trip warned or ended, and when a Telegram call failed. They never hold the place typed, the words heard, a Maps link, audio, a position, a name, a chat id, a file address or a key.

## Security

- **The token** is read from `TELEGRAM_BOT_TOKEN` in the environment and nowhere else. It is part of every Bot API address, so the API client logs the method name only, and a log filter on the `httpx` and `httpcore` loggers replaces `/bot<token>` in any request line with `/bot<redacted>`, and the whole of a file address after `/file/` with `bot<redacted>`. The Cloudflare account id is redacted the same way. A value that is not shaped like a token leaves the bot off, and the log says `reason=token_format` without echoing it.
- **The webhook** answers 404 while the bot is off. Otherwise it reads a call only when Telegram's `X-Telegram-Bot-Api-Secret-Token` header matches, compared in constant time, and answers 403 to anything else. The secret is made from the token (an HMAC), so there is no second value to set, and a new token gives a new secret.
- **Registration** is automatic. At start-up the backend calls `setWebhook` with `RENDER_EXTERNAL_URL` + `/api/telegram/webhook` and the secret, for messages, edited messages (live location) and button taps only, then sets the command list. It runs again on every start, which is harmless. Without `RENDER_EXTERNAL_URL` (a local run) it skips this and logs `telegram webhook result=skipped`.
- **Maps links** come from strangers, so the server asks for one kind only: `https://maps.app.goo.gl/` and a plain id, rebuilt from the checked id. Every redirect must land on the short list of Google Maps hosts above, over https, on the normal port. It follows 3 hops at most, within 5 seconds in all, and reads headers only. No other host is ever asked, so a link cannot point the server at a private address. In the request log the id is replaced with `<redacted>`, and so is the place in a OneMap search.
- The bot talks to `api.telegram.org`, to `api.cloudflare.com` for voice notes only, and to `maps.app.goo.gl` for short Maps links only, through the backend's shared HTTP client.

## On Render's free tier

The free server sleeps when idle. The keep-warm job pings it every 4 minutes, so it is mostly awake. When it is asleep, Telegram's first delivery can wait about 30 seconds while it starts. Telegram retries, so the message is answered late, not lost.

## Not built

- Spoken replies.
- WhatsApp needs a phone number of its own, so it is not planned.
