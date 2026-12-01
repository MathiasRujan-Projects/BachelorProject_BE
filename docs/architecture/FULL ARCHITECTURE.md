# FULL ARCHITECTURE: F1 26 AI Race Engineer system audit

> **Method.** The audit was read-only (audit date 2026-11-10). I inspected the source, SQL, model artifacts and git status. I did **not** run the test suite (see section 10 for why). Every metric quoted comes from a stored artifact, not from a run done during the audit. Anything that could not be verified is marked **UNKNOWN**, and inferences are marked *(assumption)*.

---

## 1. Architecture

```
 F1 26 game ──UDP :20777──► Backend/main.py (FastAPI, uvicorn :8000)
                              │
                              ├─ UdpTelemetryListener (daemon thread, recvfrom 4096, 0.5 s timeout)
                              │     └─ parser.parse_f1_packet  (auto-detects the 2025 or 2026 packet layout)
                              │          ├─► TelemetryState (in-memory latest dict, lock, deep copy on read)
                              │          ├─► PgSink  ──batched──► TimescaleDB "telemetry" (docker, :5433)
                              │          │                         ├ hypertables: driver_input, tyre_state, strategy_state,
                              │          │                         │   race_state, car_motion, car_damage, session_condition, session_event
                              │          │                         ├ relational: session, track, session_participant, car_setup,
                              │          │                         │   tyre_set, lap, lap_feature, opponent_* (4 tables)
                              │          │                         └ unused in live product path: recommendations, session_summary
                              │          │                         └ catalog upserts from ingestion: team, driver, setup_adjust (see pg_sink flush)
                              │          └─► MySQL sink (legacy, off by default: F1_MYSQL_ENABLED)
                              │
                              ├─ REST: /telemetry, /sessions, /session/{uid}/*, /api/race-engineer/*, /api/radio/*
                              └─ WS /ws  (pushes get_latest() every 0.1 s)

 Separate process: python -m telemetry.live_race_engineer   (polls once per second)
   GET /telemetry ─► resolve_watch_target ─► at session start, fit everything from the DB (other sessions only):
        Phase 4 Ridge bundle · Phase 5 v2 prior and damage cost · pit_loss v1 · pit_window v1 calibration
   every poll: TrackStatusWatcher (SC / VSC / red flag / restart) ─► sc_strategy / red_flag_strategy
               orch.tick(): lap_builder + feature_builder refresh ─► race_state ─► predict_bundle (Ridge on payload;
                            decision_engine live mode scores use LORO naive baselines; Ridge fields diagnostic only)
                            ─► strategy_model forecast ─► strategy_sim plans ─► pit_window.decide
                            ─► decision_engine.decide ─► race_brief.plan_radio ─► radio_importance.select_call
                            ─► radio_orchestrator (GPT-4.1-mini plan, or rules) ─► live_messages.json / race_brief.json
               in-lap pulser (damage leads to a BOX call)

 Frontend (python http.server :5173)
   /simulated_final/  live race control: WS telemetry, 3D car, tower, map, radio feed
   race-radio.js      polls the brief and messages, asks questions, push-to-talk (OpenAI Realtime over WebRTC),
                      plays WAVs from /api/radio/render, otherwise browser speechSynthesis
   /analytics/        React/Vite: session charts, lap compare, sessions page, ML readiness page (broken, see section 9)

 ElevenLabs-Radio (offline asset project)
   96 full lines plus 1,122 number fragments plus 2 radio-effect clips (1,220 audio files counted)
   radio_assembly.RadioEngine is imported in-process by telemetry/radio_clips.py (no network)
   radio_grow.py can record new lines in the background through generate_extra.py --confirm (spends credits)
```

Key characteristics:

