#!/usr/bin/env python3
"""Build stations.csv (network, market, state, call sign, channel) from Wikipedia affiliate-list pages.

The pages are downloaded first (PowerShell, because this PC's Python rejects Wikipedia's certificate):
  tools\\fetch_stations.ps1  -> saves <NETWORK>.json files, then runs this script.
Usage: python tools/build_stations.py <folder with NETWORK.json files> <output stations.csv>
"""
import csv, html, json, os, re, sys

CALL = re.compile(r"^([KW][A-Z]{2,3})(?:-(?:TV|DT|LD|CD|LP|CA)\d?)?$")


def cells(row):
    out = []
    for c in re.findall(r"<t[hd][^>]*>(.*?)</t[hd]>", row, re.S):
        c = re.sub(r"<style.*?</style>", "", c, flags=re.S)
        c = re.sub(r"<sup.*?</sup>", "", c, flags=re.S)
        t = html.unescape(re.sub(r"<[^>]+>", "", c)).strip()
        out.append(re.sub(r"[\s*†‡§^#]+$", "", t))  # 'KRIV **' = network-owned marker
    return out


def main(folder, out_path):
    rows_out = []
    for fn in sorted(os.listdir(folder)):
        if not fn.endswith(".json"):
            continue
        net = fn[:-5]
        raw = json.load(open(os.path.join(folder, fn), encoding="utf-8-sig"))
        if "parse" not in raw:
            continue
        market = state = ""
        for table in re.findall(r'<table class="wikitable.*?</table>', raw["parse"]["text"], re.S):
            for row in re.findall(r"<tr[^>]*>(.*?)</tr>", table, re.S):
                c = cells(row)
                si = next((i for i, x in enumerate(c) if CALL.match(x)), None)
                if si is None or si + 1 >= len(c):
                    continue
                before = c[:si]
                if len(before) >= 2:
                    market, state = before[0], before[1]
                elif len(before) == 1:
                    market = before[0]
                m = re.match(r"(\d+)", c[si + 1])
                rows_out.append({"network": net, "market": market, "state": state,
                                 "call": CALL.match(c[si]).group(1), "station": c[si],
                                 "channel": m.group(1) if m else ""})
    with open(out_path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["network", "market", "state", "call", "station", "channel"])
        w.writeheader()
        w.writerows(rows_out)
    by = {}
    for r in rows_out:
        by[r["network"]] = by.get(r["network"], 0) + 1
    print(f"stations.csv: {len(rows_out)} stations", by)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
