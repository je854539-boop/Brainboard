"""Brain phase 2: position map, % paid, statement features, renewal calendar.

Everything here is read from the mirrored "Statement Math" tab (one row per
lead x bank account x month). Two of its columns are free text written by
whoever read the statements:

  M  Lender Debits   "Fox Funding 425.83 daily; Expansion Capital 5,745 wk;
                      Highland Hill 2652.72 weekly through 9/16, 2865.89
                      weekly from 9/23"
  N  New Fundings    "Velocity Capital (VCG) 50,275 2026-09-04; OnDeck LOC
                      draw 8524 2026-10-05"

parse_debits / parse_fundings turn those into structured pieces, and
build_positions folds a lead's months into one row per lender position:
current payment, weekly burden, fundings seen, and -- when a funding wire
was seen -- an ESTIMATED % paid with a low/high range and the dates it
crosses 50% and payoff.

The % paid is an estimate, never a fact: the wire we see is the NET amount
(after fees, and after paying off the old balance on a renewal) and the
factor rate is unknown. Payback is taken as net x FACTOR (range FACTOR_LOW..
FACTOR_HIGH). A renewal wire understates the payback, so renewals are
flagged. Positions that were already running before the first statement
have no funding seen and get no % paid -- only "paying since at least".

Everything is point-in-time safe: callers pass only the statement months
known before their cut (lead_timeline already applies that rule), and
`as_of` is the date payments are projected to.
"""
from __future__ import annotations

import datetime as dt
import re
from collections import defaultdict

# payback ~= net wire x factor. Typical MCA: 1.30-1.49 factor on the gross,
# net ~= 90-95% of gross after fees, so 1.45 on the net is a middle guess.
FACTOR = 1.45
FACTOR_LOW = 1.30
FACTOR_HIGH = 1.60
WEEKS_PER_MONTH = 52 / 12
STALE_DAYS = 45  # projection past the last statement is shaky after this

_FREQ = [
    (re.compile(r"\bbi-?weekly\b|\bevery other week\b", re.I), "biweekly", 0.5),
    (re.compile(r"\bdaily\b|\b/day\b|\bper day\b", re.I), "daily", 5.0),
    (re.compile(r"\bweekly\b|\bwk\b|\bweek\b|\b/wk\b", re.I), "weekly", 1.0),
    (re.compile(r"\bmonthly\b|\bmo\b|\bmonth\b|\b/mo\b", re.I), "monthly", 12 / 52),
]
_AMOUNT = re.compile(r"(?<![\w#/.-])~?\$?(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)\s*([kK])?(?![\w/-])")
_ISO_DATE = re.compile(r"\b(20\d\d)-(\d\d)-(\d\d)\b")
_MD_DATE = re.compile(r"\b(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?\b")

# Not merchant-cash-advance debt: kept out of positions and burden.
_NON_MCA = re.compile(
    r"auto loan|auto-loan|mortgage|\bsba\b|lendbuzz|ford credit|island finance|consumer|"
    r"insurance|card pmt|card payment|capital one card|\bcar\b|loancar|lakeview|truck loan|"
    r"equipment|student",
    re.I,
)
_LOC = re.compile(r"\bloc\b|line of credit|businessline|bluevine|rapid|sbfs|\bdraw", re.I)
_LOAN = re.compile(r"intuit|quickbooks|webbank|amex|american express|paypal|square loan|shopify", re.I)
_PARENS = re.compile(r"\([^)]*\)")
_RANGE = re.compile(r"~?\d[\d,.]*\s*[-/]\s*(\d[\d,.]*\s*(?=(?:daily|weekly|wk|week|biweekly|monthly|mo)\b))", re.I)
_NONE = re.compile(r"^\s*(none|n/?a|no lender|-)\b", re.I)

_STOP_WORDS = {
    "llc", "inc", "co", "corp", "the", "capital", "funding", "fund", "funds", "financing", "finance",
    "group", "business", "holdings", "lending", "servicing", "source", "partners", "advance",
    "mca", "loan", "loans", "draw", "draws", "wire", "via", "new", "renewal", "position",
}
_ALIASES = {
    "vcg": "velocity", "sbfs": "rapid", "webbank": "intuit", "quickbooks": "intuit",
    "qb": "intuit", "b2c": "b2c", "biz2credit": "b2c", "ebf": "ebf", "american": "amex",
}


