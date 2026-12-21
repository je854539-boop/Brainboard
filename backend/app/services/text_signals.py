"""Brain phase 4: what the merchant SAYS, as signal.

Two Touch Log columns carry words: K "Merchant Said" (his words, left as
said) and N "Evidence" (the note line). This module tags each touch with
a small set of plain-English categories (regex lexicon, no API key), so
the models and the floor can ask "after a merchant says X, how often do
docs follow?"

Categories (a touch can carry several):

  SPECIFIC_TIME   "in an hour", "30 minutes", "by 3", "tonight", "this afternoon"
  TOMORROW        "tomorrow", "first thing", "in the morning"
  VAGUE_LATER     "next week", "in a month", "after the new year", "reach out later", "not rn"
  SEND_ACTION     "will send", "sending", "send them over", "get them over", "uploading"
  DOCS_WORDS      statements, bank statements, app, application, "docs"
  SEND_INFO       "send me an email", "email me the info", "text me the details"
  NEED_STATED     a dollar amount / "need", "looking for", "put to work", "expand", "buy"
  RATE_TALK       rate, factor, "better than", cheaper, "how much will it cost", payback
  ALREADY_HAS     "got funded", "already have", "took an offer", "renewed", "my lender/guy"
  NOT_INTERESTED  "not interested", "don't need", "no need", "never borrowed", "we're good"
  HOSTILE         "delete my number", "stop calling", "remove me", hung up / banged it
  TRUST           "who is this", "how did you get my number", scam, "what company"
  THIRD_PARTY     accountant, bookkeeper, CPA, partner, wife/husband, "my son"
  SLOW_BUSINESS   slow, dead season, "business is down", winter
  BUSY            busy, driving, "on a job", "in a meeting", "call me back"

`touch_tags(t)` -> set of categories; `text_state(touches)` -> point-in-
time counts the timeline adds to lead_state; `word_report(...)` -> docs
within N days after a conversation carrying each category.

Never used to judge the merchant in notes; it only ranks and explains.
"""
from __future__ import annotations

import datetime as dt
import re
from collections import defaultdict

