"""Step models: the Brain learning from every attempt, not only from
funded-vs-dead.

The funded model (services/brain.py) gets one label per lead, and the
floor has ~25 funded deals, so it learns slowly. The floor ledger
(services/floor_ledger.py) has thousands of smaller outcomes along the way.
This module fits three small, explainable logistic regressions on them:

  1. pickup        -- for a call attempt: did a human pick up?
                      (CONTACT / HANGUP / DOCS_PROMISED / DOCS_IN vs
                      NA / VM / AI_SCREENER / RANG_NO_PICKUP / BAD_NUMBER)
  2. conversation  -- for a pickup: did it go anywhere (not a hang-up)?
  3. docs          -- for a DOCS_PROMISED: did docs actually arrive within
                      `step_docs_window_days`? Arrival = a DOCS_IN touch, a
                      DOCS_IN / APP_IN Deal History tag, or a Color Log move
                      whose stage starts "Docs in".

No leakage: every feature for an attempt is built only from that lead's
earlier touches (chronological walk per lead). Each model is evaluated on a
time-ordered hold-out (train on the oldest 80% of dates, test on the newest
20%) and reports AUC + Brier vs the base rate, then refit on everything.
A step goes LIVE only with enough examples AND hold-out AUC above
`step_live_min_holdout_auc`; otherwise it scores in SHADOW.

This is a reader, not an underwriter: it ranks who to call, on which line,
at what hour, and which promised docs are at risk. It never sizes offers or
approves/declines anything.

Everything above the "DB glue" section is pure (plain dicts in, plain dicts
out) so scripts/backtest_step_models.py can run the same code offline on a
Sheet export.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import logging
import math
from collections import Counter, defaultdict
from dataclasses import dataclass, field

import numpy as np

logger = logging.getLogger("brainboard.step_brain")

MODEL_FAMILY = "step-logreg-v1"

PICKUP_RESULTS = {"CONTACT", "HANGUP", "DOCS_PROMISED", "DOCS_IN"}
CONVERSATION_RESULTS = {"CONTACT", "DOCS_PROMISED", "DOCS_IN"}
NO_PICKUP_RESULTS = {"NA", "VM", "AI_SCREENER", "RANG_NO_PICKUP", "BAD_NUMBER"}
CALL_RESULTS = PICKUP_RESULTS | NO_PICKUP_RESULTS
DOCS_ARRIVED_STAGES = {"DOCS_IN", "APP_IN"}
CLOSED_STAGES = {"LOST", "PRIOR_FUNDING"}
DEAD_COLORS = {"tomato", "red", "11"}  # red is dead

HOUR_BUCKETS = ("before_10", "10_12", "12_14", "14_16", "after_16")
STEPS = ("pickup", "conversation", "docs")

PRIOR_PICKUP_RATE = 0.3  # smoothing prior for a lead's own pickup history
PRIOR_STRENGTH = 2.0
CONTROL_FEATURES = ("ctl_alias_logged", "ctl_time_unknown")  # fitted, never shown as reasons
MIN_LINE_ATTEMPTS = 40  # a line needs this many timed call attempts before we recommend it
MAX_CATEGORIES = 12  # lines / voices beyond the most common collapse to "other"


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def lead_key(touch: dict) -> str:
    return (touch.get("calendar_event_id") or (touch.get("lead_name") or "").strip().lower()) or "?"


def hour_bucket(hhmm: str | None) -> str:
    if not hhmm:
        return "unknown"
    hour = int(hhmm.split(":")[0])
    if hour < 10:
        return "before_10"
    if hour < 12:
        return "10_12"
    if hour < 14:
        return "12_14"
    if hour < 16:
        return "14_16"
    return "after_16"


def _norm(value: str | None) -> str:
    return (value or "").strip().lower() or "unknown"


def _is_call(touch: dict) -> bool:
    channel = _norm(touch.get("channel"))
    if channel in ("call", "phone", "dialer"):
        return touch.get("result") in CALL_RESULTS
    return channel == "unknown" and touch.get("result") in CALL_RESULTS


def dedupe_touches(touches: list[dict]) -> list[dict]:
    """The Touch Log has exact double-writes (same lead, date, time, line,
    voice, result). Counting them twice would inflate try counts and fake
    a signal, so keep the first of each."""
    seen = set()
    out = []
    for t in sorted(touches, key=lambda t: t.get("sheet_row") or 0):
        key = (
            lead_key(t), t.get("occurred_on"), t.get("occurred_time"), _norm(t.get("line")),
            _norm(t.get("voice")), t.get("result"), _norm(t.get("channel")),
        )
        if key in seen:
            continue
        seen.add(key)
        out.append(t)
    return out


def _sort_key(t: dict):
    return (t.get("occurred_on") or dt.date.min, t.get("occurred_time") or "", t.get("sheet_row") or 0)


def vocab(touches: list[dict], field_name: str) -> set[str]:
    counts = Counter(_norm(t.get(field_name)) for t in touches)
    return {name for name, _ in counts.most_common(MAX_CATEGORIES)}


# ---------------------------------------------------------------------------
# Per-lead running state -> features (built only from the past)
# ---------------------------------------------------------------------------


@dataclass
class LeadState:
    first_date: dt.date | None = None
    last_date: dt.date | None = None
    touches: int = 0
    calls: int = 0
    pickups: int = 0
    conversations: int = 0
    last_call_picked: bool | None = None
    promises: int = 0
    promise_dates: list = field(default_factory=list)
    calls_by_day: Counter = field(default_factory=Counter)
    last_color: str = "unknown"


def _days(a: dt.date | None, b: dt.date | None) -> float | None:
    if a is None or b is None:
        return None
    return float((a - b).days)


def attempt_features(
    state: LeadState,
    on: dt.date | None,
    hhmm_bucket: str,
    line: str,
    voice: str,
    alias: str | None,
    color: str,
    lines: set[str],
    voices: set[str],
    kept_before: tuple[int, int] = (0, 0),
) -> dict[str, float]:
    """Feature dict for one attempt, from the lead's state BEFORE it."""
    f: dict[str, float] = {}
    f[f"line={line if line in lines else 'other'}"] = 1.0
    f[f"voice={voice if voice in voices else 'other'}"] = 1.0
    if hhmm_bucket != "unknown":
        f[f"hour={hhmm_bucket}"] = 1.0
    f[f"weekday={on.weekday() if on else 'unknown'}"] = 1.0
    f[f"color={color}"] = 1.0
    # Logging-artifact controls (see CONTROL_FEATURES): the floor writes an
    # alias down mostly once someone answered, and blank times are mostly
    # hand-written conversation notes (dialer no-answers carry a time).
    # Fitting them lets the model absorb that bias instead of smearing it
    # over real features; scoring a future attempt sets both to 0.
    f["ctl_alias_logged"] = 1.0 if alias else 0.0
    f["ctl_time_unknown"] = 1.0 if hhmm_bucket == "unknown" else 0.0
    f["try_number_log"] = math.log1p(state.calls)
    f["calls_today_log"] = math.log1p(state.calls_by_day.get(on, 0))
    f["prior_pickups_log"] = math.log1p(state.pickups)
    f["prior_pickup_rate"] = (state.pickups + PRIOR_PICKUP_RATE * PRIOR_STRENGTH) / (state.calls + PRIOR_STRENGTH)
    f["prior_conversations_log"] = math.log1p(state.conversations)
    f["prev_call_picked"] = 1.0 if state.last_call_picked else 0.0
    f["prev_call_missed"] = 1.0 if state.last_call_picked is False else 0.0
    gap = _days(on, state.last_date)
    f["days_since_prev_log"] = math.log1p(min(max(gap, 0.0), 365.0)) if gap is not None else 0.0
    f["first_touch"] = 1.0 if state.touches == 0 else 0.0
    age = _days(on, state.first_date)
    f["lead_age_days_log"] = math.log1p(min(max(age, 0.0), 730.0)) if age is not None else 0.0
    f["prior_promises_log"] = math.log1p(state.promises)
    kept, resolved = kept_before
    f["prior_promise_kept_rate"] = (kept + 0.25) / (resolved + 1.0)
    return f


