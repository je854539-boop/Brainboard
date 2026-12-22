import uuid
from datetime import date, datetime

from pgvector.sqlalchemy import Vector
from sqlalchemy import Boolean, Date, DateTime, Enum as SAEnum, ForeignKey, Numeric, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.sql import func

from app.database import Base
from app.models.enums import (
    ActivityEventType,
    ActivitySource,
    BrainMode,
    CallAnalysisStatus,
    CoBroker,
    DatePrecision,
    DialerCallDirection,
    DialerCallStatus,
    DialerCampaignType,
    DialerDisposition,
    GeofenceEventType,
    LeadContributionReason,
    MasterLogStatus,
    SiloCandidateStatus,
    SiloName,
    TelemetrySource,
    WaterwayTriggerType,
)


def _pg_enum(enum_cls, name: str) -> SAEnum:
    """SQLAlchemy's Enum type persists the Python member *name* by default
    (e.g. "NICK_F"). Our enum values are the canonical validated strings
    (e.g. "Nick F") that must match the Google Sheet string-for-string, so
    every enum column must be declared through this helper instead of
    calling SAEnum(...) directly."""
    return SAEnum(enum_cls, name=name, values_callable=lambda e: [member.value for member in e])


class MasterLogEntry(Base):
    """Mirrors Master Log V2 (columns A-T -- see
    app/services/google/sheets_sync.py::MASTER_LOG_COLUMN_FIELDS for the
    exact column-to-field mapping, kept in lockstep with
    apps_script/Code.gs's ML_COL_* constants).

    follow_up_date and notes push to the linked Calendar event on edit
    (onMasterLogEdit); dossier_drive_link/financials_link/transcripts_link
    are the three per-lead document links the dashboard surfaces as
    clickable buttons. Any columns beyond the mapped set are preserved
    verbatim in `extra_columns` (JSONB) so the sheet round-trips without
    lossy remapping.
    """

    __tablename__ = "master_log_entries"

    lead_uid: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)

    business_name: Mapped[str] = mapped_column(String(256), nullable=False)
    contact_name: Mapped[str | None] = mapped_column(String(256))
    phone: Mapped[str | None] = mapped_column(String(64))
    email: Mapped[str | None] = mapped_column(String(256))

    co_broker: Mapped[CoBroker] = mapped_column(_pg_enum(CoBroker, "co_broker"), nullable=False)
    status: Mapped[MasterLogStatus] = mapped_column(
        _pg_enum(MasterLogStatus, "master_log_status"), nullable=False, default=MasterLogStatus.NEW_LEAD
    )

    # MCA intake fields (from the lead intake terminal)
    state: Mapped[str | None] = mapped_column(String(64))
    annual_revenue: Mapped[float | None] = mapped_column(Numeric(14, 2))
    lender: Mapped[str | None] = mapped_column(String(256))
    payment_amt: Mapped[float | None] = mapped_column(Numeric(14, 2))
    payment_freq: Mapped[str | None] = mapped_column(String(64))
    current_balance: Mapped[float | None] = mapped_column(Numeric(14, 2))
    open_positions: Mapped[int | None] = mapped_column()
    credit_score: Mapped[int | None] = mapped_column()

    # What this position actually started at and when it funded -- the
    # real "original balance" reference that additional_position_eligibility
    # previously had to guess at from whatever balance a note happened to
    # mention first (see services/floor_language.py). funded_date_precision
    # tells every consumer whether funded_date's day-of-month is real or a
    # MONTH-only placeholder (see DatePrecision's docstring).
    original_funded_amount: Mapped[float | None] = mapped_column(Numeric(14, 2))
    funded_date: Mapped[date | None] = mapped_column(Date)
    funded_date_precision: Mapped[DatePrecision | None] = mapped_column(_pg_enum(DatePrecision, "date_precision"))

    follow_up_date: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    notes: Mapped[str | None] = mapped_column(Text)
    dossier_drive_link: Mapped[str | None] = mapped_column(String(1024))
    financials_link: Mapped[str | None] = mapped_column(String(1024))
    transcripts_link: Mapped[str | None] = mapped_column(String(1024))

    calendar_event_id: Mapped[str | None] = mapped_column(String(256))
    # The floor's color code, read straight off the linked Calendar event
    # (Google's colorId "1".."11"; NULL = the calendar's default color).
    # calendar_color_seen_at distinguishes "event read, no color set"
    # (Default) from "never read yet" (fall back to status) -- see
    # services/color_key.py::effective_stage.
    calendar_color_id: Mapped[str | None] = mapped_column(String(8))
    calendar_color_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    extra_columns: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)

    # Not sheet columns (the A-T mapping above is fixed) -- same "extra
    # structured field beyond the sheet mirror" precedent as
    # SiloCandidate.latitude/longitude. Set once, at conversion time, by
    # pipeline.convert_or_update_silo_candidate; NULL for a lead entered
    # directly (intake form, Sheet row typed by hand). This is what lets
    # Brain know a lead originated from silo lead-gen instead of manual
    # intake, and which silo/telemetry source specifically -- without
    # touching the Master Log V2 sheet layout at all.
    source_silo: Mapped[SiloName | None] = mapped_column(_pg_enum(SiloName, "silo_name"))
    source_channel: Mapped[TelemetrySource | None] = mapped_column(_pg_enum(TelemetrySource, "telemetry_source"))

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    status_history: Mapped[list["StatusHistory"]] = relationship(
        back_populates="lead", cascade="all, delete-orphan"
    )
    hazard_snapshot: Mapped["HazardSnapshot"] = relationship(
        back_populates="lead", uselist=False, cascade="all, delete-orphan"
    )
    activity_events: Mapped[list["LeadActivityEvent"]] = relationship(
        back_populates="lead", cascade="all, delete-orphan"
    )
    funding_events: Mapped[list["FundingEvent"]] = relationship(
        back_populates="lead", cascade="all, delete-orphan", order_by="FundingEvent.funded_date"
    )


