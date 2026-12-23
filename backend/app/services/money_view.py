"""Money views: the pipeline in dollars, and the repeat book.

Reader only. Nothing here sizes an offer or approves a file: dollar weights
are FORECAST weights built from what lenders actually did on this floor
(offers logged, fundings logged, and the ~0.2-0.4x of a month's real
deposits that statement fundings land at). They tell the brain where the
money in the pipeline sits, not what to pitch.

1. pipeline_dollars: every open lead -> stage reached, P(funded within 30
   days | stage) measured on our own history, a dollar weight (offer on file
   > statements x 0.3 > floor median), expected funded dollars, and a Monte
   Carlo 30-day range vs the monthly goal.
2. repeat_book: every merchant we funded (minus defaults / bankruptcies) ->
   our deal's 50% and payoff dates, his other lenders' 50% / payoff windows
   from his statements, and the dollars of position paying down in the next
   30 / 60 days. That's the 2nd-5th position business on a calendar.
"""
from __future__ import annotations

import datetime as dt
import math
import random
import re
import statistics
from collections import defaultdict

from app.services import docs_model
from app.services import lead_timeline as lt
from app.services import positions as pos

LADDER = ["OPEN", "DOCS_OWED", "DOCS_IN", "SUBMITTED", "OFFER", "CONTRACT_SENT", "SIGNED"]
STAGE_MAP = {"DOCS_OWED": "DOCS_OWED", "DRIP": "OPEN", "DOCS_IN": "DOCS_IN", "APP_IN": "DOCS_IN",
             "POSITIONS_VERIFIED": "DOCS_IN", "SUBMITTED": "SUBMITTED", "OFFER": "OFFER", "APPROVED": "OFFER",
             "CONTRACT_REQUESTED": "OFFER", "CONTRACT_SENT": "CONTRACT_SENT", "CONTRACT SENT": "CONTRACT_SENT",
             "SIGNED": "SIGNED", "MISHAP": "CONTRACT_SENT"}
BAD_AFTER = {"DEFAULT_AFTER_FUNDING", "BANKRUPTCY"}
LANDING = (0.2, 0.3, 0.4)          # funding as a share of a month's real deposits (statement study 12/22)
GOAL = (1_000_000, 2_000_000)

_AMT = re.compile(r"\$?\s?(\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)\s*([kK]|mil|m\b)?")
_PTS = re.compile(r"(\d+(?:\.\d+)?)\s*(?:pts|points)\b", re.I)
_TERM = re.compile(r"(\d+(?:\.\d+)?)\s*(days?|weeks?|wks?|months?|mos?)\b", re.I)
_FDATE = re.compile(r"fund(?:ed|ing)[^0-9]{0,40}?(\d{1,2})/(\d{1,2})/(\d{2,4})", re.I)


_ANCHOR = re.compile(r"funded|offer(?:ed)?|approv(?:ed|al)|qualified|got him|\$", re.I)
_NOT_DEAL = re.compile(r"\s*(?:payback|weekly|daily|a week|a day|/wk|/day|in the acc|worth|owes|monthly|revenue|deposits|times|x\b|positions?)", re.I)


def _first_amount(tail: str, text: str, hint_k: bool) -> float | None:
    for x in _AMT.finditer(tail):
        num, suf, after = x.group(1), x.group(2), tail[x.end():x.end() + 14]
        if after.startswith(("/", "-")) or tail[max(0, x.start() - 1):x.start()] == "/" or _NOT_DEAL.match(after):
            continue          # dates (7/31/26) and paybacks / payments / balances
        v = float(num.replace(",", ""))
        if suf and suf.lower() == "k":
            v *= 1000
        elif suf and suf.lower() in ("m", "mil"):
            v *= 1_000_000
        elif v < 1000 and hint_k and re.search(r"funded\s+(?:for\s+)?" + re.escape(num) + r"\b(?!/)", text, re.I):
            v *= 1000
        if 3000 <= v <= 5_000_000:
            return v
    return None


def parse_amount(text: str, hint_k: bool = False) -> float | None:
    """The deal figure in a note: the first amount after 'funded' / 'offer' /
    'approved' (else the first amount anywhere), skipping dates, paybacks,
    payments, balances and home values. '65K' -> 65000, 'funded for 50' -> 50000."""
    text = text or ""
    m = re.search(r"funded|offer(?:ed)?|approv(?:ed|al)|qualified", text, re.I)
    if m:
        v = _first_amount(text[m.start():], text, hint_k)
        if v:
            return v
    return _first_amount(text, text, hint_k)