- **Communication between processes goes through files and HTTP.** The engineer process reads `/telemetry` over HTTP and the database. It writes `models/phase4/race_brief.json`, `live_messages.json` and `live_progress.json`, which the API serves back to the browser.
- **Live models are refit from the database at session start.** They are not loaded from serialized artifacts. The only artifact written to disk, `strategy_prior.joblib`, is not used live. The upside is that the live model always trains on all other sessions. The downside is that **the exact live model has never been evaluated** (UNKNOWN performance; see section 4).
- **Startup.** The root `start-dev.ps1` runs `docker compose up`, then opens three windows: backend, frontend and `python -m telemetry.live_race_engineer`.

---

## 2. Telemetry and UDP

| Packet ID | Name | Decoded | Persisted | Used live |
|---|---|---|---|---|
| 0 | Motion | x/z for all cars, full detail for the player | `car_motion` | Track map, rejoin geometry |
| 1 | Session | Weather, temperatures, laps, track, safety-car status, marshal zones, sector flags, pit speed limit, pit window ideal/latest, rejoin position (2026 offsets 653–655) | `session_condition`, `session`, `track` | Track status watcher; pit context (reported only) |
| 2 | LapData | Player detail plus `cars_progress` for all cars | `race_state`, `opponent_lap` | Lap builder (core), rejoin estimate, gaps |
| 3 | Event | FTLP, COLL, OVTK, PENA, SCAR, SPTP, RTMT and FLBK decoded; others stored as raw codes | `session_event` | FLBK triggers rewind; RDFL and LGOT drive track status |
| 4 | Participants | Yes | `session_participant` (**player only**), `opponent_participant` | Names |
| 5 | CarSetups | Yes | `car_setup` (upsert) | `setup_advisor` |
| 6 | CarTelemetry | **Player only** | `driver_input` / `tyre_state` | Features |
| 7 | CarStatus | Player fuel and ERS, compounds for all cars | `strategy_state` | Fuel, compound |
| 8 | FinalClassification | All cars | `opponent_result` / `opponent_stint` | Offline |
| 10 | CarDamage | **Player only** | `car_damage` | Repair calls, damage cost |
| 11 | SessionHistory | All cars | `opponent_lap` / `opponent_stint` | Overtake model, red-flag Monte Carlo |
| 12 | TyreSets | Player | `tyre_set` | Compound candidates |
| 13 | MotionEx | Yes | Debug log only | Diagnostics |
| 16 | CarTelemetry2 | Yes | Merged | ERS / energy (2026) |
| 9, 14, 15 | LobbyInfo, TimeTrial, LapPositions | **Not parsed** | No | No |

Gaps in the telemetry layer:

- **Weather forecast samples are not decoded**, so there is no forecast-driven strategy.
- Opponent damage and opponent tyre wear are never decoded. The game sends wear only for the player in most modes *(assumption)*.
- Packets are validated only by length checks and clamps. There are no checks on packet sequence or frame ordering.
- `udp_listener` clears the console every 250 log lines (`os.system("cls")`).

---

## 3. Database

- **Engine:** TimescaleDB 2.22.1 on Postgres 17 (`database/docker-compose.yml`), with database `telemetry` on port 5433.
- **Hypertables are partitioned by `created_at`** (`04_hypertables.sql`). High-rate tables use 1-day chunks; `session_condition` and `session_event` use 7-day chunks. All are compressed and segmented by `session_uid`.
- **Policies** (`05_policies.sql`): compress after 7 days (30 days for the low-rate tables).
  - **Raw high-rate tables are dropped after 180 days.** This includes `race_state`, the source for `lap` rebuilds and pit-loss measurement.
  - The "pre-retention hook" that should export data before the drop is only a comment. It is not implemented. This is a **proven reproducibility risk**: the earliest sessions will lose their raw telemetry about 180 days after recording.
- **The init mounts stop at 08.** `docker-compose.yml` mounts only `00`–`08`. Files `09_lap_validity_sectors.sql`, `10_pit_tyre_sets.sql` and `11_opponent_telemetry.sql` are not auto-applied. A fresh install would silently lack lap-validity columns, pit columns, `tyre_set` extensions and all four `opponent_*` tables. `pg_sink` probes for optional columns, so it degrades without an error.
- **Tables that are never written:** `recommendations`, `session_summary`, `setup_adjust`, `team` and `driver`. A grep for INSERT or SELECT across the Backend finds no writer.
- **Write path** (`pg_sink.py`):
  - Queue of 8,000 that drops the oldest row when full. Flushes every 50 ms or 250 rows.
  - Flashbacks are handled by deleting rows newer than the target time.
  - Opponent rows are written in their own transaction.
  - **Proven data loss:** player batches are discarded when a flush fails; they are not retried.
