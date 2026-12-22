"""Phase A morning list: what blinds the brain, worst dollars first, and the scoreboard.

  python scripts/phase_a.py TOUCH.json DEALS.json STATEMENTS.json CLAIMS.json \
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
from app.services import phase_a as pa  # noqa: E402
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
    r = pa.phase_a(lt.build_timelines(led), dt.date.fromisoformat(a.date))
    print(r["line"])
    print(f"\n1. DOCS IN, NO STATEMENT MATH ({len(r['docs_without_statement_math'])}), furthest along and biggest first:")
    for x in r["docs_without_statement_math"][:25]:
        print(f"  {str(x['lead'])[:34]:34} {x['stage']:13} docs {x['docs_on']} ({x['days_since_docs']}d)  ${x['weight']:,} ({x['weight_basis']})"
              + ("  FUNDED BY US" if x["funded_by_us"] else ""))
    lb = r["line_blank"]
    print(f"\n2. LINE BLANK: {lb['blank']}/{lb['last_7d_conversations']} conversations last 7d; yesterday {lb['yesterday_blank']}/{lb['yesterday_touches']} touches")
    for v, c in list(lb["by_voice_7d"].items())[:8]:
        print(f"  {v:10} {c['blank']}/{c['touches']} touches with no line")
    print(f"\n3. TEXTS WITHOUT THE ASK: {r['texts_without_ask_7d']}/{r['texts_7d']} last 7d")
    print("\n4. ONE LAYER SHORT:")
    for x in r["one_layer_short"][:12]:
        print(f"  {str(x['lead'])[:34]:34} missing {x['missing']:4} -> {x['fix']}")
    if a.json:
        json.dump(r, open(a.json, "w"), indent=1, default=str)


if __name__ == "__main__":
    main()
