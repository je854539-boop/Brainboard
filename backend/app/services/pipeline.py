"""Shared pipeline mutations used by both the JSON API routers, the
dashboard HTMX endpoints, and the Apps Script webhook handlers, so lead
creation / field updates / status transitions / silo conversion / activity
logging / Calendar sync only happen in one place -- regardless of whether
the change originated in the UI, the JSON API, or an inbound Sheet edit.

Google Sheets is the source of truth: pulling a Sheet row always
overwrites the matching Postgres fields (see
google/sheets_sync.py::pull_master_log), and Calendar always mirrors
Postgres's current follow_up_date/notes, so both directions converge on
whatever the Sheet last said. `update_lead_fields` guards against a sync
loop by only pushing Postgres -> Sheet for changes that did NOT originate
from a Sheet-edit webhook in the first place.
"""

import logging
import re
from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.enums import ActivityEventType, ActivitySource, CoBroker, DatePrecision, MasterLogStatus, SiloCandidateStatus
from app.models.orm import FundingEvent, LeadActivityEvent, MasterLogEntry, SiloCandidate, StatusHistory

logger = logging.getLogger("brainboard.pipeline")

# Fields on MasterLogEntry that get a dedicated ActivityEventType instead
# of the generic FIELD_CHANGE bucket.
_EVENT_TYPE_BY_FIELD = {
    "notes": ActivityEventType.NOTE_CHANGE,
    "follow_up_date": ActivityEventType.FOLLOW_UP_CHANGE,
    "status": ActivityEventType.STATUS_CHANGE,
}

# Changing either of these on a lead must re-sync the linked Calendar event.
# Status changes are handled separately below (see update_lead_fields) --
# "status" is popped out of `updates` before this set is checked, since it
# routes through update_lead_status instead of the generic field loop.
_CALENDAR_TRIGGER_FIELDS = {"notes", "follow_up_date"}


def log_activity(
    db: Session,
    lead_uid,
    event_type: ActivityEventType,
    source: ActivitySource,
    *,
    field_name: str | None = None,
    old_value=None,
    new_value=None,
) -> LeadActivityEvent:
    event = LeadActivityEvent(
        lead_uid=lead_uid,
        event_type=event_type,
        source=source,
        field_name=field_name,
        old_value=str(old_value) if old_value is not None else None,
        new_value=str(new_value) if new_value is not None else None,
    )
    db.add(event)
    return event


def sync_calendar(db: Session, entry: MasterLogEntry, source: ActivitySource) -> None:
    """Best-effort push of entry.follow_up_date/notes to the linked
    Calendar event. No-ops quietly if Google isn't configured; logs and
    swallows API errors so a Calendar outage never blocks a pipeline
    mutation. Only called for changes that did NOT originate from a
    Calendar-edit poll, so a Calendar edit -> Postgres update -> Calendar
    write-back cycle can't loop (same reasoning as push_to_sheet's
    WEBHOOK_SHEET check below, mirrored for the other direction)."""
    if source == ActivitySource.WEBHOOK_CALENDAR:
        return
    from app.services.google import auth as google_auth  # local import: avoids a hard dependency at module load
    from app.services.google import calendar_sync

    if not google_auth.is_configured():
        return
    try:
        event_id = calendar_sync.upsert_follow_up_event(google_auth.calendar_service(), entry)
        entry.calendar_event_id = event_id
        log_activity(db, entry.lead_uid, ActivityEventType.CALENDAR_SYNC, source, field_name="calendar_event_id", new_value=event_id)
    except Exception:
        logger.exception("Calendar sync failed for lead %s", entry.lead_uid)


def push_to_sheet(db: Session, entry: MasterLogEntry, source: ActivitySource) -> None:
    """Best-effort push of entry to the Master Log V2 sheet. Only called
    for changes that did NOT originate from a Sheet-edit webhook, so a
    Sheet edit -> Postgres update -> Sheet push cycle can't loop."""
    if source == ActivitySource.WEBHOOK_SHEET:
        return
    from app.services.google import auth as google_auth
    from app.services.google import sheets_sync
    from app.config import get_settings

    settings = get_settings()
    if not google_auth.is_configured() or not settings.google_master_log_sheet_id:
        return
    try:
        sheets_sync.push_master_log_entry(google_auth.sheets_service(), settings.google_master_log_sheet_id, entry)
        log_activity(db, entry.lead_uid, ActivityEventType.SHEET_SYNC, source, field_name="sheet_push")
    except Exception:
        logger.exception("Sheet push failed for lead %s", entry.lead_uid)