def _update_state(state: LeadState, t: dict) -> None:
    on = t.get("occurred_on")
    if on is not None:
        state.first_date = state.first_date or on
        state.last_date = on
    state.touches += 1
    result = t.get("result")
    if _is_call(t):
        state.calls += 1
        state.calls_by_day[on] += 1
        picked = result in PICKUP_RESULTS
        state.pickups += 1 if picked else 0
        state.conversations += 1 if picked and result != "HANGUP" else 0
        state.last_call_picked = picked
    if result == "DOCS_PROMISED":
        state.promises += 1
        state.promise_dates.append(on)
    if t.get("color_at_time"):
        state.last_color = _norm(t.get("color_at_time"))


# ---------------------------------------------------------------------------
# Docs arrival lookup
# ---------------------------------------------------------------------------


def docs_arrivals(touches: list[dict], milestones: list[dict], color_moves: list[dict]) -> dict[str, list[dt.date]]:
    """lead key -> sorted dates docs arrived. Color Log rows only carry a
    lead name, so they are matched by name and also filed under every
    event id that name is seen with in the Touch Log."""
    name_to_keys: dict[str, set[str]] = defaultdict(set)
    for t in touches:
        name = (t.get("lead_name") or "").strip().lower()
        if name:
            name_to_keys[name].add(lead_key(t))
    arrivals: dict[str, set[dt.date]] = defaultdict(set)
    for t in touches:
        if t.get("result") == "DOCS_IN" and t.get("occurred_on"):
            arrivals[lead_key(t)].add(t["occurred_on"])
    for m in milestones:
        if (m.get("stage") or "").upper() in DOCS_ARRIVED_STAGES and m.get("occurred_on"):
            arrivals[lead_key(m)].add(m["occurred_on"])
    for c in color_moves:
        stage = (c.get("stage") or "").strip().lower()
        seen = c.get("seen_at")
        if not stage.startswith("docs in") or seen is None:
            continue
        day = seen.date() if isinstance(seen, dt.datetime) else seen
        name = (c.get("lead_name") or "").strip().lower()
        for key in name_to_keys.get(name, {name}):
            arrivals[key].add(day)
    return {k: sorted(v) for k, v in arrivals.items()}


