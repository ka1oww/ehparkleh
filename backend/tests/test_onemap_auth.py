"""OneMap login for place search: token fetch, caching, renewal, the 401
retry, missing credentials, and that no secret ever reaches a log or a reply."""

import asyncio
import logging
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import main  # noqa: E402

EMAIL = "driver-secret@example.com"
PASSWORD = "pw-Secret-123456"
TOKEN_A = "tok-AAAA-first"
TOKEN_B = "tok-BBBB-second"
NOW = 1_800_000_000.0
THREE_DAYS = 3 * 24 * 3600
HIT = {"found": 1, "results": [{"ADDRESS": "ION ORCHARD", "LATITUDE": "1.304", "LONGITUDE": "103.832"}]}


class Clock:
    def __init__(self, now=NOW):
        self.now = now

    def __call__(self):
        return self.now


class Reply:
    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self._payload = payload

    def raise_for_status(self):
        if self.status_code >= 400:
            request = main.httpx.Request("GET", main.ONEMAP_SEARCH_URL)
            response = main.httpx.Response(self.status_code, request=request)
            raise main.httpx.HTTPStatusError("upstream", request=request, response=response)

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


class FakeOneMap:
    """Stands in for httpx.AsyncClient. `tokens` are handed out one per login;
    `valid` is the set of tokens search accepts."""

    def __init__(self, tokens=(TOKEN_A,), *, expiry=None, valid=None, login_status=200, login_delay=0.0):
        self.tokens = list(tokens)
        self.expiry = expiry if expiry is not None else str(int(NOW + THREE_DAYS))
        self.valid = set(self.tokens if valid is None else valid)
        self.login_status = login_status
        self.login_delay = login_delay
        self.logins = []
        self.searches = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return None

    async def post(self, url, json=None, **_kwargs):
        assert url == main.ONEMAP_TOKEN_URL
        self.logins.append(json)
        if self.login_delay:
            await asyncio.sleep(self.login_delay)
        if self.login_status != 200:
            return Reply(self.login_status, {"error": "Authentication failed"})
        token = self.tokens[min(len(self.logins), len(self.tokens)) - 1]
        return Reply(200, {"access_token": token, "expiry_timestamp": self.expiry})

    async def get(self, url, params=None, headers=None, **_kwargs):
        assert url == main.ONEMAP_SEARCH_URL
        token = (headers or {}).get("Authorization")
        self.searches.append(token)
        if token not in self.valid:
            return Reply(401, {"message": "Unauthorized"})
        return Reply(200, HIT)


@pytest.fixture
def clock(monkeypatch):
    c = Clock()
    monkeypatch.setattr(main, "_onemap_tokens", main.OneMapTokenManager(clock=c))
    return c


@pytest.fixture
def creds(monkeypatch):
    monkeypatch.setenv("ONEMAP_EMAIL", EMAIL)
    monkeypatch.setenv("ONEMAP_PASSWORD", PASSWORD)


def use(monkeypatch, fake):
    monkeypatch.setattr(main.httpx, "AsyncClient", lambda **_kwargs: fake)
    return fake


async def test_search_logs_in_and_sends_the_token(monkeypatch, clock, creds):
    fake = use(monkeypatch, FakeOneMap())

    result = await main.geocode(q="ion orchard")

    assert result == main.GeocodeResult(lat=1.304, lon=103.832, address="ION ORCHARD")
    assert fake.logins == [{"email": EMAIL, "password": PASSWORD}]
    assert fake.searches == [TOKEN_A]


async def test_suggestions_send_the_token(monkeypatch, clock, creds):
    fake = use(monkeypatch, FakeOneMap())

    assert await main.suggestions(q="ion orchard") == [
        main.Suggestion(address="ION ORCHARD", lat=1.304, lon=103.832)
    ]
    assert fake.searches == [TOKEN_A]


async def test_token_is_cached_between_searches(monkeypatch, clock, creds):
    fake = use(monkeypatch, FakeOneMap())

    await main.geocode(q="a")
    clock.now += THREE_DAYS / 2
    await main.suggestions(q="bb")

    assert len(fake.logins) == 1
    assert fake.searches == [TOKEN_A, TOKEN_A]


