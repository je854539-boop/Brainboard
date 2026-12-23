# Seb Playbook

Seb asked for this. The goal is to put Seb's craft in every rep's ear without
taking a human off the phone. It has three parts:

1. **Playbook** (this doc + `backend/scripts/seb_playbook.py`): what Seb does,
   graded against what happened next.
2. **Whisper** (next): before a dial or after a call, "what Seb would do next".
   A rep says every word.
3. **Sparring** (after that): an AI plays the merchant so reps can practice,
   scored against the playbook.

Guardrails:
- **No AI on a merchant's line** (rule 1).
- **Work patterns only.** Nothing about anyone's personal life goes in here,
  and no personal pitch lines (rule 6).
- Transcripts stay in-house. Local transcription has to replace Deepgram before
  more audio is studied.

## Run it

```
python scripts/seb_playbook.py --touch tl.json --deal dh.json                       # docs/app within 3 days
python scripts/seb_playbook.py --touch tl.json --deal dh.json --window 14
python scripts/seb_playbook.py --touch tl.json --deal dh.json --goal funded --window 30
```

The script cuts each logged conversation (CONTACT / DOCS_PROMISED) by role, line,
time of day, angle, lever, and whether a docs promise was touched again within
24h. It shows Seb and the rest of the floor side by side, with 90% intervals in
`--json`.

## First read (Touch Log through 12/21, 558 Seb conversations, 414 floor)

| | Seb | Floor |
|---|---|---|
| Docs/app within 3 days | 8% | 16% |
| Docs/app within 14 days | 11% | 19% |
| Funded within 30 days | 2% | 3% |
| Docs promise, touched again within 24h → docs in 3 days | **31%** (n=39) | 42% (n=48) |
| Docs promise, not touched within 24h → docs in 3 days | **0%** (n=44) | 10% (n=38) |
| Cell line → docs in 3 days | 16% | 30% |
| 11 AM-1 PM conversations → docs in 3 days | 3% (n=36) | 19% |
| Conversations with an objection logged → docs | 0% (n=17) | 11% (n=9) |

Read it honestly:
- **Seb's edge is volume and presence, not per-call conversion.** He's the
  voice in 558 logged conversations, more than every other rep combined. He's
  in about 10 of the ~21 funded chains.
- His per-conversation rate is lower than the floor's. Part of that is logging:
  Seb's notes record every chase call, while other reps mostly get logged when
  something happens, which flatters their rate. Part of it is real.
- **The biggest fix is one rule.** Half of Seb's docs promises (44 of 83) got
  no second touch within 24h, and none of those turned into docs. Touched, 31%
  did. This holds for the whole floor.
- Late morning is his weak window (3%). 1-3 PM is his best (19%).
- The playbook copies his volume and persistence and fixes the leaks. It doesn't
  clone the leaks.

## What the data can't see: the Seb sessions

Seb says his head holds things no commercial program can capture. The data
agrees: it only sees what got written down. Capture the rest in his own words,
in short work sessions, recorded and transcribed in-house. Seb reviews every
line before it goes in. Questions:

1. In the first 20 seconds, what tells you this merchant will send docs?
2. What do you say when he says "I'm good", "email me", or "what's the rate"?
   Walk through a real one.
3. When do you push, when do you go quiet, and when do you hand off (to whom,
   and why)?
4. How do you read a position stack on the phone? What makes you think buyout
   vs. stack?
5. What's your read-back? How do you make him hear his own words back?
6. When do you walk away from a lead? What's the tell that he's a placater?
7. After "I'll send it at 2", what do you do between now and 2?
8. Which lead do you call first in the morning, and why that one?
9. What do you do on a second-voice call that the first voice didn't?
10. What do new reps get wrong that you'd fix in one sentence?

Each answer becomes a rule in the form "when X, Seb does Y". The playbook grades
each rule against outcomes, the same way the brain grades its picks. Rules that
move files stay; rules that don't get rewritten with Seb.
