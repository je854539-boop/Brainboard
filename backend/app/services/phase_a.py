"""Phase A: shrink the brain's blind spot before launch.

Every morning, a short list of what blinds it, worst dollars first:
  1. DOCS IN, NO STATEMENT MATH  docs arrived but no Statement Math rows, so
                                 no tier, no money state, no positions
  2. NO LINE LOGGED              yesterday's (and last 7 days') touches with
                                 the line blank / Unknown, by voice
  3. TEXT WITHOUT THE ASK        texts that don't say what was asked
  4. ONE LAYER SHORT             open leads missing one of WHAT / WHEN / WHY

and the scoreboard against the Phase A targets (12/22 baseline):
  blind leads < 25% (53%), fully known >= 20% (5%), docs-in files without
  Statement Math = 0, line blank on conversations < 20% (67%).
"""
from __future__ import annotations

import datetime as dt
import statistics
from collections import Counter, defaultdict

from app.services import coverage
from app.services import docs_model
from app.services import lead_timeline as lt
from app.services import levers
from app.services import money_view as mv

TARGETS = {"blind_pct": 0.25, "fully_known_pct": 0.20, "docs_without_statement_math": 0, "line_blank_pct": 0.20}
BASELINE = {"day": "2026-12-22", "blind_pct": 0.53, "fully_known_pct": 0.05, "line_blank_pct": 0.67}
DOCS_LOOKBACK = 90
ASK_LEVERS = {"APP_PHONE", "SMALL_ASK", "MTD_ASK", "DATED_NEED"}


def _line_blank(t: dict) -> bool:
    return (t.get("line") or "").strip().lower() in ("", "unknown", "?", "none")


def phase_a(timelines, day: dt.date) -> dict:
    cut = dt.datetime.combine(day, dt.time.min)
    all_funded = [f for ev in timelines.values() for f in mv._funded(ev) if f["amount"]]
    median_fund = statistics.median([f["amount"] for f in all_funded]) if all_funded else 30000
    funded_names = {lt._norm_name(mv._name(ev, k)) for k, ev in timelines.items() if mv._funded(ev)}

    # 1. docs in, no statement math
    no_sm = []
    for key, events in timelines.items():
        seen = lt.snapshot(events, cut)
        docs = docs_model._arrivals(seen)
        if not docs or (day - docs[-1]).days > DOCS_LOOKBACK:
            continue
        if any(e.kind == "milestone" and e.data.get("stage") in ("DECLINED", "DEAD", "PRIOR_FUNDING") for e in seen):
            continue
        colors = [e for e in seen if e.kind == "color"]
        if colors and "red" in (colors[-1].data.get("new_color") or "").lower():
            continue
        if lt.lead_statements(seen, cut):
            continue
        name = mv._name(events, key)
        offers = [mv.parse_amount(e.data.get("evidence") or "") for e in seen
                  if e.kind == "milestone" and e.data.get("stage") in ("OFFER", "APPROVED")]
        offers = [o for o in offers if o]
        stage = max((s for _, s in mv._stage_events(seen)), key=mv.LADDER.index, default="DOCS_IN")
        no_sm.append({"lead": name, "calendar_event_id": "" if key.startswith("name:") else key,
                      "docs_on": docs[-1].isoformat(), "days_since_docs": (day - docs[-1]).days,
                      "stage": stage, "funded_by_us": lt._norm_name(name) in funded_names,
                      "weight": round(offers[-1]) if offers else round(median_fund),
                      "weight_basis": "offer on file" if offers else "floor median"})
    stage_rank = {s: i for i, s in enumerate(mv.LADDER)}
    no_sm.sort(key=lambda r: (-stage_rank.get(r["stage"], 0), -r["weight"], r["days_since_docs"]))
    seen_names, dedup = set(), []
    for r in no_sm:                       # one row per merchant (two keys for one lead happen)
        n = lt._norm_name(r["lead"])
        if n not in seen_names:
            seen_names.add(n)
            dedup.append(r)
    no_sm = dedup

    # 2-3. logging gaps on touches
    touches = [e for ev in timelines.values() for e in ev if e.kind == "touch"]
    week = [e for e in touches if 1 <= (day - e.at.date()).days <= 7]
    yday = [e for e in touches if (day - e.at.date()).days == 1] or \
           [e for e in touches if e.at.date() == max((x.at.date() for x in week), default=day)]
    convo = [e for e in week if e.data.get("result") in lt.CONVERSATION]
    by_voice = defaultdict(lambda: [0, 0])
    for e in week:
        v = (str(e.data.get("voice") or "?").split() or ["?"])[0]
        by_voice[v][1] += 1
        by_voice[v][0] += _line_blank(e.data)
    texts = [e for e in week if "TEXT" in levers.levers_for(e.data)]
    no_ask = [e for e in texts if not (ASK_LEVERS & set(levers.levers_for(e.data)))]

    # 4. coverage
    cov = coverage.pipeline_coverage(timelines, day)
    line_blank_pct = round(sum(_line_blank(e.data) for e in convo) / len(convo), 3) if convo else None
    score = {
        "blind_pct": cov["blind_pct"], "fully_known_pct": cov["fully_known_pct"],
        "docs_without_statement_math": len(no_sm), "line_blank_pct": line_blank_pct,
    }
    hit = {k: (v is not None and (v <= TARGETS[k] if k != "fully_known_pct" else v >= TARGETS[k]))
           for k, v in score.items()}
    return {
        "day": day.isoformat(),
        "scoreboard": score, "targets": TARGETS, "baseline": BASELINE, "on_target": hit,
        "docs_without_statement_math": no_sm,
        "line_blank": {"last_7d_conversations": len(convo), "blank": sum(_line_blank(e.data) for e in convo),
                       "by_voice_7d": {v: {"blank": b, "touches": n} for v, (b, n) in
                                       sorted(by_voice.items(), key=lambda x: -x[1][0])},
                       "yesterday_blank": sum(_line_blank(e.data) for e in yday), "yesterday_touches": len(yday)},
        "texts_7d": len(texts), "texts_without_ask_7d": len(no_ask),
        "one_layer_short": cov["one_short"][:20],
        "line": (f"PHASE A {day.isoformat()}: blind {cov['blind_pct']:.0%} (target <25%) | fully known "
                 f"{cov['fully_known_pct']:.0%} (20%+) | docs-in w/o Statement Math {len(no_sm)} (0) | "
                 f"line blank on conversations {line_blank_pct:.0%} (<20%) | texts without the ask "
                 f"{len(no_ask)}/{len(texts)} last 7d" if line_blank_pct is not None else
                 f"PHASE A {day.isoformat()}: blind {cov['blind_pct']:.0%} | fully known {cov['fully_known_pct']:.0%} | "
                 f"docs-in w/o Statement Math {len(no_sm)} | no conversations logged in the last 7 days"),
    }
