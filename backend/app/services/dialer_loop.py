"""Closes the loop between SignalWire, the company dialer and the brain.

Four gaps this closes (docs/closed_loop.md, section 4, priority 1):

1. CROSS-DIALER BLOCK. SignalWire used to know only its own do-not-call
   history. Now a SignalWire queue skips:
     - any lead the company dialer (any line that isn't SignalWire) touched
       in the last `dialer_cross_block_days` days, read from the Touch Log
       mirror (FloorTouchEvent), matched by lead, calendar event or phone;
     - any purchased-list candidate already in our book (Master Log name or
       phone): the company dialer keeps him;
     - any number on the company dialer's do-not-call export
       (`dialer_company_dnc_path`, a CSV / text file of numbers on the server).
2. QUEUE = BRAIN, WITH A CONTROL. The queue is dialed in the brain's order
   (score), except a deterministic `explore` share (default 15%) drawn at
   random from the WHOLE pool and spread evenly through the queue. Those
   random calls are the control that proves whether the ranking adds docs.
3. FROZEN PREDICTION. Each call carries the tier (A-D by score quartile of
   that day's pool), the reason, and whether it was an explore call, stored
   on the attempt when it is placed -- before any outcome exists.
4. LOGGED LIKE EVERY OTHER TOUCH. Each finished SignalWire call is appended
   to the Touch Log (A-O only; never P or Q) with Line = SignalWire, and a
   candidate a rep advances gets a Deal History LEAD_CREATED row with Lead
   Source = the list it came from. That is what lets the brain grade the
   tiers, the triggers and the two dialers against each other.

Nothing here calls, texts or emails anyone. The Touch Log Result written for
a SignalWire call is the mechanical call outcome only (no answer / short
pickup / conversation-length call); the rep's own calendar note stays the
human record.
"""

from __future__ import annotations

import csv
import hashlib
import logging
import re
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models.enums import DialerDisposition
from app.models.orm import DialerCallAttempt, DialerCampaign, FloorTouchEvent, MasterLogEntry, SiloCandidate

logger = logging.getLogger("brainboard.dialer_loop")
FLOOR_TZ = ZoneInfo("America/New_York")
LINE = "SignalWire"
SOURCE = "signalwire"
FINAL = {"completed", "no-answer", "busy", "failed", "canceled"}
CONVERSATION_SECONDS = 60
HANGUP_SECONDS = 20


def last10(phone) -> str | None:
    d = re.sub(r"\D", "", str(phone or ""))
    return d[-10:] if len(d) >= 10 else None


def norm_name(name) -> str:
    s = re.sub(r"[^a-z0-9 ]", " ", str(name or "").lower())
    drop = {"llc", "inc", "corp", "corporation", "co", "the", "ltd", "pllc", "pc", "dba", "and", "of"}
    return " ".join(w for w in s.split() if w not in drop)


# ---------------------------------------------------------------- 1. blocks
def company_dialer_recent(db: Session, days: int | None = None, today: date | None = None) -> dict:
    """Leads the company dialer touched recently -> {"lead_uids", "event_ids", "phones", "names"}."""
    days = get_settings().dialer_cross_block_days if days is None else days
    since = (today or datetime.now(FLOOR_TZ).date()) - timedelta(days=days)
    rows = db.execute(
        select(FloorTouchEvent.lead_uid, FloorTouchEvent.calendar_event_id, FloorTouchEvent.lead_name)
        .where(FloorTouchEvent.occurred_on >= since)
        .where(or_(FloorTouchEvent.line.is_(None), ~FloorTouchEvent.line.ilike(f"%{LINE}%")))
        .where(or_(FloorTouchEvent.source.is_(None), FloorTouchEvent.source != SOURCE))
    ).all()
    out = {"lead_uids": set(), "event_ids": set(), "phones": set(), "names": set()}
    for lead_uid, event_id, name in rows:
        if lead_uid:
            out["lead_uids"].add(lead_uid)
        if event_id:
            out["event_ids"].add(event_id.strip())
        if name:
            out["names"].add(norm_name(name))
    if out["lead_uids"] or out["event_ids"]:
        entries = db.execute(
            select(MasterLogEntry.lead_uid, MasterLogEntry.phone).where(
                or_(MasterLogEntry.lead_uid.in_(out["lead_uids"] or [None]),
                    MasterLogEntry.calendar_event_id.in_(out["event_ids"] or [""]))
            )
        ).all()
        for lead_uid, phone in entries:
            out["lead_uids"].add(lead_uid)
            if last10(phone):
                out["phones"].add(last10(phone))
    return out


