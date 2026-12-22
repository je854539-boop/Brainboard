"""Brain phase 5: log every prediction, test the picks fairly, learn from
what the floor actually did.

Until now every number was a back-test. This module makes the Brain
accountable going forward:

1. PICKS. Once per pick day the docs model scores every live lead
   (docs_model.forecast). The list the floor sees has `n` leads:
     - PICK     the model's top n by 7-day chance (never reduced)
     - EXPLORE  k = n x explore_frac MORE leads drawn at random (seeded by
                the date, so the list is stable all day) from everyone
                else, ADDED to the list -- the test costs the top picks
                nothing; the extra calls replace the floor's own unranked
                choices, which convert about like random ones
   Every scored lead is logged, picked or not (arm UNPICKED), with its
   probabilities and its PROPENSITY (the chance the picker put it on the
   list). That's what makes the scorecard honest: EXPLORE is a random
   sample of the leads the model did NOT rank top, so

        lift = docs rate on worked PICK leads / docs rate on worked EXPLORE leads

   measures what the ranking adds over calling anyone else on the board.

2. RESOLVE. Once pick_date + 14 days is inside the ledger, fill in what
   happened: was the lead worked (a call on the pick day or the next)?
   did docs land within 7 / 14 days? Arrivals use the same definition as
   the docs model (DOCS_IN touch, DOCS_IN/APP_IN stage, "Docs in" color).

3. SCORECARD. Follow rate (how many picks the floor actually worked),
   docs rate by arm among worked leads, lift with a rough 90% interval,
   calibration of the logged 7-day probabilities (predicted vs actual by
   band), and how many more resolved days are needed before the lift
   read means anything.

Requires the floor to work the EXPLORE picks like any other: if they're
skipped, the comparison collapses. Never contacts anyone; it only ranks.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import math
import random
import re

from app.services import docs_model, lead_timeline as lt

DEFAULT_N = 20
DEFAULT_EXPLORE_FRAC = 0.20  # 20 top + 4 random; ~140 worked EXPLORE leads in ~7 weeks, then drop to ~0.05
RESOLVE_AFTER_DAYS = 14


# ---------------------------------------------------------------------------
# Pure logic (works offline on a sheet export)
# ---------------------------------------------------------------------------

def lead_key(row: dict) -> str:
    return row.get("calendar_event_id") or "name:" + (row.get("lead") or "").strip().lower()


MAX_IDLE_DAYS = 30  # untouched longer than this = not today's list (the floor has moved on)
_NAME_NOISE = re.compile(r"^(follow ?up:|\(no (business name|title)\))\s*", re.I)
_SUFFIX = re.compile(r"\b(llc|l\.l\.c|inc|incorporated|corp|corporation|co|company|ltd|pllc|lp)\b\.?", re.I)


def name_key(name: str | None) -> str:
    """Normalize a merchant name so the same shop filed twice collapses:
    drop 'FOLLOW UP:' / '(no title)', phone numbers, DBA tails, LLC/INC,
    punctuation and case."""
    t = _NAME_NOISE.sub("", str(name or "").strip())
    t = re.sub(r"\(?\d{3}\)?[\s.-]*\d{3}[\s.-]*\d{4}", " ", t)  # phone numbers
    t = re.split(r"\bdba\b", t, flags=re.I)[0] if re.search(r"\bdba\b", t, re.I) and len(t.split()) > 3 else t
    t = _SUFFIX.sub(" ", t.lower())
    return " ".join(re.sub(r"[^a-z0-9 ]", " ", t).split())


def clean_candidates(scored: list[dict], as_of: dt.date, max_idle: int = MAX_IDLE_DAYS) -> tuple[list[dict], dict]:
    """Make the list something a broker trusts before anything is picked:
      * stale:    not touched in more than `max_idle` days
      * snoozed:  latest Color Log move set a revisit date still in the future
      * duplicate: same merchant under two events / names (keeps the better-ranked)
    `scored` must already be sorted best-first. Returns (kept, counts)."""
    kept, seen = [], set()
    dropped = {"stale": 0, "snoozed": 0, "duplicate": 0}
    for r in scored:
        idle = r.get("days_since_last_touch")
        if idle is not None and idle > max_idle:
            dropped["stale"] += 1
            continue
        rv = r.get("revisit_on")
        if rv and str(rv)[:10] > as_of.isoformat():
            dropped["snoozed"] += 1
            continue
        keys = {lead_key(r)}
        if (nk := name_key(r.get("lead"))):
            keys.add("n:" + nk)
        if keys & seen:
            dropped["duplicate"] += 1
            continue
        seen |= keys
        kept.append(r)
    return kept, dropped


def choose_picks(scored: list[dict], pick_date: dt.date, n: int = DEFAULT_N,
                 explore_frac: float = DEFAULT_EXPLORE_FRAC) -> list[dict]:
    """scored: docs_model.forecast rows, best first. Returns every row with
    rank, arm and propensity added (PICK / EXPLORE / UNPICKED).

    Ties: the docs model has few features, so many leads share the exact
    same p_7d (on 12/21 the 20th slot sat in a tie of 55). Leads tied at
    the cut are ordered by a date-seeded shuffle instead of load order, so
    which of them make the top n is random, not an accident of the sheet.
    propensity is each lead's chance of landing on the list at all:
    1.0 above the cut; slots/tied + (1 - slots/tied) * k/rest for the tie
    at the cut; k/rest below it."""
    rng = random.Random(int(hashlib.sha1(f"brainboard-picks:{pick_date.isoformat()}".encode()).hexdigest()[:12], 16))
    rows = [dict(r) for r in scored]
    rows.sort(key=lambda r: -(r.get("p_7d") or 0.0))
    k = max(1, round(n * explore_frac)) if explore_frac > 0 and len(rows) > n else 0
    p_tie = 1.0
    if len(rows) > n:
        cut = rows[n - 1].get("p_7d") or 0.0
        above = [r for r in rows if (r.get("p_7d") or 0.0) > cut]
        tied = [r for r in rows if (r.get("p_7d") or 0.0) == cut]
        below = [r for r in rows if (r.get("p_7d") or 0.0) < cut]
        rng.shuffle(tied)
        rows = above + tied + below
        p_tie = (n - len(above)) / len(tied)
        tied_ids = {id(r) for r in tied}
    else:
        tied_ids = set()
    for i, r in enumerate(rows, 1):
        r["rank"] = i
    top = rows[:n]  # EXPLORE is added on top, never taken out of the top n
    rest = rows[len(top):]
    explore_idx = set(rng.sample(range(len(rest)), min(k, len(rest)))) if rest else set()
    p_explore = (len(explore_idx) / len(rest)) if rest else 0.0
    p_tied = p_tie + (1 - p_tie) * p_explore
    for r in top:
        r["arm"] = "PICK"
        r["propensity"] = round(p_tied, 4) if id(r) in tied_ids else 1.0
    for i, r in enumerate(rest):
        r["arm"] = "EXPLORE" if i in explore_idx else "UNPICKED"
        r["propensity"] = round(p_tied if id(r) in tied_ids else p_explore, 4)
    return rows


def resolve_outcome(events: list[lt.Event] | None, pick_date: dt.date) -> dict:
    """What happened after a pick, from the lead's timeline."""
    events = events or []
    calls = sorted({e.at.date() for e in events
                    if e.kind == "touch" and e.data.get("result") in lt.CALLS and e.at.date() >= pick_date})
    first_worked = calls[0] if calls else None
    arrivals = [a for a in docs_model._arrivals(events) if a >= pick_date]
    docs_on = arrivals[0] if arrivals else None
    return {
        "worked_1d": bool(first_worked and (first_worked - pick_date).days <= 1),
        "first_worked_on": first_worked,
        "docs_on": docs_on,
        "docs_7d": bool(docs_on and (docs_on - pick_date).days <= 7),
        "docs_14d": bool(docs_on and (docs_on - pick_date).days <= 14),
    }


