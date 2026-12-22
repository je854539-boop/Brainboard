# The closed loop: every piece, what it decides, when, and how it learns (12/22)

Goal: **$1M a month, then $2M** (`CLAUDE.md`). A piece belongs in the loop only if it
makes a decision that can be checked against what happened. Every piece below has the
same five parts: **it predicts → a human acts → it's logged → it's graded → it's updated**.
Where one of the five is missing, the loop is open there, and that's listed in section 4.

## 1. The five loops, fastest to slowest
| Loop | Clock | Question it answers | Decides | Changes allowed |
|---|---|---|---|---|
| **L0 Action** | Every call / hour | Who do I call next, and what do I ask? | The queue, the nudge, the flag | None: it only acts on the current model |
| **L1 Grade** | Daily / weekly | Did what the brain said happen? | Grades on picks, flags, tiers, triggers, levers, reps, dialers | None: it only measures |
| **L2 Learn** | Monthly | Is a new model better than the current one? | Champion vs challenger, promoted only if it wins on months it never saw | Model weights |
| **L3 Allocate** | Monthly / quarterly | Where do the next dollar and the next rep-hour go? | Keep / cut lists and data sources; scale SignalWire reps; pick the next experiment | Budget, headcount, experiments |
| **L4 System** | Every session | Are the rules, code and docs still true? | Fix bugs, add rules Jose teaches, retire what doesn't grade | Code, rulebook, routines |

Each slower loop is fed only by the graded output of the faster one. Nothing jumps a
level: a hunch never changes a weight, and one good week never changes the plan.

## 2. Every piece, cross-referenced
Status: **Live** = running daily. **Built** = code exists, not switched on. **Next** = to build.

### Inputs (what the loop sees)
| Piece | What it captures | When | Feeds | Status |
|---|---|---|---|---|
| Calendar notes + colors | Every touch, stage, promise, merchant's words | Reps, as they work | Hourly Sync → Touch Log; Color Log | Live |
| Touch Log | One row per touch: voice, line, result, said, promise, angle, levers | Hourly Sync / Daily Sweep | Every model and grade | Live; Line and Lead Source often missing |
| Deal History | Stage milestones, lead source | Daily Sweep | Stage rates, funded, closed | Live; Lead Source blank on ~476 leads |
| Color Log | Color moves, revisit dates | Daily Sweep | Stage clocks, Graphite revisits | Live |
| Statement Math | Deposits, balances, NSFs, lender debits, new fundings (last-4 masked) | Morning routine, up to 5 merchants a day | Tiers, positions, Said vs Real | Live; 16 docs-in files missing |
| Said vs Real | What he said vs what statements show | Sweep | Placater flag, honesty score | Live |
| Lender Response | Approvals, declines, reasons, hours | Logged per response | Lender map, offers | Live; thin |
| Calls / transcripts | Read-backs, firm send times, words | Call analysis | Text signals, levers | Live on Deepgram; **Next: local transcription** |
| Funded Sheet | Funded deals | Read only | Repeat book, position clock | Live |
| SignalWire calls | Same fields + frozen tier, explore flag, why | Lead-call sweep after each call finishes | Touch Log (Line = SignalWire) | Built |
| Big Advanced list | Confirmed revenue, owner phones, years, industry | Imported on server | Attack order | Built |
| UCC / SoS / Cobalt | MCA liens, filing dates, standing | Enrichment | Positions, buyouts, attack triggers | Built; keys to confirm |
| Import Genius + AIS + CME, HigherGov, NOAA, FMCSA, GDELT | Why-now triggers | Enrichment / waterfalls | Attack triggers, waterfall leads | Built; keys to confirm |

