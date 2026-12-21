"""Ledger data-quality report: the logging gaps that cost the Brain the
most prediction power, measured so the floor can fix them.

A model can only be as good as its labels. Each check below is a gap seen
in the real ledger (Dec 2026): double-writes, reps who log contacts but
not their no-answers, conversations with no pitch angle, dead leads with
no reason, promises with no due date, claims never checked against the
statements, docs in with no Statement Math. Pure functions over plain
dicts (floor_ledger.load_all output or a parsed export).
"""

from __future__ import annotations

import datetime as dt
from collections import Counter, defaultdict

from app.services.lead_timeline import CALLS, CONVERSATION, DEAD_COLORS, PICKUP, _key, _norm_name

RESULT_CODES = CALLS | {"TEXT_SENT", "EMAIL_SENT"}
NO_PICKUP = CALLS - PICKUP
MIN_CALLS_FOR_VOICE_CHECK = 15
LOW_NO_PICKUP_SHARE = 0.15   # a real dialer day is mostly no-answers; under 15% logged = likely unlogged
CLAIM_BACKLOG_DAYS = 14
ANGLE_TAG_START = dt.date(2026, 12, 21)  # Floor Rule "ANGLE TAG" added; older notes never had one


def _dupe_key(t: dict) -> tuple:
    return (_key(t), t.get("occurred_on"), t.get("occurred_time"), (t.get("line") or "").lower(),
            (t.get("voice") or "").lower(), t.get("result"), (t.get("channel") or "").lower())


def _pct(n: int, d: int) -> float | None:
    return round(n / d, 3) if d else None


def _check(name: str, bad: int, total: int, why: str, fix: str, examples: list | None = None,
           weight: float = 1.0) -> dict:
    return {"check": name, "bad": bad, "total": total, "rate": _pct(bad, total), "why": why, "fix": fix,
            "examples": (examples or [])[:8], "weight": weight}


