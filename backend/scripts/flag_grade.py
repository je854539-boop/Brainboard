"""Grade every Brain Picks flag against what happened next.

  python scripts/flag_grade.py TOUCH.json DEALS.json STATEMENTS.json CLAIMS.json \
      [--start 2026-09-01] [--end 2026-12-08] [--step 7] [--live] [--json out.json]

--live grades only leads with a real conversation in the last 21 days.

Inputs are Sheets get_values dumps (Touch Log A:S, Deal History, Statement
Math, Said vs Real). End should be at least 14 days back so outcomes are known.
"""
import argparse
import datetime as dt
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from app.services import flag_grades as fg  # noqa: E402
from app.services import floor_ledger as fl  # noqa: E402
from app.services import lead_timeline as lt  # noqa: E402


def _vals(path, skip_header=True):
    v = json.load(open(path))["values"]
    return v[1:] if skip_header and v and str(v[0][0]).strip().lower() in ("date", "timestamp", "when", "lead") else v


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("touch"); ap.add_argument("deals"); ap.add_argument("statements"); ap.add_argument("claims")
    ap.add_argument("--start", default=None); ap.add_argument("--end", default=None)
    ap.add_argument("--step", type=int, default=7); ap.add_argument("--live", action="store_true"); ap.add_argument("--json", default=None)
    a = ap.parse_args()
    led = {"touches": fl.parse_rows(json.load(open(a.touch))["values"][1:], fl.parse_touch_row),
           "milestones": fl.parse_rows(json.load(open(a.deals))["values"][1:], fl.parse_milestone_row),
           "statements": fl.parse_rows(json.load(open(a.statements))["values"], fl.parse_statement_row),
           "claims": fl.parse_rows(json.load(open(a.claims))["values"][1:], fl.parse_claim_row)}
    tls = lt.build_timelines(led)
    end = dt.date.fromisoformat(a.end) if a.end else dt.date.today() - dt.timedelta(days=14)
    start = dt.date.fromisoformat(a.start) if a.start else end - dt.timedelta(days=112)
    rows = fg.replay(tls, start, end, a.step, a.live)
    grades = fg.grade(rows)
    base = fg.base_rates(rows)
    print(f"replayed {start}..{end} every {a.step}d: {len(rows)} lead-days, "
          f"{len({r['key'] for r in rows})} leads")
    print("unflagged base:", base)
    print(f"{'flag':14}{'n':>5}{'leads':>6}{'docsIn':>7}  {'talk3d':>16}  {'docs7d':>16}  {'adv14d':>16}  verdict")
    for g in grades:
        cell = lambda m: (f"{g[m]['rate']:.0%} vs {g[m]['base']:.0%} x{g[m]['lift']}"
                          if g[m]["rate"] is not None and g[m]["base"] else "-")
        print(f"{g['flag']:14}{g['n']:>5}{g['leads']:>6}{g['docs_in_share']:>7}  {cell('talk_3d'):>16}  "
              f"{cell('docs_7d'):>16}  {cell('adv_14d'):>16}  [{g['main']}] {g['verdict']}")
    if a.json:
        json.dump({"start": str(start), "end": str(end), "base": base, "grades": grades},
                  open(a.json, "w"), indent=1, default=str)


if __name__ == "__main__":
    main()