def _arrived_within(arrival_dates: list[dt.date], start: dt.date, window_days: int) -> dt.date | None:
    end = start + dt.timedelta(days=window_days)
    for d in arrival_dates:
        if start <= d <= end:
            return d
    return None


# ---------------------------------------------------------------------------
# Example builder
# ---------------------------------------------------------------------------


def build_examples(
    touches: list[dict],
    milestones: list[dict],
    color_moves: list[dict],
    as_of: dt.date,
    window_days: int = 7,
) -> dict:
    """Walk every lead chronologically and emit one labelled example per
    step-relevant touch. Returns {"examples": {step: [(date, features,
    label, key)]}, "states": {key: LeadState}, "vocab": {...},
    "arrivals": {...}}."""
    touches = dedupe_touches([t for t in touches if t.get("occurred_on")])
    lines = vocab([t for t in touches if _is_call(t)], "line")
    voices = vocab(touches, "voice")
    arrivals = docs_arrivals(touches, milestones, color_moves)

    by_lead: dict[str, list[dict]] = defaultdict(list)
    for t in touches:
        by_lead[lead_key(t)].append(t)

    examples: dict[str, list] = {s: [] for s in STEPS}
    states: dict[str, LeadState] = {}
    names: dict[str, str] = {}
    for key, lead_touches in by_lead.items():
        lead_touches.sort(key=_sort_key)
        state = LeadState()
        arrived = arrivals.get(key, [])
        promised_days: set[dt.date] = set()
        for t in lead_touches:
            on = t["occurred_on"]
            result = t.get("result")
            color = _norm(t.get("color_at_time")) if t.get("color_at_time") else state.last_color
            # kept history: only promises whose window already closed
            resolved = [d for d in state.promise_dates if d and (on - d).days > window_days]
            kept = sum(1 for d in resolved if _arrived_within(arrived, d, window_days))
            feats = attempt_features(
                state, on, hour_bucket(t.get("occurred_time")), _norm(t.get("line")), _norm(t.get("voice")),
                t.get("alias"), color, lines, voices, (kept, len(resolved)),
            )
            if _is_call(t):
                picked = result in PICKUP_RESULTS
                examples["pickup"].append((on, feats, 1 if picked else 0, key))
                if picked:
                    examples["conversation"].append((on, feats, 0 if result == "HANGUP" else 1, key))
            if result == "DOCS_PROMISED" and on not in promised_days:
                promised_days.add(on)
                hit = _arrived_within(arrived, on, window_days)
                if hit is not None or (as_of - on).days > window_days:
                    docs_feats = dict(feats)
                    docs_feats["has_promise_due"] = 1.0 if t.get("promise_due") else 0.0
                    examples["docs"].append((on, docs_feats, 1 if hit is not None else 0, key))
            _update_state(state, t)
        states[key] = state
        names[key] = lead_touches[-1].get("lead_name") or key
    # Lines we will recommend: known, and with enough timed call attempts
    # that their coefficient means something.
    timed_line_counts = Counter(_norm(t.get("line")) for t in touches if _is_call(t) and t.get("occurred_time"))
    scorable_lines = sorted(l for l in lines if l != "unknown" and timed_line_counts[l] >= MIN_LINE_ATTEMPTS)
    return {
        "scorable_lines": scorable_lines,
        "examples": examples, "states": states, "names": names, "by_lead": by_lead,
        "vocab": {"lines": lines, "voices": voices}, "arrivals": arrivals,
    }