async def test_token_is_renewed_before_it_expires(monkeypatch, clock, creds):
    fake = use(monkeypatch, FakeOneMap(tokens=(TOKEN_A, TOKEN_B)))

    await main.geocode(q="a")
    # Inside the renewal margin but before the stated expiry.
    clock.now = NOW + THREE_DAYS - main.ONEMAP_TOKEN_REFRESH_MARGIN_SECONDS + 1
    await main.geocode(q="a")

    assert len(fake.logins) == 2
    assert fake.searches == [TOKEN_A, TOKEN_B]


async def test_expiry_in_milliseconds_is_read_as_seconds(monkeypatch, clock, creds):
    fake = use(monkeypatch, FakeOneMap(expiry=int((NOW + THREE_DAYS) * 1000)))

    await main.geocode(q="a")
    clock.now += THREE_DAYS / 2
    await main.geocode(q="a")

    assert len(fake.logins) == 1


async def test_rejected_token_is_renewed_and_the_search_retried_once(monkeypatch, clock, creds):
    # TOKEN_A was revoked early: OneMap answers 401 though it has not expired.
    fake = use(monkeypatch, FakeOneMap(tokens=(TOKEN_A, TOKEN_B), valid={TOKEN_B}))

    result = await main.geocode(q="ion orchard")

    assert result.address == "ION ORCHARD"
    assert len(fake.logins) == 2
    assert fake.searches == [TOKEN_A, TOKEN_B]


async def test_documented_expired_token_reply_also_triggers_renewal(monkeypatch, clock, creds):
    fake = use(monkeypatch, FakeOneMap(tokens=(TOKEN_A, TOKEN_B), valid={TOKEN_B}))
    expired = Reply(200, {"error": "Authentication token expired. Tokens is valid for 3 days.", "results": []})
    real_get = fake.get

    async def get(url, params=None, headers=None, **kwargs):
        if headers and headers.get("Authorization") == TOKEN_A:
            fake.searches.append(TOKEN_A)
            return expired
        return await real_get(url, params=params, headers=headers, **kwargs)

    fake.get = get
    result = await main.geocode(q="ion orchard")

    assert result.address == "ION ORCHARD"
    assert fake.searches == [TOKEN_A, TOKEN_B]


async def test_a_second_rejection_is_a_503_not_a_loop(monkeypatch, clock, creds):
    fake = use(monkeypatch, FakeOneMap(tokens=(TOKEN_A, TOKEN_B), valid=set()))

    with pytest.raises(main.HTTPException) as error:
        await main.geocode(q="a")

    assert error.value.status_code == 503
    assert error.value.detail == main.PLACE_SEARCH_UNAVAILABLE
    assert fake.searches == [TOKEN_A, TOKEN_B]


async def test_fresh_token_rejection_backs_off_from_logging_in(monkeypatch, clock, creds):
    fake = use(monkeypatch, FakeOneMap(tokens=(TOKEN_A, TOKEN_B), valid=set()))

    for _ in range(3):
        with pytest.raises(main.HTTPException) as error:
            await main.geocode(q="a")
        assert error.value.status_code == 503
    assert len(fake.logins) == 2
    assert fake.searches == [TOKEN_A, TOKEN_B]

    clock.now += main.ONEMAP_LOGIN_RETRY_SECONDS + 1
    fake.valid = {TOKEN_A, TOKEN_B}
    assert (await main.geocode(q="a")).address == "ION ORCHARD"
    assert len(fake.logins) == 3


async def test_concurrent_searches_log_in_once(monkeypatch, clock, creds):
    fake = use(monkeypatch, FakeOneMap(login_delay=0.05))

    await asyncio.gather(*(main.geocode(q="a") for _ in range(8)))

    assert len(fake.logins) == 1
    assert fake.searches == [TOKEN_A] * 8


