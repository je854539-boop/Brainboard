"""Flags for the Brain Picks list: short labels that say HOW to work a lead
today. They never change the ranking (the list and its random arm stay a
fair test); they only sit next to it in the 'Flags' column.

Where each rule comes from (12/22 read of the funded book, the 64 docs-in
leads and the 31 recorded calls):

  CHASE <72h   every recorded lead that sent docs did it within 3 days of a
               real conversation. A promise younger than 72h is worth a call.
  CLOCK        "tonight / tomorrow" promises that passed 72h: none of 6 sent
               after that. Stop chasing; touch on a clock.
  SAID DATE    a date given on the call ("January", "after New Year", "when
               the balance is lower"): 0 of 8 sent before that date. Touch
               BEFORE the date (the floor's 12/28 habit), don't chase.
  FRESH $      re-funded within 14 days: Caulfield went BK; Quinta bounced
               once, caught up and stayed current. A watch, not a verdict:
               ask month-to-date and check for a same-day stack.
  SBA          "I want an SBA" with statements in hand: 5 of 5 already
               carried MCA/fintech debt or overdrafts. Read the statements.
  ASK/REAL     asks over ~1.5x real monthly revenue broke or were declined;
               under ~0.7x funded and stayed healthy.
  PLACATER     3+ promises matured, none kept.
  AFTER 5PM    most pickups after 5PM (4 of the 10 recorded senders).
  TIER A/B/C/D statement tier (bp merchant_tiers 12/22, 52 docs-in files):
               A prime/credit line (bank-style lenders, no daily debits, <10 NSF):
                 64% moved; sends right after a draw; shops elsewhere -> be first.
               B weekly mid-market: 20% moved, 12 of 20 stalled on one rep;
                 sends when cash gets tight -> ask month-to-date.
               C daily street stacker (2+ daily, 25+ NSF, 8+ positions or fundings <3 wks apart):
                 27% moved; new money ~monthly; sends when a daily drops off.
               D no MCA on statements: 1 of 6 moved.
               Only shown when the lead has Statement Math rows.
  SINGLE VOICE docs are in, nothing after (no offer/close), and only one rep has
               worked it. Statement sim 12/22: stalled files averaged 1 voice and
               ~1 text; files that moved had 2 voices, ~4.6 texts, ~2.9 second-phone
               touches. Put a second voice / phone / text on it. Docs in the last
               60 days only.

Pure functions over lead_timeline events, so the script and the app share
them. Nothing here contacts anyone.
"""

from __future__ import annotations

import datetime as dt
import re

from app.services import lead_timeline as lt
from app.services import positions as positions_mod
from app.services import levers as levers_mod

MOVED_STAGES = {"OFFER", "APPROVED", "CONTRACT_SENT", "SIGNED"} | lt.CLOSED_STAGES
SINGLE_VOICE_DAYS = 60    # older docs-in files are history, not a rescue
PROMISE_HOURS = 72
FRESH_DAYS = 14
SAID_DATE_MIN_DAYS = 7      # shorter than this is a promise, not a stated date
ASK_HIGH, ASK_LOW = 1.5, 0.7

_MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}
_MONTH_RE = re.compile(
    r"\b(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?"
    r"|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\b\.?(?:\s*(\d{1,2})(?:st|nd|rd|th)?\b)?", re.I)
_NUM_WORDS = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "eight": 8}
_MONEY = re.compile(r"\$?\s?(\d{1,3}(?:[.,]\d{1,3})?)\s?(k|mil|m|,000)\b", re.I)


def _next_occurrence(month: int, day: int, after: dt.date) -> dt.date:
    year = after.year if (month, day) >= (after.month, after.day) else after.year + 1
    return dt.date(year, month, min(day, 28))


