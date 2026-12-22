"""Floor ledger ingest: Touch Log / Color Log / Deal History / Lender
Response tabs -> Postgres (read-only mirror).

Why this exists: until now the Brain only learned from Master Log rows and
one label per lead (FUNDED vs dead) -- ~25 funded deals, so it could not
learn much. The floor's spreadsheet already records every attempt (Touch
Log, ~2.9K rows), every color move (Color Log), every stage tag (Deal
History) and every lender answer (Lender Response). Those carry
thousands of small outcomes -- did they pick up, did the call go
anywhere, did promised docs actually arrive -- which is what
services/step_brain.py learns from.

Design rules:
  * The Sheet stays the source of truth. Each pull is a full replace per
    tab inside one transaction, so edits/deletes on the Sheet flow through
    and nothing here ever writes back to the Sheet.
  * Parsers are pure functions over the raw row lists the Sheets API
    returns (FORMATTED_VALUE), so they are testable offline against an
    exported copy of the tabs (scripts/backtest_step_models.py does that).
  * Masked identifiers only: these tabs never hold SSN/DOB/account
    numbers by floor rule, and nothing here adds them.
"""

from __future__ import annotations

import datetime as dt
import logging
import re

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models.orm import (
    FloorClaim,
    FloorColorMove,
    FloorDealMilestone,
    FloorLenderResponse,
    FloorStatementMonth,
    FloorTouchEvent,
    MasterLogEntry,
)

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Result vocabulary. The Touch Log uses uppercase codes; older rows had a
# few mixed-case spellings (normalized on the Sheet 12/21/26, but keep the
# mapping so an un-normalized export parses the same way).
# ---------------------------------------------------------------------------

RESULT_ALIASES = {
    "CONTACT": "CONTACT",
    "HUNG_UP": "HANGUP",
    "HANG_UP": "HANGUP",
    "HANGUP": "HANGUP",
    "NO_ANSWER": "NA",
    "NA": "NA",
    "RANG_NO_PICKUP": "RANG_NO_PICKUP",
    "DOCS_SENT": "DOCS_IN",
    "DOCS_IN": "DOCS_IN",
    "DOCS_PROMISED": "DOCS_PROMISED",
    "VM": "VM",
    "VOICEMAIL": "VM",
    "TEXT": "TEXT",
    "EMAIL": "EMAIL",
    "AI_SCREENER": "AI_SCREENER",
    "BAD_NUMBER": "BAD_NUMBER",
}


def normalize_result(value: str | None) -> str | None:
    if not value:
        return None
    key = re.sub(r"[\s\-]+", "_", value.strip()).upper()
    return RESULT_ALIASES.get(key, key[:32])


# ---------------------------------------------------------------------------
# Cell parsers
# ---------------------------------------------------------------------------

_DATE_FORMATS = ("%Y-%m-%d", "%m/%d/%Y", "%m/%d/%y", "%Y/%m/%d")
_DATETIME_FORMATS = (
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%d %H:%M",
    "%m/%d/%Y %H:%M:%S",
    "%m/%d/%Y %H:%M",
    "%m/%d/%y %H:%M",
    "%m/%d/%Y %I:%M %p",
    "%m/%d/%y %I:%M %p",
)
_SHEETS_EPOCH = dt.date(1899, 12, 30)


def parse_date(value) -> dt.date | None:
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return _SHEETS_EPOCH + dt.timedelta(days=int(value))
    text = str(value).strip()
    if not text:
        return None
    if re.fullmatch(r"\d{5}(\.\d+)?", text):  # unformatted serial
        return _SHEETS_EPOCH + dt.timedelta(days=int(float(text)))
    head = text.split(" ")[0]
    for fmt in _DATE_FORMATS:
        try:
            return dt.datetime.strptime(head, fmt).date()
        except ValueError:
            continue
    return None


def parse_datetime(value) -> dt.datetime | None:
    if value is None or value == "":
        return None
    text = str(value).strip()
    for fmt in _DATETIME_FORMATS:
        try:
            return dt.datetime.strptime(text, fmt)
        except ValueError:
            continue
    d = parse_date(text)
    return dt.datetime.combine(d, dt.time()) if d else None


