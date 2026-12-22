"""Brain Picks without the server: run the docs model on a sheet export and
write the day's list to the 'Brain Picks' tab (the routine does the writing;
this script only reads files and prints rows).

  pick     score every live lead as of the start of --date, choose the list
           (top 20 + 4 random, prediction_log.choose_picks) and print the
           rows to append to 'Brain Picks' A:V. P:U stay blank (filled by
           resolve 14 days later); V is Flags (pick_flags: how to work the
           lead today -- labels only, they don't change the ranking).
  resolve  read the existing 'Brain Picks' rows (--picks) and, for every
           unresolved row whose pick date is 14+ days inside the ledger,
           print the P:U cells to fill (worked within a day? docs in 7 / 14?).

Inputs are the tab exports as the Sheets connector saves them ({"values":
[...]} or a bare list), header row included or not:

  python scripts/brain_picks_sheet.py pick --date 2026-12-22 \
      --touch tl.json --color cl.json --deal dh.json --lender lr.json \
      --claims svr.json --statements sm.json --out picks.json

Never contacts anyone; it only ranks and grades.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.services import docs_model as dm  # noqa: E402
from app.services import floor_ledger as fl  # noqa: E402
from app.services import lead_timeline as lt  # noqa: E402
from app.services import pick_flags as pf
from app.services import lever_tests as lv  # noqa: E402
from app.services import revival  # noqa: E402
from app.services import prediction_log as pl  # noqa: E402

HEADER = ["Pick Date", "Rank", "Arm", "Lead", "Event ID", "Color", "P 1d", "P 3d", "P 7d", "P 14d",
          "Propensity", "Reasons", "Model", "Mode", "Days Since Touch",
          "Worked 1d", "First Worked", "Docs On", "Docs 7d", "Docs 14d", "Resolved On", "Flags"]
OUTCOME_COL = "P"  # Worked 1d .. Resolved On = P:U


def _rows(path: str | None) -> list[list]:
    if not path:
        return []
    data = json.load(open(path))
    vals = data.get("values", []) if isinstance(data, dict) else data
    if vals and str(vals[0][0]).strip().lower() in ("date", "lead", "date seen (et)", "pick date"):
        vals = vals[1:]
    return vals


def load_ledger(a) -> dict:
    return {
        "touches": fl.parse_rows(_rows(a.touch), fl.parse_touch_row),
        "color_moves": fl.parse_rows(_rows(a.color), fl.parse_color_row),
        "milestones": fl.parse_rows(_rows(a.deal), fl.parse_milestone_row),
        "lender_responses": fl.parse_rows(_rows(a.lender), fl.parse_lender_row),
        "claims": fl.parse_rows(_rows(a.claims), fl.parse_claim_row),
        "statements": fl.parse_rows(_rows(a.statements), fl.parse_statement_row),
    }


def _mode_label(model, r) -> str:
    if r.get("ranker") == "model":
        return f"{model.mode} / model"
    if model.blend_level == "off":
        return f"{model.mode} / floor rule (brain off)"
    return f"{model.mode} / floor rule + brain {model.blend_level} (nudge {r.get('nudge', 0):+.2f})"


def _yn(v):
    return "" if v is None else ("Y" if v else "N")


def cmd_pick(a) -> dict:
    day = dt.date.fromisoformat(a.date)
    ledger = load_ledger(a)
    tl = lt.build_timelines(ledger)
    data_end = max(t["occurred_on"] for t in ledger["touches"] if t.get("occurred_on"))
    train_end = min(data_end, day - dt.timedelta(days=1))
    model, _snaps = dm.fit(tl, train_end)
    scored = dm.forecast(model, tl, dt.datetime.combine(day, dt.time.min))
    uniq, dropped = pl.clean_candidates(scored, day, a.max_idle)
    chosen = pl.choose_picks(uniq, day, a.n, a.explore_frac)
    on_list = [r for r in chosen if r["arm"] in ("PICK", "EXPLORE")]
    rows = [[day.isoformat(), r["rank"], r["arm"], r["lead"], r.get("calendar_event_id") or "",
             r.get("color") or "", r["p_1d"], r["p_3d"], r["p_7d"], r["p_14d"], r["propensity"],
             r.get("reason") or "; ".join(r.get("reasons") or []), model.version,
             _mode_label(model, r),
             r.get("days_since_last_touch", ""), "", "", "", "", "", "",
             pf.flags_text(tl.get(r.get("calendar_event_id") or "")
                           or tl.get("name:" + lt._norm_name(r.get("lead"))), day)] for r in on_list]
    # explore tests: append the lead's test arm(s) to its flags cell
    for row, r in zip(rows, on_list):
        key = r.get("calendar_event_id") or "name:" + lt._norm_name(r.get("lead"))
        tf = lv.tests_for_lead(tl.get(key) or [], key, day)
        if tf:
            row[21] = " | ".join(x for x in [row[21]] + tf if x)
    lever_tests = []
    for en in lv.enroll(tl, day):
        lead = next((e.data.get("lead_name") for e in tl[en["key"]] if e.data.get("lead_name")), en["key"])
        lever_tests.append({"lead": lead, "calendar_event_id": "" if en["key"].startswith("name:") else en["key"],
                            "test": en["test"], "arm": en["arm"], "new": en["new"], "flag": lv.flag_text(en)})
    m = model.metrics.get("oof_7d", {})
    # docs-in files worked by one rep only (not on the pick list: they already sent docs)
    single_voice = []
    for key, events in tl.items():
        for f in pf.flags_for(events, day):
            if f.startswith("SINGLE VOICE"):
                lead = next((e.data.get("lead_name") for e in events if e.data.get("lead_name")), key)
                single_voice.append({"lead": lead, "calendar_event_id": "" if key.startswith("name:") else key, "flag": f})
    # big tickets: $200K+ asked or taken before, open leads only, dated asks first
    big_tickets = []
    for key, events in tl.items():
        bt = pf.big_ticket(events, day)
        if not bt:
            continue
        seen = lt.snapshot(events, dt.datetime.combine(day, dt.time.min))
        if any(e.kind == "milestone" and e.data.get("stage") in lt.CLOSED_STAGES | {"DEFAULT_AFTER_FUNDING", "BANKRUPTCY"}
               for e in seen):
            continue
        colors = [e for e in seen if e.kind == "color"]
        if colors and "red" in (colors[-1].data.get("new_color") or "").lower():
            continue
        last = max((e.at.date() for e in seen if e.kind == "touch"), default=None)
        if last is None or (day - last).days > 120:
            continue
        lead = next((e.data.get("lead_name") for e in events if e.data.get("lead_name")), key)
        big_tickets.append({"lead": lead, "calendar_event_id": "" if key.startswith("name:") else key,
                            "last_touch": last.isoformat(), **bt})
    # open leads with no docs in who already carry a big position elsewhere
    no_docs_big = []
    for key, events in tl.items():
        nd = pf.no_docs_big_position(events, day)
        if not nd:
            continue
        seen = lt.snapshot(events, dt.datetime.combine(day, dt.time.min))
        colors = [e for e in seen if e.kind == "color"]
        if colors and "red" in (colors[-1].data.get("new_color") or "").lower():
            continue
        touches = [e for e in seen if e.kind == "touch"]
        last = max((e.at.date() for e in touches), default=None)
        if last is None or (day - last).days > 150:
            continue
        lead = next((e.data.get("lead_name") for e in events if e.data.get("lead_name")), key)
        no_docs_big.append({"lead": lead, "calendar_event_id": "" if key.startswith("name:") else key,
                            "last_touch": last.isoformat(), "days_idle": (day - last).days,
                            "conversations": sum(1 for e in touches if e.data.get("result") in lt.PICKUP), **nd})
    no_docs_big.sort(key=lambda r: (r["days_idle"] > 8, -(r["size"] or (r["weekly"] or 0) * 40)))
    big_tickets.sort(key=lambda b: (b["when"] or "9999", -max(b["ask"] or 0, b["took"] or 0, b["offered"] or 0,
                                                          (b["weekly_payment"] or 0) * 40)))
    return {
        "pick_date": day.isoformat(), "data_end": str(data_end), "leads_scored": len(uniq),
        "dropped_before_picking": dropped,
        "model": {"version": model.version, "mode": model.mode, "auc": m.get("auc"),
                  "brier_skill": m.get("brier_skill"), "docs_7d_examples": model.positives_7d,
                  "benchmark_auc": model.metrics.get("benchmark_color_plus_promise_auc"),
                  "ranker": model.metrics.get("ranker"),
                  "uncertainty": model.metrics.get("uncertainty"),
                  "promotion": model.metrics.get("promotion"),
                  "challenger_promotion": model.metrics.get("challenger_promotion"),
                  "blend": model.metrics.get("blend")},
        "rule_table": model.rule,
        "expected_docs_7d_if_all_worked": round(sum(r["p_7d"] for r in on_list), 2),
        "single_voice": single_voice,
        "lever_tests": lever_tests,
        "revival": revival.revival_list(tl, day),
        "big_tickets": big_tickets,
        "no_docs_big_position": no_docs_big,
        "header": HEADER, "rows": rows,
    }


def cmd_resolve(a) -> dict:
    ledger = load_ledger(a)
    tl = lt.build_timelines(ledger)
    data_end = max(t["occurred_on"] for t in ledger["touches"] if t.get("occurred_on"))
    data = json.load(open(a.picks))
    vals = data.get("values", []) if isinstance(data, dict) else data
    first_row = a.first_row
    if vals and str(vals[0][0]).strip().lower() == "pick date":
        vals, first_row = vals[1:], first_row + 1
    updates = []
    for i, row in enumerate(vals):
        if len(row) > 20 and row[20]:
            continue  # already resolved
        try:
            day = dt.date.fromisoformat(str(row[0])[:10])
        except ValueError:
            continue
        if day + dt.timedelta(days=pl.RESOLVE_AFTER_DAYS) > data_end:
            continue
        key = row[4] if len(row) > 4 and row[4] else "name:" + str(row[3]).strip().lower()
        o = pl.resolve_outcome(tl.get(key), day)
        updates.append({"range": f"'Brain Picks'!{OUTCOME_COL}{first_row + i}:U{first_row + i}",
                        "values": [[_yn(o["worked_1d"]), str(o["first_worked_on"] or ""),
                                    str(o["docs_on"] or ""), _yn(o["docs_7d"]), _yn(o["docs_14d"]),
                                    str(data_end)]]})
    return {"data_end": str(data_end), "resolved": len(updates), "updates": updates}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["pick", "resolve"])
    ap.add_argument("--date", default=dt.date.today().isoformat())
    for t in ("touch", "color", "deal", "lender", "claims", "statements", "picks"):
        ap.add_argument(f"--{t}")
    ap.add_argument("--first-row", type=int, default=1, help="sheet row of the first --picks row")
    ap.add_argument("--n", type=int, default=pl.DEFAULT_N)
    ap.add_argument("--max-idle", type=int, default=pl.MAX_IDLE_DAYS)
    ap.add_argument("--explore-frac", type=float, default=pl.DEFAULT_EXPLORE_FRAC)
    ap.add_argument("--out")
    a = ap.parse_args()
    out = cmd_pick(a) if a.mode == "pick" else cmd_resolve(a)
    text = json.dumps(out, indent=1, default=str)
    if a.out:
        open(a.out, "w").write(text)
    print(text if not a.out else json.dumps({k: v for k, v in out.items() if k not in ("rows", "updates")}, default=str))


if __name__ == "__main__":
    main()
