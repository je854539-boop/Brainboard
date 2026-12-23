"""Seb Playbook: what Seb does on the phone that moves files, graded against
what happened next (docs or an app within 3 days), Seb vs the rest of the floor.

  python scripts/seb_playbook.py --touch tl.json --deal dh.json [--voice Seb] [--json]

Work patterns only: angles, levers, persistence, timing, line, second-voice
and follow-up habits. It reads the Touch Log and Deal History exports; it never
reads or prints anything personal about a rep (CLAUDE.md rule 6) and contacts
no one. The output is a coaching table for humans -- it does not dial or pitch.
"""
from __future__ import annotations

import argparse
import collections
import datetime as dt
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.services import floor_ledger as fl  # noqa: E402
from app.services import lead_timeline as lt  # noqa: E402
from app.services import levers as lv  # noqa: E402

WINDOW = 3
TALK = ("CONTACT", "DOCS_PROMISED")
MIN_N = 8  # below this a cell is shown but not called a pattern


def _vals(path):
    data = json.load(open(path))
    vals = data.get("values", []) if isinstance(data, dict) else data
    if vals and str(vals[0][0]).strip().lower() == "date":
        vals = vals[1:]
    return vals


def _wilson(k, n, z=1.645):
    if not n:
        return None
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * ((p * (1 - p) / n + z * z / (4 * n * n)) ** 0.5) / d
    return [round(c - h, 3), round(c + h, 3)]


def _rate(hits):
    n = len(hits)
    k = sum(hits)
    return {"n": n, "docs": k, "rate": round(k / n, 3) if n else None, "ci90": _wilson(k, n)}


def _voice(t):
    return (t.get("voice") or "").strip().split()[0].lower() if t.get("voice") else ""


def _hour_bucket(t):
    tm = t.get("occurred_time")
    if not tm:
        return "no time"
    try:
        h = tm.hour if hasattr(tm, "hour") else int(str(tm).split(":")[0])
    except ValueError:
        return "no time"
    return "before 11" if h < 11 else "11-1" if h < 13 else "1-3" if h < 15 else "after 3"


def _line(t):
    s = (t.get("line") or "").lower()
    return "cell" if "cell" in s else "dialer" if "dialer" in s else "other"


