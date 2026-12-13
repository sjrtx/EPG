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
import json
import os
import re
import sys
import tempfile
import unicodedata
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


def fetch(src, dest):
    if re.match(r"https?://", src, re.I):
        req = urllib.request.Request(src, headers={"User-Agent": "Mozilla/5.0 (iptv-epg builder)"})
        with urllib.request.urlopen(req, timeout=300) as r, open(dest, "wb") as f:
            while True:
                chunk = r.read(1 << 20)
                if not chunk:
                    break
                f.write(chunk)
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
PREFIX = re.compile(r"^\s*([a-z&+]{2,6})\s*[:|]\s*", re.I)  # 'US: ', 'UK | ', 'AT&T: ', 'TV: '
NOT_COUNTRY = {"tv"}


def prefix_country(text):
    m = PREFIX.match(text or "")
    cc = m.group(1).lower() if m else ""
    return cc if re.fullmatch(r"[a-z]{2}", cc) and cc not in NOT_COUNTRY else ""


# US/Canada/Mexico station call signs: KTRK, WTVJ-DT, KXLN-LD
CALL = re.compile(r"\b([KWXC][A-Z]{2,3})(?:-?(?:DT|TV|LD|CD|LP|CA)\d?)?\b")
CALL_STOP = {"WEST", "WILD", "WORLD", "WWE", "KIDS", "KING", "WEEK", "CNBC", "CMT", "CNN", "CBS", "CW",
             "WAR", "WOW", "KISS", "CSPAN", "CINE", "COZI", "COMET", "CHARGE", "CLASSIC", "CRIME", "COURT",
             "XTRA", "CBC", "CTV", "CPAC", "CLIP", "WINE", "WEB", "WEATHER", "WOMEN", "CARS", "CASH"}


def call_signs(text):
    return [c for c in CALL.findall((text or "").upper()) if c not in CALL_STOP and len(c) >= 4]


def norm(name):
    """'US: ESPN 2 FHD ᴿᴬᵂ' -> 'espn2'. Keeps east/west/pacific (different schedules)."""
    s = unicodedata.normalize("NFKD", name or "")
    s = "".join(c for c in s if not unicodedata.combining(c)).lower()  # 'Español' -> 'espanol'
    s = PREFIX.sub("", s)
    s = s.replace("&", " and ").replace("+", " plus ")
    s = re.sub(r"[^a-z0-9 ]", " ", s)
    s = JUNK.sub(" ", s)
    return re.sub(r"\s+", "", s)


COUNTRY = re.compile(r"\.([a-z]{2})(?:_[a-z]+)?\d*(?:@.*)?$")  # ESPN.us, ESPN.HD.us2, KTRK.us_locals1, ESPN.us@HD


def country_of_id(cid):
    m = COUNTRY.search((cid or "").lower())
    return m.group(1) if m else ""


def name_from_id(cid):
    """'ESPN.Deportes.HD.us2' -> 'ESPN Deportes HD' (the whole id, never just its first part)."""
    return COUNTRY.sub("", (cid or "").lower()).replace(".", " ")


# ---------------------------------------------------------------- playlist
ATTR = re.compile(r'([\w-]+)="([^"]*)"')