def said_date(text: str | None, said_on: dt.date | None) -> dt.date | None:
    """When a merchant's timeline remark points to, or None if it doesn't
    name a time ("call back later") or it's a same-week promise."""
    if not text or not said_on:
        return None
    t = text.lower()
    m = re.search(r"\b(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?\b", t)
    if m:
        mo, d = int(m.group(1)), int(m.group(2))
        if 1 <= mo <= 12 and 1 <= d <= 31:
            if m.group(3):
                y = int(m.group(3))
                return dt.date(y + 2000 if y < 100 else y, mo, min(d, 28))
            return _next_occurrence(mo, d, said_on)
    if re.search(r"new year|after the holidays|first of the year|beginning of the year", t):
        return _next_occurrence(1, 2, said_on)
    m = next((x for x in _MONTH_RE.finditer(t)
              if x.group(1) != "may" or x.group(2)
              or re.search(r"(in|early|mid|middle|end of|late)\s+$", t[:x.start()])), None)
    if m:
        mo = _MONTHS[m.group(1)[:3].lower()]
        if m.group(2):
            day = int(m.group(2))
        elif re.search(r"\b(mid|middle)\b", t):
            day = 15
        elif re.search(r"\b(end|late)\b", t):
            day = 25
        else:
            day = 1
        target = _next_occurrence(mo, day, said_on)
        return target
    m = re.search(r"\b(\d+|a|an|one|two|three|four|five|six|eight)\s*(?:more\s*|to\s*\d+\s*)?(week|month)s?\b", t)
    if m:
        n = int(m.group(1)) if m.group(1).isdigit() else _NUM_WORDS[m.group(1)]
        return said_on + dt.timedelta(days=n * (7 if m.group(2) == "week" else 30))
    if re.search(r"next month|after the (1st|first)", t):
        nxt = (said_on.replace(day=1) + dt.timedelta(days=32)).replace(day=1)
        return nxt
    return None


def _money(text: str | None) -> float | None:
    vals = []
    for m in _MONEY.finditer(text or ""):
        x = float(m.group(1).replace(",", ""))
        unit = m.group(2).lower()
        vals.append(x * 1e6 if unit in ("m", "mil") else x * 1e3)
    return max(vals) if vals else None