# ---------------------------------------------------------------------------
# Fit + evaluate
# ---------------------------------------------------------------------------


def _auc(y: np.ndarray, p: np.ndarray) -> float | None:
    pos, neg = p[y == 1], p[y == 0]
    if len(pos) == 0 or len(neg) == 0:
        return None
    order = np.argsort(np.concatenate([pos, neg]), kind="mergesort")
    ranks = np.empty(len(order))
    allp = np.concatenate([pos, neg])[order]
    # average ranks for ties
    i = 0
    while i < len(allp):
        j = i
        while j + 1 < len(allp) and allp[j + 1] == allp[i]:
            j += 1
        ranks[order[i : j + 1]] = (i + j) / 2.0 + 1
        i = j + 1
    return float((ranks[: len(pos)].sum() - len(pos) * (len(pos) + 1) / 2) / (len(pos) * len(neg)))


@dataclass
class StepModel:
    step: str
    vectorizer: object | None
    model: object | None
    n: int
    positives: int
    base_rate: float
    holdout: dict
    mode: str
    version: str

    def predict(self, feats: list[dict]) -> np.ndarray:
        if self.model is None:
            return np.full(len(feats), self.base_rate)
        return self.model.predict_proba(self.vectorizer.transform(feats))[:, 1]

    def reasons(self, feats: dict, top: int = 3) -> list[str]:
        """Biggest pushes up/down for one example: coef * value, read as
        plain English. Only nonzero features count."""
        if self.model is None:
            return []
        names = self.vectorizer.feature_names_
        coef = self.model.coef_[0]
        contribs = []
        for name, value in feats.items():
            idx = self.vectorizer.vocabulary_.get(name)
            if idx is None or not value or name in CONTROL_FEATURES:
                continue
            contribs.append((coef[idx] * value, names[idx]))
        contribs.sort(key=lambda c: -abs(c[0]))
        return [f"{'+' if c > 0 else '-'} {_readable(n)}" for c, n in contribs[:top]]


def _readable(name: str) -> str:
    if "=" in name:
        key, value = name.split("=", 1)
        return f"{key.replace('_', ' ')} {value.replace('_', '-')}"
    return name.replace("_log", "").replace("_", " ")


