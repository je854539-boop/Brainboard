# Data dictionary

Spreadsheet "Master Log V2" (`1bdFvndcAIL7o56WD02i1VM4_o8_KT3WwaKyNWLyeuZc`) plus the
floor's Google Calendar and the lead folders in Drive. Parsers: `backend/app/services/floor_ledger.py`.
Timelines that join everything per lead: `backend/app/services/lead_timeline.py`.

## How a lead is identified
- **Calendar event ID** (e.g. `qsae1lk8d7f65ha8ls9r0ktb1s`) is the main key.
- **Lead UUID** (e.g. `5cff310a-3aa2-46fd-92f8-406ac6b673a9`) is on Drive folders
  (`<Lead> | <UUID>`) and in Deal History C. A UUID in an ID or folder cell ties a row
  to its lead.
- Otherwise rows join by normalized business name, then a loose name match (legal name
  in parentheses first, unambiguous matches only).

## Calendar colors (the stage)
Default (new) → Tangerine (owes docs) → Banana (drip: one call + one good-morning text a day)
→ Sage (docs in) → Flamingo (submitted) → Lavender (offer) → Grape (contract out)
→ Blueberry (signed) → Basil (funded: Funded Watch + 50% clock).
Off-ramps: Graphite (lost, revisit, date required), Tomato (dead, reason required).
Peacock is retired: flag it for a recolor. Source: `color_key.py`.

## Tabs
| Tab (sheetId) | Columns | Who writes | Notes |
|---|---|---|---|
| **Touch Log** (199224874) | A Date, B Time ET, C Lead, D Event ID, E Voice (who spoke), F Line (the read-back / opener used), G Alias Used, H Channel, I Result, J Handoff Chain, K Merchant Said, L Promise Due, M Color at Time, N Evidence, O Source, **P Promise Kept, Q Days to Docs (formulas, never write)**, R Angle, S Levers | Sync / sweeps (A-O, R, S) | One row per touch. Results: CONTACT, HANGUP, DOCS_PROMISED, DOCS_IN (pickups); NA, VM, AI_SCREENER, RANG_NO_PICKUP, BAD_NUMBER; TEXT_SENT, EMAIL_SENT. |
| **Color Log** (1001) | A Date Seen, B Lead, C Phone, D Old Color, E New Color, F Days on Old Color, G New Stage, H Reason (Red/Graphite), I Revisit Date, J Worked By, K Source | Sync | Every recolor. |
| **Deal History** (1002) | A Date, B Lead, C UUID / event ID, D Stage, E Worked By, F Lead Source, G Evidence, H Color | Sync / sweeps | Stages: LEAD_CREATED, DOCS_OWED, DRIP, APP_IN, DOCS_IN, SUBMITTED, OFFER, APPROVED, CONTRACT_SENT, SIGNED, FUNDED, DECLINED, LOST, PRIOR_FUNDING, DEAD, DEFAULT_AFTER_FUNDING, BANKRUPTCY. PRIOR_FUNDING and LOST close a lead. |
| **Lender Response** (1101) | A Date, B Lead, C Event ID, D Stage, E Lender, F Amount, G Factor, H Term, I Declined By (lender/merchant/us), J Decline Reason, K Hours to Respond, L Chain, M Note, N Source | Sync | What lenders did with submitted files. |
| **Said vs Real** (1867298107) | A Date Said, B Lead, C Event ID, D Claim Type, E Merchant Said, F Said To (voice), G Real (verified), H Verified Date, I Verified From, J Gap, K Verdict, L Source | Sync (A-F, L); sweep fills G-K | Claim types: NEED, TIMELINE, DOCS_PROMISE, FUNDED_AMOUNT, BALANCE, PAYMENT, PAID_IN, LENDER, REVENUE. Facts Jose supplies are logged with F = "Jose", L = "per Jose <date>". |
| **Statement Math** (1501959658) | A Lead, B Event ID or lead UUID, C Drive folder, D Bank + last 4, E Month yyyy-mm, F Deposits, G Real deposits (revenue ex-financing), H End balance, I Avg daily balance, J Low balance, K Low date, L NSFs, M Lender debits (lender, amount, frequency), N New fundings (lender, amount, date), O Flags / notes, P File / read date | Morning routine (append only) | One row per account per month. What the statements show, never underwriting words. |
| **Brain Picks** (2201) | A Pick Date … O; P-U graded later (Worked 1d, First Worked, Docs On, Docs 7d, Docs 14d, Resolved On); V Flags | Brain Picks routine | The day's list is fixed once written; never re-rolled. |
| **Brain Ledger** (2401) | A Date, B Type, C Lead, D ID, E Item, F Brain said, G Value, H Lever, I Due, J Followed, K Outcome, L Actual, M Graded on, N Notes | Brain Picks routine (append; grade J:M only) | What the brain told the floor and how it turned out. |
| Master Log (0) | Lead master | Floor | Edit only on Jose's request. |
| Floor Rules (1435455544) | Floor rules | Floor | Edit only on Jose's request. |
| Others | Deal Funnel 1003, Scorecard 1004, Persona Registry, Recordings, Market Signals, Qualified 100K+, Merchant Profiles, Expectation Tracker 2301 | — | Read only for the brain. |

Funded Sheet: `1RApVtjYxiPwiNwSvfRizOcC2H4Kr0_yP6yVmiatWn6k` (read only unless Jose approves).

## Brain flags (Brain Picks V and the morning summary)
CHASE (docs promised <72h) · CLOCK (promise past 72h) · SAID DATE · FRESH $ (new money in 14 days)
· SBA talk · ASK x real revenue · PLACATER (3+ promises, 0 kept) · AFTER 5PM · TIER A/B/C/D
(statement lender mix) · SINGLE VOICE · BIG TICKET (asked / took / approved $200K+, or 15K+/wk
position) · NO DOCS, BIG POSITION · TEST arms (2ND_VOICE, ASK_TEXT, BURST). Code: `pick_flags.py`.

## Morning lines (money_view.py, phase_a.py, revival.py, brain_ledger.py)
PIPELINE $ (staged leads + unseen flow, a forecast weight, not offer sizes) · REPEAT BOOK
(our 50% / payoff windows and other lenders' windows) · OUTSIDE BIG POSITIONS · LEAK LEDGER
· PHASE A (how much of the pipeline the brain can see) · REVIVAL · Brain Ledger scorecard.

## SignalWire rows on the Touch Log (from `dialer_loop.py`)
Line = `SignalWire`, Source = `signalwire`, Channel = Call. Result is the mechanical outcome only: NA (no answer / busy), HANGUP (<20s), PICKUP (20-59s), CONTACT (60s+), FAILED. Evidence carries the call id tail, status, seconds, campaign, the frozen tier (A-D, or `explore` for the random control) and the why. Event ID is the calendar event, or `silo:<candidate id>` before the merchant is a lead. The rep's calendar note stays the human record.
