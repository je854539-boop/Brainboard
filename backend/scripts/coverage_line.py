"""Daily WHAT / WHEN / WHY coverage line for the Daily Sweep.

  python scripts/coverage_line.py TOUCH.json DEALS.json STATEMENTS.json CLAIMS.json \
      [--color COLOR.json] [--date yyyy-mm-dd] [--json out.json]

Inputs are Sheets get_values dumps (Touch Log A:S, Deal History, Statement
Math, Said vs Real; Color Log optional, so red leads drop out). Read only.
"""
import argparse
import datetime as dt
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from app.services import coverage  # noqa: E402
from app.services import floor_ledger as fl  # noqa: E402
from app.services import lead_timeline as lt  # noqa: E402


def _vals(path):
    v = json.load(open(path))["values"]
    return v[1:] if v and str(v[0][0]).strip().lower() in ("date", "timestamp", "when", "lead", "datetime") else v


def main():
    ap = argparse.ArgumentParser()
    for t in ("touch", "deals", "statements", "claims"):
        ap.add_argument(t)
    ap.add_argument("--color"); ap.add_argument("--date", default=dt.date.today().isoformat()); ap.add_argument("--json")
    a = ap.parse_args()
    led = {"touches": fl.parse_rows(_vals(a.touch), fl.parse_touch_row),
           "milestones": fl.parse_rows(_vals(a.deals), fl.parse_milestone_row),
           "statements": fl.parse_rows(json.load(open(a.statements))["values"], fl.parse_statement_row),
           "claims": fl.parse_rows(_vals(a.claims), fl.parse_claim_row)}
    if a.color:
        led["color_moves"] = fl.parse_rows(_vals(a.color), fl.parse_color_row)
    cov = coverage.pipeline_coverage(lt.build_timelines(led), dt.date.fromisoformat(a.date))
    print(cov["line"])
    print("buckets:", cov["buckets"]); print("why from:", cov["why_from"])
    print("one layer short (cheapest wins):")
    for r in cov["one_short"][:15]:
        print(f"  {str(r['lead'])[:34]:34} missing {r['missing']:4} -> {r['fix']}")
    if a.json:
        json.dump(cov, open(a.json, "w"), indent=1, default=str)


if __name__ == "__main__":
    main()