class StatusHistory(Base):
    """Append-only log of pipeline status transitions per lead. Backs both
    the Kaplan-Meier survival curve (time-to-Funded / time-to-attrition)
    and the empirical Markov stage-to-stage transition matrix."""

    __tablename__ = "status_history"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    lead_uid: Mapped[uuid.UUID] = mapped_column(ForeignKey("master_log_entries.lead_uid", ondelete="CASCADE"))
    from_status: Mapped[MasterLogStatus | None] = mapped_column(_pg_enum(MasterLogStatus, "master_log_status"))
    to_status: Mapped[MasterLogStatus] = mapped_column(_pg_enum(MasterLogStatus, "master_log_status"))
    changed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    lead: Mapped["MasterLogEntry"] = relationship(back_populates="status_history")


class FundingEvent(Base):
    """Append-only log of every time this lead/merchant actually got
    funded -- a real one-to-many relationship (a repeat merchant funded
    4 times has 4 rows here), not a single scalar that would lose all
    but the most recent funding the way MasterLogEntry.original_funded_
    amount/funded_date would if overwritten on each stack. This is the
    authoritative history; MasterLogEntry.original_funded_amount/
    funded_date/funded_date_precision stay as a denormalized "most
    recent funding" projection (kept in sync by pipeline.record_funding_
    event) so the existing floor_language eligibility functions -- which
    take plain scalar args, not DB-aware lead objects -- don't need
    rewriting to consume this table directly. position_number is this
    funding's order for THIS merchant (1st, 2nd, 3rd...), independent of
    MasterLogEntry.open_positions (which can include positions held with
    OTHER lenders this firm never funded)."""

    __tablename__ = "funding_events"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    lead_uid: Mapped[uuid.UUID] = mapped_column(ForeignKey("master_log_entries.lead_uid", ondelete="CASCADE"))
    funded_amount: Mapped[float] = mapped_column(Numeric(14, 2), nullable=False)
    funded_date: Mapped[date | None] = mapped_column(Date)
    funded_date_precision: Mapped[DatePrecision | None] = mapped_column(_pg_enum(DatePrecision, "date_precision"))
    term_weeks: Mapped[float | None] = mapped_column(Numeric(6, 1))
    factor_rate: Mapped[float | None] = mapped_column(Numeric(5, 3))
    payment_amt: Mapped[float | None] = mapped_column(Numeric(14, 2))
    payment_freq: Mapped[str | None] = mapped_column(String(64))
    lender: Mapped[str | None] = mapped_column(String(256))
    position_number: Mapped[int | None] = mapped_column()
    notes: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    lead: Mapped["MasterLogEntry"] = relationship(back_populates="funding_events")


class SiloCandidate(Base):
    """Mirrors the 8-column macro silo tab schema.

      Col A -> company_name
      Col B -> contact_name
      Col C -> phone
      Col D -> source_reference   (e.g. filing/manifest/parcel reference)
      Col E -> notes
      Col F -> dossier_drive_link
      Col G -> score
      Col H -> status (pending / converted / dismissed)
    """

    __tablename__ = "silo_candidates"

    candidate_uid: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    silo: Mapped[SiloName] = mapped_column(_pg_enum(SiloName, "silo_name"), nullable=False)

    company_name: Mapped[str] = mapped_column(String(256), nullable=False)  # Col A
    contact_name: Mapped[str | None] = mapped_column(String(256))  # Col B
    phone: Mapped[str | None] = mapped_column(String(64))  # Col C
    source_reference: Mapped[str | None] = mapped_column(String(512))  # Col D
    notes: Mapped[str | None] = mapped_column(Text)  # Col E
    dossier_drive_link: Mapped[str | None] = mapped_column(String(1024))  # Col F
    # Not a sheet column (the 8-column silo tab schema above is fixed) --
    # same "extra structured field beyond the sheet mirror" precedent as
    # latitude/longitude below. Populated by the CME Macro Funnel
    # waterfall's stage 4 contact enrichment, see silo_leadgen.py.
    email: Mapped[str | None] = mapped_column(String(256))
    score: Mapped[float | None] = mapped_column(Numeric(6, 2))  # Col G
    status: Mapped[SiloCandidateStatus] = mapped_column(
        _pg_enum(SiloCandidateStatus, "silo_candidate_status"),
        nullable=False,
        default=SiloCandidateStatus.PENDING,
    )  # Col H

    converted_lead_uid: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("master_log_entries.lead_uid", ondelete="SET NULL")
    )

    # Not a sheet column -- same precedent as email/latitude/longitude.
    # The specific telemetry provider that identified this candidate,
    # parsed once at creation time from source_reference's existing
    # "[provider] ..." tag convention (see
    # silo_leadgen.py::_infer_origin_source) into a real, queryable
    # column instead of leaving conversion-rate-by-source analytics
    # dependent on parsing free text every time. NULL only if a
    # candidate's source_reference somehow doesn't carry a recognized
    # tag -- shouldn't happen given every creation site sets one, but
    # not force-defaulted to a guess if it does.
    origin_source: Mapped[TelemetrySource | None] = mapped_column(_pg_enum(TelemetrySource, "telemetry_source"))

    # Not a sheet column -- same precedent as origin_source/email above.
    # Free text matching the dialer.INDUSTRY_INBOUND_GREETINGS /
    # DialerNumberPool.industry_tag vocabulary, from either a real
    # source-file Industry value or the free keyword classifier (see
    # app/services/industry_classifier.py). NOT read by
    # personalized_greeting_for_caller for an already-identified caller
    # (that uses SIGNAL_PHRASES keyed by origin_source instead) -- this
    # column's real jobs are sheet/notes transparency, ad-targeting
    # segmentation, and picking which industry-tagged number pool a
    # campaign for this segment should dial out from.
    industry_tag: Mapped[str | None] = mapped_column(String(64))

    # Nullable, populated only when the identifying telemetry actually
    # carried real coordinates (currently: Regrid parcel GeoJSON geometry,
    # see silo_leadgen.py::_identify_via_regrid) -- most silos have no
    # inherent geo signal in their source data, and those candidates
    # simply have no position rather than a guessed one. Powers the
    # globe's silo-funnel-lifecycle layer (creation -> conversion ->
    # funded), see app/routers/silo.py::candidates_geo.
    latitude: Mapped[float | None] = mapped_column(Numeric(9, 6))
    longitude: Mapped[float | None] = mapped_column(Numeric(9, 6))

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class TelemetryEvent(Base):
    """Raw macro-surveillance ingestion record from an external data
    provider, optionally linked to a lead/candidate UUID and embedded via
    pgvector for semantic dossier correlation."""

    __tablename__ = "telemetry_events"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    source: Mapped[TelemetrySource] = mapped_column(_pg_enum(TelemetrySource, "telemetry_source"), nullable=False)
    entity_uid: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), index=True)
    title: Mapped[str] = mapped_column(String(512), nullable=False)
    payload: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    embedding: Mapped[list[float] | None] = mapped_column(Vector(1536))
    ingested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class HazardSnapshot(Base):
    """Cached latest hazard-engine output for a lead, refreshed whenever
    the Kaplan-Meier / Markov engine recomputes."""

    __tablename__ = "hazard_snapshots"

    lead_uid: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("master_log_entries.lead_uid", ondelete="CASCADE"), primary_key=True
    )
    survival_probability: Mapped[float] = mapped_column(Numeric(5, 4), nullable=False)
    days_in_stage: Mapped[int] = mapped_column(nullable=False, default=0)
    next_stage_transition_probability: Mapped[float | None] = mapped_column(Numeric(5, 4))
    computed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    lead: Mapped["MasterLogEntry"] = relationship(back_populates="hazard_snapshot")


