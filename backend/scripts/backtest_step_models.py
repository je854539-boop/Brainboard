"""Offline back-test of the Brain's step models (services/step_brain.py)
on an export of the floor ledger tabs -- no database, no Google creds.

Each input is the JSON the Sheets API values.get returns ({"range": ...,
"values": [[...], ...]}), rows starting at Sheet row 2:

  python scripts/backtest_step_models.py \
      --touch-a-i touch_A2_I.json --touch-j-o touch_J2_O.json \
      --deals deal_history_A1_H.json [--colors color_log_A2_K.json] \
      [--as-of 2026-12-21] [--top 15]

--touch-j-o is optional (the A-I block carries everything the models use
except Promise Due). --deals may include the header row; it is skipped.
Prints each step's size, base rate, time-ordered hold-out AUC and Brier vs
the base-rate Brier, then the top-ranked open leads for tomorrow.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
from types import SimpleNamespace

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.services import floor_ledger, step_brain  # noqa: E402


def _values(path: str | None) -> list[list]:
    if not path:
        return []
    with open(path) as fh:
        text = fh.read()
    return json.loads(text).get("values", [])


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--touch-a-i", required=True)
    ap.add_argument("--touch-j-o")
    ap.add_argument("--deals", required=True)
    ap.add_argument("--colors")
    ap.add_argument("--as-of", default=dt.date.today().isoformat())
    ap.add_argument("--top", type=int, default=15)
    args = ap.parse_args()

    a_i = _values(args.touch_a_i)
    j_o = _values(args.touch_j_o)
    rows = [list(r) + [""] * (9 - len(r)) + (j_o[i] if i < len(j_o) else []) for i, r in enumerate(a_i)]
    touches = floor_ledger.parse_rows(rows, floor_ledger.parse_touch_row)
    deal_rows = _values(args.deals)
    if deal_rows and str(deal_rows[0][0]).strip().lower().startswith("date"):
        deal_rows = deal_rows[1:]
    milestones = floor_ledger.parse_rows(deal_rows, floor_ledger.parse_milestone_row)
    colors = floor_ledger.parse_rows(_values(args.colors), floor_ledger.parse_color_row)

    as_of = dt.date.fromisoformat(args.as_of)
    settings = SimpleNamespace(
        step_pickup_min_examples=300, step_conversation_min_examples=200, step_docs_min_examples=60,
        step_live_min_holdout_auc=0.58, step_docs_window_days=7,
    )
    built = step_brain.build_examples(touches, milestones, colors, as_of, settings.step_docs_window_days)
    deduped = len(step_brain.dedupe_touches([t for t in touches if t.get("occurred_on")]))
    print(f"touch rows parsed: {len(touches)}  after de-dupe: {deduped}  leads: {len(built['states'])}")
    print(f"deal milestones: {len(milestones)}  color moves: {len(colors)}  as of {as_of}\n")

    models = step_brain.fit_all(built, settings)
    for step, m in models.items():
        h = m.holdout
        auc = f"{h['auc']:.3f}" if h.get("auc") is not None else "n/a"
        if h.get("auc_timed_only") is not None:
            auc += f" (timed-only {h['auc_timed_only']:.3f}, n={h['n_test_timed']})"
        brier = f"{h['brier']:.4f} vs base {h['brier_base_rate']:.4f}" if "brier" in h else "n/a"
        print(f"[{step:12}] n={m.n:5d} pos={m.positives:5d} base={m.base_rate:.3f} "
              f"holdout(train {h.get('n_train')}, test {h.get('n_test')} from {h.get('cutoff')}) "
              f"AUC={auc} Brier={brier} -> {m.mode}")
        if m.model is not None:
            coefs = sorted(zip(m.model.coef_[0], m.vectorizer.feature_names_), key=lambda c: -abs(c[0]))[:8]
            print("    strongest: " + "; ".join(f"{n} {c:+.2f}" for c, n in coefs))

    scores = step_brain.score_leads(built, models, milestones, as_of, window_days=settings.step_docs_window_days,
                                     color_moves=colors)
    by_lead: dict[str, dict] = {}
    for s in scores:
        key = s["calendar_event_id"] or s["lead_name"]  # names repeat across calendar events
        by_lead.setdefault(key, {"name": s["lead_name"], "line": s["best_line"], "hour": s["best_hour"]})[s["step"]] = s
    ranked = sorted(by_lead.items(), key=lambda kv: -(kv[1]["pickup"]["probability"] * kv[1]["conversation"]["probability"]))
    print(f"\nopen leads scored: {len(by_lead)}; top {args.top} for the next business day:")
    for _key, d in ranked[: args.top]:
        name = d["name"]
        docs = f" docs={d['docs']['probability']:.2f}" if "docs" in d else ""
        print(f"  {name[:42]:42} pickup={d['pickup']['probability']:.2f} conv={d['conversation']['probability']:.2f}"
              f"{docs}  best: {d['line']} @ {d['hour']}  ({'; '.join(d['pickup']['reasons'])})")
    at_risk = sorted((d for d in by_lead.values() if "docs" in d), key=lambda d: d["docs"]["probability"])
    if at_risk:
        print("\nopen doc promises, lowest chance first:")
        for d in at_risk[: args.top]:
            s = d["docs"]
            print(f"  {s['lead_name'][:42]:42} p_docs={s['probability']:.2f}  ({'; '.join(s['reasons'])})")


if __name__ == "__main__":
    main()