def _parse_amount_largest(text: str, hint_k: bool = False) -> float | None:
    best = None
    for num, suf in _AMT.findall(text or ""):
        v = float(num.replace(",", ""))
        if suf and suf.lower() == "k":
            v *= 1000
        elif suf and suf.lower() in ("m", "mil"):
            v *= 1_000_000
        elif v < 1000 and hint_k and re.search(r"funded\s+(?:for\s+)?" + re.escape(num) + r"\b", text, re.I):
            v *= 1000
        if 3000 <= v <= 5_000_000 and (best is None or v > best):
            best = v
    return best


def _term_weeks(text: str) -> float | None:
    m = _TERM.search(text or "")
    if not m:
        return None
    n, unit = float(m.group(1)), m.group(2).lower()
    if (unit.startswith("w") and n < 6) or (unit.startswith("d") and n < 30):
        return None           # "2 weeks before", "in 3 days": not a term
    if unit.startswith("d"):
        return n / 5 if n <= 200 else n / 7     # MCA terms in days are business days
    if unit.startswith("w"):
        return n
    return n * 52 / 12


def _voided(events):
    """OFFER_VOID (Deal History): an "offer" that was only a number on the phone,
    not a lender approval (Gaval 12/23). Every OFFER / APPROVED on or before it
    stops counting."""
    v = [e.at.date() for e in events if e.kind == "milestone" and e.data.get("stage") == "OFFER_VOID"]
    return max(v) if v else None


def _live_offer(e, void) -> bool:
    return (e.kind == "milestone" and e.data.get("stage") in ("OFFER", "APPROVED")
            and not (void and e.at.date() <= void))


def _stage_events(events):
    out = []
    void = _voided(events)
    for e in events:
        if e.kind == "milestone" and e.data.get("stage") in ("OFFER", "APPROVED") and not _live_offer(e, void):
            continue
        if e.kind == "milestone" and e.data.get("stage") in STAGE_MAP:
            out.append((e.at.date(), STAGE_MAP[e.data["stage"]]))
        if e.kind == "touch" and e.data.get("result") == "DOCS_PROMISED":
            out.append((e.at.date(), "DOCS_OWED"))
    out += [(d, "DOCS_IN") for d in docs_model._arrivals(events)]
    return sorted(out)


def _funded(events) -> list[dict]:
    """Our fundings on one lead, deduped (color-log Basil lines without an
    amount fold into a real FUNDED line within 45 days)."""
    rows = []
    for e in events:
        if e.kind != "milestone" or e.data.get("stage") != "FUNDED":
            continue
        ev = e.data.get("evidence") or ""
        on = e.at.date()
        m = _FDATE.search(ev)
        if m:
            y = int(m.group(3)) % 100 + 2000
            try:
                on = dt.date(y, int(m.group(1)), int(m.group(2)))
            except ValueError:
                pass
        ev_cut = re.split(r"\b(?:and\s+)?\d+\s*weeks?\s+before|\bbefore\b", ev, maxsplit=1, flags=re.I)[0]
        rows.append({"on": on, "amount": parse_amount(ev_cut, hint_k=True), "evidence": ev[:160],
                     "points": float(_PTS.search(ev).group(1)) if _PTS.search(ev) else None,
                     "term_weeks": _term_weeks(ev)})
    rows.sort(key=lambda r: r["on"])
    if any(r["amount"] for r in rows):
        rows = [r for r in rows if r["amount"]]   # amountless lines are re-logs (color moves, "Funded;")
    keep = []
    for r in rows:
        dup = next((k for k in keep if abs((k["on"] - r["on"]).days) <= 45
                    and (r["amount"] is None or k["amount"] is None or abs(k["amount"] - r["amount"]) < 1)), None)
        if dup:
            for f in ("amount", "points", "term_weeks"):
                dup[f] = dup[f] or r[f]
            continue
        keep.append(r)
    return keep


def _name(events, key):
    return next((e.data.get("lead_name") for e in events if e.data.get("lead_name")), key)


def _bad_after(events):
    return any(e.kind == "milestone" and e.data.get("stage") in BAD_AFTER for e in events)


