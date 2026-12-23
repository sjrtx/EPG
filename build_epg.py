#!/usr/bin/env python3
"""Build a filtered XMLTV guide whose channel IDs match an M3U playlist.

Daily flow (GitHub Actions or local):
  1. download the playlist + every EPG source in config.json
  2. match each playlist channel to a source channel (exact id -> name -> fuzzy),
     honouring hand edits in channel_map.csv (method = manual / skip)
  3. write public/guide.xml.gz with only your channels, renamed to your tvg-ids

Standard library only. URLs (which may hold credentials) are never printed or written out.
Usage: python build_epg.py [--config config.json]
"""
import csv
import datetime as dt
import difflib
import gzip
import http.client
import html
import json
import os
import re
import sys
import tempfile
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape, quoteattr

ROOT = os.path.dirname(os.path.abspath(__file__))
UTC = dt.timezone.utc


# ---------------------------------------------------------------- helpers
def expand(s):
    """Replace ${VAR} with environment values (secrets live there, not in config)."""
    return re.sub(r"\$\{(\w+)\}", lambda m: os.environ.get(m.group(1), ""), s or "").strip()


RETRY_WAITS = (60, 120)  # seconds before the 2nd and 3rd try of a failed download
RETRY_BUDGET = 8 * 60    # most seconds one build may lose to failed downloads (the daily task is stopped after 1 h)
MAX_DOWNLOAD = 12 * 60   # a download crawling longer than this counts as failed (Strong8K's took 10 min on 12/15)
retry_spent = 0.0


def describe_error(e):
    """'HTTP 503 Service Unavailable' / 'URLError: gaierror 11001'. Never the URL: it contains the login."""
    if isinstance(e, urllib.error.HTTPError):
        return f"HTTP {e.code} {http.client.responses.get(e.code, '')}".strip()
    if isinstance(e, urllib.error.URLError) and isinstance(e.reason, Exception):
        return f"URLError: {type(e.reason).__name__} {getattr(e.reason, 'errno', None) or ''}".strip()
    return type(e).__name__


def download(url, dest):
    stop_at = time.monotonic() + MAX_DOWNLOAD
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (iptv-epg builder)"})
    with urllib.request.urlopen(req, timeout=300) as r, open(dest, "wb") as f:
        while True:
            chunk = r.read1(1 << 20)  # read1: whatever has arrived, so the time limit is checked on slow links too
            if not chunk:
                break
            f.write(chunk)
            if time.monotonic() > stop_at:
                raise TimeoutError
        if r.length:  # read1 does not complain when the server hangs up early
            raise http.client.IncompleteRead(b"", r.length)


def fetch(src, dest, label="download"):
    global retry_spent
    if re.match(r"https?://", src, re.I):
        for n, wait in enumerate(RETRY_WAITS + (None,), 1):
            began = time.monotonic()
            try:
                download(src, dest)
                if n > 1:
                    print(f"{label}: worked on try {n}", flush=True)
                break
            except Exception as e:
                retry_spent += time.monotonic() - began
                # 401/404/410 (wrong login or address) or a refused certificate: trying again won't help
                final = wait is None or getattr(e, "code", None) in (401, 404, 410) \
                    or type(getattr(e, "reason", None)).__name__ == "SSLCertVerificationError"
                if final or retry_spent + wait > RETRY_BUDGET:
                    raise
                print(f"{label}: try {n} failed ({describe_error(e)}); trying again in {wait} s", flush=True)
                time.sleep(wait)
                retry_spent += wait
    else:
        path = src if os.path.isabs(src) else os.path.join(ROOT, src)
        with open(path, "rb") as i, open(dest, "wb") as f:
            f.write(i.read())
    return dest


def open_maybe_gz(path):
    with open(path, "rb") as f:
        magic = f.read(2)
    return gzip.open(path, "rb") if magic == b"\x1f\x8b" else open(path, "rb")


def parse_time(s):
    """XMLTV time '20261213060000 +0000' -> aware datetime (None if unparseable)."""
    try:
        s = s.strip()
        t = dt.datetime.strptime(s[:14], "%Y%m%d%H%M%S")
        off = s[14:].strip()
        if re.fullmatch(r"[+-]\d{4}", off):
            sign = 1 if off[0] == "+" else -1
            delta = dt.timedelta(hours=int(off[1:3]), minutes=int(off[3:5]))
            return t.replace(tzinfo=dt.timezone(sign * delta))
        return t.replace(tzinfo=UTC)
    except Exception:
        return None


JUNK = re.compile(r"\b(uhd|fhd|hd|sd|4k|8k|hevc|h265|h264|raw|backup|vip|live|tv\s*channel|channel)\b")
# 'US: ', 'UK | ', 'AT&T: ', 'TV: ', 'CA EN: ', 'UK-NOWTV| '
PREFIX = re.compile(r"^\s*([a-z&+]{2,6}(?:[ -][a-z0-9]{2,6})?)\s*[:|]\s*", re.I)
NOT_COUNTRY = {"tv"}


def prefix_country(text):
    m = PREFIX.match(text or "")
    cc = re.split(r"[ -]", m.group(1).lower())[0] if m else ""
    return cc if re.fullmatch(r"[a-z]{2}", cc) and cc not in NOT_COUNTRY else ""


# US/Canada/Mexico station call signs: KTRK, WTVJ-DT, KXLN-LD
CALL = re.compile(r"\b([KWXC][A-Z]{2,3})(?:-?(?:DT|TV|LD|CD|LP|CA)\d?)?\b")
CALL_STOP = {"WEST", "WILD", "WORLD", "WWE", "KIDS", "KING", "WEEK", "CNBC", "CMT", "CNN", "CBS", "CW",
             "WAR", "WOW", "KISS", "CSPAN", "CINE", "COZI", "COMET", "CHARGE", "CLASSIC", "CRIME", "COURT",
             "XTRA", "CBC", "CTV", "CPAC", "CLIP", "WINE", "WEB", "WEATHER", "WOMEN", "CARS", "CASH",
             # ordinary words in channel names (CITY is Citytv Toronto: 'SPACE CITY' got its logo)
             "CITY", "WITH", "XITE", "WACO", "CAPE", "CLUB", "WNBA", "CENT", "COLD", "CASE", "CLEO", "CGTN",
             "KONG", "CHEF", "COMO", "COOK", "CASA", "CASO", "COME", "COPS", "CURB", "WARS", "XENA", "CUBS",
             "CLIO", "CRMZ", "CNNI", "CBBC", "CITV", "WETV", "WION", "WAPA", "CHILL", "CAFE", "CARE", "COOL",
             "CORE", "CUBE", "KICK", "KNOW", "WAVE", "WILL", "WISE", "WORD", "WORK", "XBOX"}


def call_signs(text):
    t = (text or "").upper()
    found = [c for c in CALL.findall(t) if c not in CALL_STOP and len(c) >= 4]
    # clearly marked stations: '(WLS)', '(KING)', 'WLS-DT' (even 3-letter ones and stop-list words like KING/WEEK)
    found += [c for pair in re.findall(r"\(([KW][A-Z]{2,3})\d?\)|\b([KW][A-Z]{2})-(?:DT|TV|LD|CD)\b", t)
              for c in pair if c and c not in found]
    # call sign right before its network: 'WSB ABC 2', 'KING NBC 5' (unambiguous, so stop-list words allowed)
    found += [c for c in re.findall(r"\b([KW][A-Z]{2,3})\s+(?:ABC|CBS|NBC|FOX|PBS|CW|IND|MNT|MYN|TEL|UNI)\b", t)
              if c not in found]
    return found


# ---------------------------------------------------------------- station lookup
# Locals named without a call sign ('US: FOX 8 HD [GREENSBORO]', 'US| CW ATLANTA HD'): network + city (+ channel
# number) -> call sign from stations.csv (Wikipedia affiliate lists; refresh with tools\fetch_stations.ps1).
STATIONS = []
NETWORK = re.compile(r"^(ABC|CBS|NBC|FOX|CW|PBS|TELEMUNDO|UNIVISION|MY\s?NETWORK\s?TV|MNTV|MYTV)(?=\d|\b)")  # 'ABC7 CHICAGO'
NOT_LOCAL = re.compile(r"\b(PLUS|NEWS|SPORTS?|WEATHER|DEPORTES|BUSINESS|LIVE|NOW|KIDS|CLASSICS?|MOVIES?|SOUL|"
                       r"COMEDY|CRIME|ALTERNATE|OVERFLOW|EXTRA|LATINO|DOCS?|EAST|WEST|PACIFIC|MOUNTAIN)\b")
NET_ALIAS = {"MYNETWORKTV": "MNT", "MNTV": "MNT", "MYTV": "MNT"}


def load_stations():
    path = os.path.join(ROOT, "stations.csv")
    if os.path.exists(path):
        with open(path, encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f):
                parts = [re.sub(r"[^a-z]", "", p) for p in re.split(r"[–—\-/,]", r["market"].lower())]
                STATIONS.append((r["network"], r["channel"], [p for p in parts if p], r["call"]))