def report(ledger: dict[str, list[dict]], today: dt.date | None = None, recent_days: int = 30) -> dict:
    today = today or dt.date.today()
    since = today - dt.timedelta(days=recent_days)
    touches = ledger.get("touches", [])
    recent = [t for t in touches if t.get("occurred_on") and since <= t["occurred_on"] <= today]
    checks = []

    # 1. exact double-writes
    seen, dupes, dupe_leads = set(), 0, Counter()
    for t in touches:
        k = _dupe_key(t)
        # "2x / called twice" rows are real attempts; they differ by the "(1 of 2)" evidence
        # suffix, which is not mirrored, so only count repeats beyond what a 2x note explains
        if k in seen:
            dupes += 1
            dupe_leads[t.get("lead_name")] += 1
        seen.add(k)
    checks.append(_check(
        "duplicate_touch_rows", dupes, len(touches),
        "Same lead, date, time, line, voice and result written more than once. Part of this is real "
        "'called 2x' attempts with no time; the rest is double-writes that inflate try counts.",
        "Sync dedupe on Event ID + Date + Time + Result; write '2x' calls with a time.",
        [f"{n} ({c})" for n, c in dupe_leads.most_common(8)], weight=0.5))

    # 2. result codes outside the vocabulary
    odd = [t for t in touches if t.get("result") and t["result"] not in RESULT_CODES]
    checks.append(_check(
        "nonstandard_result_codes", len(odd), len(touches),
        "Results the models cannot read (they are dropped from training).",
        "Use only NA, VM, AI_SCREENER, HANGUP, RANG_NO_PICKUP, BAD_NUMBER, CONTACT, TEXT_SENT, EMAIL_SENT, "
        "DOCS_PROMISED, DOCS_IN.",
        [f"{c} x{n}" for c, n in Counter(t["result"] for t in odd).most_common(8)]))

    # 3. conversations with no angle (recent window: the tag started 12/21/26)
    convos = [t for t in recent if t.get("result") in CONVERSATION and t["occurred_on"] >= ANGLE_TAG_START
              and (t.get("source") or "") != "transcript backfill 12/21"]
    untagged = [t for t in convos if not t.get("angle")]
    by_voice = Counter((t.get("voice") or "?") for t in untagged)
    checks.append(_check(
        "conversations_without_angle", len(untagged), len(convos),
        "Without the pitch angle the Brain cannot learn which pitch gets docs.",
        "End every real-conversation note with 'Angle: X' (Floor Rules, ANGLE TAG).",
        [f"{v}: {n}" for v, n in by_voice.most_common(8)], weight=2.0))

    # 4. voices that log contacts but not their no-answers
    per_voice: dict[str, Counter] = defaultdict(Counter)
    for t in recent:
        if t.get("result") in CALLS:
            per_voice[(t.get("voice") or "?").strip()]["calls"] += 1
            per_voice[(t.get("voice") or "?").strip()]["no_pickup"] += t["result"] in NO_PICKUP
    low = []
    eligible = 0
    for voice, c in per_voice.items():
        if c["calls"] < MIN_CALLS_FOR_VOICE_CHECK:
            continue
        eligible += 1
        share = c["no_pickup"] / c["calls"]
        if share < LOW_NO_PICKUP_SHARE:
            low.append(f"{voice}: {c['no_pickup']}/{c['calls']} logged calls are no-answers ({share:.0%})")
    checks.append(_check(
        "voices_not_logging_no_answers", len(low), eligible,
        "A rep who only logs pickups looks like a 90% pickup rate, which makes rep and line comparisons "
        "meaningless and biases the pickup model.",
        "Every dial gets a line in the notes, including 'na' and 'vm'.", low, weight=2.0))

    # 5. touches missing time / voice / line / event id (recent)
    calls_recent = [t for t in recent if t.get("result") in CALLS]
    no_time = [t for t in calls_recent if not t.get("occurred_time")]
    checks.append(_check(
        "calls_without_time", len(no_time), len(calls_recent),
        "No time means the best-hour model cannot learn from the call.",
        "Write the time on every attempt (e.g. '10:47AM called 2x na').",
        sorted({t.get("lead_name") or "?" for t in no_time})[:8]))
    unknown_line = [t for t in calls_recent if (t.get("line") or "Unknown").lower() in ("unknown", "")]
    checks.append(_check(
        "calls_without_line", len(unknown_line), len(calls_recent),
        "Line (Seb cell / Dialer / Tony cell...) drives pickup; Seb's cell is burning out and this is how we see it.",
        "Say which phone: 'from cell', 'dialer', 'Tony cell'.",
        sorted({t.get("lead_name") or "?" for t in unknown_line})[:8]))
    no_event = [t for t in touches if not (t.get("calendar_event_id") or "").strip()]
    checks.append(_check(
        "touches_without_event_id", len(no_event), len(touches),
        "Rows that cannot be joined to their lead's other history.",
        "Sync must copy the calendar event id into Touch Log D.",
        sorted({t.get("lead_name") or "?" for t in no_event})[:8], weight=0.5))

    # 6. promises without a due date
    promises = [t for t in recent if t.get("result") == "DOCS_PROMISED"]
    no_due = [t for t in promises if not (t.get("promise_due") or "").strip()]
    checks.append(_check(
        "promises_without_due", len(no_due), len(promises),
        "Without when-he-said, the Brain cannot tell a late promise from an on-time one.",
        "Log what he said: 'will send tonight', 'by 3PM', 'Monday'.",
        sorted({t.get("lead_name") or "?" for t in no_due})[:8]))

    # 7. dead leads with no reason (latest color per lead)
    latest: dict[str, dict] = {}
    for c in sorted(ledger.get("color_moves", []), key=lambda c: (c.get("seen_at") or dt.datetime.min, c.get("sheet_row") or 0)):
        latest[_norm_name(c.get("lead_name"))] = c
    dead = [c for c in latest.values() if (c.get("new_color") or "").lower() in DEAD_COLORS]
    no_reason = [c for c in dead if not (c.get("reason") or "").strip() or (c.get("reason") or "").upper().startswith("UNKNOWN")]
    checks.append(_check(
        "dead_without_reason", len(no_reason), len(dead),
        "A dead lead with no reason teaches nothing: placater, funded elsewhere, no need and bad data all "
        "look the same.",
        "Fill Color Log H for every Tomato/Graphite move.",
        [c.get("lead_name") for c in no_reason][:8], weight=1.5))

    # 8. claims never checked against statements, for leads that HAVE statements
    stmt_ids = {_key(s) for s in ledger.get("statements", [])}
    stmt_names = {_norm_name(s.get("lead_name")) for s in ledger.get("statements", [])}

    def has_statements(item: dict) -> bool:
        return _key(item) in stmt_ids or _norm_name(item.get("lead_name")) in stmt_names

    claims = ledger.get("claims", [])
    checkable = [c for c in claims if has_statements(c)]
    backlog = [c for c in checkable if not (c.get("verdict") or "").strip()
               and c.get("said_on") and (today - c["said_on"]).days >= CLAIM_BACKLOG_DAYS]
    checks.append(_check(
        "claims_unverified_with_statements", len(backlog), len(checkable),
        "The honesty score (said vs statements) is one of the strongest docs/funding signals; unverified "
        "claims leave it at 'no evidence'.",
        "Daily sweep fills Said vs Real G-K once statements are in.",
        sorted({c.get("lead_name") or "?" for c in backlog})[:8], weight=1.5))

    # 9. docs in recently with no Statement Math rows
    docs_items = [t for t in recent if t.get("result") == "DOCS_IN"]
    docs_items += [m for m in ledger.get("milestones", [])
                   if (m.get("stage") or "") == "DOCS_IN" and m.get("occurred_on") and since <= m["occurred_on"] <= today]
    docs_leads = {_norm_name(d.get("lead_name")) or _key(d): d for d in docs_items}
    missing_stmt = sorted(d.get("lead_name") or k for k, d in docs_leads.items() if not has_statements(d))
    checks.append(_check(
        "docs_in_without_statement_math", len(missing_stmt), len(docs_leads),
        "Statements we hold but never read: revenue, balances, NSFs and positions (% paid) never reach the "
        "Brain.",
        "Read every statement set into Statement Math (one row per account-month).",
        missing_stmt[:8], weight=1.5))

    # overall score: weighted share of clean rows across checks that have data
    num = den = 0.0
    for c in checks:
        if c["total"]:
            num += c["weight"] * (1 - c["rate"])
            den += c["weight"]
    score = round(100 * num / den) if den else None
    checks.sort(key=lambda c: -(c["weight"] * (c["rate"] or 0)))
    return {
        "as_of": today.isoformat(), "recent_days": recent_days, "score": score,
        "rows": {k: len(v) for k, v in ledger.items()},
        "checks": checks,
    }