CATEGORIES: dict[str, re.Pattern] = {
    "SPECIFIC_TIME": re.compile(
        r"\bin (?:an?|1|one|half an?|\d{1,2}) ?(?:hour|hr|min|minute)s?\b|\b\d{1,2} ?min(?:ute)?s?\b|"
        r"\bby (?:\d{1,2}(?::\d\d)?\s*(?:am|pm)?|noon|eod|end of (?:the )?day)\b|\btonight\b|\bthis (?:afternoon|evening)\b|"
        r"\blater today\b|\btoday\b", re.I),
    "TOMORROW": re.compile(r"\btomorrow\b|\btmrw\b|\bfirst thing\b|\bin the morning\b", re.I),
    "VAGUE_LATER": re.compile(
        r"\bnext (?:week|month|year)\b|\bin a (?:week|month|couple)\b|\bafter (?:the )?(?:new year|holidays?|christmas|1st)\b|"
        r"\breach out\b|\bcall (?:me )?(?:back )?later\b|\bnot (?:rn|right now|now|at the moment|yet)\b|\bmaybe\b|"
        r"\bin (?:january|february|march|april|the spring|the new year)\b|\bfew (?:weeks|months)\b|\bdown the road\b", re.I),
    "SEND_ACTION": re.compile(
        r"\b(?:will|gonna|going to|i'?ll|ill) (?:send|email|upload|get (?:them|it|those|the (?:docs|statements|app|paperwork)))\b|\bsending\b|\bsend (?:them|it) over\b|"
        r"\bget (?:them|it|those) (?:over|to you)\b|\buploading\b|\bjust sent\b|\bsent (?:it|them)\b|\bon (?:its|it's) way\b", re.I),
    "DOCS_WORDS": re.compile(r"\bstatements?\b|\bpaperwork\b|\bbank st|\bapp\b|\bapplication\b|\bdocs?\b|\bdocuments?\b|\bvoided check\b", re.I),
    "SEND_INFO": re.compile(r"\bsend (?:me )?(?:an? )?(?:email|e-mail|info|information|details)\b|\bemail me\b|\btext me\b", re.I),
    "NEED_STATED": re.compile(
        r"\$?\d{2,3}(?:,\d{3})?\s?[kK]\b|\$\d{2,3},\d{3}\b|\b\d(?:\.\d)?\s?(?:mil|million|m)\b|\bneed(?:s|ed)?\b|"
        r"\blooking for\b|\bput (?:it )?to work\b|\bexpand|\bbuy(?:ing)?\b|\bpayroll\b|\binventory\b|\bequipment\b|\btruck\b", re.I),
    "RATE_TALK": re.compile(r"\brate\b|\bfactor\b|\bbetter than\b|\bcheaper\b|\bcost\b|\bpayback\b|\binterest\b|\bfee\b|\bterms\b", re.I),
    "ALREADY_HAS": re.compile(
        r"\b(?:got|just|already) (?:got )?funded\b|\balready (?:have|has|got|took)\b|\btook (?:an? )?(?:offer|deal|advance|loan)\b|"
        r"\brenew(?:ed|al)\b|\bmy (?:guy|lender|broker|bank)\b|\bgoing with\b|\bwent with\b|\bfunded (?:yesterday|last week)\b", re.I),
    "NOT_INTERESTED": re.compile(
        r"\bnot interested\b|\bno interest\b|\b(?:don'?t|dont|do not) need\b|\bno need\b|\bnever borrow|\bwe'?re good\b|"
        r"\bi'?m good\b|\bim good\b|\bno thanks?\b|\bpass\b|\bcan'?t (?:really )?use\b|\bcant (?:really )?use\b|"
        r"\bdoesn'?t need\b", re.I),
    "HOSTILE": re.compile(
        r"\bdelete (?:my )?number\b|\bstop calling\b|\bremove me\b|\bdo not call\b|\bhung up\b|\bbang(?:ed|s)? it\b|"
        r"\bf+u+c+k|\bscrew\b|\bleave me alone\b", re.I),
    "TRUST": re.compile(
        r"\bwho (?:is this|are you|is calling)\b|\bhow did you get (?:my|this) (?:number|info)\b|\bscam\b|\bwhat company\b|"
        r"\bwhere are you (?:located|calling from)\b|\bis this legit\b", re.I),
    "THIRD_PARTY": re.compile(
        r"\baccountant\b|\bbookkeeper\b|\bcpa\b|\bpartner\b|\b(?:my )?(?:wife|husband|son|daughter|brother|dad)\b|\bbusiness manager\b", re.I),
    "SLOW_BUSINESS": re.compile(r"\bslow\b|\bdead season\b|\bbusiness (?:is )?(?:down|bad)\b|\bwinter\b|\boff season\b|\bno work\b", re.I),
    "BUSY": re.compile(r"\bbusy\b|\bdriving\b|\bon a job\b|\bin a meeting\b|\bcall (?:me )?back\b|\bwith a customer\b|\bcan'?t talk\b", re.I),
}
TAGS = tuple(CATEGORIES)
# tags that only mean something when the MERCHANT said them; evidence lines
# are written by reps and say "statements"/"app" for every request
MERCHANT_ONLY = {"DOCS_WORDS", "NEED_STATED", "RATE_TALK", "SEND_ACTION", "SPECIFIC_TIME", "TOMORROW", "VAGUE_LATER"}
CONVERSATION = {"CONTACT", "DOCS_PROMISED", "DOCS_IN", "HANGUP"}


def touch_tags(t: dict) -> set[str]:
    """Categories for one touch. Merchant words (column K) count for every
    category; the rep's evidence line (N) only for the ones a rep writes
    about the merchant (hostile, trust, already has, not interested,
    third party, slow, busy, send info)."""
    said = t.get("merchant_said") or ""
    note = t.get("evidence") or ""
    tags = {name for name, rx in CATEGORIES.items() if said and rx.search(said)}
    if note:
        tags |= {name for name, rx in CATEGORIES.items() if name not in MERCHANT_ONLY and rx.search(note)}
    if t.get("result") == "HANGUP" and re.search(r"bang|hung up", note, re.I):
        tags.add("HOSTILE")
    return tags


def text_state(touches: list[dict], ref: dt.datetime | None) -> dict:
    """Point-in-time text summary over touches already known (caller cuts)."""
    convo = [t for t in touches if t.get("result") in CONVERSATION]
    tagged = [(t, touch_tags(t)) for t in convo]
    out = {"said_lines": sum(1 for t in convo if t.get("merchant_said")), "tags_ever": {}, "tags_last": [], "tags_14d": {}}
    ever: dict[str, int] = defaultdict(int)
    recent: dict[str, int] = defaultdict(int)
    for t, tags in tagged:
        for tag in tags:
            ever[tag] += 1
            on = t.get("occurred_on")
            if ref and on and (ref.date() - on).days < 14:
                recent[tag] += 1
    out["tags_ever"] = dict(ever)
    out["tags_14d"] = dict(recent)
    if tagged:
        out["tags_last"] = sorted(tagged[-1][1])
    return out