def station_call(name):
    s = unicodedata.normalize("NFKD", PREFIX.sub("", name or "")).upper()
    s = re.sub(r"\(\s*[A-Z]\s*\)|ᴿᴬᵂ|RAW|\b(?:F|U)?HD\b|\bSD\b|\b4K\b|\bTV\b(?!\s*[A-Z])", " ", s).strip()
    m = NETWORK.match(s)
    if not m or NOT_LOCAL.search(s):
        return None
    net = NET_ALIAS.get(re.sub(r"\s", "", m.group(1)), m.group(1))
    rest = s[m.end():]
    num = re.match(r"\s*(\d{1,2})\b", rest)
    br = re.search(r"\[([^\]]+)\]", rest)
    city = br.group(1) if br else rest[num.end():] if num else rest
    city = re.sub(r"\b(NET|NETWORK|AFFILIATE|LOCAL)\b|[^A-Z ]", " ", city)
    city = re.sub(r"\s[A-Z]{2}\s*$", "", " " + city.strip())  # 'SHERMAN TX' -> 'SHERMAN'
    city = re.sub(r"[^a-z]", "", city.lower())
    if len(city) < 4:
        return None
    def in_city(parts):
        return any(p == city or (len(p) >= 4 and (p.startswith(city) or city.startswith(p))) for p in parts)

    calls = {c for n, ch, parts, c in STATIONS if n == net and (not num or ch == num.group(1)) and in_city(parts)}
    if not calls and num:  # network changed since the name was set ('CW 69 Atlanta' is now CBS): same channel, same city
        calls = {c for n, ch, parts, c in STATIONS if ch == num.group(1) and in_city(parts)}
    return calls.pop() if len(calls) == 1 else None


def norm(name):
    """'US: ESPN 2 FHD ᴿᴬᵂ' -> 'espn2'. Keeps east/west/pacific (different schedules)."""
    s = unicodedata.normalize("NFKD", name or "")
    s = "".join(c for c in s if not unicodedata.combining(c)).lower()  # 'Español' -> 'espanol'
    s = re.sub(r"^\s*4k\s*[:|]\s*", "", s)  # '4K: ESPN UHD 3840P' group prefix
    s = PREFIX.sub("", s)
    s = re.sub(r"\(\s*[a-z]\s*\)", " ", s)  # feed tags '(A)', '(D)', '(H)'
    s = re.sub(r"\b(\d{3,4}p|hdr|uhd/4k)\b", " ", s)  # '3840P', 'HDR/UHD/4K'
    s = s.replace("&", " and ").replace("+", " plus ")
    s = re.sub(r"[^a-z0-9 ]", " ", s)
    s = JUNK.sub(" ", s)
    return re.sub(r"\s+", "", s)


def override_logo(fixes, name):
    """logo_overrides.csv entry for a channel; a name ending in * covers a numbered set (espnplus*)."""
    n = norm(name)
    return fixes.get(n) or next((u for k, u in fixes.items() if k.endswith("*") and n.startswith(k[:-1])), None)


COUNTRY = re.compile(r"\.([a-z]{2})(?:_[a-z]+)?\d*(?:@.*)?$")  # ESPN.us, ESPN.HD.us2, KTRK.us_locals1, ESPN.us@HD


def country_of_id(cid):
    m = COUNTRY.search((cid or "").lower())
    return m.group(1) if m else ""


def name_from_id(cid):
    """'ESPN.Deportes.HD.us2' -> 'ESPN Deportes HD' (the whole id, never just its first part)."""
    return COUNTRY.sub("", (cid or "").lower()).replace(".", " ")


# ---------------------------------------------------------------- playlist
ATTR = re.compile(r'([\w-]+)="([^"]*)"')


def own_entries(key, tid, name, seen):
    """The guide entries for a channel: [(key, id)]. Services give one id to different channels (HBO and HBO WEST,
    FOX SPORTS DETROIT and ARIZONA), sometimes only changing its capitals (FX.us, fx.us). The first channel keeps the id;
    the others, and a west coast feed whose id doesn't say so, get an entry by name, which players look for first."""
    if not key:
        return []
    out, n, low = [], norm(name), key.lower()
    other = seen.setdefault(("id", low), n) != n  # who has this id, whatever its capitals
    west = bool(re.search(r"(west|pacific)$", n)) and not re.search(r"west|pacific", low)
    if key not in seen:
        seen[key] = n
        out.append((key, tid))
    if tid and name and name not in seen and (other or west):
        seen[name] = n
        out.append((name, ""))
    return out


def parse_playlist(path):
    with open_maybe_gz(path) as f:
        text = f.read().decode("utf-8", "replace")
    chans, seen = [], {}
    for line in text.splitlines():
        if not line.startswith("#EXTINF"):
            continue
        attrs = {k.lower(): v.strip() for k, v in ATTR.findall(line)}
        rest = ATTR.sub("", line)
        name = rest.split(",", 1)[1].strip() if "," in rest else ""
        tid = attrs.get("tvg-id", "")
        key = tid or attrs.get("tvg-name", "") or name
        cc = country_of_id(tid) or prefix_country(name)
        for key, tid in own_entries(key, tid, name, seen):
            chans.append({
                "key": key, "tvg_id": tid, "name": name or attrs.get("tvg-name", key),
                "tvg_name": attrs.get("tvg-name", ""), "logo": attrs.get("tvg-logo", ""),
                "group": attrs.get("group-title", ""), "cc": cc,
            })
    return chans


def xtream_api_base(src):
    """Xtream-panel links (get.php / player_api.php) -> player_api.php base URL with the login, else None.
    Many providers block get.php (M3U download) but allow the API that TiviMate itself uses."""
    m = re.match(r"(https?://[^/]+)/(?:get|player_api)\.php\?(.*)", src, re.I)
    if not m:
        return None
    q = urllib.parse.parse_qs(m.group(2))
    if "username" not in q or "password" not in q:
        return None
    return f"{m.group(1)}/player_api.php?" + urllib.parse.urlencode(
        {"username": q["username"][0], "password": q["password"][0]})


def xtream_channels(api, tmp):
    def get(action):
        p = fetch(f"{api}&action={action}", os.path.join(tmp, f"{action}.json"), f"Playlist {action}")
        with open(p, "rb") as f:
            return json.loads(f.read())
    cats = {str(c["category_id"]): c["category_name"] for c in get("get_live_categories")}
    chans, seen = [], {}
    for s in get("get_live_streams"):
        if str(s.get("is_adult", "0")) == "1":
            continue
        name = (s.get("name") or "").strip()
        tid = (s.get("epg_channel_id") or "").strip()
        key = tid or name  # TiviMate links an Xtream channel to the guide by epg_channel_id
        group = cats.get(str(s.get("category_id")), "")
        cc = country_of_id(tid) or prefix_country(group) or prefix_country(name)
        for key, tid in own_entries(key, tid, name, seen):
            chans.append({
                "key": key, "tvg_id": tid, "name": name, "tvg_name": "",
                "logo": s.get("stream_icon") or "", "group": group, "cc": cc,
            })
    return chans


# ---------------------------------------------------------------- sources
def stream_elements(path, tag):
    with open_maybe_gz(path) as f:
        ctx = ET.iterparse(f, events=("start", "end"))
        _, root = next(ctx)
        for ev, el in ctx:
            if ev == "end" and el.tag in ("channel", "programme"):
                if el.tag == tag:
                    yield el
                root.clear()


def no_overlaps(progs):
    """[(start, stop, XML)] sorted by start: one show per start time, each ending when the next begins."""
    out = []
    for p in progs:
        if out and p[0] <= out[-1][0]:
            continue
        if out and out[-1][1] > p[0]:
            a, _, x = out[-1]
            out[-1] = (a, p[0], re.sub(r'stop="[^"]*"', p[0].astimezone(UTC).strftime('stop="%Y%m%d%H%M%S +0000"'), x, count=1))
        out.append(p)
    return out


SKIP_EMPTY = True  # config "skip_empty_channels": false turns it off (tests)
# filler some guides put on dead or part-time channels: not real listings (the channel counts as empty)
PLACEHOLDER = re.compile(r"^\s*(sign(ing)?[\s-]?off|no events? today|no events?|channel no longer available|off[\s-]?air|"
                         r"no data( available)?|no (programme |program )?information( available)?)\s*$", re.I)


def is_placeholder(el):
    t = el.find("title")
    return t is not None and bool(PLACEHOLDER.match(t.text or ""))
SRC_ICONS = {}  # (source, epg_id) -> logo URL from that guide feed
CALL_LOGOS = {}  # call sign -> (rank, logo URL); lower rank = more specific


def scan_channels(path, src):
    """-> {id: [names]} for channels that have listings from 6 h ago on. An entry with no current listings
    (Strong8K's own KTVT.us) must not win a match: the next source with real listings gets the channel."""
    out, live = {}, set()
    lo = dt.datetime.now(UTC) - dt.timedelta(hours=6)
    for el in channel_and_programme_elements(path):
        if el.tag == "programme":
            end = parse_time(el.get("stop", "")) or parse_time(el.get("start", ""))
            if end and end > lo and not is_placeholder(el):
                live.add(el.get("channel"))
            continue
        cid = el.get("id")
        if cid:
            out[cid] = [d.text.strip() for d in el.findall("display-name") if d.text and d.text.strip()]
            icon = el.find("icon")
            if icon is not None and icon.get("src"):
                url = icon.get("src")
                SRC_ICONS[(src, cid)] = url
                # station logos by call sign: only when clearly that station's own logo
                for cs in set(call_signs(cid + " " + " ".join(out[cid]))):
                    if cs.lower() in url.lower():
                        rank = 0   # logo file named after the station (myepg: FOXKRIV.us.png)
                    elif cid.upper().startswith(cs):
                        rank = 1   # station guide entry (epgshare locals: KRIV-DT)
                    else:
                        continue
                    if cs not in CALL_LOGOS or rank < CALL_LOGOS[cs][0]:
                        CALL_LOGOS[cs] = (rank, url)
    if not SKIP_EMPTY:  # tests: fixed-date sample listings
        return out
    empty = len(out) - len([c for c in out if c in live])
    if empty:
        print(f"Source {src}: {empty} channels have no current listings, not used for matching")
    return {cid: names for cid, names in out.items() if cid in live}


def channel_and_programme_elements(path):
    with open_maybe_gz(path) as f:
        ctx = ET.iterparse(f, events=("start", "end"))
        _, root = next(ctx)
        for ev, el in ctx:
            if ev == "end" and el.tag in ("channel", "programme"):
                yield el
                root.clear()


