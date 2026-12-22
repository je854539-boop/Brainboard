"""Leak ledger: the money that slipped, or is slipping, after the phone work
was already done. Reader only; dollars are the same forecast weights as the
money view (offer on file > statements x0.3 > floor median), never offer sizes.

LIVE leaks (still fixable today):
  STUCK FILE       docs in 2+ days, no submission logged, file not moved
  COLD DOCS        docs in, no touch at all in 7+ days
  STALLED OFFER    offer on file 14+ days, no contract / funding
  MISSED WINDOW    a repeat-book window (our 50% / payoff, his other lender's
                   50% / payoff) passed in the last 30 days

CLOSED leaks (history, to learn from):
  LOST AFTER DOCS  LOST / took other money after we had docs
  DECLINED / SCREENED OUT  declined by a lender or killed by us after docs:
                   counted with the reason line, not priced (most never had a real size)
  DEFAULT / BK     funded by us, then defaulted or filed
"""
from __future__ import annotations

import datetime as dt
import re
import statistics
from collections import defaultdict

from app.services import docs_model
from app.services import lead_timeline as lt
from app.services import money_view as mv
from app.services import positions as pos

STUCK_DAYS = 2
COLD_DAYS = 7
STALL_DAYS = 14
LOOKBACK_DAYS = 120


def _weight(seen, day, median_fund):
    cut = dt.datetime.combine(day, dt.time.min)
    offers = [mv.parse_amount(e.data.get("evidence") or "") for e in seen
              if e.kind == "milestone" and e.data.get("stage") in ("OFFER", "APPROVED")]
    offers = [o for o in offers if o]
    if offers:
        return offers[-1], "offer on file"
    st = lt.lead_statements(seen, cut)
    rev = pos.statement_features(st, day).get("revenue_avg_3m") if st else None
    if rev:
        return rev * mv.LANDING[1], "statements x0.3"
    return median_fund, "floor median"