def _split(text: str) -> list[str]:
    """Split on ';' (and newlines) that are not inside parentheses."""
    out, depth, cur = [], 0, []
    for ch in text:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth = max(0, depth - 1)
        if ch in ";\n" and depth == 0:
            out.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
    out.append("".join(cur))
    return [s.strip(" ,.") for s in out if s.strip(" ,.")]


def _amount(m: re.Match) -> float:
    value = float(m.group(1).replace(",", ""))
    return value * 1000 if m.group(2) else value


def lender_key(name: str) -> str:
    """Stable id for a lender across months/tabs: first meaningful word,
    aliased, plus an account ref like #33790 when the reader logged two
    positions with the same lender."""
    ref = re.search(r"#\s?(\d{3,})", name or "")
    words = re.findall(r"[a-z0-9]+", re.sub(r"\([^)]*\)", " ", (name or "").lower()))
    words = [w for w in words if w not in _STOP_WORDS and not w.isdigit()]
    if not words:  # e.g. "VCG (Velocity Capital)" -> try inside the parens
        words = [w for w in re.findall(r"[a-z0-9]+", (name or "").lower()) if w not in _STOP_WORDS]
    head = words[0] if words else (name or "?").lower().strip()
    head = _ALIASES.get(head, head)
    for part in head.split("/"):
        if part in _ALIASES:
            head = _ALIASES[part]
    return f"{head}#{ref.group(1)}" if ref else head


def _kind(text: str) -> str:
    if _NON_MCA.search(text):
        return "OTHER"
    if _LOC.search(text):
        return "LOC"
    if _LOAN.search(text):
        return "LOAN"
    return "MCA"


def _lender_name(segment: str, first_amount_at: int | None) -> str:
    name = segment[:first_amount_at] if first_amount_at is not None else segment
    name = re.sub(r"[~$:\-–]+\s*$", "", name).strip(" ,(")
    return name or segment.strip()


def parse_debits(text: str | None) -> list[dict]:
    """'Fox Funding 425.83 daily; Expansion 567 daily -> 5,745 wk after 08/14 renewal'
    -> [{lender, key, kind, payment, freq, per_week, weekly, returned, stopped, raw}]

    When a segment names more than one payment (a renewal or step-up), the
    LAST one is the current payment."""
    if not text or _NONE.match(text):
        return []
    out = []
    for seg in _split(text):
        # numbers inside parentheses are asides ("(~12.4K/wk total)", "(2 pulls 9/4)"),
        # never the payment; blank them but keep offsets
        core = _PARENS.sub(lambda m: " " * len(m.group(0)), seg)
        # "1312-2277 wk" / "500/250 daily": a range or step, keep the last value
        core = _RANGE.sub(lambda m: " " * (m.start(1) - m.start(0)) + m.group(1), core)
        amounts = [m for m in _AMOUNT.finditer(core)]
        name = _lender_name(seg, amounts[0].start() if amounts else None)
        if not name or _NONE.match(name):
            continue
        pairs = []
        for i, m in enumerate(amounts):
            tail = core[m.end(): amounts[i + 1].start() if i + 1 < len(amounts) else len(core)]
            for rx, freq, per_week in _FREQ:
                if rx.search(tail[:24]):
                    pairs.append((_amount(m), freq, per_week))
                    break
        if pairs:
            payment, freq, per_week = pairs[-1]
        elif amounts:
            payment, freq, per_week = _amount(amounts[0]), None, None
        else:
            payment, freq, per_week = None, None, None
        out.append({
            "lender": name,
            "key": lender_key(name),
            "kind": _kind(seg),
            "payment": payment,
            "freq": freq,
            "per_week": per_week,
            "weekly": round(payment * per_week, 2) if payment and per_week else None,
            "renewed": bool(re.search(r"renew|step|up to|then|from \d", seg, re.I)) and len(pairs) > 1,
            "returned": bool(re.search(r"return|nsf|bounced|reversed|unpaid", seg, re.I)),
            "stopped": bool(re.search(r"\bstop|paid off|payoff\b|ended|last pull|final", seg, re.I)),
            "raw": seg,
        })
    return out