# ---------------------------------------------------------------- sports titles
# Guide feeds title games generically ('NFL Football') and name the teams only in the description
# ('The Bengals host the Chiefs in NFL regular-season play...'). Pull the teams into the title.
SPORT_TITLE = re.compile(r"\b(football|basketball|baseball|hockey|soccer|nfl|nba|wnba|mlb|nhl|mls|ncaa|"
                         r"college|softball|volleyball|lacrosse)\b", re.I)
TEAM = r"([A-Z0-9][\w.'&\- ]{1,45}?)"
END = r"(?=\s+(?:in|at|on|for|during|from|to|as|with|after|before)\b|[.,;!:]|$)"
GAME_PATTERNS = [  # (regex on description, which group is away, which is home)
    (re.compile(rf"^(?:The\s+)?{TEAM}\s+hosts?\s+(?:the\s+)?{TEAM}{END}"), 2, 1),
    (re.compile(rf"^(?:The\s+)?{TEAM}\s+(?:visits?|travels? to|heads? to)\s+(?:the\s+)?{TEAM}{END}"), 1, 2),
    (re.compile(rf"^(?:The\s+)?{TEAM}\s+(?:takes? on|faces?|meets?|battles?|plays?)\s+(?:the\s+)?{TEAM}{END}"), 1, None),
    (re.compile(rf"^{TEAM}\s+(?:at|@)\s+{TEAM}{END}"), 1, 2),
    (re.compile(rf"^{TEAM}\s+(?:vs\.?|v\.?|versus)\s+{TEAM}{END}"), 1, None),
]


def game_teams(desc):
    """'The 49ers host the Rams in NFL...' -> 'Rams at 49ers'; None if no clear matchup."""
    desc = (desc or "").strip()
    for rx, a, h in GAME_PATTERNS:
        m = rx.match(desc)
        if m:
            t1, t2 = m.group(1).strip(), m.group(2).strip()
            if h is None:
                return f"{t1} vs {t2}"
            return f"{m.group(a).strip()} at {m.group(h).strip()}"
    return None


def slim(el):
    """Only what the TV shows: the plain .xml copies must stay under GitHub's 100 MB per file."""
    cats = 0
    for c in list(el):
        if c.tag == "category":
            cats += 1
        if c.tag not in ("title", "sub-title", "desc", "category", "new", "live") or (c.tag == "category" and cats > 2):
            el.remove(c)
            continue
        c.attrib.clear()
        c.tail = None
        if c.tag == "desc" and c.text and len(c.text) > 220:
            c.text = c.text[:220].rsplit(" ", 1)[0] + "\u2026"
    el.text = None
    for a in [a for a in el.attrib if a not in ("start", "stop", "channel")]:
        del el.attrib[a]


def enrich_game_title(el):
    title_el = el.find("title")
    if title_el is None or not title_el.text:
        return
    title = title_el.text.strip()
    base = re.sub(r"^(Live|New|Replay|Encore)\s*:\s*", "", title, flags=re.I)
    # only generic game titles ('NFL Football', 'College Basketball'), not shows ('FOX NFL Sunday')
    if not SPORT_TITLE.search(base) or len(base.split()) > 4 or ":" in base or re.search(
            r"\b(today|sunday|kickoff|countdown|live|gameday|tonight|postgame|pregame|show|center|zone|"
            r"highlights|classics|greatest|matchup|films?|replay|talk|insider|report|preview|review)\b", base, re.I):
        return
    teams = None
    sub = el.find("sub-title")
    if sub is not None and sub.text and re.search(r"\s(at|vs\.?|@)\s", sub.text):
        teams = sub.text.strip()
    if not teams:
        teams = game_teams(el.findtext("desc"))
    if teams and teams.lower() not in title.lower():
        title_el.text = f"{title}: {teams}"
# aliases.csv: cleaned-up playlist name (norm) -> what to look for, best first, '|' between choices:
# another cleaned-up name, or an UPPERCASE call sign. Renamed networks, 'FOX SPORTS MIDWEST', 'CBS HD', regional UK feeds...
def load_aliases():
    path = os.path.join(ROOT, "aliases.csv")
    if not os.path.exists(path):
        return {}
    with open(path, encoding="utf-8-sig", newline="") as f:
        return {r["name"]: r["look_for"].split("|") for r in csv.DictReader(f)}


RENAMED = load_aliases()


# US guides whose ids carry no country ('I265.10035.schedulesdirect.org' for A&E). They may carry a US channel on past
# its matched source, but only after same_schedule() has seen that both list the same shows.
NO_COUNTRY_US = {"epgtalk-us", "epgtalk-sports", "epgpw-us"}


def same_schedule(a, b):
    """True when two guides' listings [(start, stop, XML)] are one channel's: where both have listings, at least six
    shows in ten start at the same time under the same title (and there are enough of them to tell)."""
    def titles(ps):
        return {p[0]: re.sub(r"[^a-z0-9]", "", html.unescape("".join(re.findall(r"<title[^>]*>([^<]*)", p[2])[:1])).lower())
                for p in ps}
    ta, tb = titles(a), titles(b)
    if not ta or not tb:
        return False
    lo, hi = max(min(ta), min(tb)), min(max(ta), max(tb))
    mine = {t: n for t, n in ta.items() if lo <= t <= hi and n}
    hits = sum(1 for t, n in mine.items() if tb.get(t) and (n[:10] in tb[t] or tb[t][:10] in n))
    return len(mine) >= 4 and hits >= 0.6 * len(mine)


SUBCHANNEL = re.compile(r"\b[KWXC][A-Z]{2,3}-?(?:DT|TV|LD|CD|LP)?[2-9]\b", re.I)  # KTRK-DT2: other programmes


class Index:
    def __init__(self, sources):  # sources: [(src_name, {id: [names]})] in priority order
        self.by_id, self.by_norm, self.by_call = {}, {}, {}
        self.all_id, self.all_call = {}, {}  # every source with that id / call sign, in priority order
        for src, chans in sources:
            for cid, names in chans.items():
                if cid.endswith(".sxm"):  # SiriusXM radio
                    continue
                self.by_id.setdefault(cid.lower(), (src, cid))
                self.all_id.setdefault(cid.lower(), []).append((src, cid))
                from_id = name_from_id(cid)
                no_league = re.sub(r"^(mlb|milb|nba|wnba|nhl|nfl|mls|nwsl|ncaa|mma)-", "", from_id)  # MLB-AtlantaBraves
                camel = name_from_id(re.sub(r"(?<=[a-z])(?=[A-Z])", " ", cid))  # 'HuntChannel.us' -> 'hunt channel'
                no_dash = [re.sub(r"^\s*[a-z]{2}\s+-\s+", "", n, flags=re.I) for n in names]  # 'US - Hunt Channel'
                for n in dict.fromkeys(names + no_dash + [from_id, no_league, camel]):
                    k = norm(n)
                    if k and not k.isdigit():  # some feeds list the channel number as a name
                        self.by_norm.setdefault(k, []).append((src, cid))
                    m = CALL.match(n.strip().upper())  # station guides start with the call sign
                    if m and m.group(1) not in CALL_STOP and len(m.group(1)) >= 4:
                        self.by_call.setdefault(m.group(1), (src, cid))
                        if not SUBCHANNEL.search(n) and not SUBCHANNEL.search(cid):
                            self.all_call.setdefault(m.group(1), []).append((src, cid))
                m4 = re.match(r"(?:ABC|CBS|NBC|FOX|PBS|CW|MNT|MYN|ION|IND|Telemundo|Univision|UniMas)([KW][A-Z]{2,3})\.us$", cid)
                if m4:
                    self.by_call.setdefault(m4.group(1), (src, cid))
                    self.all_call.setdefault(m4.group(1), []).append((src, cid))
                # 'WLS-DT.us_locals1', 'KONG-DT.us_locals1': a station id, so stop-list words (KONG, KING) count
                m3 = re.match(r"([KW][A-Z]{2,3})-(?:DT|TV|LD|CD)\b", cid.upper())
                if m3:
                    self.by_call.setdefault(m3.group(1), (src, cid))
                    if not SUBCHANNEL.search(cid):
                        self.all_call.setdefault(m3.group(1), []).append((src, cid))
        self.keys = {}  # first 3 letters -> names (fuzzy matches must share them)
        for k in self.by_norm:
            self.keys.setdefault(k[:3], []).append(k)

    def alias_hits(self, ch):
        """aliases.csv entries for this channel, the channel's own country first."""
        for target in RENAMED.get(norm(ch["name"]), []):
            if target.startswith("id:"):
                if target[3:].lower() in self.by_id:
                    return [self.by_id[target[3:].lower()]]
                continue
            hits = (self.all_call.get(target) or [h for h in [self.by_call.get(target)] if h]) if target.isupper() \
                else self.by_norm.get(target, [])
            if hits:
                return sorted(dict.fromkeys(hits), key=lambda c: (country_of_id(c[1]) != ch["cc"], bool(country_of_id(c[1]))))
        return []

    def alternates(self, ch, src, cid, limit=5):
        """Other sources' entries for the same channel (same id, same name or same call sign): they carry on
        where the matched source's listings end."""
        out = list(self.all_id.get(cid.lower(), []))
        aliased = self.alias_hits(ch)
        out += aliased
        if not aliased:
            cands = self.by_norm.get(norm(ch["name"]), [])
            if ch["cc"]:
                cands = [c for c in cands if country_of_id(c[1]) == ch["cc"]] \
                    or [c for c in cands if not country_of_id(c[1])]
            out += cands
            if ch["cc"] in ("", "us", "ca", "mx"):
                calls = call_signs(PREFIX.sub("", ch["name"])) or [c for c in [station_call(ch["name"])] if c]
                if len(calls) == 1:
                    out += self.all_call.get(calls[0], [])
        return [c for c in dict.fromkeys(out) if c != (src, cid)][:limit]

    def no_country(self, ch):
        """Entries with this name in US guides that don't say the country: see same_schedule()."""
        if ch["cc"] != "us":
            return []
        return [c for c in dict.fromkeys(self.by_norm.get(norm(ch["name"]), []))
                if c[0] in NO_COUNTRY_US and not country_of_id(c[1])][:4]

    def _pick(self, cands, cc, want=""):
        # feeds mislabel channels (AMC.us named 'AMC PLUS', MeTvToons.us named 'ME TV'): an id that says the
        # channel's own name wins over one that only carries it as a label
        if want:
            cands = sorted(cands, key=lambda c: norm(name_from_id(c[1])) != want)
        if cc in ("uk", "ie"):  # US and Latin American feeds use ids without a country
            cands = [c for c in cands if country_of_id(c[1]) or not (c[0].endswith("-us") or c[0].startswith("epgtalk")
                     or re.match(r"(?!UK|IE)[A-Z]{2,4}\||(la|mx|ca|us)\.", c[1]))]
            if not cands:
                return None
        if cc:
            same = [c for c in cands if country_of_id(c[1]) == cc]
            if same:
                return same[0]
            neutral = [c for c in cands if not country_of_id(c[1])]  # Pluto/Plex/Roku ids carry no country
            if neutral:
                return neutral[0]
            return None  # only other countries' channels: don't guess
        return cands[0]

    def match(self, ch, cutoff):
        """-> (src, epg_id, method, score, suggestion)"""
        if ch["tvg_id"] and ch["tvg_id"].lower() in self.by_id:
            src, cid = self.by_id[ch["tvg_id"].lower()]
            return src, cid, "id", 1.0, ""
        hits = self.alias_hits(ch)
        if not hits and "-" in RENAMED.get(norm(ch["name"]), []):
            return "", "", "none", 0.0, "no source has this channel"
        if hits:
            return hits[0][0], hits[0][1], "name", 0.95, "alias"
        east = re.sub(r"\s*\(?\beast\b\)?", "", ch["name"], flags=re.I)  # 'X EAST' is the main feed of X
        for nm in (ch["tvg_name"], ch["name"], east if east != ch["name"] else ""):
            k = norm(nm)
            if k in self.by_norm:
                hit = self._pick(self.by_norm[k], ch["cc"], k)
                if hit:
                    return hit[0], hit[1], "name", 0.95, ""
        if ch["cc"] in ("", "us", "ca", "mx"):
            for cs in call_signs(PREFIX.sub("", ch["name"])):
                if cs in self.by_call:
                    src, cid = self.by_call[cs]
                    return src, cid, "callsign", 0.9, ""
            cs = station_call(ch["name"])  # no call sign in the name: look the station up
            if cs and cs in self.by_call:
                src, cid = self.by_call[cs]
                return src, cid, "station", 0.9, f"looked up {cs}"
        k = norm(ch["name"])
        digits = re.findall(r"\d+", k)
        best, best_score = None, 0.0
        for cand in difflib.get_close_matches(k, self.keys.get(k[:3], []), n=5, cutoff=0.6) if len(k) > 5 else []:
            if re.findall(r"\d+", cand) != digits:  # 'Overflow 2' is not 'Overflow'
                continue
            if cand[:3] != k[:3]:  # 'NHL Network' is not 'MLB Network', 'Cine' is not 'CNN'
                continue
            hit = self._pick(self.by_norm[cand], ch["cc"], cand)
            score = difflib.SequenceMatcher(None, k, cand).ratio()
            if hit and score > best_score:
                best, best_score = hit, score
        if best and best_score >= cutoff:
            return best[0], best[1], "fuzzy", round(best_score, 2), ""
        sugg = f"{best[1]} ({best_score:.2f})" if best else ""
        return "", "", "none", 0.0, sugg


