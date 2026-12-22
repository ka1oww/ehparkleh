"""Voice notes to the Telegram bot: the clip, the words, the limits, the logs."""

import asyncio
import base64
import json
import logging
import sys
from pathlib import Path

import httpx
import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import main  # noqa: E402
import telegram_bot as tg  # noqa: E402
import voice_notes  # noqa: E402
from tests.test_telegram_bot import CHAT, HOME, NOW, TOKEN, World, card, private, text  # noqa: E402

ACCOUNT = "0123456789abcdef0123456789abcdef"
CF_TOKEN = "fake-cloudflare-token-for-tests-only"
CLIP = b"OggS fake opus clip"


class Ears:
    """Stand-ins for Telegram's file download and the speech-to-text service."""

    def __init__(self, words="", clip=CLIP):
        self.words = words
        self.clip = clip
        self.fetched = []
        self.heard = []

    async def fetch(self, file_id, max_bytes):
        self.fetched.append((file_id, max_bytes))
        return self.clip

    async def transcribe(self, audio):
        self.heard.append(audio)
        if isinstance(self.words, Exception):
            raise self.words
        return self.words

    def bot(self, world, **kwargs):
        bot = world.bot(**kwargs)
        bot.fetch_file, bot.transcribe = self.fetch, self.transcribe
        return bot


async def speak(bot, **voice):
    clip = {"file_id": "clip-1", "duration": 3, "file_size": 9000, "mime_type": "audio/ogg", **voice}
    await bot.handle({"message": private(voice=clip)})


# ---------------------------------------------------------------------------
# The words
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "words, kind, value",
    [
        (" Junction 8.", "place", "Junction 8"),
        ("Car park near Bishan, please.", "place", "Car park near Bishan, please"),
        ("570246.", "postcode", "570246"),
        ("57 02 46", "postcode", "570246"),
        ("5-7-0, 2-4-6.", "postcode", "570246"),
        ("Singapore 570246.", "postcode", "570246"),
        ("/end", "place", "/end"),
        ("大巴窑", "place", "大巴窑"),
    ],
)
def test_parse_heard(words, kind, value):
    said = tg.parse_heard(words)
    assert (said.kind, said.text) == (kind, value)


@pytest.mark.parametrize("words", ["", "  \n", " . ", "...", "?!"])
def test_parse_heard_nothing(words):
    assert tg.parse_heard(words) is None


# ---------------------------------------------------------------------------
# Conversations
# ---------------------------------------------------------------------------
async def test_a_voice_note_gets_the_typed_answer_under_the_words_heard():
    cards = [card("A", 30, 40)]
    typed, spoken = (World(cards=cards, places={"junction 8": HOME}) for _ in range(2))
    await text(typed.bot(), "Junction 8")
    ears = Ears("Junction 8.")
    await speak(ears.bot(spoken))
    assert ears.fetched == [("clip-1", tg.VOICE_MAX_BYTES)] and ears.heard == [CLIP]
    assert spoken.searches == typed.searches == ["Junction 8"]
    want, got = typed.last("sendMessage"), spoken.last("sendMessage")
    assert got["text"] == "🎤 <i>Junction 8</i>\n" + want["text"]
    assert got["reply_markup"] == want["reply_markup"]
    assert len(spoken.calls) == 1


async def test_a_misheard_place_still_gets_the_best_guess():
    world = World(cards=[card("A", 30, 40)])
    await speak(Ears("Junktion ate car park.").bot(world, names=tg.NameIndex([("Junktion 8te", 1.35, 103.848)])))
    assert world.said()[0].startswith("🎤 <i>Junktion ate car park</i>\n🅿️ <b>Near Junktion 8te</b>")


async def test_the_words_heard_are_escaped_and_cut_short():
    world = World()
    await speak(Ears("<b>x</b> " + "y" * 300).bot(world))
    first = world.said()[0].split("\n")[0]
    assert first.startswith("🎤 <i>&lt;b&gt;x&lt;/b&gt; yyy") and first.count("y") < tg.MAX_TEXT_CHARS


async def test_nothing_heard_and_nothing_found_ask_for_text_or_a_pin():
    world = World()
    await speak(Ears("").bot(world))
    await speak(Ears("Zzyzx Road").bot(world))
    assert world.said() == [tg.TEXT_VOICE_EMPTY, "🎤 <i>Zzyzx Road</i>\n" + tg.TEXT_VOICE_NOT_FOUND]


