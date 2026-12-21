import datetime as dt

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database import get_db
from app.models.orm import BrainStepScore, MasterLogEntry, ShadowScore
from app.services import (brain, data_quality, docs_model, floor_ledger, lead_timeline, positions,
                          prediction_log, step_brain, text_signals)

router = APIRouter(prefix="/api/brain", tags=["brain"])


def _population_status(name: str, label: str, mode, total_leads: int, threshold: int) -> dict:
    return {
        "name": name,
        "label": label,
        "mode": mode.value,
        "total_leads": total_leads,
        "threshold": threshold,
        "leads_remaining_to_live": max(0, threshold - total_leads),
    }


@router.get("/status")
def brain_status(db: Session = Depends(get_db)):
    """Top-level mode/total_leads/threshold/leads_remaining_to_live stay
    the ORGANIC population's numbers -- unchanged shape, so nothing
    already reading this endpoint breaks. `populations` is new: all
    three independently-thresholded populations (see brain.py's
    current_mode/batch_silo_mode docstrings for why they're split),
    organic listed first so it lines up with the top-level fields above
    it."""
    mode, total_leads, threshold = brain.current_mode(db)
    ucc_mode, ucc_total, ucc_threshold = brain.ucc_batch_mode(db)
    mca_mode, mca_total, mca_threshold = brain.mca_history_batch_mode(db)
    latest = db.execute(select(ShadowScore).order_by(ShadowScore.computed_at.desc()).limit(1)).scalar_one_or_none()
    return {
        "mode": mode.value,
        "total_leads": total_leads,
        "threshold": threshold,
        "leads_remaining_to_live": max(0, threshold - total_leads),
        "model_version": latest.model_version if latest else None,
        "training_set_size": latest.training_set_size if latest else 0,
        "last_refreshed_at": latest.computed_at.isoformat() if latest else None,
        "populations": [
            _population_status("organic", "Organic Master Log", mode, total_leads, threshold),
            _population_status("ucc_batch", "UCC Batch Silo", ucc_mode, ucc_total, ucc_threshold),
            _population_status("mca_history_batch", "MCA History Batch Silo", mca_mode, mca_total, mca_threshold),
        ],
    }


@router.get("/scores")
def brain_scores(limit: int = 100, db: Session = Depends(get_db)):
    """Latest ShadowScore per lead, joined with the lead's current status
    so shadow-era predictions can be visually compared to outcomes."""
    rows = db.execute(
        select(ShadowScore, MasterLogEntry)
        .join(MasterLogEntry, MasterLogEntry.lead_uid == ShadowScore.lead_uid)
        .order_by(ShadowScore.computed_at.desc())
    ).all()

    latest_by_lead = {}
    for score, lead in rows:
        if lead.lead_uid not in latest_by_lead:
            latest_by_lead[lead.lead_uid] = {
                "lead_uid": str(lead.lead_uid),
                "business_name": lead.business_name,
                "status": lead.status.value,
                "predicted_funded_probability": float(score.predicted_funded_probability),
                "model_version": score.model_version,
                "mode": score.mode.value,
                "computed_at": score.computed_at.isoformat(),
            }
    return list(latest_by_lead.values())[:limit]


@router.post("/refresh")
def refresh_brain(db: Session = Depends(get_db)):
    scored = brain.refresh_shadow_scores(db)
    return {"scored": scored}


@router.get("/steps")
def brain_steps(step: str | None = None, limit: int = 200, db: Session = Depends(get_db)):
    """Latest step-model scores (pickup / conversation / docs) from the
    newest model version per step, best first, plus each model's hold-out
    report. SHADOW rows are predictions only -- not recommendations."""
    latest = {}
    for s in step_brain.STEPS:
        row = db.execute(
            select(BrainStepScore.model_version).where(BrainStepScore.step == s)
            .order_by(BrainStepScore.computed_at.desc()).limit(1)
        ).first()
        if row:
            latest[s] = row[0]
    q = select(BrainStepScore).where(BrainStepScore.model_version.in_(list(latest.values()) or [""]))
    if step:
        q = q.where(BrainStepScore.step == step)
    rows = db.execute(q).scalars().all()
    # docs: lowest chance first (those are the promises to chase); others best first
    rows.sort(key=lambda r: float(r.probability) if r.step == "docs" else -float(r.probability))
    return {
        "models": step_brain.model_summary(),
        "angles": step_brain._last_angle_report,
        "versions": latest,
        "scores": [
            {
                "lead_name": r.lead_name, "calendar_event_id": r.calendar_event_id,
                "lead_uid": str(r.lead_uid) if r.lead_uid else None, "step": r.step,
                "probability": float(r.probability), "best_line": r.best_line, "best_hour": r.best_hour,
                "reasons": r.reasons, "mode": r.mode, "training_set_size": r.training_set_size,
                "holdout_auc": float(r.holdout_auc) if r.holdout_auc is not None else None,
                "computed_at": r.computed_at.isoformat() if r.computed_at else None,
            }
            for r in rows[:limit]
        ],
    }