# ---------------------------------------------------------------- saved logos
# Logos from hosts that may disappear (myepg) are downloaded once into logos/ (committed to the repo) and served
# from GitHub. logos/index.json remembers each channel's logo, so it survives days when that source is down.
LOGO_DIR = os.path.join(ROOT, "logos")
LOGO_INDEX = os.path.join(LOGO_DIR, "index.json")


def lighten(im):
    """A logo drawn in black or dark colours on a see-through background, made readable on a dark screen:
    black and dark grey turn white or light grey, dark colours (navy, maroon) get brighter in the same colour."""
    import colorsys
    im = im.convert("RGBA")
    px = im.load()
    for y in range(im.height):
        for x in range(im.width):
            r, g, b, a = px[x, y]
            if not a:
                continue
            h, sat, v = colorsys.rgb_to_hsv(r / 255, g / 255, b / 255)
            if sat < 0.25 and v < 0.6:
                w = round(255 * (1 - v))
                px[x, y] = (w, w, w, a)
            elif v < 0.45:
                rr, gg, bb = colorsys.hsv_to_rgb(h, sat, min(1.0, 0.72 + v * 0.5))
                px[x, y] = (round(rr * 255), round(gg * 255), round(bb * 255), a)
    return im


MYEPG_FOLDER = {"us": "USA", "ca": "Canada", "uk": "UK", "gb": "UK", "mx": "Mexico", "br": "Brazil", "ar": "Argentina",
                "in": "India", "de": "Germany", "au": "Australia", "nz": "New_Zealand", "za": "South_Africa",
                "cl": "Chile", "co": "Colombia", "pe": "Peru", "ec": "Ecuador", "uy": "Uruguay", "ch": "Switzerland",
                "sa": "Saudi_Arabia", "ae": "UAE", "eg": "Egypt", "ph": "Philippines", "my": "Malaysia", "sg": "Singapore",
                "id": "Indonesia", "th": "Thailand", "vn": "Vietnam", "kr": "Korea", "hk": "Hong_Kong",
                "gt": "Guatemala", "hn": "Honduras", "cr": "Costa_Rica"}


# playlist group -> myepg folders, where the group is a language, a platform or a 3-letter code.
# AR is Arabic on both services (Argentina is ARG); SA is South Africa on Trex.
MYEPG_GROUP = {g: ["India"] for g in ("HINDI", "TAMIL", "TELUGU", "MALAYALAM", "KANNADA", "MARATHI", "GUJARATI", "PUNJABI",
                                      "BENGALI", "BANGALI", "ASSAM", "ODIA", "BHOJPURI", "IN-NEWS")}
MYEPG_GROUP.update({"AR": ["Saudi_Arabia", "UAE", "Egypt"], "OSN": ["Saudi_Arabia", "UAE"], "MYHD": ["Saudi_Arabia", "UAE"],
                    "DSTV": ["South_Africa"], "AFR": ["South_Africa"], "SA": ["South_Africa", "Saudi_Arabia"],
                    "ARG": ["Argentina"], "CHL": ["Chile"], "MXC": ["Mexico"],
                    "LAT": ["Mexico", "Argentina", "Colombia", "Chile", "Peru", "Ecuador"], "AUS": ["Australia"], "SKYGO": ["Germany"], "WOW": ["Germany"],
                    "JOYN": ["Germany"], "UK": ["UK", "India"], "CA": ["Canada", "USA"], "CA EN": ["Canada", "USA"]})
US_GROUPS = {"US", "USA", "AT&T", "TV", "PRIME", "4K", "TUBI"}
MYEPG_FILES = {}  # folder -> {squashed file name: file}


def myepg_file(folder, name):
    """A logo by its file name ('FX' -> USA/FX.us.png); the index only knows names myepg's guide listed."""
    if folder not in MYEPG_FILES:
        MYEPG_FILES[folder] = known = {}
        path = os.path.join(LOGO_DIR, "myepg", folder)
        for f in sorted(os.listdir(path)) if os.path.isdir(path) else []:
            if f.endswith(".png") and not re.search(r"\.(sxm|tubi|pluto)\.", f):
                stem = re.sub(r"\.[a-z]{2}$", "", f[:-4])
                known.setdefault(re.sub(r"[^a-z0-9]", "", stem.lower().replace("+", "plus").replace("&", "and")), folder + "/" + f)
    return MYEPG_FILES[folder].get(name)


def swap_logo(c, cfg):
    """{saved file: {word in the channel name, or "": replacement}}"""
    for word, f in cfg.get("logo_swap", {}).get((c["logo"] or "").rsplit("/", 1)[-1], {}).items():
        if word in c["name"].upper():
            c["logo"] = cfg["logo_base"] + f
            return


def full_quality(chans, cfg):
    """logos/hq/: myepg's untouched originals (US and Spanish-language folders). Used in place of the smaller copy in
    logos/myepg/ whenever there is one; logos myepg had in black are not in hq/, so the lightened copy stays."""
    base = cfg.get("logo_base", "")
    small = base + "myepg/"
    n = 0
    for c in chans:
        u = c.get("logo") or ""
        if base and u.startswith(small) and os.path.exists(os.path.join(LOGO_DIR, "hq", urllib.parse.unquote(u[len(small):]))):
            c["logo"] = base + "hq/" + u[len(small):]
            n += 1
    print(f"Logos: {n} channels use a full-quality myepg logo")


def myepg_by_name(name, by_name):
    group = re.split(r"[:|]", name or "")[0].strip().upper()
    own = MYEPG_GROUP.get(group) or [x for x in [MYEPG_FOLDER.get(prefix_country(name))] if x] or (["USA"] if group in US_GROUPS else [])
    n = norm(name)
    found = by_name.get(n, {})  # several myepg channels share a name (A&E): the logo from this channel's country first
    for folder in own + ["USA", "Canada", "UK", "Teams", "beIN", "Media", "247"]:
        if found.get(folder):
            return found[folder]
    # then, in the channel's own country only: the file name, and the name without EAST / WEST / CANADA / THE
    tail = r"(?<!foxsports)(?<!foxsportssouth)(east|west|pacific|canada)$"  # FOX Sports West is a channel, not a feed
    bare = re.sub(tail, "", re.sub(r"^the(?=...)", "", n))
    short = re.sub(tail, "", n)
    for folder in own:
        for x in dict.fromkeys([n, short, bare]):
            f = len(x) > 1 and (by_name.get(x, {}).get(folder) or myepg_file(folder, x))
            if f:
                return f
    return None


