"""Revival list: open leads that talked to us, showed signal, never sent
docs, and were under-worked. The cheapest docs on the floor.

From the 12/22 stalled-lead simulation (331 leads with conversations, no
docs; 21 senders measured before their docs):
  - senders used firm words 48% vs 25%, promised 52% vs 26%, and NEVER
    spoke soft-only (0% vs 21%)
  - senders' longest gap was 1 day vs 8; 2.5 touches in the first 48h vs 1.9
  - 147 of 331 stalled had merchant signal but were under-worked (never
    texted 139, no second phone 130, no 48h burst 89, one voice 76)

Signal      = a why-now (dated need / buyout / competing / money talk),
              firm words, a callback, or a docs promise
Under-worked = one voice, never texted, or no 48h burst after the first talk
Out         = red (dead), closed, already sent docs, or the merchant said no

Each lead gets one next-step nudge built from the sender pattern. Humans do
every touch; the brain only says where to look and what was missing.
"""
from __future__ import annotations

import datetime as dt
import re

from app.services import docs_model
from app.services import lead_timeline as lt
from app.services import lever_tests
from app.services import levers
from app.services import money_view as mv

FIRM = re.compile(r"\b(in an hour|by \d|today|tonight|right now|will send|sending|i'?ll (?:get|send)|"
                  r"send(?:ing)? (?:it|them|over)|statements|app\b|application|paperwork)", re.I)
SOFT = re.compile(r"\b(tomorrow|next week|after the|not rn|not right now|call me in|later|monday|tuesday|"
                  r"wednesday|thursday|friday|january|february|march|april|after new year)", re.I)
COLD = re.compile(r"\b(not interested|no need|don'?t need|can'?t use|stop calling|remove me|no thanks|"
                  r"good for now|all set)", re.I)
WHY = {"DATED_NEED", "BUYOUT", "COMPETING", "MONEY_TALK"}
MAX_IDLE_DAYS = 75


def read_path(seen: list[lt.Event]) -> dict | None:
    touches = [e for e in seen if e.kind == "touch"]
    convos = [e for e in touches if e.data.get("result") in lt.CONVERSATION]
    if not convos:
        return None
    voices = {(str(e.data.get("voice") or "").split() or [""])[0].lower() for e in touches} - {"", "unknown", "?"}
    lv = [set(levers.levers_for(e.data)) for e in touches]
    said = " ".join(str(e.data.get("merchant_said") or "") for e in convos)
    last_said = str(convos[-1].data.get("merchant_said") or "")
    days = sorted({e.at.date() for e in touches})
    gaps = [(b - a).days for a, b in zip(days, days[1:])]
    first = convos[0].at.date()
    return {
        "convos": len(convos), "touches": len(touches), "voices": len(voices),
        "voice_names": sorted(voices),
        "texts": sum("TEXT" in x for x in lv), "second_phone": sum("2ND_PHONE" in x for x in lv),
        "callbacks": sum("CALLBACK" in x for x in lv), "why": any(WHY & x for x in lv),
        "objections": sum("OBJECTION" in x for x in lv),
        "promise": any(e.data.get("result") == "DOCS_PROMISED" for e in touches),
        "firm": bool(FIRM.search(said)), "soft_last": bool(SOFT.search(last_said)) and not FIRM.search(last_said),
        "cold": bool(COLD.search(last_said)),
        "burst48": sum(1 for e in touches if first <= e.at.date() <= first + dt.timedelta(days=2)),
        "max_gap": max(gaps) if gaps else 0,
        "last_touch": touches[-1].at.date(), "last_said": last_said[:160],
    }