def _rate(k: int, n: int) -> float | None:
    return round(k / n, 4) if n else None


def _wilson(k: int, n: int, z: float = 1.645) -> tuple[float, float] | None:
    if not n:
        return None
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return round(max(0.0, c - h), 4), round(min(1.0, c + h), 4)


def scorecard(preds: list[dict]) -> dict:
    """preds: logged predictions as dicts (arm, p_7d, worked_1d, docs_7d,
    resolved_on, pick_date). Only resolved rows count."""
    resolved = [p for p in preds if p.get("resolved_on")]
    days = sorted({p["pick_date"] for p in resolved})
    out: dict = {"pick_days_logged": len({p["pick_date"] for p in preds}), "pick_days_resolved": len(days),
                 "predictions_resolved": len(resolved), "arms": {}}
    for arm in ("PICK", "EXPLORE", "UNPICKED"):
        rows = [p for p in resolved if p["arm"] == arm]
        worked = [p for p in rows if p.get("worked_1d")]
        k = sum(1 for p in worked if p.get("docs_7d"))
        out["arms"][arm] = {
            "leads": len(rows), "worked_1d": len(worked), "follow_rate": _rate(len(worked), len(rows)),
            "docs_7d_if_worked": _rate(k, len(worked)), "docs_7d_if_worked_90ci": _wilson(k, len(worked)),
            "docs_7d_any": _rate(sum(1 for p in rows if p.get("docs_7d")), len(rows)),
            "mean_p_7d": round(sum(float(p["p_7d"]) for p in rows) / len(rows), 4) if rows else None,
        }
    pk, ex = out["arms"]["PICK"], out["arms"]["EXPLORE"]
    if pk["docs_7d_if_worked"] is not None and ex["docs_7d_if_worked"]:
        out["lift_pick_vs_explore"] = round(pk["docs_7d_if_worked"] / ex["docs_7d_if_worked"], 2)
    else:
        out["lift_pick_vs_explore"] = None
    # calibration of logged 7-day probabilities, worked leads only
    worked = [p for p in resolved if p.get("worked_1d")]
    bands = [(0, .03), (.03, .06), (.06, .10), (.10, .20), (.20, 1.01)]
    out["calibration_worked"] = [
        {"band": f"{lo:.0%}-{min(hi, 1):.0%}", "n": len(b),
         "predicted": round(sum(float(p["p_7d"]) for p in b) / len(b), 4) if b else None,
         "actual": _rate(sum(1 for p in b if p.get("docs_7d")), len(b))}
        for lo, hi in bands for b in [[p for p in worked if lo <= float(p["p_7d"]) < hi]]
    ]
    # rough power (one-sided 95%, 80% power): EXPLORE worked leads needed to
    # tell a 2x lift from none, with ~n/k (5 at 20%) PICK leads per EXPLORE lead
    base = ex["docs_7d_if_worked"] or 0.05
    need = (math.ceil((1.645 + 0.84) ** 2 * ((1 - base) / base + 2 * (1 - 2 * base) / base / 5))
            if 0 < base < 0.5 else None)
    out["explore_worked_needed_for_2x_read"] = need
    out["explore_worked_so_far"] = ex["worked_1d"]
    out["read"] = ("too early: keep working the EXPLORE picks" if not need or ex["worked_1d"] < need
                   else "enough EXPLORE leads worked for a first lift read")
    return out


