# Operating plan: every crack, every corner (12/22)

How the pod runs, from the first dial to the renewal, so Brainboard gets the floor to
$1M a month, then $2M. Written as a quant would set up a desk: one objective, every
decision written down before the outcome, graded after, and nothing changes on a hunch.
The rules in `CLAUDE.md` sit above everything here.

## 0. The truths this plan stands on
1. **The bottleneck is the floor following the brain, not the brain.** Nudges are followed about 1% of the time.
2. **Docs are the gate.** Nobody who wasn't called sent docs (backtest). Never-submitted files funded 0 of 32; submitted, 7 of 22.
3. **$1M needs big tickets.** At about 4 deals a month of $50-65K, small deals can't add up to it.
4. **Merchants doing $200K+/mo talk as often but send docs half as often** (11% of talks vs 25%). Size comes from timing and structure, not from the number on the list.
5. **What isn't logged didn't happen.** The brain is blind to anything not on the Sheet.
6. **Judge weeks by docs, months by funded, quarters by the trend.** Big tickets make single months lie.

## 1. People and roles
| Role | Who | Owns |
|---|---|---|
| Desk lead | Jose | The scorecard, lender relationships, approvals on calendar / Floor Rules, final call on experiments |
| Closer / coach | Seb | Big-ticket close watch, second voice on hot leads, rep coaching (private matters stay private) |
| Book reps | Company dialer | Finding merchants, first conversations, logging every touch |
| SignalWire reps (3) | Big Advanced list | Work the queue in the brain's order, log every call |
| File desk | One named person a day | Every docs-in submitted within 48h; statements on every file |
| Manager lane | Victor | Real estate / HELOC / commercial asks routed from the floor |
| Brain | Claude routines | Picks, flags, clocks, ledger, scorecard. **Never touches a merchant.** |

**One owner per lead per week.** Name swaps on calls are fine. Two reps pitching the same merchant the same week is not.
**Commission attribution must be settled before SignalWire runs:** the dialer code has no "Jose" broker value, so a lead converted on a Jose shard can't be credited yet. Decide who gets credit for SignalWire conversions and write it in Floor Rules.

## 2. The daily rhythm
| Time (ET) | What | Who |
|---|---|---|
| 8:05 | Brain Picks: 20 ranked + 4 random, flags, money view, big tickets, position windows | Routine |
| 8:17 | Daily Sweep: yesterday's notes into the tabs, Said vs Real checks | Routine |
| 8:30 | **10-minute standup**: yesterday's docs in / submitted / funded, today's 5 must-calls, stuck files | Jose + Seb |
| 9:00-12:00 | Power block: picks first, then the queue in order. SignalWire reps start the cold list. | Everyone |
| 12:00 | File desk: every docs-in from the last 24h submitted or a reason logged | File desk |
| 1:00-5:00 | Second block: callbacks at the times merchants named, second voices, texts of the ask | Everyone |
| Hourly | Hourly Sync: calendar notes → Touch Log | Routine |
| 5:30 | End of day: every touch logged; every promise has a date; every docs-in has a folder | Each rep |

## 3. Calls: what a good call contains
Every conversation should leave with these, and the note should say which ones it got:
1. **What he'll use the money for** (the why-now). The strongest single signal of docs.
2. **His positions:** who, how much, weekly/daily payment, about how many payments left. That feeds the position clock and buyouts.
3. **Revenue said** (logged as said, never corrected; statements show the real number).
4. **A firm send time** ("by 3 today", not "this week"). Firm words sent docs 48% of the time, vague 25%.
5. **A second contact:** cell, alt phone or email. The second-phone lever.
6. **Read-back** of what he said before hanging up.

Then:
- **Second voice within 48h** on anyone who talked with signal. Senders heard 2+ voices.
- **A human texts the ask** the same day. Senders got about 4.6 texts; non-senders about 1.
- **Big tickets ($250K+ asks or big positions):** Seb or the best voice. Ask term, monthly payment and payments left. These are lost on structure, not amount.
- **Real estate asks** go to Victor.
- **Never** quote an offer from the phone as an offer. It isn't one until a lender approves on statements.

