"""Listen to the calls behind leads that land in the Sheet and Calendar.

The point (per the floor's own ask): the Brain should learn from the calls
of merchants who actually became leads -- the ones that went on to send
docs, owe docs, ghost, or fund -- so their transcripts sit on the same
lead record as the notes, the status history and the FundingEvents, and a
call can be pinpointed from the lead's own Calendar event / Sheet row.

What this does:
  1. Links recorded SignalWire calls (DialerCallAttempt) to the Master Log
     lead they belong to -- by the silo candidate that converted into the
     lead, or by the merchant's phone number (last-10-digit match, same
     normalization the inbound caller lookup uses). A call placed before
     the merchant became a lead gets linked retroactively once he does.
  2. Transcribes those calls (call_analysis.analyze_call -> Deepgram) if
     they haven't been yet. With call_analysis_scope="leads_only" this is
     the ONLY place non-lead calls get transcribed: when they become leads.
  3. Writes one line per analyzed call into the lead's Calendar event notes
     and Sheet Notes cell, append-only, so the call shows up where the
     floor already works:
       "11/19/26: [Brainboard] Recorded call 4m12s, outbound -- <summary> [call 1a2b3c4d]"

What it deliberately does not do: place, route, or text anything; infer an
outcome from the audio (dispositions stay human); or rewrite notes -- only
ever appends one marked line, idempotently.
"""

import asyncio
import logging
import re
import uuid
from datetime import datetime
from zoneinfo import ZoneInfo

from sqlalchemy import String, cast, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models.enums import ActivityEventType, ActivitySource, CallAnalysisStatus
from app.models.orm import CallRecording, DialerCallAttempt, LeadActivityEvent, MasterLogEntry, SiloCandidate

logger = logging.getLogger("brainboard.lead_calls")

FLOOR_TZ = ZoneInfo("America/New_York")
WRITEBACK_FIELD = "call_line_writeback"
SUMMARY_MAX_CHARS = 220
# Belt-and-braces on top of Deepgram's own pci/ssn redaction (call_analysis
# DEEPGRAM_PARAMS): anything shaped like an SSN, or a run of 9+ digits
# (account / routing / card numbers read aloud during a phone application),
# is masked before a summary is ever written into the Sheet or Calendar.
# Dollar figures like "75,000" or "$2,800" don't match either pattern.
_SSN_RE = re.compile(r"\b\d{3}[-\s]?\d{2}[-\s]?\d{4}\b")
_LONG_DIGITS_RE = re.compile(r"\b\d(?:[\s-]?\d){8,}\b")

_sweep_task: asyncio.Task | None = None


def _last10(phone: str | None) -> str | None:
    from app.services.dialer import _last10_digits  # local: dialer imports call_analysis/pipeline at load

    return _last10_digits(phone)


def attempt_source_label(attempt: DialerCallAttempt) -> str:
    """Same label dialer.auto_analyze_recording stamps on its CallRecording,
    so a recording made either way is recognized as this attempt's."""
    return f"dialer_attempt:{attempt.id}"


def _phone_to_lead_map(db: Session) -> dict[str, object]:
    """last-10-digits -> lead_uid. If one number sits on several leads (the
    real duplicate-row problem pipeline.find_duplicate_leads reports), it's
    left OUT of the map rather than guessing which row the call belongs to;
    the converted-candidate link still covers those."""
    mapping: dict[str, object] = {}
    ambiguous: set[str] = set()
    for lead_uid, phone in db.execute(select(MasterLogEntry.lead_uid, MasterLogEntry.phone)).all():
        key = _last10(phone)
        if key is None:
            continue
        if key in mapping and mapping[key] != lead_uid:
            ambiguous.add(key)
        mapping[key] = lead_uid
    for key in ambiguous:
        mapping.pop(key, None)
    return mapping


def _link_attempt(db: Session, attempt: DialerCallAttempt, lead_uid) -> None:
    attempt.lead_uid = lead_uid
    # A recording analyzed before the link (call_analysis_scope="all", or a
    # manual run) gets re-pointed at the lead too, so it counts for the Brain.
    for recording in db.execute(
        select(CallRecording).where(
            CallRecording.source_label == attempt_source_label(attempt), CallRecording.lead_uid.is_(None)
        )
    ).scalars():
        recording.lead_uid = lead_uid


def link_calls_to_lead(db: Session, lead: MasterLogEntry) -> int:
    """Link every not-yet-linked call that belongs to this lead. Cheap (no
    network), so pipeline.create_lead calls it on every new lead -- a
    Sheet upload, an Apps Script add, or a silo conversion. Transcription
    happens later in the sweep, never inline in the lead-creation request."""
    linked = 0
    candidate_uids = db.execute(
        select(SiloCandidate.candidate_uid).where(SiloCandidate.converted_lead_uid == lead.lead_uid)
    ).scalars().all()
    if candidate_uids:
        for attempt in db.execute(
            select(DialerCallAttempt).where(
                DialerCallAttempt.lead_uid.is_(None), DialerCallAttempt.silo_candidate_uid.in_(candidate_uids)
            )
        ).scalars():
            _link_attempt(db, attempt, lead.lead_uid)
            linked += 1

    target = _last10(lead.phone)
    if target is not None:
        for attempt in db.execute(select(DialerCallAttempt).where(DialerCallAttempt.lead_uid.is_(None))).scalars():
            if _last10(attempt.to_number) == target:
                _link_attempt(db, attempt, lead.lead_uid)
                linked += 1
    if linked:
        db.flush()
    return linked