### Decisions (what the loop predicts), and how each is graded
| Piece | Predicts / decides | Reasoning it uses | When | Human action | Graded by | Updated | Status |
|---|---|---|---|---|---|---|---|
| **Brain Picks** (20 + 4 random) | Who to call today | Step models (pickup, talk, docs), flags, timing | 8:05 weekdays | Rep calls the picks | Docs / talk at 7 and 14 days, **vs the 4 random** | Monthly refit (L2) | Live |
| **Flags** (CHASE/CLOCK, SAID DATE, FRESH $, PLACATER, SINGLE VOICE, TIER, BIG TICKET, NO DOCS BIG POSITION) | What to do on that lead | Rules from Jose + measured patterns | With picks | The action the flag names | Flag grading: hit rate vs leads without it | Keep / reword / retire monthly | Live |
| **Docs model** | When he'll send | Time-to-event on promises and touches | Daily | Chase at the right time | Promise kept within 7 days | Monthly | Live |
| **Revival list** | Who's worth reopening | Signal + under-worked (one voice, no text, no burst) | Daily | Second voice, text, 48h burst | Docs in 30 days vs control arms | Monthly | Live |
| **Position clock / repeat book / outside positions** | When he's ready for the next position or a buyout | % paid, payments left, statement fundings | Daily | Call at 50% / payoff | Renewal or buyout won vs lost to another broker | Monthly | Live; Payment Clock still needs BK excluded |
| **Big-ticket close watch** | Which big names to work, and what to learn next | BIG TICKET + NO DOCS BIG POSITION | Daily | Seb / best voice; ask structure | Big-ticket statements per month (target 7+) | Monthly | Live as a list; owner + next-touch dates **Next** |
| **Money view** | Pipeline $ (forecast weights, never offers) | Stage rates × deal sizes | Daily | None; it's a gauge | Forecast vs actual funded | Monthly | Live |
| **Leak ledger / 48h submit** | Which files are stuck | Docs in with no submission | Daily | File desk submits | Submitted within 48h (target 85%) | Weekly | Live |
| **Statement tiers** (A credit line, B weekly, C daily stacker, D no MCA / first position) | How and when to time him | Statement patterns | When statements land | Timing of the ask | Docs / funded by tier | Monthly | Live |
| **Lever tests / explore arms** | Whether a lever causes docs | Randomized arms | Ongoing | Rep runs the assigned arm | Arm vs arm, about 900 conversations per arm for docs | When a test resolves | Live |
| **Attack order** (Big Advanced tiers A-D) | Who on the cold list first, and why now | Fit, reach, liens, triggers | Before each SignalWire batch | SignalWire reps in queue order | Docs by tier and trigger, **vs the 15% random** | Monthly; replace priors with measured weights | Built; **Next: frozen-tier logging + random slice** |
| **SignalWire queue** | Dial order | Score order + 15% random control + 7-day cross-dialer block + book / do-not-call blocks | Continuous | Rep takes the next call | Scorecard: tier vs explore, dialer vs dialer | Weekly | Built |
| **Waterfalls** (CME Macro, Agriculture) | Which squeezed companies to call | Signal → identify → filter → contact | Silo sweep | Rep calls | 12+ docs per 100 conversations or 1 funded a month in 60 days | Keep / cut at 60 days (L3) | Built; **Next: point triggers into attack order; lower revenue target** |

### Outputs (where the loop reports)
| Piece | Shows | When | Status |
|---|---|---|---|
| Brain Ledger | What the brain said and how it turned out | Daily append; graded weekly | Live |
| Weekly Sweep | The week's grades and leaks | Mondays | Live |
| Coverage / Phase A | How much of the pipeline the brain can see | Daily | Live |
| **Weekly scorecard** | Docs by line, SignalWire tier vs explore, 48h submits, follow rate, missing Lead Source | Weekly | Built (`scripts/scorecard.py`); Monday routine next |

## 3. The reasoning chain, end to end
```
Lead gen (company dialer · Big Advanced · UCC · waterfalls)
   → brain ranks: picks / attack order, flags, why-now        [predict, frozen]
   → human calls: why-now, positions, revenue said, firm send time, second contact, read-back
   → logged: Touch Log / Deal History / Said vs Real            [the data contract]
   → docs → Statement Math → tier, positions, gap
   → submitted within 48h → Lender Response → funded
   → position clock (50%, payoff, buyout) → back to the top
   → graded at 7 / 14 / 30 days → monthly refit (promoted only if it wins)
   → sources and reps re-allocated by measured return
```