def book_index(db: Session) -> dict:
    rows = db.execute(select(MasterLogEntry.business_name, MasterLogEntry.phone)).all()
    return {"names": {norm_name(n) for n, _ in rows if n}, "phones": {last10(p) for _, p in rows if last10(p)}}


def company_dnc(path: str | None = None) -> set[str]:
    path = path if path is not None else get_settings().dialer_company_dnc_path
    if not path:
        return set()
    try:
        with open(path, newline="") as f:
            return {n for row in csv.reader(f) for cell in row if (n := last10(cell))}
    except OSError:
        logger.warning("company do-not-call file %s not readable; SignalWire will not dial until it is", path)
        raise


def blocked(entry, recent: dict, book: dict, dnc: set[str]) -> str | None:
    """Why this queue entry must not be dialed by SignalWire, or None."""
    ph = last10(entry.to_number)
    if ph and ph in dnc:
        return "company do-not-call"
    if entry.entity_uid in recent["lead_uids"] or (ph and ph in recent["phones"]):
        return "company dialer touched him recently"
    if entry.lead_source == "silo_candidate":
        if (ph and ph in book["phones"]) or norm_name(entry.company_name) in book["names"]:
            return "already in our book"
        if norm_name(entry.company_name) in recent["names"]:
            return "company dialer touched him recently"
    return None


# ------------------------------------------------------- 2. order + control
def _h(uid, day: date, salt: str = "") -> float:
    return int(hashlib.sha256(f"{uid}|{day.isoformat()}|{salt}".encode()).hexdigest()[:12], 16) / 16 ** 12


