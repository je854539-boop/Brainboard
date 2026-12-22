"""One timeline per merchant, built from every mirrored ledger tab.

Why: every model so far reads one tab at a time. A quant model needs the
whole story of a lead in order -- each touch, color move, stage tag,
lender answer, merchant claim and statement month -- and needs to see it
exactly as it stood at the moment a decision was made. `snapshot(t)`
gives that cut, so no feature can peek at something that happened later
(leakage is the usual reason a model looks great in a back-test and then
fails live).

Pure functions over plain dicts (floor_ledger.load_all output, or a
parsed Sheet export), so the same code runs offline and in the app.

Event kinds and their time:
  touch      Touch Log row          occurred_on + occurred_time
  color      Color Log row          seen_at            (matched by lead name)
  milestone  Deal History row       occurred_on
  lender     Lender Response row    occurred_on
  claim      Said vs Real row       said_on            (verdict known from verified_on)
  statement  Statement Math row     first day of the NEXT month, the
                                    earliest the month could be read
"""

from __future__ import annotations

import datetime as dt
import re
from collections import defaultdict
from dataclasses import dataclass, field

from app.services import positions as positions_mod
from app.services import text_signals

DEAD_COLORS = {"tomato", "graphite"}
DOCS_STAGES = {"DOCS_IN", "APP_IN"}
CLOSED_STAGES = {"FUNDED", "LOST", "PRIOR_FUNDING", "DECLINED", "DEAD"}
PICKUP = {"CONTACT", "HANGUP", "DOCS_PROMISED", "DOCS_IN"}
CONVERSATION = {"CONTACT", "DOCS_PROMISED", "DOCS_IN"}
CALLS = PICKUP | {"NA", "VM", "AI_SCREENER", "RANG_NO_PICKUP", "BAD_NUMBER"}
# Said vs Real verdicts. Facts (revenue, balance, positions...) feed the
# honesty score; promise verdicts feed promise-keeping. Both only count
# once verified (verified_on before the snapshot), so neither leaks.
FALSE_VERDICTS = {"FALSE", "OVERSTATED", "UNDERSTATED", "INACCURATE", "MISLEADING", "CONTRADICTED", "WRONG"}
TRUE_VERDICTS = {"TRUE", "ACCURATE", "CONFIRMED", "CONSISTENT", "MATCH"}
HALF_VERDICTS = {"PARTIAL", "PARTLY_TRUE"}
PROMISE_KEPT_VERDICTS = {"KEPT_PROMISE", "KEPT"}
PROMISE_BROKEN_VERDICTS = {"BROKEN_PROMISE", "BROKEN"}


@dataclass(order=True)
class Event:
    at: dt.datetime
    order: int                       # tie-break: sheet row within a kind
    kind: str = field(compare=False)
    data: dict = field(compare=False, repr=False)


_PHONE = re.compile(r"\(?\d{3}\)?[\s.-]*\d{3}[\s.-]*\d{4}")
_PREFIX = re.compile(r"^(follow ?up|f/u|new lead)\s*:\s*", re.I)


_LIVE_SOURCES = ("sync", "daily backfill", "scan", "per jose", "seb request")


def _live_source(source: str | None) -> bool:
    src = (source or "").lower()
    return any(k in src for k in _LIVE_SOURCES)


def _norm_name(name: str | None) -> str:
    """'FOLLOW UP: Quinta Services LLC (580) 651-9295 | x' -> 'quinta services llc'."""
    text = _PREFIX.sub("", (name or "").strip())
    text = _PHONE.sub(" ", text.split("|")[0])
    text = re.sub(r"\(\s*\)|[^a-z0-9&' ]", " ", text.lower())
    return " ".join(text.split())


_SUFFIX = {"llc", "inc", "corp", "corporation", "co", "the", "ltd", "pllc", "pc", "dba", "and", "&", "of"}


def _loose_names(name: str | None) -> list[frozenset]:
    """Token sets for a name and each alias in parentheses or after '-',
    minus LLC / Inc / The: 'Gig Companies (NMG Enterprises Inc)' ->
    {gig, companies}, {nmg, enterprises}. Used only when the exact name
    finds nothing."""
    raw = _PREFIX.sub("", (name or "").strip()).split("|")[0]
    raw = _PHONE.sub(" ", raw)
    parts = [raw] + re.findall(r"\(([^)]*)\)", raw)
    parts[0] = re.sub(r"\([^)]*\)", " ", parts[0])
    parts += [x for x in re.split(r"\s-\s|-(?=[a-z])", parts[0].lower()) if x.strip()][1:]
    parts[0] = re.split(r"\s-\s|-(?=[a-zA-Z])", parts[0])[0]
    out = []
    for p_ in parts:
        toks = frozenset(t for t in re.sub(r"[^a-z0-9 ]", " ", p_.lower()).split() if t not in _SUFFIX)
        if toks:
            out.append(toks)
    return out