@pytest.mark.parametrize("voice", [{"duration": tg.VOICE_MAX_SECONDS + 1}, {"file_size": tg.VOICE_MAX_BYTES + 1}])
async def test_a_long_clip_is_refused_before_it_is_downloaded(voice):
    world, ears = World(), Ears("Junction 8")
    await speak(ears.bot(world), **voice)
    assert world.said() == [tg.TEXT_VOICE_LONG] and ears.fetched == [] and ears.heard == []


async def test_a_failed_service_or_download_leaves_typing_working():
    world = World(cards=[card("A", 30, 40)], places={"junction 8": HOME})
    await speak(Ears(voice_notes.VoiceDown()).bot(world))
    no_clip = Ears("Junction 8", clip=None)
    bot = no_clip.bot(world)
    await speak(bot)
    assert world.said() == [tg.TEXT_VOICE_DOWN] * 2 and no_clip.heard == []
    await text(bot, "Junction 8")
    assert world.said()[-1].startswith("🅿️ <b>Near Junction 8</b>")


async def test_a_slow_service_is_given_up_on(monkeypatch):
    monkeypatch.setattr(tg, "VOICE_TIMEOUT_SECONDS", 0.01)
    world, ears = World(), Ears()
    bot = ears.bot(world)

    async def never(audio):
        await asyncio.sleep(60)

    bot.transcribe = never
    await speak(bot)
    assert world.said() == [tg.TEXT_VOICE_DOWN]


async def test_voice_notes_share_the_chats_rate_limit():
    world, ears = World(), Ears("nowhere")
    bot = ears.bot(world)
    for _ in range(tg.RATE_LIMIT - 1):
        await text(bot, "nowhere")
    await speak(bot)
    await speak(bot)
    assert len(ears.fetched) == 1 and len(world.said()) == tg.RATE_LIMIT


async def test_without_a_key_the_bot_says_what_it_always_said():
    world = World()
    bot = world.bot()
    await speak(bot)
    await text(bot, "/help")
    assert world.said() == [tg.TEXT_VOICE, tg.TEXT_HELP]


async def test_help_says_where_a_clip_goes_and_other_audio_is_not_sent():
    world, ears = World(), Ears("Junction 8")
    bot = ears.bot(world)
    await text(bot, "/help")
    assert "Cloudflare" in world.said()[0]
    await bot.handle({"message": private(audio={"file_id": "song", "duration": 5})})
    await bot.handle({"message": private(video_note={"file_id": "round", "duration": 5})})
    assert world.said()[1:] == [tg.TEXT_OTHER] * 2 and ears.fetched == []


async def test_a_voice_note_in_a_group_is_ignored():
    world, ears = World(), Ears("Junction 8")
    message = {**private(voice={"file_id": "v", "duration": 2}), "chat": {"id": -5, "type": "group"}}
    await ears.bot(world).handle({"message": message})
    assert world.calls == [] and ears.fetched == []


def test_a_buttons_place_is_read_from_under_the_words_heard():
    assert tg.title_from_list("🎤 Near Bishan\n🅿️ Near Junction 8 · HDB\nLots") == "Junction 8"


# ---------------------------------------------------------------------------
# Cloudflare
# ---------------------------------------------------------------------------
def cloudflare(handler, clock=lambda: NOW):
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return voice_notes.CloudflareWhisper(ACCOUNT, CF_TOKEN, lambda: client, clock)


async def test_the_clip_goes_to_whisper_as_base64():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json={"success": True, "errors": [], "result": {"text": "Junction 8."}})

    assert await cloudflare(handler)(CLIP) == "Junction 8."
    assert str(seen[0].url) == (
        f"https://api.cloudflare.com/client/v4/accounts/{ACCOUNT}/ai/run/@cf/openai/whisper-large-v3-turbo"
    )
    assert seen[0].headers["Authorization"] == f"Bearer {CF_TOKEN}"
    body = json.loads(seen[0].content)
    assert base64.b64decode(body["audio"]) == CLIP
    assert body["language"] == "en" and body["vad_filter"] is True


