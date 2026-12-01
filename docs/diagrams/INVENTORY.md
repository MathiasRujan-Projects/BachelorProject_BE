# Diagram & technical-documentation inventory (read-only)

**Prepared:** 2026-11-14 ~18:07 Europe/Paris, by the Grok Bot executor (planning only, nothing drawn).
**Pinned sources (the only evidence used):**

| Source | Ref | Note |
| --- | --- | --- |
| BE `Tiaszz-03/BachelorProject_BE` | `feature/race-engineer-baseline` @ **`287f2131c477`** (merge of PR #42, 2026-11-14 17:48 Europe/Paris) | Branch head at time of reading **= 287f213** (no drift). |
| FE `Tiaszz-03/BachelorProject_FE` | `feature/race-engineer-ui-baseline` @ **`45c0e8f8a92e`** (merge of FE PR #7, 2026-11-13 20:42 Europe/Paris) | |
| BE PR #40 "V2 live: voice turn + single playback authority" | head `cursor/v2-live` @ **`2e816d4859ea`**, base `cursor/v2-b-conversation` @ `c5f29f8b` | Open, not merged. 28 commits, 80 files, +18 139 / −96. |
| Shared box | `/workspace/pm/docs/project-management/`, `/workspace/pm/via-official/`, `/workspace/reports/` (read-only), `/workspace/v2/` | `/workspace/wave3/be` deliberately **not** used (stale snapshot). |

Access method: the repos are private and `git clone`/`gh` had no credentials on the box, so everything was read through the `cursor-github` connector (tree listings + file reads). Working copies of what was read are in `/workspace/diagrams/_src/` (trees, PR #40 file list/patches, copies of `docs/architecture/FULL ARCHITECTURE.md`, `main.py`, `docs/REPLAY.md`).

---

## 1. Existing diagrams

**Summary:** neither repo has a single diagram *file*: no `.puml`, `.plantuml`, `.mmd`, `.drawio`, and no diagram-like `.svg`/`.png` (the image files are track maps, tyre icons, team logos, car part icons, and `.glb` 3D models). All existing "diagrams" are **Mermaid blocks or ASCII art inside Markdown**.

Scope caveat: of 108 `.md` files at BE@287f213 (≈90 are short notes under `models/phase*/`), the top-level docs, `docs/`, and the architecture/sequence-type notes listed below were opened. Other `models/**` notes were **not** individually opened (GitHub code search does not index the non-default branch). A missed small ASCII sketch is therefore possible.

### 1.1 In the repositories

| # | Path (ref) | Format | Type | What it covers | Currency vs code |
| --- | --- | --- | --- | --- | --- |
| E1 | BE `README.md` §Architecture (287f213) | Mermaid `flowchart LR` | Architecture / authority data flow | Game → UDP 20777 → FastAPI → live snapshot → PostgreSQL / Frontend; completed-lap engineer → Phase 5 BOX/STAY_OUT and Phase 8 shadow; recorded radio → ElevenLabs-Radio clips; driver Right Ctrl → talkback → OpenAI transcription / ElevenLabs speech. | **Current** for V1 baseline. Has no V2 `engineer_v2`, `/talk`, or RadioAudioBus (PR #40/FE #8). Draft report §3.3 already says "redraw the README mermaid flowchart". |
| E2 | FE `README.md` §Architecture (45c0e8f8) | Mermaid `flowchart LR` | Architecture (FE-centric) | Game → Backend (UDP) → PostgreSQL; Backend →WebSocket→ Race control; →REST→ Analytics; Race control →clip plan→ radio render → WAV playback. | Current for ui-baseline. Simplified. No talkback/V2 bus. |
| E3 | BE `docs/architecture/FULL ARCHITECTURE.md` §1 (287f213) | ASCII block | System architecture + runtime processes | UDP listener thread → parser → TelemetryState / PgSink (Timescale hypertables + relational tables) / legacy MySQL; REST + `WS /ws` (0.1 s push); separate `live_race_engineer` process (1 s poll; refit models at session start; per-lap pipeline `lap_builder → feature_builder → race_state → Ridge → strategy_model → strategy_sim → pit_window → decision_engine → race_brief → radio_importance → radio_orchestrator`); FE (`/simulated_final/`, `race-radio.js`, `/analytics/`); ElevenLabs-Radio offline assets. | **Mostly current but dated 2026-11-10** (audit). Known staleness: (a) says ML-readiness routes are missing, but `main.py@287f213` now has `GET /session/{uid}/ml-readiness` and `GET /ml-readiness`; (b) refers to `database/docker-compose.yml` and Timescale SQL `00–11`, which are **not in the repo** (`docs/REPLAY.md` confirms only `schema_f1_telemetry_mysql.sql` is present); (c) describes `race-radio.js` push-to-talk as OpenAI Realtime/WebRTC, which PR #40 + FE #8 replace. |
| E4 | BE `docs/archive/validation/PHASE_3_VALIDATION.md` §Architecture | ASCII one-liner | Data flow | `lap + lap_feature → LapSnapshot → build_race_state(current, history<=L)` | Current (Phase 3 unchanged). |
| E5 | BE `docs/archive/validation/PHASE_4_VALIDATION.md` header | ASCII | Pipeline / data flow | `Race State (≤L) → ML Prediction Layer (Ridge/RF/HGB vs naive) → Decision Engine → Historical Replay` | Current as method description; metrics stale (7 races, 2026-09-21) per FULL ARCH §4. |
| E6 | BE `models/phase9/voice_talkback_v1/ARCHITECTURE.md` | ASCII | Sequence-like pipeline + module table | `PTT press → mic → release → STT → intent → telemetry query → response text → clip or ElevenLabs → audio arbiter`; modules `ptt, devices, capture, stt, intents, context, query, synth, arbiter, service`. | Current for V1 talkback. PR #40 changes `service.py` (+138) to forward to `/api/race-engineer/talk` when `F1_ENGINEER_V2_LIVE=1`. |
| E7 | BE `models/phase8/opponent_foundation_v1/OPPONENT_PIPELINE_ARCHITECTURE.md` | Text + tables (one inline arrow chain) | Data flow / table mapping | UDP → parser → TelemetryState + PgSink → `OpponentTracker` → `opponent_participant/lap/stint/result` (packets 4, 2+11, 11+8, 8); live-memory keys. | Current for Phase 8.0. References `database/11_opponent_telemetry.sql` (not in repo). |
| E8 | BE `models/phase7/personalization_lifecycle_v1/ARCHITECTURE.md` | Arrow chain in prose | Lifecycle (activity-like) | select races → validate → `fit_prior` → immutable model → registry → select for shadow → isolated prediction; live BOX activation blocked. | Current. |
| E9 | BE `models/phase9/voice_talkback_v1/PIT_AUDIO_SEQUENCE.md` | Numbered list | Sequence (audio order) | `PIT_002` then compound clip then MFD reminder in one WAV. | Current. |
| E10 | BE `docs/REPLAY.md` §Fidelity | Table (no diagram) | Test-architecture description | `raw_udp` / `reconstructed_udp` / `processed` fidelity modes, CLI, CI. | Current at 287f213; PR #40 edits it (+47/−2). |
| E11 | BE `database/schema_f1_telemetry_mysql.sql` | SQL DDL (not a diagram) | Schema | **Legacy MySQL** (`driver_inputs, tyre_data, strategy_data, race_state, car_motion, session_data, events, car_damage, participants`). | **Legacy**: MySQL sink is off by default (`F1_MYSQL_ENABLED`); the live store is TimescaleDB whose DDL is not in the repo. |
| E12 | PR #40 `docs/ENGINEER_V2.md`, `docs/V2_LIVE_TEST.md` (2e816d4) | Tables + numbered steps | Design options table; manual test procedure | Pre-race intro options; V2 live test steps 0–7 (health, one question/one speaker, critical preemption, Phase 5 authority, no-key fallback, latency/cost log, stage caps). | Branch-only (not on baseline). Best source for V2 sequence diagrams. |

### 1.2 On the shared box

| # | Path | Format | Type | What it covers | Currency / evidence weight |
| --- | --- | --- | --- | --- | --- |
| B1 | `/workspace/reports/process_report.md` §4.1 | Mermaid `gantt` | Schedule (planned PD vs actual vs current plan) | PD phases P1–P5; actual bridge prototype, data collection, validation, integration, waves, V2; M1–M8 milestones to 18 Dec. | Report Writer's draft (do not edit). Current as of today. |
| B2 | `/workspace/v2/live-fe-audit.md` Appendix | Mermaid `flowchart TB` | FE audio architecture, current vs target | `pollEngineer → speakIfRadio → audioChain / claimEvent`; `askText → WebRTC`; target `RadioAudioBus` priority queue. | Audit note (box only, not in Git). Superseded in part by FE #8. |
| B3 | `/workspace/v2/race-engineer-v2-audit.md` §1 | ASCII with file:line refs | Architecture map + V2 talkback path | UDP → parser → state → `/telemetry` → `live_race_engineer` → feed → browser; talkback `PTT → STT → understand → dispatch → answer_text → guard_phase5_quote → synth → AudioArbiter`. | Audit (box only). Useful cross-check, not primary evidence. |
| B4 | `/workspace/v2/live-be-audit.md` §6 | ASCII | Target V2 voice architecture | mic → STT → `ConversationLayer.reply(ValidatingLlm(OpenAiLlmProvider))` → `RadioArbiter.submit` → `VoiceOrchestrator` → one asset; critical preemption. | **Target** design. PR #40 implements most of it. Verify against PR #40 before drawing. |
| B5 | `/workspace/reports/sources/plant_and_go/` | PDF/PNG | Style reference (other project) | See DIAGRAM_PLAN.md §1 for the style summary. | Not evidence about this system. |
| B6 | `/workspace/reports/diagrams/fig01…fig11` (+ `fig04` `.puml`; PNG/SVG renders in progress) | Mermaid (+1 PlantUML) | F1 architecture, F2 UDP data flow, F3 logical ER, F4 use case, F5 pit-decision sequence, F6 V1 PTT sequence, F7 V2 live-turn sequence, F8 ML pipeline, F9 package view, F10 testing, F11 process timeline | Report Writer drafts created 18:06–18:08 during this task. Read-only here. Compared item by item in DIAGRAM_PLAN.md §4. |

No files in `/workspace/diagrams/` existed before this task. In `/workspace/reports/diagrams/`, `diagram_checklist.md` and `use_cases.md` were **not yet present** at ~18:08.

---

## 2. Actual architecture (evidence-cited)

### 2.1 Runtime processes and repos
- **Four cooperating processes, one machine** (BE `README.md` Quick start; `docs/architecture/FULL ARCHITECTURE.md` §1):
  1. **FastAPI API** `main.py` (uvicorn :8000). It owns the UDP listener, REST and WebSocket. `app = FastAPI(title="F1 2025 Telemetry Bridge")` (stale title).
  2. **Live race engineer** `python -m telemetry.live_race_engineer`. It polls `GET /telemetry` about every 1 s and writes `models/phase4/race_brief.json`, `live_messages.json`, `live_progress.json`, which the API serves (`docs/architecture/FULL ARCHITECTURE.md` §1 "Communication between processes goes through files and HTTP").
  3. **Voice talkback** `python -m telemetry.voice_talkback` (control server `127.0.0.1:8765`; `models/phase9/voice_talkback_v1/ARCHITECTURE.md`, `V1_BASELINE.md`).
  4. **TimescaleDB/PostgreSQL** (Docker, :5433, db `telemetry`). It is optional: `F1_PG_ENABLED=1` (BE `README.md`).
- **Frontend**: static server :5173 (`FE start-dev.ps1`). `/simulated_final/` is the live race control page (vanilla JS + three.js). `/analytics/` is the React 18 + Vite 6 + TypeScript + Recharts build from `analytics-dashboard/` (FE `README.md`).
- **ElevenLabs-Radio**: a separate repo holding the recorded clip library. `telemetry/radio_clips.py` imports `RadioEngine` in-process (`docs/architecture/FULL ARCHITECTURE.md` §1, §7).

### 2.2 Backend modules (BE@287f213, `telemetry/`)
- **Ingestion:** `udp_listener.py`, `parser.py` (2025/2026 auto-detect), `state.py`, `pg_sink.py`/`pg_pool.py`, `mysql_sink.py` (legacy), `opponent_telemetry.py`, `session_lifecycle.py`, `track_status.py`, `weather_snapshot.py`, `replay/capture.py`.
- **Derivation:** `lap_builder.py`, `feature_builder.py`, `feature_validator.py`, `race_state.py`, `stint_timeline.py`.
- **ML/estimators:** `ml_models.py` (Phase 4 Ridge/RF/HGB), `residual_models.py`, `strategy_model.py` (Phase 5 stint model), `pit_loss.py`, `pit_window.py`, `next_stint.py`, `fresh_pace.py`, `overtake_model.py`, `real_pit_cost.py`, `sc_pit_loss.py`, `personalized_ml.py`, `driver_dna.py`, `driver_parameter_model.py`, `driver_model_lifecycle.py`.
- **Strategy/decision:** `strategy_sim.py`, `decision_engine.py`, `sc_strategy.py`, `red_flag_strategy.py`, `track_position.py`, `strategy_planner.py`/`prerace_strategy.py` (Phase 10, non-operational), `shadow_undercut.py`, `opponent_strategy_shadow.py`, `pit_rejoin_shadow.py`, `weather_strategy_shadow.py`, `shadow_strategy_worker.py`.
- **Live orchestration:** `live_race_engineer.py` (84 KB, `LiveOrchestrator.tick`), `race_brief.py`, `live_message_feed.py`, `live_diagnostics.py`, `snapshot_recorder.py`.
- **Radio/voice:** `radio_importance.py`, `radio_orchestrator.py` (GPT-4.1-mini planner or rules), `radio_clips.py`, `radio_delivery.py`, `radio_voice.py`, `radio_grow.py`, `pit_window_radio.py`, `battle_radio.py`, `phase9_radio.py`, `race_engineer_message.py`, `race_engineer_prompt.txt`; package `voice_talkback/` (`ptt, capture, devices, stt, intents, understand, dispatch, query, context, synth, arbiter, audio_bus, lease, service, …` plus `v2/{contract,orchestrator,tools}.py`).
- **Replay/test platform:** `telemetry/replay/` (`contract.py` frozen, `harness, player, reconstruct, processed, export_db, assertions, report, clock`), `tests/replay/{scenarios,real_scenarios,baselines,real}`, CI `.github/workflows/replay.yml`.

### 2.3 UDP telemetry ingestion path
`F1 26 → UDP :20777 → UdpTelemetryListener` (daemon thread, `recvfrom(4096)`, 0.5 s timeout, packet id at byte 6) `→ parser.parse_f1_packet → TelemetryState.update` (in-memory, locked, deep copy on read) `→ PgSink.offer` (queue of 8 000, flush every 50 ms or 250 rows, drop-oldest) and optionally `mysql_sink`. Clients read it through `GET /telemetry` or through `WS /ws`, which pushes `get_latest()` every 0.1 s. Sources: `main.py@287f213` (`udp_listener = UdpTelemetryListener(... port=20777, mysql_sink, pg_sink)`, `@app.websocket("/ws")`); `docs/architecture/FULL ARCHITECTURE.md` §1–3; `/workspace/v2/race-engineer-v2-audit.md` §1 (file:line cross-check). The packet→table mapping is in `docs/architecture/FULL ARCHITECTURE.md` §2: packets 0–8, 10–13 and 16 are decoded; 9, 14 and 15 are not, although Phase 8.0 added a packet 15 decoder (`OPPONENT_PIPELINE_ARCHITECTURE.md`). Optional raw capture: `POST /api/recording/start|stop` writes `recordings/<ts>_<uid>/capture.f1udp` (`docs/REPLAY.md`).

### 2.4 Persistence
- **TimescaleDB 2.22 / PG 17.** Hypertables: `driver_input, tyre_state, strategy_state, race_state, car_motion, car_damage, session_condition, session_event`. Relational tables: `session, track, session_participant, car_setup, tyre_set, lap, lap_feature`, plus `opponent_participant/lap/stint/result` and the view `all_car_lap`. Defined but never written: `recommendations, session_summary, setup_adjust, team, driver`. Source: `docs/architecture/FULL ARCHITECTURE.md` §1, §3; `OPPONENT_PIPELINE_ARCHITECTURE.md`.
- **The DDL is not in the repository.** `docs/REPLAY.md`: "The Timescale SQL files are not in the repo. `database/` contains `schema_f1_telemetry_mysql.sql` only." Any ER diagram must be reconstructed from `pg_sink.py`, `telemetry/replay/export_db.py`, `scripts/replay_db/sanitize_schema.py`, or a schema dump that Mathias takes from Docker.
- **No ORM.** Access is raw SQL through `psycopg` (BE `README.md` Technology table: "psycopg PostgreSQL client"). The sink code itself was not opened.
- File-based state: `models/phase4/race_brief.json`, `live_messages.json`, `models/phase7/engineer_preferences.json`, `logs/voice_talkback/*.jsonl`, `logs/engineer_v2/` (PR #40).

### 2.5 ML prediction pipeline (Phase 2.1 → 4)
`race_state (raw) → lap_builder → lap → feature_builder → lap_feature → race_state.build_race_state (race_state_v1, in memory) → ml_models` (Ridge `phase4_v1`, median impute + StandardScaler, α=1; RF/HGB comparison only; naive baselines) `→ decision_engine` (PUSH/MANAGE_TYRES/MANAGE_FUEL scoring). Sources: `docs/archive/validation/PHASE_2_1_VALIDATION.md` (7 sessions, 401 laps, 0 leakage mismatches); `docs/archive/validation/PHASE_3_VALIDATION.md` (green-lap rule, schema); `docs/archive/validation/PHASE_4_VALIDATION.md` (features, targets, LORO); `docs/architecture/FULL ARCHITECTURE.md` §4 (Ridge loses to naive-previous on all three targets: 1 697 vs 864 ms lap time; the live model is refit from the DB at session start, so its live accuracy is UNKNOWN). Later evaluation artefacts: `models/phase4/eval_*_2026-11-10/`.

### 2.6 Tyre degradation
Phase 5 `phase5_v2` stint model: anchor + slope × tyre age + 30 ms/kg fuel, with a Ridge slope prior, refit live (`telemetry/strategy_model.py`; `models/phase5/metrics.json`, 15 LORO folds; `docs/architecture/FULL ARCHITECTURE.md` §4: 713 vs 722 ms at one lap ahead against the stint average). Feasibility work is in `docs/experiments/tyre-deg/tyre_deg_feasibility.ipynb`. The wear cliff is assumed at 70 % (`docs/architecture/FULL ARCHITECTURE.md` §5).

### 2.7 Phase 5 pit strategy (sole BOX/STAY_OUT authority)
On each completed lap, `strategy_for` builds a Phase 5 forecast, then `strategy_sim` (`phase5_sim_v4`) enumerates 0–2 stops × compounds. The cost is lap sum + fuel + `pit_loss_v1` (empirical-Bayes per circuit) + damage + wing repair + wear penalty. `_rule_ok` enforces two dry compounds. `pit_window.decide` then applies the v1 isotonic threshold (1 311 ms) and hysteresis, and `decision_engine` turns `box_now_vs_stay_s` into BOX or STAY_OUT. SC/VSC are handled by `sc_strategy` (one-shot); red flags by `red_flag_strategy` (Monte Carlo, 300 restarts). Sources: `docs/architecture/FULL ARCHITECTURE.md` §5–6; `AGENTS.md` ("Phase 5 is the only BOX / STAY_OUT authority"); BE `README.md` Layer table.

### 2.8 Opponent analysis (Phase 8, shadow only)
All-car live keys (`cars_progress`, `cars_compounds`, …) and persisted `opponent_*` tables (`OPPONENT_PIPELINE_ARCHITECTURE.md`). Actual use: rejoin estimate (`track_position`, others-pit share 0.45), red-flag Monte Carlo + `overtake_model`, and gap radio. Shadow outputs: `shadow_undercut.py`, `opponent_strategy_shadow.py`, `pit_rejoin_shadow.py` → `logs/live_validation/session_<uid>/shadow_strategy.jsonl`. These are not radio commands (`AGENTS.md`; `docs/architecture/FULL ARCHITECTURE.md` §8; README Layer table).

### 2.9 Radio, OpenAI, ElevenLabs, push-to-talk (V1 on baseline)
- **Automatic radio:** `race_brief.plan_radio → radio_importance.select_call` (score ≥ 4) `→ radio_orchestrator` (GPT-4.1-mini clip *selection*, or rules) `→ live_messages.json`. The browser `race-radio.js` then claims via `/api/radio/event`/`claim`, renders through `POST /api/radio/render` (WAV assembled from ElevenLabs-Radio clips) and watches `GET /api/radio/owner` generation to pause (FE `race-radio.js@45c0e8f8`; `docs/architecture/FULL ARCHITECTURE.md` §7).
- **OpenAI:** STT through `gpt-4o-mini-transcribe` when faster-whisper is absent (BE `README.md`; `V1_BASELINE.md`); optional rephrasing for `/api/race-engineer/ask`; on baseline, `race-radio.js` still contains an OpenAI Realtime/WebRTC session (`sayVerbatim`, `handleTool` fetching `/api/race-engineer/brief`).
- **ElevenLabs:** `eleven_v4` for dynamic lines plus the prerecorded clip library (BE `README.md`). `POST /api/radio/speak` exists on baseline (`main.py`).
- **Push-to-talk:** Right Ctrl by default; a wheel button is bound from the Analytics Profile page → `/api/talkback/register/*` → voice process (FE `client.ts`; BE `README.md`).

### 2.10 Race Engineer V2
- **On baseline 287f213:** only the earlier V2 scaffold, `telemetry/voice_talkback/v2/{contract,orchestrator,tools}.py` with tests `test_conversation_v2.py` and `test_v2_tools.py`. It is selected by `race_engineer_conversation_version`, and "V2 calls the same grounded answer" (`V1_BASELINE.md` §V2 boundary). **No `telemetry/engineer_v2/` package exists on baseline.**
- **On PR #40 head 2e816d4** (stack #34 → #36 → #38/#39/#41 → #40): package `telemetry/engineer_v2/` with `contract, context, conversation (ConversationLayer), llm (FakeLlm, ValidatingLlm, LlmProvider), llm_openai (OpenAiLlmProvider), model_facts, memory (ConversationMemory), proposals, intro (PreRaceIntro), policy, arbiter (RadioArbiter), voice_orchestrator, turn (LiveTurn), tts_log, cli`. New API routes are `POST /api/race-engineer/talk` and `POST /api/race-engineer/ptt`. `/api/radio/speak` now uses `InstrumentedRadioSynthesizer` with a 2 s talkback cap and 409 `interrupted`/`stale`. `/realtime/connect` returns 410 when `F1_ENGINEER_V2_LIVE=1`. `voice_talkback/service.py` forwards transcripts to `/talk`. Docs: `docs/ENGINEER_V2.md`, `docs/V2_LIVE_TEST.md`. Source: PR #40 body and file list.
- **FE pair:** FE PR #8 (`cursor/v2-live-audio-b96c`) RadioAudioBus, the single player (PROJECT_STATUS; PR #40 body §Frontend).
- **Stability of PR #40 (read-only judgement):** opened 2026-11-14 17:35 and last updated 17:56 Europe/Paris. Mergeable state is `clean`, with 0 reviews and 0 comments. Reported tests: V2+voice 182/182; safe regression 1597 ran / 1557 passed / 0 failed / 40 skipped (PR body, fakes only). CI status on the head was not readable with the available tools. **It is not live-validated.** `docs/V2_LIVE_TEST.md` is the pending manual test (M1, 22–25 Nov). The public API surface (`/talk`, `/ptt`, `/radio/speak` caps, feed-row fields) and the module boundaries look settled. Timing caps, intro behaviour and the FE/BE contract notes (e.g. `linePriority` ignores `priority`) could still change after the live test.

### 2.11 Frontend structure and BE↔FE communication
- `simulated_final/` (`index.html`, `simulated.js`, `car3d.js`, `pit-strategy.js`) plus root `race-radio.js` (+ `race-radio.test.js`). Analytics: `App.tsx → AppShell/ViewNav →` pages `AnalyticsDashboard, SessionsPage, LapCompare/ChaseMap, MlReadinessPage, ProfilePage (RadioSettings, PersonalizedDriverModelPanel), PreRaceStrategyPage (strategy/*), RaceEngineerStatus`, hooks `use*`, and `api/client.ts`.
- **Transport:** `WS /ws` provides the 10 Hz live snapshot for race control. REST serves analytics (`/sessions`, `/session/{uid}/{driver-inputs|tyre-data|strategy-data|race-state|race-events|car-motion|summary|meta|ml-readiness}`, `/ml-readiness`), profile and models (`/api/profile/**`), pre-race planner (`/api/race-engineer/prerace/**`), talkback settings (`/api/talkback/**`), and radio (`/api/race-engineer/messages|brief|ask`, `/api/radio/render|claim|release|owner|event|playback|speak`). Sources: `main.py@287f213` route list (≈90 routes) and FE `analytics-dashboard/src/api/client.ts`. The browser never calls ElevenLabs directly (FE `README.md`).

---

## 3. Feature status (buckets as defined in `/workspace/pm/docs/project-management/README.md`)

Bucket order in that README: Planned → Implemented → Automated-tested → **Fully integrated** (merged into the integration branch and wired end to end) → **Live-validated** (real F1 26 session evidence). One bucket per row, the highest one the evidence supports.

| Feature | Bucket | Evidence |
| --- | --- | --- |
| UDP ingestion + parser (2025/2026) | **Fully integrated** *(Live-validated candidate, see note)* | Code on baseline; `tests/test_parser.py`, replay `s6_udp_smoke`; PROJECT_STATUS row "UDP telemetry". Note: `docs/archive/validation/PHASE_2_1_VALIDATION.md` analyses 7 real recorded sessions (401 laps) and FULL ARCH cites 15+ races in the DB, which shows ingestion worked against the real game. PROJECT_STATUS still withholds Live-validated ("no cited real-session evidence"). **Project Director to decide.** |
| Persistence (TimescaleDB via pg_sink) | **Fully integrated** (optional, `F1_PG_ENABLED`) | `main.py` wiring; `tests/test_pg_sink.py`; known defects: migrations 09–11 not in compose and player rows lost on flush failure (`docs/architecture/FULL ARCHITECTURE.md` §3, §12). DDL not in repo. |
| Lap/feature derivation + race state | **Fully integrated** | `docs/archive/validation/PHASE_2_1_VALIDATION.md`, `docs/archive/validation/PHASE_3_VALIDATION.md`; `test_lap_builder`, `test_feature_builder`, `test_race_state` (some write the real DB, `docs/architecture/FULL ARCHITECTURE.md` §10). |
| ML predictions (Phase 4 Ridge) | **Fully integrated** | PROJECT_STATUS; `test_ml_models.py`; caveat: underperforms naive (`docs/architecture/FULL ARCHITECTURE.md` §4). |
| Tyre degradation (Phase 5 stint model) | **Fully integrated** | PROJECT_STATUS; `models/phase5/metrics.json`; `test_strategy_model.py`. |
| Phase 5 pit strategy | **Fully integrated** | PROJECT_STATUS; `test_strategy_sim.py`, `test_pit_window.py`, `test_decision_engine.py`, `test_strategy_live.py`; replay `s3_pit_stop`, `r5–r7` real pit scenarios. Not Live-validated (PROJECT_STATUS). |
| SC/VSC & red-flag strategy | **Fully integrated** | `test_sc_strategy.py`, `test_red_flag_strategy.py`; replay `s1`, `r1–r4`. SC handling is one-shot (`docs/architecture/FULL ARCHITECTURE.md` §6). |
| Opponent analysis (Phase 8 shadow) | **Fully integrated** (shadow only) | PROJECT_STATUS; `test_opponent_foundation.py`, `test_opponent_telemetry.py`, `test_shadow_undercut.py`, `test_shadow_strategy.py`. |
| Driver DNA / personalised model (Phase 7) | **Fully integrated** (shadow; activation blocked) | `models/phase7/**`; `test_driver_dna.py`, `test_driver_model_lifecycle.py`, `test_personalized_ml.py`; FE Profile page. *(Not in PROJECT_STATUS; bucket inferred from code and tests on baseline.)* |
| Pre-race planner (Phase 10) | **Fully integrated** (non-operational, `operational_promoted=false`) | `strategy_planner.py`, `prerace_strategy.py`; `test_strategy_planner.py`, `test_phase10.py`; FE `PreRaceStrategyPage`. *(Inferred; not in PROJECT_STATUS.)* |
| Automatic radio (rules + recorded clips, GPT clip planner) | **Fully integrated** | PROJECT_STATUS "Radio logic"; `test_radio*.py`, `test_radio_orchestrator.py`, `test_radio_delivery.py`. |
| OpenAI conversation — V1 STT / ask | **Fully integrated** | PROJECT_STATUS; `test_voice_talkback.py`, `test_talkback_*`. README lists live-mic limitations. |
| OpenAI conversation — V2 LLM provider | **Automated-tested** | PR #39 → merged into PR #40; `test_engineer_v2_llm_openai.py`; stubbed `urlopen`, no paid call. |
| ElevenLabs TTS — V1 clips + dynamic | **Fully integrated** | PROJECT_STATUS; `radio_voice.py`, Phase 9 pack. |
| ElevenLabs TTS — V2 instrumented speak | **Automated-tested** | PR #40 (`tts_log.py`, `test_engineer_v2_tts_log.py`). |
| Push-to-talk (desktop, Right Ctrl/wheel) | **Fully integrated** | PROJECT_STATUS; `test_ptt_controls.py`. Wheel binding untested on hardware (README). |
| PTT/talkback UI + RadioAudioBus (FE) | **Automated-tested** | FE PR #8, 22/22 `node --test race-radio.test.js` (PROJECT_STATUS). |
| **Race Engineer V2 (live voice turn)** | **Automated-tested** | PR #40: 182/182 V2 tests; 1597/1557/0/40 safe regression (PR body). Not merged. **Not Live-validated** (EVIDENCE_INDEX "Live testing evidence: None"). |
| V2 memory & proposals (P5) | **Automated-tested** | Merged into PR #40 from PR #41 (`memory.py`, `proposals.py`, tests). PROJECT_STATUS still says Planned, so it **lags** here. |
| V2 proactive radio (P6) | **Planned** (policy/arbiter foundation Automated-tested in #33/#40) | PROJECT_STATUS. |
| Replay platform + CI | **Fully integrated** | `telemetry/replay/`, `docs/REPLAY.md`, `replay.yml`; PROJECT_STATUS. |
| Live race-control UI | **Fully integrated** | FE ui-baseline; no strategy panel (`docs/architecture/FULL ARCHITECTURE.md` §9). |
| Analytics dashboard | **Fully integrated** | FE ui-baseline. ML-readiness routes **now exist** in `main.py@287f213` (FULL ARCH §9 "broken page" claim is stale; not re-tested). No FE test script. |

Nothing is Live-validated on cited evidence.

---

## 4. VIA rules relevant to diagrams (from `VIA_COMPLIANCE.md` and the official guidelines/templates)
- **No official rule on diagrams, UML notation, figure numbering, captions, list of figures, or placement.** The guidelines and templates contain none. `VIA_COMPLIANCE.md` line 117: "No Appendix heading, no list of figures/tables …" is present in the template.
- **Results must be supported by artefacts:** "support the results with data, drawings, programs, models, constructions, plans, or similar materials" (PR-GL §3 Results, pp. 4–5; `VIA_COMPLIANCE.md` line 49). The compliance note adds: "Distinguish implemented, tested, live-validated and still-planned features; planned work is not a result." **Implication:** every diagram must carry its status, and planned or V2-not-live elements must be visibly marked.
- **Main Section flexibility:** sub-chapters may be added and numbering changed (PR-TPL; `VIA_COMPLIANCE.md` line 162), so §3.x figure numbering is free.
- **Appendices and attachments are unspecified.** Confirm with the supervisor (`VIA_COMPLIANCE.md` lines 180–181) before moving large diagrams (full ER, full route list) to an appendix.
- **Programme-specific Main Section requirements** come from the supervisor and course description (PR-GL §3 p. 4; `VIA_COMPLIANCE.md` line 185). Ask whether UML is expected.
- **APA referencing** applies to any reused or adapted figure, e.g. EA's UDP spec (PR-GL §6; PO-GL §8). Third-party IP (EA telemetry protocol text) is unspecified, so confirm with the supervisor (`VIA_COMPLIANCE.md` line 190).
- **Process Report schedule:** PO-GL asks for the time schedule. The Gantt belongs in Process Report Ch. 4 (§4.1 already has a Mermaid draft).

---

## 5. Could not access / limits
- `git clone` / `gh` had no GitHub credentials on the box. Everything came through the connector instead (complete for what was needed).
- Not every `models/**/*.md` was opened (see §1 caveat). GitHub code search does not index these branches.
- PR #40 CI check runs were not readable with the connector tools available. Test numbers come from the PR body.
- Timescale DDL is not in the repo, so the ER content in §2.4 comes from `docs/architecture/FULL ARCHITECTURE.md`, not from SQL.
- The Report Writer's Mermaid drafts appeared at ~18:06 and were compared (DIAGRAM_PLAN.md §4). `diagram_checklist.md` and `use_cases.md` were not present yet, so the checklist itself was not compared.
- Box `PROJECT_STATUS.md` (11 087 B, synced against `88546d9`) differs in size from the repo copy at 287f213 (12 672 B). The repo copy was not diffed.
