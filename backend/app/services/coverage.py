"""WHAT / WHEN / WHY coverage: how much the brain can read on each open lead.

  WHAT  who he is      statements on file, or a checked fact claim
                       (revenue / balance / positions / lender)
  WHEN  when he moves  a promise clock (CHASE / CLOCK), a stated date ahead,
                       or a pickup-hour flag
  WHY   why now        a need he said (dated need, buyout, competing offer,
                       money talk), or a statement trigger: cash crunch
                       (negative days / NSF last month), fresh money (funded
                       in the last 45 days), a position at 50% within 30 days

12/22 replay: live leads where all three were known sent docs within 7 days
3.2% vs 0.6% for blind leads (talk in 3 days 37% vs 22%); one or two layers
alone barely helped. Target: blind under 25%, fully known 20%+.
"""
from __future__ import annotations

import datetime as dt
from collections import Counter

from app.services import flag_grades as fg
from app.services import lead_timeline as lt
from app.services import levers
from app.services import pick_flags as pf
from app.services import positions as pos

WHY_LEVERS = {"DATED_NEED", "BUYOUT", "COMPETING", "MONEY_TALK"}
WHEN_FLAGS = {"CHASE", "CLOCK", "SAID DATE", "AFTER"}
FACT_CLAIMS = {"REVENUE", "BALANCE", "POSITIONS", "LENDER"}


def read_lead(events: list[lt.Event], day: dt.date) -> dict:
    cut = dt.datetime.combine(day, dt.time.min)
    seen = lt.snapshot(events, cut)
    st = lt.lead_statements(seen, cut)
    what = bool(st) or any(e.kind == "claim" and (e.data.get("claim_type") or "").upper() in FACT_CLAIMS
                           for e in seen)
    codes = {fg.flag_code(f) for f in pf.flags_for(events, day)}
    when = bool(codes & WHEN_FLAGS)
    why = []
    if any(WHY_LEVERS & set(levers.levers_for(e.data)) for e in seen if e.kind == "touch"):
        why.append("said need")
    if st:
        f = pos.statement_features(st, day)
        if (f.get("negative_days_last") or 0) > 0 or (f.get("nsfs_last") or 0) > 0:
            why.append("cash crunch")
        if f.get("days_since_last_funding") is not None and f["days_since_last_funding"] <= 45:
            why.append("fresh money")
        if f.get("next_50_on") and f["next_50_on"] <= (day + dt.timedelta(days=30)).isoformat():
            why.append("position window")
    missing = [n for n, ok in (("WHAT", what), ("WHEN", when), ("WHY", bool(why))) if not ok]
    return {"what": what, "when": when, "why": bool(why), "why_from": why,
            "known": 3 - len(missing), "missing": missing}


def _fix(r: dict) -> str:
    """The cheapest way to light up the first missing layer."""
    m = r["missing"][0] if r["missing"] else None
    return {"WHAT": "get statements / Statement Math",
            "WHEN": "get a dated next step or promise",
            "WHY": "ask why he needs it now and write it in the note"}.get(m, "")


def pipeline_coverage(timelines: dict[str, list[lt.Event]], day: dt.date) -> dict:
    """Coverage over open leads (not closed, touched in 60 days, not red)."""
    cut = dt.datetime.combine(day, dt.time.min)
    rows = []
    for key, events in timelines.items():
        if not fg._is_open(lt.snapshot(events, cut), cut):
            continue
        r = read_lead(events, day)
        r["lead"] = next((e.data.get("lead_name") for e in events if e.data.get("lead_name")), key)
        r["key"] = key
        rows.append(r)
    n = len(rows) or 1
    buckets = Counter("+".join(x for x, ok in (("WHAT", r["what"]), ("WHEN", r["when"]), ("WHY", r["why"])) if ok)
                      or "BLIND" for r in rows)
    # one layer short: the cheapest wins for the brain
    near = sorted((r for r in rows if r["known"] == 2), key=lambda r: r["missing"])
    return {
        "day": day.isoformat(), "open_leads": len(rows),
        "blind": sum(r["known"] == 0 for r in rows),
        "fully_known": sum(r["known"] == 3 for r in rows),
        "blind_pct": round(sum(r["known"] == 0 for r in rows) / n, 3),
        "fully_known_pct": round(sum(r["known"] == 3 for r in rows) / n, 3),
        "what_pct": round(sum(r["what"] for r in rows) / n, 3),
        "when_pct": round(sum(r["when"] for r in rows) / n, 3),
        "why_pct": round(sum(r["why"] for r in rows) / n, 3),
        "why_from": dict(Counter(s for r in rows for s in r["why_from"])),
        "buckets": dict(buckets.most_common()),
        "one_short": [{"lead": r["lead"], "missing": r["missing"][0], "fix": _fix(r)} for r in near],
        "fully_known_leads": [r["lead"] for r in rows if r["known"] == 3],
        "line": (f"COVERAGE {day.isoformat()}: {len(rows)} open | blind {sum(r['known'] == 0 for r in rows)} "
                 f"({sum(r['known'] == 0 for r in rows) / n:.0%}) | fully known {sum(r['known'] == 3 for r in rows)} "
                 f"({sum(r['known'] == 3 for r in rows) / n:.0%}) | WHAT {sum(r['what'] for r in rows) / n:.0%} "
                 f"WHEN {sum(r['when'] for r in rows) / n:.0%} WHY {sum(r['why'] for r in rows) / n:.0%} "
                 f"| one layer short {len(near)} | target blind <25%, fully known 20%+"),
    }