class LeadActivityEvent(Base):
    """Append-only ledger of every lead-lifecycle event -- note edits,
    follow-up/Column K changes, status transitions, Calendar syncs, UI
    clicks, enrichment runs, inbound Sheet edits. This is the covariate
    stream the time-varying hazard model (hazard_engine.fit_cox_time_varying)
    consumes; StatusHistory alone only captures stage transitions."""

    __tablename__ = "lead_activity_events"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    lead_uid: Mapped[uuid.UUID] = mapped_column(ForeignKey("master_log_entries.lead_uid", ondelete="CASCADE"), index=True)
    event_type: Mapped[ActivityEventType] = mapped_column(_pg_enum(ActivityEventType, "activity_event_type"), nullable=False)
    source: Mapped[ActivitySource] = mapped_column(_pg_enum(ActivitySource, "activity_source"), nullable=False)
    field_name: Mapped[str | None] = mapped_column(String(128))
    old_value: Mapped[str | None] = mapped_column(Text)
    new_value: Mapped[str | None] = mapped_column(Text)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)

    lead: Mapped["MasterLogEntry"] = relationship(back_populates="activity_events")


class EnrichmentResult(Base):
    """Targeted per-lead/per-candidate enrichment lookup result (as
    opposed to TelemetryEvent's passive macro-silo sweeps). `entity_uid`
    matches a lead_uid or candidate_uid -- whichever was enriched."""

    __tablename__ = "enrichment_results"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    entity_uid: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), index=True, nullable=False)
    source: Mapped[TelemetrySource] = mapped_column(_pg_enum(TelemetrySource, "telemetry_source"), nullable=False)
    payload: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    confidence: Mapped[float | None] = mapped_column(Numeric(5, 4))
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ShadowScore(Base):
    """A logged prediction from the Brain scoring engine. Every lead gets
    scored on every recompute regardless of mode; `mode` records whether
    the Brain was still in SHADOW (silent, pre-1000-lead) or LIVE
    (surfaced as a recommendation) at the time of that prediction, so
    shadow-era predictions can be back-tested once outcomes land."""

    __tablename__ = "shadow_scores"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    lead_uid: Mapped[uuid.UUID] = mapped_column(ForeignKey("master_log_entries.lead_uid", ondelete="CASCADE"), index=True)
    predicted_funded_probability: Mapped[float] = mapped_column(Numeric(5, 4), nullable=False)
    model_version: Mapped[str] = mapped_column(String(64), nullable=False)
    mode: Mapped[BrainMode] = mapped_column(_pg_enum(BrainMode, "brain_mode"), nullable=False)
    training_set_size: Mapped[int] = mapped_column(nullable=False)
    computed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)


class GlobeSignal(Base):
    """A geolocated ping plotted on the 3D globe -- Global Fishing Watch
    4Wings vessel-activity tiles, GDELT conflict-zone events, etc."""

    __tablename__ = "globe_signals"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    source: Mapped[TelemetrySource] = mapped_column(_pg_enum(TelemetrySource, "telemetry_source"), nullable=False)
    latitude: Mapped[float] = mapped_column(Numeric(9, 6), nullable=False)
    longitude: Mapped[float] = mapped_column(Numeric(9, 6), nullable=False)
    intensity: Mapped[float | None] = mapped_column(Numeric(10, 4))
    title: Mapped[str] = mapped_column(String(512), nullable=False)
    payload: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    entity_uid: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), index=True)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)