def create_lead(
    db: Session, *, business_name: str, co_broker: CoBroker, lead_uid=None, source: ActivitySource = ActivitySource.API, **fields
) -> MasterLogEntry:
    status = fields.pop("status", None) or MasterLogStatus.NEW_LEAD
    entry_kwargs = dict(business_name=business_name, co_broker=co_broker, status=status, **fields)
    if lead_uid is not None:
        # Preserve a caller-assigned UUID (e.g. Apps Script doPost already
        # wrote this UUID into Column A) so Sheets and Postgres stay keyed
        # on the same lead_uid instead of diverging.
        entry_kwargs["lead_uid"] = lead_uid
    entry = MasterLogEntry(**entry_kwargs)
    db.add(entry)
    db.flush()
    db.add(StatusHistory(lead_uid=entry.lead_uid, from_status=None, to_status=status))
    log_activity(db, entry.lead_uid, ActivityEventType.CREATED, source, new_value=business_name)

    # Any SignalWire calls already made to this merchant (before he became
    # a lead) now belong to this lead; lead_calls' sweep transcribes them.
    from app.services import lead_calls  # local: lead_calls -> dialer -> pipeline import cycle

    lead_calls.link_calls_to_lead(db, entry)

    if entry.follow_up_date is not None:
        sync_calendar(db, entry, source)
    push_to_sheet(db, entry, source)

    db.commit()
    db.refresh(entry)
    return entry


def update_lead_status(
    db: Session, entry: MasterLogEntry, new_status: MasterLogStatus, source: ActivitySource = ActivitySource.API
) -> MasterLogEntry:
    if new_status != entry.status:
        db.add(StatusHistory(lead_uid=entry.lead_uid, from_status=entry.status, to_status=new_status))
        log_activity(
            db, entry.lead_uid, ActivityEventType.STATUS_CHANGE, source,
            field_name="status", old_value=entry.status.value, new_value=new_status.value,
        )
        entry.status = new_status
        db.commit()
        db.refresh(entry)
    return entry


def update_lead_fields(
    db: Session, entry: MasterLogEntry, updates: dict, source: ActivitySource = ActivitySource.API
) -> MasterLogEntry:
    """Apply a dict of field -> new_value updates to a lead, logging one
    LeadActivityEvent per changed field, routing status changes through
    update_lead_status (so StatusHistory / the hazard engine still see
    it), and re-syncing Calendar + pushing to Sheets exactly once if any
    of the changed fields warrant it. A status mutation always re-syncs
    Calendar (the event description includes current status -- see
    calendar_sync.py -- so it shouldn't go stale until notes/follow-up
    next happen to change too), same as notes/follow_up_date."""
    new_status = updates.pop("status", None)
    calendar_dirty = bool(new_status is not None and new_status != entry.status)

    for field, new_value in updates.items():
        old_value = getattr(entry, field, None)
        if old_value == new_value:
            continue
        event_type = _EVENT_TYPE_BY_FIELD.get(field, ActivityEventType.FIELD_CHANGE)
        log_activity(db, entry.lead_uid, event_type, source, field_name=field, old_value=old_value, new_value=new_value)
        setattr(entry, field, new_value)
        if field in _CALENDAR_TRIGGER_FIELDS:
            calendar_dirty = True

    db.commit()

    if new_status is not None:
        update_lead_status(db, entry, new_status, source)

    if calendar_dirty:
        sync_calendar(db, entry, source)
        db.commit()

    push_to_sheet(db, entry, source)
    db.commit()  # push_to_sheet's own log_activity(SHEET_SYNC) call must be committed here --
    # unlike create_lead (which already commits after its push_to_sheet call), this function
    # had no commit after it, so that activity-log row was silently discarded whenever the
    # caller's session closed without another commit happening to catch it afterward.

    db.refresh(entry)
    return entry


