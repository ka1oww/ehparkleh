"""Speech to text for the Telegram bot's voice notes (docs/telegram-bot.md).

A clip goes to OpenAI's Whisper model on Cloudflare Workers AI and comes back as
words, which telegram_bot.py then searches as if they were typed. Telegram's
OGG/Opus clip is sent as it is, base64 in JSON; nothing is converted, kept or
written to disk.

It needs CLOUDFLARE_ACCOUNT_ID and CLOUDFLARE_API_TOKEN in the environment.
Without both, voice notes are off. The logs hold outcomes and Cloudflare's
numeric error codes only: no audio, words, account or token.
"""

from __future__ import annotations

import base64
import logging
import os
import re
import time
from typing import Callable, Optional

logger = logging.getLogger("ehparkleh.voice")

MODEL = "@cf/openai/whisper-large-v3-turbo"
API_URL = "https://api.cloudflare.com/client/v4/accounts/{account}/ai/run/" + MODEL
REQUEST_TIMEOUT_SECONDS = 15.0
# The free allowance is 10,000 neurons a day, reset at 00:00 UTC, and this
# model uses 46.63 a minute of audio. 200 notes fit even if each one counted as
# a whole minute, so an account on a paid plan is not billed either.
DAILY_NOTES = 200

_ACCOUNT_RE = re.compile(r"^[0-9a-f]{32}$", re.IGNORECASE)
_TOKEN_RE = re.compile(r"^[\x21-\x7e]{20,}$")
_ACCOUNT_IN_URL = re.compile(r"/accounts/[^/\s\"']+")


class VoiceDown(Exception):
    """The clip could not be turned into words right now."""


class _RedactAccount(logging.Filter):
    """httpx logs each request line, and Cloudflare's holds the account id."""

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        if "/accounts/" in message:
            record.msg = _ACCOUNT_IN_URL.sub("/accounts/<redacted>", message)
            record.args = None
        return True


logging.getLogger("httpx").addFilter(_RedactAccount())


class CloudflareWhisper:
    def __init__(
        self,
        account: str,
        token: str,
        client_fn: Callable[[], object],
        clock_fn: Callable[[], float] = time.time,
    ):
        self._url = API_URL.format(account=account)
        self._token = token
        self._client_fn = client_fn
        self._now = clock_fn
        self._day = -1
        self._notes = 0

    def _spend(self) -> bool:
        """Count one note against today's cap. False when it is used up."""
        day = int(self._now() // 86400)
        if day != self._day:
            self._day, self._notes = day, 0
        if self._notes >= DAILY_NOTES:
            return False
        self._notes += 1
        return True

    async def __call__(self, audio: bytes) -> str:
        """The words in ``audio``, "" when there are none. Raises VoiceDown."""
        client = self._client_fn()
        if client is None:
            raise VoiceDown()
        if not self._spend():
            logger.warning("voice result=daily_cap")
            raise VoiceDown()
        payload = {
            "audio": base64.b64encode(audio).decode("ascii"),
            # Place names are searched in English, and a clip this short is
            # easily taken for another language.
            "language": "en",
            # Drops silence, which Whisper otherwise fills with made-up words.
            "vad_filter": True,
        }
        try:
            resp = await client.post(  # type: ignore[attr-defined]
                self._url,
                json=payload,
                headers={"Authorization": f"Bearer {self._token}"},
                timeout=REQUEST_TIMEOUT_SECONDS,
            )
            body = resp.json()
        except Exception as exc:
            logger.warning("voice result=error error_type=%s", type(exc).__name__)
            raise VoiceDown() from None
        result = body.get("result") if isinstance(body, dict) else None
        text = result.get("text") if isinstance(result, dict) else None
        if resp.status_code != 200 or not isinstance(text, str):
            # 429 with code 3036 is the free allowance used up for the day.
            logger.warning("voice result=failed status=%s code=%s", resp.status_code, _error_code(body))
            raise VoiceDown()
        return text


def _error_code(body: object) -> Optional[int]:
    errors = body.get("errors") if isinstance(body, dict) else None
    first = errors[0] if isinstance(errors, list) and errors else None
    code = first.get("code") if isinstance(first, dict) else None
    return code if isinstance(code, int) else None


def from_env(client_fn: Callable[[], object]) -> Optional[CloudflareWhisper]:
    """The transcriber, or None (voice notes off) without both values."""
    account = os.getenv("CLOUDFLARE_ACCOUNT_ID", "").strip()
    token = os.getenv("CLOUDFLARE_API_TOKEN", "").strip()
    if not account and not token:
        return None
    if not _ACCOUNT_RE.match(account) or not _TOKEN_RE.match(token):
        logger.warning("voice configured=false reason=missing_or_malformed_setting")
        return None
    return CloudflareWhisper(account, token, client_fn)