def flags_for(events: list[lt.Event] | None, day: dt.date) -> list[str]:
    """Flags for one lead as of the start of `day` (only what was known before)."""
    if not events:
        return []
    cut = dt.datetime.combine(day, dt.time.min)
    seen = lt.snapshot(events, cut)
    out: list[str] = []

    docs_at = [e.at for e in seen
               if (e.kind == "touch" and e.data.get("result") == "DOCS_IN")
               or (e.kind == "milestone" and e.data.get("stage") in lt.DOCS_STAGES)]
    last_docs = max(docs_at, default=None)

    # 1-2. promise age
    promises = [e for e in seen if e.kind == "touch" and e.data.get("result") == "DOCS_PROMISED"
                and (last_docs is None or e.at > last_docs)]
    if promises:
        hours = (cut - promises[-1].at).total_seconds() / 3600
        if hours < PROMISE_HOURS:
            out.append(f"CHASE: docs promised {int(hours)}h ago (<72h)")
        else:
            out.append(f"CLOCK: promised {int(hours // 24)}d ago, past 72h - clock touch, not a chase; ask what changed")

    # 3. a stated date still ahead
    stated = []
    for e in seen:
        if e.kind == "claim" and e.data.get("claim_type") == "TIMELINE":
            text, on = e.data.get("merchant_said"), e.data.get("said_on")
        elif e.kind == "touch" and e.data.get("promise_due"):
            text, on = e.data.get("promise_due"), e.data.get("occurred_on")
        else:
            continue
        target = said_date(text, on)
        if target and (target - on).days >= SAID_DATE_MIN_DAYS:
            stated.append((e.at, target, text))
    if stated:
        _at, target, text = stated[-1]          # latest thing he said wins
        if target > day:
            out.append(f"SAID DATE {target:%m/%d} (\"{text.strip()[:40]}\") - touch before, don't chase")

    # 4. fresh money: our own funding / prior funding tag, or a new funding on statements
    fresh = []
    for e in seen:
        if e.kind == "milestone" and e.data.get("stage") in ("FUNDED", "PRIOR_FUNDING") and e.data.get("occurred_on"):
            fresh.append((e.data["occurred_on"], "funded" if e.data["stage"] == "FUNDED" else "took money elsewhere"))
    statements = lt.lead_statements(events, cut)
    if statements:
        for p in positions_mod.build_positions(statements, day):
            for f in p.get("fundings") or []:
                if f.get("on") and f.get("dated") and (f.get("amount") or 0) >= 5000 and p.get("kind") != "LOC":
                    fresh.append((dt.date.fromisoformat(f["on"]), f"new {p.get('lender') or 'funding'} on statements"))
    recent = [(d, why) for d, why in fresh if 0 <= (day - d).days <= FRESH_DAYS]
    if recent:
        d, why = max(recent)
        out.append(f"FRESH $: {why} {(day - d).days}d ago - month-to-date + stack check (14-day rule)")

    # 5. said SBA
    said_text = " ".join(str(e.data.get(k) or "") for e in seen for k in ("merchant_said", "evidence")
                         if e.kind in ("touch", "claim"))
    if re.search(r"\bsba\b|\beidl\b", said_text, re.I):
        out.append("SBA talk: read statements for live MCAs before believing it")

    # 6. ask vs real monthly revenue
    asks = [a for e in seen if e.kind == "claim" and e.data.get("claim_type") == "NEED"
            if (a := _money(e.data.get("merchant_said")))]
    feats = positions_mod.statement_features(statements, day) if statements else {}
    real = feats.get("revenue_avg")
    if asks and real:
        ratio = asks[-1] / real
        if ratio > ASK_HIGH:
            out.append(f"ASK {ratio:.1f}x real revenue (>1.5x breaks or declines)")
        elif ratio < ASK_LOW:
            out.append(f"ASK {ratio:.1f}x real revenue (healthy size)")

    # 7. placater
    state = lt.lead_state(events, cut)
    if state["promises_matured"] >= 3 and state["promises_kept_7d"] == 0:
        out.append(f"PLACATER: {state['promises_matured']} promises, 0 kept")

    # 8. picks up after 5PM
    hours = []
    for e in seen:
        if e.kind == "touch" and e.data.get("result") in lt.PICKUP and e.data.get("occurred_time"):
            try:
                hours.append(int(str(e.data["occurred_time"]).split(":")[0]))
            except ValueError:
                pass
    if len(hours) >= 2 and sum(h >= 17 for h in hours) / len(hours) > 0.5:
        out.append("AFTER 5PM: most pickups were after 5")

    # 9. statement tier
    if statements:
        t = statement_tier(statements, day)
        if t:
            out.append(t)

    # 11. big ticket ($200K+ asked or taken before)
    bt = big_ticket(events, day)
    if bt:
        out.append(bt["flag"])

    # 12. no docs in, but a big position elsewhere
    nd = no_docs_big_position(events, day)
    if nd:
        out.append(nd["flag"])

    # 10. single voice on a docs-in file that hasn't moved
    if last_docs is not None and (cut - last_docs).days <= SINGLE_VOICE_DAYS:
        moved = any(e.kind == "milestone" and e.data.get("stage") in MOVED_STAGES for e in seen)
        if not moved:
            voices = {str(e.data.get("voice")).split()[0].lower() for e in seen
                      if e.kind == "touch" and e.data.get("voice")
                      and str(e.data.get("voice")).split()[0].lower() not in ("unknown", "?")}
            if len(voices) == 1:
                texts = sum(1 for e in seen if e.kind == "touch" and (
                    (e.data.get("channel") or "").lower() in ("text", "whatsapp")
                    or "TEXT" in levers_mod.levers_for(e.data)))
                who = next(iter(voices)).title()
                out.append(f"SINGLE VOICE: docs in {(cut - last_docs).days}d, only {who} on it, {texts} texts"
                           " - add a second voice / phone / text")
    return out


PRIME_LENDERS = re.compile(r"ondeck|on deck|headway|fundation|intuit|webbank|revenued|rapid|kapitus|fundbox|"
                           r"trupath|newtek|bluevine|paypal|square|quantum|amex|shopify|stripe|parafin|bank loan|insbank|truist|"
                           r"lightstream|citizens|bankwell|sba|credit union", re.I)
_TIER_NOTE = {
    "A": "TIER A prime/credit line: sends right after a draw and shops - be first",
    "B": "TIER B weekly mid-market: sends when cash gets tight - ask month-to-date",
    "C": "TIER C daily stacker: new money ~monthly - time it to a daily dropping off",
    "D": "TIER D no MCA on statements: a first-position file (1 of 6 moved so far)",
}