@pytest.mark.parametrize("missing", ["ONEMAP_EMAIL", "ONEMAP_PASSWORD"])
async def test_missing_credentials_answer_503_without_calling_onemap(monkeypatch, clock, creds, missing):
    monkeypatch.delenv(missing)
    fake = use(monkeypatch, FakeOneMap())

    for endpoint, q in ((main.geocode, "ion"), (main.suggestions, "ion")):
        with pytest.raises(main.HTTPException) as error:
            await endpoint(q=q)
        assert error.value.status_code == 503
        assert error.value.detail == "Place search is temporarily unavailable"
    assert fake.logins == []
    assert fake.searches == []


async def test_failed_login_answers_503_and_waits_before_trying_again(monkeypatch, clock, creds):
    fake = use(monkeypatch, FakeOneMap(login_status=404))

    for _ in range(3):
        with pytest.raises(main.HTTPException) as error:
            await main.suggestions(q="ion")
        assert error.value.status_code == 503
    assert len(fake.logins) == 1
    assert fake.searches == []

    clock.now += main.ONEMAP_LOGIN_RETRY_SECONDS + 1
    fake.login_status = 200
    assert (await main.geocode(q="ion")).address == "ION ORCHARD"
    assert len(fake.logins) == 2


async def test_login_network_error_answers_503(monkeypatch, clock, creds):
    fake = use(monkeypatch, FakeOneMap())

    async def boom(*_args, **_kwargs):
        raise main.httpx.ConnectError(f"cannot reach, password={PASSWORD}")

    fake.post = boom
    with pytest.raises(main.HTTPException) as error:
        await main.geocode(q="ion")
    assert error.value.status_code == 503


def test_no_secret_reaches_logs_or_responses(monkeypatch, caplog, creds):
    """Drive every path through the real HTTP layer: success, renewal, a
    rejected token, a failed login, a login network error and missing
    credentials. The email, password and tokens never show up anywhere."""
    clock = Clock()
    monkeypatch.setattr(main, "_onemap_tokens", main.OneMapTokenManager(clock=clock))
    fake = use(monkeypatch, FakeOneMap(tokens=(TOKEN_A, TOKEN_B), valid={TOKEN_B}))
    caplog.set_level(logging.DEBUG)
    bodies = []

    # No `with`: the app's startup would start the live-feed refreshes, which
    # this fake OneMap client cannot serve. The search routes need none of it.
    http = TestClient(main.app)
    # Success after a rejected first token, then a suggestions hit.
    bodies.append(http.get("/api/geocode", params={"q": "ion"}))
    bodies.append(http.get("/api/suggestions", params={"q": "ion"}))
    # Every token rejected: 503.
    fake.valid = set()
    clock.now += THREE_DAYS
    bodies.append(http.get("/api/geocode", params={"q": "ion"}))
    # Login refused.
    fake.login_status = 401
    clock.now += THREE_DAYS
    bodies.append(http.get("/api/geocode", params={"q": "ion"}))

    # Login network error whose message carries the password.
    async def boom(*_args, **_kwargs):
        raise main.httpx.ConnectError(f"cannot reach, password={PASSWORD} email={EMAIL}")

    fake.post = boom
    clock.now += THREE_DAYS
    bodies.append(http.get("/api/suggestions", params={"q": "ion"}))
    # Credentials removed.
    monkeypatch.delenv("ONEMAP_PASSWORD")
    clock.now += THREE_DAYS
    bodies.append(http.get("/api/geocode", params={"q": "ion"}))

    assert [r.status_code for r in bodies] == [200, 200, 503, 503, 503, 503]
    assert bodies[2].json() == {"detail": "Place search is temporarily unavailable"}

    logged = "\n".join(
        record.getMessage() + (logging.Formatter().formatException(record.exc_info) if record.exc_info else "")
        for record in caplog.records
    )
    replies = "\n".join(r.text + str(dict(r.headers)) for r in bodies)
    for secret in (EMAIL, PASSWORD, TOKEN_A, TOKEN_B):
        assert secret not in logged, secret
        assert secret not in replies, secret
    assert "OneMap login failed" in logged
    assert "ONEMAP_EMAIL and ONEMAP_PASSWORD are not both set" in logged