def stage_rates(timelines, data_end: dt.date, horizon: int = 30) -> dict:
    """P(funded within `horizon` days of first reaching each stage), on leads
    that reached it at least `horizon` days before the data ends."""
    k = defaultdict(int)
    n = defaultdict(int)
    for events in timelines.values():
        funded = [f["on"] for f in _funded(events)]
        first = {}
        for d, s in _stage_events(events):
            first.setdefault(s, d)
        for s, d in first.items():
            if d + dt.timedelta(days=horizon) > data_end:
                continue
            n[s] += 1
            k[s] += any(d <= f <= d + dt.timedelta(days=horizon) for f in funded)
    rates = {}
    prev = 0.0
    for s in LADDER:
        if s == "OPEN":
            continue
        # light smoothing toward the stage below; never below the stage below
        r = (k[s] + 1 * max(prev, 0.005)) / (n[s] + 1) if n[s] else prev
        prev = max(prev, r)
        rates[s] = {"p30": round(prev, 4), "funded": k[s], "reached": n[s]}
    rates["OPEN"] = {"p30": 0.002, "funded": 0, "reached": 0}
    return rates


FLOW_LOOKBACK_DAYS = 90


def unseen_flow(timelines, day: dt.date, bad_names: set[str] | None = None) -> dict:
    """Our fundings in the last 90 days that the staged pipeline could NOT
    have seen 30 days before they funded: brand-new leads that funded fast,
    and repeat fundings on merchants we already funded. Grading the forecast
    (Brain Ledger backtest 12/22) showed these were most of the money, so the
    forecast adds their 30-day run rate as its own term."""
    bad_names = bad_names or set()
    amounts, n_all = [], 0
    for key, events in timelines.items():
        if lt._norm_name(_name(events, key)) in bad_names:
            continue
        funds = _funded(events)
        for i, f in enumerate(funds):
            if not (day - dt.timedelta(days=FLOW_LOOKBACK_DAYS) <= f["on"] < day) or not f["amount"]:
                continue
            n_all += 1
            seen_by = dt.datetime.combine(f["on"] - dt.timedelta(days=30), dt.time.min)
            staged_before = any(e.kind == "milestone" and e.at < seen_by
                                and STAGE_MAP.get(e.data.get("stage"), "OPEN") != "OPEN"
                                for e in events)
            repeat = i > 0
            if repeat or not staged_before:
                amounts.append(f["amount"])
    per = 30 / FLOW_LOOKBACK_DAYS
    return {"deals_per_30d": round(len(amounts) * per, 2), "dollars_per_30d": round(sum(amounts) * per),
            "amounts": amounts, "of_all_fundings": f"{len(amounts)}/{n_all}"}