- **Derived tables:** `lap` comes from `lap_builder.py` (lap L's time is taken from the first row of lap L+1 when `last_lap_time` is over 500 ms). `lap_feature` comes from `feature_builder.py` (`had_safety_car = BOOL_OR(safety_car_status <> 0)`; stint boundaries from tyre-age reset or a pit count increase).

---

## 4. Machine learning, statistical estimators and heuristics

| Component | Type | Status | Evidence |
|---|---|---|---|
| Phase 4 `phase4_v1` Ridge (next lap time, wear delta, fuel) | ML, sklearn Ridge | Implemented, evaluated, **deployed live** | `models/phase4/metrics.json` (2026-09-21, 7 races, 326 samples) |
| Phase 4 RandomForest and HistGradientBoosting | ML | Evaluated, not deployed | Same file |
| Phase 5 `phase5_v2` stint model (anchor + slope × age + 30 ms/kg fuel; Ridge slope prior) | Statistical plus ML prior | Implemented, evaluated, **deployed** (refit live) | `models/phase5/metrics.json` (2026-10-20, 15 LORO folds) |
| Damage cost | Fitted estimator | Fitted, **not significant** (−13.4 ± 19.8 ms per %); the simulator uses an assumed 20 ms per % | `damage_cost.json`, `strategy_sim` |
| `strategy_sim` `phase5_sim_v4` | Brute-force optimizer over 0–2 stops | Deployed | Code |
| `pit_loss_v1` (empirical-Bayes per circuit) | Statistical | Evaluated and **deployed** (promoted 2026-10-20) | MAE 2,099 ms vs 2,906 ms for a fixed 18 s, over 18 stops |
| `pit_window` v1 (isotonic box threshold, U(k) window) | Calibrated heuristic | **Deployed** (threshold 1,311 ms, 10 sessions) | `models/phase6/pit_window` |
| `pit_window` v2 ("regret") | Calibrated heuristic | Evaluated, **unused live** | Same |
| `next_stint` ns1 | Statistical | Evaluated, **not deployed** (no `active.json`) | phase6 |
| `fresh_pace` fp1 | Statistical | Evaluated, **disabled** (`use_learned=false`; inner MAE 558 vs 511 ms) | phase6 |
| `sc_strategy` sc_v1 (scenario factors from OpenF1) | Heuristic plus sim | Deployed, `assumption=True` | Code, tests |
| `red_flag_strategy` red_v1 (Monte Carlo, 300 restarts) | Simulation | Deployed | Code, tests |
| `overtake_model` ovt_v1 (logistic; 1,906 pairs, 288 passes) | ML, logistic | Fitted, used by red-flag strategy | `models/red_flag/overtake.json` |
| `track_position` rejoin (`OTHERS_PIT_SHARE = 0.45`) | Calibrated heuristic (18 SC stops) | Deployed | Code |
| `decision_engine` `phase4_de_v1` | Hand-weighted rules | Deployed | Code |
| `radio_importance` scoring | Rules | Deployed | Code |
| GPT-4.1-mini radio planner | LLM (clip selection only) | Deployed, optional | `radio_orchestrator` |

The decisive ML findings, all proven from artifacts:

- **The deployed Phase 4 Ridge loses to the naive "same as previous lap" baseline on every target** (LORO aggregate):

  | Target | Ridge MAE | Naive previous MAE |
  |---|---|---|
  | Next lap time | 1,697 ms | 864 ms |
  | Next wear delta | 0.179 % | 0.135 % |
  | Next fuel | 0.0276 kg | 0.0216 kg |

  `ridge_beats_naive_previous: false` is recorded for all three. RandomForest and HistGradientBoosting are worse still.
- **Its outputs still feed live decisions.** They drive PUSH, MANAGE_TYRES and MANAGE_FUEL scoring in `decision_engine.py` (lines 243–308).
- **Its confidence is computed from training MAE**, not out-of-sample error (`decision_engine.py` lines 148–150), so it is optimistic.
- **Phase 5 v2 beats "repeat last lap", but only narrowly beats a stint-average baseline.**
  - Cumulative lap-time MAE: 713 vs 722 ms at one lap ahead; 1,730 vs 1,794 ms at three laps ahead.
  - Wear: 0.101 vs 0.104 % at one lap ahead.
  - Fuel is **identical** to the stint-mean baseline.
  - The code itself notes that v2 was designed after seeing the v1 LORO results, so its LORO is not a clean test.
- **The Phase 4 metrics are stale.** They cover 7 races, while the database and the Phase 5 manifest cover 15+. The live refit trains on more data than was evaluated, so **live accuracy is UNKNOWN**.

---

## 5. Strategy and decision engine

- **Each completed lap** runs `strategy_for`. It forecasts with the Phase 5 model, then `strategy_sim` enumerates 0, 1 or 2 stops with a compound per stint. The cost is lap sum + fuel + measured pit loss + damage + 5 s wing repair + 2 s per lap above 70 % wear. Plans are filtered by `_rule_ok` (two dry compounds, skipped in the wet). Finally `pit_window.decide` applies the threshold and hysteresis.
- **`decision_engine`** produces STAY_OUT, BOX, PUSH, MANAGE_TYRES, MANAGE_FUEL, ATTACK, DEFEND, NO_ACTION or NOT_AVAILABLE.
  - BOX comes from the simulator's `box_now_vs_stay_s`. All other modes use hand weights.
  - Confidence is explicitly not a probability.
- **What the strategy layer does not model:**
  - Weather or the slick-to-intermediate crossover.
  - Opponents in plan costs, so there is no undercut or overcut.
  - The game's own pit window. The rejoin position is reported but not costed.
  - Traffic after rejoin.
- **Assumed constants:** fuel effect 30 ms/kg; compound step 300 ms; cliff at 70 % wear; damage 20 ms per %.
- **Proven defects:**
  - `_score_defend`'s gap component is always 0, which is dead logic.
  - Any non-green lap (SC, pit) returns NOT_AVAILABLE in the normal path.

---

## 6. Live orchestration and edge cases

| Edge case | Handling | Status |
|---|---|---|
| Flashback | FLBK makes the sink delete rows past the target; `tick` rewinds if the newest lap is below the last processed; `rewind_brief` | Implemented and tested |
| Red-flag hole (untimed lap) | Skipped if a later lap is complete | Implemented |
| SC / VSC | Debounced watcher (2 readings), **one-shot** decision at deployment, normal path NOT_AVAILABLE | Partial |
| Red flag and restart | Monte Carlo compound choice; LGOT restart line | Implemented |
| New session / restart of the engineer | Watcher reset on UID change; `main()` clears the feed and brief | Implemented |
| Lap data behind live | Track decisions return "unavailable" | Implemented |
| Observed damage | In-lap pulser (every 20 s) gives a BOX repair call | Implemented |
| Race start | `LIVE_RACE_START_RULE = "off"` | Disabled |
| Wet race | No forecast, no crossover; `_rule_ok` skipped | Missing |
| Database outage | Player rows lost | Defect |

Performance risks:

- **Proven code path; impact suspected:**
  - `source.refresh_tables()` re-upserts every lap and feature row of the whole session on each lap iteration, so cost grows quadratically over a race.
  - `snapshots_from_db()` loads all sessions, then filters.
- **Proven code path; impact suspected:** the GPT planner runs synchronously in the lap path (4 s timeout). It can delay track-event reaction by up to about 4 s per call. After two failures it pauses itself for 300 s.
- **Minor:** `n_polls` is incremented twice in the idle branch.

---

## 7. Radio and voice

**Message types and triggers.**

| Group | Codes and score |
|---|---|
| Lap radio (`radio_importance`; spoken at score ≥ 4; same mode needs a 6-lap gap) | repair (5), box (5), tyres_limit (5), fuel_critical (5), behind_close (4), window (4), pace_hold (4), manage_fuel (4), push (4), manage_tyres (4), attack (4), defend (4), position_lead (4), ahead_close (4), pace_drop (4) |
| Lap radio below the speaking threshold (logged only) | manage_watch (3), behind_gain (2), pace_noise (1) |
| Pit-window radio (`pit_window_radio`, score 4) | approaching, open, target, closing, expired, staying_out, strategy_update (a shift of ≤ 1 lap is suppressed) |
| Track (score 5, always spoken) | sc_deployed, vsc_deployed, sc_ending, restart, red_flag; plus track decisions BOX / STAY_OUT / STAND_BY |
| Driver-initiated | `/ask` (`local_reply`, optionally re-phrased by OpenAI), `/exchange`, push-to-talk through OpenAI `gpt-realtime` over WebRTC (`radio_voice.connect_realtime`) |

**Audio path.**

1. `radio_clips.clips_for` / `window_clips` map a code to recorded line IDs and templates (`radio_clips.py` lines 30–145).
2. `RadioEngine` assembles the lines and number fragments locally.
3. If any segment is missing, it returns None and the browser falls back to `speechSynthesis` (`race-radio.js` line 57).
4. Numbers are only spoken from validated readings inside the recorded ranges.

**Library growth.**

- `radio_grow` lets GPT propose a missing line, which ElevenLabs records in the background (`generate_extra.py --confirm`, up to 3 per run, 30 s apart).
- A live run can therefore **spend credits without a human confirming**.
- It is also tied to a hard-coded interpreter path, `C:\elr\Scripts\python.exe` (`radio_grow.py` line 36).

**Silence risk is real.**

- A green-flag BOX is downgraded to STAY_OUT for scoring unless the stop is mandatory or a repair.
- STAY_OUT laps with nothing new stay quiet, and topic memory suppresses repeats.
- There is no heartbeat or status call, so a stable stint can go **many laps with no transmission**.
- Under SC, the normal path is NOT_AVAILABLE after the one-shot call.
- **Inconsistency:** the `window` rule uses a fixed 18 ± 4 s pit loss, not the measured `pit_loss_v1`.

---

## 8. Opponent intelligence

**Collected:**

- Live `cars_progress` for all cars: position, gaps, lap, pit status, stops.
- Compounds for all cars and x/z motion.
- `SessionHistory` and `FinalClassification`.
- All persisted to `opponent_participant`, `opponent_lap`, `opponent_stint` and `opponent_result` (`opponent_telemetry.py`).

**Actually used:**

- Rejoin-position estimate (`track_position`).
- Red-flag Monte Carlo (rival recent laps plus the overtake model).
- Gap-based radio (behind_close, attack, defend, ahead_close).
- The overtake model, fitted from `opponent_lap`.

**Not used:**

- Pit-plan costs, undercut and overcut.
- Rival strategy prediction or tyre-age modelling.
- Traffic after rejoin.

`opponent_telemetry.py`'s own docstring says nothing in the player pipeline reads these tables.

**Verdict: collection is much richer than strategic use.**

---

## 9. Frontend

**Live race control** (`Frontend/simulated_final`, vanilla JS plus three.js from a CDN):

- Uses the WebSocket telemetry, `/api/race-engineer/messages`, test-race endpoints, the database recording LED and track-map configs.
- Has Demo, Live and Test data modes.
- **There is no strategy panel.** Pit window, plan, forecast and confidence reach the driver only through the radio feed.

**Analytics** (`analytics-dashboard`, React/Vite, built to `/analytics/`):

- Session charts (inputs, tyres, strategy, race state, motion), race-event overlays, lap compare with a chase map, and a sessions page with delete.
- **ML readiness:** Backend exposes `GET /session/{session_uid}/ml-readiness` and `GET /ml-readiness` (`main.py`). The analytics page still errors when the API returns 503 (no DB / empty corpus) or the frontend base URL is wrong — not because the routes are missing.

**Other:**

- There are no frontend tests.
- The CDN dependency means the 3D view needs internet.
- The README still says "F1 2025".

---

## 10. Testing

**Inventory (verified by reading the files):**

- 38 Backend test files with about 599 `test_` methods. The largest are `test_radio` (37), `test_sc_strategy` (36), `test_opponent_telemetry` (30) and `test_pit_telemetry` (26).
- ElevenLabs-Radio has 3 test files that use fake audio. Its pytest `lastfailed` cache is `{}`: the last recorded run had no failures, but its date and scope are UNKNOWN.
- The Frontend has none.

**Not run, and why:**

- `test_lap_builder.IntegrationDbTests` calls `process_session` against the **real** database (`test_lap_builder.py` lines 174–216), and `lap_builder.connect()` autocommits. Running it upserts real `lap` rows.
- `test_feature_builder`, `test_feature_validator`, `test_race_state`, `test_pit_telemetry` and `test_austria_radio` also connect to the live database.
- Running the suite would therefore break the audit's "no DB mutation" rule.

**Results:**

- **Verified during the audit:** none.
- **Documented only:** `PHASE_2_1`, `PHASE_3` and `PHASE_4` `_VALIDATION.md`, plus the metrics JSONs.
- **The current pass/fail state is UNKNOWN.**

**Coverage quality, judged from reading:**

- Strong unit coverage of radio, track status, SC/red-flag logic, flashback rewind, the parser and the sink.
- Decision quality is checked only by replay (`decision_replay`, `test_austria_radio`), not against outcomes.

---

## 11. Feature matrix

| Feature | Status |
|---|---|
| UDP ingest and 2025/2026 auto-detection | Working end-to-end |
| Timescale persistence (player) | Working, with data loss when the DB fails |
| Opponent persistence | Working; needs manual migration 11 |
| Lap and feature derivation | Working, inefficient |
| Phase 4 Ridge predictions | Deployed, **underperforms baseline** |
| Phase 5 forecast and plan simulator | Working |
| Measured pit loss | Working |
| Pit-window calibration v1 | Working |
| `next_stint` / `fresh_pace` | Implemented, not integrated |
| SC/VSC decisions | Partial (one-shot) |
| Red-flag strategy | Implemented |
| Weather strategy | Missing |
| Undercut/overcut and opponent-aware costs | Missing |
| Rule radio plus recorded voice | Working |
| GPT planner | Working, optional, synchronous |
| Driver Q&A and realtime voice | Implemented; live quality UNKNOWN |
| Automatic radio-library growth | Implemented, experimental |
| Setup advisor | Implemented, live; quality UNKNOWN |
| Live UI | Working (no strategy panel) |
| Analytics UI | Working, except the ML readiness page (broken) |
| Data retention and export | Missing (data dropped at 180 days) |
| Reproducible repo | **At risk** (core modules untracked in git) |

---

## 12. Tech debt and bugs

**High**

1. **Proven:** the live Phase 4 Ridge is worse than naive on all targets yet drives PUSH and MANAGE decisions, and its confidence uses training MAE.
2. **Proven:** core modules are untracked in git (`sc_strategy`, `red_flag_strategy`, `track_status`, `track_position`, `radio_orchestrator`, `radio_clips`, `radio_grow`, `pit_window_radio`, `overtake_model`, `real_pit_cost`, `sc_pit_loss`, `setup_advisor`, `live_diagnostics`, `tls`, `models/red_flag`, `models/real_pit_cost`).
3. **Proven:** the 180-day retention drops raw tables with no export.
4. **Proven:** docker-compose omits migrations 09–11.
5. **Proven:** player rows are discarded on a failed flush.

**Medium**

6. **Proven path, suspected impact:** quadratic per-lap refresh, and `snapshots_from_db` loads every session.
7. **Proven path, suspected impact:** the synchronous GPT call blocks the loop.
8. **Proven:** the ML readiness endpoints are missing.
9. **Proven:** the radio window rule hardcodes an 18 s pit loss.
10. **Proven:** SC handling is one-shot, and the normal path is NOT_AVAILABLE under SC.
11. **Proven:** the test suite mutates the database.
12. **Proven:** `radio_grow` can spend ElevenLabs credits unattended.

**Low**

13. `_score_defend` dead branch.
14. `n_polls` double increment.
15. `@app.on_event` is deprecated.
16. CORS allows `*`.
17. Console `cls` in the listener.
18. `joblib` is not in `requirements.txt` (it arrives via sklearn).
19. Stale Backend and Frontend READMEs (MySQL, "F1 2025").
20. Five unused schema tables.
21. Hard-coded `C:\elr` path.
22. `.bak` file among the track-map configs.

---

## 13. Bachelor assessment (opinion, labeled)

**Strengths:**

- Real end-to-end engineering: ingest, database, derived features, models, strategy, voice and UI.
- Unusually honest methodology: LORO, naive baselines kept in the reports, assumptions flagged in code, models promoted only through `active.json`.
- Extensive tests.
- Measured estimators (pit loss, pit-window calibration) with before/after numbers.

**Weaknesses an examiner will find:**

- The "ML" in the live decision path is either weaker than naive (Phase 4) or marginal versus a stint average (Phase 5).
- Small data: 15 races and 42 stints.
- No outcome-based evaluation of decisions.
- Uncommitted code.

**What would make the thesis stronger:** frame the contribution as a **measured, assumption-explicit decision-support system**. Report the baseline results openly, remove or replace Phase 4 in decisions, and add one replay-based evaluation of decision quality.

---

## 14. Backlog

Each item lists files, dependencies, acceptance criteria, complexity, whether more data is needed, and whether gameplay or replay is needed.

### P0

1. **Commit all untracked modules and artifacts.**
   - Why: thesis reproducibility. Status: open.
   - Files: listed in section 12, item 2. Depends on: nothing.
   - Accept when: `git status` is clean and a fresh clone runs the live engineer.
   - Complexity: S. More data: no. Gameplay/replay: no.
2. **Remove Phase 4 Ridge from live decision scoring.** Use naive or Phase 5 instead, and base confidence on LORO MAE.
   - Files: `decision_engine.py`, `live_race_engineer.py`, `ml_models.py`.
   - Accept when: the decision replay is unchanged or better, and confidence uses out-of-sample MAE.
   - Complexity: M. More data: no. Gameplay/replay: replay.
3. **Mount 09–11 in compose,** or add a migration runner.
   - Files: `database/docker-compose.yml`.
   - Accept when: a fresh volume contains the `opponent_*` tables and pit columns.
   - Complexity: S. More data: no. Gameplay/replay: no.
4. **Retention: disable the drop or implement the export.**
   - Files: `05_policies.sql`, plus a new export script.
   - Accept when: no raw thesis session can be lost.
   - Complexity: S–M. More data: no. Gameplay/replay: no.
5. **Make DB-writing tests opt-in** (environment flag, or a rollback-only connection), then record a verified run.
   - Files: `tests/test_lap_builder.py`, `test_feature_builder.py`.
   - Accept when: the default `unittest` run has no DB writes and is green.
   - Complexity: S. More data: no. Gameplay/replay: no.

### P1

6. **Continuous SC/VSC strategy** that re-evaluates every lap under SC instead of NOT_AVAILABLE.
   - Files: `sc_strategy.py`, `decision_engine.py`, `race_brief.py`.
   - Complexity: M. More data: yes (more SC races). Gameplay/replay: both.
7. **Window radio uses the measured pit loss.**
   - Files: `radio_importance.py`.
   - Complexity: S. More data: no. Gameplay/replay: replay.
8. **Run the GPT planner off the loop** (thread with a deadline; rules first).
   - Files: `radio_orchestrator.py`, `live_race_engineer.py`.
   - Accept when: the poll period stays at 1 s when the API is slow.
   - Complexity: M. More data: no. Gameplay/replay: no.
9. **Incremental lap and feature refresh, plus a session-filtered `snapshots_from_db`.**
   - Files: `lap_builder.py`, `feature_builder.py`, `race_state.py`.
   - Accept when: per-lap time is roughly constant across the race.
   - Complexity: M. More data: no. Gameplay/replay: replay.
10. **Sink retry/spill to disk on flush failure.**
    - Files: `pg_sink.py`.
    - Accept when: a database restart mid-race loses no player rows.
    - Complexity: M. More data: no. Gameplay/replay: no.
11. **Add the ML readiness endpoints, or remove the page.**
    - Files: `main.py`, `MlReadinessPage.tsx`.
    - Complexity: S–M. More data: no. Gameplay/replay: no.
12. **Decide ns1/fp1/pit_window v2:** promote or formally drop, and document it.
    - Files: phase6 models, `next_stint.py`, `fresh_pace.py`.
    - Complexity: S. More data: yes. Gameplay/replay: replay.

### P2

13. **Opponent-aware pit costs** (undercut/overcut, traffic on rejoin).
    - Files: `strategy_sim.py`, `track_position.py`.
    - Complexity: L. More data: yes. Gameplay/replay: both.
14. **Weather forecast decoding plus a crossover model.**
    - Files: `parser.py`, `strategy_sim.py`.
    - Complexity: L. More data: yes (wet races). Gameplay: yes.
15. **Decode the remaining event codes** (CHQF, SEND, DRS) and the LapPositions packet.
    - Files: `parser.py`. Complexity: S. More data: no. Gameplay: yes.
16. **Strategy panel in the live UI.**
    - Files: `simulated.js`, `index.html`. Complexity: M. More data: no. Gameplay/replay: no.
17. **Radio heartbeat:** a status call every N quiet laps.
    - Files: `radio_importance.py`. Complexity: S. More data: no. Gameplay/replay: replay.

### P3

18. Docs and README refresh; add `joblib` to requirements; move to a lifespan handler; restrict CORS; remove the console `cls`; fix the dead code and `n_polls`. Complexity: S.
19. Frontend tests. Complexity: M.
20. Drop the unused schema tables. Complexity: S.
21. Gate `radio_grow` behind explicit opt-in (default off). Complexity: S.

---

## 15. Executive summary

1. **It is a complete, working pipeline.** Game UDP feeds FastAPI and TimescaleDB, then a separate live engineer process, then rule-based radio voiced from 1,220 locally assembled ElevenLabs clips, then a browser UI.
2. **The strongest parts are measured estimators,** not learned models: empirical-Bayes pit loss (MAE 2.10 s vs 2.91 s) and the isotonic pit-window calibration.
3. **The deployed Phase 4 Ridge is worse than "same as last lap"** on all three targets, yet still influences live decisions with overconfident, training-based confidence.
4. **Phase 5 v2 beats naive-last but is only marginally better than a stint average,** and its LORO is not a clean test.
5. **Strategy is a sound brute-force simulator,** but it ignores weather, opponents (no undercut/overcut) and the game's pit window.
6. **SC/VSC and red flags are handled,** but SC is one-shot, and normal decisions are suspended under SC.
7. **Radio is safe and conservative.** It never invents numbers and falls back cleanly. It can, however, stay silent for long stretches, and the window rule uses a hardcoded pit loss.
8. **Opponent data is collected extensively** but used only for rejoin estimates, red-flag simulation and gap calls.
9. **Testing is broad,** about 600 Backend tests, but **current results are UNKNOWN.** Some tests write to the real database, so they were not run during the audit.
10. **The top risks before submission:**
    - Uncommitted core code.
    - Raw-data retention at 180 days.
    - Missing migrations in compose.
    - Player-row loss on DB failure.
    - The broken ML readiness page.

    Fixing the P0 items is mostly small work and would make the bachelor submission defensible.