def convert_or_update_silo_candidate(
    db: Session,
    candidate: SiloCandidate,
    new_status: SiloCandidateStatus,
    co_broker: CoBroker | None = None,
    source: ActivitySource = ActivitySource.API,
) -> SiloCandidate:
    if new_status == SiloCandidateStatus.CONVERTED and candidate.converted_lead_uid is None:
        if co_broker is None:
            raise ValueError("co_broker is required to convert a candidate into a lead")

        lead = create_lead(
            db,
            business_name=candidate.company_name,
            co_broker=co_broker,
            contact_name=candidate.contact_name,
            phone=candidate.phone,
            email=candidate.email,
            notes=f"Converted from silo candidate ({candidate.silo.value}). {candidate.notes or ''}".strip(),
            dossier_drive_link=candidate.dossier_drive_link,
            source_silo=candidate.silo,
            source_channel=candidate.origin_source,
            source=source,
        )
        candidate.converted_lead_uid = lead.lead_uid
        # Calls dialed to this candidate (by candidate id, not just phone)
        # now belong to the new lead -- create_lead ran before this link existed.
        from app.services import lead_calls

        db.flush()
        lead_calls.link_calls_to_lead(db, lead)

    candidate.status = new_status
    db.commit()
    db.refresh(candidate)
    return candidate


# ---------------------------------------------------------------------------
# Duplicate detection -- real, confirmed problem: 20 phone numbers shared
# across 42 distinct real rows when checked against the actual Master Log
# V2 sheet (12% of all real rows), several split across two different
# co-brokers on the same merchant (a headset pass that should have landed
# on one shared row instead of creating a second one). Report-only, same
# posture as calendar_sync.reconcile_all_events -- which row is the "real"
# one, and whose co-broker commission that implies, is a business call a
# human makes, never an automatic merge.
# ---------------------------------------------------------------------------

_BUSINESS_SUFFIX_RE = re.compile(r"\b(llc|inc|incorporated|corp|corporation|co|ltd)\.?\b", re.IGNORECASE)


def _normalize_business_name(name: str | None) -> str:
    name = _BUSINESS_SUFFIX_RE.sub("", name or "")
    name = re.sub(r"[^a-z0-9 ]", "", name.lower())
    return re.sub(r"\s+", " ", name).strip()


def _dup_summary(lead: MasterLogEntry) -> dict:
    return {
        "lead_uid": str(lead.lead_uid),
        "business_name": lead.business_name,
        "phone": lead.phone,
        "co_broker": lead.co_broker.value if lead.co_broker else None,
        "status": lead.status.value if lead.status else None,
        "created_at": lead.created_at.isoformat() if lead.created_at else None,
    }


def find_duplicate_leads(db: Session) -> dict:
    """Two independent signals, reported separately since they carry
    different confidence: `phone_duplicates` (2+ leads sharing the exact
    same digits-only phone number -- high confidence, a phone number
    isn't shared by two different real businesses by coincidence nearly
    as often as a name collides) and `business_name_duplicates` (2+ leads
    whose business name normalizes to the same string -- case/punctuation/
    LLC-suffix-insensitive, e.g. "BAss Unique Construction" and "Bass
    Unique Construction" -- lower confidence than phone, since two
    unrelated businesses can share a generic name). A name-duplicate group
    already fully covered by a phone-duplicate group (same members) is
    left out of business_name_duplicates so the same pair isn't reported
    twice under both signals."""
    leads = db.execute(select(MasterLogEntry)).scalars().all()

    by_phone: dict[str, list[MasterLogEntry]] = {}
    by_name: dict[str, list[MasterLogEntry]] = {}
    for lead in leads:
        digits = re.sub(r"\D", "", lead.phone or "")
        if digits:
            by_phone.setdefault(digits, []).append(lead)
        normalized = _normalize_business_name(lead.business_name)
        if normalized:
            by_name.setdefault(normalized, []).append(lead)

    phone_groups = [g for g in by_phone.values() if len(g) > 1]
    phone_dup_uids = {lead.lead_uid for g in phone_groups for lead in g}

    name_groups = [
        g for g in by_name.values()
        if len(g) > 1 and not all(lead.lead_uid in phone_dup_uids for lead in g)
    ]

    return {
        "phone_duplicates": [[_dup_summary(lead) for lead in g] for g in phone_groups],
        "business_name_duplicates": [[_dup_summary(lead) for lead in g] for g in name_groups],
    }


