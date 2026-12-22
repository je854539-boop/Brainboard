"""Weekly scorecard: is the loop closed and is it working?

    python scripts/scorecard.py --touch TOUCH.json --deals DEALS.json [--picks PICKS.json] [--end 2026-12-22] [--days 7]

Inputs are Sheets exports ({"values": [...]}, header row first): Touch Log A:S,
Deal History A:H, Brain Picks A:V. Prints, for the window and the one before it:
  - conversations and docs by line (company dialer, cells, SignalWire ...)
  - SignalWire by frozen tier, and ranked vs explore (the control)
  - docs in -> submitted within 48h
  - picks followed within a day (Brain Picks P)
  - Lead Source coverage on leads created in the window, and the leads missing it
Read only: writes nothing.
"""

import argparse
import collections
import datetime as dt
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

CONV = {"CONTACT", "DOCS_PROMISED", "DOCS_IN"}
CALLS = CONV | {"HANGUP", "PICKUP", "NA", "VM", "AI_SCREENER", "RANG_NO_PICKUP", "BAD_NUMBER"}


def rows(path):
    return json.load(open(path))["values"][1:] if path else []


def cell(r, i):
    return r[i].strip() if len(r) > i and r[i] else ""


def day(s):
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%m/%d/%y"):
        try:
            return dt.datetime.strptime(s.strip()[:10], fmt).date()
        except ValueError:
            continue
    return None


def line_of(r):
    ln = cell(r, 5).lower()
    if "signalwire" in ln or cell(r, 14).lower() == "signalwire":
        return "SignalWire"
    if "dialer" in ln:
        return "company dialer"
    if "cell" in ln:
        return "cells"
    return ln or "unknown"


def window(touch, deals, picks, start, end):
    out = {}
    by_line = collections.defaultdict(lambda: [0, 0, 0])            # calls, convs, docs
    sw_tier = collections.defaultdict(lambda: [0, 0])               # calls, convs
    for r in touch:
        d = day(cell(r, 0))
        if not d or not (start <= d <= end):
            continue
        res = cell(r, 8).upper()
        ln = line_of(r)
        b = by_line[ln]
        b[0] += res in CALLS
        b[1] += res in CONV
        b[2] += res == "DOCS_IN"
        if ln == "SignalWire":
            m = re.search(r"tier (\S+)( explore)?", cell(r, 13))
            key = ("explore" if m and m.group(2) else f"tier {m.group(1)}") if m else "tier ?"
            sw_tier[key][0] += 1
            sw_tier[key][1] += res in CONV
    out["by_line"], out["sw_tier"] = dict(by_line), dict(sw_tier)

    docs_on, sub_on, created = {}, {}, {}
    for r in deals:
        d, lead, stage = day(cell(r, 0)), cell(r, 1).lower(), cell(r, 3).upper()
        if not d or not lead:
            continue
        if stage in ("DOCS_IN", "APP_IN"):
            docs_on.setdefault(lead, d)
        if stage == "SUBMITTED":
            sub_on.setdefault(lead, d)
        if stage == "LEAD_CREATED" and start <= d <= end:
            created[lead] = cell(r, 5)
    docs = [k for k, d in docs_on.items() if start <= d <= end]
    fast = [k for k in docs if k in sub_on and 0 <= (sub_on[k] - docs_on[k]).days <= 2]
    out["docs_in"], out["submitted_48h"] = len(docs), len(fast)
    out["created"], out["created_no_source"] = len(created), sorted(k for k, v in created.items() if not v)

    pk = [r for r in picks if (d := day(cell(r, 0))) and start <= d <= end]
    graded = [r for r in pk if cell(r, 15)]
    out["picks"], out["picks_graded"] = len(pk), len(graded)
    out["picks_followed"] = sum(cell(r, 15).upper() in ("Y", "YES", "TRUE", "1") for r in graded)
    return out


def show(label, w):
    print(f"\n== {label}")
    print(f"{'line':16}{'calls':>7}{'convs':>7}{'docs':>6}")
    for ln, (c, v, d) in sorted(w["by_line"].items(), key=lambda x: -x[1][0]):
        print(f"{ln:16}{c:>7}{v:>7}{d:>6}")
    if w["sw_tier"]:
        print("SignalWire, frozen tier -> conversations per call (explore = random control):")
        for k, (c, v) in sorted(w["sw_tier"].items()):
            print(f"  {k:10}{c:>5} calls  {v / c if c else 0:.0%}")
    rate = f"{w['submitted_48h'] / w['docs_in']:.0%}" if w["docs_in"] else "-"
    print(f"docs in {w['docs_in']}  -> submitted within 48h {w['submitted_48h']} ({rate}; target 85%)")
    if w["picks_graded"]:
        print(f"picks followed within a day: {w['picks_followed']}/{w['picks_graded']} "
              f"({w['picks_followed'] / w['picks_graded']:.0%}; target 40%)")
    miss = w["created_no_source"]
    print(f"new leads {w['created']}, missing Lead Source {len(miss)}" + (f": {', '.join(miss[:15])}" if miss else ""))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--touch", required=True)
    ap.add_argument("--deals", required=True)
    ap.add_argument("--picks")
    ap.add_argument("--end", default=dt.date.today().isoformat())
    ap.add_argument("--days", type=int, default=7)
    a = ap.parse_args()
    touch, deals, picks = rows(a.touch), rows(a.deals), rows(a.picks)
    end = dt.date.fromisoformat(a.end)
    for label, e in (("this week", end), ("week before", end - dt.timedelta(days=a.days))):
        s = e - dt.timedelta(days=a.days - 1)
        show(f"{label}: {s} to {e}", window(touch, deals, picks, s, e))


if __name__ == "__main__":
    main()