def pipeline_dollars(timelines, day: dt.date, sims: int = 4000, seed: int = 7) -> dict:
    data_end = day - dt.timedelta(days=1)
    rates = stage_rates(timelines, data_end)
    all_funded = [f for ev in timelines.values() for f in _funded(ev) if f["amount"]]
    median_fund = statistics.median([f["amount"] for f in all_funded]) if all_funded else 30000
    pts = [f["points"] for f in all_funded if f["points"]]
    median_pts = statistics.median(pts) if pts else None
    cut = dt.datetime.combine(day, dt.time.min)
    bad_names = _bad_names(timelines)
    rows = []
    for key, events in timelines.items():
        seen = lt.snapshot(events, cut)
        if not seen or any(e.kind == "milestone" and e.data.get("stage") in lt.CLOSED_STAGES | BAD_AFTER
                           for e in seen):
            continue
        colors = [e for e in seen if e.kind == "color"]
        if colors and "red" in (colors[-1].data.get("new_color") or "").lower():
            continue
        if (day - max(e.at.date() for e in seen)).days > 60:
            continue
        if lt._norm_name(_name(events, key)) in bad_names:
            continue
        sev = _stage_events(seen)
        stage = max((s for _, s in sev), key=LADDER.index) if sev else "OPEN"
        stage_on = max((d for d, s in sev if s == stage), default=None)
        stage_age = (day - stage_on).days if stage_on else None
        void = _voided(seen)
        offers = [parse_amount(e.data.get("evidence") or "") for e in seen if _live_offer(e, void)]
        offers = [o for o in offers if o]
        st = lt.lead_statements(seen, cut)
        rev = pos.statement_features(st, day).get("revenue_avg_3m") if st else None
        if offers:
            size, lo, hi, basis = offers[-1], offers[-1] * 0.6, offers[-1], "offer on file"
        elif rev:
            size, lo, hi, basis = rev * LANDING[1], rev * LANDING[0], rev * LANDING[2], "statements x0.3"
        else:
            size, lo, hi, basis = median_fund, median_fund * 0.5, median_fund * 1.5, "floor median (no statements)"
        p = rates[stage]["p30"]
        stale = stage_age is not None and stage_age > 30 and stage != "OPEN"
        if stale:
            p *= 0.5          # a stage reached 30+ days ago and not moved: half weight
        rows.append({"lead": _name(events, key), "key": key, "stage": stage, "p30": round(p, 4),
                     "stage_age_days": stage_age, "stale": stale,
                     "weight": round(size), "weight_range": [round(lo), round(hi)], "basis": basis,
                     "expected": round(p * size)})
    rows.sort(key=lambda r: -r["expected"])
    flow = unseen_flow(timelines, day, bad_names)
    rng = random.Random(seed)
    totals = []
    for _ in range(sims):
        t = 0.0
        for r in rows:
            if rng.random() < r["p30"]:
                t += rng.uniform(*r["weight_range"]) if r["weight_range"][1] > r["weight_range"][0] else r["weight"]
        if flow["amounts"]:                  # deals the pipeline can't see yet (fast new deals, repeats)
            k, acc, lim = 0, rng.random(), math.exp(-flow["deals_per_30d"])
            while acc > lim:
                k += 1
                acc *= rng.random()
            t += sum(rng.choice(flow["amounts"]) for _ in range(k))
        totals.append(t)
    totals.sort()
    q = lambda f: round(totals[int(f * (len(totals) - 1))]) if totals else 0
    by_stage = defaultdict(lambda: {"leads": 0, "expected": 0})
    for r in rows:
        by_stage[r["stage"]]["leads"] += 1
        by_stage[r["stage"]]["expected"] += r["expected"]
    staged = sum(r["expected"] for r in rows)
    exp = staged + flow["dollars_per_30d"]
    return {
        "day": day.isoformat(), "open_leads": len(rows),
        "stage_rates_30d": rates,
        "expected_funded_30d": exp,
        "staged_30d": staged, "flow_30d": flow,
        "range_30d": {"p10": q(0.10), "p50": q(0.50), "p90": q(0.90)},
        "chance_hit_1m": round(sum(t >= GOAL[0] for t in totals) / len(totals), 3) if totals else 0,
        "gap_to_1m": max(0, GOAL[0] - exp),
        "median_points": median_pts,
        "expected_commission_30d": round(exp * median_pts / 100) if median_pts else None,
        "by_stage": {s: by_stage[s] for s in LADDER if s in by_stage},
        "top": rows[:25],
        "share_from_top10": round(sum(r["expected"] for r in rows[:10]) / exp, 2) if exp else None,
        "line": (f"PIPELINE $ {day.isoformat()}: expected funded next 30d ${exp:,.0f} "
                 f"(staged leads ${staged:,.0f} + unseen flow ${flow['dollars_per_30d']:,.0f}) "
                 f"(range ${q(0.10):,.0f}-${q(0.90):,.0f}) | chance of $1M+ "
                 f"{(sum(t >= GOAL[0] for t in totals) / len(totals) if totals else 0):.0%} | "
                 f"top 10 leads = {(sum(r['expected'] for r in rows[:10]) / exp if exp else 0):.0%} of it"),
    }


def _bad_names(timelines) -> set[str]:
    return {lt._norm_name(_name(ev, k)) for k, ev in timelines.items() if _bad_after(ev)}


OUTSIDE_FACTOR = 1.35     # assumed payback factor on an outside position when the notes don't say
_PCT_PAID = re.compile(r"(\d{1,3})\s?%\s*(?:paid|through|in)", re.I)
_LEFT = re.compile(r"(\d{1,3})\s*(payments?|weeks?|wks?|months?)\s*left", re.I)
_PAID_OFF = re.compile(r"paid (?:it )?off|\bpif\b|that's paid off", re.I)
_TOOK = re.compile(r"(?:took|got|funded(?: for)?)\s*\$?(\d{1,3}(?:[.,]\d{1,3})*)\s?(k|m|mil|million)?\b", re.I)
_ON = re.compile(r"(?:funded|took it|started)\s*(?:on|in)?\s*(\d{4}-\d{2}-\d{2})", re.I)