def word_report(touches: list[dict], arrivals: dict[str, list[dt.date]], window_days: int = 7,
                key_fn=None, min_read: int = 20) -> dict:
    """For conversations carrying each category: how often docs landed
    within `window_days` after (leads that already sent docs before the
    call are left out). Also the floor-wide rate for comparison."""
    key_fn = key_fn or (lambda t: t.get("calendar_event_id") or "name:" + (t.get("lead_name") or "").lower())
    stats: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    base = [0, 0]
    seen: set[tuple] = set()
    for t in touches:
        if t.get("result") not in CONVERSATION or not t.get("occurred_on"):
            continue
        k = key_fn(t)
        on = t["occurred_on"]
        arr = arrivals.get(k, [])
        if any(a < on for a in arr):
            continue
        dedupe = (k, on)
        if dedupe in seen:
            continue
        seen.add(dedupe)
        hit = any(0 <= (a - on).days <= window_days for a in arr)
        base[0] += 1
        base[1] += hit
        for tag in touch_tags(t):
            stats[tag][0] += 1
            stats[tag][1] += hit
    rate = base[1] / base[0] if base[0] else None
    rows = []
    for tag, (n, k) in stats.items():
        rows.append({"tag": tag, "conversations": n, "docs": k, "docs_rate": round(k / n, 3) if n else None,
                     "lift": round((k / n) / rate, 2) if n and rate else None, "read": "ok" if n >= min_read else "thin"})
    rows.sort(key=lambda r: (r["read"] != "ok", -(r["lift"] or 0)))
    return {"window_days": window_days, "conversations": base[0], "docs": base[1],
            "base_rate": round(rate, 3) if rate is not None else None, "tags": rows}


# ---------------------------------------------------------------------------
# Promise check: how solid was what he just said?
# ---------------------------------------------------------------------------

FIRM_TAGS = {"SPECIFIC_TIME", "SEND_ACTION", "DOCS_WORDS"}
SOFT_TAGS = {"TOMORROW", "VAGUE_LATER"}
COLD_TAGS = {"HOSTILE", "NOT_INTERESTED"}


def promise_read(tags: set[str]) -> str | None:
    """FIRM: a specific time / an action / docs in his own words, with no
    hedge. SOFT: only "tomorrow" or a vague later (on this floor through 12/18,
    0 of ~95 such conversations were followed by docs within 7 days).
    COLD: hostile / not interested. None: nothing to read."""
    if tags & COLD_TAGS and not tags & {"SEND_ACTION", "DOCS_WORDS"}:
        return "COLD"
    if tags & FIRM_TAGS and not (tags & SOFT_TAGS and "SPECIFIC_TIME" not in tags):
        return "FIRM"
    if tags & SOFT_TAGS:
        return "SOFT"
    return None


def promise_checks(touches: list[dict], arrivals: dict[str, list[dt.date]], since: dt.date,
                   key_fn=None, window_days: int = 7) -> dict:
    """Every conversation since `since` with a promise read, newest first,
    plus how each read has historically turned out (docs within
    `window_days`, counted only on conversations old enough to know)."""
    key_fn = key_fn or (lambda t: t.get("calendar_event_id") or "name:" + (t.get("lead_name") or "").lower())
    history: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    recent = []
    latest = max((t["occurred_on"] for t in touches if t.get("occurred_on")), default=since)
    for t in touches:
        if t.get("result") not in ("CONTACT", "DOCS_PROMISED") or not t.get("occurred_on"):
            continue
        read = promise_read(touch_tags(t))
        if not read:
            continue
        k = key_fn(t)
        on = t["occurred_on"]
        arr = arrivals.get(k, [])
        if any(a < on for a in arr if (on - a).days <= 14):
            continue  # file already in
        landed = next((a for a in arr if 0 <= (a - on).days <= window_days), None)
        if (latest - on).days >= window_days:
            history[read][0] += 1
            history[read][1] += landed is not None
        if on >= since:
            recent.append({"date": on.isoformat(), "time": t.get("occurred_time"), "lead": t.get("lead_name"),
                           "calendar_event_id": t.get("calendar_event_id"), "voice": t.get("voice"),
                           "result": t.get("result"), "read": read, "merchant_said": t.get("merchant_said"),
                           "promise_due": t.get("promise_due"),
                           "docs_landed": landed.isoformat() if landed else None})
    recent.sort(key=lambda r: (r["date"], r["time"] or ""), reverse=True)
    return {
        "since": since.isoformat(),
        "history": {r: {"conversations": n, "docs_within_7d": k, "rate": round(k / n, 3) if n else None}
                    for r, (n, k) in history.items()},
        "recent": recent,
    }