def _loose_match(a: frozenset, b: frozenset) -> bool:
    small, big = (a, b) if len(a) <= len(b) else (b, a)
    if not small <= big:
        return False
    return len(small) >= 2 or (len(small) == 1 and len(next(iter(small))) >= 6 and len(big) <= 2)


_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)


def _uuid_in(text: str | None) -> str | None:
    m = _UUID.search(text or "")
    return m.group(0).lower() if m else None


def _key(item: dict) -> str:
    return (item.get("calendar_event_id") or "").strip() or "name:" + _norm_name(item.get("lead_name"))


def _at(day: dt.date | dt.datetime | None, hhmm: str | None = None) -> dt.datetime | None:
    if day is None:
        return None
    if isinstance(day, dt.datetime):
        return day
    if hhmm:
        try:
            h, m = (int(x) for x in hhmm.split(":")[:2])
            return dt.datetime.combine(day, dt.time(h, m))
        except ValueError:
            pass
    # unknown time: end of day, so a same-day snapshot never sees it early
    return dt.datetime.combine(day, dt.time(23, 59))


def _next_month(day: dt.date) -> dt.date:
    return (day.replace(day=28) + dt.timedelta(days=4)).replace(day=1)


def _read_date(source: str | None) -> dt.date | None:
    """Statement Math P is 'file.pdf / 2026-11-24': the day it was read."""
    m = re.search(r"(\d{4}-\d{2}-\d{2})\s*$", source or "")
    if m:
        try:
            return dt.date.fromisoformat(m.group(1))
        except ValueError:
            return None
    return None


def build_timelines(ledger: dict[str, list[dict]]) -> dict[str, list[Event]]:
    """lead key (calendar event id, else 'name:<lead>') -> events in time order.

    The Touch Log is the spine: its event ids are calendar ids. Other tabs
    are filed under their event id when the Touch Log knows it, otherwise
    by lead name (Deal History column C often holds a lead UUID, and the
    Color Log has no id at all), otherwise under their own key."""
    timelines: dict[str, list[Event]] = defaultdict(list)
    touch_keys: set[str] = set()
    name_to_keys: dict[str, set[str]] = defaultdict(set)
    for t in ledger.get("touches", []):
        k = _key(t)
        if not k.startswith("name:"):
            touch_keys.add(k)
            name_to_keys[_norm_name(t.get("lead_name"))].add(k)
    for t in ledger.get("touches", []):        # leads the Touch Log only knows by name
        n = _norm_name(t.get("lead_name"))
        if _key(t).startswith("name:") and n and n not in name_to_keys:
            name_to_keys[n].add("name:" + n)
    for m in ledger.get("milestones", []):     # leads only Deal History knows (no touches)
        n = _norm_name(m.get("lead_name"))
        if n and n not in name_to_keys:
            name_to_keys[n].add(_key(m))

    loose_index = [(toks, n) for n in name_to_keys for toks in _loose_names(n)]

    def loose_keys(name: str | None) -> set[str]:
        variants = _loose_names(name)
        for mine in variants[1:] + variants[:1]:     # legal name in (parens) first
            best: dict[str, int] = {}
            for toks, n in loose_index:
                if _loose_match(mine, toks):
                    best[n] = max(best.get(n, 0), len(mine & toks))
            if best:
                top = max(best.values())
                hits = [n for n, v in best.items() if v == top]
                if len(hits) == 1:               # only an unambiguous match
                    return name_to_keys[hits[0]]
        return set()

    uuid_keys: dict[str, set[str]] = {}         # lead UUID (Drive folder "Name | UUID", Deal History C) -> lead keys

    def keys_for(item: dict) -> set[str]:
        k = _key(item)
        if k in touch_keys:
            return {k}
        u = _uuid_in(item.get("calendar_event_id")) or _uuid_in(item.get("drive_folder"))
        if u and u in uuid_keys:
            return uuid_keys[u]
        by_name = name_to_keys.get(_norm_name(item.get("lead_name"))) or loose_keys(item.get("lead_name"))
        if by_name:
            return by_name
        return {k if not k.startswith("name:") else "name:" + _norm_name(item.get("lead_name"))}

    for m in ledger.get("milestones", []):
        u = _uuid_in(m.get("calendar_event_id"))
        if u and u not in uuid_keys:
            uuid_keys[u] = keys_for(m)

    def add(kind: str, item: dict, at: dt.datetime | None, via_spine: bool = True):
        if at is None:
            return
        for k in (keys_for(item) if via_spine else {_key(item)}):
            timelines[k].append(Event(at, item.get("sheet_row") or 0, kind, item))

    for t in ledger.get("touches", []):
        add("touch", t, _at(t.get("occurred_on"), t.get("occurred_time")), via_spine=False)
    for m in ledger.get("milestones", []):
        add("milestone", m, _at(m.get("occurred_on")))
    for r in ledger.get("lender_responses", []):
        add("lender", r, _at(r.get("occurred_on")))
    for c in ledger.get("claims", []):
        add("claim", c, _at(c.get("said_on")))
    for s_ in ledger.get("statements", []):
        month = s_.get("month")
        if not month:
            continue
        # known no earlier than the month closing AND the day we read it
        avail = max(filter(None, (_next_month(month), _read_date(s_.get("source")))))
        add("statement", s_, _at(avail))
    for c in ledger.get("color_moves", []):
        add("color", c, _at(c.get("seen_at")))

    for events in timelines.values():
        events.sort()
    return dict(timelines)