@router.post("/steps/refresh")
def refresh_brain_steps(db: Session = Depends(get_db)):
    return step_brain.refresh_step_scores(db)


@router.get("/data-quality")
def brain_data_quality(recent_days: int = 30, db: Session = Depends(get_db)):
    """Logging gaps in the mirrored ledger, worst first, with a 0-100
    score. Run POST /api/sync/ledger/pull first for fresh numbers."""
    return data_quality.report(floor_ledger.load_all(db), recent_days=recent_days)


@router.get("/timeline/{calendar_event_id}")
def brain_lead_timeline(calendar_event_id: str, as_of: str | None = None, db: Session = Depends(get_db)):
    """One merchant's full history across every ledger tab, in time order,
    plus the point-in-time state a model would see at `as_of`
    (ISO date/datetime; default now)."""
    timelines = lead_timeline.build_timelines(floor_ledger.load_all(db))
    events = timelines.get(calendar_event_id)
    if not events:
        raise HTTPException(status_code=404, detail="no ledger events for that calendar event id")
    cut = dt.datetime.fromisoformat(as_of) if as_of else None
    shown = lead_timeline.snapshot(events, cut) if cut else events
    return {
        "calendar_event_id": calendar_event_id,
        "lead_name": next((e.data.get("lead_name") for e in events if e.data.get("lead_name")), None),
        "as_of": cut.isoformat() if cut else None,
        "state": lead_timeline.lead_state(events, cut),
        "events": [lead_timeline.event_view(e) for e in shown],
    }


@router.get("/positions/{calendar_event_id}")
def brain_lead_positions(calendar_event_id: str, as_of: str | None = None, db: Session = Depends(get_db)):
    """One merchant's position map from Statement Math: every lender, its
    current payment and weekly burden, fundings seen, and an ESTIMATED %
    paid (low/high range) with the 50% and payoff dates -- plus the
    statement features the models read. `as_of` (ISO date) cuts the
    statements known and is the date payments are projected to."""
    timelines = lead_timeline.build_timelines(floor_ledger.load_all(db))
    events = timelines.get(calendar_event_id)
    if not events:
        raise HTTPException(status_code=404, detail="no ledger events for that calendar event id")
    cut = dt.datetime.fromisoformat(as_of) if as_of else None
    stmts = lead_timeline.lead_statements(events, cut)
    if not stmts:
        raise HTTPException(status_code=404, detail="no Statement Math months for that lead yet")
    day = cut.date() if cut else dt.date.today()
    return {
        "calendar_event_id": calendar_event_id,
        "lead_name": next((s.get("lead_name") for s in stmts if s.get("lead_name")), None),
        "as_of": day.isoformat(),
        "assumptions": {"factor_on_net": positions.FACTOR, "factor_range": [positions.FACTOR_LOW, positions.FACTOR_HIGH]},
        "positions": positions.build_positions(stmts, day),
        "features": positions.statement_features(stmts, day),
    }


@router.get("/renewals")
def brain_renewal_calendar(ahead_days: int = 60, behind_days: int = 30, db: Session = Depends(get_db)):
    """Every merchant's 50%-paid and payoff windows on positions we can
    date, next `ahead_days` and the last `behind_days` (missed). These are
    when his own lender's renewal desk calls him. Tomato (dead) leads are
    left out -- red is dead -- and so are merchants that defaulted after
    we funded them. Rows carry tags: FUNDED_BY_US (our own renewal),
    GRAPHITE (lost, revisit), OPEN_DEAL. Dates are estimates from the net
    wire."""
    timelines = lead_timeline.build_timelines(floor_ledger.load_all(db))
    by_lead, names, exclude, tags = {}, {}, {}, {}
    for key, events in timelines.items():
        stmts = lead_timeline.lead_statements(events)
        if not stmts:
            continue
        by_lead[key] = stmts
        names[key] = next((e.data.get("lead_name") for e in events if e.data.get("lead_name")), key)
        state = lead_timeline.lead_state(events)
        stages = set(state.get("stages") or [])
        if (state.get("last_color") or "").lower() == "tomato":
            exclude[key] = "Tomato (dead)"
        elif stages & {"DEFAULT_AFTER_FUNDING", "BANKRUPTCY"}:
            exclude[key] = "defaulted after funding"
        tags[key] = sorted(t for t, hit in (
            ("FUNDED_BY_US", "FUNDED" in stages),
            ("GRAPHITE", (state.get("last_color") or "").lower() == "graphite"),
            ("OPEN_DEAL", not state.get("closed")),
        ) if hit)
    return positions.renewal_calendar(by_lead, names, ahead_days=ahead_days, behind_days=behind_days,
                                      exclude=exclude, lead_tags=tags)