def fit_step(
    step: str,
    examples: list,
    min_examples: int,
    min_auc: float,
    holdout_frac: float = 0.2,
) -> StepModel:
    from sklearn.feature_extraction import DictVectorizer
    from sklearn.linear_model import LogisticRegression

    n = len(examples)
    y_all = np.array([e[2] for e in examples], dtype=int)
    positives = int(y_all.sum()) if n else 0
    base = float(y_all.mean()) if n else 0.0
    data_sig = hashlib.sha1(f"{step}:{n}:{positives}:{max((e[0] for e in examples), default='')}".encode()).hexdigest()[:8]
    version = f"{MODEL_FAMILY}-{step}-{data_sig}"
    if n < 20 or positives in (0, n):
        return StepModel(step, None, None, n, positives, base, {"note": "not enough labelled examples"}, "SHADOW", version)

    def make():
        return LogisticRegression(C=0.5, max_iter=2000)

    ordered = sorted(examples, key=lambda e: e[0])
    cut_date = ordered[int(len(ordered) * (1 - holdout_frac))][0]
    train = [e for e in ordered if e[0] < cut_date]
    test = [e for e in ordered if e[0] >= cut_date]
    holdout: dict = {"cutoff": cut_date.isoformat(), "n_train": len(train), "n_test": len(test)}
    y_tr = np.array([e[2] for e in train])
    y_te = np.array([e[2] for e in test])
    if len(train) >= 20 and len(test) >= 10 and 0 < y_tr.sum() < len(y_tr):
        vec = DictVectorizer(sparse=False)
        model = make().fit(vec.fit_transform([e[1] for e in train]), y_tr)
        p = model.predict_proba(vec.transform([e[1] for e in test]))[:, 1]
        train_rate = float(y_tr.mean())
        holdout.update(
            auc=_auc(y_te, p),
            brier=float(np.mean((p - y_te) ** 2)),
            brier_base_rate=float(np.mean((train_rate - y_te) ** 2)),
            test_positive_rate=float(y_te.mean()),
        )
        # Same model scored only on test attempts that carry a real time --
        # the honest number, since blank-time rows are skewed toward
        # pickups by how the floor logs them.
        timed = np.array([any(k.startswith("hour=") for k in e[1]) for e in test])
        if timed.sum() >= 10 and 0 < y_te[timed].sum() < timed.sum():
            holdout["auc_timed_only"] = _auc(y_te[timed], p[timed])
            holdout["n_test_timed"] = int(timed.sum())
    vec = DictVectorizer(sparse=False)
    model = make().fit(vec.fit_transform([e[1] for e in examples]), y_all)
    auc = holdout.get("auc_timed_only", holdout.get("auc"))
    live = n >= min_examples and auc is not None and auc >= min_auc and holdout.get("brier", 1) < holdout.get("brier_base_rate", 0)
    return StepModel(step, vec, model, n, positives, base, holdout, "LIVE" if live else "SHADOW", version)


def fit_all(built: dict, settings_like) -> dict[str, StepModel]:
    mins = {
        "pickup": settings_like.step_pickup_min_examples,
        "conversation": settings_like.step_conversation_min_examples,
        "docs": settings_like.step_docs_min_examples,
    }
    return {
        step: fit_step(step, built["examples"][step], mins[step], settings_like.step_live_min_holdout_auc)
        for step in STEPS
    }


# ---------------------------------------------------------------------------
# Scoring the live book
# ---------------------------------------------------------------------------


def _next_business_day(day: dt.date) -> dt.date:
    while day.weekday() >= 5:
        day += dt.timedelta(days=1)
    return day


def score_leads(
    built: dict,
    models: dict[str, StepModel],
    milestones: list[dict],
    as_of: dt.date,
    active_days: int = 45,
    window_days: int = 7,
    color_moves: list[dict] | None = None,
) -> list[dict]:
    """One row per (open lead, step). pickup/conversation: best line x hour
    for the next business day. docs: only leads with a promise still open
    (inside the window, no arrival yet)."""
    closed = set()
    latest_stage: dict[str, tuple] = {}
    for m in milestones:
        key = lead_key(m)
        if m.get("occurred_on") and (key not in latest_stage or m["occurred_on"] >= latest_stage[key][0]):
            latest_stage[key] = (m["occurred_on"], (m.get("stage") or "").upper())
    for key, (_d, stage) in latest_stage.items():
        if stage in CLOSED_STAGES:
            closed.add(key)

    # Latest Color Log color per lead name: a Tomato there means dead even
    # when the Touch Log's color-at-time never caught it.
    latest_color: dict[str, tuple] = {}
    for c in color_moves or []:
        name = (c.get("lead_name") or "").strip().lower()
        seen = c.get("seen_at")
        if name and seen and (name not in latest_color or seen >= latest_color[name][0]):
            latest_color[name] = (seen, _norm(c.get("new_color")))

    lines = built.get("scorable_lines") or sorted(built["vocab"]["lines"] - {"unknown"}) or ["unknown"]
    voices = built["vocab"]["voices"]
    day = _next_business_day(as_of + dt.timedelta(days=1))
    out = []
    for key, state in built["states"].items():
        if key in closed or state.last_color in DEAD_COLORS:
            continue
        name_color = latest_color.get((built["names"][key] or "").strip().lower())
        if name_color and name_color[1] in DEAD_COLORS:
            continue
        if state.last_date is None or (as_of - state.last_date).days > active_days:
            continue
        lead_touches = built["by_lead"][key]
        last = lead_touches[-1]
        voice = _norm(last.get("voice"))
        arrived = built["arrivals"].get(key, [])
        resolved = [d for d in state.promise_dates if d and (day - d).days > window_days]
        kept = sum(1 for d in resolved if _arrived_within(arrived, d, window_days))
        candidates = []
        for line in lines:
            for bucket in HOUR_BUCKETS:
                candidates.append(
                    (line, bucket, attempt_features(state, day, bucket, line, voice, None, state.last_color,
                                                    built["vocab"]["lines"], voices, (kept, len(resolved))))
                )
        feats = [c[2] for c in candidates]
        p_pick = models["pickup"].predict(feats)
        p_conv = models["conversation"].predict(feats)
        best = int(np.argmax(p_pick * p_conv))
        line, bucket, best_feats = candidates[best]
        base = {"calendar_event_id": last.get("calendar_event_id"), "lead_uid": last.get("lead_uid"),
                "lead_name": built["names"][key], "best_line": line, "best_hour": bucket}
        out.append({**base, "step": "pickup", "probability": float(p_pick[best]),
                    "reasons": models["pickup"].reasons(best_feats)})
        out.append({**base, "step": "conversation", "probability": float(p_conv[best]),
                    "reasons": models["conversation"].reasons(best_feats)})
        open_promises = [d for d in state.promise_dates
                         if d and (as_of - d).days <= window_days and not _arrived_within(arrived, d, window_days)]
        if open_promises:
            docs_feats = dict(best_feats)
            docs_feats["has_promise_due"] = 1.0
            p_docs = float(models["docs"].predict([docs_feats])[0])
            out.append({**base, "step": "docs", "probability": p_docs,
                        "reasons": models["docs"].reasons(docs_feats) + [f"promised {max(open_promises).isoformat()}"]})
    return out


