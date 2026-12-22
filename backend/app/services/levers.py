"""Lever tags: what the floor DID on a touch, so the brain can learn which
actions move docs (not just which leads sent).

One Touch Log row -> a list of tags, read from the row's own columns (handoff
chain, line, channel) and its words (Evidence N + Merchant Said K). Written to
Touch Log column S ("Levers", comma-separated) by the sweeps; when S is blank
the brain derives the same tags from the text, so old rows count too.

Tags (12/22 control-group run, 963 conversations, base 10.7% docs in 3 days):
  APP_PHONE   app taken / offered over the phone ("I'll do the app for you")
  TEXT        the conversation ran on text / WhatsApp
  2ND_PHONE   another rep's cell was used (Max cell, Tony cell ...)
  HANDOFF     opener passed to a closer / "underwriter" / manager
  DATED_NEED  merchant named a need with a date or use (ASAP, by Friday, equipment)
  COMPETING   another offer / broker / "working with people"
  CALLBACK    merchant called or texted us back
  MONEY_TALK  merchant talked balances, halfway, paid off, renewal, just funded
  BUYOUT      "investors who buy out OnDeck / PayPal paper" style line
  READ_BACK   "last we left off you said ..." read-back
  SMALL_ASK   asked for one month / just the app / one item, not the full package
  MTD_ASK     asked for month-to-date
  OBJECTION   "I'm good", "not interested", "scam", hung up
Pure functions; nothing here contacts anyone.
"""

from __future__ import annotations

import re

LEVERS = ["APP_PHONE", "TEXT", "2ND_PHONE", "HANDOFF", "DATED_NEED", "COMPETING", "CALLBACK",
          "MONEY_TALK", "BUYOUT", "READ_BACK", "SMALL_ASK", "MTD_ASK", "OBJECTION"]

_RX = {
    "APP_PHONE": r"app(lication)? (over|on) the (phone|line|call)|took the app|do the app for you|"
                 r"app over phone|fill(ed)? (out )?the app (with|for) (him|her)",
    "HANDOFF": r"pass(ed)? (it |him |her |the phone |the lead )?(to|over)|ran (over|it) to|grabbed (the|it)|"
               r"snatch(ed)? the phone|took over|headset",
    "DATED_NEED": r"\basap\b|need(s|ed)? (it|money|the money|\$|capital|funds|cash)? ?(by|before|this week|today|now)\b|"
                  r"before (the )?(end of|new year|jan)|for (equipment|material|payroll|inventory|a truck|trucks|"
                  r"a machine|machine|a van|lots?)\b",
    "COMPETING": r"other (broker|offer|lender|funder)s?|working with (people|someone|another)|secured elsewhere|"
                 r"got an offer|has offers|have offers|shopping|bottom dollar|competing (offer|contract)",
    "CALLBACK": r"(called|call|texted|text) (me |us |\w+ )?back|called (my|his|seb|tony|max|james|ari|alfred|dan|nick)\w* "
                r"(cell|phone|line)|(he|she|merchant|guy) called|inbound|out of the blue",
    "MONEY_TALK": r"just (got )?funded|took .{0,20}(last week|friday|monday|yesterday)|paid (it )?off|\bpif\b|payoff|"
                  r"add.?on|renew|half ?way|\b50%|balance (is )?(low|down)|payments? left",
    "BUYOUT": r"buy(ing|s)? out|buyout|poach|undercut",
    "READ_BACK": r"last we (left off|spoke)|last time (we|you)|you (said|told me) (to|you)",
    "SMALL_ASK": r"(just|only) (send|need) (me )?(the|one|1) |one month|1 month|just the (app|statement)|"
                 r"send (me )?the \w+ statement",
    "MTD_ASK": r"\bmtd\b|month to date|month-to-date",
    "OBJECTION": r"scam|hate mca|not interested|(i'?m|he'?s|she'?s|we'?re) good( right now)?\b|no need|"
                 r"don'?t need|banged|hung up",
}
_CELL = re.compile(r"\b(max|tony|ari|ariel|james|alfred|seb|sebastian|dan|nick|mike|shaun|roman|vinny|jimmy)'?s? cell\b",
                   re.I)


def tag_touch(t: dict) -> list[str]:
    """Lever tags for one parsed Touch Log row (floor_ledger.parse_touch_row)."""
    text = " ".join(str(t.get(k) or "") for k in ("evidence", "merchant_said")).lower()
    chain = t.get("handoff_chain") or ""
    channel = (t.get("channel") or "").lower()
    line = (t.get("line") or "").lower()
    out = set()
    for tag, rx in _RX.items():
        if re.search(rx, text):
            out.add(tag)
    if re.search(r"[>→]", chain):
        out.add("HANDOFF")
    if channel in ("text", "whatsapp", "sms") or re.search(r"whats ?app", text):
        out.add("TEXT")
    voice = (t.get("voice") or "").split()[0].lower() if t.get("voice") else ""
    m = _CELL.search(line) or _CELL.search(text)
    if m and (not voice or not m.group(1).lower().startswith(voice[:3])):
        out.add("2ND_PHONE")
    return [x for x in LEVERS if x in out]


def parse_levers(cell: str | None) -> list[str]:
    """Touch Log column S -> tags (unknown words dropped)."""
    words = re.split(r"[,\s|]+", (cell or "").upper())
    return [w for w in LEVERS if w in words]


def levers_for(t: dict) -> list[str]:
    """Column S when the sweep filled it, else derived from the row's text."""
    return parse_levers(t.get("levers")) or tag_touch(t)