def myepg_logos(chans, ids, cfg):
    """logos/myepg/: myepg.top's logos (cleaner than the services' own), saved in the repo with
    logos/myepg/index.json ({by_id: {guide id: file}, by_name: {cleaned-up name: {country folder: file}}, by_call: {call sign: file}}). A channel takes the one
    for its guide id, its playlist id or its name (a local station: the one for its call sign); channels myepg has no logo for keep the one they have."""
    base = cfg.get("logo_base", "")
    ix_path = os.path.join(LOGO_DIR, "myepg", "index.json")
    if not base or not os.path.exists(ix_path):
        return
    with open(ix_path, encoding="utf-8") as f:
        ix = json.load(f)
    n = 0
    for k, c in chans.items():
        f = None
        for i in ids.get(k, ()):
            f = f or ix["by_id"].get(i)
        if not f or "myepg-logo" in f:  # myepg-logo.png is its "no logo" placeholder
            f = myepg_by_name(c["name"], ix["by_name"])
        # local stations: myepg's logo made for that station (WCBS, KTLA); never its generic network logo
        # over the station logo the channel already has
        cs = call_signs(PREFIX.sub("", c["name"])) or [x for x in [station_call(c["name"])] if x]
        own = [ix.get("by_call", {}).get(x) for x in cs if ix.get("by_call", {}).get(x)]
        if own:
            f = own[0]
        elif cs and f and not any(x.lower() in os.path.basename(f).lower() for x in cs):
            f = None
        # a sub-channel carries another network than its station's main one: FOX on KRQE-DT2 is not CBSKRQE.us.png
        nets = set(re.findall(r"\b(ABC|CBS|NBC|FOX|CW|PBS|TELEMUNDO|UNIVISION|UNIM.S)(?![A-Z])", c["name"].upper()))
        m = cs and f and re.match(r"(ABC|CBS|NBC|FOX)[KW][A-Z]{2,3}\b", os.path.basename(f))
        if m and nets and m.group(1) not in nets:
            f = None
        if f and os.path.exists(os.path.join(LOGO_DIR, "myepg", f)):
            c["logo"] = base + "myepg/" + urllib.parse.quote(f)
            n += 1
    print(f"Logos: {n} channels use a myepg.top logo")


def light_logos(chans, cfg):
    """Dark logos on a see-through background vanish on TiviMate's dark screen: save a lightened copy in logos/
    and point the channel at it. Each logo is checked once (logos/dark.json remembers the answer)."""
    base = cfg.get("logo_base", "")
    try:
        from PIL import Image
    except ImportError:
        print("Logos: Pillow not installed, dark logos left as they are")
        return
    if not base:
        return
    import hashlib
    import io
    from concurrent.futures import ThreadPoolExecutor
    memo_path = os.path.join(LOGO_DIR, "dark.json")
    memo = {}
    if os.path.exists(memo_path):
        with open(memo_path, encoding="utf-8") as f:
            memo = json.load(f)
    urls = {c.get("logo") for c in chans if c.get("logo")} - set(memo)
    urls = {u for u in urls if not u.startswith(base + "w_")}

    def check(url):
        try:
            if url.startswith(base):
                with open(os.path.join(LOGO_DIR, url[len(base):]), "rb") as f:
                    data = f.read()
            else:
                req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (iptv-epg builder)"})
                with urllib.request.urlopen(req, timeout=20) as r:
                    data = r.read()
            im = Image.open(io.BytesIO(data)).convert("RGBA")
        except Exception:
            return url, None  # unreadable today: try again next run
        small = im.copy()
        small.thumbnail((128, 128))
        px = list(small.getdata())
        seen = [q for q in px if q[3] > 40]
        if not seen or len(seen) > 0.85 * len(px):
            return url, ""  # empty, or a solid background behind the logo: readable as it is
        dark = sum(1 for r, g, b, a in seen if 0.299 * r + 0.587 * g + 0.114 * b < 70)
        if dark < 0.6 * len(seen):
            return url, ""
        if max(im.size) > 600:
            im.thumbnail((600, 600))
        name = "w_" + hashlib.sha1(url.encode()).hexdigest()[:12] + ".png"
        lighten(im).save(os.path.join(LOGO_DIR, name), optimize=True)
        return url, name

    os.makedirs(LOGO_DIR, exist_ok=True)
    with ThreadPoolExecutor(8) as pool:
        for url, ans in pool.map(check, sorted(urls)):
            if ans is not None:
                memo[url] = ans
    with open(memo_path, "w", encoding="utf-8") as f:
        json.dump(memo, f, indent=0, sort_keys=True)
    n = 0
    for c in chans:
        if memo.get(c.get("logo") or ""):
            c["logo"] = base + memo[c["logo"]]
            n += 1
    print(f"Logos: {n} channels with a dark logo got a lightened copy ({len(urls)} logos checked for the first time)")


def save_logos(chans_by_key, cfg):
    hosts = [h.lower() for h in cfg.get("save_logos_from", [])]
    base = cfg.get("logo_base", "")
    if not hosts or not base:
        return
    import hashlib
    from concurrent.futures import ThreadPoolExecutor
    os.makedirs(LOGO_DIR, exist_ok=True)
    idx = {"by_url": {}, "by_key": {}}
    if os.path.exists(LOGO_INDEX):
        with open(LOGO_INDEX, encoding="utf-8") as f:
            idx = json.load(f)

    def host(u):
        return urllib.parse.urlsplit(u).netloc.lower()

    todo = {c["logo"] for c in chans_by_key.values()
            if c["logo"] and host(c["logo"]) in hosts and c["logo"] not in idx["by_url"]}

    def grab(url):
        ext = os.path.splitext(urllib.parse.urlsplit(url).path)[1].lower()
        name = hashlib.sha1(url.encode()).hexdigest()[:12] + (ext if ext in (".png", ".jpg", ".jpeg", ".svg", ".webp") else ".png")
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (iptv-epg builder)"})
            with urllib.request.urlopen(req, timeout=30) as r:
                data = r.read()
            if len(data) < 100:
                return url, None
            with open(os.path.join(LOGO_DIR, name), "wb") as f:
                f.write(data)
            return url, name
        except Exception:
            return url, None

    saved = 0
    with ThreadPoolExecutor(8) as pool:
        for url, name in pool.map(grab, sorted(todo)):
            if name:
                idx["by_url"][url] = name
                saved += 1
    for key, c in chans_by_key.items():
        url = c["logo"]
        if url and url.startswith(base):
            continue  # already one of ours (myepg/, an override): the saved station logo must not replace it
        if url in idx["by_url"]:
            idx["by_key"][key] = idx["by_url"][url]
            c["logo"] = base + idx["by_url"][url]
        elif key in idx["by_key"] and (not url or host(url) in hosts):
            c["logo"] = base + idx["by_key"][key]  # source down today: last saved logo for this channel
        elif key in idx["by_key"] and call_signs(c["name"]):
            c["logo"] = base + idx["by_key"][key]  # keep the saved station logo over a generic one
    with open(LOGO_INDEX, "w", encoding="utf-8") as f:
        json.dump(idx, f, indent=0, sort_keys=True)
    print(f"Logos: {saved} newly saved, {len(idx['by_url'])} kept in logos/")


# ---------------------------------------------------------------- main
MAP_FIELDS = ["key", "name", "group", "source", "epg_id", "method", "score", "suggestion"]


def load_map(path):
    if not os.path.exists(path):
        return {}
    with open(path, newline="", encoding="utf-8-sig") as f:  # Excel saves with a BOM
        return {r["key"]: r for r in csv.DictReader(f)}


def group_ok(group, cfg):
    inc, exc = cfg.get("include_groups") or [], cfg.get("exclude_groups") or []
    if inc and not any(re.search(p, group, re.I) for p in inc):
        return False
    return not any(re.search(p, group, re.I) for p in exc)


def twin_keys(name):
    """What identifies the same channel in the other service's playlist: its cleaned-up name or its call sign."""
    ks = {"n:" + norm(name)}
    cs = call_signs(PREFIX.sub("", name)) or [c for c in [station_call(name)] if c]
    ks.update("c:" + c for c in cs)
    return ks


def load_other(cfg):
    """The other service's channel map (how it matched each channel) and last published guide (its logos):
    ({twin key: [map rows]}, {twin key: [logo URLs]}, {logo URL: {cleaned-up names using it}})."""
    rows_ix, logo_ix, use = {}, {}, {}
    mp = os.path.join(ROOT, cfg.get("other_map", "-"))
    if os.path.isfile(mp):
        for r in load_map(mp).values():
            if r["epg_id"] and r["method"] not in ("none", "divider", "skip"):
                for k in twin_keys(r["name"]):
                    rows_ix.setdefault(k, []).append(r)
    gp = os.path.join(ROOT, cfg.get("other_guide", "-"))
    if os.path.isfile(gp):
        for el in stream_elements(gp, "channel"):
            name, ic = el.findtext("display-name") or "", el.find("icon")
            if ic is not None and ic.get("src"):
                use.setdefault(ic.get("src"), set()).add(norm(name))
                for k in twin_keys(name):
                    logo_ix.setdefault(k, []).append(ic.get("src"))
        print(f"Other service: {len(rows_ix)} channel matches and {len(logo_ix)} logos to cross-check against")
    return rows_ix, logo_ix, use


