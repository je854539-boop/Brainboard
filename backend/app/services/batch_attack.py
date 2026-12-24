"""Attack order for a purchased cold list (Big Advanced MCA-history list first).

The import score (mca_history_batch.score_candidate) says whether a row is
usable. This says who to call FIRST and WHY NOW, by reading each row the way
the brain reads a deal:

  1. Fit -- what our own history says converts. Measured on the Master Log
     (12/22): merchants doing $200K+/mo talk as much as smaller ones but send
     docs about half as often (11% of talks vs 25% under $200K). So on this
     list (every row is $200K+/mo) revenue alone is not the edge; the
     $200K-500K band is the best fit for docs per talk, but $500K+ is the
     big-ticket lane: 500K-2M weekly MCAs close on this floor (J L Edwards 1M
     Mulligan, Jmh 1.5M Apollo, Caulfield 600K Thoro). Per Jose 12/23: banked
     companies are NOT out -- bank lines and factoring have a ceiling, and when
     they're maxed MCA is the fastest 500K-2M there is. So $2M+/mo scores as a
     big ticket, and a sign the line is used up (MCA liens, a squeeze trigger)
     moves it up. Dollars per talk, not docs per talk, is the yardstick.
  2. Reach -- what the floor's levers need: a mobile line (owner direct), an
     alt phone (second phone lever), an email (humans can send the ask).
  3. Position -- the position clock and buyouts: UCC liens from MCA funders
     (a recent filing = new money just landed, clock it; several = buyout).
  4. Why now -- a trigger from a data source: cargo stuck (AIS) or an input
     price spike (CME) on an importer (Import Genius), a fresh government
     award (HigherGov), a disaster declaration in the county (NOAA), an
     active fleet (FMCSA), local news (GDELT) of expansion / new location.
     Bad news (bankruptcy, lawsuit, closure) moves a row OUT.

Reader and flagger only: no offer sizes, no approve/decline. Humans make
every touch; the "plan" line is what the brain would tell a rep.
Weights for 3 and 4 are priors, not measured yet -- every row carries its
reasons so the Brain Ledger can grade each trigger once calls come back
(log Lead Source = the list name, and the trigger, on every lead).
"""

from __future__ import annotations

import re

STEADY_LO, BIG_LO, BANKED_LO = 200_000, 500_000, 2_000_000

_GOOD_INDUSTRY = re.compile(
    r"construct|contract|trade|roof|plumb|electric|hvac|concrete|paint|landscap|truck|logistic|transport|"
    r"freight|restaurant|food|wholesale|distribut|manufactur|auto repair|medical|home health", re.I)
_BAD_NEWS = re.compile(r"bankrupt|chapter 11|chapter 7|lawsuit|sued|closing|closed|shut ?down|foreclos|indict", re.I)
_GOOD_NEWS = re.compile(r"expan|new location|opens?|opening|contract award|wins?|hiring|acquir|grand opening", re.I)


def _f(v) -> float | None:
    try:
        if v is None or v == "":
            return None
        return float(str(v).replace(",", "").replace("$", ""))
    except (TypeError, ValueError):
        return None


