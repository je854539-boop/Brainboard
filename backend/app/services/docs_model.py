"""Brain phase 3: when will this merchant send docs? (time-to-event)

The old "docs" step model only looked at the moment a merchant PROMISED
docs (~100 examples, hold-out AUC ~0.47: no signal). This model asks the
question the floor actually lives by, on every day a lead was worked:

    standing at the start of a call day, knowing only what was known
    then, what is the chance docs land within 1 / 3 / 7 / 14 days?

Data: lead_timeline.build_timelines over every ledger tab, cut with
lead_state(events, as_of=start of the call day) -- touches, colors,
stages, Said vs Real honesty (verdicts only once verified) and phase-2
statement features (only months already read). Nothing after the cut can
leak in.

Model: a discrete-time hazard. Each snapshot is expanded into one row per
day-bucket it survived into (0-1, 2-3, 4-7, 8-14 days); the label is
"docs arrived in this bucket". A logistic regression with a bucket term
gives the hazard h_b(x), and

    P(docs within bucket B) = 1 - prod_{b <= B} (1 - h_b(x))

Censoring is handled for free: a snapshot 5 days before the data ends
only contributes the buckets it could be seen in.

Pooling: most leads have a handful of calls and no statements. Rates
(pickup, promise-keeping, honesty) are shrunk toward the floor-wide rate
with a Beta prior, so 1-for-1 doesn't read as 100%; statement features
are 0 with a has_statements flag, so leads without statements borrow the
population average through the intercept instead of being dropped.

Calibration: time-ordered split. Fit on the oldest 60% of call days,
fit a Platt (logistic) recalibration on the next 20%, report on the
newest 20% -- AUC, Brier vs base rate, log-loss and a reliability table
(predicted vs actual by decile) for the 7-day window. Then refit the
model on train+calibration and keep the calibrator.

Reader, not underwriter: it ranks who is likely to send docs and why. It
never sizes offers or approves/declines anything. Who calls (voice) is a
choice, not a lead trait, and is left out.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import logging
import math
from collections import Counter
from dataclasses import dataclass, field

import numpy as np

from app.services import lead_timeline as lt

logger = logging.getLogger("brainboard.docs_model")

MODEL_FAMILY = "docs-hazard-v1"
BLEND_WEIGHTS_DEFAULT = 0.0
BUCKETS = ((0, 1), (2, 3), (4, 7), (8, 14))  # days after the cut, inclusive
HORIZONS = {"1d": 0, "3d": 1, "7d": 2, "14d": 3}  # -> last bucket index
MAX_DAYS = BUCKETS[-1][1]
RECENT_DOCS_DAYS = 14  # docs landed this recently -> file is being built, not a docs question
CALL_RESULTS = lt.CALLS - {"DOCS_IN"}
COLORS = ("default", "tangerine", "banana", "sage", "flamingo", "lavender", "grape", "blueberry", "basil", "graphite")
STAGE_FLAGS = ("DOCS_OWED", "SUBMITTED", "OFFER", "DECLINED", "PRIOR_FUNDING", "LOST", "FUNDED", "DRIP", "APP_IN")
LIVE_MIN_AUC = 0.62
LIVE_MIN_POSITIVES = 40


def _clip_log(x) -> float:
    return math.log1p(max(0.0, float(x or 0)))


def pooled(successes: float, trials: float, prior: float, strength: float = 4.0) -> float:
    """Beta-prior shrinkage: few trials -> near the floor rate."""
    return (successes + prior * strength) / (trials + strength)


LAST_RESULTS = ("CONTACT", "DOCS_PROMISED", "HANGUP", "NA", "VM", "AI_SCREENER", "RANG_NO_PICKUP", "BAD_NUMBER")


def features(state: dict, priors: dict) -> dict:
    """Numeric feature dict from a point-in-time lead_state. Kept small on
    purpose: ~70 positive weeks of docs can't support hundreds of knobs.
    Who calls (voice, handoffs, alias) is a floor choice, not a lead trait,
    and stays out."""
    f: dict[str, float] = {}
    calls = state.get("calls") or 0
    f["first_call_day"] = 1.0 if calls == 0 else 0.0
    f["calls_log"] = _clip_log(calls)
    f["calls_7d_log"] = _clip_log(state.get("calls_7d"))
    f["pickup_rate_pooled"] = pooled(state.get("pickups") or 0, calls, priors["pickup"])
    f["conversations_14d_log"] = _clip_log(state.get("conversations_14d"))
    dslc = state.get("days_since_last_conversation")
    f["days_since_convo_log"] = _clip_log(dslc if dslc is not None else 90)
    f["never_talked"] = 1.0 if dslc is None else 0.0
    f["hangups_log"] = _clip_log(state.get("hangups"))
    matured = state.get("promises_matured") or 0
    promised = state.get("docs_promised") or 0
    f["open_promise"] = 1.0 if promised > matured else 0.0
    f["promise_kept_pooled"] = pooled(state.get("promises_kept_7d") or 0, matured, priors["promise_kept"])
    f["promises_broken_log"] = _clip_log(matured - (state.get("promises_kept_7d") or 0))
    f["docs_before"] = 1.0 if state.get("docs_ever") else 0.0
    f["days_known_log"] = _clip_log(state.get("days_known"))
    dslt = state.get("days_since_last_touch")
    f["days_since_touch_log"] = _clip_log(dslt if dslt is not None else 60)
    last = state.get("last_result")
    for r in LAST_RESULTS:
        f[f"last={r}"] = 1.0 if last == r else 0.0
    color = (state.get("last_color") or "unknown").lower()
    for c in COLORS:
        f[f"color={c}"] = 1.0 if color == c else 0.0
    stages = set(state.get("stages") or [])
    for st_ in STAGE_FLAGS:
        f[f"stage={st_}"] = 1.0 if st_ in stages else 0.0
    f["honesty"] = (state.get("honesty", 0.5) or 0.5) - 0.5
    f["claim_promises_broken_log"] = _clip_log(state.get("claim_promises_broken"))
    st = state.get("statement") or {}
    has = bool(st.get("statement_months"))
    f["has_statements"] = 1.0 if has else 0.0
    if has:
        f["st_revenue_log"] = _clip_log(st.get("revenue_avg_3m")) - 11.0  # centred near ~$60K/mo
        f["st_positions"] = min(st.get("mca_positions_active") or 0, 8) / 4
        f["st_burden"] = min(st.get("burden_pct_revenue") or 0, 1.5)
        f["st_fundings_90d"] = min(st.get("fundings_90d") or 0, 6) / 3
        f["st_nsfs_last_log"] = _clip_log(st.get("nsfs_last"))
    return f


def simple_features(state: dict, priors: dict) -> dict:
    """The floor's own read, fitted: stage color + docs promises + whether he
    sent docs before. Few knobs, so it learns from ~40 docs outcomes."""
    color = (state.get("last_color") or "unknown").lower()
    f = {f"color={c}": 1.0 if color == c else 0.0 for c in COLORS}
    matured = state.get("promises_matured") or 0
    f["open_promise"] = 1.0 if (state.get("docs_promised") or 0) > matured else 0.0
    f["promised_ever"] = 1.0 if state.get("docs_promised") else 0.0
    f["docs_before"] = 1.0 if state.get("docs_ever") else 0.0
    return f


TEXT_TAGS = ("SPECIFIC_TIME", "TOMORROW", "VAGUE_LATER", "SEND_ACTION", "DOCS_WORDS", "ALREADY_HAS",
             "HOSTILE", "BUSY", "NOT_INTERESTED", "NEED_STATED")


def text_features(state: dict, priors: dict) -> dict:
    """simple + what he said (phase 4): tags on his LAST conversation and
    whether each showed up in the last 14 days (counts capped at 1 so a
    chatty lead doesn't dominate)."""
    f = simple_features(state, priors)
    tx = state.get("text") or {}
    last = set(tx.get("tags_last") or [])
    recent = tx.get("tags_14d") or {}
    for tag in TEXT_TAGS:
        f[f"said_last={tag}"] = 1.0 if tag in last else 0.0
        f[f"said_14d={tag}"] = 1.0 if recent.get(tag) else 0.0
    return f


# name -> (feature function, L2 strength C). Both are refit and scored
# every time; the better one out of sample is the champion.
FEATURE_SETS = {"simple": (simple_features, 1.0), "text": (text_features, 0.3), "full": (features, 0.05)}


def _arrivals(events: list[lt.Event]) -> list[dt.date]:
    out = set()
    for e in events:
        if (e.kind == "touch" and e.data.get("result") == "DOCS_IN") \
                or (e.kind == "milestone" and e.data.get("stage") in lt.DOCS_STAGES) \
                or (e.kind == "color" and (e.data.get("stage") or "").lower().startswith("docs in")):
            out.add(e.at.date())
    return sorted(out)


@dataclass
class Snapshot:
    key: str
    day: dt.date
    state: dict
    days_to_docs: int | None      # None = no docs seen within MAX_DAYS
    observable_days: int          # days after `day` covered by the data


def build_snapshots(timelines: dict[str, list[lt.Event]], data_end: dt.date) -> list[Snapshot]:
    """One snapshot per (lead, call day), cut at 00:00 of that day.
    Skips Tomato leads (red is dead), call days only filled by a DOCS_IN
    row, and days right after docs already landed."""
    snaps: list[Snapshot] = []
    for key, events in timelines.items():
        arrivals = _arrivals(events)
        call_days = sorted({e.at.date() for e in events
                            if e.kind == "touch" and e.data.get("result") in CALL_RESULTS})
        for day in call_days:
            if any(0 < (day - a).days <= RECENT_DOCS_DAYS for a in arrivals):
                continue
            cut = dt.datetime.combine(day, dt.time.min)
            state = lt.lead_state(events, cut)
            if state.get("dead_color") and (state.get("last_color") or "").lower() == "tomato":
                continue
            nxt = next((a for a in arrivals if a >= day), None)
            dtd = (nxt - day).days if nxt and (nxt - day).days <= MAX_DAYS else None
            snaps.append(Snapshot(key, day, state, dtd, (data_end - day).days))
    snaps.sort(key=lambda s: s.day)
    return snaps


def priors_from(snaps: list[Snapshot]) -> dict:
    calls = sum(s.state.get("calls") or 0 for s in snaps)
    picks = sum(s.state.get("pickups") or 0 for s in snaps)
    matured = sum(s.state.get("promises_matured") or 0 for s in snaps)
    kept = sum(s.state.get("promises_kept_7d") or 0 for s in snaps)
    return {"pickup": picks / calls if calls else 0.3, "promise_kept": kept / matured if matured else 0.25}


def _expand(snaps: list[Snapshot], priors: dict, weights: list[float] | None = None, ff=None):
    """Person-period rows: (features + bucket one-hot, label, weight)."""
    rows, ys, ws = [], [], []
    for i, s in enumerate(snaps):
        base = (ff or features)(s.state, priors)
        w = weights[i] if weights else 1.0
        for b, (lo, hi) in enumerate(BUCKETS):
            if s.observable_days < lo:
                break  # never observed this bucket
            hit = s.days_to_docs is not None and lo <= s.days_to_docs <= hi
            if s.observable_days < hi and not hit:
                break  # bucket only partly observed and nothing yet: censored
            row = dict(base)
            row[f"bucket={b}"] = 1.0
            rows.append(row)
            ys.append(1 if hit else 0)
            ws.append(w)
            if hit:
                break
    return rows, np.array(ys, dtype=int), np.array(ws)


def _label(s: Snapshot, horizon_bucket: int) -> int | None:
    """Docs within the horizon? None when the horizon isn't fully observed."""
    hi = BUCKETS[horizon_bucket][1]
    if s.days_to_docs is not None and s.days_to_docs <= hi:
        return 1
    return 0 if s.observable_days >= hi else None


def _auc(y, p):
    from app.services.step_brain import _auc as auc
    return auc(np.asarray(y), np.asarray(p))


@dataclass
class DocsModel:
    vectorizer: object | None
    model: object | None
    calibrator: object | None
    priors: dict
    metrics: dict = field(default_factory=dict)
    mode: str = "SHADOW"
    version: str = ""
    n_snapshots: int = 0
    positives_7d: int = 0
    feature_set: str = "full"
    # Fallback ranker used while the model is in SHADOW: the floor's own
    # rule (_heuristic) with docs rates measured per rule score.
    rule: dict | None = None
    blend_level: str = "off"
    blend_weight: float = BLEND_WEIGHTS_DEFAULT

    def feats(self, state: dict) -> dict:
        return FEATURE_SETS[self.feature_set][0](state, self.priors)

    def _hazards(self, feats: list[dict]) -> np.ndarray:
        """(n, len(BUCKETS)) raw hazards."""
        out = np.zeros((len(feats), len(BUCKETS)))
        for b in range(len(BUCKETS)):
            rows = []
            for f in feats:
                r = dict(f)
                r[f"bucket={b}"] = 1.0
                rows.append(r)
            out[:, b] = self.model.predict_proba(self.vectorizer.transform(rows))[:, 1]
        return out

    def cumulative(self, feats: list[dict], calibrated: bool = True) -> np.ndarray:
        """(n, len(BUCKETS)) P(docs within bucket b), monotone in b."""
        if self.model is None:
            return np.zeros((len(feats), len(BUCKETS)))
        h = self._hazards(feats)
        cum = 1 - np.cumprod(1 - h, axis=1)
        if calibrated and self.calibrator is not None:
            a, b = self.calibrator
            # one Platt map fitted on the 7-day window, applied on the logit
            # scale to every horizon, then re-sorted to stay monotone
            lg = np.log(np.clip(cum, 1e-6, 1 - 1e-6) / (1 - np.clip(cum, 1e-6, 1 - 1e-6)))
            cum = 1 / (1 + np.exp(-(a * lg + b)))
            cum = np.maximum.accumulate(cum, axis=1)
        return cum

    def reasons(self, f: dict, top: int = 3) -> list[str]:
        if self.model is None:
            return []
        coef = self.model.coef_[0]
        names = self.vectorizer.feature_names_
        contrib = []
        for name, value in f.items():
            idx = self.vectorizer.vocabulary_.get(name)
            if idx is None or not value or name.startswith("bucket="):
                continue
            contrib.append((coef[idx] * value, name))
        contrib.sort(key=lambda c: -abs(c[0]))
        return [f"{'+' if c > 0 else '-'} {_readable(n)}" for c, n in contrib[:top]]


_READABLE = {
    **{f"said_last={t}": f"last call he said: {t.lower().replace('_', ' ')}" for t in TEXT_TAGS},
    **{f"said_14d={t}": f"said in last 2 weeks: {t.lower().replace('_', ' ')}" for t in TEXT_TAGS},
    "promised_ever": "has promised docs before",
    "first_call_day": "brand-new lead (first call)", "calls_7d_log": "called a lot this week",
    "conversations_14d_log": "talked in the last 2 weeks", "days_since_convo_log": "long since a real conversation",
    "never_talked": "never had a conversation", "open_promise": "open docs promise",
    "last=CONTACT": "last call was a conversation", "last=DOCS_PROMISED": "last call ended in a docs promise",
    "last=HANGUP": "hung up last time", "last=NA": "no answer last time", "last=VM": "voicemail last time",
    "last=AI_SCREENER": "AI screener last time",
    "calls_log": "many calls already", "pickup_rate_pooled": "picks up often", "conversations_log": "real conversations",
    "hangups_log": "hangs up", "voices_n": "many voices on him", "handoffs_log": "handoffs", "promised_log": "has promised docs",
    "promise_kept_pooled": "keeps his docs promises", "promises_broken_log": "broken docs promises",
    "docs_before": "sent docs before", "days_known_log": "old lead", "days_since_touch_log": "long since last touch",
    "color_moves_log": "color moves", "claims_log": "claims logged", "honesty": "claims check out",
    "claim_promises_broken_log": "broken promises (Said vs Real)", "angles_n": "pitch angles logged",
    "has_statements": "statements on file", "st_revenue_log": "bigger revenue", "st_positions": "more positions",
    "st_burden": "heavy payment burden", "st_fundings_90d": "stacking fast", "st_nsfs_last_log": "NSFs last month",
    "st_revenue_slope": "revenue rising", "st_max_pct_paid": "a position well paid down",
}


def _readable(name: str) -> str:
    if name in _READABLE:
        return _READABLE[name]
    if "=" in name:
        k, v = name.split("=", 1)
        return f"{k} {v.lower().replace('_', ' ')}"
    return name.replace("_", " ")


HALF_LIFE_DAYS = 30   # recent weeks count more: logging got much richer from Nov
FOLDS = 6             # rolling weekly test folds
FOLD_DAYS = 7


def _logreg(C: float = 0.2):
    from sklearn.linear_model import LogisticRegression
    return LogisticRegression(C=C, max_iter=3000)


def _weights(snaps: list[Snapshot], ref: dt.date) -> list[float]:
    return [0.5 ** ((ref - s.day).days / HALF_LIFE_DAYS) for s in snaps]


def _fit(snaps: list[Snapshot], priors: dict, ref: dt.date, feature_set: str = "full"):
    from sklearn.feature_extraction import DictVectorizer
    ff, C = FEATURE_SETS[feature_set]
    rows, y, w = _expand(snaps, priors, _weights(snaps, ref), ff)
    if len(rows) < 50 or y.sum() < 5 or y.sum() == len(y):
        return None, None
    vec = DictVectorizer(sparse=False)
    model = _logreg(C).fit(vec.fit_transform(rows), y, sample_weight=w)
    return vec, model


def _truncate(snaps: list[Snapshot], cut: dt.date) -> list[Snapshot]:
    """What the training fold could know on `cut`: snapshots before it,
    with outcomes after it hidden (they become censored)."""
    out = []
    for s in snaps:
        if s.day >= cut:
            continue
        seen_docs = s.days_to_docs if s.days_to_docs is not None and s.day + dt.timedelta(days=s.days_to_docs) < cut else None
        out.append(Snapshot(s.key, s.day, s.state, seen_docs, min(s.observable_days, (cut - s.day).days - 1)))
    return out


def _platt(p: np.ndarray, y: np.ndarray):
    from sklearn.linear_model import LogisticRegression
    lg = np.log(np.clip(p, 1e-6, 1 - 1e-6) / (1 - np.clip(p, 1e-6, 1 - 1e-6))).reshape(-1, 1)
    m = LogisticRegression(C=100.0, max_iter=1000).fit(lg, y)
    return float(m.coef_[0][0]), float(m.intercept_[0])


def _reliability(p: np.ndarray, y: np.ndarray, bins: int = 5) -> list[dict]:
    order = np.argsort(p, kind="mergesort")
    out = []
    for chunk in np.array_split(order, bins):
        if len(chunk) == 0:
            continue
        out.append({"n": int(len(chunk)), "predicted": round(float(p[chunk].mean()), 3),
                    "actual": round(float(y[chunk].mean()), 3),
                    "range": [round(float(p[chunk].min()), 3), round(float(p[chunk].max()), 3)]})
    return out


def _scores(p: np.ndarray, y: np.ndarray, base: np.ndarray | float) -> dict:
    eps = 1e-6
    pc = np.clip(p, eps, 1 - eps)
    brier = float(np.mean((p - y) ** 2))
    brier_base = float(np.mean((np.asarray(base) - y) ** 2))
    rel = _reliability(p, y, 5)
    return {
        "n": int(len(y)), "positives": int(y.sum()), "rate": round(float(y.mean()), 4),
        "auc": (round(a, 4) if (a := _auc(y, p)) is not None else None),
        "brier": round(brier, 4), "brier_base_rate": round(brier_base, 4),
        "brier_skill": round(1 - brier / brier_base, 4) if brier_base else None,
        "log_loss": round(float(-np.mean(y * np.log(pc) + (1 - y) * np.log(1 - pc))), 4),
        "ece": round(float(np.mean([abs(r["predicted"] - r["actual"]) for r in rel])), 4),
        "reliability": rel,
    }


RULE_PRIOR_WEIGHT = 20  # shrink thin rule groups toward the overall rate


def rule_table(snaps: list[Snapshot], data_end: dt.date) -> dict:
    """Docs rate within each horizon for every value of the floor's rule
    (_heuristic), recency-weighted like the model, shrunk toward the
    overall rate so a group of five leads can't claim 40%."""
    w_all = _weights(snaps, data_end)
    table: dict = {"overall": {}, "by_score": {}}
    for h, b in HORIZONS.items():
        tot = pos = 0.0
        groups: dict[float, list[float]] = {}
        for s, w in zip(snaps, w_all):
            y = _label(s, b)
            if y is None:
                continue
            k = round(_heuristic(s.state), 2)
            g = groups.setdefault(k, [0.0, 0.0, 0])
            g[0] += w * y
            g[1] += w
            g[2] += 1
            pos += w * y
            tot += w
        base = pos / tot if tot else 0.0
        table["overall"][h] = round(base, 4)
        for k, (gp, gt, n) in groups.items():
            rate = (gp + RULE_PRIOR_WEIGHT * base) / (gt + RULE_PRIOR_WEIGHT)
            table["by_score"].setdefault(k, {})[h] = round(rate, 4)
            table["by_score"][k]["n"] = max(table["by_score"][k].get("n", 0), n)
    return table


def _rule_reason(state: dict) -> list[str]:
    color = (state.get("last_color") or "no color").lower()
    out = [f"floor rule: color {color}"]
    if state.get("docs_promised"):
        out.append("+ has promised docs")
    return out


def _heuristic(state: dict) -> float:
    """The floor's rule of thumb, as a benchmark the model must beat:
    stage color, plus an open promise."""
    color = {"sage": .5, "flamingo": .4, "lavender": .4, "grape": .4, "tangerine": .3, "banana": .1}
    return color.get((state.get("last_color") or "").lower(), .2) + .2 * bool(state.get("docs_promised"))


def _within_auc(y: np.ndarray, p: np.ndarray, group: np.ndarray) -> float | None:
    """AUC counted only between leads the floor rule scores the SAME: does
    the model order leads correctly inside a rule tie? Pairs pooled over
    groups (each group weighted by its positive x negative pairs)."""
    num = den = 0.0
    for g in np.unique(group):
        m = group == g
        npos, nneg = int(y[m].sum()), int(m.sum() - y[m].sum())
        if npos and nneg:
            num += _auc(y[m], p[m]) * npos * nneg
            den += npos * nneg
    return num / den if den else None


BOOTSTRAP_REPS = 400


def _bootstrap(y: np.ndarray, p: np.ndarray, rule: np.ndarray, reps: int = BOOTSTRAP_REPS) -> dict:
    """90% intervals (resampling the out-of-fold rows) for the model's AUC,
    the model-minus-rule AUC gap and the within-rule-tie AUC. With ~70
    docs events these intervals are wide; that is the point of showing
    them."""
    rng = np.random.default_rng(7)
    auc_m, gap, within = [], [], []
    n = len(y)
    for _ in range(reps):
        i = rng.integers(0, n, n)
        a, r, w = _auc(y[i], p[i]), _auc(y[i], rule[i]), _within_auc(y[i], p[i], rule[i])
        if a is not None and r is not None:
            auc_m.append(a)
            gap.append(a - r)
        if w is not None:
            within.append(w)

    def ci(v):
        return [round(float(np.percentile(v, 5)), 4), round(float(np.percentile(v, 95)), 4)] if v else None
    w_pt = _within_auc(y, p, rule)
    return {"auc_ci90": ci(auc_m), "gap_vs_rule_ci90": ci(gap),
            "within_rule_auc": round(w_pt, 4) if w_pt is not None else None, "within_rule_auc_ci90": ci(within),
            "reps": reps}


# --- Guardrails -------------------------------------------------------------
# The model only takes over from the floor rule when it wins CLEARLY:
#   * Brier skill > 0 (its probabilities beat the base rate), and
#   * it beat the rule's AUC in each of the last PROMOTE_STREAK scored weeks, and
#   * the 90% interval on (model AUC - rule AUC) sits above zero.
# Feature sets: the simplest set is the incumbent; a richer set replaces
# it only if it passes the same test and the incumbent doesn't. Most weeks
# the honest answer is "keep the rule" -- one good week moves nothing.
PROMOTE_STREAK = 3
INCUMBENT_SET = "simple"


def _promotion(m: dict) -> dict:
    ev = m.get("oof_7d") or {}
    unc = m.get("uncertainty") or {}
    recent = [f for f in m.get("folds", []) if f.get("auc") is not None and f.get("rule_auc") is not None]
    recent = recent[-PROMOTE_STREAK:]
    streak = len(recent) == PROMOTE_STREAK and all(f["auc"] > f["rule_auc"] for f in recent)
    gap = unc.get("gap_vs_rule_ci90")
    checks = {
        "brier_skill_positive": (ev.get("brier_skill") or 0) > 0,
        f"beat_rule_last_{PROMOTE_STREAK}_weeks": streak,
        "gap_vs_rule_ci_above_zero": bool(gap and gap[0] > 0),
        "enough_docs_events": ev.get("positives", 0) >= LIVE_MIN_POSITIVES // 2,
    }
    return {"eligible": all(checks.values()), "checks": checks,
            "weeks": [{"week_of": f["week_of"], "model": f["auc"], "rule": f["rule_auc"]} for f in recent]}


# Blend: the rule sets the level; the model may nudge leads up/down
# (log-odds shift relative to the other leads in the same rule group) with
# a weight earned from within-tie skill out of sample.
BLEND_WEIGHTS = {"model_live": 1.0, "proven": 0.75, "leaning": 0.4, "tiebreak": 0.1, "off": 0.0}
# "off": inside a rule tie the model orders leads no better than a coin flip
# (within-tie AUC <= 0.5). Then it doesn't touch the list at all and ties are
# shuffled at random by choose_picks -- which also keeps the test fair.


def _blend_level(m: dict, live: bool) -> tuple[str, float, dict]:
    unc = m.get("uncertainty") or {}
    folds = [f["within_rule_auc"] for f in m.get("folds", []) if f.get("within_rule_auc") is not None]
    wins = sum(w > 0.5 for w in folds)
    need = math.ceil(len(folds) * 2 / 3) if folds else 1
    pt, ci = unc.get("within_rule_auc"), unc.get("within_rule_auc_ci90")
    if live:
        level = "model_live"
    elif ci and ci[0] > 0.5 and wins >= need:
        level = "proven"
    elif pt and pt > 0.55 and wins >= need:
        level = "leaning"
    elif pt and pt > 0.5:
        level = "tiebreak"
    else:
        level = "off"
    ev = {"within_rule_auc": pt, "ci90": ci, "weeks_won": wins, "weeks": len(folds), "weeks_needed": need}
    return level, BLEND_WEIGHTS[level], ev


def _evaluate(snaps: list[Snapshot], data_end: dt.date, feature_set: str) -> tuple[dict, object | None]:
    """Rolling-origin evaluation of one feature set.

    For each of the last FOLDS weeks whose 7-day outcome is fully observed:
    train on what was knowable before that week (recency-weighted,
    outcomes after the cut hidden), predict the week. A Platt calibrator
    fitted on EARLIER weeks' out-of-fold predictions is tested on the next
    week; it is kept only if it beats the raw probabilities there (on this
    floor the base rate drifts week to week, and a stale calibrator can
    hurt). Returns (metrics, calibrator or None)."""
    hb = HORIZONS["7d"]
    ff = FEATURE_SETS[feature_set][0]
    last_test_start = data_end - dt.timedelta(days=BUCKETS[hb][1] + FOLD_DAYS - 1)
    fold_starts = [last_test_start - dt.timedelta(days=FOLD_DAYS * k) for k in reversed(range(FOLDS))]
    metrics: dict = {"feature_set": feature_set, "folds": []}
    oof = []  # (fold, raw, calibrated, y, heuristic, base, has_cal)
    for k, start in enumerate(fold_starts):
        end = start + dt.timedelta(days=FOLD_DAYS)
        train = _truncate(snaps, start)
        test = [s for s in snaps if start <= s.day < end and _label(s, hb) is not None]
        if not test:
            continue
        priors = priors_from(train)
        vec, model = _fit(train, priors, start, feature_set)
        if model is None:
            continue
        tmp = DocsModel(vec, model, None, priors, feature_set=feature_set)
        fx = [ff(s.state, priors) for s in test]
        raw = tmp.cumulative(fx, calibrated=False)[:, hb]
        earlier = [o for o in oof if o[0] < k]
        cal = None
        if len(earlier) >= 100 and 0 < sum(o[3] for o in earlier) < len(earlier):
            cal = _platt(np.array([o[1] for o in earlier]), np.array([o[3] for o in earlier]))
        tmp.calibrator = cal
        calp = tmp.cumulative(fx)[:, hb] if cal else raw
        tr_lab = [_label(s, hb) for s in train if _label(s, hb) is not None]
        base = float(np.mean(tr_lab)) if tr_lab else 0.05
        ys = [_label(s, hb) for s in test]
        ya, ha = np.array(ys), np.array([_heuristic(s.state) for s in test])
        fa, fr, fw = _auc(ya, raw), _auc(ya, ha), _within_auc(ya, raw, ha)
        metrics["folds"].append({"week_of": start.isoformat(), "n": len(test), "docs": int(sum(ys)),
                                 "auc": round(fa, 3) if fa is not None else None,
                                 "rule_auc": round(fr, 3) if fr is not None else None,
                                 "within_rule_auc": round(fw, 3) if fw is not None else None})
        for s, r, c, y in zip(test, raw, calp, ys):
            oof.append((k, float(r), float(c), y, _heuristic(s.state), base, cal is not None))
    calibrator = None
    if oof:
        y = np.array([o[3] for o in oof])
        raw = np.array([o[1] for o in oof])
        base = np.array([o[5] for o in oof])
        metrics["oof_7d"] = _scores(raw, y, base)
        heur = np.array([o[4] for o in oof])
        metrics["benchmark_color_plus_promise_auc"] = (round(a, 4) if (a := _auc(y, heur)) is not None else None)
        metrics["uncertainty"] = _bootstrap(y, raw, heur)
        sel = np.array([o[6] for o in oof])
        if sel.sum() >= 50:
            cal_s = _scores(np.array([o[2] for o in oof])[sel], y[sel], base[sel])
            raw_s = _scores(raw[sel], y[sel], base[sel])
            metrics["calibration_test"] = {"raw_brier": raw_s["brier"], "calibrated_brier": cal_s["brier"],
                                           "raw_ece": raw_s["ece"], "calibrated_ece": cal_s["ece"], "n": int(sel.sum())}
            if cal_s["brier"] < raw_s["brier"] and 0 < y.sum() < len(y):
                calibrator = _platt(raw, y)
        metrics["calibrated"] = calibrator is not None
    return metrics, calibrator


def _rank(m: dict) -> tuple:
    ev = m.get("oof_7d") or {}
    return ((ev.get("brier_skill") or -1) > 0, ev.get("auc") or 0)


def fit(timelines: dict[str, list[lt.Event]], data_end: dt.date) -> tuple[DocsModel, list[Snapshot]]:
    """Evaluate every feature set out of sample, crown the best as
    champion (positive Brier skill first, then AUC), refit it on all data.
    The others are reported as challengers so the switch is visible when
    the full model starts winning."""
    snaps = build_snapshots(timelines, data_end)
    hb = HORIZONS["7d"]
    sig = hashlib.sha1(f"{len(snaps)}:{data_end}".encode()).hexdigest()[:8]
    results = {name: _evaluate(snaps, data_end, name) for name in FEATURE_SETS}
    promo = {n: _promotion(r[0]) for n, r in results.items()}
    champ = INCUMBENT_SET if INCUMBENT_SET in results else next(iter(results))
    if not promo[champ]["eligible"]:
        eligible = [n for n in results if promo[n]["eligible"]]
        if eligible:
            champ = max(eligible, key=lambda n: _rank(results[n][0]))
    m_eval, calibrator = results[champ]
    priors_all = priors_from(snaps)
    vec_all, model_all = _fit(snaps, priors_all, data_end, champ)
    ev = m_eval.get("oof_7d") or {}
    live = model_all is not None and promo[champ]["eligible"] and (ev.get("auc") or 0) >= LIVE_MIN_AUC
    metrics = {
        "data_end": data_end.isoformat(), "snapshots": len(snaps), "half_life_days": HALF_LIFE_DAYS,
        "champion": champ, **m_eval,
        "challengers": {n: {"oof_7d_auc": (r[0].get("oof_7d") or {}).get("auc"),
                            "oof_7d_brier_skill": (r[0].get("oof_7d") or {}).get("brier_skill"),
                            "folds": r[0].get("folds")} for n, r in results.items() if n != champ},
        "live_rule": (f"Brier skill > 0, beat the floor rule in each of the last {PROMOTE_STREAK} weeks, "
                      f"90% interval on (model AUC - rule AUC) above 0, AUC >= {LIVE_MIN_AUC}"),
        "promotion": promo[champ],
        "challenger_promotion": {n: promo[n]["eligible"] for n in results if n != champ},
    }
    pos7 = int(sum(_label(s, hb) or 0 for s in snaps))
    dm = DocsModel(vec_all, model_all, calibrator, priors_all, metrics, "LIVE" if live else "SHADOW",
                   f"{MODEL_FAMILY}-{champ}-{sig}", len(snaps), pos7, champ)
    dm.rule = rule_table(snaps, data_end)
    level, weight, blend_ev = _blend_level(m_eval, live)
    dm.blend_level, dm.blend_weight = level, weight
    dm.metrics["blend"] = {"level": level, "weight": weight, **blend_ev}
    dm.metrics["ranker"] = "model" if live else f"floor rule + brain nudge ({level}, w={weight})"
    if model_all is not None:
        coef = dict(zip(vec_all.feature_names_, model_all.coef_[0]))
        dm.metrics["top_drivers"] = [
            {"feature": _readable(k), "coef": round(float(v), 3)}
            for k, v in sorted(coef.items(), key=lambda kv: -abs(kv[1])) if not k.startswith("bucket=")
        ][:12]
    return dm, snaps


def _logit(p):
    p = np.clip(np.asarray(p, dtype=float), 1e-4, 1 - 1e-4)
    return np.log(p / (1 - p))


def _sigmoid(z):
    return 1 / (1 + np.exp(-np.asarray(z, dtype=float)))


_COLOR_WORDS = {"graphite": "lost before", "tangerine": "owes docs", "banana": "on the drip",
                "default": "no stage color yet", "": "no stage color yet", "sage": "docs in",
                "flamingo": "submitted", "lavender": "offer out", "grape": "contract out"}
NUDGE_SHOWN = 0.15  # log-odds; smaller nudges only break ties and aren't worth a word


def plain_reason(state: dict, nudge: float, model_why: list[str], live: bool = False) -> str:
    """One line a broker can read in two seconds: what the floor rule sees,
    plus what moved the brain (only when it moved the lead noticeably)."""
    color = (state.get("last_color") or "").lower()
    parts = []
    if state.get("docs_promised") and not state.get("docs_ever"):
        parts.append("promised docs, never sent")
    elif state.get("docs_promised"):
        parts.append("has promised docs before")
    word = _COLOR_WORDS.get(color, color)
    if color == "graphite":
        word += " (revisit date passed)" if state.get("revisit_on") else " (no revisit date set)"
    parts.append(word)
    if model_why and (live or abs(nudge) >= NUDGE_SHOWN):
        sign = "+" if (nudge >= 0 or live) else "-"
        why = next((m[2:] for m in model_why if m.startswith(sign)), None)
        if why:
            parts.append(("brain: " if live else ("brain up: " if sign == "+" else "brain down: ")) + why)
    return "; ".join(parts)


PRE_DOCS_COLORS = {"default", "tangerine", "banana", "graphite", "unknown", ""}


def forecast(dm: DocsModel, timelines: dict[str, list[lt.Event]], as_of: dt.datetime, stale_days: int = 60,
             scope: str = "pre_docs") -> list[dict]:
    """Score every live lead (not Tomato, touched in the last `stale_days`,
    no docs in the last RECENT_DOCS_DAYS) as of `as_of`.

    scope="pre_docs" (default) keeps leads still owing a first file
    (Default / Tangerine / Banana / Graphite / no color); "all" also
    includes Sage+ files, where "docs" means the missing months."""
    rows, feats = [], []
    for key, events in timelines.items():
        state = lt.lead_state(events, as_of)
        if not state.get("calls"):
            continue
        if (state.get("last_color") or "").lower() == "tomato":
            continue
        if state.get("days_since_last_touch") is None or state["days_since_last_touch"] > stale_days:
            continue
        if state.get("last_docs_on") and (as_of.date() - dt.date.fromisoformat(state["last_docs_on"])).days <= RECENT_DOCS_DAYS:
            continue
        color = (state.get("last_color") or "").lower()
        if scope == "pre_docs" and color not in PRE_DOCS_COLORS:
            continue
        name = next((e.data.get("lead_name") for e in reversed(events) if e.data.get("lead_name")), key)
        rule_score = round(_heuristic(state), 2)
        rule_reasons = _rule_reason(state)
        f = dm.feats(state)
        feats.append(f)
        rows.append({"calendar_event_id": None if key.startswith("name:") else key, "lead": name,
                     "color": state.get("last_color"), "days_since_last_touch": state.get("days_since_last_touch"),
                     "revisit_on": state.get("revisit_on"), "_state": state,
                     "open_promises": (state.get("docs_promised") or 0) - (state.get("promises_matured") or 0),
                     "has_statements": bool(state.get("statement")),
                     "stage_group": "pre_docs" if color in PRE_DOCS_COLORS else "file_open", "_f": f,
                     "_rule": (rule_score, rule_reasons)})
    if not rows:
        return []
    use_rule = dm.mode != "LIVE" and dm.rule is not None
    cum = dm.cumulative(feats) if dm.model is not None else None
    w = dm.blend_weight if use_rule else 1.0
    # model log-odds relative to the other scored leads in the same rule group
    rel = np.zeros((len(rows), len(HORIZONS)))
    if use_rule and cum is not None:
        lo = _logit(cum)
        groups: dict[float, list[int]] = {}
        for i, r in enumerate(rows):
            groups.setdefault(r["_rule"][0], []).append(i)
        for idx in groups.values():
            rel[idx] = lo[idx] - lo[idx].mean(axis=0)
    for i, r in enumerate(rows):
        f, state = r.pop("_f"), r.pop("_state")
        score, _why = r.pop("_rule")
        model_why = dm.reasons(f, 3) if cum is not None else []
        if use_rule:
            rates = dm.rule["by_score"].get(score) or dm.rule["overall"]
            base = np.array([rates.get(h, dm.rule["overall"][h]) for h in HORIZONS])
            p = _sigmoid(_logit(base) + w * rel[i])
            nudge = float(w * rel[i][HORIZONS["7d"]])
            r["ranker"] = "rule+brain"
            r["rule_p_7d"] = float(base[HORIZONS["7d"]])
        else:
            p = cum[i]
            nudge = 0.0
            r["ranker"] = "model"
        r.update({f"p_{h}": round(float(p[b]), 4) for h, b in HORIZONS.items()})
        r["_sort"] = float(p[HORIZONS["7d"]])
        r["nudge"] = round(nudge, 3)
        r["reason"] = plain_reason(state, nudge, model_why, live=not use_rule)
        r["reasons"] = [r["reason"]]
    rows.sort(key=lambda r: -r.pop("_sort"))
    return rows


# ---------------------------------------------------------------------------
# In-process cache for the API (refit at most every CACHE_MINUTES)
# ---------------------------------------------------------------------------

CACHE_MINUTES = 60
_cache: dict = {}


def get_model(ledger: dict) -> tuple[DocsModel, dict]:
    sig = (len(ledger.get("touches", [])), len(ledger.get("statements", [])), len(ledger.get("claims", [])),
           len(ledger.get("color_moves", [])), len(ledger.get("milestones", [])))
    now = dt.datetime.now()
    hit = _cache.get("model")
    if hit and hit[0] == sig and (now - hit[1]).total_seconds() < CACHE_MINUTES * 60:
        return hit[2], hit[3]
    timelines = lt.build_timelines(ledger)
    data_end = max((t["occurred_on"] for t in ledger.get("touches", []) if t.get("occurred_on")), default=dt.date.today())
    dm, _ = fit(timelines, data_end)
    _cache["model"] = (sig, now, dm, timelines)
    logger.info("docs model refit: %s %s auc=%s", dm.version, dm.mode, (dm.metrics.get("oof_7d") or {}).get("auc"))
    return dm, timelines
