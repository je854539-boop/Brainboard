"""Brain Ledger: the brain's memory of what it said, and the grade.

Every morning the brain writes down what it told the floor: each revival
nudge, each single-voice nudge, each docs promise it saw, and its 30-day
pipeline forecast. Each row has a due date. When a row comes due, the brain
checks the tabs and fills in:

  FOLLOWED  did the floor do the lever within 48h (Y / N), from the Touch Log
  OUTCOME   what happened by the due date (DOCS / TALKED / NONE, KEPT / BROKEN,
            or the actual funded dollars for a forecast)

That closes the loop: what it said -> did we act -> did it work -> grade.
Replay can't do this once rules change, and replay can't tell "ignored" from
"never shown". Read only on everything but the Brain Ledger tab.

Sheet columns (A:N):
  A Date | B Type | C Lead | D ID | E Item | F Brain said | G Value |
  H Lever | I Due | J Followed | K Outcome | L Actual | M Graded on | N Notes
"""
from __future__ import annotations

import datetime as dt
import re

from app.services import docs_model
from app.services import lead_timeline as lt
from app.services import levers
from app.services import money_view as mv
from app.services import revival

HEADER = ["Date", "Type", "Lead", "ID", "Item", "Brain said", "Value", "Lever",
          "Due", "Followed", "Outcome", "Actual", "Graded on", "Notes"]
NUDGE_DAYS, SV_DAYS, PROMISE_DAYS, FORECAST_DAYS = 7, 14, 3, 30
FOLLOW_HOURS = 48


def lever_of(nudge: str) -> str:
    n = nudge.lower()
    if "set send time" in n or "specific send time" in n:
        return "SEND_TIME"
    if "text" in n and "never texted" in n:
        return "TEXT"
    if "second voice" in n or "another rep's cell" in n:
        return "2ND_PHONE"
    if "quiet" in n:
        return "TOUCH"
    if "burst" in n:
        return "BURST"
    return "TOUCH"


# ---------------------------------------------------------------- logging

def rows_for_day(timelines, day: dt.date, picks: dict | None = None, money: dict | None = None) -> list[list]:
    """Today's ledger rows (A:I filled, J:N blank)."""
    d = day.isoformat()
    rows = []
    rev = (picks or {}).get("revival") or revival.revival_list(timelines, day)
    for r in rev.get("revivals", []):
        rows.append([d, "NUDGE", r["lead"], r.get("calendar_event_id", ""), "REVIVAL", r["nudge"],
                     r.get("score", ""), lever_of(r["nudge"]), (day + dt.timedelta(days=NUDGE_DAYS)).isoformat(),
                     "", "", "", "", "signal: " + ", ".join(r.get("signal", []))])
    for s in (picks or {}).get("single_voice", []):
        rows.append([d, "NUDGE", s["lead"], s.get("calendar_event_id", ""), "SINGLE_VOICE",
                     "second voice / phone / text on a docs-in file worked by one rep", "", "2ND_PHONE",
                     (day + dt.timedelta(days=SV_DAYS)).isoformat(), "", "", "", "", str(s.get("flag", ""))[:120]])
    # docs promises made yesterday (seen this morning)
    cut = dt.datetime.combine(day, dt.time.min)
    for key, events in timelines.items():
        for e in events:
            if e.kind == "touch" and e.data.get("result") == "DOCS_PROMISED" \
                    and cut - dt.timedelta(days=1) <= e.at < cut:
                said = str(e.data.get("merchant_said") or "")
                firm = bool(revival.FIRM.search(said)) and not revival.SOFT.search(said)
                rows.append([d, "PROMISE", mv._name(events, key), "" if key.startswith("name:") else key,
                             "FIRM" if firm else "SOFT", said[:160], "", "",
                             (day + dt.timedelta(days=PROMISE_DAYS)).isoformat(), "", "", "", "",
                             f"promised {e.at.date().isoformat()} to {e.data.get('voice') or '?'}"])
                break
    if money and money.get("pipeline"):
        p = money["pipeline"]
        rng = p.get("range_30d") or {}
        rows.append([d, "FORECAST", "", "", "PIPELINE_30D", p.get("line", "")[:200], p.get("expected_funded_30d"), "",
                     (day + dt.timedelta(days=FORECAST_DAYS)).isoformat(), "", "", "", "",
                     f"p10 {rng.get('p10')} p90 {rng.get('p90')}"])
    return rows


# ---------------------------------------------------------------- grading

def _find(timelines, lead_id: str, lead: str):
    if lead_id and lead_id in timelines:
        return timelines[lead_id]
    n = lt._norm_name(lead)
    for k, ev in timelines.items():
        if lt._norm_name(mv._name(ev, k)) == n:
            return ev
    return None