def attack_read(row: dict, enrich: dict | None = None, in_book: bool = False) -> dict:
    """row: normalized batch row (mca_history_batch._normalize_row keys, plus
    optional years_in_business). enrich: optional per-row findings from the
    adapters, any subset of: ucc_mca_liens (int), ucc_last_filed_days (int),
    importer (bool), cargo_delay_days (int), input_spike (str, e.g. "steel +12%"),
    gov_award_days (int), disaster_county (str), fmcsa_power_units (int),
    news (str). Returns score 0-100, tier, why_now, reasons, plan."""
    e = enrich or {}
    reasons: list[str] = []
    out = {"business_name": row.get("business_name"), "state": row.get("state"), "industry": row.get("industry")}

    if in_book:
        return {**out, "score": 0, "tier": "OUT", "why_now": "", "plan": "",
                "reasons": ["already in our book: the company dialer keeps him"]}
    news = e.get("news") or ""
    if _BAD_NEWS.search(news):
        return {**out, "score": 0, "tier": "OUT", "why_now": "", "plan": "",
                "reasons": [f"bad news: {news[:80]}"]}
    if not row.get("phone"):
        return {**out, "score": 0, "tier": "OUT", "why_now": "", "plan": "", "reasons": ["no phone"]}

    score = 0.0
    # 1. fit
    rev = _f(row.get("monthly_revenue"))
    if rev is None:
        score += 8; reasons.append("revenue not given")
    elif rev < BIG_LO:
        score += 20; reasons.append(f"${rev/1e3:,.0f}K/mo: best-fit band")
    elif rev < BANKED_LO:
        score += 16; reasons.append(f"${rev/1e3:,.0f}K/mo: big-ticket lane (sell structure: term, payment)")
    else:
        score += 14; reasons.append(f"${rev/1e6:,.1f}M/mo: big ticket; banked often, but lines and factoring cap out")
    yrs = _f(row.get("years_in_business"))
    if yrs is not None:
        if yrs >= 5:
            score += 8; reasons.append(f"{yrs:.0f} yrs in business")
        elif yrs < 1:
            score -= 5; reasons.append("under 1 yr in business")
    if row.get("industry") and _GOOD_INDUSTRY.search(str(row["industry"])):
        score += 5; reasons.append(f"industry we fund: {row['industry']}")

    # 2. reach (the levers)
    lt = str(row.get("line_type") or "").lower()
    if "mobile" in lt or "wireless" in lt or "cell" in lt:
        score += 8; reasons.append("mobile line (owner direct)")
    elif "voip" in lt:
        score += 2
    if row.get("alt_phone"):
        score += 5; reasons.append("alt phone: second-phone lever")
    if row.get("email"):
        score += 3; reasons.append("email: a human can send the ask")

    # 3. position
    why: list[str] = []
    liens = int(_f(e.get("ucc_mca_liens")) or 0)
    filed = _f(e.get("ucc_last_filed_days"))
    if liens >= 3:
        score += 14; why.append(f"{liens} MCA liens: buyout / consolidation candidate")
    elif liens:
        score += 8; why.append(f"{liens} MCA lien(s): stacked, clock the next position")
    if filed is not None and filed <= 45:
        score += 10; why.append(f"MCA lien filed {filed:.0f}d ago: new money just landed, be first for the next one")

    # 4. why now
    if e.get("importer") and (e.get("cargo_delay_days") or e.get("input_spike")):
        score += 12
        bits = [f"cargo {e['cargo_delay_days']}d late" if e.get("cargo_delay_days") else "",
                f"input cost {e['input_spike']}" if e.get("input_spike") else ""]
        why.append("importer squeezed: " + ", ".join(b for b in bits if b))
    elif e.get("importer"):
        score += 3; reasons.append("importer (Import Genius)")
    if e.get("gov_award_days") is not None and _f(e["gov_award_days"]) <= 60:
        score += 10; why.append(f"gov award {e['gov_award_days']}d ago: cash gap until the agency pays")
    if e.get("disaster_county"):
        score += 8; why.append(f"disaster declared in {e['disaster_county']}: rebuild work")
    if _f(e.get("fmcsa_power_units")):
        score += 4; reasons.append(f"FMCSA active fleet: {int(_f(e['fmcsa_power_units']))} trucks")
    if news and _GOOD_NEWS.search(news):
        score += 6; why.append(f"news: {news[:60]}")

    if rev is not None and rev >= BANKED_LO and (liens or why):
        score += 6; why.append("big company already on MCA or squeezed: bank line / factoring likely maxed")

    score = max(0.0, min(100.0, score))
    big = rev is not None and rev >= BIG_LO
    if why and score >= 45:
        tier = "A"
    elif score >= 40 or (why and score >= 30):
        tier = "B"
    elif score >= 25:
        tier = "C"
    else:
        tier = "D"
    plan = []
    if tier in ("A", "B"):
        plan.append("best voice first; if he talks, a second voice within 48h")
        plan.append("open on the why-now" if why else "ask what he's using the money for")
        if row.get("alt_phone"):
            plan.append("try the alt phone after 2 no-answers")
        plan.append("firm send time before hanging up; text the ask same day (human)")
        if big:
            plan.append("big-ticket: ask positions, payments left, term he wants; "
                        "is his bank line / factoring maxed? (that's the why-now)")
    return {**out, "score": round(score, 1), "tier": tier, "why_now": "; ".join(why),
            "reasons": reasons, "plan": " | ".join(plan)}