# ---------------------------------------------------------------------------
# DB glue
# ---------------------------------------------------------------------------

def _as_dict(p) -> dict:
    return {c: getattr(p, c) for c in ("pick_date", "lead_key", "calendar_event_id", "lead_name", "color",
                                       "model_version", "model_mode", "p_1d", "p_3d", "p_7d", "p_14d", "rank",
                                       "arm", "propensity", "reasons", "resolved_on", "worked_1d",
                                       "first_worked_on", "docs_on", "docs_7d", "docs_14d")}


def _view(p: dict) -> dict:
    out = {}
    for k, v in p.items():
        if isinstance(v, (dt.date, dt.datetime)):
            out[k] = v.isoformat()
        elif hasattr(v, "is_finite"):  # Decimal
            out[k] = float(v)
        else:
            out[k] = v
    return out


def make_picks(db, ledger: dict, pick_date: dt.date | None = None, n: int = DEFAULT_N,
               explore_frac: float = DEFAULT_EXPLORE_FRAC) -> dict:
    """Score, pick and log today's list once. Calling again the same day
    returns the stored list unchanged (so the list can't be re-rolled
    until it looks good)."""
    from sqlalchemy import select
    from app.models.orm import BrainPrediction

    pick_date = pick_date or dt.date.today()
    existing = db.execute(select(BrainPrediction).where(BrainPrediction.pick_date == pick_date)).scalars().all()
    if existing:
        rows = sorted((_as_dict(p) for p in existing), key=lambda r: r["rank"])
        created = False
        timelines = lt.build_timelines(ledger)
    else:
        dm, timelines = docs_model.get_model(ledger)
        scored = docs_model.forecast(dm, timelines, dt.datetime.combine(pick_date, dt.time.min))
        uniq, _dropped = clean_candidates(scored, pick_date)
        rows = []
        for r in choose_picks(uniq, pick_date, n, explore_frac):
            rec = {"pick_date": pick_date, "lead_key": lead_key(r), "calendar_event_id": r.get("calendar_event_id"),
                   "lead_name": r.get("lead"), "color": r.get("color"), "model_version": dm.version,
                   "model_mode": dm.mode, "p_1d": r["p_1d"], "p_3d": r["p_3d"], "p_7d": r["p_7d"],
                   "p_14d": r["p_14d"], "rank": r["rank"], "arm": r["arm"], "propensity": r["propensity"],
                   "reasons": r.get("reasons")}
            rows.append(rec)
            db.add(BrainPrediction(**rec))
        db.commit()
        created = True
    on_list = [r for r in rows if r["arm"] in ("PICK", "EXPLORE")]
    # flags are computed fresh for display only; they are not stored and never re-rank
    from app.services import pick_flags
    return {
        "pick_date": pick_date.isoformat(), "created_now": created, "scored": len(rows),
        "list": [{**_view({k: r.get(k) for k in ("rank", "arm", "lead_name", "calendar_event_id", "color",
                                                   "p_1d", "p_3d", "p_7d", "p_14d", "reasons")}),
                  "flags": pick_flags.flags_for(timelines.get(r.get("lead_key") or "")
                                                or timelines.get("name:" + lt._norm_name(r.get("lead_name"))),
                                                pick_date)}
                 for r in sorted(on_list, key=lambda r: (r["arm"] != "PICK", r["rank"]))],
        "how_to_use": "Work every lead on the list today. The random ones are the fair test; calling them "
                      "like the rest is what makes the scorecard mean anything. The list is fixed for the day.",
    }