# ---------------------------------------------------------------------------
# DB glue
# ---------------------------------------------------------------------------

_last_models: dict[str, StepModel] = {}


def model_summary(models: dict[str, StepModel] | None = None) -> dict:
    models = models if models is not None else _last_models
    return {
        step: {"mode": m.mode, "version": m.version, "examples": m.n, "positives": m.positives,
               "base_rate": round(m.base_rate, 4), "holdout": m.holdout}
        for step, m in models.items()
    }


ANGLE_MIN_FOR_READ = 20  # below this an angle's rate is shown but flagged "thin"
_last_angle_report: dict = {}


def angle_report(touches: list[dict], milestones: list[dict], color_moves: list[dict],
                 window_days: int = 7) -> dict:
    """Which pitch angle gets docs. One row per tagged conversation
    (Touch Log column R / 'Angle:' note tag, CONTACT / DOCS_PROMISED /
    DOCS_IN), labelled 1 when docs arrived for that lead within
    `window_days` of the call. Leads that already had docs before the call
    are left out so an old file doesn't credit today's angle. A
    descriptive read, not a fitted model: angles are chosen by the rep, so
    differences mix the pitch with the kind of merchant it was used on."""
    arrivals = docs_arrivals(touches, milestones, color_moves)
    seen: set[tuple] = set()
    per: dict[str, dict] = defaultdict(lambda: {"calls": 0, "docs": 0, "primary_calls": 0, "primary_docs": 0,
                                                "by_voice": Counter()})
    tagged = 0
    for t in dedupe_touches(touches):
        angle, day = t.get("angle"), t.get("occurred_on")
        if not angle or not day or t.get("result") not in CONVERSATION_RESULTS:
            continue
        key = lead_key(t)
        if (key, day, angle) in seen:  # CONTACT + DOCS_PROMISED rows for one call
            continue
        seen.add((key, day, angle))
        dates = arrivals.get(key, [])
        if any(d < day for d in dates):
            continue
        tagged += 1
        got = _arrived_within(dates, day, window_days) is not None
        codes = [c.strip() for c in angle.split("/") if c.strip()]
        for i, code in enumerate(codes):
            row = per[code]
            row["calls"] += 1
            row["docs"] += got
            if i == 0:
                row["primary_calls"] += 1
                row["primary_docs"] += got
            row["by_voice"][_norm(t.get("voice"))] += 1
    angles = []
    for code, r in per.items():
        angles.append({
            "angle": code, "calls": r["calls"], "docs_within_window": r["docs"],
            "docs_rate": round(r["docs"] / r["calls"], 3) if r["calls"] else None,
            "primary_calls": r["primary_calls"], "primary_docs": r["primary_docs"],
            "voices": dict(r["by_voice"].most_common(5)),
            "read": "ok" if r["calls"] >= ANGLE_MIN_FOR_READ else "thin",
        })
    angles.sort(key=lambda a: (a["read"] != "ok", -(a["docs_rate"] or 0), -a["calls"]))
    return {"tagged_conversations": tagged, "window_days": window_days,
            "min_calls_for_read": ANGLE_MIN_FOR_READ, "angles": angles}


