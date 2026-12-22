"""Brain Ledger CLI (for the morning routine).

  log:   python scripts/brain_ledger.py log TOUCH DEALS STATEMENTS CLAIMS --date D \
             [--color C] [--picks picks.json] [--money money.json] --out rows.json
  grade: python scripts/brain_ledger.py grade TOUCH DEALS STATEMENTS CLAIMS --date D \
             [--color C] --ledger LEDGER_EXPORT.json --out updates.json

log writes {"rows": [...]} (A:N, J:N blank) to append to 'Brain Ledger';
grade writes {"updates": [{"range", "values"}], "scorecard": [...lines]} for
due rows (columns J:M only). The ledger export must include the header row
('Brain Ledger'!A1:N).
"""
import argparse
import datetime as dt
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from app.services import brain_ledger as bl  # noqa: E402
from app.services import floor_ledger as fl  # noqa: E402
from app.services import lead_timeline as lt  # noqa: E402


def _vals(path):
    v = json.load(open(path))["values"]
    return v[1:] if v and str(v[0][0]).strip().lower() in ("date", "timestamp", "when", "lead", "datetime") else v


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["log", "grade"])
    for t in ("touch", "deals", "statements", "claims"):
        ap.add_argument(t)
    ap.add_argument("--color"); ap.add_argument("--date", default=dt.date.today().isoformat())
    ap.add_argument("--picks"); ap.add_argument("--money"); ap.add_argument("--ledger"); ap.add_argument("--out", required=True)
    a = ap.parse_args()
    led = {"touches": fl.parse_rows(_vals(a.touch), fl.parse_touch_row),
           "milestones": fl.parse_rows(_vals(a.deals), fl.parse_milestone_row),
           "statements": fl.parse_rows(json.load(open(a.statements))["values"], fl.parse_statement_row),
           "claims": fl.parse_rows(_vals(a.claims), fl.parse_claim_row)}
    if a.color:
        led["color_moves"] = fl.parse_rows(_vals(a.color), fl.parse_color_row)
    tl = lt.build_timelines(led)
    day = dt.date.fromisoformat(a.date)
    if a.mode == "log":
        picks = json.load(open(a.picks)) if a.picks else None
        money = json.load(open(a.money)) if a.money else None
        rows = bl.rows_for_day(tl, day, picks, money)
        json.dump({"rows": rows}, open(a.out, "w"), default=str)
        kinds = {}
        for r in rows:
            kinds[r[1] + "/" + r[4]] = kinds.get(r[1] + "/" + r[4], 0) + 1
        print(f"BRAIN LEDGER log {day}: {len(rows)} rows {kinds}")
    else:
        rows = json.load(open(a.ledger))["values"]
        body = rows[1:] if rows and rows[0] and rows[0][0] == "Date" else rows
        ups = bl.grade(body, tl, day, first_row=2 if body is not rows else 1)
        sc = bl.scorecard(body)
        json.dump({"updates": ups, "scorecard": sc["lines"]}, open(a.out, "w"), default=str)
        print(f"BRAIN LEDGER grade {day}: {len(ups)} rows due and graded")
        for line in sc["lines"]:
            print("  " + line)


if __name__ == "__main__":
    main()