def link_all_unlinked_calls(db: Session) -> int:
    """Sweep-wide version of link_calls_to_lead: catches leads created by
    paths that bypass create_lead (Sheet pulls that insert rows, silo
    conversions done before this existed)."""
    linked = 0
    unlinked = db.execute(select(DialerCallAttempt).where(DialerCallAttempt.lead_uid.is_(None))).scalars().all()
    if not unlinked:
        return 0

    converted = dict(
        db.execute(
            select(SiloCandidate.candidate_uid, SiloCandidate.converted_lead_uid).where(
                SiloCandidate.converted_lead_uid.is_not(None)
            )
        ).all()
    )
    phone_map = _phone_to_lead_map(db)

    for attempt in unlinked:
        lead_uid = converted.get(attempt.silo_candidate_uid) if attempt.silo_candidate_uid else None
        if lead_uid is None:
            key = _last10(attempt.to_number)
            lead_uid = phone_map.get(key) if key else None
        if lead_uid is not None:
            _link_attempt(db, attempt, lead_uid)
            linked += 1
    if linked:
        db.commit()
    return linked


def is_worth_transcribing(attempt: DialerCallAttempt) -> bool:
    """A recording exists and the call wasn't a pickup-and-hang-up. Unknown
    duration counts as worth it -- better one wasted transcript than a
    skipped real conversation."""
    if not attempt.recording_url:
        return False
    if attempt.duration_seconds is None:
        return True
    return float(attempt.duration_seconds) >= get_settings().call_analysis_min_seconds


def attempts_needing_analysis(db: Session, limit: int) -> list[DialerCallAttempt]:
    """Lead-linked, recorded, long-enough calls with no CallRecording yet.
    A FAILED analysis isn't retried here (it would retry forever on a bad
    URL); it can be re-run by hand from the Intelligence page."""
    analyzed_labels = set(
        db.execute(select(CallRecording.source_label).where(CallRecording.source_label.like("dialer_attempt:%"))).scalars()
    )
    candidates = db.execute(
        select(DialerCallAttempt)
        .where(DialerCallAttempt.lead_uid.is_not(None), DialerCallAttempt.recording_url.is_not(None))
        .order_by(DialerCallAttempt.created_at.desc())
    ).scalars()
    picked: list[DialerCallAttempt] = []
    for attempt in candidates:
        if attempt_source_label(attempt) in analyzed_labels or not is_worth_transcribing(attempt):
            continue
        picked.append(attempt)
        if len(picked) >= limit:
            break
    return picked


def _format_duration(seconds) -> str:
    if seconds is None:
        return ""
    total = int(round(float(seconds)))
    return f"{total // 60}m{total % 60:02d}s"


def scrub_sensitive_numbers(text: str) -> str:
    text = _SSN_RE.sub("[redacted]", text)
    return _LONG_DIGITS_RE.sub("[redacted]", text)


def build_call_line(recording: CallRecording, attempt: DialerCallAttempt | None) -> tuple[str, str]:
    """Returns (line, marker). Matches the floor's own "11/19/26: ..." note
    style so it reads like every other dated entry on the event."""
    when = (attempt.placed_at or attempt.created_at) if attempt else recording.created_at
    when = when or datetime.now(FLOOR_TZ)
    date_str = when.astimezone(FLOOR_TZ).strftime("%m/%d/%y") if when.tzinfo else when.strftime("%m/%d/%y")
    marker = f"[call {str(recording.id)[:8]}]"

    details = ["Recorded call"]
    duration = _format_duration(recording.duration_seconds or (attempt.duration_seconds if attempt else None))
    if duration:
        details[0] += f" {duration}"
    if attempt is not None:
        details.append(attempt.direction.value if hasattr(attempt.direction, "value") else str(attempt.direction))
        if attempt.answered_by_co_broker is not None:
            details.append(f"answered by {attempt.answered_by_co_broker.value}")

    summary = scrub_sensitive_numbers(" ".join((recording.summary or "").split()))
    if len(summary) > SUMMARY_MAX_CHARS:
        summary = summary[: SUMMARY_MAX_CHARS - 3].rstrip() + "..."
    body = summary or "transcript in Brainboard"
    return f"{date_str}: [Brainboard] {', '.join(details)} -- {body} {marker}", marker


def _already_written(db: Session, recording: CallRecording) -> bool:
    return db.execute(
        select(LeadActivityEvent.id).where(
            LeadActivityEvent.lead_uid == recording.lead_uid,
            LeadActivityEvent.field_name == WRITEBACK_FIELD,
            LeadActivityEvent.new_value == str(recording.id),
        )
    ).first() is not None