def _holdout_auc(m: StepModel) -> float | None:
    auc = m.holdout.get("auc_timed_only", m.holdout.get("auc"))
    return round(auc, 4) if auc is not None else None


def refresh_step_scores(db, as_of: dt.date | None = None) -> dict:
    """Load the mirrored ledger, fit the three models, score the open book,
    write BrainStepScore rows. Rows for an unchanged model version are
    replaced (not stacked every 15 minutes); a new version -- new data --
    keeps the old rows as shadow history for back-testing."""
    from sqlalchemy import delete

    from app.config import get_settings
    from app.models.orm import BrainStepScore
    from app.services import floor_ledger

    global _last_models, _last_angle_report
    settings = get_settings()
    if not settings.step_brain_enabled:
        return {"skipped": "step_brain_enabled is false"}
    touches = floor_ledger.load_touches(db)
    if not touches:
        return {"skipped": "floor ledger is empty -- run POST /api/sync/ledger/pull first"}
    as_of = as_of or dt.date.today()
    milestones = floor_ledger.load_milestones(db)
    built = build_examples(touches, milestones, floor_ledger.load_color_moves(db), as_of, settings.step_docs_window_days)
    models = fit_all(built, settings)
    scores = score_leads(built, models, milestones, as_of, window_days=settings.step_docs_window_days,
                         color_moves=floor_ledger.load_color_moves(db))
    try:
        for step, model in models.items():
            db.execute(delete(BrainStepScore).where(BrainStepScore.model_version == model.version))
        for s in scores:
            m = models[s["step"]]
            db.add(BrainStepScore(
                calendar_event_id=s["calendar_event_id"], lead_uid=s["lead_uid"], lead_name=s["lead_name"],
                step=s["step"], probability=round(s["probability"], 4), best_line=s["best_line"],
                best_hour=s["best_hour"], reasons=s["reasons"], model_version=m.version, mode=m.mode,
                training_set_size=m.n, holdout_auc=_holdout_auc(m),
            ))
        db.commit()
    except Exception:
        db.rollback()
        raise
    _last_models = models
    _last_angle_report = angle_report(touches, milestones, floor_ledger.load_color_moves(db),
                                      settings.step_docs_window_days)
    return {"scored": len(scores), "models": model_summary(models), "angles": _last_angle_report}


def ledger_lead_aggregates(touches: list[dict], milestones: list[dict], color_moves: list[dict], window_days: int = 7) -> dict[str, dict]:
    """Per-lead aggregates for the funded model (services/brain.py), keyed
    by calendar_event_id. Only touches dated before the lead's first
    FUNDED / LOST / PRIOR_FUNDING tag count, so the label never leaks into
    its own features."""
    end_dates: dict[str, dt.date] = {}
    for m in milestones:
        if (m.get("stage") or "").upper() in CLOSED_STAGES | {"FUNDED"} and m.get("occurred_on") and m.get("calendar_event_id"):
            key = m["calendar_event_id"]
            end_dates[key] = min(end_dates.get(key, m["occurred_on"]), m["occurred_on"])
    touches = dedupe_touches([t for t in touches if t.get("occurred_on") and t.get("calendar_event_id")])
    arrivals = docs_arrivals(touches, milestones, color_moves)
    agg: dict[str, dict] = {}
    for t in touches:
        key = t["calendar_event_id"]
        if key in end_dates and t["occurred_on"] >= end_dates[key]:
            continue
        a = agg.setdefault(key, {"calls": 0, "pickups": 0, "promises": 0, "kept": 0})
        if _is_call(t):
            a["calls"] += 1
            a["pickups"] += 1 if t.get("result") in PICKUP_RESULTS else 0
        if t.get("result") == "DOCS_PROMISED":
            a["promises"] += 1
            if _arrived_within(arrivals.get(key, []), t["occurred_on"], window_days):
                a["kept"] += 1
    return agg