def _seg_date(seg: str, month: dt.date | None) -> dt.date | None:
    m = _ISO_DATE.search(seg)
    if m:
        try:
            return dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            return None
    m = _MD_DATE.search(seg)
    if m and month:
        mm, dd = int(m.group(1)), int(m.group(2))
        yy = m.group(3)
        year = (2000 + int(yy) if len(yy) == 2 else int(yy)) if yy else month.year
        try:
            return dt.date(year, mm, dd)
        except ValueError:
            return None
    return None


def parse_fundings(text: str | None, month: dt.date | None = None) -> list[dict]:
    """'Velocity Capital (VCG) 50,275 2026-09-04; OnDeck LOC draw 8524 2026-10-05'
    -> [{lender, key, kind, amount, on, dated, raw}]. `on` falls back to the
    statement month when the reader gave no day (dated=False)."""
    if not text or _NONE.match(text):
        return []
    out = []
    for seg in _split(text):
        if re.match(r"\s*(unexplained|unknown|possible|owner|transfer)", seg, re.I):
            continue
        clean = _PARENS.sub(lambda m: " " * len(m.group(0)), _ISO_DATE.sub(" ", seg))
        amounts = [m for m in _AMOUNT.finditer(clean)]
        amounts = [m for m in amounts if not _MD_DATE.fullmatch(m.group(0).strip()) and _amount(m) >= 500]
        if not amounts:
            continue
        name = _lender_name(clean, amounts[0].start())
        if not name:
            continue
        on = _seg_date(seg, month)
        out.append({
            "lender": name,
            "key": lender_key(name),
            "kind": _kind(seg),
            "amount": sum(_amount(m) for m in amounts if "+" in clean) or _amount(amounts[0]),
            "on": on or month,
            "dated": on is not None,
            "renewal": bool(re.search(r"renew", seg, re.I)),
            "raw": seg,
        })
    return out


_NEG_COUNT = re.compile(r"(\d+)\s+negative\s+(?:balance\s+)?(?:days?|dates?)", re.I)
_NEG_ONE = re.compile(r"\b(?:a|one)\s+negative\s+day|negative\s+day\s*\(|ended\s+(?:the\s+)?month\s+negative|ended negative", re.I)
_NO_NEG = re.compile(r"\bno\s+negative", re.I)


def negative_days(flags: str | None) -> int | None:
    """Count of negative-balance days the reader noted (None = not stated)."""
    if not flags:
        return None
    if _NO_NEG.search(flags) and not _NEG_COUNT.search(flags):
        return 0
    m = _NEG_COUNT.search(flags)
    if m:
        return int(m.group(1))
    if _NEG_ONE.search(flags):
        return 1
    return None


def _month_end(month: dt.date) -> dt.date:
    nxt = dt.date(month.year + (month.month == 12), month.month % 12 + 1, 1)
    return nxt - dt.timedelta(days=1)


def _f(x) -> float | None:
    try:
        return float(x) if x is not None else None
    except (TypeError, ValueError):
        return None