## 4. Where the loop is open today, and the fix
| Gap | Loop broken | Effect | Fix | Priority |
|---|---|---|---|---|
| Floor follows ~1% of nudges | L0 | The brain's decisions aren't tested | **Built 12/22:** SignalWire queue = brain order with 15% random control; follow rate on `scripts/scorecard.py`. Still needs: standup + reps on the queue | partly done |
| ~~SignalWire calls not logged~~ | L0→L1 | — | **Built 12/22:** finished calls append to Touch Log (Line = SignalWire, frozen tier / explore / why in Evidence); advanced candidates get Deal History LEAD_CREATED with Lead Source (`dialer_loop.py`) | done |
| ~~SignalWire can't see company-dialer calls~~ | L0 | — | **Built 12/22:** 7-day block from the Touch Log mirror, book block for purchased lists, company do-not-call merge; queue stays empty until `dialer_company_dnc_path` is set (fails closed) | done; set the path |
| Lead Source blank on ~476 leads | L1→L3 | Can't tell which list pays | **Built 12/22:** SignalWire leads get it automatically; `scripts/scorecard.py` lists every new lead missing it each week. Still needs: reps fill it on company-dialer leads | partly done |
| No weekly scorecard | L1→L3 | No one sees the grades | **Built 12/22:** `scripts/scorecard.py` (by line, SignalWire tier vs explore, 48h submits, picks followed, missing Lead Source). Still needs: a Monday routine to run and post it | partly done |
| Attack-order weights are priors | L2 | Cold-list ranking is a guess | Random slice + grading + monthly refit | **2** |
| No monthly promotion gate in code | L2 | Models change by hand or not at all | Champion / challenger job | **2** |
| Line "unknown", Angle / Levers thin | L1 | Can't learn which line or lever works | Note standard; Hourly Sync parses line | 3 |
| 16 files without statements; 48 "docs owed" never touched | L0 | Money sitting | File desk + cleanup | 3 |
| Lender Response thin | L2 | No lender map for big tickets | Log every approval / decline | 3 |
| Subscriptions not confirmed | L3 | Can't price sources | Jose confirms what's paid and keyed | 3 |
| Deepgram sends audio out | Rules | Confidentiality | Local transcription | 3 |
| Payment Clock includes BK | L0 | Wrong calls | Exclude BK | 4 |

## 5. Guardrails inside every loop
- **Humans make every touch.** The loop never calls, texts or emails.
- **No offer sizing.** Dollar figures are forecast weights.
- **Predictions are frozen before outcomes.** Backfilled tiers or colors leak the answer.
- **Random control in every ranked list** (4 of 24 picks; 15% of the SignalWire queue).
- **Promotion only on months the model never saw**; weights shrink toward priors when data is thin.
- **Book and cold list are separate models.**
- **Bad data doesn't train:** if logging or follow rate drops, that period's grades don't count.
- **Compliance stops:** do-not-call honored across both dialers; recording notice by state; pause numbers whose complaint or hang-up rate spikes.

## 6. Claude's own loop (L4): how the system itself improves
Claude doesn't remember between sessions and doesn't get better on its own. The system
improves the same way good code does: by being checked against reality and corrected.
| Step | How it works here |
|---|---|
| **Memory** | Everything Jose teaches goes into the repo: `CLAUDE.md` (rules), `docs/` (data meaning, playbook, operating plan, this loop). Every session and routine reads them first. |
| **Tests** | No pytest suite; every change is checked with the scripts in `backend/scripts/` and backtests on real tab exports, cut by date so nothing leaks. |
| **Corrections become rules** | When Jose corrects a read ("a phone number isn't an offer", "you missed Green Commercial", "Quinta is a win"), the fix goes into code *and* the rulebook, so it's never made again. |
| **Grades decide what survives** | Flags, picks, tiers and sources that don't beat their control get reworded or retired. |
| **Routines read the rulebook** | Scheduled routines run against the current rules every morning, so the system improves even when no one opens a session. |
| **Honesty check** | Every simulation reports its assumptions and calibration against real months; assumptions are replaced by measured rates as grades come in. |

**What makes the whole thing self-improving:** more reps → more logged calls → more graded
outcomes → better weights (promoted only when they win) → better queue → more docs. The
loop turns faster with every rep added, but only if every call is logged and the queue is
worked in order.

## 7. Clock: when each loop ticks
| When | What happens |
|---|---|
| Every call | Rep logs it (company dialer via calendar note; SignalWire via webhook) |
| Hourly | Hourly Sync: notes → Touch Log |
| 8:05 weekdays | Brain Picks + flags + big tickets + positions + money view |
| 8:17 daily | Daily Sweep: tabs, Said vs Real, Statement Math (up to 5) |
| 8:30 daily | Standup: yesterday's docs / submits / funded, today's must-calls |
| Noon daily | File desk: 48h submits |
| Monday | Weekly Sweep + scorecard + grades |
| 1st of the month | Refit → champion vs challenger; source keep / cut; next experiment |
| Quarter | Plan vs $1M / $2M; next jump |
| Every session | L4: rules, code, docs kept true |