def same_country(a, b):
    return not a or not b or a == b


def merge_fragments(progs, small=5, cap=45):
    """[(start, stop, XML)]: a show a guide chopped into pieces (same title, back to back, one piece 5 min or
    less, 45 min at most when joined) becomes one listing. Used for the service's own guide only."""
    def title(x):
        m = re.search(r"<title[^>]*>(.*?)</title>", x, re.S)
        return m.group(1).strip() if m else ""
    out = []
    for p in progs:
        if out:
            a0, b0, x0 = out[-1]
            if (title(x0) == title(p[2]) and abs((p[0] - b0).total_seconds()) <= 60
                    and min((b0 - a0).total_seconds(), (p[1] - p[0]).total_seconds()) <= small * 60
                    and (p[1] - a0).total_seconds() <= cap * 60):
                out[-1] = (a0, p[1], re.sub(r'stop="[^"]*"', p[1].astimezone(UTC).strftime('stop="%Y%m%d%H%M%S +0000"'), x0, count=1))
                continue
        out.append(p)
    return out


_CYR = dict(zip("абвгдеёжзийклмнопрстуфхцчшщъыьэюя",
                ["a", "b", "v", "g", "d", "e", "e", "z", "z", "i", "i", "k", "l", "m", "n", "o", "p", "r", "s", "t", "u",
                 "f", "h", "c", "q", "s", "s", "", "i", "", "e", "u", "a"]))


def skeleton(name):
    """A Russian channel name, in Cyrillic or Latin letters, boiled down so both spellings meet:
    'Россия 24' and 'ROSSIYA-24' both become 'rs24'."""
    t = re.sub(r"\(\s*\+(\d+)\s*\)", r" +\1 ", name.lower())  # '(+2)' is the same as '+2'
    t = re.sub(r"\(.*?\)|\+0\b|\b(hd|fhd|uhd|sd|4k|raw)\b|[ᴿᴬᵂ]", " ", t)
    t = "".join(_CYR.get(ch, ch) for ch in t)
    for x, y in (("shch", "s"), ("sch", "s"), ("sh", "s"), ("zh", "z"), ("kh", "h"), ("ch", "q"), ("ts", "c")):
        t = t.replace(x, y)
    t = re.sub(r"[aeiouyjh]", "", re.sub(r"[^a-z0-9]", "", t))
    return re.sub(r"(.)\1+", r"\1", t)


def russian_extras(path, rest, rest_listings, lo, hi):
    """Russian-language channels ('RU: ROSSIYA-24'): a Russian guide fills channels the service's own guide has
    nothing for and carries the others further out. Matched by name, Cyrillic against Latin spelling."""
    by_skel, by_main = {}, {}
    for el in stream_elements(path, "channel"):
        for i, d in enumerate(el.findall("display-name")):
            sk = skeleton(d.text or "")
            if len(sk) >= 3:
                by_skel.setdefault(sk, {})[el.get("id")] = d.text or ""
                if i == 0:  # the channel's own main name beats the spellings it also answers to
                    by_main.setdefault(sk, {})[el.get("id")] = d.text or ""
    # names that several channels boil down to (Россия 24 / Арис 24): the Russian-lettered one with most listings
    crowded = {i for sk, d in by_main.items() if len(d) > 1 for i in d}
    count = {}
    if crowded:
        for el in stream_elements(path, "programme"):
            if el.get("channel") in crowded:
                count[el.get("channel")] = count.get(el.get("channel"), 0) + 1

    def pick(sk):
        c = by_main.get(sk) or by_skel.get(sk) or {}
        if len(c) > 1:
            cyr = {i: n for i, n in c.items() if re.search("[а-яё]", n.lower())}
            c = cyr or c
        return max(c, key=lambda i: count.get(i, 0)) if c else None
    fake = {}
    for k, c in rest.items():
        m = re.match(r"\s*RU\s*[:|]\s*(.+)", c["name"], re.I)
        if m:
            cid = pick(skeleton(m.group(1)))
            if cid:
                fake[k] = {"tvg_id": cid, "name": ""}
    got = service_listings(path, fake, lo, hi)
    filled = extended = 0
    for k, new in got.items():
        base = rest_listings.get(k, [])
        end = max((p[1] for p in base), default=lo)
        add = [p for p in new if p[0] >= end - dt.timedelta(minutes=1)]
        if not add or (base and (add[0][0] - end) > dt.timedelta(hours=6)):
            continue
        rest_listings[k] = merge_fragments(no_overlaps(sorted(base + add, key=lambda p: p[0])))
        filled, extended = filled + (not base), extended + bool(base)
    print(f"Russian channels: {len(fake)} matched by name, {filled} filled in, {extended} carried further out")


def service_listings(path, chans, lo, hi):
    """{playlist key: [(start, stop, XML)]} for chans, linked by guide id or by the exact channel name."""
    by_id, by_name, links = {}, {}, {}
    for k, c in chans.items():
        (by_id if c["tvg_id"] else by_name).setdefault((c["tvg_id"] or c["name"]).lower(), []).append(k)
    for el in stream_elements(path, "channel"):
        cid = el.get("id") or ""
        keys = list(by_id.get(cid.lower(), [])) + [k for d in el.findall("display-name")
                                                  for k in by_name.get((d.text or "").strip().lower(), [])]
        if keys:
            links.setdefault(cid, set()).update(keys)
    found = {}
    for el in stream_elements(path, "programme"):
        cid = el.get("channel")
        if cid not in links:
            continue
        start, stop = parse_time(el.get("start", "")), parse_time(el.get("stop", ""))
        if not start or start >= hi or (stop and stop <= lo) or is_placeholder(el):
            continue
        slim(el)
        el.set("channel", "@@KEY@@")
        found.setdefault(cid, []).append((start, stop or start, ET.tostring(el, encoding="unicode").strip()))
    out = {}
    for cid, ps in found.items():
        ps = merge_fragments(no_overlaps(sorted(ps, key=lambda p: p[0])))
        for k in links[cid]:
            if len(ps) > len(out.get(k, [])):
                out[k] = ps
    return out


NFL_TEAMS = set("""Arizona Cardinals|Atlanta Falcons|Baltimore Ravens|Buffalo Bills|Carolina Panthers|Chicago Bears|Cincinnati Bengals
Cleveland Browns|Dallas Cowboys|Denver Broncos|Detroit Lions|Green Bay Packers|Houston Texans|Indianapolis Colts|Jacksonville Jaguars
Kansas City Chiefs|Las Vegas Raiders|Los Angeles Chargers|Los Angeles Rams|Miami Dolphins|Minnesota Vikings|New England Patriots
New Orleans Saints|New York Giants|New York Jets|Philadelphia Eagles|Pittsburgh Steelers|San Francisco 49ers|Seattle Seahawks
Tampa Bay Buccaneers|Tennessee Titans|Washington Commanders""".replace("\n", "|").split("|"))


def nfl_week(path, now, days=8):
    """Which local stations carry which NFL game over the coming week, from a guide whose ids are network + call sign
    ('FOXKRIV.us', 'CBSKALBDT2.us'): [{start, game, stations: ['FOX KRIV', ...], also: ['ESPN']}]. Signal Fox shows this."""
    games = {}
    lo, hi = now - dt.timedelta(hours=4), now + dt.timedelta(days=days)
    for el in stream_elements(path, "programme"):
        if not re.match(r"(Live\s*:\s*)?NFL Football", el.findtext("title") or "", re.I):
            continue
        start = parse_time(el.get("start", ""))
        if not start or not lo <= start <= hi:
            continue
        for text in (el.findtext("sub-title"), el.findtext("desc")):
            line = re.sub(r"\s+", " ", (text or "").strip().split("\n")[0]).strip()
            m = re.match(r"(.+?) at (.+?)$", line)
            if m and m.group(1) in NFL_TEAMS and m.group(2) in NFL_TEAMS:
                break
        else:
            continue
        g = games.setdefault((start.astimezone(UTC), line), {"stations": set(), "also": set()})
        cid = el.get("channel") or ""
        s = re.match(r"(ABC|CBS|NBC|FOX|CW|MNT|MYN|ION|IND)([KW][A-Z]{2,3})(?:DT\d|LD|CD|TV)?\.us$", cid)
        if s:
            g["stations"].add(f"{s.group(1)} {s.group(2)}")
        elif re.fullmatch(r"(ESPN2?|NFLNetwork|TNT|USANetwork)\.us", cid):
            g["also"].add(cid[:-3])
    # one station's pregame can start the same game earlier than the others: one game, at the time most stations give
    for key in sorted(games, key=lambda k: len(games[k]["stations"])):
        for other in sorted(games, key=lambda k: -len(games[k]["stations"])):
            if other != key and other[1] == key[1] and abs(other[0] - key[0]) <= dt.timedelta(hours=2):
                for part in ("stations", "also"):
                    games[other][part] |= games[key][part]
                del games[key]
                break
    # a replay is on one cable channel only, hours after the game
    return [{"start": int(t.timestamp()), "game": n, "stations": sorted(g["stations"]), "also": sorted(g["also"])}
            for (t, n), g in sorted(games.items()) if g["stations"]]