def parse_time(value) -> str | None:
    """'13:00', '9:30', '9:30 AM', '1:05:00 PM' -> 'HH:MM' (24h). Anything
    else (blank, 'AM', a promised time written in words) -> None."""
    if value is None:
        return None
    text = str(value).strip().upper()
    m = re.fullmatch(r"(\d{1,2}):(\d{2})(?::\d{2})?\s*(AM|PM)?", text)
    if not m:
        return None
    hour, minute, ampm = int(m.group(1)), int(m.group(2)), m.group(3)
    if ampm == "PM" and hour < 12:
        hour += 12
    if ampm == "AM" and hour == 12:
        hour = 0
    if hour > 23 or minute > 59:
        return None
    return f"{hour:02d}:{minute:02d}"


def _cell(row: list, index: int, limit: int | None = None) -> str | None:
    if index >= len(row):
        return None
    value = row[index]
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    return text[:limit] if limit else text


# ---------------------------------------------------------------------------
# Row parsers -- pure: raw Sheets row (list of cell strings) -> dict of
# ORM field values. sheet_row is the 1-based Sheet row number.
# ---------------------------------------------------------------------------


# Pitch-angle vocabulary (Floor Rule "ANGLE TAG", 2026-12-21). Column R
# holds "PRIMARY / SECOND / THIRD"; notes may also end with "Angle: X".
ANGLES = (
    "SPECIFICS", "BUYOUT", "TERM_EXTEND", "STACK", "STATEMENTS_FIRST", "YEAR_END",
    "NUMBER_FIRST", "INDUSTRY", "HELOC", "CALLOUT", "TIMING_DRIP", "CALLBACK",
)
ANGLE_ALIASES = {
    "PAYOFF": "BUYOUT", "CONSOLIDATE": "BUYOUT", "CONSOLIDATION": "BUYOUT", "REFI": "TERM_EXTEND",
    "EXTEND": "TERM_EXTEND", "LONGER_TERM": "TERM_EXTEND", "ADD_ON": "STACK", "ADDON": "STACK",
    "NO_APP": "STATEMENTS_FIRST", "STATEMENTS": "STATEMENTS_FIRST", "Q1": "YEAR_END",
    "BIG_NUMBER": "NUMBER_FIRST", "SECTION_179": "INDUSTRY", "TAX": "INDUSTRY",
    "PROPERTY": "HELOC", "COLLATERAL": "HELOC", "PLACATER": "CALLOUT", "DRIP": "TIMING_DRIP",
}
_ANGLE_IN_NOTE = re.compile(r"angle\s*[:=-]\s*([A-Za-z_ /,+-]+)", re.I)


def parse_angles(value: str | None) -> list[str]:
    """'TERM_EXTEND / buyout, year end' -> ['TERM_EXTEND', 'BUYOUT', 'YEAR_END'].
    Unknown words are dropped (max 3, primary first, no repeats)."""
    if not value:
        return []
    out: list[str] = []
    for part in re.split(r"[/,+]", value):
        code = re.sub(r"[\s-]+", "_", part.strip().upper())
        code = ANGLE_ALIASES.get(code, code)
        if code in ANGLES and code not in out:
            out.append(code)
    return out[:3]


def touch_angle(column_r: str | None, *notes: str | None) -> str | None:
    """Column R wins; otherwise an 'Angle: X' tag at the end of a note."""
    found = parse_angles(column_r)
    if not found:
        for note in notes:
            m = _ANGLE_IN_NOTE.search(note or "")
            if m:
                found = parse_angles(m.group(1))
                if found:
                    break
    return " / ".join(found) if found else None


def _levers_cell(row: list) -> str | None:
    from app.services import levers as levers_mod
    tags = levers_mod.parse_levers(_cell(row, 18, 256))
    return ",".join(tags) if tags else None


def parse_touch_row(row: list, sheet_row: int) -> dict | None:
    """Touch Log A-S. P (Promise Kept) and Q (Days to Docs) are Sheet
    formulas derived from the other tabs -- recomputed here, not read.
    R is the pitch angle (see ANGLES)."""
    if not row or not any(str(c).strip() for c in row[:9]):
        return None
    return {
        "sheet_row": sheet_row,
        "occurred_on": parse_date(_cell(row, 0)),
        "occurred_time": parse_time(_cell(row, 1)),
        "lead_name": _cell(row, 2, 512),
        "calendar_event_id": _cell(row, 3, 256),
        "voice": _cell(row, 4, 64),
        "line": _cell(row, 5, 64),
        "alias": _cell(row, 6, 64),
        "channel": _cell(row, 7, 32),
        "result": normalize_result(_cell(row, 8)),
        "handoff_chain": _cell(row, 9, 256),
        "merchant_said": _cell(row, 10),
        "promise_due": _cell(row, 11, 64),
        "color_at_time": _cell(row, 12, 32),
        "evidence": _cell(row, 13),
        "source": _cell(row, 14, 64),
        "angle": touch_angle(_cell(row, 17), _cell(row, 13), _cell(row, 10)),
        # S: lever tags the sweep wrote; blank -> derived from the text (app.services.levers)
        "levers": _levers_cell(row),
    }