class CallRecording(Base):
    """A post-call analysis run via Deepgram Nova on an already-recorded
    call (uploaded file or a URL to one already hosted, e.g. in a Drive
    dossier, or a SignalWire dialer recording -- see DialerCallAttempt).
    This model only analyzes recordings after the fact; it does not itself
    place, receive, or route calls -- that live telephony path is
    DialerCampaign/DialerCallAttempt via services/signalwire_adapter.py.
    `lead_uid` is nullable because a call may get analyzed before the lead
    is formally intaken off the dialer."""

    __tablename__ = "call_recordings"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    lead_uid: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("master_log_entries.lead_uid", ondelete="SET NULL"), index=True
    )
    source_label: Mapped[str] = mapped_column(String(512), nullable=False)
    audio_url: Mapped[str | None] = mapped_column(String(1024))
    status: Mapped[CallAnalysisStatus] = mapped_column(
        _pg_enum(CallAnalysisStatus, "call_analysis_status"), nullable=False, default=CallAnalysisStatus.PENDING
    )
    transcript: Mapped[str | None] = mapped_column(Text)
    summary: Mapped[str | None] = mapped_column(Text)
    sentiment: Mapped[dict | None] = mapped_column(JSONB)
    speakers: Mapped[dict | None] = mapped_column(JSONB)
    duration_seconds: Mapped[float | None] = mapped_column(Numeric(10, 2))
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class WaterwayTelemetrySnapshot(Base):
    """One raw per-poll observation from the river surveillance engine
    (see services/river_surveillance.py) -- a USACE lock-status/queue
    reading or a Datalastic vessel position. Typed columns for the fields
    the friction-index and baseline-learning math actually queries/
    aggregates on; everything else stays in `payload`, same split as
    TelemetryEvent."""

    __tablename__ = "waterway_telemetry_snapshots"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    source: Mapped[TelemetrySource] = mapped_column(_pg_enum(TelemetrySource, "telemetry_source"), nullable=False)
    zone_name: Mapped[str] = mapped_column(String(256), nullable=False, index=True)
    mmsi: Mapped[str | None] = mapped_column(String(32), index=True)
    imo: Mapped[str | None] = mapped_column(String(32), index=True)
    vessel_name: Mapped[str | None] = mapped_column(String(256))
    latitude: Mapped[float | None] = mapped_column(Numeric(9, 6))
    longitude: Mapped[float | None] = mapped_column(Numeric(9, 6))
    speed_knots: Mapped[float | None] = mapped_column(Numeric(6, 2))
    draft_meters: Mapped[float | None] = mapped_column(Numeric(6, 2))
    payload: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)


class GeofenceEvent(Base):
    """A classified event derived from WaterwayTelemetrySnapshot rows --
    a vessel entering/exiting a monitored zone, going velocity-anomalous
    inside a restricted channel, queuing at a lock (AIS proxy), or a real
    CWMS gate-change closure. `entity_uid` is set only when cargo
    cross-reference (Import Genius/SeaVantage) resolved a company for the
    vessel -- see river_surveillance.py::_resolve_entity."""

    __tablename__ = "geofence_events"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    zone_name: Mapped[str] = mapped_column(String(256), nullable=False, index=True)
    event_type: Mapped[GeofenceEventType] = mapped_column(_pg_enum(GeofenceEventType, "geofence_event_type"), nullable=False)
    mmsi: Mapped[str | None] = mapped_column(String(32), index=True)
    imo: Mapped[str | None] = mapped_column(String(32))
    vessel_name: Mapped[str | None] = mapped_column(String(256))
    speed_knots: Mapped[float | None] = mapped_column(Numeric(6, 2))
    stationary_minutes: Mapped[int | None] = mapped_column()
    entity_uid: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), index=True)
    detail: Mapped[str | None] = mapped_column(Text)
    source_reference: Mapped[str | None] = mapped_column(String(512))
    detected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)


class WaterwayFrictionMetric(Base):
    """A computed congestion/friction score for one monitored zone at one
    point in time -- composite of USACE lock delay/closure activity and
    Datalastic velocity-anomaly density, see
    river_surveillance.py::compute_friction_index."""

    __tablename__ = "waterway_friction_metrics"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    zone_name: Mapped[str] = mapped_column(String(256), nullable=False, index=True)
    friction_score: Mapped[float] = mapped_column(Numeric(6, 2), nullable=False)
    avg_lock_delay_hours: Mapped[float | None] = mapped_column(Numeric(8, 2))
    active_queue_count: Mapped[int | None] = mapped_column()
    velocity_anomaly_count: Mapped[int | None] = mapped_column()
    baseline_transit_hours: Mapped[float | None] = mapped_column(Numeric(8, 2))
    computed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)


class PersistedMacroSignal(Base):
    """Durable row for a classified GDELT-origin MacroSignal
    (silo_leadgen.py) -- the raw headline already lives in TelemetryEvent
    the moment it's ingested, but the INTERPRETATION a GDELT sweep
    derives from it (which commodity, which direction, which US state if
    the headline/LLM extraction named one) previously only existed as an
    in-memory MacroSignal for the duration of one run_silo_leadgen call,
    then evaporated. This table is what lets river_surveillance.py -- a
    completely separate engine, polling on its own schedule -- later ask
    "was there a real, cited news reason behind this zone's behavior,"
    instead of every trigger firing blind to why. See
    silo_leadgen.py::_persist_macro_signal (the only writer) and
    river_surveillance.py::_find_corroborating_signal (the only reader).

    `state` is null for the large majority of signals -- most GDELT
    coverage here is deliberately nationwide (see each _gdelt_*_signals
    docstring in silo_leadgen.py for why), not because extraction failed.
    """

    __tablename__ = "persisted_macro_signals"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    kind: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    source_reference: Mapped[str | None] = mapped_column(String(512))
    commodity: Mapped[str | None] = mapped_column(String(128), index=True)
    signal_type: Mapped[str | None] = mapped_column(String(32))
    state: Mapped[str | None] = mapped_column(String(2), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)


