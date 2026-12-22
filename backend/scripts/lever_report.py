"""Lever report: for every conversation (CONTACT / DOCS_PROMISED) before a
lead's docs landed, did docs or an app come in within 3 days? Compared with
and without each lever tag (Touch Log col S, or derived from the text).

  python scripts/lever_report.py --touch tl.json --deal dh.json [--since 2026-12-22]
  python scripts/lever_report.py backfill --touch tl.json --out s_col.json

`backfill` prints the column S values (one per Touch Log row, in sheet order)
so the routine can write 'Touch Log'!S2:S. Reads files only; contacts no one.
"""
from __future__ import annotations

import argparse
import collections
import datetime as dt
import json
import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.services import floor_ledger as fl  # noqa: E402
from app.services import lead_timeline as lt  # noqa: E402
from app.services import levers as lv  # noqa: E402

WINDOW = 3


def _vals(path):
    data = json.load(open(path))
    vals = data.get("values", []) if isinstance(data, dict) else data
    if vals and str(vals[0][0]).strip().lower() == "date":
        vals = vals[1:]
    return vals


def _wilson(k, n, z=1.645):
    if not n:
        return None
    p = k / n
    den = 1 + z * z / n
    c = p + z * z / (2 * n)
    m = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return round((c - m) / den, 3), round((c + m) / den, 3)


def report(a) -> dict:
    touches = fl.parse_rows(_vals(a.touch), fl.parse_touch_row)
    deal = fl.parse_rows(_vals(a.deal), fl.parse_milestone_row) if a.deal else []
    tl = lt.build_timelines({"touches": touches, "milestones": deal})
    since = dt.date.fromisoformat(a.since) if a.since else None
    rows = []
    for events in tl.values():
        docs = sorted({e.at.date() for e in events
                       if (e.kind == "touch" and e.data.get("result") == "DOCS_IN")
                       or (e.kind == "milestone" and e.data.get("stage") in lt.DOCS_STAGES)})
        for e in events:
            t = e.data
            if e.kind != "touch" or t.get("result") not in ("CONTACT", "DOCS_PROMISED"):
                continue
            day = t.get("occurred_on")
            if not day or (since and day < since) or (docs and day > docs[-1]):
                continue
            rows.append((set(lv.levers_for(t)), any(0 <= (d - day).days <= WINDOW for d in docs)))
    base = sum(h for _, h in rows) / len(rows) if rows else None
    out = []
    for tag in lv.LEVERS:
        with_ = [h for tags, h in rows if tag in tags]
        without = [h for tags, h in rows if tag not in tags]
        p_w = sum(with_) / len(with_) if with_ else None
        p_wo = sum(without) / len(without) if without else None
        out.append({"lever": tag, "n": len(with_), "docs_3d": sum(with_), "rate": round(p_w, 3) if p_w is not None else None,
                    "ci90": _wilson(sum(with_), len(with_)), "rate_without": round(p_wo, 3) if p_wo is not None else None,
                    "lift": round(p_w / p_wo, 2) if p_w is not None and p_wo else None})
    return {"conversations": len(rows), "docs_3d": sum(h for _, h in rows),
            "base_rate": round(base, 3) if base is not None else None, "window_days": WINDOW,
            "levers": sorted(out, key=lambda r: -(r["rate"] or 0))}


def backfill(a) -> dict:
    vals = _vals(a.touch)
    col = []
    for i, row in enumerate(vals):
        t = fl.parse_touch_row(row, i + 2)
        col.append([",".join(lv.levers_for(t)) if t else ""])
    tagged = sum(1 for c in col if c[0])
    return {"rows": len(col), "tagged": tagged, "counts": collections.Counter(
        x for c in col for x in c[0].split(",") if x), "values": col}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", nargs="?", default="report", choices=["report", "backfill"])
    ap.add_argument("--touch", required=True)
    ap.add_argument("--deal")
    ap.add_argument("--since")
    ap.add_argument("--out")
    a = ap.parse_args()
    out = report(a) if a.mode == "report" else backfill(a)
    text = json.dumps(out, indent=1, default=str)
    if a.out:
        open(a.out, "w").write(text)
        print(json.dumps({k: v for k, v in out.items() if k != "values"}, default=str))
    else:
        print(text)


if __name__ == "__main__":
    main()