def parse_playlist(path):
    with open_maybe_gz(path) as f:
        text = f.read().decode("utf-8", "replace")
    chans, seen = [], set()
    for line in text.splitlines():
        if not line.startswith("#EXTINF"):
            continue
        attrs = {k.lower(): v.strip() for k, v in ATTR.findall(line)}
        rest = ATTR.sub("", line)
        name = rest.split(",", 1)[1].strip() if "," in rest else ""
        tid = attrs.get("tvg-id", "")
        key = tid or attrs.get("tvg-name", "") or name
        if not key or key in seen:
            continue
        seen.add(key)
        cc = country_of_id(tid) or prefix_country(name)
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
        p = fetch(f"{api}&action={action}", os.path.join(tmp, f"{action}.json"))
        with open(p, "rb") as f:
            return json.loads(f.read())
    cats = {str(c["category_id"]): c["category_name"] for c in get("get_live_categories")}
    chans, seen = [], set()
    for s in get("get_live_streams"):
        if str(s.get("is_adult", "0")) == "1":
            continue
        name = (s.get("name") or "").strip()
        tid = (s.get("epg_channel_id") or "").strip()
        key = tid or name  # TiviMate links an Xtream channel to the guide by epg_channel_id
        if not key or key in seen:
            continue
        seen.add(key)
        group = cats.get(str(s.get("category_id")), "")
        chans.append({
            "key": key, "tvg_id": tid, "name": name, "tvg_name": "",
            "logo": s.get("stream_icon") or "", "group": group,
            "cc": country_of_id(tid) or prefix_country(group) or prefix_country(name),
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


SRC_ICONS = {}  # (source, epg_id) -> logo URL from that guide feed


def scan_channels(path, src):
    out = {}
    for el in stream_elements(path, "channel"):
        cid = el.get("id")
        if cid:
            out[cid] = [d.text.strip() for d in el.findall("display-name") if d.text and d.text.strip()]
            icon = el.find("icon")
            if icon is not None and icon.get("src"):
                SRC_ICONS[(src, cid)] = icon.get("src")
    return out


# ---------------------------------------------------------------- matching
class Index:
    def __init__(self, sources):  # sources: [(src_name, {id: [names]})] in priority order
        self.by_id, self.by_norm, self.by_call = {}, {}, {}
        for src, chans in sources:
            for cid, names in chans.items():
                self.by_id.setdefault(cid.lower(), (src, cid))
                from_id = name_from_id(cid)
                no_league = re.sub(r"^(mlb|milb|nba|wnba|nhl|nfl|mls|nwsl|ncaa|mma)-", "", from_id)  # MLB-AtlantaBraves
                for n in dict.fromkeys(names + [from_id, no_league]):
                    k = norm(n)
                    if k:
                        self.by_norm.setdefault(k, []).append((src, cid))
                    m = CALL.match(n.strip().upper())  # station guides start with the call sign
                    if m and m.group(1) not in CALL_STOP and len(m.group(1)) >= 4:
                        self.by_call.setdefault(m.group(1), (src, cid))
        self.keys = list(self.by_norm)

    def _pick(self, cands, cc):
        if cc:
            same = [c for c in cands if country_of_id(c[1]) == cc]
            if same:
                return same[0]
            if any(country_of_id(c[1]) for c in cands):
                return None  # only other countries' channels: don't guess
        return cands[0]

    def match(self, ch, cutoff):
        """-> (src, epg_id, method, score, suggestion)"""
        if ch["tvg_id"] and ch["tvg_id"].lower() in self.by_id:
            src, cid = self.by_id[ch["tvg_id"].lower()]
            return src, cid, "id", 1.0, ""
        for nm in (ch["tvg_name"], ch["name"]):
            k = norm(nm)
            if k in self.by_norm:
                hit = self._pick(self.by_norm[k], ch["cc"])
                if hit:
                    return hit[0], hit[1], "name", 0.95, ""
        if ch["cc"] in ("", "us", "ca", "mx"):
            for cs in call_signs(PREFIX.sub("", ch["name"])):
                if cs in self.by_call:
                    src, cid = self.by_call[cs]
                    return src, cid, "callsign", 0.9, ""
        k = norm(ch["name"])
        digits = re.findall(r"\d+", k)
        best, best_score = None, 0.0
        for cand in difflib.get_close_matches(k, self.keys, n=5, cutoff=0.6) if k else []:
            if re.findall(r"\d+", cand) != digits:  # 'Overflow 2' is not 'Overflow'
                continue
            if cand[:3] != k[:3]:  # 'NHL Network' is not 'MLB Network', 'Cine' is not 'CNN'
                continue
            hit = self._pick(self.by_norm[cand], ch["cc"])
            score = difflib.SequenceMatcher(None, k, cand).ratio()
            if hit and score > best_score:
                best, best_score = hit, score
        if best and best_score >= cutoff:
            return best[0], best[1], "fuzzy", round(best_score, 2), ""
        sugg = f"{best[1]} ({best_score:.2f})" if best else ""
        return "", "", "none", 0.0, sugg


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


def main():
    cfg_path = sys.argv[sys.argv.index("--config") + 1] if "--config" in sys.argv else "config.json"
    cfg_path = cfg_path if os.path.isabs(cfg_path) else os.path.join(ROOT, cfg_path)
    with open(cfg_path, encoding="utf-8-sig") as f:  # -sig: tolerate Notepad's BOM
        cfg = json.load(f)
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
        all_chans = parse_playlist(fetch(pl_src, os.path.join(tmp, "playlist.m3u")))
    chans = [c for c in all_chans if group_ok(c["group"], cfg)]
    print(f"Playlist: {len(chans)} channels after group filters")

    # 2. sources
    sources, paths = [], {}
    for i, s in enumerate(cfg["sources"]):
        url = expand(s.get("url", ""))
        if not url:
            print(f"Source {s['name']}: no URL set, skipped")
            continue
        try:
            p = fetch(url, os.path.join(tmp, f"src{i}.xml"))
            chs = scan_channels(p, s["name"])
            sources.append((s["name"], chs))
            paths[s["name"]] = p
            print(f"Source {s['name']}: {len(chs)} channels")
        except Exception as e:  # message only, never the URL
            print(f"Source {s['name']}: FAILED ({type(e).__name__})")
    if not sources:
        sys.exit("Every EPG source failed; keeping yesterday's guide.")

    # 3. match (hand edits win)
    map_path = os.path.join(ROOT, cfg.get("map", "channel_map.csv"))
    old = load_map(map_path)
    idx = Index(sources)
    live = {n for n, _ in sources}
    cutoff = float(cfg.get("fuzzy_cutoff", 0.86))
    rows = []
    for ch in chans:
        prev = old.get(ch["key"])
        if prev and prev.get("method") in ("manual", "skip"):
            row = dict(prev, name=ch["name"], group=ch["group"])
        elif re.match(r"\s*#{3,}", ch["name"]):  # '##### ABC ALABAMA #####' divider rows, not channels
            row = {"key": ch["key"], "name": ch["name"], "group": ch["group"], "source": "",
                   "epg_id": "", "method": "divider", "score": 0, "suggestion": ""}
        else:
            src, cid, method, score, sugg = idx.match(ch, cutoff)
            row = {"key": ch["key"], "name": ch["name"], "group": ch["group"], "source": src,
                   "epg_id": cid, "method": method, "score": score, "suggestion": sugg}
        rows.append(row)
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
        w.writerows(rows)

    # wanted[source][epg_id] -> [playlist keys]
    wanted = {}
    for r in rows:
        if r["method"] == "skip" or not r["epg_id"] or r["source"] not in live:
            continue
        wanted.setdefault(r["source"], {}).setdefault(r["epg_id"], []).append(r["key"])

    # 4. programmes
    now = dt.datetime.now(UTC)
    lo, hi = now - dt.timedelta(hours=6), now + dt.timedelta(days=int(cfg.get("days", 3)))
    progs, with_data = [], set()
    for src, ids in wanted.items():
        for el in stream_elements(paths[src], "programme"):
            keys = ids.get(el.get("channel"))
            if not keys:
                continue
            start, stop = parse_time(el.get("start", "")), parse_time(el.get("stop", ""))
            if not start or start >= hi or (stop and stop <= lo):
                continue
            for k in keys:
                el.set("channel", k)
                progs.append(ET.tostring(el, encoding="unicode").strip())
                with_data.add(k)

    # 5. write
    out_path = os.path.join(ROOT, cfg.get("output", "public/guide.xml.gz"))
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    by_key = {c["key"]: c for c in chans}
    for r in rows:  # no provider logo -> use the matched guide feed's logo
        if r["key"] in by_key and not by_key[r["key"]]["logo"]:
            by_key[r["key"]]["logo"] = SRC_ICONS.get((r["source"], r["epg_id"]), "")
    with gzip.open(out_path, "wt", encoding="utf-8") as f:
        f.write('<?xml version="1.0" encoding="UTF-8"?>\n<tv generator-info-name="iptv-epg">\n')
        for k in sorted(with_data, key=lambda k: by_key[k]["name"].lower()):
            c = by_key[k]
            f.write(f"<channel id={quoteattr(k)}><display-name>{escape(c['name'])}</display-name>")
            if c["logo"]:
                f.write(f"<icon src={quoteattr(c['logo'])}/>")
            f.write("</channel>\n")
        for p in progs:
            f.write(p + "\n")
        f.write("</tv>\n")

    counts = {}
    for r in rows:
        counts[r["method"]] = counts.get(r["method"], 0) + 1
    no_data = sum(1 for r in rows if r["method"] not in ("skip", "none", "divider") and r["key"] not in with_data)
    print(f"Matched: {counts}")
    print(f"Guide: {len(with_data)} channels, {len(progs)} programmes -> {os.path.relpath(out_path, ROOT)}")
    if no_data:
        print(f"Note: {no_data} matched channels had no programmes in the window")
    if not progs:
        sys.exit("Guide came out empty; not publishing it.")


if __name__ == "__main__":
    main()
