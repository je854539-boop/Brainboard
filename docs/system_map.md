# System map: everything Brainboard has

What exists in the repo and around it, by job. "Wired" means the code exists; a paid
source is live only once its key is set in the server's secure settings (never in chat
or git). Check the server's settings for what is actually subscribed.

## 1. The floor's own data (the core)
| Piece | What it does | Where |
|---|---|---|
| Google Sheet "Master Log V2" | Touch Log, Color Log, Deal History, Lender Response, Said vs Real, Statement Math, Brain Picks, Brain Ledger + 9 silo tabs | `docs/data_dictionary.md`, `google/sheets_sync.py`, `floor_ledger.py` |
| Google Calendar | Every lead is an event; the color is the stage | `google/calendar_sync.py`, `color_key.py` |
| Google Drive | Lead folders `<Business> \| <UUID>/FINANCIALS`; bank statements | `google/drive_harvester.py` |
| Apps Script | Sheet edits → backend webhooks; dropdowns on Master Log | `apps_script/Code.gs`, `routers/webhooks.py` |
| Funded Sheet | Funded deals (read only) | — |

## 2. The brain (reads the floor, tells it who / when / what)
| Piece | What it does | Code |
|---|---|---|
| Lead timeline | One story per merchant from every tab, joined by event ID / UUID / name | `lead_timeline.py` |
| Funded model | Funded probability per lead (shadow mode) | `brain.py`, `hazard_engine.py` |
| Step models | Learns from every attempt, not just funded vs dead | `step_brain.py` |
| Docs model | When will he send docs (time-to-event) | `docs_model.py` |
| Positions | Position map, % paid, statement tiers, renewal calendar | `positions.py` |
| Words as signal | Firm vs soft words, promises, objections | `text_signals.py`, `floor_language.py` |
| Levers + explore tests | What the floor did; randomized tests that prove cause | `levers.py`, `lever_tests.py` |
| Brain Picks | Daily 20 picks + 4 random, flags, graded at 7/14 days | `scripts/brain_picks_sheet.py`, `pick_flags.py`, `prediction_log.py` |
| Flag grading | Did each flag predict what happened? | `flag_grades.py` |
| Money views | Pipeline $, repeat book, outside big positions | `money_view.py` |
| Leak ledger | Money slipping after the phone work was done | `leak_ledger.py` |
| Revival | Talked, showed signal, never sent, under-worked | `revival.py` |
| Phase A / coverage | How much of the pipeline the brain can see | `phase_a.py`, `coverage.py`, `data_quality.py` |
| Brain Ledger | What the brain said and how it turned out | `brain_ledger.py` |

## 3. Calls
| Piece | What it does | Code |
|---|---|---|
| SignalWire dialer | Campaign queues, local caller ID, pacing, calling hours, recording notice; connects pickups to humans only | `dialer.py`, `signalwire_adapter.py`, `routers/dialer.py` |
| Call analysis | Transcribe + diarize recorded calls, write the call line back | `call_analysis.py`, `lead_calls.py` |
| Note | Deepgram sends audio out of CCS; planned replacement is local Whisper with local redaction. The SignalWire webhook signature check is still unverified against SignalWire's docs. | — |

## 4. Lead generation (silos)
| Piece | What it does | Code |
|---|---|---|
| UCC batch silo | Bulk UCC-lien list: ingest, dedupe, Hot/Medium/Cold, FMCSA enrichment | `ucc_batch.py`, `telemetry/ucc_filings.py` |
| MCA history batch silo | Purchased list of businesses with current MCA history, tiered | `mca_history_batch.py` |
| Attack order (cold lists) | Ranks a purchased list A-D by fit, reach, positions (UCC) and why-now triggers; skips our book | `batch_attack.py`, `scripts/batch_attack.py` |
| Silo lead-gen sweep | Runs the macro telemetry adapters, derives candidates for the dialer | `silo_leadgen.py` |
| Industry classifier | Free keyword industry tagging for batch rows | `industry_classifier.py` |
| Entity matching | Company-name matching (Interzoid, with fallback) | `entity_matching.py` |
| Enrichment | Per-lead enrichment from every configured adapter | `enrichment_orchestrator.py`, `enrichment/*` |
| River / maritime surveillance | USACE locks + AIS vessels → distress / expansion signals | `river_surveillance.py` |

## 5. Data sources and subscriptions (adapters wired)
| Source | Use | Cost posture (per code notes) |
|---|---|---|
| UCC filings (per state) / Secretary of State registries | Liens = existing MCA positions; entity checks | Free / per state |
| Cobalt Intelligence | SoS business search | Paid key |
| Apollo.io | Company / contact prospecting | Paid key |
| Interzoid | Name matching | Paid key |
| FMCSA | Trucking carrier data | Free webkey |
| HigherGov | Federal contracts / awards | Paid key |
| openFDA | Healthcare / pharma recalls | Free |
| NOAA NWS | Weather disasters → recovery construction | Free |
| GDELT | News: disruptions, tariffs | Free |
| FRED | Credit conditions | Free key |
| Import Genius | Customs manifests | Paid key |
| SeaVantage, Datalastic, VesselFinder, GFW 4Wings | Ocean / vessel tracking | Paid / keyed |
| USACE | Lock / port disruptions | Free |
| CME Globex via Databento | Commodity futures moves | Paid key |
| Regrid | Parcels / land | Paid key |
| Sentinel Hub, Planet Labs | Satellite change detection | Paid (Planet ~$2.7K+ tiers) |
| ADS-B, Xeneta | Air cargo | Keyed / paid |
| FreightWaves SONAR, TransmetriQ, rail traffic | Trucking / rail capacity | Paid / keyed |
| Deepgram | Call transcription (to be replaced locally) | Paid key |
| SignalWire | Telephony | Paid |

## 6. Surfaces
Dashboard pages (`app/templates`): analytics, brain, calls, dialer, enrichment, globe (Cesium
3D globe of leads and layers), intake, master log, queue, silo grid, surveillance.
Deploy: Docker Compose + Caddy (password stored only as a bcrypt hash in the server .env),
`deploy.sh`, `backup.sh`, `restore.sh`.

## 7. Routines (Claude scheduled tasks)
Brain Picks 8:05 ET weekdays · Daily Sweep 8:17 · Hourly Sync · Payment Clock · Weekly Sweep Mon 8:22.

## 8. Connectors Claude uses
Google Sheets, Calendar, Drive (live). Gmail (needs a reconnect in claude.ai settings).
Hugging Face (models only; merchant data is never uploaded; models run self-hosted).

## How it fits the goal
Lead gen (silos, UCC, MCA history, telemetry) feeds the dialer → humans talk → the floor
logs it → the brain reads calls, notes and statements → picks, flags, clocks and the
Brain Ledger tell the floor who to work, when, and what to learn → docs → lenders → funded
→ the position clock brings them back. Every piece is judged by one question: does it put
a file in front of a lender?