def statement_tier(statements: list[dict], day: dt.date) -> str | None:
    """A/B/C/D from the lead's statements: lender type, debit frequency,
    funding cadence and NSFs. None when there are no usable statement months."""
    feats = positions_mod.statement_features(statements, day)
    if not feats.get("statement_months"):
        return None
    pos = positions_mod.build_positions(statements, day)
    active = [p for p in pos if p["active"]]
    daily = sum(1 for p in active if p.get("freq") == "daily")
    nsf = feats.get("nsfs_total") or 0
    names = [p.get("lender") or "" for p in pos]
    prime = sum(1 for n in names if PRIME_LENDERS.search(n))
    lumps = sorted(dt.date.fromisoformat(f["on"]) for p in pos if p["kind"] != "LOC"
                   for f in p["fundings"] if f.get("on") and f.get("dated"))
    gaps = [(b - a).days for a, b in zip(lumps, lumps[1:]) if (b - a).days > 0]
    fast = len(lumps) >= 3 and gaps and sorted(gaps)[len(gaps) // 2] < 21
    if names and prime / len(names) >= 0.5 and daily == 0 and nsf < 10:
        tier = "A"
    elif not pos:
        tier = "D"
    elif daily >= 2 or fast or nsf >= 25 or len(active) >= 8:
        tier = "C"
    else:
        tier = "B"
    detail = f" ({len(active)} active, {daily} daily, {nsf} NSF)"
    return _TIER_NOTE[tier] + detail


BIG_MIN = 200_000
_REAL_ESTATE = re.compile(r"propert|\bhome\b|house|\bland\b|apprais|heloc|refi\b|refinanc|mortgage|building|real estate", re.I)
_FUND_WORDS = re.compile(r"fund|took|got|renew|loan|advance|position|offer|approved|need|want|use|looking|capital|"
                         r"injection|project|equipment|inventory|payoff|consolidat|balance|owe", re.I)
_REV_WORDS = re.compile(r"/mo\b|a month|monthly|per month|/yr|a year|per year|annual|revenue|deposits|sales|makes|doing", re.I)


_BIG_MONEY = re.compile(r"\$?\s?(\d{1,3}(?:[.,]\d{1,3})?)\s?(k|million|mil|m|,000)\b", re.I)


def _big_amounts(text: str, need_context: bool) -> list[float]:
    out = []
    for m in _BIG_MONEY.finditer(text or ""):
        x = float(m.group(1).replace(",", ""))
        unit = m.group(2).lower()
        v = x * 1e6 if unit in ("m", "mil", "million") else x * 1e3
        if not (BIG_MIN <= v <= 20e6):
            continue
        near = text[max(0, m.start() - 40):m.end() + 25]
        if re.search(r"a/r|receivable", near, re.I):
            continue                      # money owed to him, not a ticket
        if _REV_WORDS.search(near) and not re.search(r"took|got|renew|funded|wants?|need|use", near, re.I):
            continue                      # a revenue figure, not a ticket
        if need_context and not _FUND_WORDS.search(near):
            continue
        out.append(v)
    return out


_WEEKLY_PAY = re.compile(r"\$?(\d{2,3}(?:\.\d)?)\s?k\s*(?:a\s+week|/\s?wk|per\s+week|weekly)", re.I)
BIG_WEEKLY = 15_000     # ~15K+/wk implies a position of roughly 600K+ (JL ~22-23K/wk on 1M+, Jmh ~43-44K/wk on 1.5M)


def _weekly_pay(text: str) -> float | None:
    """15K+/wk on ONE position. Not payroll / revenue, and not a stacker's
    combined pulls ("15K a week between all advances", "5 positions")."""
    if re.search(r"between all|all (?:the )?advances|all positions|\b[2-9] positions", text or "", re.I):
        return None
    if re.search(r"payroll", text or "", re.I) and not re.search(r"paying", text or "", re.I):
        return None
    if re.search(r"revenue|deposits|sales", text or "", re.I) and not re.search(
            r"paying|payment|pull|debit", text or "", re.I):
        return None
    vals = [float(m.group(1)) * 1e3 for m in _WEEKLY_PAY.finditer(text or "")]
    vals = [v for v in vals if v >= BIG_WEEKLY]
    return max(vals) if vals else None


_LENDER_RAN = re.compile(r"(?:(?:we|victor|max|tony|shaun|nick)\s+got(?:\s+him)?|got\s+him)\s+\$?(\d{1,3}(?:,\d{3})+|\d{3}\s?k)(?:\s+for\s+him)?"
                         r"|approv(?:ed|al)\s+(?:for\s+)?\$?(\d{1,3}(?:,\d{3})+|\d{3}\s?k)", re.I)
_PHONE_OFFER = re.compile(r"offered\s+\$?(\d{1,3}(?:,\d{3})+|\d{3}\s?k)", re.I)


def _amt(x: str) -> float:
    x = x.replace(",", "").replace(" ", "").lower()
    return float(x[:-1]) * 1e3 if x.endswith("k") else float(x)


def _approval(text: str) -> tuple[float, bool] | None:
    """(amount, lender_ran) for an approval / offer of 200K+ in a note, else None.
    lender_ran=False means a broker's phone number ("Max offered 477k"), which
    only counts once statements are in."""
    for rx, ran in ((_LENDER_RAN, True), (_PHONE_OFFER, False)):
        for m in rx.finditer(text or ""):
            g = next(x for x in m.groups() if x)
            near = text[max(0, m.start() - 30):m.start()]
            if re.search(r"if (?:i|we) got|let's say|supposedly", near, re.I):
                continue
            v = _amt(g)
            if v >= BIG_MIN and v <= 20e6:
                return v, ran
    return None


def big_ticket(events: list[lt.Event] | None, day: dt.date) -> dict | None:
    """BIG TICKET: the merchant asked for, or already took, $200K+.
    From the 12/22 big-ticket study: big tickets go to steady revenue on
    long terms (tier A/B), are usually renewals / consolidations (payoff +
    new money), are lost on structure (term, monthly payment, LOC) rather
    than amount, blew up on weak files (our 200K / 150K on stackers both
    went BK), and big talk without statements is often placating.
    Real-estate asks go to the HELOC / commercial lane."""
    if not events:
        return None
    cut = dt.datetime.combine(day, dt.time.min)
    seen = lt.snapshot(events, cut)
    asks, took, re_lane, when = [], [], False, None
    offered, weekly = [], []
    for e in seen:
        if e.kind == "claim":
            t, ct = str(e.data.get("merchant_said") or ""), e.data.get("claim_type")
            if ct in ("NEED", "TIMELINE"):
                a = [] if re.match(r"\s*\(?no\b", t, re.I) else _big_amounts(t, False)   # "no (to $1M...)" = he said no
                if a:
                    asks.append((e.at, max(a), t))
                    w = said_date(t, e.data.get("said_on"))
                    if w and w > day:
                        when = w
            elif ct in ("FUNDED_AMOUNT", "LENDER", "PAID_IN"):
                a = _big_amounts(t, False)
                if a:
                    took.append((e.at, max(a), t))
            if ct in ("NEED", "TIMELINE", "BALANCE") and _big_amounts(t, False) and _REAL_ESTATE.search(t):
                re_lane = True
        elif e.kind == "milestone" and e.data.get("stage") in ("PRIOR_FUNDING",):
            a = _big_amounts(str(e.data.get("evidence") or ""), True)
            if a:
                took.append((e.at, max(a), str(e.data.get("evidence"))))
        elif e.kind == "milestone" and e.data.get("stage") == "OFFER":
            ev = str(e.data.get("evidence") or "")
            t2 = re.search(r"took\s*\$?(\d{3})\s?k", ev, re.I)
            if t2 and int(t2.group(1)) * 1e3 >= BIG_MIN:
                took.append((e.at, int(t2.group(1)) * 1e3, ev))
        if e.kind in ("milestone", "touch"):
            ev = " ".join(str(e.data.get(k) or "") for k in ("evidence", "merchant_said"))
            if e.kind == "milestone" and e.data.get("stage") != "OFFER":
                ev = ""
            amt = _approval(ev)
            # a broker's number on the phone is a pitch, not an offer: it counts only
            # when a lender ran it ("we got $X for him", "approved") or statements were in first
            if amt and (amt[1] or any(x.kind == "statement" or (x.kind == "milestone" and x.data.get("stage") == "DOCS_IN")
                                      for x in seen if x.at <= e.at)):
                offered.append((e.at, amt[0], ev))
        if e.kind in ("touch", "claim"):
            t = " ".join(str(e.data.get(k) or "") for k in ("merchant_said", "evidence", "notes"))
            w = _weekly_pay(t)
            if w:
                weekly.append((e.at, w, t))
    statements = lt.lead_statements(events, cut)
    if statements:
        for p in positions_mod.build_positions(statements, day):
            for f in p.get("fundings") or []:
                if (f.get("amount") or 0) >= BIG_MIN and p.get("kind") != "LOC":
                    took.append((cut, f["amount"], f"{p.get('lender') or 'lender'} on statements"))
    if not asks and not took and not offered and not weekly:
        return None
    parts = []
    if offered:
        parts.append(f"we got him {offered[-1][1] / 1e3:,.0f}K, not taken")
    if weekly:
        parts.append(f"pays ~{max(w[1] for w in weekly) / 1e3:,.0f}K/wk on another position (implies a big ticket)")
    if asks:
        parts.append(f"said {asks[-1][1] / 1e3:,.0f}K" + (f" ({when:%m/%d})" if when else ""))
    if took:
        parts.append(f"took {max(t[1] for t in took) / 1e3:,.0f}K before")
    feats = positions_mod.statement_features(statements, day) if statements else {}
    rev = feats.get("revenue_avg_3m")
    tier = statement_tier(statements, day) if statements else None
    tier_l = tier.split()[1] if tier else None
    state = lt.lead_state(events, cut)
    placater = state["promises_matured"] >= 3 and state["promises_kept_7d"] == 0
    if offered and not took:
        read = "walked on structure, not approval (term / LOC / price): ask what payment and term he would take"
    elif weekly and not asks:
        paid = any(e.kind in ("touch", "claim") and e.at >= weekly[0][0] and re.search(
            r"paid off|pif\b", " ".join(str(e.data.get(k) or "") for k in ("merchant_said", "evidence")), re.I)
            for e in seen)
        read = ("that position is PAID OFF: clean book, he renews when cash tightens - stay on the clock, not off the list"
                if paid else
                "payoff / consolidation window: clock where that position is (50% / paid off) and be there first")
    elif re_lane:
        read = "real estate: HELOC / commercial lane (Victor), not MCA"
    elif not statements:
        read = "UNVERIFIED: statements first (big talk without statements is often placating)"
    elif tier_l == "C" or placater:
        read = "RISK: big number on a " + ("daily stacker" if tier_l == "C" else "placater") + \
               " (our big tickets on weak files went BK)"
    else:
        tier_l = tier_l if tier_l != "D" else "D (no MCA on statements)"
        read = f"fits: tier {tier_l}, real rev {rev / 1e3:,.0f}K/mo" if rev else f"fits: tier {tier_l}"
        read += " - they buy structure (long term / monthly / LOC / payoff), not the number"
    return {"flag": "BIG TICKET: " + ", ".join(parts) + " | " + read,
            "ask": asks[-1][1] if asks else None, "took": max(t[1] for t in took) if took else None,
            "when": when.isoformat() if when else None, "real_estate": re_lane,
            "offered": offered[-1][1] if offered else None,
            "weekly_payment": max(w[1] for w in weekly) if weekly else None,
            "verified": bool(statements), "tier": tier_l, "placater": placater,
            "said": (asks[-1][2] if asks else took[-1][2] if took else offered[-1][2] if offered
                     else weekly[-1][2])[:140]}


_POS_AMT = re.compile(r"(?:took|takes|paid off|got|funded(?: for)?|renewed(?: \w+)? for|borrowed|received|gave (?:them|him)|"
                      r"balance(?: is)?(?: around)?|owes?)\s*(?:\w+\s){0,3}\$?(\d{1,3}(?:,\d{3})+|\d{2,3}(?:\.\d)?\s?k|"
                      r"\d(?:\.\d+)?\s?(?:m|mil|million))\b", re.I)
_POS_NOT = re.compile(r"sba|eidl|bank loan|from the bank|with the bank|home|house|property|mortgage|truck loan|"
                      r"equipment loan|a/r|receivable|revenue|deposits|a month|/mo\b|per month|job|contract|project|bid", re.I)
_PITCH = re.compile(r"if (?:i|we) got|let's say|we got|victor got|got him|offered|offer|approv|supposedly|would you", re.I)
# Money owed TO the merchant ("vendor owes him 130K (lawsuit)", Burton 12/22) is a
# receivable, not a position he carries.
_OWED_TO = re.compile(r"\bowes?\s+(?:him|her|me|us|them)\b|\bowed\b|vendor|customer|client|lawsuit|suing|\bsue[ds]?\b", re.I)
_LENDERS = re.compile(r"(apollo|mulligan|kapitus|forward|itria|world global|ondeck|on deck|fundation|square|spartan|bluevine|"
                      r"libertas|cfg|rowan|fenix|honest|revenued|newtek|capybara|kalamata|one park|litefund|swift|lend bug|"
                      r"swiss|wwfg|pearl|elevate|everest|cloudfund|velocity|headway|rapid|credibly|ocean|byzfunder|vox|"
                      r"parkview|cobalt|paypal|capital source|nitro|expansion|fox funding|thoro)", re.I)
BIG_POSITION_MIN = 100_000


def _pos_amount(g: str) -> float:
    g = g.replace(",", "").replace(" ", "").lower()
    for suf, mu in (("million", 1e6), ("mil", 1e6), ("m", 1e6), ("k", 1e3)):
        if g.endswith(suf):
            return float(g[:-len(suf)]) * mu
    return float(g)


def no_docs_big_position(events: list[lt.Event] | None, day: dt.date) -> dict | None:
    """NO DOCS, BIG POSITION: an open lead with no docs or statements in who
    already carries a big position elsewhere (took / owes 100K+, or 15K+/wk on
    one position). From the 12/22 scan: these are 2nd-5th position plays on a
    big first position, and nothing about them is verified until docs come in.
    Pitches ("if I got you 500K"), lender approvals, SBA / bank / real estate
    and a stacker's combined pulls don't count."""
    if not events:
        return None
    cut = dt.datetime.combine(day, dt.time.min)
    seen = lt.snapshot(events, cut)
    if lt.lead_statements(events, cut):
        return None
    if any(e.kind == "milestone" and e.data.get("stage") in
           ("DOCS_IN", "SUBMITTED", "APPROVED", "CONTRACT_SENT", "SIGNED", "FUNDED", "DEAD",
            "DEFAULT_AFTER_FUNDING", "BANKRUPTCY") for e in seen):
        return None
    if any(e.kind == "touch" and e.data.get("result") == "DOCS_IN" for e in seen):
        return None
    best, weekly, lenders, paid_on, first_pos = None, None, set(), None, None
    for e in seen:
        if e.kind not in ("touch", "claim", "milestone"):
            continue
        t = " ".join(str(e.data.get(k) or "") for k in ("merchant_said", "evidence"))
        if not t.strip():
            continue
        for m in _LENDERS.finditer(t):
            lenders.add(m.group(1).title())
        if (a := _approval(t)) and a[1]:
            return None                     # a lender approval means statements went in somewhere
        w = _weekly_pay(t) if e.kind != "milestone" else None
        if w:
            weekly = (max(w, weekly[0]) if weekly else w, e.at.date())
            first_pos = first_pos or e.at
        for m in _POS_AMT.finditer(t):
            near = t[max(0, m.start() - 30):m.end() + 30]
            clause = re.split(r"[,.;/|]", t[max(0, m.start() - 30):m.start()])[-1] + m.group(0)
            if _PITCH.search(clause) or _OWED_TO.search(clause):
                continue
            if _POS_NOT.search(near) and not _LENDERS.search(near):
                continue
            x = _pos_amount(m.group(1))
            if BIG_POSITION_MIN <= x <= 5e6 and (best is None or x > best[0]):
                best = (x, e.at.date(), near.strip()[:100])
                first_pos = first_pos or e.at
        if first_pos and e.at >= first_pos and re.search(r"paid (?:it )?off|\bpif\b", t, re.I) and not re.search(
                r"(?:will|gonna|going to|plans? to|be)\s*(?:\w+\s){0,2}(?:pif|pay)|pif\s*(?:by\s+)?(?:\w+\s)?\d", t, re.I):
            # a promise to pay off ("will PIF by Dec 15", "PIF 12-15-26 yes") is not a payoff
            paid_on = paid_on or e.at.date()
    if not best and not weekly:
        return None
    parts = []
    if best:
        parts.append(f"took/owes {best[0] / 1e3:,.0f}K ({best[1]:%m/%d})")
    if weekly:
        parts.append(f"pays ~{weekly[0] / 1e3:,.0f}K/wk")
    if lenders:
        parts.append("/".join(sorted(lenders)[:3]))
    read = ("paid off: clean book, renewal window - docs now set the clock" if paid_on else
            "no statements: get docs in - they show real revenue, what each position pulls and when it hits 50%")
    return {"flag": "NO DOCS, BIG POSITION: " + ", ".join(parts) + " | " + read,
            "size": best[0] if best else None, "weekly": weekly[0] if weekly else None,
            "lenders": sorted(lenders), "paid_off_on": paid_on.isoformat() if paid_on else None,
            "said": best[2] if best else None}


def flags_text(events: list[lt.Event] | None, day: dt.date) -> str:
    return " | ".join(flags_for(events, day))
