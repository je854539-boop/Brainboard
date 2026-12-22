"""Explore tests: randomized lever tests that prove CAUSE, not correlation.

Every study so far is observational: merchants who got texts sent more, but
maybe reps only text the warm ones. Randomizing who gets the lever answers
"does the lever cause the send?".

Each test has an eligibility rule (read from the lead's timeline as of the
morning), a stable coin flip (hash of test + lead key, so a lead never
switches arms), an instruction for the TREAT arm, a compliance check (did
the floor actually do it?) and the outcome it is graded on. Analysis is
intention-to-treat: a lead is graded in the arm it was dealt, done or not,
and compliance is reported next to it.

Humans do every touch. The brain only deals the cards: no AI calls or texts.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import math
from dataclasses import dataclass
from typing import Callable

from app.services import docs_model
from app.services import lead_timeline as lt
from app.services import levers as levers_mod

MOVED = {"OFFER", "APPROVED", "CONTRACT_SENT", "SIGNED"} | set(lt.CLOSED_STAGES)
ADVANCE = {"SUBMITTED"} | MOVED


def _voice(e: lt.Event) -> str | None:
    v = str(e.data.get("voice") or "").split()
    v = v[0].lower() if v else ""
    return None if v in ("", "unknown", "?") else v


def _convos(seen):
    return [e for e in seen if e.kind == "touch" and e.data.get("result") in lt.CONVERSATION]


def _closed(seen):
    return any(e.kind == "milestone" and e.data.get("stage") in lt.CLOSED_STAGES for e in seen)


# ---------- eligibility (as of the morning of `day`, from `seen` only) ----------

def _elig_second_voice(seen, day):
    """Docs in within 45 days, file not moved, and at most one voice on it in
    the last 7 days (the SINGLE VOICE files plus docs-in files gone one-rep)."""
    docs = docs_model._arrivals(seen)
    if not docs or (day - docs[-1]).days > 45 or _closed(seen):
        return False
    if any(e.kind == "milestone" and e.data.get("stage") in MOVED for e in seen):
        return False
    recent = {_voice(e) for e in seen if e.kind == "touch" and (day - e.at.date()).days <= 7} - {None}
    return len(recent) <= 1


def _elig_ask_text(seen, day):
    """A real conversation in the last 3 days and no docs yet."""
    if docs_model._arrivals(seen) or _closed(seen):
        return False
    return any((day - e.at.date()).days <= 3 for e in _convos(seen))


def _elig_burst(seen, day):
    """First real conversation 0-2 days ago, no docs yet."""
    if docs_model._arrivals(seen) or _closed(seen):
        return False
    c = _convos(seen)
    return bool(c) and (day - c[0].at.date()).days <= 2


# ---------- compliance (did the floor do it within the window?) ----------

def _did_second_voice(events, day, seen):
    before = {_voice(e) for e in seen if e.kind == "touch"
              and (day - e.at.date()).days <= 7} - {None}
    return any(e.kind == "touch" and _voice(e) and _voice(e) not in before
               and day <= e.at.date() <= day + dt.timedelta(days=2) for e in events)


def _did_ask_text(events, day, seen):
    """A text went out within 2 days. Ask wording is rarely logged (2 of 219
    texts carry an ask tag), so any text counts; reps should log 'Text: ask ...'."""
    return any(e.kind == "touch" and day <= e.at.date() <= day + dt.timedelta(days=2)
               and "TEXT" in levers_mod.levers_for(e.data) for e in events)


def _did_burst(events, day, seen):
    days = {e.at.date() for e in events if e.kind == "touch" and day <= e.at.date() <= day + dt.timedelta(days=2)}
    return len(days) >= 2 and sum(1 for e in events if e.kind == "touch"
                                  and day <= e.at.date() <= day + dt.timedelta(days=2)) >= 3


# ---------- outcomes ----------

def _docs_7d(events, day):
    return any(day <= a <= day + dt.timedelta(days=7) for a in docs_model._arrivals(events))


def _adv_14d(events, day):
    return any(e.kind == "milestone" and e.data.get("stage") in ADVANCE
               and day <= e.at.date() <= day + dt.timedelta(days=14) for e in events)


def _talk_3d(events, day):
    """Fast proxy: a real conversation (or docs) within 3 days."""
    return any(e.kind == "touch" and e.data.get("result") in lt.CONVERSATION
               and day <= e.at.date() <= day + dt.timedelta(days=3) for e in events) \
        or any(day <= a <= day + dt.timedelta(days=3) for a in docs_model._arrivals(events))


def _promise_or_docs_7d(events, day):
    """Fast proxy: a docs promise or docs within 7 days."""
    return any(e.kind == "touch" and e.data.get("result") in ("DOCS_PROMISED", "DOCS_IN")
               and day <= e.at.date() <= day + dt.timedelta(days=7) for e in events) or _docs_7d(events, day)


@dataclass(frozen=True)
class LeverTest:
    code: str
    question: str
    treat: str
    eligible: Callable
    complied: Callable
    outcome: Callable
    outcome_name: str
    horizon_days: int
    fast: Callable = _talk_3d
    fast_name: str = "talk in 3d"


TESTS = [
    LeverTest("2ND_VOICE", "Does a second voice within 24h move a docs-in file?",
              "add a second voice (another rep's cell) within 24h",
              _elig_second_voice, _did_second_voice, _adv_14d, "moved past docs in 14d", 14),
    LeverTest("ASK_TEXT", "Does a text with a specific ask beat business as usual?",
              "text a specific ask today: app + statements tonight",
              _elig_ask_text, _did_ask_text, _docs_7d, "docs in 7d", 7,
              _promise_or_docs_7d, "promise or docs in 7d"),
    LeverTest("BURST", "Do 3 touches in 48h beat spaced follow-up after a first conversation?",
              "burst: 3 touches across the next 48h, 1-day gaps max",
              _elig_burst, _did_burst, _docs_7d, "docs in 7d", 7,
              _promise_or_docs_7d, "promise or docs in 7d"),
]
BY_CODE = {t.code: t for t in TESTS}


def arm(test_code: str, lead_key: str) -> str:
    """Stable 50/50 coin flip: the same lead is always in the same arm."""
    h = hashlib.sha256(f"{test_code}|{lead_key}".encode()).digest()
    return "TREAT" if h[0] % 2 == 0 else "CONTROL"


def enroll(timelines: dict[str, list[lt.Event]], day: dt.date) -> list[dict]:
    """Leads newly eligible for each test this morning (one enrollment per lead per test)."""
    cut = dt.datetime.combine(day, dt.time.min)
    prev = dt.datetime.combine(day - dt.timedelta(days=1), dt.time.min)
    out = []
    for key, events in timelines.items():
        seen = lt.snapshot(events, cut)
        if not seen:
            continue
        for t in TESTS:
            if not t.eligible(seen, day):
                continue
            first = not t.eligible(lt.snapshot(events, prev), day - dt.timedelta(days=1))
            out.append({"test": t.code, "key": key, "day": day, "arm": arm(t.code, key),
                        "new": first})
    return out


def flag_text(enrollment: dict) -> str:
    t = BY_CODE[enrollment["test"]]
    if enrollment["arm"] == "TREAT":
        return f"TEST {t.code} TREAT: {t.treat}"
    return f"TEST {t.code} CONTROL: work as usual (no {t.code.lower().replace('_', ' ')} on purpose)"


def tests_for_lead(events: list[lt.Event], key: str, day: dt.date) -> list[str]:
    seen = lt.snapshot(events, dt.datetime.combine(day, dt.time.min))
    return [flag_text({"test": t.code, "arm": arm(t.code, key)}) for t in TESTS if seen and t.eligible(seen, day)]


def _wilson(k, n, z=1.645):
    if not n:
        return None
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return round(max(0, c - h), 3), round(min(1, c + h), 3)


def n_per_arm(p0: float, lift: float = 2.0, alpha_z: float = 1.645, power_z: float = 0.842) -> int:
    """Leads per arm to detect p0 -> p0*lift (one-sided 95%, 80% power)."""
    p1 = min(0.99, p0 * lift)
    pbar = (p0 + p1) / 2
    num = (alpha_z * math.sqrt(2 * pbar * (1 - pbar)) + power_z * math.sqrt(p0 * (1 - p0) + p1 * (1 - p1))) ** 2
    return math.ceil(num / (p1 - p0) ** 2) if p1 > p0 else 10 ** 6


def analyze(timelines: dict[str, list[lt.Event]], enrollments: list[dict], data_end: dt.date) -> dict:
    """Intention-to-treat read per test, only on enrollments whose horizon has passed."""
    res = {}
    for t in TESTS:
        arms = {"TREAT": [0, 0, 0, 0], "CONTROL": [0, 0, 0, 0]}   # n, success, complied, fast
        for en in enrollments:
            if en["test"] != t.code or not en.get("new", True):
                continue
            if en["day"] + dt.timedelta(days=t.horizon_days) > data_end:
                continue
            ev = timelines.get(en["key"], [])
            seen = lt.snapshot(ev, dt.datetime.combine(en["day"], dt.time.min))
            a = arms[en["arm"]]
            a[0] += 1
            a[1] += t.outcome(ev, en["day"])
            a[2] += t.complied(ev, en["day"], seen)
            a[3] += t.fast(ev, en["day"])
        out = {}
        for name, (n, k, c, f) in arms.items():
            out[name] = {"n": n, "rate": round(k / n, 3) if n else None, "ci90": _wilson(k, n),
                         "fast_rate": round(f / n, 3) if n else None,
                         "did_the_lever": round(c / n, 2) if n else None}
        tr, co = out["TREAT"], out["CONTROL"]
        out["lift"] = round(tr["rate"] / co["rate"], 2) if tr["rate"] and co["rate"] else None
        p0 = co["rate"] or 0.1
        out["needed_per_arm_for_2x"] = n_per_arm(max(p0, 0.02))
        out["read"] = ("too early" if min(tr["n"], co["n"]) < out["needed_per_arm_for_2x"] else
                       "first read ready")
        out["fast_lift"] = (round(tr["fast_rate"] / co["fast_rate"], 2)
                            if tr["fast_rate"] and co["fast_rate"] else None)
        out["fast_needed_per_arm_for_1_5x"] = n_per_arm(max(co["fast_rate"] or 0.2, 0.02), 1.5)
        res[t.code] = {"question": t.question, "outcome": t.outcome_name, "fast_outcome": t.fast_name, **out}
    return res