def snapshot(events: list[Event], as_of: dt.datetime) -> list[Event]:
    """Everything known strictly before `as_of`."""
    return [e for e in events if e.at < as_of]


def _claim_verdict_known(e: Event, as_of: dt.datetime) -> str | None:
    verdict = (e.data.get("verdict") or "").upper()
    verified = e.data.get("verified_on")
    if not verdict or verified is None or _at(verified) >= as_of:
        return None
    return verdict


def lead_state(events: list[Event], as_of: dt.datetime | None = None) -> dict:
    """Point-in-time summary of one lead: what a model may use at `as_of`
    (default: everything). Every field is computed only from events before
    the cut, including claim verdicts (counted only once verified)."""
    as_of = as_of or dt.datetime.max
    seen = snapshot(events, as_of)
    touches = [e.data for e in seen if e.kind == "touch"]
    calls = [t for t in touches if t.get("result") in CALLS]
    pickups = [t for t in calls if t.get("result") in PICKUP]
    convos = [t for t in touches if t.get("result") in CONVERSATION]
    promises = [e for e in seen if e.kind == "touch" and e.data.get("result") == "DOCS_PROMISED"]
    stages = [e.data.get("stage") for e in seen if e.kind == "milestone" and e.data.get("stage")]
    docs_dates = sorted(
        e.at.date() for e in seen
        if (e.kind == "touch" and e.data.get("result") == "DOCS_IN")
        or (e.kind == "milestone" and e.data.get("stage") in DOCS_STAGES)
        or (e.kind == "color" and (e.data.get("stage") or "").lower().startswith("docs in"))
    )
    colors = [e for e in seen if e.kind == "color"]
    last_color = (colors[-1].data.get("new_color") or "") if colors else None
    # Touch Log column M is the event color when the row was written. Only
    # rows written live carry the color AT THE TIME; "backfill" rows were
    # written weeks later with the then-current color, which would leak.
    live_colors = [e for e in seen if e.kind == "touch" and e.data.get("color_at_time")
                   and _live_source(e.data.get("source"))]
    if live_colors and (not colors or live_colors[-1].at > colors[-1].at):
        last_color = live_colors[-1].data.get("color_at_time")
    claims = [e for e in seen if e.kind == "claim"]
    verdicts = [v for v in (_claim_verdict_known(e, as_of) for e in claims) if v]
    false_n = sum(v in FALSE_VERDICTS for v in verdicts) + 0.5 * sum(v in HALF_VERDICTS for v in verdicts)
    true_n = sum(v in TRUE_VERDICTS for v in verdicts) + 0.5 * sum(v in HALF_VERDICTS for v in verdicts)
    p_kept = sum(v in PROMISE_KEPT_VERDICTS for v in verdicts)
    p_broken = sum(v in PROMISE_BROKEN_VERDICTS for v in verdicts)
    statements = sorted((e.data for e in seen if e.kind == "statement"), key=lambda s: s.get("month") or dt.date.min)
    revenues = [float(s["revenue"]) for s in statements if s.get("revenue") is not None]
    lender = [e.data for e in seen if e.kind == "lender"]
    voices = sorted({(t.get("voice") or "").strip() for t in touches if t.get("voice")})
    angles = [t.get("angle") for t in convos if t.get("angle")]
    first = seen[0].at if seen else None
    convo_events = [e for e in seen if e.kind == "touch" and e.data.get("result") in CONVERSATION]
    call_events = [e for e in seen if e.kind == "touch" and e.data.get("result") in CALLS]
    last_touch = max((e.at for e in seen if e.kind == "touch"), default=None)
    ref = as_of if as_of != dt.datetime.max else (seen[-1].at if seen else None)

    # A promise is kept when docs land within 7 days of it. It is "matured"
    # (countable) once kept or once 7 days have passed; younger open
    # promises are neither kept nor broken yet.
    kept = matured = 0
    for p in promises:
        day = p.at.date()
        hit = any(0 <= (d - day).days <= 7 for d in docs_dates)
        kept += hit
        matured += hit or (ref is not None and (ref.date() - day).days >= 7)

    return {
        "events": len(seen),
        "first_seen": first.isoformat() if first else None,
        "days_known": (ref - first).days if first and ref else None,
        "days_since_last_touch": (ref - last_touch).days if last_touch and ref else None,
        "calls": len(calls),
        "pickups": len(pickups),
        "pickup_rate": round(len(pickups) / len(calls), 3) if calls else None,
        "conversations": len(convos),
        "hangups": sum(t.get("result") == "HANGUP" for t in calls),
        "voices": voices,
        "handoffs": sum(bool(t.get("handoff_chain")) for t in touches),
        "docs_promised": len(promises),
        "promises_matured": matured,
        "promises_kept_7d": kept,
        "docs_ever": bool(docs_dates),
        "last_docs_on": docs_dates[-1].isoformat() if docs_dates else None,
        "stages": sorted(set(stages)),
        "closed": bool(set(stages) & CLOSED_STAGES),
        "last_color": last_color,
        # revisit date on the latest Color Log move ("call back on ..."), if any
        "revisit_on": (rv.isoformat() if (rv := (colors[-1].data.get("revisit_on") if colors else None))
                       and hasattr(rv, "isoformat") else None),
        "dead_color": (last_color or "").lower() in DEAD_COLORS,
        "color_moves": len(colors),
        "claims": len(claims),
        "claims_verified": len(verdicts),
        "claims_false": false_n,
        "claims_true": true_n,
        # Laplace-smoothed share of verified FACT claims that held up (0.5 = no evidence yet)
        "honesty": round((true_n + 1) / (true_n + false_n + 2), 3),
        "claim_promises_kept": p_kept,
        "claim_promises_broken": p_broken,
        "statement_months": len(statements),
        "revenue_avg": round(sum(revenues) / len(revenues), 2) if revenues else None,
        "revenue_last": revenues[-1] if revenues else None,
        "revenue_trend": round((revenues[-1] - revenues[0]) / abs(revenues[0]), 3)
        if len(revenues) >= 2 and revenues[0] else None,
        "nsfs_total": sum(int(s.get("nsfs") or 0) for s in statements),
        "lender_events": len(lender),
        "offers": sum((r.get("stage") or "") in ("OFFER", "APPROVED") for r in lender),
        "declines": sum((r.get("stage") or "") == "DECLINED" for r in lender),
        "angles": angles,
        "last_result": call_events[-1].data.get("result") if call_events else None,
        "days_since_last_conversation": (ref - convo_events[-1].at).days if convo_events and ref else None,
        "calls_7d": sum(1 for e in call_events if ref and (ref - e.at).days < 7),
        "conversations_14d": sum(1 for e in convo_events if ref and (ref - e.at).days < 14),
        # phase 2: positions, burden, stacking, % paid -- from statements known before the cut
        "statement": positions_mod.statement_features(statements, ref.date()) if statements and ref else None,
        # phase 4: what he said, tagged (merchant words + rep's note line), known before the cut
        "text": text_signals.text_state(touches, ref),
    }


