"""Money views for the sweeps: pipeline in dollars, repeat book, leak ledger. Read only.

  python scripts/money_view.py TOUCH.json DEALS.json STATEMENTS.json CLAIMS.json \
      [--color COLOR.json] [--date yyyy-mm-dd] [--json out.json]
"""
import argparse
import datetime as dt
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from app.services import floor_ledger as fl  # noqa: E402
from app.services import lead_timeline as lt  # noqa: E402
from app.services import money_view as mv  # noqa: E402
from app.services import leak_ledger as ll  # noqa: E402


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
    tl = lt.build_timelines(led)
    day = dt.date.fromisoformat(a.date)
    p = mv.pipeline_dollars(tl, day)
    b = mv.repeat_book(tl, day)
    leak = ll.leak_ledger(tl, day)
    print(p["line"]); print(b["line"]); print(b["outside_line"]); print(leak["line"])
    print("\n30-day funding rate by stage (our history):")
    for s, r in p["stage_rates_30d"].items():
        print(f"  {s:14} {r['p30']:.1%}  ({r['funded']}/{r['reached']})")
    print("by stage:", {s: (v["leads"], f"${v['expected']:,.0f}") for s, v in p["by_stage"].items()})
    print("median points on our fundings:", p["median_points"], "| expected commission 30d:", p["expected_commission_30d"])
    print("\nTOP 15 by expected $ (* = stage 30+ days old, half weight):")
    for r in p["top"][:15]:
        print(f"  {str(r['lead'])[:32]:32} {r['stage']+('*' if r['stale'] else ''):14} p30 {r['p30']:.0%}  weight ${r['weight']:>9,} ({r['basis']})  exp ${r['expected']:>7,}")
    print("\nREPEAT BOOK windows (-30..+60d):")
    for w in b["windows"]:
        print(f"  {w['on']} ({w['days_from_today']:+4}d) {str(w['lead'])[:30]:30} {str(w['lender'])[:22]:22} {w['window']:10} position ${w['position_size'] or 0:,.0f}")
    print("funded total:", f"${b['funded_total']:,}", "| per merchant:", [(m['lead'][:20], m['total_funded']) for m in b['merchants']])
    print("repeat merchants:", b["repeat_merchants"]); print("defaults/BK:", b["defaults_or_bk"])
    print("funded 45+ days ago, no new funding:", b["quiet_funded"][:12])
    print(f"\nLEAK LEDGER (commission at median {leak['median_points']} pts: live ${leak['live_commission'] or 0:,}, lost 120d ${leak['closed_commission_120d'] or 0:,})")
    for part in ("live", "closed"):
        for k, v in leak[part].items():
            print(f"  [{part}] {k}: {len(v)} files ${sum(x['dollars'] for x in v):,}")
            for x in v[:8]:
                extra = x.get("fix") or x.get("why") or ""
                print(f"      {str(x['lead'])[:30]:30} ${x['dollars']:>9,} ({x['basis']})  {extra[:90]}")
    if a.json:
        json.dump({"pipeline": p, "repeat_book": b, "leak_ledger": leak}, open(a.json, "w"), indent=1, default=str)


if __name__ == "__main__":
    main()