def main():
    cfg_path = sys.argv[sys.argv.index("--config") + 1] if "--config" in sys.argv else "config.json"
    cfg_path = cfg_path if os.path.isabs(cfg_path) else os.path.join(ROOT, cfg_path)
    with open(cfg_path, encoding="utf-8-sig") as f:  # -sig: tolerate Notepad's BOM
        cfg = json.load(f)
    global SKIP_EMPTY
    SKIP_EMPTY = cfg.get("skip_empty_channels", True)
    load_stations()
    tmp = tempfile.mkdtemp(prefix="epg_")

    # 1. playlist
    pl_src = expand(cfg["playlist"])
    if not pl_src:
        sys.exit("No playlist: set the PLAYLIST_URL secret / environment variable.")
    api = xtream_api_base(pl_src)
    if api:
        print("Playlist: reading channels through the provider's Xtream API")
        all_chans = xtream_channels(api, tmp)
    else:
        all_chans = parse_playlist(fetch(pl_src, os.path.join(tmp, "playlist.m3u"), "Playlist"))
    chans = [c for c in all_chans if group_ok(c["group"], cfg)]
    print(f"Playlist: {len(chans)} channels after group filters")

    # 2. sources
    sources, paths = [], {}
    for i, s in enumerate(cfg["sources"]):
        url = expand(s.get("url", ""))
        if not url:
            print(f"Source {s['name']}: no URL set, skipped")
            continue
        cache = os.path.join(ROOT, "cache", f"src_{re.sub(r'[^A-Za-z0-9_-]', '_', s['name'])}.xml")
        p = os.path.join(tmp, f"src{i}.xml")
        try:
            try:
                fetch(url, p, f"Source {s['name']}")
                os.makedirs(os.path.dirname(cache), exist_ok=True)
                with open(p, "rb") as a, open(cache, "wb") as b:
                    b.write(a.read())
            except Exception as e:  # source down: last good copy if under 36 h old (listings reach ~2 days)
                if os.path.exists(cache) and dt.datetime.now().timestamp() - os.path.getmtime(cache) < 36 * 3600:
                    print(f"Source {s['name']}: download failed ({describe_error(e)}); using yesterday's copy")
                    p = cache
                else:
                    raise
            chs = scan_channels(p, s["name"])
            sources.append((s["name"], chs))
            paths[s["name"]] = p
            print(f"Source {s['name']}: {len(chs)} channels")
        except Exception as e:  # message only, never the URL
            print(f"Source {s['name']}: FAILED ({describe_error(e)})")
    if not sources:
        sys.exit("Every EPG source failed; keeping yesterday's guide.")

    # 3. match (hand edits win)
    map_path = os.path.join(ROOT, cfg.get("map", "channel_map.csv"))
    old = load_map(map_path)
    idx = Index(sources)
    live = {n for n, _ in sources}
    cutoff = float(cfg.get("fuzzy_cutoff", 0.86))
    rows = []
    keep_saved = {}  # hand fixes whose source is down today: used automatic match, saved fix stays in the CSV
    for ch in chans:
        prev = old.get(ch["key"])
        if prev and prev.get("method") == "manual" and prev.get("source") not in live:
            keep_saved[ch["key"]] = dict(prev, name=ch["name"], group=ch["group"])
        if prev and (prev.get("method") == "skip" or (prev.get("method") == "manual" and prev.get("source") in live)):
            row = dict(prev, name=ch["name"], group=ch["group"])
        elif re.match(r"\s*#{3,}", ch["name"]):  # '##### ABC ALABAMA #####' divider rows, not channels
            row = {"key": ch["key"], "name": ch["name"], "group": ch["group"], "source": "",
                   "epg_id": "", "method": "divider", "score": 0, "suggestion": ""}
        else:
            src, cid, method, score, sugg = idx.match(ch, cutoff)
            row = {"key": ch["key"], "name": ch["name"], "group": ch["group"], "source": src,
                   "epg_id": cid, "method": method, "score": score, "suggestion": sugg}
        rows.append(row)
    # same network listed twice ('AT&T: PARAMOUNT NETWORK' / 'US: PARAMOUNT NETWORK HD'): an unmatched
    # channel borrows its twin's match (same cleaned-up name, or same station call sign)
    twins, twin_calls = {}, {}
    for r in rows:
        if r["epg_id"] and r["method"] not in ("none", "divider", "skip"):
            twins.setdefault(norm(r["name"]), r)
            for cs in call_signs(PREFIX.sub("", r["name"])):
                twin_calls.setdefault(cs, r)
    other_rows, other_logos, other_use = load_other(cfg)
    ch_by_key = {c["key"]: c for c in chans}

    def other_twins(name, cc):
        """The other service's matched rows for the same channel (same country), best first."""
        out = []
        for k in sorted(twin_keys(name)):
            for x in other_rows.get(k, []):
                if x["source"] in live and same_country(cc, prefix_country(x["name"]) or country_of_id(x["epg_id"])):
                    out.append(x)
        return out

    crossed = 0
    for r in rows:
        if r["method"] == "none" and r["key"] in ch_by_key:
            tw = other_twins(r["name"], ch_by_key[r["key"]]["cc"])
            if tw:
                r.update(source=tw[0]["source"], epg_id=tw[0]["epg_id"], method="twin", score=tw[0]["score"],
                         suggestion=f"same as {tw[0]['name']} in the other service")
                crossed += 1
    if crossed:
        print(f"Other service: {crossed} unmatched channels took the other service's match for the same channel")
    borrowed = 0
    for r in rows:
        if r["method"] != "none":
            continue
        t = twins.get(norm(r["name"]))
        if not t:
            t = next((twin_calls[cs] for cs in call_signs(PREFIX.sub("", r["name"])) if cs in twin_calls), None)
        if t and t["key"] != r["key"]:
            r.update(source=t["source"], epg_id=t["epg_id"], method="twin", score=t["score"],
                     suggestion=f"same as {t['name']}")
            borrowed += 1
    if borrowed:
        print(f"Twins: {borrowed} unmatched channels borrowed the match of the same channel in another group")
    if old:  # report channel-list changes since the last run
        new_keys = {c["key"] for c in chans}
        added = [r["name"] for r in rows if r["key"] not in old]
        gone = [r for k, r in old.items() if k not in new_keys]
        print(f"Channel list changes: {len(added)} new, {len(gone)} removed")
        for n in added[:25]:
            print(f"  + {n}")
        for r in gone[:25]:
            print(f"  - {r['name']}")
        lost = [r["name"] for r in gone if r.get("method") in ("manual", "skip")]
        if lost:
            print(f"  ! {len(lost)} hand-fixed channels disappeared (renamed?): {lost[:10]}")
    os.makedirs(os.path.dirname(map_path) or ".", exist_ok=True)
    with open(map_path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=MAP_FIELDS, extrasaction="ignore")
        w.writeheader()
        w.writerows(keep_saved.get(r["key"], r) for r in rows)

    # 4. programmes
    now = dt.datetime.now(UTC)
    if cfg.get("nfl_output") and paths.get("iptvepg-us"):
        try:
            week = nfl_week(paths["iptvepg-us"], now)
            if week:  # nothing in summer, or the source is down: the last list stays
                with open(os.path.join(ROOT, cfg["nfl_output"]), "w", encoding="utf-8") as f:
                    json.dump({"made": int(now.timestamp()), "games": week}, f)
            print(f"NFL: {len(week)} games this week, on {len({s for g in week for s in g['stations']})} local stations")
        except Exception as e:  # never lose the guide over this
            print(f"NFL: list not made ({describe_error(e)})")
    lo, hi = now - dt.timedelta(hours=6), now + dt.timedelta(days=int(cfg.get("days", 3)))
    found = {}  # (source, epg_id) -> [(start, stop, programme XML with channel="@@KEY@@")]
    by_key = {c["key"]: c for c in chans}
    unsure = {}  # playlist key -> the entries in feeds that need same_schedule() first
    feeds = {}  # playlist key -> [(source, epg_id), ...]: the match first, then other sources with the same channel
    for r in rows:
        if r["method"] in ("skip", "divider") or r["key"] not in by_key:
            continue
        if r["epg_id"] and r["source"] in live:
            alt = idx.alternates(by_key[r["key"]], r["source"], r["epg_id"])
            alt += [(x["source"], x["epg_id"]) for x in other_twins(r["name"], by_key[r["key"]]["cc"])
                    if (x["source"], x["epg_id"]) not in alt]
            feeds[r["key"]] = [(r["source"], r["epg_id"])] + [a for a in alt if a != (r["source"], r["epg_id"])]
            unsure[r["key"]] = [a for a in idx.no_country(by_key[r["key"]]) if a not in feeds[r["key"]]]
            feeds[r["key"]] += unsure[r["key"]]
    need = {}
    for fs in feeds.values():
        for src, cid in fs:
            need.setdefault(src, set()).add(cid)
    for src, ids in need.items():
        for el in stream_elements(paths[src], "programme"):
            cid = el.get("channel")
            if cid not in ids:
                continue
            start, stop = parse_time(el.get("start", "")), parse_time(el.get("stop", ""))
            if not start or start >= hi or (stop and stop <= lo) or is_placeholder(el):
                continue
            enrich_game_title(el)
            slim(el)
            el.set("channel", "@@KEY@@")
            found.setdefault((src, cid), []).append((start, stop or start, ET.tostring(el, encoding="unicode").strip()))
    for v in found.values():
        v.sort(key=lambda p: p[0])
    checked = []  # channels a guide without a country may carry on
    listings, extended = {}, 0  # playlist key -> [(start, stop, XML)]
    for k, fs in feeds.items():
        out = []
        for n, f in enumerate(fs):
            end = max((p[1] for p in out), default=None)
            if end and end >= hi - dt.timedelta(hours=3):
                break
            if f in unsure.get(k, ()):
                if not same_schedule(out, found.get(f, [])):
                    continue
                checked.append((k, f))
            more = [p for p in found.get(f, []) if end is None or p[0] >= end]
            # a later source only continues the schedule: no big hole between the two
            if more and (end is None or more[0][0] - end <= dt.timedelta(hours=6)):
                extended += bool(out)
                out = out + more
        if out:
            listings[k] = no_overlaps(out)
    if checked:
        print(f"Extended: {len(set(k for k, _ in checked))} US channels also continue from a guide without country ids (same shows)")
    if extended:
        print(f"Extended: {extended} times a channel's listings were continued from another source")

    # same channel listed twice ('TV: DALLAS, TX KTVT CBS 11' / 'US: CBS (KTVT)'): a channel left without
    # listings copies the listings of the one that has them (same call sign, or same cleaned-up name)
    def station_keys(name):
        cs = call_signs(PREFIX.sub("", name))
        return cs or [c for c in [station_call(name)] if c]

    donors_call, donors_name = {}, {}
    for r in rows:
        if r["key"] in listings:
            for cs in station_keys(r["name"]):
                donors_call.setdefault(cs, r["key"])
            donors_name.setdefault(norm(r["name"]), r["key"])
    copied = 0
    for r in rows:
        if r["key"] in listings or r["method"] in ("skip", "divider"):
            continue
        donor = next((donors_call[cs] for cs in station_keys(r["name"]) if cs in donors_call), None) \
            or donors_name.get(norm(r["name"]))
        if not donor and station_keys(r["name"]):  # small Spanish-network repeaters air the national feed
            net = re.search(r"UNIVISION|UNIM[AÁ]S|TELEMUNDO", r["name"].upper())
            if net:
                n = "unimas" if net.group(0).startswith("UNIM") else net.group(0).lower()
                donor = next((donors_name[k] for k in (n + "east", n) if k in donors_name), None)
        if donor:
            listings[r["key"]] = listings[donor]
            copied += 1
    if copied:
        print(f"Copied: {copied} channels without listings got the listings of the same channel elsewhere in the list")
    # every other channel in the playlist (other countries, PPV, 24/7): the service's own listings as they are
    rest, rest_listings = {}, {}
    own = cfg.get("other_channels_from")
    if own in paths:
        rest = {c["key"]: c for c in all_chans if c["key"] not in by_key and not re.match(r"\s*#{3,}", c["name"])}
        rest_listings = service_listings(paths[own], rest, lo, hi)
        for g in cfg.get("russian_guides", []):
            try:
                gp = fetch(expand(g["url"]), os.path.join(tmp, "ru_" + g["name"] + ".xml"), f"Russian guide {g['name']}")
                russian_extras(gp, rest, rest_listings, lo, hi)
                break
            except Exception as e:
                print(f"Russian guide {g['name']}: FAILED ({describe_error(e)})")
        n = sum(1 for ps in rest_listings.values() if any(p[0] <= now < p[1] for p in ps))
        print(f"Other channels: {len(rest_listings)} of {len(rest)} have listings in the service's own guide ({n} have a show on now)")
    with_data = set(listings)
    # GitHub refuses files over 100 MB: if the guide gets close, drop the furthest hours
    limit = float(cfg.get("max_mb", 92)) * 1e6
    size = {}
    for k, ps in listings.items():
        for start, _, p in ps:
            size[start] = size.get(start, 0) + len(p.encode("utf-8")) + len(k.encode("utf-8")) - 6
    total = sum(size.values())
    cut, plain_total = hi, total
    while plain_total > limit:
        cut -= dt.timedelta(hours=2)
        plain_total = sum(v for t, v in size.items() if t < cut)
    n_progs = sum(len(ps) for ps in listings.values())

    ahead = sorted((max(p[1] for p in ps) - now).total_seconds() / 86400 for ps in listings.values())
    if ahead:
        print("Reach: " + ", ".join(f"{sum(a >= d for a in ahead)} channels have {d}+ days" for d in (1, 2, 3, 4) if d <= cfg.get("days", 3))
              + f"; about {total / 1e6:.0f} MB")

    # 5. write
    out_path = os.path.join(ROOT, cfg.get("output", "public/guide.xml.gz"))
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    by_key = {c["key"]: c for c in chans}
    orig_logo = {k: c["logo"] for k, c in by_key.items()}
    for r in rows:  # the guide feed's logo (the station's own: KHOU 11, FOX 26) wins; provider logo is the fallback
        if r["key"] in by_key:
            feed_logo = SRC_ICONS.get((r["source"], r["epg_id"]), "")
            if feed_logo:
                by_key[r["key"]]["logo"] = feed_logo
            # local stations: the station's own logo (KHOU 11, FOX 26) beats a generic network logo
            looked_up = [station_call(r["name"])] if not call_signs(PREFIX.sub("", r["name"])) else []
            for cs in call_signs(PREFIX.sub("", r["name"]) + " " + r["epg_id"]) + [c for c in looked_up if c]:
                if cs in CALL_LOGOS:
                    by_key[r["key"]]["logo"] = CALL_LOGOS[cs][1]
                    break
    # a logo that many differently named channels share is a wrong one somewhere (Fox News showing FOX ONE):
    # take, in order, the other service's logo for the same channel and the guide feeds' logos for this channel:
    # the first that few channels use
    users = {}
    for u, names in other_use.items():
        users.setdefault(u, set()).update(names)
    for k, c in by_key.items():
        if c["logo"]:
            users.setdefault(c["logo"], set()).add(norm(c["name"]))
    swapped, changed = 0, {}
    for k, c in by_key.items():
        cur = c["logo"]
        if not cur or len(users.get(cur, ())) < 3 or ("tmsimg" in cur and len(users[cur]) <= 6):
            continue  # a guide feed's logo shared by a few variants of one channel (Space City HD / Home Network) is fine
        twin_logos = [u for t in sorted(twin_keys(c["name"])) for u in other_logos.get(t, [])]
        for u in twin_logos + [SRC_ICONS.get(fd) for fd in feeds.get(k, [])]:
            if u and u != cur and len(users.get(u, ())) <= 2:
                changed[k] = (cur, u)
                c["logo"] = u
                break
    # only keep a new logo that actually loads (a few guide feeds list pictures that no longer exist)
    def loads(url):
        for _ in range(2):
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (iptv-epg builder)"})
                with urllib.request.urlopen(req, timeout=15) as r:
                    if r.headers.get("content-type", "").startswith("image") and len(r.read(40000)) > 200:
                        return True
            except Exception:
                pass
        return False

    from concurrent.futures import ThreadPoolExecutor
    urls = sorted({u for _, u in changed.values()})
    with ThreadPoolExecutor(8) as pool:
        works = dict(zip(urls, pool.map(loads, urls)))
    for k, (old_logo, new_logo) in changed.items():
        if works[new_logo]:
            swapped += 1
        else:
            by_key[k]["logo"] = old_logo
    if changed:
        print(f"Logos: {swapped} channels swapped a widely shared logo for a channel-specific one "
              f"({len(changed) - swapped} new logos didn't load and were left alone)")
    row_ids = {r["key"]: [r["epg_id"]] for r in rows if r.get("epg_id")}
    shown = {k: by_key[k] for k in with_data}
    shown.update({k: rest[k] for k in rest_listings})
    myepg_logos(shown, {k: row_ids.get(k, []) + [c.get("tvg_id") or ""] for k, c in shown.items()}, cfg)
    # logo_overrides.csv: cleaned-up channel name -> logo URL, for feeds that carry the wrong picture
    # (Strong8K's own guide gives Fox News the FOX ONE logo)
    ov = os.path.join(ROOT, "logo_overrides.csv")
    if os.path.exists(ov):
        with open(ov, encoding="utf-8-sig", newline="") as f:
            fixes = {r["name"]: r["logo"] for r in csv.DictReader(f)}
        for c in list(by_key.values()) + [rest[k] for k in rest_listings]:
            c["logo"] = override_logo(fixes, c["name"]) or c["logo"]
    save_logos(by_key, cfg)
    for c in by_key.values():  # logo_swap: a saved picture that is wrong wherever it turns up (NBC's Olympics peacock)
        swap_logo(c, cfg)
    in_guide = [by_key[k] for k in with_data] + [rest[k] for k in rest_listings]
    full_quality(in_guide, cfg)
    light_logos(in_guide, cfg)
    def write(f, before, also=None):
        shown = {k: by_key[k] for k in with_data}
        shown.update({k: rest[k] for k in also or {}})
        f.write('<?xml version="1.0" encoding="UTF-8"?>\n<tv generator-info-name="iptv-epg">\n')
        for k, c in sorted(shown.items(), key=lambda kc: kc[1]["name"].lower()):
            f.write(f"<channel id={quoteattr(k)}><display-name>{escape(c['name'])}</display-name>")
            if c["logo"]:
                f.write(f"<icon src={quoteattr(c['logo'])}/>")
            f.write("</channel>\n")
        for k, ps in list(listings.items()) + list((also or {}).items()):
            chan = "channel=" + quoteattr(k)
            for start, _, p in ps:
                if start < before:
                    f.write(p.replace('channel="@@KEY@@"', chan, 1) + "\n")
        f.write("</tv>\n")

    with gzip.open(out_path, "wt", encoding="utf-8") as f:
        write(f, hi, rest_listings)  # the plain copy has no room for the other channels
    if cfg.get("plain_output"):
        with open(os.path.join(ROOT, cfg["plain_output"]), "w", encoding="utf-8", newline="\n") as f:
            write(f, cut)
        if cut < hi:
            print(f"Plain .xml copy: {(cut - now).total_seconds() / 86400:.1f} days ahead ({plain_total / 1e6:.0f} MB); the zipped guide has all days")

    counts = {}
    for r in rows:
        counts[r["method"]] = counts.get(r["method"], 0) + 1
    no_data = sum(1 for r in rows if r["method"] not in ("skip", "none", "divider") and r["key"] not in with_data)
    print(f"Matched: {counts}")
    print(f"Guide: {len(with_data)} channels, {n_progs} programmes -> {os.path.relpath(out_path, ROOT)}")
    if no_data:
        print(f"Note: {no_data} matched channels had no programmes in the window")
    if not n_progs:
        sys.exit("Guide came out empty; not publishing it.")


if __name__ == "__main__":
    main()