class WaterwayTrigger(Base):
    """One firing of the trigger matrix (distress or expansion). This is
    the actionable output of the whole engine -- when `entity_uid`
    resolves to a real lead, river_surveillance.py appends an audit-trail
    line to that lead's notes via pipeline.update_lead_fields (same path
    every other pipeline mutation uses, so Sheet push + Calendar sync +
    activity logging all fire normally); when it doesn't resolve, the
    trigger still gets recorded here so the signal isn't lost."""

    __tablename__ = "waterway_triggers"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    trigger_type: Mapped[WaterwayTriggerType] = mapped_column(_pg_enum(WaterwayTriggerType, "waterway_trigger_type"), nullable=False)
    entity_uid: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), index=True)
    company_name_guess: Mapped[str | None] = mapped_column(String(256))
    zone_name: Mapped[str | None] = mapped_column(String(256))
    detail: Mapped[str] = mapped_column(Text, nullable=False)
    source_reference: Mapped[str | None] = mapped_column(String(512))
    # Annotation only, never a gate: vessel/dock behavior alone still
    # fires every trigger below exactly as before. When a persisted
    # GDELT signal corroborates it (see river_surveillance.py::
    # _find_corroborating_signal), these two columns carry the "why" so
    # a broker's note cites a real headline instead of a bare heuristic
    # number, and trigger_performance_report can measure whether
    # corroborated triggers actually convert at a different rate than
    # uncorroborated ones.
    gdelt_corroborated: Mapped[bool] = mapped_column(nullable=False, default=False)
    gdelt_context: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)


class DialerNumberPool(Base):
    """A named group of SignalWire numbers assigned to campaigns as caller
    ID -- e.g. one pool of local-presence numbers for merchant follow-up,
    a separate pool for pitching a different program, per the request."""

    __tablename__ = "dialer_number_pools"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(256), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    # Free text, not an enum -- used only to pick an inbound TTS greeting
    # (see services/dialer.py::INDUSTRY_INBOUND_GREETINGS) when a merchant
    # calls back a number in this pool, e.g. "Trucking & Logistics" for a
    # UCC Batch Silo trucking-tier pool. NULL -> the inbound webhook falls
    # back to the existing generic greeting-less ring-group flow, so every
    # pool that predates this column keeps behaving exactly as before.
    industry_tag: Mapped[str | None] = mapped_column(String(128))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    numbers: Mapped[list["DialerNumber"]] = relationship(back_populates="pool", cascade="all, delete-orphan")