def parse_color_row(row: list, sheet_row: int) -> dict | None:
    """Color Log: A datetime | B lead | C phone | D old | E new | F days |
    G stage | H reason | I revisit | J worked by | K source."""
    if not row or not _cell(row, 1):
        return None
    return {
        "sheet_row": sheet_row,
        "seen_at": parse_datetime(_cell(row, 0)),
        "lead_name": _cell(row, 1, 512),
        "phone": _cell(row, 2, 64),
        "old_color": _cell(row, 3, 32),
        "new_color": _cell(row, 4, 32),
        "stage": _cell(row, 6, 128),
        "reason": _cell(row, 7),
        "revisit_on": parse_date(_cell(row, 8)),  # blank / "NEEDS DATE" -> None
        "worked_by": _cell(row, 9, 256),
    }


def parse_milestone_row(row: list, sheet_row: int) -> dict | None:
    """Deal History: A date | B lead | C event id | D stage | E worked by |
    F lead source | G evidence | H color."""
    if not row or not (_cell(row, 1) or _cell(row, 2)):
        return None
    stage = _cell(row, 3, 48)
    return {
        "sheet_row": sheet_row,
        "occurred_on": parse_date(_cell(row, 0)),
        "lead_name": _cell(row, 1, 512),
        "calendar_event_id": _cell(row, 2, 256),
        "stage": stage.upper() if stage else None,
        "worked_by": _cell(row, 4, 256),
        "lead_source": _cell(row, 5, 256),
        "evidence": _cell(row, 6),
        "color": _cell(row, 7, 32),
    }


def parse_lender_row(row: list, sheet_row: int) -> dict | None:
    """Lender Response A-N: Date | Lead | Event ID | Stage | Lender |
    Amount | Factor | Term | Declined By | Decline Reason | Hours to
    Respond | Chain | Note | Source."""
    if not row or not (_cell(row, 1) or _cell(row, 2)):
        return None
    stage = _cell(row, 3, 32)
    return {
        "sheet_row": sheet_row,
        "occurred_on": parse_date(_cell(row, 0)),
        "lead_name": _cell(row, 1, 512),
        "calendar_event_id": _cell(row, 2, 256),
        "stage": stage.upper() if stage else None,
        "lender": _cell(row, 4, 128),
        "amount": _cell(row, 5, 64),
        "factor": _cell(row, 6, 32),
        "term": _cell(row, 7, 64),
        "declined_by": _cell(row, 8, 32),
        "decline_reason": _cell(row, 9),
        "hours_to_respond": _cell(row, 10, 32),
        "chain": _cell(row, 11, 256),
        "note": _cell(row, 12),
    }


def parse_number(value) -> float | None:
    """'418571.3', '$1,200', '(5,096.12)', '-1722.28' -> float; text -> None."""
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip().replace("$", "").replace(",", "")
    neg = text.startswith("(") and text.endswith(")")
    text = text.strip("()")
    try:
        number = float(text)
    except ValueError:
        return None
    return -number if neg else number


def parse_month(value) -> dt.date | None:
    """'2026-07' / '7/2026' / a full date -> first of that month."""
    text = str(value or "").strip()
    m = re.fullmatch(r"(\d{4})-(\d{1,2})", text) or None
    if m:
        return dt.date(int(m.group(1)), int(m.group(2)), 1)
    m = re.fullmatch(r"(\d{1,2})/(\d{4})", text)
    if m:
        return dt.date(int(m.group(2)), int(m.group(1)), 1)
    d = parse_date(value)
    return d.replace(day=1) if d else None