def order_with_explore(entries: list, fraction: float, day: date | None = None) -> list:
    """entries arrive ranked best-first. Marks tier A-D by rank quartile,
    pulls a random `fraction` of the whole pool as explore calls, and
    spreads them evenly through the ranked queue. Deterministic per day."""
    day = day or datetime.now(FLOOR_TZ).date()
    n = len(entries)
    for i, e in enumerate(entries):
        e.tier = "ABCD"[min(3, 4 * i // n)] if n else None
    if not n or fraction <= 0:
        return entries
    explore = [e for e in entries if _h(e.entity_uid, day) < fraction]
    explore.sort(key=lambda e: _h(e.entity_uid, day, "order"))
    ranked = [e for e in entries if _h(e.entity_uid, day) >= fraction]
    for e in explore:
        e.explore = True
    out, step = [], max(1, round(1 / fraction))
    while ranked or explore:
        out.extend(ranked[: step - 1])
        ranked = ranked[step - 1:]
        if explore:
            out.append(explore.pop(0))
    return out


def apply(db: Session, campaign: DialerCampaign, entries: list) -> list:
    """Cross-dialer block, then brain order with the explore control."""
    filt = campaign.lead_filter or {}
    if filt.get("cross_dialer_block", True):
        settings = get_settings()
        if settings.dialer_require_company_dnc and not settings.dialer_company_dnc_path:
            # Fail closed: until the company dialer's do-not-call list is
            # merged, SignalWire has nobody it may safely dial.
            logger.warning("SignalWire queue empty: dialer_company_dnc_path is not set (company do-not-call list)")
            return []
        recent, book, dnc = company_dialer_recent(db), book_index(db), company_dnc()
        kept = []
        for e in entries:
            if not blocked(e, recent, book, dnc):
                kept.append(e)
        entries = kept
    return order_with_explore(entries, float(filt.get("explore", get_settings().dialer_explore_fraction)))


# ------------------------------------------------------------- 4. logging
def map_result(status: str, duration) -> str:
    if status in ("no-answer", "busy", "canceled"):
        return "NA"
    if status == "failed":
        return "FAILED"
    secs = float(duration or 0)
    if secs >= CONVERSATION_SECONDS:
        return "CONTACT"
    if secs < HANGUP_SECONDS:
        return "HANGUP"
    return "PICKUP"


def touch_row(attempt: DialerCallAttempt, lead_name: str, event_id: str, campaign_name: str) -> list:
    when = (attempt.placed_at or attempt.created_at).astimezone(FLOOR_TZ)
    status = attempt.status.value if hasattr(attempt.status, "value") else str(attempt.status)
    tier = (attempt.queue_tier or "-") + (" explore" if attempt.explore else "")
    evidence = (f"SignalWire call ...{(attempt.signalwire_call_sid or '')[-6:]} {status} "
                f"{int(float(attempt.duration_seconds or 0))}s; campaign {campaign_name}; tier {tier}"
                + (f"; why: {attempt.queue_reason}" if attempt.queue_reason else ""))
    return [when.strftime("%Y-%m-%d"), when.strftime("%H:%M"), lead_name, event_id, "", LINE, "", "Call",
            map_result(status, attempt.duration_seconds), "", "", "", "", evidence[:480], SOURCE]


def _names(db: Session, attempt: DialerCallAttempt) -> tuple[str, str, str | None]:
    """(lead name, event id or candidate id, lead source for Deal History)."""
    if attempt.lead_uid:
        entry = db.get(MasterLogEntry, attempt.lead_uid)
        if entry:
            return entry.business_name, entry.calendar_event_id or str(entry.lead_uid), None
    if attempt.silo_candidate_uid:
        cand = db.get(SiloCandidate, attempt.silo_candidate_uid)
        if cand:
            src = cand.silo.value if hasattr(cand.silo, "value") else str(cand.silo)
            return cand.company_name, f"silo:{cand.candidate_uid}", src
    return attempt.to_number, "", None


def pending_touch_rows(db: Session, limit: int = 200) -> list[DialerCallAttempt]:
    return db.execute(
        select(DialerCallAttempt)
        .where(DialerCallAttempt.placed_at.is_not(None), DialerCallAttempt.touch_logged_at.is_(None),
               DialerCallAttempt.campaign_id.is_not(None))
        .order_by(DialerCallAttempt.placed_at).limit(limit)
    ).scalars().all()


def sweep(db: Session, service=None) -> dict:
    """Append finished SignalWire calls to the Touch Log, and LEAD_CREATED
    rows (with Lead Source) to Deal History for advanced candidates."""
    settings = get_settings()
    sheet_id = settings.floor_ledger_sheet_id or settings.google_master_log_sheet_id
    result = {"touch_rows": 0, "lead_sources": 0}
    if not sheet_id:
        return result
    if service is None:
        from app.services.google import auth
        if not auth.is_configured():
            return result
        service = auth.sheets_service()
    rows, done = [], []
    for a in pending_touch_rows(db):
        status = a.status.value if hasattr(a.status, "value") else str(a.status)
        if status not in FINAL:
            continue
        name, event_id, _ = _names(db, a)
        camp = db.get(DialerCampaign, a.campaign_id)
        rows.append(touch_row(a, name, event_id, camp.name if camp else ""))
        done.append(a)
    if rows:
        service.spreadsheets().values().append(
            spreadsheetId=sheet_id, range=f"'{settings.floor_touch_log_tab}'!A:O",
            valueInputOption="USER_ENTERED", insertDataOption="INSERT_ROWS", body={"values": rows},
        ).execute()
        now = datetime.now(timezone.utc)
        for a in done:
            a.touch_logged_at = now
        db.commit()
        result["touch_rows"] = len(rows)

    advanced = db.execute(
        select(DialerCallAttempt).where(
            DialerCallAttempt.silo_candidate_uid.is_not(None),
            DialerCallAttempt.disposition == DialerDisposition.ADVANCE,
            DialerCallAttempt.lead_source_logged_at.is_(None),
        )
    ).scalars().all()
    dh = []
    for a in advanced:
        cand = db.get(SiloCandidate, a.silo_candidate_uid)
        if not cand or not cand.converted_lead_uid:
            continue
        entry = db.get(MasterLogEntry, cand.converted_lead_uid)
        _, _, src = _names(db, a)
        day = datetime.now(FLOOR_TZ).strftime("%Y-%m-%d")
        dh.append([day, entry.business_name if entry else cand.company_name, str(cand.converted_lead_uid),
                   "LEAD_CREATED", "", src or "", f"advanced off SignalWire ({LINE}), tier {a.queue_tier or '-'}", ""])
        a.lead_source_logged_at = datetime.now(timezone.utc)
    if dh:
        service.spreadsheets().values().append(
            spreadsheetId=sheet_id, range=f"'{settings.floor_deal_history_tab}'!A:H",
            valueInputOption="USER_ENTERED", insertDataOption="INSERT_ROWS", body={"values": dh},
        ).execute()
        db.commit()
        result["lead_sources"] = len(dh)
    return result
