#!/usr/bin/env python3
"""Merge + dedupe + classify carpark sources into carparks_enriched.json.

Spine: carparks_geocoded.json (existing ids link to the live availability feed).
Adds Google/OSM-only carparks with new ids, dedupes by spatial proximity + name
similarity, re-geocodes SVY21-fallback entries via OneMap, attaches parsed LTA
rates, and classifies each carpark into a category.
"""
import json
import math
import os
import re
import ssl
import sys
import time
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from difflib import SequenceMatcher

# Build an SSL context. Prefer certifi's CA bundle (the system store is being
# intercepted in this environment, breaking verification); fall back to an
# unverified context for this public, keyless geocoding endpoint only.
try:
    import certifi
    SSL_CTX = ssl.create_default_context(cafile=certifi.where())
except Exception:
    SSL_CTX = ssl.create_default_context()

HERE = os.path.dirname(os.path.abspath(__file__))
BACKEND = os.path.dirname(HERE)

# One definition of "restricted" for the build and the live /api/parking/osm
# layer alike; see backend/restricted.py.
sys.path.insert(0, BACKEND)
from restricted import load_restricted_areas, point_in_ring  # noqa: E402

GEOCODED = os.path.join(BACKEND, "carparks_geocoded.json")
GOOGLE = os.path.join(HERE, "google_parking.json")
OSM = os.path.join(HERE, "osm_parking.json")
GOV_HDB = os.path.join(HERE, "gov_hdb.json")
GOV_URA = os.path.join(HERE, "gov_ura.json")
GOV_RATES = os.path.join(HERE, "gov_rates.json")
MANUAL_VOIDS = os.path.join(HERE, "manual_voids.json")
CENTRAL_AREA = os.path.join(HERE, "central_area.json")
SG_BOUNDARY = os.path.join(HERE, "sg_boundary.json")
EV = os.path.join(HERE, "ev_points.json")
ONEMOTORING = os.path.join(HERE, "onemotoring_rates.json")
MANUAL_RATES = os.path.join(HERE, "manual_rates.json")
CHECKED_LISTINGS = os.path.join(HERE, "checked_listings.json")
CARWASH_LOCATIONS = os.path.join(HERE, "carwash_locations.json")

# Flag a carpark as EV-capable if an LTA charging site sits within this radius.
EV_MATCH_M = 75.0


# Abbreviations expanded to their full multi-word form before tokenising, so
# both sides of a match agree (HDB names spell towns out; the operator lists
# abbreviate them, e.g. AMK -> Ang Mo Kio, CCK -> Choa Chu Kang).
_CW_ABBR = {"rd": "road", "st": "street", "ave": "avenue", "av": "avenue",
            "dr": "drive", "cres": "crescent", "cl": "close", "pl": "place",
            "upp": "upper", "ctrl": "central", "nth": "north", "sth": "south",
            "amk": "ang mo kio", "cck": "choa chu kang", "srg": "serangoon",
            "lor": "lorong", "tpy": "toa payoh"}

# Road-type words that don't identify the town. Dropped from the key because
# the operator lists label streets loosely (QE lists "130A AMK Ave 3" where HDB
# records the same block as "Street 12"); a block number is unique within a
# town, so block + town words is the reliable match.
_CW_GENERIC = {"avenue", "street", "road", "drive", "lane", "close", "crescent",
               "place", "link", "walk", "bow", "way", "view", "ring", "jalan",
               "lorong"}


def _cw_norm(block, street):
    """Normalise block + street into a match key: 'block|towntokens' (sorted,
    road-type words and numbers dropped)."""
    m = re.match(r"([0-9]+[a-z]?)", (block or "").strip().lower())
    if not m:
        return None
    s = re.sub(r"[^a-z0-9 ]", " ", (street or "").lower())
    s = re.sub(r"\bseng\s+kang\b", "sengkang", s)
    toks = []
    for t in s.split():
        toks.extend(_CW_ABBR.get(t, t).split())
    toks = sorted({t for t in toks if t not in _CW_GENERIC and not t.isdigit()})
    if not toks:
        return None
    return m.group(1) + "|" + "".join(toks)


def _cw_key_from_name(name):
    m = re.match(r"(?:BLO?C?K\s*)?([0-9]+[A-Za-z]?)\s+(.+)", name or "", re.I)
    return _cw_norm(m.group(1), m.group(2)) if m else None

OUT = os.path.join(BACKEND, "carparks_enriched.json")
STATS = os.path.join(HERE, "STATS.md")
ONEMAP_CACHE = os.path.join(HERE, "onemap_regeocode_cache.json")

# Source-precedence dedupe. The same physical carpark is often pinned >60m apart
# across sources (gov uses the official centroid, Google the entrance), and their
# names rarely match textually, so a name-gated 60m merge left visible duplicates.
# Policy: gov (spine) is authoritative; Google then OSM fold into it. A candidate
# folds into an existing higher-or-equal-precedence record if it is within
# DEDUPE_HARD_M on PROXIMITY ALONE (catches same registered carpark, mismatched
# names), or within the looser DEDUPE_NAME_M when the names are also similar.
DEDUPE_HARD_M = 90.0   # merge on proximity alone (lower tier folds into higher tier)
DEDUPE_NAME_M = 150.0  # merge further out only when names are similar
NAME_SIM = 0.6         # name similarity threshold
GRID_DEG = 0.0014      # ~155m spatial-hash cells (covers DEDUPE_NAME_M with +/-1 neighbours)


def load(p):
    with open(p) as f:
        return json.load(f)


def load_opt(p, default):
    """Load a JSON file, or return `default` if it is missing.

    The Google / OSM / gov layers may be absent on a fresh deploy (git-ignored
    or not yet crawled); a missing layer degrades coverage but must not break
    the build. The geocoded spine is the only hard requirement.
    """
    try:
        return load(p)
    except FileNotFoundError:
        print(f"  (missing {os.path.basename(p)}, skipping that layer)", file=sys.stderr)
        return default


def haversine(lat1, lon1, lat2, lon2):
    R = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * R * math.asin(math.sqrt(a))


