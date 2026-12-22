"""Google Maps links sent to the Telegram bot (docs/telegram-bot.md).

"Share" in the Google Maps app sends a short link, https://maps.app.goo.gl/<id>.
Its redirect is a full Google Maps address, and everything the bot needs is in
that address: the page itself is never opened. Reading the address is parse();
finding where a short link goes is Follower. No Google API, key or paid call.

What the address holds depends on where it was shared from (checked on about
200 public links, Dec 2026):
- the website: the place's own coordinates, "!3d<lat>!4d<lon>", next to the
  middle of the map on screen, "@<lat>,<lon>", which can be 20 km away;
- the iPhone and Android apps: the name and address only, no coordinates. A
  Singapore address ends in its postcode, which is one building;
- a dropped pin: its coordinates.
The apps' "ftid" is not used as a position: it is exact for some places and
kilometres off for others.

A short link is an address a stranger sent, so Follower asks only
maps.app.goo.gl, over https, for a bare id, and every redirect must land on
HOSTS. Neither the link nor the place is ever logged.
"""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass, field
from typing import Callable, Optional
from urllib.parse import SplitResult, parse_qs, unquote, unquote_plus, urljoin, urlsplit

logger = logging.getLogger("ehparkleh.maps")

SHORT_HOST = "maps.app.goo.gl"
# Whole-host map addresses, and google.com hosts where only /maps is Maps.
MAPS_HOSTS = {"maps.google.com", "maps.google.com.sg"}
GOOGLE_HOSTS = {"www.google.com", "google.com", "www.google.com.sg", "google.com.sg"}
HOSTS = {SHORT_HOST} | MAPS_HOSTS | GOOGLE_HOSTS

# One hop is normal: the first redirect already has the place in it.
MAX_HOPS = 3
FOLLOW_TIMEOUT_SECONDS = 5.0
MAX_NAME_CHARS = 60
# A map's middle stands for a place only when zoomed in this far.
MIN_VIEW_ZOOM = 15.0

_LINK_RE = re.compile(r"(?<![a-z0-9.-])(?:https?://)?(?:[a-z0-9-]{1,63}\.){1,4}[a-z]{2,24}[/?][^\s<>\"]*", re.IGNORECASE)
_SHORT_PATH_RE = re.compile(r"^/[A-Za-z0-9_-]{1,64}/?$")
_NUM = r"[-+]?\d{1,3}(?:\.\d+)?"
_PLACE_RE = re.compile(rf"!3d({_NUM})!4d({_NUM})")
_VIEW_RE = re.compile(rf"/@({_NUM}),({_NUM}),(\d+(?:\.\d+)?)([az])")
_PAIR_RE = re.compile(rf"^\s*(?:loc:)?\s*({_NUM})\s*,\s*({_NUM})\s*$")
_DMS_RE = re.compile(r"\d+°\d+'")
# The end of a Singapore address, in the spellings Google uses most.
_COUNTRY_RE = re.compile(r"^(?:singap\w+|新加坡)\D{0,3}(\d{6})?$", re.IGNORECASE)
_UNIT_RE = re.compile(r"^#\S+\s*")


class _RedactShortLink(logging.Filter):
    """httpx logs each request line, and a short link's id is the place."""

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        if SHORT_HOST in message:
            record.msg = re.sub(rf"{re.escape(SHORT_HOST)}/[^\s\"']*", f"{SHORT_HOST}/<redacted>", message)
            record.args = None
        return True


logging.getLogger("httpx").addFilter(_RedactShortLink())


@dataclass
class Shared:
    """What a link, or the words sent with it, say about the place."""

    coords: Optional[tuple[float, float]] = None
    # What to call it, "" when only a position is known.
    name: str = ""
    postcode: str = ""
    # What to search for without coordinates or a postcode, best first.
    searches: list[str] = field(default_factory=list)
    # An address that does not end in Singapore.
    abroad: bool = False

    def __bool__(self) -> bool:
        return bool(self.coords or self.postcode or self.searches or self.abroad)


def _split(url: str) -> Optional[SplitResult]:
    """``url`` when it is an https Google Maps address on HOSTS, else None."""
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return None
    host = parts.hostname or ""
    if parts.scheme != "https" or parts.username is not None or parts.password is not None or port not in (None, 443):
        return None
    if host == SHORT_HOST:
        return parts if _SHORT_PATH_RE.match(parts.path) else None
    if host in MAPS_HOSTS or (host in GOOGLE_HOSTS and re.match(r"^/maps(?:/|$)", parts.path)):
        return parts
    return None


def find_link(text: str) -> Optional[str]:
    """The first Google Maps link in a message, as an https address."""
    for match in _LINK_RE.finditer(text):
        link = match.group(0).rstrip(".,;!?)]}'")
        link = "https://" + re.sub(r"^https?://", "", link, flags=re.IGNORECASE)
        if _split(link) is not None:
            return link
    return None