def resolve(db, ledger: dict) -> dict:
    """Fill outcomes for every logged prediction whose 14-day window is now
    inside the ledger."""
    from sqlalchemy import select
    from app.models.orm import BrainPrediction

    data_end = max((t["occurred_on"] for t in ledger.get("touches", []) if t.get("occurred_on")), default=None)
    if data_end is None:
        return {"resolved": 0, "note": "ledger has no touches"}
    cutoff = data_end - dt.timedelta(days=RESOLVE_AFTER_DAYS)
    todo = db.execute(select(BrainPrediction).where(BrainPrediction.resolved_on.is_(None),
                                                    BrainPrediction.pick_date <= cutoff)).scalars().all()
    if not todo:
        return {"resolved": 0, "data_end": data_end.isoformat()}
    timelines = lt.build_timelines(ledger)
    for p in todo:
        o = resolve_outcome(timelines.get(p.lead_key), p.pick_date)
        for k, v in o.items():
            setattr(p, k, v)
        p.resolved_on = data_end
    db.commit()
    return {"resolved": len(todo), "data_end": data_end.isoformat()}


def scorecard_db(db) -> dict:
    from sqlalchemy import select
    from app.models.orm import BrainPrediction
    return scorecard([_as_dict(p) for p in db.execute(select(BrainPrediction)).scalars()])