def build_positions(statements: list[dict], as_of: dt.date | None = None) -> list[dict]:
    """One row per lender position for ONE lead, from its Statement Math months.

    Accounts are merged (a lead with two bank accounts has one position map).
    A position is ACTIVE when it is debited in the lead's latest statement
    month and not marked stopped there."""
    months = sorted({s["month"] for s in statements if s.get("month")})
    if not months:
        return []
    latest = months[-1]
    as_of = as_of or dt.date.today()
    debits: dict[str, dict[dt.date, dict]] = defaultdict(dict)
    fundings: dict[str, list[dict]] = defaultdict(list)
    names: dict[str, str] = {}
    kinds: dict[str, str] = {}
    for s in statements:
        month = s.get("month")
        if not month:
            continue
        for d in parse_debits(s.get("lender_debits")):
            if d["kind"] == "OTHER":
                continue
            prev = debits[d["key"]].get(month)
            if prev is None or (d["weekly"] or 0) > (prev["weekly"] or 0):
                debits[d["key"]][month] = d
            names.setdefault(d["key"], d["lender"])
            kinds[d["key"]] = d["kind"]
        for f in parse_fundings(s.get("new_fundings"), month):
            if f["kind"] == "OTHER":
                continue
            seen = fundings[f["key"]]
            if not any(abs(g["amount"] - f["amount"]) < 1 and g["on"] == f["on"] for g in seen):
                seen.append(f)
            names.setdefault(f["key"], f["lender"])
            kinds.setdefault(f["key"], f["kind"])

    rows = []
    for key in sorted(set(debits) | set(fundings)):
        by_month = debits.get(key, {})
        seen_months = sorted(by_month)
        current = by_month[seen_months[-1]] if seen_months else None
        funds = sorted(fundings.get(key, []), key=lambda f: f["on"] or dt.date.min)
        last_fund = funds[-1] if funds else None
        active = bool(current) and seen_months[-1] == latest and not current["stopped"]
        weekly = current["weekly"] if current and active else None
        row = {
            "lender": names.get(key),
            "key": key,
            "kind": kinds.get(key, "MCA"),
            "active": active,
            "first_debit_month": seen_months[0].isoformat() if seen_months else None,
            "last_debit_month": seen_months[-1].isoformat() if seen_months else None,
            "payment": current["payment"] if current else None,
            "freq": current["freq"] if current else None,
            "weekly": weekly,
            "returned_pulls": sum(1 for m in seen_months if by_month[m]["returned"]),
            "fundings": [{"on": f["on"].isoformat() if f["on"] else None, "amount": f["amount"],
                          "dated": f["dated"], "renewal": f["renewal"]} for f in funds],
            "last_funded_on": last_fund["on"].isoformat() if last_fund and last_fund["on"] else None,
            "last_funded_amount": last_fund["amount"] if last_fund else None,
            "renewal": False,
            "pct_paid": None, "pct_paid_low": None, "pct_paid_high": None, "pct_paid_seen": None,
            "projected_weeks": None,
            "est_payback": None, "est_50_on": None, "est_payoff_on": None,
            "paying_since_at_least": None, "basis": None,
        }
        if last_fund and last_fund["on"] and seen_months:
            # a renewal: same lender was already pulling before this wire
            row["renewal"] = last_fund["renewal"] or seen_months[0] < dt.date(last_fund["on"].year, last_fund["on"].month, 1)
        if row["kind"] == "MCA" and active and weekly and last_fund and last_fund["on"]:
            weeks = max(0.0, (as_of - last_fund["on"]).days / 7)
            paid = weekly * weeks
            payback = last_fund["amount"] * FACTOR
            seen_end = min(as_of, _month_end(latest))
            row["pct_paid_seen"] = round(min(1.0, weekly * max(0.0, (seen_end - last_fund["on"]).days / 7) / payback), 3)
            # weeks of payments assumed after the last statement -- the more, the shakier
            row["projected_weeks"] = round(max(0.0, (as_of - seen_end).days / 7), 1)
            row["est_payback"] = round(payback, 2)
            row["pct_paid"] = round(min(1.0, paid / payback), 3)
            row["pct_paid_low"] = round(min(1.0, paid / (last_fund["amount"] * FACTOR_HIGH)), 3)
            row["pct_paid_high"] = round(min(1.0, paid / (last_fund["amount"] * FACTOR_LOW)), 3)
            row["est_50_on"] = (last_fund["on"] + dt.timedelta(weeks=0.5 * payback / weekly)).isoformat()
            row["est_payoff_on"] = (last_fund["on"] + dt.timedelta(weeks=payback / weekly)).isoformat()
            row["basis"] = "renewal net wire: % paid runs HIGH" if row["renewal"] else "net wire x factor"
            if row["pct_paid"] >= 1.0:
                row["basis"] += "; projected paid off: likely renewed or stopped, verify on next statement"
        elif active and seen_months and not last_fund:
            row["paying_since_at_least"] = seen_months[0].isoformat()
            row["basis"] = "funded before first statement: no % paid"
        rows.append(row)
    rows.sort(key=lambda r: (not r["active"], -(r["weekly"] or 0)))
    return rows


