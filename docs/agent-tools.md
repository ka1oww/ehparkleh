# Tools for AI assistants

An assistant such as Claude or ChatGPT can answer "Where can I park near Bishan for dinner on Saturday, with EV charging?" from EhParkLeh's own data. The backend serves a read-only [MCP](https://modelcontextprotocol.io) server at one address:

```
https://ehparkleh-backend.onrender.com/mcp
```

It is public. There is no login, no key and nothing to install. The code is [`backend/agent_tools.py`](../backend/agent_tools.py), built with the official [MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk) and served by the same FastAPI app as the website's API.

## The two tools

**`find_carparks`** takes a place, an address or a postcode, or a latitude and longitude. It returns up to 10 car parks (5 unless asked), best bet first by the live count alone: unlike the app, it does not move a nearly full car park down, so its first car park can differ ([the app's order](arrival-forecast.md#the-order-of-the-list)).

| Optional input | Meaning |
|---|---|
| `radius_m` | 50 to 2000 m, 1000 unless asked. Straight line. |
| `arrive_at` | When the driver arrives. ISO 8601, Singapore time unless it says otherwise. |
| `category` | `HDB`, `Mall`, `Street` or `Private`. |
| `ev_charging`, `car_wash`, `free_sunday_ph` | Only car parks listed with that. |
| `hide_full` | Leave out car parks known to be full now. Ones with no count stay in. |
| `limit` | 1 to 10. |

**`carpark_details`** takes an `id` from `find_carparks`, and optionally `arrive_at`. It returns that one car park.

Both return the same facts for a car park: lots, forecast, prices, EV charging, car wash, and Google Maps and Waze links. Search, order and forecast are the website's own functions, so an assistant and the app give the same answer.

## What the answers promise

- **Every count has a label and a time**, for example "186 of 563 lots free (Live, read 6.21pm)". Live, Recent and Saved mean what they mean on the website ("Honest data" in the README). The tool descriptions tell the assistant to pass them on.
- **Missing is missing.** With no count, `free` is null and the summary says EhParkLeh cannot tell. A real zero stays zero. The same goes for EV points, prices and free parking.
- **Forecasts stop where the model stops**: 2 hours past the latest snapshot, for the HDB car parks it covers. For Saturday, or tonight at 10pm when it is 6pm, the answer says that no forecast is available that far ahead and that the counts are for now. With no arrival time given, the forecast is for 15 minutes from now, and the answer says so.
- **The order is always by the counts now**, also when the arrival is later.
- **Prices are the operator's own words**, with weekday, second weekday (usually evening), Saturday and Sunday prices kept apart. Where there are two weekday prices, `price.weekday_at_arrival` is the one that applies at the arrival time; it is null at weekends, on public holidays and where the hours are not known. A price known to be old names its year, such as "(2018 price)".
- **Season parking.** `price.season_only` is true where HDB lists no short-term parking, and the summary says "Season parking only".

A town's name alone can land on a park or a road: OneMap lists "Bishan" first as Bishan-Ang Mo Kio Park, 2 km from the town centre. The backend therefore searches a plain town name as its MRT station (`PLAIN_NAME_SEARCH` in `main.py`), so "Bishan" means the town centre. For anything else the tool asks for a landmark such as "Junction 8", and every answer names the place it searched.

## Connect an assistant

Checked against each product's documentation on 22 December 2026. The free server sleeps when idle, so the first call can take a minute or fail once.

### Claude Code

```
claude mcp add --transport http ehparkleh https://ehparkleh-backend.onrender.com/mcp
```

Add `--scope user` to have it in every project. `claude mcp list` shows whether it connected, and `claude mcp remove ehparkleh` takes it out. ([Docs](https://code.claude.com/docs/en/mcp))

### Claude (web, desktop and phone)

1. Open [Customize > Connectors](https://claude.ai/customize/connectors), choose Add, then Add custom connector.
2. Enter the address above and continue. For sign-in, choose **No sign-in**.
3. Add it, then Connect. In a chat, turn it on from the + menu.

The Free plan allows one custom connector. On Team and Enterprise, an owner adds it first in Organization settings > Connectors. ([Docs](https://claude.com/docs/connectors/custom/remote-mcp))

### ChatGPT (web)

1. Open [Plugins](https://chatgpt.com/plugins), press the plus button and choose **Add custom MCP server**.
2. Give it a name and a description, choose Server URL and enter the address above. For authentication, choose **No authentication**.
3. Read the risk notice, tick that you understand, and choose **Create as a plugin**. Install it, then type `@` in a chat and pick it.

Whether you see this depends on your plan and, in a workspace, on what its admin allows. ([Docs](https://developers.openai.com/api/docs/guides/developer-mode), [help article](https://help.openai.com/en/articles/12584461-developer-mode-and-mcp-apps-in-chatgpt))

## Limits

The endpoint is open to anyone, so it is bounded. Going over gets a plain "try again in a minute".

| What | Per caller, a minute | Everyone, a minute |
|---|---|---|
| Requests | 120 | 600 |
| Place searches not answered in the last 10 minutes | 20 | 60 |
| Forecast times nobody asked for in the last 10 minutes | | 8 |

The totals protect the server and its OneMap and data.gov.sg allowances. The caller limit only shares it out fairly: assistants call from their company's servers, so many people can look like one caller. Past the forecast limit, counts still come back and the forecast says it is not available right now.

Other rules, all in `agent_tools.py`:

- Only `POST`, and at most 64 KB. A request must name this server as its `Host`. A browser's `Origin` must be Claude's or ChatGPT's; assistants calling from their servers send none.
- It keeps no session, so a restart breaks nothing. Found places are remembered for 10 minutes, with nothing about who asked.
- No writes: it cannot book, pay or change anything.
- An error says what to do next, never what went wrong inside.
- The logs hold the tool, the outcome and how many car parks were found. They leave out the place, the position and the caller, and the place is blanked in the OneMap request line too.

## Run and check it locally

Start the backend as in the README, then `claude mcp add --transport http ehparkleh-local http://localhost:8000/mcp`. Place search needs the OneMap login; coordinates work without it.

[`tests/fixtures/agent_questions.json`](../backend/tests/fixtures/agent_questions.json) holds 20 questions, the tool call each should lead to and the facts the answer must hold, on 22 fixed car parks with a fixed clock. `pytest tests/test_agent_questions.py tests/test_agent_tools.py` runs them through the real endpoint with no network and no AI key, and CI does too. It checks the tools' answers. Whether an assistant picks the right call and passes the labels on has to be tried in the assistant.