def build(a) -> dict:
    me = a.voice.lower()
    alias = {me} | ({"sebastian", "sebas", "seabass", "cbass"} if me == "seb" else set())
    touches = fl.parse_rows(_vals(a.touch), fl.parse_touch_row)
    deal = fl.parse_rows(_vals(a.deal), fl.parse_milestone_row) if a.deal else []
    tl = lt.build_timelines({"touches": touches, "milestones": deal})

    talks = []        # (is_me, features, hit)
    persist = {"me": [], "floor": []}   # dial attempts before first conversation on a lead
    for events in tl.values():
        stages = lt.DOCS_STAGES if a.goal == "docs" else {"FUNDED"}
        docs = sorted({e.at.date() for e in events
                       if (a.goal == "docs" and e.kind == "touch" and e.data.get("result") == "DOCS_IN")
                       or (e.kind == "milestone" and e.data.get("stage") in stages)})
        tev = [e for e in events if e.kind == "touch"]
        attempts = collections.Counter()
        first_talk_done = False
        prior_talkers = set()
        for i, e in enumerate(tev):
            t = e.data
            v = _voice(t)
            is_me = v in alias
            res = t.get("result")
            if res in ("NA", "VM", "HANGUP") and not first_talk_done:
                attempts["me" if is_me else "floor"] += 1
            if res not in TALK:
                continue
            day = t.get("occurred_on")
            if not day or (docs and day > docs[-1]):
                prior_talkers.add(v)
                continue
            if not first_talk_done:
                first_talk_done = True
                persist["me" if is_me else "floor"].append(attempts["me" if is_me else "floor"])
            hit = any(0 <= (d - day).days <= a.window for d in docs)
            later = [x.data for x in tev[i + 1:] if x.data.get("occurred_on")
                     and 0 <= (x.data["occurred_on"] - day).days <= 1]
            feats = {
                "angle": t.get("angle") or "none",
                "levers": set(lv.levers_for(t)),
                "hour": _hour_bucket(t),
                "line": _line(t),
                "role": "second voice" if prior_talkers - {v} else "first voice",
                "promise": res == "DOCS_PROMISED",
                "followed_24h": bool(later),
            }
            talks.append((is_me, feats, hit))
            prior_talkers.add(v)

    def split(pred):
        me_h = [h for m, f, h in talks if m and pred(f)]
        fl_h = [h for m, f, h in talks if not m and pred(f)]
        return {"seb": _rate(me_h), "floor": _rate(fl_h)}

    out = {"voice": a.voice, "window_days": a.window, "goal": a.goal, "overall": split(lambda f: True)}
    out["role"] = {r: split(lambda f, r=r: f["role"] == r) for r in ("first voice", "second voice")}
    out["line"] = {r: split(lambda f, r=r: f["line"] == r) for r in ("cell", "dialer", "other")}
    out["hour"] = {r: split(lambda f, r=r: f["hour"] == r) for r in ("before 11", "11-1", "1-3", "after 3")}
    angles = sorted({f["angle"] for _, f, _ in talks})
    out["angle"] = {g: split(lambda f, g=g: f["angle"] == g) for g in angles}
    out["lever"] = {g: split(lambda f, g=g: g in f["levers"]) for g in lv.LEVERS}
    out["promise_followup"] = {
        "followed within 24h": split(lambda f: f["promise"] and f["followed_24h"]),
        "not followed": split(lambda f: f["promise"] and not f["followed_24h"]),
    }
    # how often each voice uses each lever (habit), not just what it yields
    use = {"seb": collections.Counter(), "floor": collections.Counter()}
    cnt = {"seb": 0, "floor": 0}
    for m, f, _ in talks:
        k = "seb" if m else "floor"
        cnt[k] += 1
        use[k].update(f["levers"])
    out["lever_habit"] = {g: {k: round(use[k][g] / cnt[k], 3) if cnt[k] else None for k in use}
                          for g in lv.LEVERS}
    out["persistence"] = {k: {"leads": len(v), "median_attempts_before_talk":
                              sorted(v)[len(v) // 2] if v else None} for k, v in persist.items()}
    return out


def _fmt(cell):
    r = cell["rate"]
    if r is None:
        return "   -     "
    flag = "" if cell["n"] >= MIN_N else "*"
    return f"{r*100:4.0f}% n={cell['n']}{flag}"


def render(p) -> str:
    goal = "docs or app" if p["goal"] == "docs" else "funded"
    L = [f"SEB PLAYBOOK  ({goal} within {p['window_days']} days of a conversation)",
         "* = fewer than 8 conversations: a hint, not a pattern", ""]

    def table(title, d):
        L.append(title)
        L.append(f"  {'':22} {'Seb':>14}  {'Floor':>14}")
        for k, v in d.items():
            if v["seb"]["n"] or v["floor"]["n"]:
                L.append(f"  {k[:22]:22} {_fmt(v['seb']):>14}  {_fmt(v['floor']):>14}")
        L.append("")

    table("OVERALL", {"all conversations": p["overall"]})
    table("ROLE", p["role"])
    table("LINE", p["line"])
    table("TIME OF DAY", p["hour"])
    table("ANGLE", p["angle"])
    table("LEVER (conversations with the lever)", p["lever"])
    table("DOCS PROMISED -> touched again within 24h?", p["promise_followup"])
    L.append("LEVER HABIT (share of conversations using it)")
    L.append(f"  {'':22} {'Seb':>8}  {'Floor':>8}")
    for g, v in p["lever_habit"].items():
        if v["seb"] or v["floor"]:
            L.append(f"  {g:22} {(v['seb'] or 0)*100:7.0f}%  {(v['floor'] or 0)*100:7.0f}%")
    L.append("")
    pr = p["persistence"]
    L.append(f"PERSISTENCE  median failed dials before the first conversation: "
             f"Seb {pr['me']['median_attempts_before_talk']} ({pr['me']['leads']} leads), "
             f"floor {pr['floor']['median_attempts_before_talk']} ({pr['floor']['leads']} leads)")
    return "\n".join(L)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--touch", required=True)
    ap.add_argument("--deal")
    ap.add_argument("--voice", default="Seb")
    ap.add_argument("--window", type=int, default=WINDOW, help="days after the conversation")
    ap.add_argument("--goal", choices=["docs", "funded"], default="docs")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    p = build(a)
    print(json.dumps(p, indent=1, default=list) if a.json else render(p))


if __name__ == "__main__":
    main()