def outside_positions(timelines, day: dt.date, ahead: int = 60) -> list[dict]:
    """Big positions merchants carry with OTHER lenders (15K+/wk payments or a
    PRIOR_FUNDING of 200K+), clocked to their 50% and payoff when the notes give
    a start date, a % paid or payments left; PAID OFF when a later note says so.
    These are the 2nd-5th position / consolidation windows on big tickets."""
    from app.services import pick_flags as pf      # lazy: pick_flags is the flag layer
    out = []
    bad_names = _bad_names(timelines)
    for key, events in timelines.items():
        if _funded(events) or _bad_after(events):
            continue
        name = _name(events, key)
        if lt._norm_name(name) in bad_names:
            continue
        cut = dt.datetime.combine(day, dt.time.min)
        seen = lt.snapshot(events, cut)
        weekly, size, start, pct, left, paid_on, lender = None, None, None, None, None, None, None
        for e in seen:
            text = " ".join(str(e.data.get(k) or "") for k in ("merchant_said", "evidence"))
            if not text.strip():
                continue
            on = e.at.date()
            w = pf._weekly_pay(text) if e.kind in ("touch", "claim") else None
            if w:
                weekly = w
                lm = re.search(r"(apollo|mulligan|kapitus|forward|itria|world global|ondeck|fundation|square|spartan|"
                               r"bluevine|libertas|cfg|rowan|fenix|honest|revenued|newtek)", text, re.I)
                lender = lm.group(1).title() if lm else lender
            if e.kind == "milestone" and e.data.get("stage") == "PRIOR_FUNDING" or e.kind == "claim" and \
                    e.data.get("claim_type") == "FUNDED_AMOUNT":
                for m in _TOOK.finditer(text):
                    x = float(m.group(1).replace(",", ""))
                    u = (m.group(2) or "").lower()
                    v = x * 1e6 if u in ("m", "mil", "million") else x * 1e3 if u == "k" else x
                    if v >= 200_000:
                        size = max(size or 0, v)
                sm = _ON.search(text)
                if sm:
                    start = dt.date.fromisoformat(sm.group(1))
            pm = _PCT_PAID.search(text)
            if pm and weekly:
                pct = (on, int(pm.group(1)) / 100)
            lm2 = _LEFT.search(text)
            if lm2 and weekly:
                n, unit = int(lm2.group(1)), lm2.group(2).lower()
                left = (on, n * (4.33 if unit.startswith("month") else 1))
            if _PAID_OFF.search(text) and (weekly or size) and paid_on is None:
                paid_on = on                    # first time we heard it
        if not weekly or (size or weekly * 40) < 500_000:
            continue
        payback = (size or 0) * OUTSIDE_FACTOR
        total_wk = payback / weekly if payback else None
        row = {"lead": name, "key": key, "lender": lender or "outside lender", "weekly_payment": weekly,
               "position_size": size, "size_basis": "per note" if size else "unknown (weekly x40 used for ranking)",
               "term_weeks_est": round(total_wk, 1) if total_wk else None}
        half = payoff = None
        if paid_on and (not pct or paid_on >= pct[0]) and (not left or paid_on >= left[0]):
            row.update({"window": "PAID OFF", "on": paid_on.isoformat(),
                        "read": "clean book after a big position: he renews when cash tightens - stay on the clock"})
        else:
            if left:
                payoff = left[0] + dt.timedelta(weeks=left[1])
                if total_wk:
                    half = payoff - dt.timedelta(weeks=total_wk / 2)
            elif pct and total_wk:
                half = pct[0] + dt.timedelta(weeks=(0.5 - pct[1]) * total_wk)
                payoff = pct[0] + dt.timedelta(weeks=(1 - pct[1]) * total_wk)
            elif pct:
                row["pct_paid"] = pct[1]
            elif start and total_wk:
                half = start + dt.timedelta(weeks=total_wk / 2)
                payoff = start + dt.timedelta(weeks=total_wk)
            if half or payoff:
                nxt = half if half and half >= day - dt.timedelta(days=30) else payoff
                row.update({"window": "50%" if nxt == half else "PAYOFF", "on": nxt.isoformat(),
                            "half_on": half.isoformat() if half else None,
                            "payoff_on": payoff.isoformat() if payoff else None,
                            "read": "be first at 50% (renewal / consolidation of the big position)"})
            else:
                row.update({"window": "TIMING UNKNOWN", "on": None,
                            "read": "ask on the next call: when did you take it / how many payments left (that clocks the 50%)"})
        if row["on"]:
            row["days_from_today"] = (dt.date.fromisoformat(row["on"]) - day).days
        out.append(row)
    out.sort(key=lambda r: (r["on"] is None, r["on"] or ""))
    return out