@pytest.mark.parametrize(
    "answer, logged",
    [
        (httpx.Response(429, json={"success": False, "errors": [{"code": 3036, "message": "used up"}]}), "status=429 code=3036"),
        (httpx.Response(401, json={"success": False, "errors": [{"code": 10000}]}), "status=401 code=10000"),
        (httpx.Response(200, json={"success": True, "result": {}}), "status=200 code=None"),
        (httpx.Response(502, text="<html>"), "result=error"),
        (httpx.ReadTimeout("slow"), "error_type=ReadTimeout"),
    ],
)
async def test_every_failure_is_one_exception(answer, logged, caplog):
    def handler(request):
        if isinstance(answer, Exception):
            raise answer
        return answer

    with caplog.at_level(logging.INFO), pytest.raises(voice_notes.VoiceDown):
        await cloudflare(handler)(CLIP)
    assert logged in caplog.text


async def test_the_daily_cap_stops_calls_and_resets_at_midnight_utc():
    calls, now = [], [NOW]

    def handler(request):
        calls.append(1)
        return httpx.Response(200, json={"result": {"text": "x"}})

    whisper = cloudflare(handler, lambda: now[0])
    for _ in range(voice_notes.DAILY_NOTES):
        await whisper(CLIP)
    with pytest.raises(voice_notes.VoiceDown):
        await whisper(CLIP)
    assert len(calls) == voice_notes.DAILY_NOTES
    now[0] = (NOW // 86400 + 1) * 86400
    assert await whisper(CLIP) == "x"
    # The whole day fits the free allowance even at a full minute a note.
    assert voice_notes.DAILY_NOTES * 46.63 < 10_000


def test_both_settings_are_needed(monkeypatch, caplog):
    def configured(account, token):
        for key, value in (("CLOUDFLARE_ACCOUNT_ID", account), ("CLOUDFLARE_API_TOKEN", token)):
            monkeypatch.setenv(key, value)
        return voice_notes.from_env(lambda: None)

    assert configured("", "") is None and caplog.text == ""
    assert configured(ACCOUNT, "") is None and configured("", CF_TOKEN) is None
    assert configured("my-account-name", CF_TOKEN) is None and configured(ACCOUNT, "two words, not a token") is None
    assert "configured=false" in caplog.text and "my-account" not in caplog.text and CF_TOKEN not in caplog.text
    assert isinstance(configured(f" {ACCOUNT} ", CF_TOKEN), voice_notes.CloudflareWhisper)


# ---------------------------------------------------------------------------
# Telegram's file, main.py's wiring and the logs
# ---------------------------------------------------------------------------
def telegram_files(clip=CLIP, status=200, path="voice/file_7.oga"):
    def handler(request):
        if request.url.host == "api.cloudflare.com":
            return httpx.Response(200, json={"result": {"text": "Secret Street 9"}})
        if request.url.path.endswith("/getFile"):
            return httpx.Response(200, json={"ok": True, "result": {"file_id": "clip-1", "file_path": path}})
        if request.url.path == f"/file/bot{TOKEN}/{path}":
            return httpx.Response(status, content=clip)
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 1}})

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def test_download_keeps_to_the_size_cap():
    api = tg.TelegramApi(TOKEN, lambda: telegram_files())
    assert await api.download("clip-1", len(CLIP)) == CLIP
    assert await api.download("clip-1", len(CLIP) - 1) is None
    assert await tg.TelegramApi(TOKEN, lambda: telegram_files(status=404)).download("clip-1", 1000) is None
    assert await tg.TelegramApi(TOKEN, lambda: telegram_files(path="")).download("clip-1", 1000) is None


async def test_a_real_run_logs_no_key_address_words_or_chat(monkeypatch, caplog):
    """main.py's own wiring end to end, with only the network faked."""
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", TOKEN)
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", ACCOUNT)
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", CF_TOKEN)
    monkeypatch.delenv("RENDER_EXTERNAL_URL", raising=False)
    monkeypatch.setattr(main, "_carpark_cache", [])
    client = telegram_files()
    monkeypatch.setattr(main, "_upstream_client", client)
    searched = []

    async def find(words, is_postcode):
        searched.append(words)
        return None

    with caplog.at_level(logging.INFO):
        bot, tasks = main.start_telegram_bot()
        bot.find_place = find
        try:
            await speak(bot)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
    assert searched[0] == "Secret Street 9"
    logged = "\n".join(r.getMessage() for r in caplog.records)
    assert "/file/bot<redacted>" in logged and "/accounts/<redacted>/ai/run/" in logged
    assert "voice configured=True" in logged and "voice result=heard" in logged
    for private_bit in (TOKEN.split(":")[1], ACCOUNT, CF_TOKEN, "file_7", "clip-1", "Secret", str(CHAT)):
        assert private_bit not in logged