## 4. Note-taking: the data contract
The brain only learns from what's written. One standard for every touch, both dialers.

**Calendar note line** (the floor already writes these; keep the shape):
`12/22 2:10PM Seb (dialer): talked, needs 80K for equipment, has Kapitus ~1.2K/wk 60% paid, docs by 3pm today, cell 555-xxx` 

Must have: **date, time, who called, which line, what happened, what he said (his words), the promise and its date.**
Never write: SSN, DOB, EIN, full account or card numbers, or anything personal about a rep.

**Touch Log fields that matter most and are most often missing:**
| Field | Why | Status today |
|---|---|---|
| Line (F) | Compares dialers, cells, SignalWire | Often "unknown" |
| Result (I) | The outcome the brain grades | Mostly good |
| Merchant Said (K) | Words are signal (firm vs soft, why-now) | Partial |
| Promise Due (L) | Promise clock | Partial |
| Angle (R) / Levers (S) | Learns what the rep did | Thin |
| **Lead Source (Deal History F)** | **Which list pays** | **Blank on 476 of ~700 leads** |

**New for SignalWire:** every call row carries Line = SignalWire, Lead Source = the list name, and **the tier and trigger the brain gave before the call, frozen**. Backfilling those later leaks the answer into the prediction.

**Cleanups owed right now:**
- 48 Master Log leads say "Chase Docs" / "Docs Owed" with no touch ever logged. Check them.
- 38 duplicate phones in the Master Log.
- 16 docs-in files without Statement Math.
- Duplicate RT Fleet event.
- Quinta still shows "At risk" on the Funded Sheet (he's a win; changing it needs Jose's approval).

## 5. The Sheet and the calendar
- **Calendar color = stage.** Change a color the moment the stage changes, with the reason in the note. Red is dead; Graphite needs a revisit date.
- **Stage words mean one thing:** LOST only after we were engaged; otherwise PRIOR_FUNDING. A promise to pay off is not a payoff.
- **Sheet writes** only to the pre-approved tabs (data dictionary). Touch Log P and Q are formulas; never written.
- **Drive:** every lead with docs gets a `Name | UUID` folder; statements go in FINANCIALS. Statement Math reads from there.
- **Backups:** the server's `backup.sh` runs nightly; test `restore.sh` once a month. A backup that's never been restored isn't a backup.

## 6. Brainboard: what the brain does and how it's kept honest
| Piece | Job | How it's graded |
|---|---|---|
| Brain Picks (20 + 4 random) | Who to call today and why | 7/14-day docs and talk rates vs the random 4 |
| Flags (CHASE/CLOCK, SAID DATE, FRESH $, PLACATER, SINGLE VOICE, TIER, BIG TICKET, NO DOCS BIG POSITION) | What to do on that lead | Flag grading: did the flag predict the outcome? |
| Revival list | Talked, signal, never sent, under-worked | Docs within 30 days vs control arms |
| Position clock / repeat book / outside positions | When he's ready for the next position or a buyout | Did we get the renewal or buyout, or did someone else? |
| Money view | Pipeline $ as forecast weights (never offers) | Forecast vs actual funded |
| Statement Math / tiers | What statements show vs what he said | Said vs Real gap; tier vs docs and funding |
| Brain Ledger | What the brain said and what happened | Weekly |
| Attack order (cold lists) | Who to call first on Big Advanced and why now | Tier A vs C vs random docs rates |

**The improvement loop (champion vs challenger):**
1. Predictions are written before outcomes (picks, tiers, flags).
2. Every touch is logged under the data contract.
3. Outcomes are graded at 7, 14 and 30 days.
4. **Monthly refit** makes a challenger. It replaces the champion **only if it beats it on months it never saw**: calibration *and* docs rate in the top 10%. Otherwise it runs in shadow.
5. Weights shrink toward priors when data is thin, so a few lucky calls can't move the model.
6. **Book and cold list are separate models.** Cold-list rates must not pull down the warm book.
7. If logging or follow rate drops, that period's grades don't count. Bad data trains a bad brain.