class DialerNumber(Base):
    """One SignalWire phone number available for outbound caller ID.
    `area_code` drives local-presence selection in services/dialer.py
    (match the lead's own area code where possible); `label` is a free-text
    tag for what the number is used for (e.g. "NY merchant follow-up" vs
    "Program B pitch line") -- numbers themselves are still provisioned in
    the SignalWire dashboard/API, this table just tracks which ones
    Brainboard is allowed to dial out from and why."""

    __tablename__ = "dialer_numbers"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    pool_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("dialer_number_pools.id", ondelete="CASCADE"), nullable=False)
    phone_number: Mapped[str] = mapped_column(String(32), nullable=False, unique=True)  # E.164, e.g. +19175551234
    area_code: Mapped[str | None] = mapped_column(String(8), index=True)
    label: Mapped[str | None] = mapped_column(String(256))
    signalwire_number_sid: Mapped[str | None] = mapped_column(String(64))
    is_active: Mapped[bool] = mapped_column(nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    pool: Mapped["DialerNumberPool"] = relationship(back_populates="numbers")


class DialerCampaign(Base):
    """A SignalWire outbound calling campaign. `lead_filter` selects which
    leads populate the dial queue (services/dialer.py::build_dial_queue) --
    e.g. {"calendar": true, "silos": ["CME Macro Funnel"], "master_log_statuses":
    ["New lead"]} -- kept as JSONB rather than a fixed set of columns since
    the source mix (calendar leads / specific Sheet leads / silo-assigned
    candidates) is exactly the kind of ad hoc, evolving filter every other
    JSONB payload/extra_columns field in this schema already exists for.
    Two more keys apply only alongside "silos", to siphon a deliberate test
    slice instead of dialing a whole silo: "min_score" (e.g. 70, only the
    strongest-scored candidates) and "notes_contains" (e.g.
    ["ASIA SOURCING CONFIRMED"], matched as an OR against each candidate's
    own notes). This is how a specific signal or score band gets its own
    campaign, so its real call outcomes can be attributed back to it via
    silo_leadgen.py::_signal_performance_report instead of being blended
    into one undifferentiated dial list.

    A fifth key, "shard" (e.g. {"of": 2, "index": 0}), applies on top of
    any of the above to split the SAME filtered pool across two or more
    campaigns with zero overlap -- e.g. two callers working the same
    medium-score tier without either one's attempts affecting what the
    other's queue contains, see services/dialer.py::build_dial_queue.
    `caller_connect_number` is the simple "ring me when the lead answers"
    number -- bridging one outbound call leg to the user's own phone. This
    is NOT the deferred live patch-in/double-dial (bridging a *second*,
    already-in-progress company-dialer call) -- that needs SignalWire
    conferencing and is explicitly a follow-up phase."""

    __tablename__ = "dialer_campaigns"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(256), nullable=False)
    campaign_type: Mapped[DialerCampaignType] = mapped_column(
        _pg_enum(DialerCampaignType, "dialer_campaign_type"), nullable=False, default=DialerCampaignType.OUTBOUND
    )
    number_pool_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("dialer_number_pools.id", ondelete="SET NULL"))
    lead_filter: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    caller_connect_number: Mapped[str | None] = mapped_column(String(32))
    # When true, outbound_laml bridges an answered call to every active
    # InboundRingTarget simultaneously (same ring-group <Dial> pattern
    # already used for inbound), instead of the single
    # caller_connect_number above -- "first available desk takes the
    # live lead." Default false keeps every existing campaign's
    # single-number bridge behavior exactly as it was.
    bridge_to_ring_roster: Mapped[bool] = mapped_column(nullable=False, default=False)
    # Agent-first (click-to-call) mode: the rep's own phone
    # (caller_connect_number, e.g. their work Android) is rung FIRST, and
    # the merchant is only dialed once the rep answers. If the rep is busy
    # on another line (the company dialer), they just don't pick up and the
    # merchant is never called -- no merchant ever answers to dead air, so
    # faster pacing can't create abandoned calls. Default false keeps every
    # existing merchant-first campaign exactly as it was.
    agent_first: Mapped[bool] = mapped_column(nullable=False, default=False, server_default="false")
    # A publicly reachable URL to a real recording of the broker pitching
    # (not a synthetic/AI voice -- deliberately, see routers/dialer.py's
    # outbound_laml docstring). When set, an answered call plays this and
    # gathers a keypress before bridging; when unset, an answered call
    # bridges straight to caller_connect_number as before (legacy/simple
    # mode). Brainboard doesn't host/upload this file -- paste a link to
    # one already hosted (Drive shareable link, S3, etc.), same "URL, not
    # upload" pattern as CallFromUrlRequest.
    pitch_recording_url: Mapped[str | None] = mapped_column(String(1024))
    max_attempts_per_lead: Mapped[int] = mapped_column(nullable=False, default=3)
    # Hard ceiling on how many unique leads/candidates this campaign will
    # ever pull into one dial queue (services/dialer.py::build_dial_queue
    # truncates to this, keeping highest-priority entries). Compliance
    # guardrail, not a visibility nicety like dialer_daily_capacity --
    # deliberately clamped to never exceed 1000 regardless of what's
    # passed in, so one campaign can never quietly grow into
    # mass-unsolicited-calling territory.
    max_list_size: Mapped[int] = mapped_column(nullable=False, default=1000)
    is_active: Mapped[bool] = mapped_column(nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    number_pool: Mapped["DialerNumberPool | None"] = relationship()
    attempts: Mapped[list["DialerCallAttempt"]] = relationship(back_populates="campaign", cascade="all, delete-orphan")


class DialerCallAttempt(Base):
    """One placed (or attempted) outbound call. `status` is the raw
    SignalWire call-progress webhook value; `disposition` is the human
    purge/advance decision made from the campaign dashboard afterward --
    see DialerDisposition. Advancing/purging routes through the existing
    pipeline.convert_or_update_silo_candidate / update_lead_status, same
    as the manual silo Convert/Dismiss buttons, so Sheet push + Calendar
    sync + activity logging all fire normally regardless of whether the
    mutation originated from a click or a call outcome."""

    __tablename__ = "dialer_call_attempts"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    # Nullable: an inbound call isn't placed by any outbound campaign --
    # see direction below. Every outbound attempt still always has one.
    campaign_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("dialer_campaigns.id", ondelete="CASCADE"), index=True)
    direction: Mapped[DialerCallDirection] = mapped_column(
        _pg_enum(DialerCallDirection, "dialer_call_direction"), nullable=False, default=DialerCallDirection.OUTBOUND
    )
    lead_uid: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("master_log_entries.lead_uid", ondelete="SET NULL"), index=True
    )
    silo_candidate_uid: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("silo_candidates.candidate_uid", ondelete="SET NULL"), index=True
    )
    from_number_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("dialer_numbers.id", ondelete="SET NULL"))
    to_number: Mapped[str] = mapped_column(String(32), nullable=False)
    attempt_number: Mapped[int] = mapped_column(nullable=False, default=1)
    signalwire_call_sid: Mapped[str | None] = mapped_column(String(64), index=True)
    status: Mapped[DialerCallStatus] = mapped_column(
        _pg_enum(DialerCallStatus, "dialer_call_status"), nullable=False, default=DialerCallStatus.QUEUED
    )
    recording_url: Mapped[str | None] = mapped_column(String(1024))
    duration_seconds: Mapped[float | None] = mapped_column(Numeric(10, 2))
    disposition: Mapped[DialerDisposition] = mapped_column(
        _pg_enum(DialerDisposition, "dialer_disposition"), nullable=False, default=DialerDisposition.UNSET
    )
    # Inbound-only: which ring-group target actually answered, set by the
    # per-leg statusCallback in the inbound webhook flow (see
    # services/dialer.py's ring-group docstring for what's confirmed vs
    # assumed about that mechanism). NULL for outbound, and NULL for an
    # inbound call nobody picked up (falls to voicemail instead).
    answered_by_co_broker: Mapped[CoBroker | None] = mapped_column(_pg_enum(CoBroker, "co_broker"))
    error: Mapped[str | None] = mapped_column(Text)
    # Frozen brain prediction at placement (services/dialer_loop.py): tier A-D
    # by score quartile of that day's pool, the reason, and whether this was
    # a random explore (control) call. Written before any outcome exists.
    queue_tier: Mapped[str | None] = mapped_column(String(8))
    queue_reason: Mapped[str | None] = mapped_column(String(512))
    explore: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="false")
    touch_logged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lead_source_logged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    placed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    campaign: Mapped["DialerCampaign | None"] = relationship(back_populates="attempts")


class InboundRingTarget(Base):
    """One phone that rings when a merchant calls a SignalWire number back
    -- the "5 cell phones" (you + 4 brokers) ring simultaneously; whoever
    answers first gets connected, the rest stop ringing automatically
    (see services/dialer.py's ring-group builder). co_broker links the
    ringing phone to a name for attribution -- see LeadContributor."""

    __tablename__ = "inbound_ring_targets"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    co_broker: Mapped[CoBroker] = mapped_column(_pg_enum(CoBroker, "co_broker"), nullable=False)
    phone_number: Mapped[str] = mapped_column(String(32), nullable=False)  # E.164, e.g. +19175551234
    is_active: Mapped[bool] = mapped_column(nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class LeadContributor(Base):
    """Additive credit ledger for a lead beyond its single primary
    MasterLogEntry.co_broker -- e.g. "whoever answers an inbound call
    gets added to the deal, there's enough $ to go around" per the
    explicit product decision this was built from. Never replaces or
    mutates the primary co_broker column; this is purely additive so
    commission-split reporting has a real, queryable trail of who
    touched a deal and why, instead of a single mutable owner field that
    can only ever tell one story."""

    __tablename__ = "lead_contributors"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    lead_uid: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("master_log_entries.lead_uid", ondelete="CASCADE"), nullable=False, index=True
    )
    co_broker: Mapped[CoBroker] = mapped_column(_pg_enum(CoBroker, "co_broker"), nullable=False)
    reason: Mapped[LeadContributionReason] = mapped_column(
        _pg_enum(LeadContributionReason, "lead_contribution_reason"), nullable=False
    )
    credited_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