def parse_claim_row(row: list, sheet_row: int) -> dict | None:
    """Said vs Real A-L: Date Said | Lead | Event ID | Claim Type | Merchant
    Said | Said To | Real | Verified Date | Verified From | Gap | Verdict |
    Source."""
    if not row or not (_cell(row, 1) or _cell(row, 2)):
        return None
    claim_type = _cell(row, 3, 32)
    verdict = _cell(row, 10, 32)
    return {
        "sheet_row": sheet_row,
        "said_on": parse_date(_cell(row, 0)),
        "lead_name": _cell(row, 1, 512),
        "calendar_event_id": _cell(row, 2, 256),
        "claim_type": claim_type.upper() if claim_type else None,
        "merchant_said": _cell(row, 4),
        "said_to": _cell(row, 5, 64),
        "real": _cell(row, 6),
        "verified_on": parse_date(_cell(row, 7)),
        "verified_from": _cell(row, 8, 256),
        "gap": _cell(row, 9),
        "verdict": verdict.upper() if verdict else None,
        "source": _cell(row, 11, 64),
    }


def parse_statement_row(row: list, sheet_row: int) -> dict | None:
    """Statement Math A-P: Lead | Event ID | Drive Folder | Bank | Month |
    Deposits | Revenue (ex-financing) | End Balance | Avg Balance | Low
    Balance | Low Date | NSFs | Lender Debits | New Fundings | Flags |
    Source / Read Date. The Drive folder link is not mirrored."""
    if not row or not (_cell(row, 0) or _cell(row, 1)) or not _cell(row, 4):
        return None
    nsfs = parse_number(_cell(row, 11))
    return {
        "sheet_row": sheet_row,
        "lead_name": _cell(row, 0, 512),
        "calendar_event_id": _cell(row, 1, 256),
        "bank": _cell(row, 3, 128),
        "month": parse_month(_cell(row, 4)),
        "deposits": parse_number(_cell(row, 5)),
        "revenue": parse_number(_cell(row, 6)),
        "end_balance": parse_number(_cell(row, 7)),
        "avg_balance": parse_number(_cell(row, 8)),
        "low_balance": parse_number(_cell(row, 9)),
        "low_date": parse_date(_cell(row, 10)),
        "nsfs": int(nsfs) if nsfs is not None else None,
        "lender_debits": _cell(row, 12),
        "new_fundings": _cell(row, 13),
        "flags": _cell(row, 14),
        "source": _cell(row, 15, 256),
    }


def parse_rows(rows: list[list], parser, first_sheet_row: int = 2) -> list[dict]:
    parsed = []
    for offset, row in enumerate(rows or []):
        item = parser(row, first_sheet_row + offset)
        if item is not None:
            parsed.append(item)
    return parsed


# ---------------------------------------------------------------------------
# DB ingest
# ---------------------------------------------------------------------------

TABS = (
    # (settings attr for tab name, range suffix, parser, model, links lead by event id)
    ("floor_touch_log_tab", "A2:S", parse_touch_row, FloorTouchEvent, True),
    ("floor_color_log_tab", "A2:K", parse_color_row, FloorColorMove, False),
    ("floor_deal_history_tab", "A2:H", parse_milestone_row, FloorDealMilestone, True),
    ("floor_lender_response_tab", "A2:N", parse_lender_row, FloorLenderResponse, True),
    ("floor_said_vs_real_tab", "A2:L", parse_claim_row, FloorClaim, True),
    ("floor_statement_math_tab", "A2:P", parse_statement_row, FloorStatementMonth, True),
)


def ledger_sheet_id() -> str:
    settings = get_settings()
    return settings.floor_ledger_sheet_id or settings.google_master_log_sheet_id


def _event_to_lead_uid(db: Session) -> dict[str, object]:
    rows = db.execute(
        select(MasterLogEntry.calendar_event_id, MasterLogEntry.lead_uid).where(
            MasterLogEntry.calendar_event_id.is_not(None)
        )
    ).all()
    return {event_id: lead_uid for event_id, lead_uid in rows if event_id}


def replace_tab(db: Session, model, items: list[dict], event_map: dict | None) -> int:
    """Full replace of one mirror table. Caller owns the transaction."""
    db.execute(delete(model))
    for item in items:
        if event_map is not None:
            item = {**item, "lead_uid": event_map.get(item.get("calendar_event_id") or "")}
        db.add(model(**item))
    return len(items)