def offers_pending_funding(db: Session) -> list[dict]:
    """The "we already made them an offer, they haven't funded" list --
    status == OFFER_MADE_NOT_SOLD (not a terminal status: the offer is
    out, the deal is still alive, it just hasn't closed yet, distinct
    from the renewal/stacking queue which is about deals already past
    funding). Sorted most-stale-first (longest since the offer was made)
    since that's the one most likely to need a nudge. Prefers the real
    StatusHistory transition timestamp for "since when"; falls back to
    updated_at for a lead with no logged transition (e.g. bulk-loaded
    straight from a sheet pull rather than through this module's own
    mutation functions) -- an honest best-available answer, not a gap."""
    leads = db.execute(select(MasterLogEntry).where(MasterLogEntry.status == MasterLogStatus.OFFER_MADE_NOT_SOLD)).scalars().all()

    rows = []
    for lead in leads:
        transitioned_at = db.execute(
            select(StatusHistory.changed_at)
            .where(StatusHistory.lead_uid == lead.lead_uid, StatusHistory.to_status == MasterLogStatus.OFFER_MADE_NOT_SOLD)
            .order_by(StatusHistory.changed_at.desc())
            .limit(1)
        ).scalar_one_or_none()
        since = transitioned_at or lead.updated_at
        days_since_offer = (datetime.now(timezone.utc) - since).days if since else None
        rows.append({
            "lead_uid": str(lead.lead_uid),
            "business_name": lead.business_name,
            "phone": lead.phone,
            "co_broker": lead.co_broker.value if lead.co_broker else None,
            "offer_since": since.isoformat() if since else None,
            "days_since_offer": days_since_offer,
        })

    rows.sort(key=lambda r: r["days_since_offer"] if r["days_since_offer"] is not None else -1, reverse=True)
    return rows


def record_funding_event(
    db: Session,
    lead: MasterLogEntry,
    funded_amount: float,
    funded_date=None,
    funded_date_precision: DatePrecision | None = None,
    term_weeks: float | None = None,
    factor_rate: float | None = None,
    payment_amt: float | None = None,
    payment_freq: str | None = None,
    lender: str | None = None,
    notes: str | None = None,
) -> FundingEvent:
    """Appends one real funding to this lead's history -- a repeat
    merchant funded 4 times gets 4 of these, never overwritten. Also
    keeps MasterLogEntry's original_funded_amount/funded_date/
    funded_date_precision/payment_amt/payment_freq/lender in sync with
    THIS (the newest) event, since the existing floor_language
    eligibility functions read those as plain scalar args, not by
    querying this table -- FundingEvent is the authoritative history,
    those fields are a denormalized "most recent funding" projection of
    it. Assumes events are recorded in the order they actually happened
    (position_number = count of prior events + 1); recording an
    out-of-order historical event after a newer one is a caller error,
    not something this function detects or corrects."""
    position_number = db.execute(
        select(func.count()).select_from(FundingEvent).where(FundingEvent.lead_uid == lead.lead_uid)
    ).scalar_one() + 1

    event = FundingEvent(
        lead_uid=lead.lead_uid,
        funded_amount=funded_amount,
        funded_date=funded_date,
        funded_date_precision=funded_date_precision,
        term_weeks=term_weeks,
        factor_rate=factor_rate,
        payment_amt=payment_amt,
        payment_freq=payment_freq,
        lender=lender,
        position_number=position_number,
        notes=notes,
    )
    db.add(event)

    lead.original_funded_amount = funded_amount
    lead.funded_date = funded_date
    lead.funded_date_precision = funded_date_precision
    if payment_amt is not None:
        lead.payment_amt = payment_amt
    if payment_freq is not None:
        lead.payment_freq = payment_freq
    if lender is not None:
        lead.lender = lender

    db.commit()
    db.refresh(event)
    return event