def statement_features(statements: list[dict], as_of: dt.date | None = None) -> dict:
    """Model-ready numbers for one lead from the statement months it has.

    Months across accounts are summed per calendar month for revenue/
    deposits (a lead with two operating accounts earns from both)."""
    as_of = as_of or dt.date.today()
    by_month: dict[dt.date, dict] = defaultdict(lambda: {"revenue": 0.0, "deposits": 0.0, "adb": [], "low": [],
                                                         "nsfs": 0, "neg": 0, "neg_known": False})
    for s in statements:
        m = s.get("month")
        if not m:
            continue
        agg = by_month[m]
        agg["revenue"] += _f(s.get("revenue")) or 0.0
        agg["deposits"] += _f(s.get("deposits")) or 0.0
        if _f(s.get("avg_balance")) is not None:
            agg["adb"].append(_f(s.get("avg_balance")))
        if _f(s.get("low_balance")) is not None:
            agg["low"].append(_f(s.get("low_balance")))
        agg["nsfs"] += int(s.get("nsfs") or 0)
        nd = negative_days(s.get("flags"))
        if nd is not None:
            agg["neg"] += nd
            agg["neg_known"] = True
    months = sorted(by_month)
    if not months:
        return {"statement_months": 0}
    revs = [by_month[m]["revenue"] for m in months]
    last3 = revs[-3:]
    rev3 = sum(last3) / len(last3)
    mean = sum(revs) / len(revs)
    cv = (sum((r - mean) ** 2 for r in revs) / len(revs)) ** 0.5 / mean if mean > 0 and len(revs) >= 2 else None
    # least-squares slope per month, as a share of the average month
    slope = None
    if len(revs) >= 3 and mean > 0:
        xs = range(len(revs))
        xbar = (len(revs) - 1) / 2
        slope = sum((x - xbar) * (r - mean) for x, r in zip(xs, revs)) / sum((x - xbar) ** 2 for x in xs) / mean
    adbs = [sum(by_month[m]["adb"]) for m in months if by_month[m]["adb"]]
    lows = [min(by_month[m]["low"]) for m in months if by_month[m]["low"]]
    neg_known = [by_month[m]["neg"] for m in months if by_month[m]["neg_known"]]

    positions = build_positions(statements, as_of)
    active = [p for p in positions if p["active"]]
    mca = [p for p in active if p["kind"] == "MCA"]
    burden = sum(p["weekly"] or 0 for p in active)
    weekly_rev = rev3 / WEEKS_PER_MONTH if rev3 else 0
    fund_dates = sorted(dt.date.fromisoformat(f["on"]) for p in positions if p["kind"] != "LOC"
                        for f in p["fundings"] if f["on"])
    last_month_end = _month_end(months[-1])
    fundings_90d = sum(0 <= (last_month_end - d).days <= 90 for d in fund_dates)
    pcts = [p["pct_paid"] for p in mca if p["pct_paid"] is not None]
    return {
        "statement_months": len(months),
        "first_month": months[0].isoformat(),
        "last_month": months[-1].isoformat(),
        "stale_days": max(0, (as_of - last_month_end).days),
        "revenue_avg": round(mean, 2),
        "revenue_avg_3m": round(rev3, 2),
        "revenue_last": round(revs[-1], 2),
        "revenue_slope": round(slope, 3) if slope is not None else None,
        "revenue_cv": round(cv, 3) if cv is not None else None,
        "deposits_avg": round(sum(by_month[m]["deposits"] for m in months) / len(months), 2),
        "adb_avg": round(sum(adbs) / len(adbs), 2) if adbs else None,
        "low_balance_min": round(min(lows), 2) if lows else None,
        "negative_days_total": sum(neg_known) if neg_known else None,
        "negative_days_last": by_month[months[-1]]["neg"] if by_month[months[-1]]["neg_known"] else None,
        "nsfs_total": sum(by_month[m]["nsfs"] for m in months),
        "nsfs_last": by_month[months[-1]]["nsfs"],
        "positions_active": len(active),
        "mca_positions_active": len(mca),
        "weekly_burden": round(burden, 2),
        "burden_pct_revenue": round(burden / weekly_rev, 3) if weekly_rev > 0 else None,
        "adb_weeks_cover": round((adbs[-1] if adbs else 0) / burden, 2) if burden > 0 and adbs else None,
        "fundings_90d": fundings_90d,
        "days_since_last_funding": (as_of - fund_dates[-1]).days if fund_dates else None,
        "returned_pulls": sum(p["returned_pulls"] for p in positions),
        "max_pct_paid": max(pcts) if pcts else None,
        "next_50_on": min((p["est_50_on"] for p in mca if p["est_50_on"] and p["est_50_on"] >= as_of.isoformat()),
                          default=None),
    }