def is_short(link: str) -> bool:
    return urlsplit(link).hostname == SHORT_HOST


def _pair(lat: str, lon: str) -> Optional[tuple[float, float]]:
    point = float(lat), float(lon)
    return point if abs(point[0]) <= 90 and abs(point[1]) <= 180 else None


def parse(link: str) -> Shared:
    """The place in a full Google Maps address, from the address alone."""
    parts = _split(link)
    if parts is None or parts.hostname == SHORT_HOST:
        return Shared()
    path = parts.path
    if path.startswith("/maps/dir"):  # directions, which may have several stops
        return Shared()
    label = ""
    found = re.match(r"^/maps/(?:place|search)/([^/]+)", path)
    if found and not found.group(1).startswith(("@", "data=")):
        label = unquote_plus(found.group(1))
    if not label:
        query = parse_qs(parts.query)
        label = next((query[key][0] for key in ("q", "query") if query.get(key)), "")

    typed = _PAIR_RE.match(label)
    shared = Shared() if typed or _DMS_RE.search(label) else parse_words(label)
    own = _PLACE_RE.findall(unquote(path))
    if own:
        # The last pair: an earlier one can be the building or postcode around it.
        shared.coords = _pair(*own[-1])
    elif typed:
        shared.coords = _pair(*typed.groups())
    elif not label:
        # No place at all, so where the map (or Street View) was looking.
        view = _VIEW_RE.search(unquote(path))
        if view and (view.group(4) == "a" or float(view.group(3)) >= MIN_VIEW_ZOOM):
            shared.coords = _pair(view.group(1), view.group(2))
    return shared


def parse_words(text: str) -> Shared:
    """A shared name and address: "Naumi Hotel, 41 Seah St, Singapore 188396".

    The iPhone app may put the street first and a unit before the name:
    "18 China St, #01-01 Ya Kun Kaya Toast, Singapore 049560". An address that
    does not end in Singapore gives nothing to search for, so that a place
    abroad is not taken for one of the same name here.
    """
    pieces = [" ".join(p.split()) for p in re.split(r"[,\n]", text)]
    pieces = [p for p in pieces if p]
    country = _COUNTRY_RE.match(pieces[-1]) if pieces else None
    if country is None and len(pieces) > 1:
        return Shared(abroad=True)
    postcode = (country.group(1) or "") if country else ""
    if postcode or (country and len(pieces) > 1):
        pieces = pieces[:-1]
    pieces = [p for p in (_UNIT_RE.sub("", p) for p in pieces) if p]
    name = next((p for p in pieces if not p[0].isdigit()), "")
    street = next((p for p in pieces if p[0].isdigit()), "")
    searches = [s for s in (name, street) if s]
    if len(pieces) == 1:  # a name that starts with a number, "99 Old Trees Durian"
        name = pieces[0]
    return Shared(name=name[:MAX_NAME_CHARS].strip(), postcode=postcode, searches=searches)


def words_beside(text: str) -> Shared:
    """The place named in a message around its links."""
    return parse_words(_LINK_RE.sub("\n", text))


class Follower:
    """Where a short link goes. Reads redirect headers only, never a page."""

    def __init__(self, client_fn: Callable[[], object]):
        self._client_fn = client_fn

    async def __call__(self, link: str) -> Optional[str]:
        """The full Google Maps address behind ``link``, or None."""
        try:
            return await asyncio.wait_for(self._follow(link), FOLLOW_TIMEOUT_SECONDS)
        except Exception as exc:  # the exception's text can hold the address
            logger.warning("maps link result=error error_type=%s", type(exc).__name__)
            return None

    async def _follow(self, link: str) -> Optional[str]:
        client = self._client_fn()
        parts = _split(link)
        if client is None or parts is None:
            return None
        for _ in range(MAX_HOPS):
            # Rebuilt from the checked id, so nothing else a stranger wrote is sent.
            asked = f"https://{SHORT_HOST}{parts.path}"
            async with client.stream(  # type: ignore[attr-defined]
                "GET", asked, follow_redirects=False, timeout=FOLLOW_TIMEOUT_SECONDS
            ) as resp:
                status, location = resp.status_code, resp.headers.get("location")
            if status not in (301, 302, 303, 307, 308) or not location:
                logger.info("maps link result=no_redirect status=%s", status)
                return None
            link = urljoin(asked, location)
            parts = _split(link)
            if parts is None:
                logger.warning("maps link result=refused")
                return None
            if parts.hostname != SHORT_HOST:
                return link
        logger.warning("maps link result=too_many_hops")
        return None