@router.get("/docs-model")
def brain_docs_model(db: Session = Depends(get_db)):
    """The time-to-docs model's honest report card: champion feature set,
    rolling weekly out-of-sample AUC / Brier skill / reliability for the
    7-day window, the floor's color+promise rule as benchmark, challengers,
    LIVE/SHADOW and the top drivers. Refit at most hourly."""
    dm, _ = docs_model.get_model(floor_ledger.load_all(db))
    return {"version": dm.version, "mode": dm.mode, "snapshots": dm.n_snapshots,
            "docs_within_7d_examples": dm.positives_7d, "metrics": dm.metrics}


@router.get("/docs-forecast")
def brain_docs_forecast(scope: str = "pre_docs", limit: int = 50, as_of: str | None = None,
                        db: Session = Depends(get_db)):
    """Who is likely to send docs in 1 / 3 / 7 / 14 days, from what is
    known now (or at `as_of`). Ranked by the 7-day chance, with the top
    reasons. A reader, not an underwriter: no offers, no approvals."""
    dm, timelines = docs_model.get_model(floor_ledger.load_all(db))
    cut = dt.datetime.fromisoformat(as_of) if as_of else dt.datetime.now()
    rows = docs_model.forecast(dm, timelines, cut, scope=scope)
    return {
        "as_of": cut.isoformat(), "version": dm.version, "mode": dm.mode, "scope": scope,
        "note": "p_* is the chance docs land within N days IF the lead is worked today (the model "
                "learned from call days); it is not a reason to skip a promised callback.",
        "leads_scored": len(rows),
        "expected_docs_7d_all": round(sum(r["p_7d"] for r in rows), 2),
        "expected_docs_7d_top20": round(sum(r["p_7d"] for r in rows[:20]), 2),
        "leads": rows[:limit],
    }


@router.get("/words")
def brain_words(window_days: int = 7, recent_days: int = 7, db: Session = Depends(get_db)):
    """What merchants say, as signal (phase 4). `report`: for conversations
    carrying each word category (specific time, "tomorrow", vague later,
    hostile, docs words...), how often docs landed within `window_days`
    vs the floor rate. `promise_checks`: the last `recent_days` of
    conversations read FIRM / SOFT / COLD, with how each read has
    historically turned out. A reader: it never judges the merchant in
    notes and never contacts anyone."""
    ledger = floor_ledger.load_all(db)
    timelines = lead_timeline.build_timelines(ledger)
    arrivals = {k: docs_model._arrivals(ev) for k, ev in timelines.items()}
    latest = max((t["occurred_on"] for t in ledger["touches"] if t.get("occurred_on")), default=dt.date.today())
    return {
        "report": text_signals.word_report(ledger["touches"], arrivals, window_days),
        "promise_checks": text_signals.promise_checks(ledger["touches"], arrivals,
                                                      latest - dt.timedelta(days=recent_days)),
    }


@router.post("/picks")
def brain_make_picks(n: int = prediction_log.DEFAULT_N, explore_frac: float = prediction_log.DEFAULT_EXPLORE_FRAC,
                     pick_date: str | None = None, db: Session = Depends(get_db)):
    """Today's docs list (phase 5): the model's top `n` leads plus
    n x explore_frac MORE picked at random from the rest (EXPLORE, the fair
    test; default 20 + 4). Every scored lead is
    logged with its probabilities. Fixed for the day: calling again
    returns the same list."""
    day = dt.date.fromisoformat(pick_date) if pick_date else None
    return prediction_log.make_picks(db, floor_ledger.load_all(db), day, n, explore_frac)


@router.post("/picks/resolve")
def brain_resolve_picks(db: Session = Depends(get_db)):
    """Fill outcomes (worked? docs within 7/14 days?) for logged picks
    whose 14-day window is inside the ledger. Run after a ledger pull."""
    return prediction_log.resolve(db, floor_ledger.load_all(db))


@router.get("/picks/scorecard")
def brain_picks_scorecard(db: Session = Depends(get_db)):
    """Live accountability: follow rate, docs rate by arm among worked
    leads, PICK vs EXPLORE lift with a 90% interval, calibration of the
    logged 7-day probabilities, and how much more data a lift read needs."""
    return prediction_log.scorecard_db(db)