def norm_name(s):
    if not s:
        return ""
    s = s.lower()
    s = re.sub(r"\b(car\s*park|carpark|basement|multi[- ]?storey|surface|covered)\b", "", s)
    s = re.sub(r"[^a-z0-9 ]", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def name_sim(a, b):
    a, b = norm_name(a), norm_name(b)
    if not a or not b:
        return 0.0
    if a in b or b in a:
        return 1.0
    return SequenceMatcher(None, a, b).ratio()


# ---- OneMap re-geocode for SVY21 fallback entries -------------------------

def _open(req):
    try:
        return urllib.request.urlopen(req, timeout=20, context=SSL_CTX)
    except (ssl.SSLError, urllib.error.URLError) as e:
        if isinstance(e, urllib.error.HTTPError):
            raise
        if isinstance(e, urllib.error.URLError) and not isinstance(e.reason, ssl.SSLError):
            raise
        # last resort: intercepted/self-signed chain on a public endpoint
        unverified = ssl._create_unverified_context()
        return urllib.request.urlopen(req, timeout=20, context=unverified)


def onemap_search(q):
    """Query OneMap with retry/backoff on HTTP 429. Raises on persistent failure."""
    url = ("https://www.onemap.gov.sg/api/common/elastic/search?searchVal="
           + urllib.parse.quote(q) + "&returnGeom=Y&getAddrDetails=Y&pageNum=1")
    req = urllib.request.Request(url, headers={"User-Agent": "ehparkleh-v2/1.0"})
    backoff = 2.0
    for attempt in range(6):
        try:
            with _open(req) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code == 429 and attempt < 5:
                time.sleep(backoff)
                backoff = min(backoff * 2, 30)
                continue
            raise
    raise RuntimeError("onemap retries exhausted")


def regeocode_svy21(svy_entries):
    cache = {}
    if os.path.exists(ONEMAP_CACHE):
        cache = load(ONEMAP_CACHE)
    improved = 0
    attempted = 0
    failed = 0
    n = 0
    for cp in svy_entries:
        cid = cp["id"]
        n += 1
        if cid in cache:
            res = cache[cid]
        else:
            attempted += 1
            addr = cp.get("address", "")
            # try a few query variants: building name token, full address
            queries = []
            # building-ish token after BLK numbers
            stripped = re.sub(r"^BLK\s*[\w/]+\s*", "", addr, flags=re.I).strip()
            if stripped:
                queries.append(stripped)
            queries.append(addr)
            res = None
            transient_fail = False
            for q in queries:
                try:
                    d = onemap_search(q)
                except Exception as e:
                    print(f"  onemap err {cid}: {e}", file=sys.stderr)
                    transient_fail = True
                    break
                results = d.get("results") or []
                if results:
                    r0 = results[0]
                    try:
                        res = {"lat": float(r0["LATITUDE"]), "lon": float(r0["LONGITUDE"]),
                               "address": r0.get("ADDRESS"), "matched": r0.get("SEARCHVAL")}
                    except (KeyError, ValueError, TypeError):
                        res = None
                    if res:
                        break
                time.sleep(0.3)
            if transient_fail:
                # do NOT cache transient failures; leave for a future run
                failed += 1
                res = None
            else:
                cache[cid] = res  # cache definitive result (match or confirmed no-match)
            time.sleep(0.4)
            if n % 50 == 0:
                with open(ONEMAP_CACHE, "w") as f:
                    json.dump(cache, f)
                print(f"  progress {n}/{len(svy_entries)} improved={improved} failed={failed}", file=sys.stderr)
        if res:
            d = haversine(cp["lat"], cp["lon"], res["lat"], res["lon"])
            # accept only if it moved (a real different match) but stays in SG bounds
            if 1.15 <= res["lat"] <= 1.48 and 103.6 <= res["lon"] <= 104.1 and d > 1.0:
                cp["lat"] = res["lat"]
                cp["lon"] = res["lon"]
                cp["geocode_source"] = "onemap"
                cp["regeocoded_from"] = "svy21"
                improved += 1
    with open(ONEMAP_CACHE, "w") as f:
        json.dump(cache, f)
    return improved, attempted, failed


# ---- rates matching --------------------------------------------------------
# Words that say "this is a carpark" or "Singapore", not which one.
_PLACE_NOISE = {"car", "park", "carpark", "parking", "entrance", "entry", "exit", "the",
                "lobby", "basement", "surface", "multi", "storey", "multistorey", "covered",
                "cp", "singapore", "ntuc"}
# Words many places share. A name made only of these identifies nowhere.
_PLACE_GENERIC = {"mall", "centre", "center", "plaza", "point", "hub", "square", "city",
                  "shopping", "building", "tower", "complex", "public", "open", "hotel",
                  "road", "street", "central", "north", "south", "east", "west"}


def _place_parts(s):
    """A name as its parts, each a list of words: "LHN Parking - Lot One" is
    [["lhn"], ["lot", "one"]]. Plurals are folded ("Orchard Towers")."""
    parts = []
    for part in re.split(r"\s[-–|]\s|[/@(),]|\b(?:at|in)\b", (s or "").lower()):
        words = [w[:-1] if len(w) > 4 and w.endswith("s") and not w.endswith("ss") else w
                 for w in re.findall(r"[a-z0-9]+", re.sub(r"['’]", "", part))]
        words = [w for w in words if w not in _PLACE_NOISE]
        if words:
            parts.append(words)
    return parts


def _flat(parts):
    return [w for part in parts for w in part]


def _base_words(s):
    """The words of a name outside its brackets."""
    return _flat(_place_parts(re.sub(r"\([^)]*\)", " ", s or "")))


def _shared_base_names(row_names):
    """Base names carried by several rate rows that differ only in brackets, such
    as "IKEA (Alexandra)" and "IKEA (Tampines)". The base alone picks neither."""
    full = defaultdict(set)
    for name in row_names:
        full[tuple(_base_words(name))].add(tuple(_flat(_place_parts(name))))
    return {base for base, names in full.items() if len(names) > 1}


def names_same_place(listing, row, shared_bases=frozenset()):
    """Whether a listing whose name contains (or sits inside) a rate row's name is
    really that place. A wrong price is worse than none, so all must hold:

    - whole words match: "Public Car Park" is not "Republic Plaza";
    - the shorter name starts the longer one, or a part of it. Words in front make
      it somewhere else: "Alexandra Central Mall" is not "Central Mall";
    - the shorter name identifies a place: "Central" alone does not;
    - a one-word listing is only stretched over generic words: "Suntec" is "Suntec
      City", but "Greenwich Carpark" is not "Greenwich V";
    - a base name shared by several rows needs its bracket too.
    """
    lparts, rparts = _place_parts(listing), _place_parts(row)
    base = _base_words(row)
    if tuple(base) in shared_bases:
        base = _flat(rparts)
        rparts = [base]
    lwords, rwords = _flat(lparts), _flat(rparts)
    if not lwords or not base:
        return False
    if lwords in (base, rwords):
        return True

    def identifies(words):
        return not all(w in _PLACE_GENERIC or w.isdigit() for w in words)

    if any(part in rparts and identifies(part) for part in lparts):
        return True

    def starts_a_part(short, parts):
        words, i = _flat(parts), 0
        for part in parts:
            if words[i:i + len(short)] == short:
                rest = words[i + len(short):]
                if len(short) > 1 or parts is lparts or not identifies(rest):
                    return True
            i += len(part)
        return False

    if len(lwords) < len(base):
        return identifies(lwords) and starts_a_part(lwords, rparts)
    return identifies(base) and starts_a_part(base, lparts)


def build_rate_index(rates):
    """(normalised name, row, names_same_place's shared bases) for each rate row."""
    shared = _shared_base_names(r["carpark"] for r in rates)
    return [(norm_name(r["carpark"]), r, shared) for r in rates]


# A listing (normalised) and the rate row that is the same place under a name no
# rule can connect. Each was checked by hand.
_ROW_FOR_LISTING = {
    "compass one": "Compass Point",  # renamed in 2016
    "singpost centre": "Singapore Post Centre",
    "singapore turf club b": "Singapore Turf Club (STC)",
    "east coast park e1 off street": "East Coast Park E1/E2/E3 Off-Street",
    "east coast park e2 off street": "East Coast Park E1/E2/E3 Off-Street",
    "east coast park e3 off street": "East Coast Park E1/E2/E3 Off-Street",
}


def match_rate(name, rate_idx):
    """The rate row for this very place, or None. How alike two names look is no
    evidence: Middle Road once took Neil Road's price that way."""
    n = norm_name(name)
    if not n:
        return None
    row = _ROW_FOR_LISTING.get(n)
    letters = n.replace(" ", "")  # "YewTee Point" is "Yew Tee Point"
    best = None
    for rn, r, shared in rate_idx:
        if not rn:
            continue
        if letters == rn.replace(" ", "") or r["carpark"] == row:
            return r
        # One name inside the other proves nothing by itself: "Central" is
        # inside "Alexandra Central Mall". See names_same_place().
        if (best is None and (n in rn or rn in n) and min(len(n), len(rn)) >= 4
                and names_same_place(name, r["carpark"], shared)):
            best = r
    return best


# ---- checked listings -------------------------------------------------------
# checked_listings.json holds what a person confirmed about one listing and no
# matching rule can see. Each entry names one of:
#   same_as   the HDB carpark this Google pin is a second copy of
#   lta_rate  the LTA rate row that is certainly this place
#   free      an official page says parking here is free
LTA_RATES_YEAR = 2018  # LTA has not updated its off-street rate dataset since


def load_checked_listings(records):
    """The checked entries by record id, dropping any whose id no longer carries
    the name that was checked (GOOG ids shift if Google is crawled again)."""
    names = {e["id"]: (e.get("name") or "").strip() for e in records}
    checked = {}
    for row in load_opt(CHECKED_LISTINGS, []):
        if names.get(row["id"]) == row["name"]:
            checked[row["id"]] = row
        else:
            print(f"  WARNING: checked listing {row['id']} {row['name']!r} matched nothing",
                  file=sys.stderr)
    return checked


_HDB_NUMBER = r"([a-z]{1,4}\d{1,3}[a-z]{0,2})"


def _hdb_number_in(name):
    """The HDB carpark number a listing is named by: "C5 (Surface Car Park)" or
    "Blks 525-527 (J28)"."""
    m = (re.match(_HDB_NUMBER + r"(?![\w-])", name or "", re.I)
         or re.search(r"\(" + _HDB_NUMBER + r"\)", name or "", re.I))
    return m.group(1).upper() if m else None


def merge_hdb_copies(records, checked):
    """Fold each Google pin named by an HDB carpark number into that HDB carpark.

    HDB's point and Google's can be hundreds of metres apart on a long estate, so
    find_dup leaves both. The number settles it within DEDUPE_NAME_M; further out,
    only a pin checked by hand is folded. The HDB record and its id win. It keeps
    the folded pin's position, so chargers and live OSM pins beside that entrance
    still belong to it. Runs after ids are given out: GOOG ids must not shift.
    """
    hdb = {e["id"]: e for e in records if is_hdb_carpark(e) and "hdb" in e["sources"]}
    kept, folded = [], 0
    for e in records:
        target = None
        if e["id"].startswith("GOOG_"):
            named = hdb.get(_hdb_number_in(e.get("name")))
            if named and haversine(e["lat"], e["lon"], named["lat"], named["lon"]) <= DEDUPE_NAME_M:
                target = named
            else:
                target = hdb.get(checked.get(e["id"], {}).get("same_as"))
        if target is None:
            kept.append(e)
            continue
        target["sources"] += [s for s in e["sources"] if s not in target["sources"]]
        target.setdefault("merged_pins", []).append({"id": e["id"], "lat": e["lat"], "lon": e["lon"]})
        if e.get("osm_info"):
            target.setdefault("osm_info", e["osm_info"])
        folded += 1
    return kept, folded


def pin_positions(e):
    """Every position a carpark is known at: its own, then its folded pins'."""
    return [(e["lat"], e["lon"])] + [(p["lat"], p["lon"]) for p in e.get("merged_pins") or []]


def checked_rates(row, rates):
    """The rates a checked listing carries, or None. An LTA price says its year."""
    if row.get("free"):
        return {"category": "Free (checked)",
                "rates": {"weekday_1": {"raw": "Free parking", "subsequent_half_hour": 0.0,
                                        "per_half_hour": 0.0}},
                "source": row["source"], "checked": row["checked"]}
    lta = next((r for r in rates if r["carpark"] == row.get("lta_rate")), None)
    if lta is None:
        return None
    dated = {}
    for day, price in lta["rates"].items():
        dated[day] = dict(price) if price else price
        if price and price.get("raw") and not price.get("same_as"):
            # A few rows carry a worked example after " *"; the price stands before it.
            price_text = price["raw"].split(" *")[0].strip()
            dated[day]["raw"] = f"{price_text} ({LTA_RATES_YEAR} price)"
    return {"category": lta["category"], "rates": dated, "as_of": LTA_RATES_YEAR,
            "checked": row["checked"]}


# ---- OneMotoring indicative rates (private/mall carparks) ------------------
# LTA's OneMotoring publishes a rate GUIDE for commercial carparks absent from
# the HDB/URA/LTA datasets. It carries no coordinates, so we join by name at high
# precision (exact, or distinctive-token containment) against the record name and
# its Google alias. A generic-token-only overlap (e.g. "shopping centre") is
# rejected, since a wrong rate is worse than none. Rates are indicative, so we
# keep the raw strings and label them a guide.
_OM_STOP = {"car", "park", "carpark", "parking", "entrance", "entry", "the",
            "lobby", "basement", "cp", "at", "to", "block", "blk"}
_OM_GENERIC = {"mall", "centre", "center", "plaza", "point", "hub", "square",
               "city", "shopping", "building", "tower", "complex", "park", "the",
               "carpark"}


def _om_norm(s):
    s = (s or "").lower()
    s = re.sub(r"\([^)]*\)", " ", s)          # drop parentheticals, e.g. "(North Wing)"
    s = re.sub(r"[^a-z0-9 ]", " ", s)
    return " ".join(t for t in s.split() if t not in _OM_STOP)


def _om_distinctive(n):
    return any(t not in _OM_GENERIC for t in n.split())


def _om_summary(s):
    """Compact one-line summary of a OneMotoring weekday rate string."""
    if not s:
        return None
    t = re.sub(r"\s+", " ", s).strip()
    if t in ("-", ""):
        return None
    low = t.lower()
    fh = re.search(r"\$?\s*(\d+\.\d{2})\s*(?:for\s*)?(?:the\s*)?1st\s*hr", low)
    sub = re.search(r"\$?\s*(\d+\.\d{2})\s*(?:for\s*)?(?:the\s*)?"
                    r"(?:sub\.?|subsequent|per|every|next|/)\D{0,6}?(\d{1,3})\s*min", low)
    if fh and sub:
        return f"${fh.group(1)} 1st hr, ${sub.group(1)}/{sub.group(2)}min"
    ent = re.search(r"\$?\s*(\d+\.\d{2})\s*per\s*entry", low)
    if ent:
        return f"${ent.group(1)} per entry"
    core = t.split(":", 1)[-1].strip() if ":" in t else t
    return core[:58] + ("…" if len(core) > 58 else "")


def _om_rates_blob(row):
    wk = _om_summary(row.get("weekday_before")) or _om_summary(row.get("weekday_after"))
    raw = f"{wk} (indicative)" if wk else "Indicative rate (LTA guide)"
    return {
        "category": "Indicative (LTA OneMotoring guide)",
        "rates": {
            "weekday_1": {"raw": raw},
            "saturday": {"raw": row.get("saturday") or None},
            "sunday_publicholiday": {"raw": row.get("sunday_ph") or None},
        },
    }


def is_hdb_carpark(e):
    """A carpark on HDB's own numbering, from the live-availability spine. Its price
    is HDB's standard rate or none: an operator's price can only reach it through a
    word in its block address or the Google name of the mall next door."""
    return e.get("availability_key") is not None and e["availability_key"] == e.get("id")


def is_season_only(e):
    """HDB lists no short-term parking here and we hold no rate."""
    st = (e.get("hdb_info") or {}).get("short_term_parking")
    return not e.get("rates") and str(st).upper() == "NO"


# Listings that lost a wrong LTA price. They read "Rate unknown" rather than take
# a OneMotoring price they never showed: that guide gets no new listings.
_NOT_FROM_ONEMOTORING = {"Tong Eng Building Car Park"}


def attach_onemotoring(records, om_rows):
    idx = [(_om_norm(r.get("name")), r) for r in om_rows if r.get("name")]
    idx = [(n, r) for n, r in idx if n]
    shared = _shared_base_names(r["name"] for _, r in idx)

    def find(*names):
        for name in names:
            n = _om_norm(name)
            if not n or not _om_distinctive(n):
                continue
            for on, r in idx:                        # exact normalised name
                if n == on and tuple(_base_words(r["name"])) not in shared:
                    return r
            for on, r in idx:                        # distinctive-token containment
                short = n if len(n) < len(on) else on
                if ((n in on or on in n) and min(len(n), len(on)) >= 7
                        and _om_distinctive(short) and names_same_place(name, r["name"], shared)):
                    return r
        return None

    count = 0
    for e in records:
        if e.get("rates") or is_hdb_carpark(e) or e.get("name") in _NOT_FROM_ONEMOTORING:
            continue
        hit = find(e.get("name"), e.get("google_name"))
        if hit:
            e["rates"] = _om_rates_blob(hit)
            if "onemotoring" not in e.get("sources", []):
                e.setdefault("sources", []).append("onemotoring")
            count += 1
    return count


def attach_manual_rates(records, rows):
    """Hand-curated indicative rates for specific carparks (heartland malls not in
    OneMotoring). Each row has a distinctive `match` substring plus a source URL
    and check date, so provenance stays auditable. Matches record name / Google
    alias / address; fills only carparks that still have no rate."""
    # A curated needle like "Punggol Coast Mall" can also appear in the name of a
    # non-carpark POI beside it ("Delivery Waiting Bay ... at Punggol Coast Mall").
    # Skip anything that reads as a loading/drop-off/motorcycle point, not a carpark.
    junk = ("delivery", "waiting bay", "drop-off", "drop off", "loading",
            "motorcycle", "lobby")
    count = 0
    for row in rows:
        needle = (row.get("match") or "").lower().strip()
        summary = (row.get("weekday") or "").strip()
        if not needle:
            continue
        for e in records:
            if e.get("rates") or is_hdb_carpark(e):
                continue
            name = ((e.get("name") or "") + " " + (e.get("google_name") or "")).lower()
            if any(j in name for j in junk):
                continue
            hay = " ".join([e.get("name") or "", e.get("google_name") or "",
                            e.get("address") or ""]).lower()
            if needle in hay:
                e["rates"] = {
                    "category": "Indicative (curated)",
                    "rates": {"weekday_1": {"raw": f"{summary} (indicative)" if summary
                                            else "Indicative rate"}},
                    "source": row.get("source"),
                    "checked": row.get("checked"),
                }
                if "manual" not in e.get("sources", []):
                    e.setdefault("sources", []).append("manual")
                count += 1
    return count


# ---- classification --------------------------------------------------------

MALL_KW = ["mall", "plaza", "centre", "center", "junction", "city", "point",
           "hub", "square", "shopping", "galleria", "complex", "atrium",
           "the star", "vivocity", "jewel", "jem", "westgate", "tampines 1"]
PRIVATE_KW = ["tower", "building", "office", "hotel", "residenc", "condo",
              "apartment", "club", "hospital", "medical", "industrial", "park "]

# Real malls that carry no mall keyword (or are mis-sourced), so keyword bucketing
# alone dumps them into the wrong category. Checked first in classify().
MALL_WHITELIST = re.compile(
    r"313@somerset|\bnex\b|compass one|white sands|great world|katong v|"
    r"\bkap\b|jcube|one holland village|kallang wave",
    re.I,
)
# Facilities that DO carry a mall keyword ("hub"/"centre"/"point") but are not
# malls, so the keyword rule mislabels them. Forced to Commercial/Private.
NON_MALL = re.compile(
    r"hospital|sports hub|sports complex|sports centre|stadium|arts centre|"
    r"cultural centre|community (?:club|centre|hub)|\bsgx\b|prison|"
    r"polytechnic|\bpoly\b|\bdepot\b|institute|university|college",
    re.I,
)


def classify(cp):
    sources = cp.get("sources", [])
    # Use both the record name and Google's folded-in facility name, since the
    # canonical name on a merged record is often the gov block address while the
    # mall/facility signal lives in the Google alias.
    names = ((cp.get("name") or cp.get("address") or "")
             + " " + (cp.get("google_name") or "")).lower()
    gtype = (cp.get("google_primary_type") or "").lower()

    # Known malls win first (overrides source + keyword rules; fixes NEX tagged
    # HDB and Compass One / 313@Somerset tagged Private).
    if MALL_WHITELIST.search(names):
        return "Mall"
    # HDB blocks named as such but google/osm-only (mis-binned to Private).
    if re.search(r"\bblk\b|\bhdb\b", names) and "ura" not in sources:
        return "HDB Estate"
    if "ura" in sources:
        return "Street (URA)"
    # Registered HDB carparks are authoritative: classify by source BEFORE name,
    # so an HDB block whose address contains "... Centre" is not mislabelled Mall.
    if "hdb" in sources:
        return "HDB Estate"
    # Facilities carrying a mall keyword but that aren't malls (hospitals, sports
    # hubs, SGX, polytechnics).
    if NON_MALL.search(names):
        return "Commercial/Private"
    if any(k in names for k in MALL_KW):
        return "Mall"
    if any(k in names for k in PRIVATE_KW):
        return "Commercial/Private"
    if gtype in ("parking_garage", "parking_lot"):
        return "Commercial/Private"
    if "lta" in sources:
        return "HDB Estate"
    if "osm" in sources or "google" in sources:
        return "Commercial/Private"
    return "Unclassified"


# ---- EV charger attribution -------------------------------------------------

def attribute_ev_chargers(merged, ev_points):
    """Flag carparks that have LTA charging, attributing each charging site to
    the single nearest carpark within EV_MATCH_M.

    Flagging every carpark inside the radius advertised one charger bank on up
    to four different cards (two HDB blocks and two street records all claimed
    the Kelantan Lane site): counts double-counted real infrastructure and sent
    drivers to carparks whose badge was false. Nearest-only attribution keeps
    the same 75m reach but lets each site speak for exactly one carpark; ties
    break on id so rebuilds are reproducible. A carpark nobody is nearest to
    shows no EV info.
    """
    def grid_key(lat, lon):
        return (round(lat / GRID_DEG), round(lon / GRID_DEG))

    cp_grid = defaultdict(list)
    for idx, e in enumerate(merged):
        for lat, lon in pin_positions(e):
            cp_grid[grid_key(lat, lon)].append((idx, lat, lon))

    # Site -> its winning carpark (index), aggregating connectors when several
    # sites share a nearest carpark.
    claimed = defaultdict(lambda: ([], set(), []))
    for p in ev_points:
        gk = grid_key(p["lat"], p["lon"])
        best = None
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for idx, lat, lon in cp_grid.get((gk[0] + dx, gk[1] + dy), []):
                    e = merged[idx]
                    d = haversine(lat, lon, p["lat"], p["lon"])
                    if d > EV_MATCH_M:
                        continue
                    cand = (d, e["id"])
                    if best is None or cand < best:
                        best = cand + (idx,)
        if best is None:
            continue
        cp_ids, operators, powers = claimed[best[2]]
        for c in p["connectors"]:
            cp_ids.append(c["evCpId"])
            if c.get("operator"):
                operators.add(c["operator"])
            try:
                powers.append(float(c.get("powerRating")))
            except (TypeError, ValueError):
                pass

    flagged = 0
    for idx, (cp_ids, operators, powers) in claimed.items():
        e = merged[idx]
        e["ev"] = True
        e["ev_cp_ids"] = sorted(set(cp_ids))
        e["ev_total"] = len(e["ev_cp_ids"])
        e["ev_operators"] = sorted(operators)
        e["ev_max_power_kw"] = max(powers) if powers else None
        flagged += 1
    return flagged


# ---- main ------------------------------------------------------------------

def main():
    geocoded = load(GEOCODED)  # required: the live-availability spine
    google = load_opt(GOOGLE, [])
    osm = load_opt(OSM, [])
    hdb = {x["id"]: x for x in load_opt(GOV_HDB, [])}
    ura = load_opt(GOV_URA, [])
    rates = load_opt(GOV_RATES, [])

    rate_idx = build_rate_index(rates)

    # 1) spine from geocoded (preserve ids + availability link)
    spine = []
    for cp in geocoded:
        gh = hdb.get(cp["id"])
        # Prefer HDB's official per-carpark coordinates over the address-geocoded
        # ones. OneMap collapsed many distinct carparks on the same street onto a
        # single shared point (stacked map markers); the HDB dataset gives each
        # carpark its true distinct location, and also fixes the SVY21 fallbacks.
        lat, lon, gsrc = cp["lat"], cp["lon"], cp.get("source")
        if gh and isinstance(gh.get("lat"), (int, float)) and isinstance(gh.get("lon"), (int, float)):
            lat, lon, gsrc = gh["lat"], gh["lon"], "hdb_official"
        entry = {
            "id": cp["id"],
            "name": cp.get("address"),
            "address": cp.get("address"),
            "lat": lat,
            "lon": lon,
            "geocode_source": gsrc,
            "availability_key": cp["id"],  # links to live availability feed
            "sources": ["hdb"] if gh else ["lta"],
            "type": cp.get("type"),
            # HDB's own crawl is the authority on free parking; the geocoded
            # record's copy lags it (14 carparks were served NO while HDB said
            # Sun & PH, hiding them from the Free Sun & PH filter).
            "free_parking": gh.get("free_parking") if gh else cp.get("free_parking"),
            "rates": None,
            "google_primary_type": None,
        }
        if gh:
            entry["hdb_info"] = {
                "car_park_type": gh.get("car_park_type"),
                "short_term_parking": gh.get("short_term_parking"),
                "night_parking": gh.get("night_parking"),
                "free_parking": gh.get("free_parking"),
                "car_park_decks": gh.get("car_park_decks"),
                "gantry_height": gh.get("gantry_height"),
                "car_park_basement": gh.get("car_park_basement"),
            }
        spine.append(entry)

    # 3) re-geocode SVY21 fallback via OneMap
    svy = [e for e in spine if e["geocode_source"] == "svy21"]
    print(f"re-geocoding {len(svy)} SVY21 entries via OneMap...", file=sys.stderr)
    svy21_improved, svy21_attempted, svy21_failed = regeocode_svy21(svy)
    print(f"  improved {svy21_improved}/{len(svy)} (failed {svy21_failed})", file=sys.stderr)

    # add URA as spine entries (own ids, own availability link)
    for u in ura:
        spine.append({
            "id": u["id"],
            "name": u.get("name"),
            "address": u.get("name"),
            "lat": u["lat"],
            "lon": u["lon"],
            "geocode_source": "ura",
            "availability_key": u.get("pp_code"),
            "sources": ["ura"],
            "type": "STREET/URA",
            "free_parking": None,
            "rates": None,
            "google_primary_type": None,
            "ura_info": {"lot_counts": u.get("lot_counts"), "total_lots": u.get("total_lots")},
        })

    merged = spine

    # spatial grid for dedupe lookups
    def grid_key(lat, lon):
        return (round(lat / GRID_DEG), round(lon / GRID_DEG))

    grid = defaultdict(list)
    for e in merged:
        grid[grid_key(e["lat"], e["lon"])].append(e)

    def find_dup(lat, lon, name):
        """Find the existing carpark this candidate duplicates, or None.

        The gov spine is added first, then Google, then OSM, so any match is an
        authoritative-or-earlier source the candidate should fold INTO (its coords
        and id win). Merge on proximity alone within DEDUPE_HARD_M (handles the same
        registered carpark pinned at slightly different coords with mismatched
        names); extend to DEDUPE_NAME_M only when the names are also similar.
        """
        gk = grid_key(lat, lon)
        best = None
        best_d = DEDUPE_NAME_M
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for e in grid.get((gk[0] + dx, gk[1] + dy), []):
                    d = haversine(lat, lon, e["lat"], e["lon"])
                    if d > DEDUPE_NAME_M:
                        continue
                    s = name_sim(name, e.get("name") or e.get("address"))
                    same = d <= DEDUPE_HARD_M or (s >= NAME_SIM and d <= DEDUPE_NAME_M)
                    if same and d < best_d:
                        best_d, best = d, e
        return best

    merges = 0
    new_google = 0
    new_osm = 0
    gid = 0
    oid = 0

    # 2) merge Google-discovered carparks
    for g in google:
        lat = g.get("location", {}).get("latitude") if isinstance(g.get("location"), dict) else g.get("lat")
        lon = g.get("location", {}).get("longitude") if isinstance(g.get("location"), dict) else g.get("lon")
        if lat is None or lon is None:
            continue
        nm = g.get("displayName", {}).get("text") if isinstance(g.get("displayName"), dict) else g.get("name")
        ptype = g.get("primaryType") or g.get("primary_type")
        dup = find_dup(lat, lon, nm)
        if dup:
            if "google" not in dup["sources"]:
                dup["sources"].append("google")
            if ptype and not dup.get("google_primary_type"):
                dup["google_primary_type"] = ptype
            if g.get("id"):
                dup["google_place_id"] = g["id"]
            if nm and not dup.get("google_name"):
                dup["google_name"] = nm  # keep Google's facility name as an alias
            merges += 1
        else:
            gid += 1
            e = {
                "id": f"GOOG_{gid:05d}",
                "name": nm, "address": nm, "lat": lat, "lon": lon,
                "geocode_source": "google", "availability_key": None,
                "sources": ["google"], "type": None, "free_parking": None,
                "rates": None, "google_primary_type": ptype,
                "google_place_id": g.get("id"),
            }
            merged.append(e)
            grid[grid_key(lat, lon)].append(e)
            new_google += 1

    # merge OSM
    for o in osm:
        lat, lon = o.get("lat"), o.get("lon")
        if lat is None or lon is None:
            continue
        nm = o.get("name")
        dup = find_dup(lat, lon, nm)
        if dup:
            if "osm" not in dup["sources"]:
                dup["sources"].append("osm")
            dup.setdefault("osm_info", {"osm_id": o.get("osm_id"), "access": o.get("access"),
                                        "fee": o.get("fee"), "parking_type": o.get("parking_type")})
            merges += 1
        else:
            oid += 1
            e = {
                "id": f"OSM_{oid:05d}",
                "name": nm, "address": nm, "lat": lat, "lon": lon,
                "geocode_source": "osm", "availability_key": None,
                "sources": ["osm"], "type": (o.get("parking_type") or "").upper() or None,
                "free_parking": None, "rates": None, "google_primary_type": None,
                "osm_info": {"osm_id": o.get("osm_id"), "access": o.get("access"),
                             "fee": o.get("fee"), "parking_type": o.get("parking_type")},
            }
            merged.append(e)
            grid[grid_key(lat, lon)].append(e)
            new_osm += 1

    # 3b) void parking inside restricted areas (camps / air / naval bases /
    # prisons): not publicly usable, so it must not appear as a parking option.
    # Runs after the OneMap re-geocode above, so entries are tested at their
    # corrected position: several SVY21-fallback coordinates land inside a camp
    # before re-geocoding and would otherwise be voided wrongly. Unlike the other
    # layers this one is NOT optional: load_restricted_areas() raises on a
    # missing or truncated polygon set rather than voiding nothing.
    restricted_areas = load_restricted_areas()

    before_void = len(merged)
    merged = [e for e in merged if not restricted_areas.contains(e["lat"], e["lon"])]
    voided_restricted = before_void - len(merged)
    print(f"voided {voided_restricted} carparks inside {len(restricted_areas)} restricted areas",
          file=sys.stderr)

    # 3c) drop the OSM coverage layer + apply the manual removal list.
    # OSM-only pins were the main source of construction-site / private / unnamed
    # junk, so we stop emitting them (OSM is still used above to corroborate/fold
    # during dedup). Then remove the satellite-verified Google junk, Google
    # condos, and the user-flagged entry listed in manual_voids.json.
    before_osm = len(merged)
    merged = [e for e in merged if not e["id"].startswith("OSM_")]
    dropped_osm = before_osm - len(merged)
    print(f"dropped {dropped_osm} standalone OSM carparks", file=sys.stderr)

    # 3c2) void carparks outside Singapore. Google/OSM pull in many Johor,
    # Malaysia carparks near the Causeway and Second Link (Legoland, Danga Bay,
    # CIQ parking). Point-in-polygon against the URA planning areas removes them
    # without hardcoding ids. Guard: only void when the boundary is present, so a
    # missing file can never empty the dataset.
    sg_rings = load_opt(SG_BOUNDARY, [])
    if sg_rings:
        sg_boxes = []
        for ring in sg_rings:
            lats = [p[0] for p in ring]
            lons = [p[1] for p in ring]
            sg_boxes.append((min(lats), max(lats), min(lons), max(lons), ring))

        def in_singapore(lat, lon):
            for mnlat, mxlat, mnlon, mxlon, ring in sg_boxes:
                if mnlat <= lat <= mxlat and mnlon <= lon <= mxlon and point_in_ring(lat, lon, ring):
                    return True
            return False

        before_sg = len(merged)
        merged = [e for e in merged if in_singapore(e["lat"], e["lon"])]
        voided_sg = before_sg - len(merged)
        print(f"voided {voided_sg} carparks outside Singapore "
              f"({len(sg_boxes)} planning-area rings)", file=sys.stderr)
    else:
        voided_sg = 0
        print("  (no sg_boundary.json; skipping Singapore-boundary void)", file=sys.stderr)

    # 3c3) void POIs a car driver can never use: delivery/loading bays, bicycle
    # and motorcycle parking, bus depots, drop-off points, and heavy-vehicle /
    # coach (tour-bus) parks. Real parking "garages" are kept (garage = a car park
    # here, and they carry none of these tokens); a combined facility named
    # "Car Park & Coach Park" is kept too, since cars can park there.
    non_car_re = re.compile(
        r"delivery waiting bay|waiting bay|loading[ /]|unloading|"
        r"bicycle|bike park|bike rack|motorcycle parking|"
        r"drop[- ]?off point|pick[- ]?up point|pickup/dropoff|gobike|"
        r"bus depot|bus terminal|take bus|heavy vehicle",
        re.I,
    )

    def is_non_car(e):
        name = (e.get("name") or "") + " " + (e.get("google_name") or "")
        low = name.lower()
        if non_car_re.search(name):
            return True
        # Coach (tour-bus) parks, unless the same facility also has a car park.
        if "coach park" in low and "car park" not in low:
            return True
        return False

    before_junk = len(merged)
    merged = [e for e in merged if not is_non_car(e)]
    voided_junk = before_junk - len(merged)
    print(f"voided {voided_junk} non-car-parking POIs (delivery/bike/bus/heavy-vehicle/coach)",
          file=sys.stderr)

    voids = set(load_opt(MANUAL_VOIDS, []))
    missing = voids - {e["id"] for e in merged}
    if missing:
        print(f"  WARNING: {len(missing)} manual_void ids matched nothing: {sorted(missing)}",
              file=sys.stderr)
    before_manual = len(merged)
    merged = [e for e in merged if e["id"] not in voids]
    voided_manual = before_manual - len(merged)
    print(f"voided {voided_manual} carparks from manual_voids.json", file=sys.stderr)

    # 3d2) fold Google's second copies of HDB carparks into the HDB record.
    checked = load_checked_listings(merged)
    merged, hdb_copies = merge_hdb_copies(merged, checked)
    print(f"folded {hdb_copies} Google copies into their HDB carpark", file=sys.stderr)

    # 3e) flag carparks that have EV charging nearby (LTA DataMall EVC batch).
    # Static location layer only: which carparks HAVE chargers, how many
    # connectors, and which operators. Live per-connector availability is
    # fetched at request time in main.py using the evCpIds recorded here.
    ev_points = load_opt(EV, [])
    ev_flagged = attribute_ev_chargers(merged, ev_points)
    print(f"flagged {ev_flagged} carparks with EV charging "
          f"(nearest within {EV_MATCH_M:.0f}m of {len(ev_points)} EV sites)", file=sys.stderr)

    # 3f) car wash. Scoped to HDB carparks (self-service machines are an HDB-MSCP
    # thing). Flagged only from the two operators' published block lists (Beaver +
    # QE Car Care), matched by block + town. Google's car_wash layer was dropped:
    # its POIs don't distinguish an in-MSCP self-service machine from a petrol-
    # kiosk or standalone wash, and proximity-matching pinned those to the nearest
    # HDB carpark, so it produced false positives. The operator lists are the
    # authoritative source for MSCP self-service machines.
    carwash_flagged = 0
    curated = load_opt(CARWASH_LOCATIONS, {})
    cur_keys = {}
    for loc in curated.get("locations", []):
        k = _cw_norm(loc.get("block", ""), loc.get("street", ""))
        if k:
            cur_keys.setdefault(k, loc.get("operator") or "Self-service")
    for e in merged:
        if "hdb" not in e.get("sources", []) or e.get("carwash"):
            continue
        k = _cw_key_from_name(e.get("name") or e.get("address") or "")
        if k and k in cur_keys:
            e["carwash"] = True
            e["carwash_operator"] = cur_keys[k]
            carwash_flagged += 1
    print(f"flagged {carwash_flagged} carparks with a car wash "
          f"(from Beaver + QE published lists)", file=sys.stderr)

    # Central Area geofence (URA planning areas) for the HDB/URA standard rate:
    # $1.20/30min inside the Central Area, $0.60/30min elsewhere.
    central_boxes = []
    for ring in load_opt(CENTRAL_AREA, []):
        lats = [p[0] for p in ring]
        lons = [p[1] for p in ring]
        central_boxes.append((min(lats), max(lats), min(lons), max(lons), ring))

    def in_central(lat, lon):
        for mnlat, mxlat, mnlon, mxlon, ring in central_boxes:
            if mnlat <= lat <= mxlat and mnlon <= lon <= mxlon and point_in_ring(lat, lon, ring):
                return True
        return False

    def standard_rate(central):
        per, cap = (1.20, 20) if central else (0.60, 12)
        zone = "Central Area" if central else "non-Central"
        return {
            "category": f"HDB/URA standard ({zone})",
            "rates": {"weekday_1": {
                "raw": f"${per:.2f} / 30 min (max ${cap}/day)",
                "subsequent_half_hour": per,
                "per_half_hour": per,
            }},
        }

    # 3d) name hygiene: strip zero-width chars + listing spam ("OPEN NOW"), and
    # backfill a generic/empty name from the Google alias where we have a better
    # one. Code-only names ("Q96") are left alone: they are real gov carparks.
    _ZW = {ord(c): None for c in "​‌‍﻿"}
    _GENERIC = {"", "parking", "car park", "carpark", "unnamed", "unnamed carpark",
                "open air car park", "multi-storey carpark", "multistorey carpark"}

    def _clean(s):
        if not s:
            return s
        s = s.translate(_ZW)
        s = re.sub(r"\s*[-–]?\s*open now\b\.?", "", s, flags=re.I)
        return re.sub(r"\s+", " ", s).strip()

    for e in merged:
        for k in ("name", "address", "google_name"):
            if e.get(k):
                e[k] = _clean(e[k])
        nm = (e.get("name") or "").strip().lower()
        gn = (e.get("google_name") or "").strip()
        if nm in _GENERIC and gn and gn.lower() not in _GENERIC:
            e["name"] = gn

    # 4) attach rates + 5) classify
    rates_attached = 0
    standard_attached = 0
    checked_attached = Counter()
    for e in merged:
        src = set(e.get("sources", []))
        by_hand = checked_rates(checked.get(e["id"], {}), rates)
        if by_hand:
            e["rates"] = by_hand
            kind = "lta" if by_hand.get("as_of") else "manual"
            if kind not in e["sources"]:
                e["sources"].append(kind)
            checked_attached[kind] += 1
            e["category"] = classify(e)
            continue
        # HDB carparks follow the HDB standard schedule, never the LTA off-street
        # rate dataset. Matching them by name mis-stamps CBD rates onto heartland
        # town-centre blocks (e.g. "... CENTRAL" -> a "South & CBD" $2.20/hr row),
        # so skip the dataset match for anything HDB-sourced.
        r = None if "hdb" in src else match_rate(e.get("name") or e.get("address"), rate_idx)
        if r:
            e["rates"] = {"category": r.get("category"), "rates": r.get("rates")}
            if "lta" not in e["sources"]:
                e["sources"].append("lta")
            rates_attached += 1
        else:
            # No exact dataset rate: apply the published HDB/URA standard schedule
            # to gov carparks that actually offer short-term parking.
            st = (e.get("hdb_info") or {}).get("short_term_parking")
            offers = ("hdb" in src and (not st or str(st).upper() != "NO")) or ("ura" in src)
            if offers:
                e["rates"] = standard_rate(in_central(e["lat"], e["lon"]))
                standard_attached += 1
        e["category"] = classify(e)

    # 6) OneMotoring indicative rates for private/mall carparks still unrated.
    om_rows = load_opt(ONEMOTORING, [])
    om_attached = attach_onemotoring(merged, om_rows)
    print(f"attached OneMotoring indicative rates to {om_attached} carparks "
          f"(of {len(om_rows)} guide rows)", file=sys.stderr)

    # 7) hand-curated indicative rates (heartland malls not in OneMotoring).
    manual_rows = load_opt(MANUAL_RATES, [])
    manual_attached = attach_manual_rates(merged, manual_rows)
    print(f"attached hand-curated indicative rates to {manual_attached} carparks "
          f"(of {len(manual_rows)} curated rows)", file=sys.stderr)

    # 8) void business POIs + private/restricted lots. Google surfaces valet firms,
    # petrol stations, workshops, recycling depots, private condos, members' clubs
    # and staff-only lots as "Commercial/Private" carparks; the public can't park a
    # car at any of them. Only touch google/osm-only records with NO rate: anything
    # carrying an hdb/ura/lta/onemotoring source (or a real rate) is a genuine bay
    # with a bad Google alias, so it is kept.
    restricted_re = re.compile(
        r"valet|chauffeur|petrol|fuel station|加油|charging station|ev charging|"
        r"workshop|customs|recycling|warehouse|technolog|board point|"
        r"condominium|\bmansions?\b|country club|golf club|members? club|"
        r"guest parking|staff car ?park|private car ?park|dormitory|consulate|embassy",
        re.I,
    )

    def is_non_public(e):
        if e.get("category") != "Commercial/Private":
            return False
        if set(e.get("sources", [])) - {"google", "osm"}:
            return False
        if e.get("rates"):
            return False
        name = (e.get("name") or "") + " " + (e.get("google_name") or "")
        return bool(restricted_re.search(name))

    before_np = len(merged)
    merged = [e for e in merged if not is_non_public(e)]
    voided_nonpublic = before_np - len(merged)
    print(f"voided {voided_nonpublic} business/private/restricted google-only POIs", file=sys.stderr)

    with open(OUT, "w") as f:
        json.dump(merged, f, indent=1)

    # 6) stats
    cat_counts = Counter(e["category"] for e in merged)
    src_counts = Counter()
    for e in merged:
        for s in e["sources"]:
            src_counts[s] += 1
    final_svy = sum(1 for e in merged if e.get("geocode_source") == "svy21")

    lines = []
    lines.append("# Enriched Carpark Dataset: Stats\n")
    lines.append(f"Generated: {time.strftime('%Y-%m-%d %H:%M:%S')}\n")
    lines.append(f"**Total carparks:** {len(merged)}\n")
    lines.append("## By category\n")
    for c, n in cat_counts.most_common():
        lines.append(f"- {c}: {n}")
    lines.append("\n## By source (carparks tagged with each source)\n")
    for s, n in src_counts.most_common():
        lines.append(f"- {s}: {n}")
    lines.append("\n## Pipeline\n")
    lines.append(f"- Spine (existing geocoded ids preserved): {len(geocoded)}")
    lines.append(f"- URA street parking added: {len(ura)}")
    lines.append(f"- Google-discovered carparks (input): {len(google)} -> new ids added: {new_google}")
    lines.append(f"- OSM carparks (input): {len(osm)} -> new ids added: {new_osm}")
    lines.append(f"- Dedupe merges (Google/OSM folded into existing): {merges}")
    lines.append(f"- Dedupe policy: gov authoritative; fold within {DEDUPE_HARD_M:.0f}m proximity, or {DEDUPE_NAME_M:.0f}m when names match")
    lines.append(f"- Voided inside restricted areas ({len(restricted_areas)} camps/bases/prisons): {voided_restricted}")
    lines.append(f"- Voided outside Singapore (Johor etc.): {voided_sg}")
    lines.append(f"- Voided non-car-parking POIs (delivery/bike/bus/etc.): {voided_junk}")
    lines.append(f"- Voided business/private/restricted POIs: {voided_nonpublic}")
    lines.append(f"- Dropped standalone OSM carparks: {dropped_osm}")
    lines.append(f"- Voided from manual_voids.json (Google junk/condos + flagged): {voided_manual}")
    lines.append(f"- Google copies folded into their HDB carpark (same HDB number): {hdb_copies}")
    lines.append(f"- LTA rates attached: {rates_attached} (of {len(rates)} rate rows)")
    lines.append(f"- HDB/URA standard rates applied: {standard_attached}")
    lines.append(f"- Carparks flagged with EV charging: {ev_flagged} (of {len(ev_points)} EV sites)")
    lines.append(f"- Carparks flagged with a self-service car wash: {carwash_flagged}")
    lines.append(f"- OneMotoring indicative rates attached: {om_attached}")
    lines.append(f"- Hand-curated indicative rates attached: {manual_attached}")
    lines.append(f"- Checked by hand (checked_listings.json): {checked_attached['lta']} LTA prices from "
                 f"{LTA_RATES_YEAR}, {checked_attached['manual']} free")
    season_only = sum(1 for e in merged if is_season_only(e))
    no_price = sum(1 for e in merged if not e.get("rates"))
    lines.append(f"- No price: {no_price}, of which season parking only: {season_only}")
    lines.append(f"\n## Geocoding\n")
    lines.append(f"- SVY21 fallback before: 467")
    lines.append(f"- OneMap re-geocode attempts: {svy21_attempted} (rest cached)")
    lines.append(f"- OneMap transient failures (not cached, retry next run): {svy21_failed}")
    lines.append(f"- SVY21 entries improved via OneMap: {svy21_improved}")
    lines.append(f"- SVY21 fallback remaining: {final_svy}")
    with open(STATS, "w") as f:
        f.write("\n".join(lines) + "\n")

    print("\n".join(lines))


if __name__ == "__main__":
    main()