# ---------------------------------------------------------------------------
# Floor ledger -- the attempt-level and stage-level history the floor (and
# the Brainboard sweeps) already keep in the spreadsheet's Touch Log,
# Color Log, Deal History and Lender Response tabs. Mirrored here read-only
# by services/floor_ledger.py (full replace per tab on every pull -- the
# Sheet stays the source of truth) so the Brain can learn from every dial,
# pickup, promise and lender answer instead of only from funded-vs-dead.
# Rows link to a lead by Google Calendar event id; lead_uid is filled when a
# MasterLogEntry carries that calendar_event_id, and is NULL otherwise (the
# step models key on calendar_event_id, so an unlinked row still counts).
# ---------------------------------------------------------------------------


class FloorTouchEvent(Base):
    """One attempt from the 'Touch Log' tab (columns A-O, R angle, S levers)."""

    __tablename__ = "floor_touch_events"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    sheet_row: Mapped[int] = mapped_column(nullable=False, index=True)
    occurred_on: Mapped[date | None] = mapped_column(Date, index=True)
    occurred_time: Mapped[str | None] = mapped_column(String(8))  # "HH:MM" ET, NULL when the note had no time
    lead_name: Mapped[str | None] = mapped_column(String(512))
    calendar_event_id: Mapped[str | None] = mapped_column(String(256), index=True)
    lead_uid: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("master_log_entries.lead_uid", ondelete="SET NULL"), index=True
    )
    voice: Mapped[str | None] = mapped_column(String(64))
    line: Mapped[str | None] = mapped_column(String(64))
    alias: Mapped[str | None] = mapped_column(String(64))
    channel: Mapped[str | None] = mapped_column(String(32))
    result: Mapped[str | None] = mapped_column(String(32), index=True)
    handoff_chain: Mapped[str | None] = mapped_column(String(256))
    merchant_said: Mapped[str | None] = mapped_column(Text)
    promise_due: Mapped[str | None] = mapped_column(String(64))
    color_at_time: Mapped[str | None] = mapped_column(String(32))
    evidence: Mapped[str | None] = mapped_column(Text)
    source: Mapped[str | None] = mapped_column(String(64))
    angle: Mapped[str | None] = mapped_column(String(96))  # col R, "PRIMARY / SECOND" (floor_ledger.ANGLES)
    levers: Mapped[str | None] = mapped_column(String(256))  # col S, comma-separated (app.services.levers)
    ingested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class FloorColorMove(Base):
    """One calendar color change from the 'Color Log' tab."""

    __tablename__ = "floor_color_moves"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    sheet_row: Mapped[int] = mapped_column(nullable=False, index=True)
    seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=False), index=True)
    lead_name: Mapped[str | None] = mapped_column(String(512), index=True)
    phone: Mapped[str | None] = mapped_column(String(64))
    old_color: Mapped[str | None] = mapped_column(String(32))
    new_color: Mapped[str | None] = mapped_column(String(32))
    stage: Mapped[str | None] = mapped_column(String(128))
    reason: Mapped[str | None] = mapped_column(Text)
    revisit_on: Mapped[date | None] = mapped_column(Date)
    worked_by: Mapped[str | None] = mapped_column(String(256))
    ingested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class FloorDealMilestone(Base):
    """One stage tag from the 'Deal History' tab (LEAD_CREATED, DOCS_IN,
    SUBMITTED, OFFER, FUNDED, LOST, PRIOR_FUNDING ...)."""

    __tablename__ = "floor_deal_milestones"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    sheet_row: Mapped[int] = mapped_column(nullable=False, index=True)
    occurred_on: Mapped[date | None] = mapped_column(Date, index=True)
    lead_name: Mapped[str | None] = mapped_column(String(512))
    calendar_event_id: Mapped[str | None] = mapped_column(String(256), index=True)
    lead_uid: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("master_log_entries.lead_uid", ondelete="SET NULL"), index=True
    )
    stage: Mapped[str | None] = mapped_column(String(48), index=True)
    worked_by: Mapped[str | None] = mapped_column(String(256))
    lead_source: Mapped[str | None] = mapped_column(String(256))
    evidence: Mapped[str | None] = mapped_column(Text)
    color: Mapped[str | None] = mapped_column(String(32))
    ingested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class FloorLenderResponse(Base):
    """One submission / offer / approval / decline from the 'Lender
    Response' tab (added to the Sheet 12/21/26)."""

    __tablename__ = "floor_lender_responses"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    sheet_row: Mapped[int] = mapped_column(nullable=False, index=True)
    occurred_on: Mapped[date | None] = mapped_column(Date, index=True)
    lead_name: Mapped[str | None] = mapped_column(String(512))
    calendar_event_id: Mapped[str | None] = mapped_column(String(256), index=True)
    lead_uid: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("master_log_entries.lead_uid", ondelete="SET NULL"), index=True
    )
    stage: Mapped[str | None] = mapped_column(String(32), index=True)
    lender: Mapped[str | None] = mapped_column(String(128))
    amount: Mapped[str | None] = mapped_column(String(64))
    factor: Mapped[str | None] = mapped_column(String(32))
    term: Mapped[str | None] = mapped_column(String(64))
    declined_by: Mapped[str | None] = mapped_column(String(32))
    decline_reason: Mapped[str | None] = mapped_column(Text)
    hours_to_respond: Mapped[str | None] = mapped_column(String(32))
    chain: Mapped[str | None] = mapped_column(String(256))
    note: Mapped[str | None] = mapped_column(Text)
    ingested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class FloorClaim(Base):
    """One merchant claim from the 'Said vs Real' tab: what he said (A-F),
    what the statements showed (G-K, filled by the daily sweep)."""

    __tablename__ = "floor_claims"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    sheet_row: Mapped[int] = mapped_column(nullable=False, index=True)
    said_on: Mapped[date | None] = mapped_column(Date, index=True)
    lead_name: Mapped[str | None] = mapped_column(String(512))
    calendar_event_id: Mapped[str | None] = mapped_column(String(256), index=True)
    lead_uid: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("master_log_entries.lead_uid", ondelete="SET NULL"), index=True
    )
    claim_type: Mapped[str | None] = mapped_column(String(32), index=True)
    merchant_said: Mapped[str | None] = mapped_column(Text)
    said_to: Mapped[str | None] = mapped_column(String(64))
    real: Mapped[str | None] = mapped_column(Text)
    verified_on: Mapped[date | None] = mapped_column(Date)
    verified_from: Mapped[str | None] = mapped_column(String(256))
    gap: Mapped[str | None] = mapped_column(Text)
    verdict: Mapped[str | None] = mapped_column(String(32), index=True)
    source: Mapped[str | None] = mapped_column(String(64))
    ingested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class FloorStatementMonth(Base):
    """One merchant-account-month from the 'Statement Math' tab. Account
    numbers are last-4 only on the Sheet by floor rule."""

    __tablename__ = "floor_statement_months"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    sheet_row: Mapped[int] = mapped_column(nullable=False, index=True)
    lead_name: Mapped[str | None] = mapped_column(String(512))
    calendar_event_id: Mapped[str | None] = mapped_column(String(256), index=True)
    lead_uid: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("master_log_entries.lead_uid", ondelete="SET NULL"), index=True
    )
    bank: Mapped[str | None] = mapped_column(String(128))
    month: Mapped[date | None] = mapped_column(Date, index=True)  # first of the month
    deposits: Mapped[float | None] = mapped_column(Numeric(14, 2))
    revenue: Mapped[float | None] = mapped_column(Numeric(14, 2))  # ex-financing
    end_balance: Mapped[float | None] = mapped_column(Numeric(14, 2))
    avg_balance: Mapped[float | None] = mapped_column(Numeric(14, 2))
    low_balance: Mapped[float | None] = mapped_column(Numeric(14, 2))
    low_date: Mapped[date | None] = mapped_column(Date)
    nsfs: Mapped[int | None] = mapped_column()
    lender_debits: Mapped[str | None] = mapped_column(Text)
    new_fundings: Mapped[str | None] = mapped_column(Text)
    flags: Mapped[str | None] = mapped_column(Text)
    source: Mapped[str | None] = mapped_column(String(256))
    ingested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class BrainStepScore(Base):
    """A per-lead prediction from one of the Brain's step models
    (services/step_brain.py): pickup, conversation, docs. Like ShadowScore
    it is logged on every refresh in both modes so shadow-era predictions
    can be back-tested; `mode` is per step (each step model goes LIVE on
    its own sample size and hold-out performance, not on the organic lead
    count)."""

    __tablename__ = "brain_step_scores"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    calendar_event_id: Mapped[str | None] = mapped_column(String(256), index=True)
    lead_uid: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("master_log_entries.lead_uid", ondelete="CASCADE"), index=True
    )
    lead_name: Mapped[str | None] = mapped_column(String(512))
    step: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    probability: Mapped[float] = mapped_column(Numeric(5, 4), nullable=False)
    best_line: Mapped[str | None] = mapped_column(String(64))
    best_hour: Mapped[str | None] = mapped_column(String(16))
    reasons: Mapped[list | None] = mapped_column(JSONB)
    model_version: Mapped[str] = mapped_column(String(64), nullable=False)
    mode: Mapped[str] = mapped_column(String(16), nullable=False)
    training_set_size: Mapped[int] = mapped_column(nullable=False)
    holdout_auc: Mapped[float | None] = mapped_column(Numeric(5, 4))
    computed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)