## 7. Two dialers at once
- **Company dialer:** our book. Finding merchants, first touches, follow-ups. Unchanged.
- **SignalWire:** the Big Advanced list (and later UCC), on its own numbers, in the brain's order.
- **The queue is the brain:** 85% in tier order, **15% random** within tiers (the control that proves the ranking works).
- **Blocks:** SignalWire never dials anyone the company dialer touched in the last 7 days, anyone in our book, anyone on either do-not-call list. **Today SignalWire can't see company-dialer calls; that has to be built before launch.**
- **Number health:** pause a number when its hang-up or complaint rate spikes; carriers flag those numbers as spam. Rotate local numbers per area code.
- **Humans only.** The dialer connects a pickup to a person; calling hours 8am-8pm merchant local time; daily caps per campaign.
- **Recording notice** in two-party-consent states (CA, FL, IL, PA, MA, WA, MD, and others). The code checks the state; keep the state on every lead.
- **Compliance check before launch** (not legal advice; confirm with counsel): the list is DNC-scrubbed, but company and SignalWire do-not-call lists must be merged and honored on both; know the rules for calling cell phones with a dialer in each state; keep consent and scrub records.
- **Still unverified:** the SignalWire webhook signature check against SignalWire's docs. Fix before real traffic.

## 8. Lists, subscriptions and data sources
Every source is a position with a cost. **Each gets a 60-day trial with a bar written in advance; clear it and scale, miss it and cut.**
| Source | Use | Bar to keep it |
|---|---|---|
| Big Advanced (MCA history, revenue confirmed) | SignalWire cold list | ≥5 docs per 100 conversations, or 1 funded a month |
| UCC liens / Secretary of State / Cobalt | Existing positions: buyouts, stacks, the position clock; triggers for the attack order | Lien-flagged leads beat non-lien leads on docs |
| Import Genius + AIS + CME (trade signals) | Why-now lists: importers squeezed by delays or input costs | ≥12 docs per 100 conversations (1.5x normal), or 1 funded a month |
| Apollo | Direct numbers | More owner pickups than list numbers |
| HigherGov | Government-contract cash gaps | Docs or funded from award-triggered calls |
| FMCSA, NOAA, GDELT, FRED, openFDA, USACE (free) | Triggers and context | Free; keep if any trigger beats baseline |
| Satellites, Regrid, air cargo, rail, SONAR | No path to a lender found yet | Pause unless one proves a file in 60 days |
| Deepgram | Transcription | **Replace with local transcription** (merchant audio leaves CCS today) |
**Lead Source on every lead** is what makes this table measurable. Without it, every keep/cut is a guess.

## 9. Statements, files and lenders
- **Every docs-in gets Statement Math within 24h:** deposits, real deposits, balances, NSFs, lender debits, new fundings. Account numbers masked to last 4.
- **Never open** licenses, voided checks, IDs or tax returns.
- **Submit within 48h** or log why. Stuck files are the cheapest money on the floor.
- **Lender Response:** log every approval, decline and reason, with hours to respond. That builds the lender map: which lender says yes to which file, how fast. That's how big tickets get placed on structure.
- **Said vs Real:** what he said stays as said; statements show the real number; the gap is the signal (placaters, overstated revenue).
- The brain reads and flags. **Lenders underwrite; humans sell.**

## 10. Big tickets and the position clock
- **Close watch list (~35-50 names):** big asks, big positions, approvals not taken. Each has an owner (Seb or the best voice), a next-touch date, and the one thing to learn next (positions, payments left, the term he wants).
- **Target:** statements from 7+ big names a month. That single number moves the chance of a $1M month from about 24% to 50%.
- **Position clock:** every funded merchant and big outside position gets a 50% and a payoff date. Be first at 50%. Merchants take 2nd, 3rd and 4th positions fast (Quinta: money Monday, we funded 100K Friday).
- **Buyouts:** several positions or one big one near 50% on steady revenue = a first-position buyout lead. "I want one payment" is the cue.
- **Exclude BK / default** from every clock and list.