def write_call_line(db: Session, recording: CallRecording) -> bool:
    """Append the call's line to the lead's Calendar event and Sheet Notes
    cell (and Postgres notes, so the two stay in step until the next pull).
    Recorded in LeadActivityEvent so it's written once per recording."""
    from app.services import pipeline
    from app.services.google import auth as google_auth
    from app.services.google import calendar_sync, sheets_sync

    settings = get_settings()
    if not settings.call_line_writeback_enabled or recording.lead_uid is None:
        return False
    if recording.status != CallAnalysisStatus.COMPLETED or _already_written(db, recording):
        return False
    lead = db.get(MasterLogEntry, recording.lead_uid)
    if lead is None:
        return False

    attempt = None
    if recording.source_label.startswith("dialer_attempt:"):
        attempt = db.execute(
            select(DialerCallAttempt).where(DialerCallAttempt.id == uuid.UUID(recording.source_label.split(":", 1)[1]))
        ).scalar_one_or_none()
    line, marker = build_call_line(recording, attempt)

    if google_auth.is_configured():
        try:
            calendar_sync.append_line_to_event_notes(google_auth.calendar_service(), str(lead.lead_uid), line, marker)
        except Exception:  # noqa: BLE001 -- a Calendar outage must not stop the Sheet write or the sweep
            logger.exception("Calendar call-line append failed for lead %s", lead.lead_uid)
        if settings.google_master_log_sheet_id:
            try:
                sheets_sync.append_line_to_notes_cell(
                    google_auth.sheets_service(), settings.google_master_log_sheet_id, str(lead.lead_uid), line, marker
                )
            except Exception:  # noqa: BLE001
                logger.exception("Sheet call-line append failed for lead %s", lead.lead_uid)

    if marker not in (lead.notes or ""):
        lead.notes = f"{(lead.notes or '').rstrip()}\n{line}" if (lead.notes or "").strip() else line
    pipeline.log_activity(
        db, lead.lead_uid, ActivityEventType.CALL_ANALYSIS, ActivitySource.SYSTEM,
        field_name=WRITEBACK_FIELD, new_value=str(recording.id),
    )
    db.commit()
    return True


def sweep(db: Session) -> dict:
    """One pass: link -> transcribe -> write back. Safe to run any time."""
    from app.services import call_analysis

    settings = get_settings()
    result = {"linked": link_all_unlinked_calls(db), "analyzed": 0, "lines_written": 0}

    if settings.deepgram_api_key:
        for attempt in attempts_needing_analysis(db, settings.lead_call_sweep_max_per_tick):
            call_analysis.analyze_call(
                db, source_label=attempt_source_label(attempt), lead_uid=attempt.lead_uid, audio_url=attempt.recording_url
            )
            result["analyzed"] += 1

    already_written = select(LeadActivityEvent.new_value).where(LeadActivityEvent.field_name == WRITEBACK_FIELD)
    pending = db.execute(
        select(CallRecording)
        .where(
            CallRecording.lead_uid.is_not(None),
            CallRecording.status == CallAnalysisStatus.COMPLETED,
            cast(CallRecording.id, String).not_in(already_written),
        )
        .order_by(CallRecording.created_at)
        .limit(settings.lead_call_sweep_max_per_tick)
    ).scalars().all()
    for recording in pending:
        if result["lines_written"] >= settings.lead_call_sweep_max_per_tick:
            break
        if write_call_line(db, recording):
            result["lines_written"] += 1

    # SignalWire calls -> Touch Log (Line = SignalWire) and Lead Source ->
    # Deal History, so the brain grades both dialers on the same rows.
    from app.services import dialer_loop

    try:
        result.update(dialer_loop.sweep(db))
    except Exception:  # noqa: BLE001 -- a Sheets hiccup must not stop call linking
        logger.exception("dialer loop writeback failed -- will retry next tick")
    return result


async def _sweep_loop() -> None:
    from app.database import SessionLocal

    while True:
        try:
            db = SessionLocal()
            try:
                result = await asyncio.to_thread(sweep, db)
                if any(result.values()):
                    logger.info("Lead-call sweep: %s", result)
            finally:
                db.close()
        except Exception:  # noqa: BLE001 -- one bad tick must not kill the loop
            logger.exception("Lead-call sweep failed -- will retry next interval")
        await asyncio.sleep(get_settings().lead_call_sweep_interval_seconds)


def start_background_sweep() -> asyncio.Task | None:
    """On by default: with no Deepgram key and no Google credentials it
    only links rows in Postgres, which is pure local bookkeeping."""
    global _sweep_task
    if not get_settings().lead_call_sweep_enabled:
        logger.info("Lead-call sweep disabled (set LEAD_CALL_SWEEP_ENABLED=true to enable)")
        return None
    if _sweep_task is None or _sweep_task.done():
        _sweep_task = asyncio.create_task(_sweep_loop())
        logger.info("Lead-call sweep started (interval=%ss)", get_settings().lead_call_sweep_interval_seconds)
    return _sweep_task


def stop_background_sweep() -> None:
    global _sweep_task
    if _sweep_task is not None:
        _sweep_task.cancel()
        _sweep_task = None