def renewal_calendar(statements_by_lead: dict[str, list[dict]], lead_names: dict[str, str] | None = None,
                     today: dt.date | None = None, ahead_days: int = 60, behind_days: int = 30,
                     exclude: dict[str, str] | None = None,
                     lead_tags: dict[str, list[str]] | None = None) -> dict:
    """Upcoming (and just-missed) 50%-paid and payoff windows on every MCA
    position we can date, across all leads. These are the moments the
    merchant's own lender's renewal desk calls him -- we want to be first.

    Rows are flagged STALE when the last statement is older than STALE_DAYS
    (the payments are projected, not seen)."""
    today = today or dt.date.today()
    lead_names = lead_names or {}
    exclude = exclude or {}
    rows, undated, excluded = [], [], []
    seen_rows: set[tuple] = set()
    for key, stmts in statements_by_lead.items():
        if key in exclude:
            if any(e["lead"] == (lead_names or {}).get(key, key) for e in excluded):
                continue
            excluded.append({"lead_key": key, "lead": (lead_names or {}).get(key, key), "why": exclude[key]})
            continue
        positions = build_positions(stmts, today)
        months = sorted(s["month"] for s in stmts if s.get("month"))
        stale = bool(months) and (today - _month_end(months[-1])).days > STALE_DAYS
        name = lead_names.get(key) or next((s.get("lead_name") for s in stmts if s.get("lead_name")), key)
        for p in positions:
            if p["kind"] != "MCA" or not p["active"]:
                continue
            if p["est_50_on"] is None:
                if p["paying_since_at_least"]:
                    undated.append({"lead_key": key, "lead": name, "lender": p["lender"], "weekly": p["weekly"],
                                    "tags": (lead_tags or {}).get(key, []),
                                    "paying_since_at_least": p["paying_since_at_least"]})
                continue
            for what, on in (("50%", p["est_50_on"]), ("PAYOFF", p["est_payoff_on"])):
                day = dt.date.fromisoformat(on)
                delta = (day - today).days
                dedupe = (name, p["key"], what)
                if -behind_days <= delta <= ahead_days and dedupe not in seen_rows:
                    seen_rows.add(dedupe)
                    rows.append({
                        "lead_key": key, "lead": name, "lender": p["lender"], "window": what,
                        "on": on, "days_from_today": delta, "pct_paid": p["pct_paid"],
                        "pct_range": [p["pct_paid_low"], p["pct_paid_high"]],
                        "pct_paid_seen": p["pct_paid_seen"], "projected_weeks": p["projected_weeks"],
                        "weekly": p["weekly"], "funded_on": p["last_funded_on"],
                        "funded_amount": p["last_funded_amount"], "renewal": p["renewal"],
                        "stale": stale, "basis": p["basis"],
                        "tags": (lead_tags or {}).get(key, []),
                    })
    rows.sort(key=lambda r: (r["on"], r["lead"]))
    return {
        "today": today.isoformat(),
        "window": [(today - dt.timedelta(days=behind_days)).isoformat(),
                   (today + dt.timedelta(days=ahead_days)).isoformat()],
        "assumptions": {"factor_on_net": FACTOR, "factor_range": [FACTOR_LOW, FACTOR_HIGH], "stale_after_days": STALE_DAYS},
        "upcoming": [r for r in rows if r["days_from_today"] >= 0],
        "missed": [r for r in rows if r["days_from_today"] < 0],
        "undated_positions": sorted(undated, key=lambda r: -(r["weekly"] or 0)),
        "excluded_leads": excluded,
    }