def leak_ledger(timelines, day: dt.date) -> dict:
    cut = dt.datetime.combine(day, dt.time.min)
    all_funded = [f for ev in timelines.values() for f in mv._funded(ev) if f["amount"]]
    median_fund = statistics.median([f["amount"] for f in all_funded]) if all_funded else 30000
    pts = [f["points"] for f in all_funded if f["points"]]
    points = statistics.median(pts) if pts else None
    bad_names = mv._bad_names(timelines)
    funded_names = {lt._norm_name(mv._name(ev, k)) for k, ev in timelines.items() if mv._funded(ev)}
    live = defaultdict(list)
    closed = defaultdict(list)

    for key, events in timelines.items():
        seen = lt.snapshot(events, cut)
        if not seen:
            continue
        name = mv._name(events, key)
        docs = docs_model._arrivals(seen)
        ms = [e for e in seen if e.kind == "milestone"]
        stages = {e.data.get("stage") for e in ms}
        closed_stage = next((e for e in reversed(ms) if e.data.get("stage") in lt.CLOSED_STAGES), None)
        colors = [e for e in seen if e.kind == "color"]
        red = bool(colors) and "red" in (colors[-1].data.get("new_color") or "").lower()
        funded = mv._funded(seen)

        # ---- closed leaks ----
        if closed_stage and docs and closed_stage.data.get("stage") in ("LOST", "DECLINED") \
                and closed_stage.at.date() >= docs[0] and (day - closed_stage.at.date()).days <= LOOKBACK_DAYS:
            w, basis = _weight([e for e in seen if e.at <= closed_stage.at], day, median_fund)
            kind = "DECLINED / SCREENED OUT" if closed_stage.data.get("stage") == "DECLINED" else "LOST AFTER DOCS"
            if any(lt._norm_name(x["lead"]) == lt._norm_name(name) for x in closed[kind]):
                continue
            closed[kind].append({"lead": name, "on": closed_stage.at.date().isoformat(), "dollars": round(w),
                                 "basis": basis, "docs_on": docs[0].isoformat(),
                                 "days_docs_to_close": (closed_stage.at.date() - docs[0]).days,
                                 "why": (closed_stage.data.get("evidence") or "")[:140]})
        if funded and (stages & mv.BAD_AFTER or lt._norm_name(name) in bad_names) and lt._norm_name(name) not in \
                {lt._norm_name(x["lead"]) for x in closed["DEFAULT / BK"]}:
            closed["DEFAULT / BK"].append({"lead": name, "dollars": round(sum(f["amount"] or 0 for f in funded)),
                                           "basis": "funded by us",
                                           "why": "BANKRUPTCY" if "BANKRUPTCY" in stages else "DEFAULT"})

        # ---- live leaks (open files only) ----
        if closed_stage or red or funded or not docs or lt._norm_name(name) in bad_names | funded_names:
            continue
        last_touch = max((e.at.date() for e in seen if e.kind == "touch"), default=None)
        moved = {"SUBMITTED", "OFFER", "APPROVED", "CONTRACT_SENT", "CONTRACT SENT", "SIGNED"} & stages
        w, basis = _weight(seen, day, median_fund)
        docs_age = (day - docs[-1]).days
        if docs_age > LOOKBACK_DAYS:
            continue
        base = {"lead": name, "dollars": round(w), "basis": basis, "docs_on": docs[-1].isoformat(),
                "days_since_docs": docs_age,
                "days_since_touch": (day - last_touch).days if last_touch else None}
        if not moved and docs_age >= STUCK_DAYS:
            live["STUCK FILE"].append({**base, "fix": "build and submit the file, or log why it can't go"})
        if last_touch is None or (day - last_touch).days >= COLD_DAYS:
            live["COLD DOCS"].append({**base, "fix": "a touch today; docs-in files that went quiet a week rarely move"})
        offer_ms = [e for e in ms if e.data.get("stage") in ("OFFER", "APPROVED")]
        if offer_ms and not ({"CONTRACT_SENT", "CONTRACT SENT", "SIGNED"} & stages):
            age = (day - offer_ms[-1].at.date()).days
            if age >= STALL_DAYS:
                live["STALLED OFFER"].append({**base, "offer_age_days": age,
                                              "offer_line": (offer_ms[-1].data.get("evidence") or "")[:120],
                                              "fix": "find the one snag (fee, term, second owner, a better offer) and get a dated answer"})

    rb = mv.repeat_book(timelines, day)
    for w in rb["missed_30d"]:
        live["MISSED WINDOW"].append({"lead": w["lead"], "dollars": round(w["position_size"] or 0),
                                      "basis": f"{w['lender']} {w['window']} position", "on": w["on"],
                                      "days_ago": -w["days_from_today"],
                                      "fix": "trusted-voice check-in: room may have opened"})

    def tot(d):
        return {k: {"files": len(v), "dollars": sum(x["dollars"] for x in v)} for k, v in d.items()}
    for d in (live, closed):
        for v in d.values():
            v.sort(key=lambda x: -x["dollars"])
    live_t, closed_t = tot(live), tot(closed)
    # a file can sit in two live buckets (stuck AND cold): count each file once in the total
    uniq = {}
    for v in live.values():
        for x in v:
            uniq[x["lead"]] = max(uniq.get(x["lead"], 0), x["dollars"])
    live_total = sum(uniq.values())
    filler = {x["lead"] for v in live.values() for x in v if x["basis"] == "floor median"}
    live_known = sum(d for k, d in uniq.items() if k not in filler)
    # headline loss = money we had and lost; declines / screen-outs are counted, not priced
    closed_total = sum(v["dollars"] for k, v in closed_t.items() if k != "DECLINED / SCREENED OUT")
    comm = (lambda d: round(d * points / 100)) if points else (lambda d: None)
    return {
        "day": day.isoformat(), "median_points": points,
        "live": dict(live), "closed": dict(closed), "live_totals": live_t, "closed_totals": closed_t,
        "live_dollars": live_total, "live_dollars_known_size": live_known,
        "live_files_placeholder_size": len(filler), "live_commission": comm(live_total),
        "closed_dollars_120d": closed_total, "closed_commission_120d": comm(closed_total),
        "line": (f"LEAK LEDGER {day.isoformat()}: live ${live_total:,.0f} across {len(uniq)} files "
                 f"(${live_known:,.0f} with a real size; {len(filler)} files at the ${median_fund:,.0f} floor median) | "
                 + ", ".join(f"{k.lower()} {v['files']}" for k, v in live_t.items())
                 + f" | lost last 120d ${closed_total:,.0f} ("
                 + ", ".join(f"{k.lower()} {v['files']}" + ("" if k == "DECLINED / SCREENED OUT" else f"/${v['dollars']:,.0f}")
                             for k, v in closed_t.items()) + ")"),
    }