def ingest_rows(db: Session, rows_by_tab: dict[str, list[list]]) -> dict:
    """Write already-fetched tab rows (keyed by the settings attr name in
    TABS) to Postgres in one transaction. Tabs missing from rows_by_tab
    are left untouched, so one unreadable tab never wipes its mirror."""
    event_map = _event_to_lead_uid(db)
    summary: dict[str, int] = {}
    try:
        for attr, _range, parser, model, links in TABS:
            if attr not in rows_by_tab:
                continue
            items = parse_rows(rows_by_tab[attr], parser)
            summary[model.__tablename__] = replace_tab(db, model, items, event_map if links else None)
        db.commit()
    except Exception:
        db.rollback()
        raise
    linked = 0
    if summary.get("floor_touch_events"):
        linked = db.query(FloorTouchEvent).filter(FloorTouchEvent.lead_uid.is_not(None)).count()
    return {"rows": summary, "touches_linked_to_master_log": linked}


def pull_floor_ledger(db: Session, service, sheet_id: str | None = None) -> dict:
    """Fetch the four ledger tabs and mirror them. A tab that fails to
    read (renamed, missing) is reported and skipped, not fatal."""
    settings = get_settings()
    sheet_id = sheet_id or ledger_sheet_id()
    rows_by_tab: dict[str, list[list]] = {}
    errors: dict[str, str] = {}
    for attr, range_suffix, _parser, _model, _links in TABS:
        tab = getattr(settings, attr)
        try:
            result = (
                service.spreadsheets()
                .values()
                .get(spreadsheetId=sheet_id, range=f"'{tab}'!{range_suffix}")
                .execute()
            )
            rows_by_tab[attr] = result.get("values", [])
        except Exception as exc:  # noqa: BLE001 -- isolate per tab
            logger.warning("Floor ledger: could not read tab %r: %s", tab, exc)
            errors[tab] = str(exc)[:300]
    summary = ingest_rows(db, rows_by_tab)
    summary["errors"] = errors
    return summary


# ---------------------------------------------------------------------------
# Plain-dict accessors for step_brain (keeps step_brain free of ORM so the
# same feature code runs offline on a Sheet export).
# ---------------------------------------------------------------------------

_TOUCH_FIELDS = (
    "sheet_row", "occurred_on", "occurred_time", "lead_name", "calendar_event_id", "lead_uid",
    "voice", "line", "alias", "channel", "result", "color_at_time", "promise_due", "angle",
    "handoff_chain", "source", "merchant_said", "evidence",
)


def load_touches(db: Session) -> list[dict]:
    rows = db.execute(select(FloorTouchEvent)).scalars().all()
    return [{f: getattr(r, f) for f in _TOUCH_FIELDS} for r in rows]


def load_milestones(db: Session) -> list[dict]:
    rows = db.execute(select(FloorDealMilestone)).scalars().all()
    return [
        {"occurred_on": r.occurred_on, "calendar_event_id": r.calendar_event_id, "lead_name": r.lead_name, "stage": r.stage}
        for r in rows
    ]


def load_color_moves(db: Session) -> list[dict]:
    rows = db.execute(select(FloorColorMove)).scalars().all()
    return [
        {"sheet_row": r.sheet_row, "seen_at": r.seen_at, "lead_name": r.lead_name, "old_color": r.old_color,
         "new_color": r.new_color, "stage": r.stage, "reason": r.reason, "revisit_on": r.revisit_on,
         "worked_by": r.worked_by}
        for r in rows
    ]


def _plain(row, model) -> dict:
    skip = {"id", "ingested_at"}
    return {c.name: getattr(row, c.name) for c in model.__table__.columns if c.name not in skip}


def load_all(db: Session) -> dict[str, list[dict]]:
    """Every mirrored tab as plain dicts, for lead_timeline / data_quality."""
    return {
        "touches": load_touches(db),
        "color_moves": load_color_moves(db),
        "milestones": [_plain(r, FloorDealMilestone) for r in db.execute(select(FloorDealMilestone)).scalars()],
        "lender_responses": [_plain(r, FloorLenderResponse) for r in db.execute(select(FloorLenderResponse)).scalars()],
        "claims": [_plain(r, FloorClaim) for r in db.execute(select(FloorClaim)).scalars()],
        "statements": [_plain(r, FloorStatementMonth) for r in db.execute(select(FloorStatementMonth)).scalars()],
    }