## 11. Measures: the weekly scorecard
| Measure | Today | Target by March |
|---|---|---|
| Conversations / week (book + SignalWire) | ~60 | 150+ |
| Docs in / week | ~5 | 12+ |
| Docs → submitted within 48h | 57% | 85% |
| Submitted → funded | 32% | 32%+ (lender map) |
| Big-ticket statements / month | ~3 | 7+ |
| Nudges followed | ~1% | 40% |
| Touches logged with Line + Lead Source | low | 95% |
| Funded $ / month | ~$193K | $1M+ |
Broken out by dialer, rep, list, tier and trigger. Posted where the floor sees it.

## 12. Experiments
- One or two at a time, written down before they start: lever, arms, the bar, the end date.
- Docs-rate tests need about **900 conversations per arm** to see 8% → 12%. Choose big-effect levers: second voice in 48h, same-day text, opening on the why-now.
- Pickup and talk-rate tests resolve in weeks: caller ID, time of day, local numbers.
- No peeking, no stopping early because it looks good.

## 13. Security, privacy, infrastructure
- **Secrets** only in secure settings or the server's .env (Caddy password as a bcrypt hash). Never in chat, code, commits or the Sheet.
- **Merchant data stays in CCS.** No uploads to Hugging Face or any outside service; models and transcription run self-hosted.
- **PII:** last 4 only; never SSN, DOB, EIN or card numbers anywhere.
- **Rep privacy:** nothing personal about any rep or trainee is logged or repeated.
- **Access:** each rep has their own login; remove access the day someone leaves.
- **Server:** nightly backups, monthly restore test, updates applied monthly, uptime check on the dashboard.
- **Connectors:** Gmail needs to be reconnected in claude.ai settings to read statement emails.

## 14. Risk register
| Risk | Sign | Response |
|---|---|---|
| Reps don't follow the queue / don't log | Follow rate < 20%, Line "unknown" | Queue = brain on SignalWire; logging on the scorecard; standup review |
| Spam-flagged numbers | Pickup on a number drops sharply | Pause, rotate, lower daily cap |
| Compliance complaint | Any DNC complaint | Stop that campaign, review, merge DNC lists |
| Big tickets go BK (both our biggest stacked-file deals did) | Weak tier, short terms, stacking | Tier A/B guardrail on big tickets; flag, don't push |
| Model drift / Q1 seasonality | Grades fall for 2+ weeks | Hold the champion; don't refit on a holiday month |
| Lumpy months | A $0-funded week | Judge by docs and pipeline; don't change the plan on one week |
| Key-person risk (Jose / Seb) | — | The method lives in the repo (`CLAUDE.md`, playbook, this plan) |
| Claude has no memory between sessions | Rules lost | Every rule lives in the repo; routines read `CLAUDE.md` first |

## 15. 30 / 60 / 90 days
**Days 1-30**
- Data contract on both dialers; Lead Source on every new lead; clean the 48 / 38 / 16 gaps.
- Build: SignalWire → Touch Log writeback, the cross-dialer block, queue = brain + 15% random, the weekly scorecard.
- Settle SignalWire commission attribution; compliance check; verify the webhook signature.
- File desk: 48h submits. Close watch on the big names. Rank Big Advanced; 3 reps start.
- Start the UCC / SoS lien check and the trade-signal trial.

**Days 31-60**
- First grades: tier A vs C vs random; trigger by trigger; dialer vs dialer.
- First monthly refit with the promotion gate.
- First experiment resolves (pickup / talk). Keep / cut decisions on the trials.
- Replace Deepgram with local transcription.

**Days 61-90**
- Second refit; book and cold-list models each on measured weights.
- Scale what cleared its bar (more SignalWire reps, more list); cut what didn't.
- Quarterly review against $1M / $2M; pick the next jump.

## 16. What the brain can and can't do
- **Can:** read every note, call and statement; rank, flag, clock, grade itself honestly, and tell the floor exactly who, when and what to learn.
- **Can't:** make a call, size an offer, approve or decline, or remember between sessions without the repo. It can't make the floor follow it; the queue and the scorecard do that.
- **The truth test for every idea:** does it put a file in front of a lender? If it doesn't, it waits.
