"""Grade every Brain Picks flag against what happened next.

Replays past days: for each day, every open lead gets the flags the brain
would have shown that morning (pick_flags.flags_for only sees events before
the day). Then we look forward and record what actually happened:

  talk_3d   a real conversation within 3 days
  docs_7d   docs arrived within 7 days        (leads without docs yet)
  adv_14d   moved past docs within 14 days    (submitted / offer / approved / funded)

Each flag is compared to unflagged leads in the SAME docs state on the same
days (a post-docs flag like TIER is compared to other docs-in leads, not to
cold leads), so the lift is not just "this lead was further along".

The verdict is a reader's grade, not a law: small counts are marked THIN and
a flag only earns KEEP when its 90% interval clears the matched base.
"""
from __future__ import annotations

import datetime as dt
import math
import re
from collections import defaultdict

from app.services import docs_model
from app.services import lead_timeline as lt
from app.services import pick_flags as pf

OPEN_LOOKBACK_DAYS = 60
ADVANCE_STAGES = {"SUBMITTED", "OFFER", "APPROVED", "CONTRACT_SENT", "SIGNED"} | set(lt.CLOSED_STAGES)
MIN_N = 15


def flag_code(flag: str) -> str:
    """'TIER B weekly ...' -> 'TIER B'; 'SAID DATE 01/05 ...' -> 'SAID DATE'."""
    head = flag.split(":")[0].split(" (")[0].strip()
    if head.startswith("TIER "):
        return head[:6]
    if head.startswith("ASK "):
        return "ASK x REAL"
    head = re.sub(r"\s*\d.*$", "", head)
    return head.strip() or flag[:12]


def _wilson(k: int, n: int, z: float = 1.645) -> tuple[float, float] | None:
    if not n:
        return None
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return max(0.0, c - h), min(1.0, c + h)


LIVE_DAYS = 21


def _is_open(seen: list[lt.Event], cut: dt.datetime, live_only: bool = False) -> bool:
    """open = not closed and touched in 60 days; live = a real conversation in 21."""
    if not seen:
        return False
    if any(e.kind == "milestone" and e.data.get("stage") in lt.CLOSED_STAGES for e in seen):
        return False
    colors = [e for e in seen if e.kind == "color"]
    if colors and "red" in (colors[-1].data.get("new_color") or "").lower():
        return False   # red is dead
    if live_only:
        return any(e.kind == "touch" and e.data.get("result") in lt.CONVERSATION
                   and (cut - e.at).days <= LIVE_DAYS for e in seen)
    return (cut - max(e.at for e in seen)).days <= OPEN_LOOKBACK_DAYS


def _outcome(events: list[lt.Event], day: dt.date, had_docs: bool) -> dict:
    talks = [e.at.date() for e in events if e.kind == "touch" and e.data.get("result") in lt.CALLS
             and day <= e.at.date() <= day + dt.timedelta(days=3)]
    docs = [a for a in docs_model._arrivals(events) if day <= a <= day + dt.timedelta(days=7)]
    adv = [e for e in events if e.kind == "milestone" and e.data.get("stage") in ADVANCE_STAGES
           and day <= e.at.date() <= day + dt.timedelta(days=14)]
    return {"talk_3d": bool(talks), "docs_7d": None if had_docs else bool(docs), "adv_14d": bool(adv)}


def replay(timelines: dict[str, list[lt.Event]], start: dt.date, end: dt.date,
           step_days: int = 7, live_only: bool = False) -> list[dict]:
    """One row per (day, open lead): flags shown that morning + what happened."""
    rows = []
    day = start
    while day <= end:
        cut = dt.datetime.combine(day, dt.time.min)
        for key, events in timelines.items():
            seen = lt.snapshot(events, cut)
            if not _is_open(seen, cut, live_only):
                continue
            had_docs = bool(docs_model._arrivals(seen)) or bool(lt.lead_statements(seen, cut))
            codes = sorted({flag_code(f) for f in pf.flags_for(events, day)})
            rows.append({"day": day, "key": key, "had_docs": had_docs, "flags": codes,
                         **_outcome(events, day, had_docs)})
        day += dt.timedelta(days=step_days)
    return rows


def grade(rows: list[dict]) -> list[dict]:
    """Per flag: n, rates on each outcome, matched base, lift, verdict."""
    base = defaultdict(lambda: defaultdict(lambda: [0, 0]))   # had_docs -> metric -> [k, n]
    for r in rows:
        if r["flags"]:
            continue
        for m in ("talk_3d", "docs_7d", "adv_14d"):
            if r[m] is not None:
                base[r["had_docs"]][m][0] += r[m]
                base[r["had_docs"]][m][1] += 1
    by_flag = defaultdict(list)
    for r in rows:
        for c in r["flags"]:
            by_flag[c].append(r)

    out = []
    for code, rs in by_flag.items():
        g = {"flag": code, "n": len(rs), "leads": len({r["key"] for r in rs}),
             "docs_in_share": round(sum(r["had_docs"] for r in rs) / len(rs), 2)}
        main = "adv_14d" if g["docs_in_share"] >= 0.5 else "docs_7d"
        for m in ("talk_3d", "docs_7d", "adv_14d"):
            vals = [r for r in rs if r[m] is not None]
            k = sum(r[m] for r in vals)
            n = len(vals)
            # matched base: same docs-state mix as the flagged rows
            bk = bn = 0.0
            for r in vals:
                b = base[r["had_docs"]][m]
                if b[1]:
                    bk += b[0] / b[1]
                    bn += 1
            brate = bk / bn if bn else None
            rate = k / n if n else None
            ci = _wilson(k, n)
            g[m] = {"k": k, "n": n, "rate": round(rate, 3) if rate is not None else None,
                    "base": round(brate, 3) if brate is not None else None,
                    "lift": round(rate / brate, 2) if rate is not None and brate else None,
                    "ci90": [round(ci[0], 3), round(ci[1], 3)] if ci else None}
        mm = g[main]
        g["main"] = main
        if mm["n"] < MIN_N:
            g["verdict"] = "THIN"
        elif mm["ci90"] and mm["base"] is not None and mm["ci90"][0] > mm["base"]:
            g["verdict"] = "KEEP - beats base"
        elif mm["ci90"] and mm["base"] is not None and mm["ci90"][1] < mm["base"]:
            g["verdict"] = "WARNING - below base (a risk flag, or drop if meant as upside)"
        else:
            g["verdict"] = "NO EDGE yet"
        out.append(g)
    out.sort(key=lambda g: -g["n"])
    return out


def base_rates(rows: list[dict]) -> dict:
    res = {}
    for had in (False, True):
        rs = [r for r in rows if not r["flags"] and r["had_docs"] == had]
        res["docs_in" if had else "no_docs"] = {
            "n": len(rs),
            **{m: round(sum(r[m] for r in rs if r[m] is not None) / max(1, sum(r[m] is not None for r in rs)), 3)
               for m in ("talk_3d", "docs_7d", "adv_14d")}}
    return res