def repeat_book(timelines, day: dt.date, ahead: int = 60) -> dict:
    """Merchants we funded: our deal's 50% / payoff dates and his other
    positions' windows, with the dollars of position paying down."""
    bad_names = _bad_names(timelines)
    merchants = []
    stmts_by_key = {}
    names = {}
    for key, events in timelines.items():
        fund = _funded(events)
        if not fund:
            continue
        name = _name(events, key)
        bad = _bad_after(events) or lt._norm_name(name) in bad_names
        ours = []
        for f in fund:
            row = {"funded_on": f["on"].isoformat(), "amount": f["amount"], "points": f["points"],
                   "term_weeks": round(f["term_weeks"], 1) if f["term_weeks"] else None}
            if f["term_weeks"]:
                half = f["on"] + dt.timedelta(weeks=f["term_weeks"] / 2)
                end = f["on"] + dt.timedelta(weeks=f["term_weeks"])
                row.update({"our_50_on": half.isoformat(), "our_payoff_on": end.isoformat(),
                            "pct_through_term": round(min(1.0, max(0.0, (day - f["on"]).days / 7 / f["term_weeks"])), 2)})
            ours.append(row)
        merchants.append({"lead": name, "key": key, "default_or_bk": bad, "fundings": ours,
                          "total_funded": sum(f["amount"] or 0 for f in fund),
                          "last_funded_on": fund[-1]["on"].isoformat(),
                          "days_since_last": (day - fund[-1]["on"]).days})
        st = lt.lead_statements(events, dt.datetime.combine(day, dt.time.min))
        if st and not bad:
            stmts_by_key[key] = st
            names[key] = name
    cal = pos.renewal_calendar(stmts_by_key, names, today=day, ahead_days=ahead, behind_days=30)
    windows = []
    for m in merchants:
        if m["default_or_bk"]:
            continue
        for f in m["fundings"]:
            for what, on in (("OUR 50%", f.get("our_50_on")), ("OUR PAYOFF", f.get("our_payoff_on"))):
                if not on:
                    continue
                delta = (dt.date.fromisoformat(on) - day).days
                if -30 <= delta <= ahead:
                    windows.append({"lead": m["lead"], "lender": "us", "window": what, "on": on,
                                    "days_from_today": delta, "position_size": f["amount"]})
    for r in cal["upcoming"] + cal["missed"]:
        windows.append({"lead": r["lead"], "lender": r["lender"], "window": r["window"], "on": r["on"],
                        "days_from_today": r["days_from_today"], "position_size": r["funded_amount"],
                        "pct_paid": r["pct_paid"], "stale": r["stale"]})
    windows.sort(key=lambda w: w["on"])
    due = lambda lo, hi: round(sum(w["position_size"] or 0 for w in windows if lo <= w["days_from_today"] <= hi))
    live = [m for m in merchants if not m["default_or_bk"]]
    return {
        "day": day.isoformat(),
        "funded_merchants": len(merchants), "live_merchants": len(live),
        "defaults_or_bk": [m["lead"] for m in merchants if m["default_or_bk"]],
        "funded_total": round(sum(m["total_funded"] for m in merchants)),
        "repeat_merchants": [m["lead"] for m in merchants if len(m["fundings"]) >= 2],
        "windows": windows,
        "missed_30d": [w for w in windows if w["days_from_today"] < 0],
        "position_dollars_due_30d": due(0, 30), "position_dollars_due_60d": due(0, 60),
        "quiet_funded": sorted(({"lead": m["lead"], "days_since_last_funding": m["days_since_last"]}
                                for m in live if m["days_since_last"] >= 45), key=lambda x: -x["days_since_last_funding"]),
        "merchants": merchants,
        "outside_big_positions": (outside := outside_positions(timelines, day, ahead)),
        "outside_line": ("OUTSIDE BIG POSITIONS: " + (" | ".join(
            f"{o['lead'][:28]} ~{o['weekly_payment'] / 1e3:,.0f}K/wk {o['lender']}"
            + (f" on {o['position_size'] / 1e6:,.2f}M" if o["position_size"] else "")
            + f" -> {o['window']}" + (f" {o['on']}" if o["on"] else "") for o in outside) or "none")),
        "line": (f"REPEAT BOOK {day.isoformat()}: {len(live)} live funded merchants | "
                 f"windows next 30d {sum(0 <= w['days_from_today'] <= 30 for w in windows)} "
                 f"(${due(0, 30):,.0f} of position) | next 60d ${due(0, 60):,.0f} | "
                 f"missed last 30d {sum(w['days_from_today'] < 0 for w in windows)}"),
    }