def lead_statements(events: list[Event], as_of: dt.datetime | None = None) -> list[dict]:
    """Statement Math months known before the cut (default: all)."""
    seen = snapshot(events, as_of) if as_of else events
    return [e.data for e in seen if e.kind == "statement"]


def event_view(e: Event) -> dict:
    """Compact JSON-safe view for the API."""
    d = e.data
    detail = {
        "touch": lambda: {k: d.get(k) for k in ("voice", "line", "alias", "result", "handoff_chain", "angle", "promise_due")},
        "color": lambda: {k: d.get(k) for k in ("old_color", "new_color", "stage", "reason")},
        "milestone": lambda: {k: d.get(k) for k in ("stage", "worked_by")},
        "lender": lambda: {k: d.get(k) for k in ("stage", "lender", "amount", "factor", "term", "declined_by", "decline_reason")},
        "claim": lambda: {k: d.get(k) for k in ("claim_type", "merchant_said", "said_to", "real", "verdict")},
        "statement": lambda: {"month": d["month"].isoformat() if d.get("month") else None,
                              **{k: (float(d[k]) if d.get(k) is not None else None)
                                 for k in ("deposits", "revenue", "avg_balance", "low_balance")},
                              "nsfs": d.get("nsfs")},
    }[e.kind]()
    return {"at": e.at.isoformat(), "kind": e.kind, **detail}