class BrainPrediction(Base):
    """Phase 5 prediction log: every lead the docs model scored on a pick
    day, frozen at the time, plus what happened after. Rows are never
    rewritten except to fill the outcome columns once the outcome window
    has passed in the ledger.

    arm: PICK (model's top list), EXPLORE (random draw from everyone else,
    so the model can be checked against chance), UNPICKED (scored, not on
    the list). propensity = chance this lead was put on the list by the
    picker, logged so the evaluation stays unbiased."""

    __tablename__ = "brain_predictions"
    __table_args__ = (UniqueConstraint("pick_date", "lead_key", name="uq_brain_predictions_day_lead"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    pick_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    made_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    lead_key: Mapped[str] = mapped_column(String(300), nullable=False, index=True)
    calendar_event_id: Mapped[str | None] = mapped_column(String(256), index=True)
    lead_name: Mapped[str | None] = mapped_column(String(512))
    color: Mapped[str | None] = mapped_column(String(32))
    model_version: Mapped[str] = mapped_column(String(64), nullable=False)
    model_mode: Mapped[str] = mapped_column(String(16), nullable=False)
    p_1d: Mapped[float] = mapped_column(Numeric(6, 4), nullable=False)
    p_3d: Mapped[float] = mapped_column(Numeric(6, 4), nullable=False)
    p_7d: Mapped[float] = mapped_column(Numeric(6, 4), nullable=False)
    p_14d: Mapped[float] = mapped_column(Numeric(6, 4), nullable=False)
    rank: Mapped[int] = mapped_column(nullable=False)
    arm: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    propensity: Mapped[float] = mapped_column(Numeric(6, 4), nullable=False)
    reasons: Mapped[list | None] = mapped_column(JSONB)
    # outcome (filled by resolve once pick_date + 7 days is inside the ledger)
    resolved_on: Mapped[date | None] = mapped_column(Date, index=True)
    worked_1d: Mapped[bool | None] = mapped_column()          # a call on the pick day or the next
    first_worked_on: Mapped[date | None] = mapped_column(Date)
    docs_on: Mapped[date | None] = mapped_column(Date)
    docs_7d: Mapped[bool | None] = mapped_column()
    docs_14d: Mapped[bool | None] = mapped_column()