def _followed(events, lever: str, start: dt.datetime) -> bool:
    end = start + dt.timedelta(hours=FOLLOW_HOURS)
    win = [e for e in events if e.kind == "touch" and start <= e.at < end]
    before_voices = {str(e.data.get("voice") or "").split(" ")[0].lower()
                     for e in events if e.kind == "touch" and e.at < start}
    if lever == "TEXT":
        return any("TEXT" in levers.levers_for(e.data) for e in win)
    if lever == "2ND_PHONE":
        return any("2ND_PHONE" in levers.levers_for(e.data)
                   or str(e.data.get("voice") or "").split(" ")[0].lower() not in before_voices for e in win)
    if lever == "SEND_TIME":
        return any(e.data.get("result") == "DOCS_PROMISED"
                   or revival.FIRM.search(str(e.data.get("merchant_said") or "")) for e in win)
    if lever == "BURST":
        return len(win) >= 3
    return bool(win)


def _outcome(events, start: dt.datetime, due: dt.date) -> str:
    end = dt.datetime.combine(due + dt.timedelta(days=1), dt.time.min)
    if any(start.date() <= a <= due for a in docs_model._arrivals(events)):
        return "DOCS"
    if any(e.kind == "touch" and start <= e.at < end and e.data.get("result") in lt.CONVERSATION for e in events):
        return "TALKED"
    return "NONE"


def grade(ledger_rows: list[list], timelines, day: dt.date, first_row: int = 2) -> list[dict]:
    """Updates for due, ungraded rows: [{"range": "'Brain Ledger'!J{n}:M{n}", "values": [[...]]}]."""
    funded = None
    out = []
    for i, r in enumerate(ledger_rows):
        r = list(r) + [""] * (14 - len(r))
        if not r[0] or r[0] == "Date" or r[12]:
            continue
        try:
            logged, due = dt.date.fromisoformat(r[0]), dt.date.fromisoformat(r[8])
        except ValueError:
            continue
        if due >= day:
            continue
        kind, start = r[1], dt.datetime.combine(logged, dt.time.min)
        vals = None
        if kind == "FORECAST":
            if funded is None:
                funded = [(f["on"], f["amount"] or 0) for ev in timelines.values() for f in mv._funded(ev)]
            actual = sum(a for on, a in funded if logged < on <= due)
            exp = float(r[6] or 0)
            vals = ["", "ABOVE" if actual > exp else "BELOW", round(actual), day.isoformat()]
        else:
            ev = _find(timelines, r[3], r[2])
            if ev is None:
                vals = ["", "NOT FOUND", "", day.isoformat()]
            elif kind == "PROMISE":
                kept = any(logged - dt.timedelta(days=1) <= a <= due for a in docs_model._arrivals(ev))
                vals = ["", "KEPT" if kept else "BROKEN", "", day.isoformat()]
            else:
                fol = _followed(ev, r[7], start)
                vals = ["Y" if fol else "N", _outcome(ev, start, due), "", day.isoformat()]
        n = first_row + i
        out.append({"range": f"'Brain Ledger'!J{n}:M{n}", "values": [vals]})
    return out


def scorecard(ledger_rows: list[list]) -> dict:
    """Graded rows -> follow rate and docs rate followed vs ignored, per item;
    promise kept rate FIRM vs SOFT; forecast bias."""
    nud, prom, fc = {}, {}, []
    for r in ledger_rows:
        r = list(r) + [""] * (14 - len(r))
        if not r[12] or r[0] == "Date":
            continue
        if r[1] == "NUDGE":
            s = nud.setdefault(f"{r[4]}/{r[7]}", {"n": 0, "followed": 0, "docs_f": 0, "docs_i": 0, "ign": 0})
            s["n"] += 1
            if r[9] == "Y":
                s["followed"] += 1
                s["docs_f"] += r[10] == "DOCS"
            else:
                s["ign"] += 1
                s["docs_i"] += r[10] == "DOCS"
        elif r[1] == "PROMISE":
            s = prom.setdefault(r[4], {"n": 0, "kept": 0})
            s["n"] += 1
            s["kept"] += r[10] == "KEPT"
        elif r[1] == "FORECAST" and r[11] != "":
            try:
                fc.append((float(r[6]), float(r[11])))
            except ValueError:
                pass
    lines = []
    for k, s in sorted(nud.items()):
        f = s["followed"]
        lines.append(f"{k}: {s['n']} graded, followed {f}/{s['n']} | docs when followed "
                     f"{s['docs_f']}/{f} vs ignored {s['docs_i']}/{s['ign']}")
    for k, s in sorted(prom.items()):
        lines.append(f"PROMISE {k}: kept {s['kept']}/{s['n']}")
    if fc:
        ratio = sum(a for _, a in fc) / max(1, sum(e for e, _ in fc))
        lines.append(f"FORECAST: {len(fc)} graded, actual/forecast = {ratio:.2f}")
    return {"nudges": nud, "promises": prom, "forecasts": fc, "lines": lines}