def nudge(p: dict, day: dt.date, no_text: bool = False, no_second_voice: bool = False) -> str:
    """One next step, from what senders had at this point and this lead lacks.
    no_text / no_second_voice: the lead is in that explore test's CONTROL arm,
    so the nudge must not hand it the lever (or the test stops proving cause)."""
    idle = (day - p["last_touch"]).days
    if no_text:
        p = {**p, "texts": 1, "callbacks": min(p["callbacks"], 2)}
    if no_second_voice:
        p = {**p, "voices": 2, "second_phone": 1}
    if p["callbacks"] >= 3 and p["texts"] == 0:
        return f"{p['callbacks']} callbacks and never texted: he wants to talk. Get a set send time on the next call, then text the ask"
    if p["soft_last"]:
        return "last words were soft ('tomorrow' / later): soft-only never sent here. Get a specific send time (today / tonight) and confirm the email live"
    if p["texts"] == 0:
        return "never texted: text one specific ask today (app + statements tonight)"
    if p["voices"] <= 1:
        return f"only {p['voice_names'][0] if p['voice_names'] else 'one rep'} on it: second voice on another rep's cell"
    if p["second_phone"] == 0:
        return "no second phone yet: call from another rep's cell"
    if idle >= 4:
        return f"{idle} days quiet: senders were worked with 1-day gaps. A touch today, then daily for 3 days"
    return "short burst: 3 touches across the next 48h"


def _control_arms(seen, key, day) -> dict:
    out = {"no_text": False, "no_second_voice": False}
    for t in lever_tests.TESTS:
        if t.eligible(seen, day) and lever_tests.arm(t.code, key) == "CONTROL":
            if t.code == "ASK_TEXT":
                out["no_text"] = True
            if t.code == "2ND_VOICE":
                out["no_second_voice"] = True
    return out


def revival_list(timelines, day: dt.date, limit: int = 25) -> dict:
    cut = dt.datetime.combine(day, dt.time.min)
    rows, seen_names = [], set()
    counts = {"stalled_with_talk": 0, "signal": 0, "signal_underworked": 0}
    for key, events in timelines.items():
        seen = lt.snapshot(events, cut)
        if not seen or docs_model._arrivals(seen):
            continue
        if any(e.kind == "milestone" and e.data.get("stage") in lt.CLOSED_STAGES | mv.BAD_AFTER for e in seen):
            continue
        colors = [e for e in seen if e.kind == "color"]
        if colors and "red" in (colors[-1].data.get("new_color") or "").lower():
            continue                                   # red is dead
        p = read_path(seen)
        if not p:
            continue
        counts["stalled_with_talk"] += 1
        signal = p["why"] or p["firm"] or p["callbacks"] > 0 or p["promise"]
        under = p["voices"] <= 1 or p["texts"] == 0 or p["burst48"] < 2
        if not signal:
            continue
        counts["signal"] += 1
        if not under or p["cold"] or p["objections"] >= 2:
            continue
        idle = (day - p["last_touch"]).days
        if idle > MAX_IDLE_DAYS:
            continue
        counts["signal_underworked"] += 1
        name = mv._name(events, key)
        n = lt._norm_name(name)
        if n in seen_names:
            continue
        seen_names.add(n)
        strength = 2 * p["firm"] + 2 * p["why"] + 1.5 * min(p["callbacks"], 2) + p["promise"]
        missing = [x for x, c in (("one voice", p["voices"] <= 1), ("never texted", p["texts"] == 0),
                                  ("no 48h burst", p["burst48"] < 2), ("no second phone", p["second_phone"] == 0)) if c]
        sig = [x for x, c in (("why-now", p["why"]), ("firm words", p["firm"]),
                              (f"{p['callbacks']} callbacks", p["callbacks"]), ("promise", p["promise"])) if c]
        rows.append({"lead": name, "calendar_event_id": "" if key.startswith("name:") else key,
                     "last_touch": p["last_touch"].isoformat(), "days_idle": idle,
                     "signal": sig, "missing": missing, "voices": p["voice_names"],
                     "score": round(strength / (1 + idle / 60), 2),
                     "nudge": nudge(p, day, **_control_arms(seen, key, day)),
                     "last_said": p["last_said"]})
    rows.sort(key=lambda r: -r["score"])
    return {"day": day.isoformat(), **counts, "listed": len(rows), "revivals": rows[:limit],
            "line": (f"REVIVAL {day.isoformat()}: {counts['stalled_with_talk']} open leads talked and never sent | "
                     f"{counts['signal']} showed signal | {counts['signal_underworked']} signal + under-worked "
                     f"(not cold, touched in {MAX_IDLE_DAYS}d) | top {min(limit, len(rows))} below")}
