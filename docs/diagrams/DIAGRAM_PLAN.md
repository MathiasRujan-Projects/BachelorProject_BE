# Diagram plan: Project Report (+ Process Report)

**Status:** Round 2 in progress (drawing). Plan prepared 2026-11-14 ~18:07; approved by the Project Director with conditions; updated 2026-11-14 ~18:25 (Europe/Paris). See **§0** for progress, provisional figure numbers and the reconciliation with the Report Writer's checklist. Round-1 version kept at `_src/DIAGRAM_PLAN.round1.bak.md`.
**Evidence base (only these):** BE `feature/race-engineer-baseline` @ `287f213` (= branch head), FE `feature/race-engineer-ui-baseline` @ `45c0e8f8`, BE PR #40 @ `2e816d4` (+ FE PR #8 as referenced by PROJECT_STATUS and the PR #40 body). Box PM docs are used for status. `/workspace/wave3/be` is excluded. Full evidence: `INVENTORY.md`.
**Target sections:** Project Report §3 Main Section 3.1–3.16 as drafted in `/workspace/reports/project_report.md`; Process Report Ch. 4. *All target sections are to be confirmed with the Report Writer.*

---

## 0. Progress, figure numbers and reconciliation (Round 2)

**Tooling:** PlantUML 1.2026.10 + Adoptium JRE 21 in `tools/` (wrapper `tools/puml`, `PLANTUML_LIMIT_SIZE=16384`). Round 1–4 used `!pragma layout smetana` because apt could not install Graphviz; since Round 5 Graphviz `dot` 14.1.2 comes from conda-forge via micromamba in `tools/mamba/env` and the wrapper passes `-DGRAPHVIZ_DOT` (see HANDOFF.md). Shared skin: `style/plantandgo.skin.puml` (yellow `#FFFF99` use cases/classes/components, coloured actor heads, green notes, `<<AT>>` dashed, `<<planned>>`/`<<shadow>>` grey, `<<pending>>` dotted; Liberation Sans; `skinparam dpi 150`). Checked against Plant & Go `usecase-1.png` and `Project_Process_Report.pdf` pp.14/18.
**Layout:** `src/*.puml` → `export/png/*.png` (150 dpi) and `export/svg/*.svg`; evidence per diagram in `notes/Dxx_notes.md`.

### 0.1 Provisional figure numbers (agreed with Report Writer; all provisional)
| ID | Section | Fig | Replaces | Status of drawing | Status labels used | Agent time |
|---|---|---|---|---|---|---|
| D01 Component view | §3.3 | **3.1** | RW fig01 | **Drawn** | UDP = "Live data captured (recorded real sessions)"; rest status per PM | ≈ 25 min |
| D03 Use cases | §3.2 | **3.4** | RW fig04 | **Drawn** (from RW F4 `.puml`) | markers verbatim from `use_cases.md`; UC10 status per PM; UC11 pending verification | ≈ 15 min |
| D05 Packet → table | §3.5 | **3.3** | (compact companion to RW F2/F3) | **Drawn** + table version in notes | UDP = "Live data captured (recorded real sessions)"; tables "from writer code, DDL unverified" | ≈ 15 min |
| D02 Authority / layers | §3.9 | **3.6** | – (new) | **Drawn** | V2 = "Automated-tested (PR #40, not yet integrated)"; rest status per PM | ≈ 20 min |
| D08 Pit-decision activity | §3.9 | **3.7** | – (new; complements RW F5 sequence) | **Drawn** | status per PM | ≈ 25 min |
| D10 V2 component | §3.13 | **3.11** | – (new) | **Draft drawn**, header "Draft – to be frozen after M1 live test" | "Automated-tested (PR #40, not yet integrated)"; policy live = Planned | ≈ 20 min |
| D06 ER diagram | – | – | – | **Blocked** until a Timescale schema dump exists | – | – |
| D04, D07, D09 | – | – | – | **Dropped** (covered by RW F2, F8, F5) | – | – |
| D18 Domain model | §3.2 | **3.2** (provisional; RW renumbers) | – (new; approved by PD) | **Drawn** (15 classes + Driver actor) | DriverProposal «AT» = "Automated-tested (PR #40, not yet integrated)"; rest status per PM | ≈ 25 min |

Order followed: D01 → D02 → D03 → D05 → D08 → D10 draft, then D18 (Round 3, approved by PD). No diagram exceeded the ≈ 3 h budget.

**Round 3 (2026-11-14 ~18:30):** D18 drawn (`src/D18_domain_model.puml`, `notes/D18_notes.md`); no candidate entity dropped, Participant and RaceEvent are merges (see notes). D01 corrected: Phase 5 now reads "sole authority for optional BOX/STAY_OUT" and a separate "Safety BOX paths" component was added; D01 PNG/SVG re-exported.

### 0.2 Reconciliation with `/workspace/reports/diagram_checklist.md` (read-only)
| Checklist row | Our plan | Result |
|---|---|---|
| 1 System architecture F1 (§3.3) | D01 | **Aligned**: D01 replaces fig01 as Fig 3.1. |
| 2 UDP data flow F2 (§3.4–3.5) | D05 (+ dropped D04) | **Complementary**: F2 stays for the flow; D05 is the compact packet→table map (Fig 3.3). Fig numbering of F2 (README "3.2") to confirm with RW. |
| 3 ERD F3 (§3.5 → Appendix) | D06 | **Aligned**: both provisional/blocked on DDL (Q1). D05 replaces F3's "3.3" slot in the main text; F3 → appendix. **Numbering conflict**: RW README gives F3 "Fig 3.3"; agreed table gives D05 Fig 3.3. |
| 4 Use case F4 (§3.2.2) | D03 | **Aligned**, D03 replaces fig04 as Fig 3.4. Adds Phase 7 (UC10) and Phase 10 (UC11, pending layer), which `use_cases.md` does not have. |
| 5 Fully dressed UCs | – | RW owns; UC10/UC11 descriptions missing there. |
| 6 Sequence pit decision F5 (§3.9) | D08 (activity) + D02 | **Complementary**: F5 = interaction, D08 = behaviour/decision logic, D02 = authority. RW README numbers F5 "3.5"; agreed numbers put D02/D08 at 3.6/3.7 → **RW's F6 (3.6) and F7 (3.7) numbers collide**; RW must renumber. |
| 7 Sequence V1 PTT F6 (§3.12) | D13 (not scheduled) | RW keeps F6. Q3 now answered (llm_intent optional fallback) → F6 should gain an optional `llm_intent` step, as D01 shows. |
| 8 Sequence V2 F7 (§3.13) | D10/D11 | **Complementary**: D10 component draft (Fig 3.11) + RW F7 sequence; both frozen after M1. |
| 9 ML pipeline F8 | D07 dropped | Aligned (F8 covers it). |
| 10 Testing F10 | D15 | RW F10 covers it; D15 not scheduled. |
| 11 Package view F9 (Appendix) | D18 (class) dropped earlier | **Conflict on domain model**, see §0.3. |
| 13 "Domain model – Skip (duplicates F3)" | – | **Overridden** by PM: VIA IT-BPR2 objectives name domain models / object analysis (`/workspace/pm/via-official/web/Software_Engineering_2024-26-08-2024.txt`, Appendix 2). |
| 15 Class diagrams – Skip | D18 | D18 is proposed as a domain model, not a code class diagram. |
| 17 Activity diagram – Skip | D08 | **Conflict**: checklist skips activity diagrams; PM requires ≥1 behaviour diagram → D08 kept (Fig 3.7). |

Other conflicts found:
- RW README F1: "FE Realtime was removed in FE #7/#8" — not true at the baselines: BE @287f213 `main.py` l.936 `/api/race-engineer/realtime/connect`, FE @45c0e8f `race-radio.js` WebRTC code. D01 shows Realtime as an optional dashed path (Q8).
- RW F4 `.puml` shortens markers (e.g. UC2 "[I]") while `use_cases.md` says "I + AT"; D03 follows `use_cases.md`.
- Q13 (Phase 10 exposure) is partly answerable from code: `main.py` l.519–693 has `/api/race-engineer/prerace/**` routes returning `operational_promoted: False`, and FE has `PreRaceStrategyPage`.
- Audit `docs/architecture/FULL ARCHITECTURE.md` §1 says live predictions use Ridge; `decision_engine.py` @287f213 (`phase4_de_v4`) uses naive baselines for live mode scores (Ridge = diagnostics).
- "Phase 5 is the only pit-call authority" needs qualifying: in-lap damage repair BOX and critical-tyre degraded-mode BOX exist (shown in D02 as safety paths).

### 0.3 D18 decision: re-added as a **domain model** (approved by PD; drawn in Round 3)
RW F9 (`fig09_package_view.mmd`) is a **module/package view** of `telemetry/` (subsystems grouped by responsibility, no classes, attributes or associations). RW F3 is a **logical data model** of database tables. Neither is a domain/object model, so the VIA object-analysis objective is not covered. **D18 is therefore added back**:
- **Type:** UML class diagram, conceptual (domain) level, Plant & Go Fig 3.3.1 style (yellow classes, `<<actor>>` orange boxes, verb labels with ▶, green notes).
- **Candidate entities, each to be traced to code @287f213:** Session (`session_uid`, track, total laps; `race_state`/`session`), Track, Car / Participant (player vs opponent; `session_participant`, `opponent_participant`), Lap (`LapSnapshot`, `lap`), Stint (`stint_id`, compound), CarTelemetrySample (`driver_input`), TyreState (`tyre_state`, wear), CarDamage, TyreSet (packet 12), RaceEvent / TrackEvent (`session_event`, `TrackEvent`), StrategyPlan (`strategy_sim.Plan`, stops, compounds, total_ms), PitWindowDecision (call, reason, window, target lap), EngineerDecision (`decision_engine` action, reason, confidence, box_source), RadioMessage (live feed row: kind, priority, event_id), Driver `<<actor>>`, DriverProfile (Phase 7 `driver_dna`), DriverProposal (V2, `adopted_by_strategy=false`, dashed/AT).
- **Placement:** §3.2 (analysis, after use cases), provisional, number TBC with RW.
- **Effort:** M (≈ 3 h), next round after PM approval.

---

## 1. Style reference: Plant & Go (`/workspace/reports/sources/plant_and_go/`)

Diagrams found in the Plant & Go Project/Process report (`Project_Process_Report.pdf`, 200 pp., Google Docs export; `usecase-1.png`):

| P&G figure | Type | Notation / look |
| --- | --- | --- |
| Fig 3.2.1 Use Case Diagram (`usecase-1.png`) | UML use case | Stick-figure actors with **coloured heads** (one colour per actor); **pale-yellow ellipses** with bold black text; plain rectangle system boundary with no title; association lines **coloured per actor**; no include/extend. |
| Fig 3.3.1 Domain Model | UML class (domain) | **Yellow class boxes** (name compartment bold + attributes), **orange `<<actor>>` stereotype boxes**, multiplicities and verb labels with ▶ direction arrows, **green notes** with dashed anchors, composition diamonds. |
| Fig 4.1.1 Architecture diagram | Informal deployment/architecture | Icons (DB, cloud, device) plus labelled arrows (REST, MQTT). |
| Fig 4.1.2 Project setup | Container/deployment | Docker-style boxes per service. |
| Fig 4.1.3 Component communication | UML sequence | **Coloured lifeline heads** per component, actor icon at left, **numbered messages** ("1. AddPlantPot", "2. POST /environments/…"), dashed return arrows, **pink notes carrying JSON payloads**. |
| Fig 4.2.1 Entity Class Diagram; 4.2.2–4.2.4 collections | UML class + JSON screenshots | Yellow boxes; DB documents shown as code screenshots. |
| Fig 4.3.1–4.3.5 | UML package / layer / association / flow | Coloured packages (yellow/green/blue), layered overview. |
| Fig 4.4.1–4.4.2 | Backend class diagram, package structure | Same yellow UML style. |
| Fig 4.5.4 | Component hierarchy (React) | Tree of UI components. |
| Fig 6.x | CI/CD pipeline screenshots | Screenshots, not drawn. |

**Conventions to copy:**
1. **Caption** centred **below** the figure: bold label + italic title, `Figure <chapter>.<section>.<n>. <Title>` (e.g. "**Figure 3.3.1.** *Domain Model*"). Numbering is per (sub)section.
2. Every figure is **referenced in the text before or after it** ("as illustrated in Figure 4.1.1") and followed by a short explanatory paragraph.
3. **UML look:** Astah-style (the team listed "Astah" as a skill, and `Workflow.drawio` also appears). Yellow classes/ellipses, orange stereotyped actors, green notes, colour-coded actors and lifelines, white background, black text, Arial-like sans-serif.
4. Section structure: Use Cases (3.2) → Domain Model (3.3) → Architecture (4.1) → Database (4.2) → per-module design (4.3–4.5), i.e. **analysis diagrams first, then design diagrams**.

**Tool recommendation (to confirm with Mathias):** PlantUML with a shared skin file (yellow `#FEFECE`-style classes, coloured actors and participants, `autonumber`, pink/green notes) reproduces the Astah look as text that can be put under version control. Mermaid is acceptable for flowcharts and the Gantt, but cannot colour individual actors in a use case diagram well. Export to PNG/SVG at ≥150 dpi for Word.

**Extra convention for this project (from VIA_COMPLIANCE):** the official docs set no diagram rules, but results must "distinguish implemented, tested, live-validated and still-planned features". Proposed legend: solid = Fully integrated on baseline; dashed outline = Automated-tested on an open PR (V2); grey/italic = Planned; a ⚑ marker where only Phase 5 may issue BOX/STAY_OUT. The status line goes in the caption or a note, e.g. "*Status: Automated-tested (PR #40), not live-validated.*"

---

## 2. Prioritised diagram list

Ordering rule (from the Project Director): (1) diagrams that support the Project Report Main Section and the V2 story come first; (2) stable parts (UDP ingestion, ML pipeline, Phase 5 pit strategy) are scheduled early; (3) V2 *sequence* diagrams wait for the V2 live test (M1, 22–25 Nov). V2 *structure* (component) is drafted now and frozen after that test.

Effort: S ≈ 1–2 h, M ≈ 3–5 h, L ≈ 6–10 h (including verification against code and one review loop).

| Prio | ID | Type | What it shows | Source of truth | Target section *(to confirm with Report Writer)* | Status bucket of content | Exists? | Effort | Schedule |
| ---: | --- | --- | --- | --- | --- | --- | --- | :-: | --- |
| 1 | **D01** | UML **component/deployment** (system architecture) | 4 processes (FastAPI API, live race engineer, voice talkback, TimescaleDB) + browser (race control, analytics) + ElevenLabs-Radio library + cloud OpenAI/ElevenLabs + F1 26 game; ports (UDP 20777, :8000, :8765, :5433, :5173); file hand-offs (`race_brief.json`, `live_messages.json`). V2 additions shown dashed. | BE `README.md` mermaid (E1), FE `README.md` mermaid (E2), `docs/architecture/FULL ARCHITECTURE.md` §1 (E3), `main.py@287f213`, PR #40 body | §3.3 System architecture (draft already asks "[Figure needed: architecture diagram]") | V1: Fully integrated; V2 parts: Automated-tested | **Partial** (E1/E2/E3 are informal; no UML) | M | Week of 16 Nov |
| 2 | **D02** | **Authority / layer diagram** (operational vs experimental vs informational) | Phase 5 is the only path to BOX/STAY_OUT; Phase 8 shadow, Phase 10 planner, Phase 7 PDM, talkback/V2 LLM are read-only consumers; "LLM cannot insert a pit call". | BE `README.md` Layer table + mermaid; `AGENTS.md`; `RISKS_AND_DECISIONS.md` D01; PR #40 Design §1–2 | §3.2.2 Current requirements and design invariants (or §3.3) | Fully integrated (invariant), V2 Automated-tested | **Partial** (README text + E1) | S | Week of 16 Nov |
| 3 | **D03** | UML **use case** diagram (+ actor descriptions) | Actors: Driver, F1 26 game (UDP source), Analyst/driver post-session, Timer/lap-completion trigger (P&G "Timer" pattern). Use cases limited to implemented features: receive pit call, ask the engineer (PTT/typed), hear critical radio, review session analytics, compare laps, generate Driver DNA / calibrate PDM, plan pre-race strategy, bind PTT button, record/replay session. V2 use cases dashed. | BE/FE `README.md` features; `main.py` routes; FE pages; `/workspace/v2/SPEC.md` (V2 scope, box only, not repo) | §3.2 Requirements and scope evolution | Mixed; mark per use case | **Gap** | M | Week of 16 Nov (align with the Report Writer's `use_cases.md` once it exists) |
| 4 | **D04** | UML **sequence**: UDP ingestion → storage → live push | `F1 26 → UdpTelemetryListener (thread) → parse_f1_packet → TelemetryState.update → PgSink.offer (queue 8000; flush 50 ms/250 rows) → TimescaleDB`; `WS /ws` push every 0.1 s; `GET /telemetry`; optional `CaptureRecorder`. Notes: drop-oldest, flashback delete. | `main.py@287f213`; `docs/architecture/FULL ARCHITECTURE.md` §1–3; `docs/REPLAY.md` §Recording; cross-check `/workspace/v2/race-engineer-v2-audit.md` §1 (file:line) | §3.4 UDP telemetry acquisition | Fully integrated | **Gap** (ASCII only) | M | Week of 16 Nov (stable) |
| 5 | **D05** | **Data-flow / mapping** (packet → state → table) | UDP packet IDs 0–16 → decoded fields → `TelemetryState` keys → hypertable/relational table; not-parsed packets greyed. Could be a table instead of a figure. | `docs/architecture/FULL ARCHITECTURE.md` §2 table; `OPPONENT_PIPELINE_ARCHITECTURE.md`; `/workspace/reports/_evidence/udp_spec.txt` (EA spec, cite APA) | §3.4 / §3.5 | Fully integrated | **Partial** (as tables) | S | Week of 16 Nov |
| 6 | **D06** | **ER diagram** (TimescaleDB `telemetry`) | Hypertables (`driver_input, tyre_state, strategy_state, race_state, car_motion, car_damage, session_condition, session_event`), relational (`session, track, session_participant, car_setup, tyre_set, lap, lap_feature`), `opponent_*` ×4, view `all_car_lap`; keys `session_uid`, `vehicle_idx`, `lap_number`; unused tables greyed. | **DDL not in repo** (`docs/REPLAY.md`). Reconstruct from `telemetry/pg_sink.py`, `telemetry/replay/export_db.py`, `scripts/replay_db/sanitize_schema.py`, `docs/architecture/FULL ARCHITECTURE.md` §3; ideally a `pg_dump --schema-only` taken by Mathias. Legacy MySQL `database/schema_f1_telemetry_mysql.sql` only as a footnote. | §3.5 Data storage and telemetry processing | Fully integrated (optional store) | **Gap** | L | Week of 16 Nov, *blocked on a schema source*; ask Mathias for the schema dump |
| 7 | **D07** | **Activity / data-flow**: lap derivation → features → race state → Phase 4 ML | `race_state` rows → `lap_builder` (official time from L+1) → `lap` → `feature_builder` → `lap_feature` → green-lap rule → `race_state_v1` → Ridge/RF/HGB vs naive → LORO evaluation → `decision_engine`. Notes: leakage checks (0/401), live refit at session start. | `docs/archive/validation/PHASE_2_1_VALIDATION.md`, `docs/archive/validation/PHASE_3_VALIDATION.md` (E4), `docs/archive/validation/PHASE_4_VALIDATION.md` (E5), `docs/architecture/FULL ARCHITECTURE.md` §3–4, `models/phase4/**` | §3.6 + §3.7 | Fully integrated | **Partial** (ASCII E4/E5) | M | Week of 16 Nov (stable) |
| 8 | **D08** | UML **activity**: per-lap Phase 5 pit decision | Completed lap → `strategy_for` → Phase 5 forecast (`strategy_model` v2: anchor+slope×age+fuel) → `strategy_sim` enumerate 0–2 stops × compounds → cost terms (pit_loss_v1, damage, wear cliff) → `_rule_ok` (two dry compounds) → `pit_window.decide` (isotonic 1311 ms + hysteresis) → `decision_engine` → BOX/STAY_OUT → `race_brief`. Side branches: SC/VSC (`sc_strategy`, one-shot), red flag (`red_flag_strategy` Monte Carlo). | `docs/architecture/FULL ARCHITECTURE.md` §5–6; `telemetry/strategy_sim.py`, `pit_window.py`, `decision_engine.py`, `sc_strategy.py`, `red_flag_strategy.py`; `models/phase5/`, `models/phase6/pit_window/`, `pit_loss/` | §3.8 Tyre degradation + §3.9 Pit strategy | Fully integrated (not live-validated) | **Gap** | M | Week of 16 Nov (stable) |
| 9 | **D09** | UML **sequence**: live race engineer loop → radio → browser | `live_race_engineer` polls `GET /telemetry` (1 s) → `LiveOrchestrator.tick` → D08 → `race_brief.plan_radio` → `radio_importance.select_call` → `radio_orchestrator` (GPT-4.1-mini or rules) → `live_messages.json` → API `/api/race-engineer/messages` → `race-radio.js` → `/api/radio/event`+`claim` → `/api/radio/render` (ElevenLabs-Radio clips) → play → `/api/radio/playback`; generation watch via `/api/radio/owner`. | `docs/architecture/FULL ARCHITECTURE.md` §1, §7; `main.py` routes; FE `race-radio.js@45c0e8f8`; `race-engineer-v2-audit.md` §1 | §3.12 Radio … (V1) | Fully integrated | **Partial** (ASCII E3) | M | Week of 23 Nov |
| 10 | **D10** | UML **component** diagram: Race Engineer V2 | `engineer_v2` modules: `LiveTurn` → `ConversationMemory` → `ConversationLayer` (draft from `RaceFacts` + `model_facts`) → `ValidatingLlm(OpenAiLlmProvider | FakeLlm)` → grounding/`guard_phase5`; `PreRaceIntro`, `policy`, `RadioArbiter`, `voice_orchestrator`, `tts_log`, `proposals`; API ports `/talk`, `/ptt`, `/radio/speak`, `/radio/event`, `/radio/owner`; talkback process (STT only); FE `RadioAudioBus` (single player). Boundary to Phase 5 (read-only). | PR #40 (body + `telemetry/engineer_v2/*` at `2e816d4`), `docs/ENGINEER_V2.md`, `docs/V2_LIVE_TEST.md`; FE PR #8; target design cross-check `/workspace/v2/live-be-audit.md` §6 | §3.13 Conversational race engineer (V2) | **Automated-tested** (PR #40, not merged, not live) | **Gap** (B4 is a target sketch, not current) | M | Draft week of 16 Nov; **freeze after M1 live test (≥26 Nov)** and after PR #40 merges |
| 11 | **D11** | UML **sequence**: V2 voice turn (happy path + fallbacks) | Driver holds PTT → talkback `capture`/`stt` (≤2.5 s) → `POST /api/race-engineer/ptt`/`talk` → `LiveTurn.respond` → LLM classify+phrase (≤1.5 s; fallback FakeLlm) → grounding → feed row `kind=talkback, priority 20, event_id` → FE RadioAudioBus → `/api/radio/event` → `/api/radio/speak` (ElevenLabs, ≤2 s) → playback; `tts_log` latency/cost line. Alt fragments: no key → `fallback=fake`; stale/missing gap → "not available". | PR #40 body; `docs/V2_LIVE_TEST.md` §3, §6, §7; `voice_talkback/service.py` diff; FE PR #8 | §3.13 | Automated-tested → **re-label after M1** | **Gap** | M | **After V2 live test** (≥26 Nov), use measured latencies from `radio_delivery.jsonl` |
| 12 | **D12** | UML **sequence**: critical-radio preemption & Phase 5 authority | Talkback reply playing → critical line (SC / `FLAG_002`) → `audio_bus.claim` priority 40 bumps the generation → FE watches `/api/radio/owner` and pauses → critical clip plays → talkback row `playback: interrupted, speak:false` → `/api/radio/speak` 409 `interrupted`/`stale`. Second fragment: "Should we box?" quotes the Phase 5 brief; a proposal is stored with `adopted_by_strategy=false`. | `docs/V2_LIVE_TEST.md` §4–5; PR #40 Design bullets; FE PR #8 | §3.13 (could merge into D11 as `alt` fragments) | Automated-tested → re-label after M1 | **Gap** | M | **After V2 live test** |
| 13 | **D13** | UML **sequence** (or activity): V1 push-to-talk talkback | PTT → `capture` → `stt` (faster-whisper / gpt-4o-mini-transcribe) → `intents/understand` → `context.build_context` (UDP, Phase 5 brief, shadow file) → `query.answer_text` → `synth` (clip or ElevenLabs) → `arbiter`; queue of 2; invalidation on critical radio. | `models/phase9/voice_talkback_v1/ARCHITECTURE.md` (E6), `V1_BASELINE.md`, `race-engineer-v2-audit.md` §1 | §3.12 | Fully integrated | **Partial** (ASCII E6) | S | Week of 23 Nov (could be dropped if D11 covers both via a V1/V2 alt) |
| 14 | **D14** | **Data flow**: opponent pipeline & shadow outputs (Phase 8) | Packets 2/4/7/8/11/15 → `OpponentTracker` → `opponent_*` tables + live `cars_*` keys → consumers (`track_position` rejoin, `red_flag_strategy` + `overtake_model`, gap radio) and shadow (`shadow_undercut`, `opponent_strategy_shadow`, `pit_rejoin_shadow` → `shadow_strategy.jsonl`); explicit "not a pit command" boundary. | `OPPONENT_PIPELINE_ARCHITECTURE.md` (E7), `docs/architecture/FULL ARCHITECTURE.md` §8, `models/phase8/**` | §3.11 Opponent and race-event intelligence | Fully integrated (shadow) | **Partial** (E7 tables) | S–M | Week of 23 Nov |
| 15 | **D15** | **Test / validation architecture** | Safe regression runner (`run_safe_regression.py`, ~1.5k tests) → CI `replay.yml`; replay fidelity tiers `raw_udp` / `reconstructed_udp` / `processed`; scenarios s1–s6 + real r1–r7; baselines/expectations; what each tier bypasses; where live testing (M1) fits. | `docs/REPLAY.md` (E10), `AGENTS.md`, `.github/workflows/replay.yml`, `tests/replay/**`, PROJECT_STATUS test results | §3.14 Software integration and testing | Fully integrated (replay); live: none | **Gap** | M | Week of 23 Nov |
| 16 | **D16** | **Activity**: Phase 7 personalised driver model lifecycle | select 5–7 races → validate → `fit_prior` → immutable model → registry → select for shadow → isolated prediction; live BOX activation blocked. | `models/phase7/personalization_lifecycle_v1/ARCHITECTURE.md` (E8), `driver_model_lifecycle.py`, `/api/profile/models/**`, FE `PersonalizedDriverModelPanel.tsx` | §3.10 Driver profiling and personalisation | Fully integrated (shadow) | **Partial** (prose E8) | S | Week of 30 Nov (lower priority) |
| 17 | **D17** | **Component hierarchy** (FE) | Race control page modules (`simulated.js`, `car3d.js`, `pit-strategy.js`, `race-radio.js`) and analytics React tree (`App → AppShell/ViewNav → pages → panels/hooks → api/client.ts`) with transport labels (WS vs REST). Mirrors P&G Fig 4.5.4. | FE tree @45c0e8f8, `client.ts`, FE `README.md` | §3.3 (FE subsection) or §3.14 | Fully integrated | **Gap** | S–M | Week of 30 Nov |
| 18 | **D18** *(superseded by §0.3: conceptual domain model, drawn in Round 3)* | UML **class** diagram (selected core) | Key classes only: `UdpTelemetryListener`, `TelemetryState`, `TelemetryPgSink`, `LiveOrchestrator`, `TrackStatusWatcher`, `RaceFacts`/`ConversationLayer`/`LiveTurn`/`ValidatingLlm`/`OpenAiLlmProvider`, `RadioArbiter`, `AudioArbiter`. | Code at 287f213 + PR #40 (needs a code read; not done in this inventory) | §3.3 or appendix (appendix rules unspecified, confirm with supervisor) | Mixed | **Gap** | L | Optional; only if the supervisor expects UML class diagrams |
| 19 | **P01** | **Gantt** (planned vs actual vs current) | PD plan P1–P5, actual history, M1–M8. | `/workspace/reports/process_report.md` §4.1 mermaid (B1); `MASTER_ROADMAP.md` | **Process Report Ch. 4** §4.1 | n/a | **Exists** (Report Writer draft) | S (restyle/export only) | After M2 freeze (~30 Nov) to update actuals |
| 20 | **P02** | **Branch/PR flow** (optional) | `main` ← `feature/race-engineer-baseline` ← feature PRs; V2 stacked PRs #34→#36→#38/#39/#41→#40; FE #8; replay CI gate; rollback tag. | `PROJECT_STATUS.md` Active PRs, PR #40 body, `/workspace/reports/_evidence/pr_index.tsv` | Process Report §4.2 Methods and tools | n/a | **Gap** | S | Week of 30 Nov (optional) |

### Explicitly *not* proposed (to avoid duplication or invention)
- **Domain model in P&G style:** this system's "domain" is the telemetry schema plus race state. D06 (ER) and the `race_state_v1` block table in `docs/archive/validation/PHASE_3_VALIDATION.md` cover it. A separate domain model would duplicate them unless the supervisor asks for one.
- **Weather/forecast strategy, undercut/overcut in plan costs, a strategy panel in the live UI, and V2 P6 proactive radio** are Planned or missing (`docs/architecture/FULL ARCHITECTURE.md` §11; PROJECT_STATUS). They are not drawn as features. At most they appear as greyed "future work" in D01.
- **OpenAI Realtime/WebRTC voice** is present on the baseline FE but disabled (410) by V2 when it is live. Show it only in D09 as V1, and do not present it as the V2 path.

---

## 3. Schedule summary
- **Week of 16 Nov (stable core, Main Section backbone):** D01, D02, D03, D04, D05, D07, D08; draft D10; D06 once a schema source exists.
- **Week of 23 Nov:** D09, D13, D14, D15. **M1 live test 22–25 Nov**, after which D11/D12 are drawn and D10 is frozen (provided PR #40 and FE #8 are merged; otherwise caption as "Automated-tested, open PR").
- **Week of 30 Nov (after freeze ~30 Nov):** D16, D17, P01 update, P02 optional, D18 only if required.
- **By 9 Dec (report_plan R10 "figures/tables"):** every figure numbered, captioned in P&G style, referenced in text, and status-labelled.

Estimated total effort: core D01–D15 ≈ 45–60 h; with D16–D18 and P01–P02 ≈ 60–75 h.

---

## 4. Alignment with the Report Writer (snapshot of `/workspace/reports/diagrams/` at ~18:08 Europe/Paris, read-only)

The folder appeared during this task. It holds **11 Mermaid drafts** (`fig01`…`fig11`, plus `fig04` also as PlantUML) and PNG/SVG renders were being produced. `diagram_checklist.md` and `use_cases.md` were **not present yet**, and neither were the `diagrams/README.md` and `questions_for_dev_lead.md` that the drafts reference. Re-check when they appear.

| Report Writer draft | Maps to | Agreement | Differences / flags |
| --- | --- | --- | --- |
| F1 `fig01_system_architecture` (flowchart, 3 processes + FE + ElevenLabs-Radio + OpenAI/ElevenLabs) | **D01** | Strong. Same processes, ports and file hand-off. | (a) It labels OpenAI "gpt-4o-mini (intent)". I could not verify that model name in the docs read; verify in `voice_talkback/llm_intent.py`. (b) No V2 elements. Fine for baseline, but §3.13 then needs D10. (c) Mermaid flowchart, not the Astah-like UML component look of Plant & Go. |
| F2 `fig02_udp_dataflow` (flowchart: listener → parser → state/sink → tables → lap/lap_feature → snapshots) | **D04** + **D05** + part of **D07** | Strong on content. | Mine proposes a *sequence* for ingestion timing (thread, 50 ms/250-row flush, 0.1 s WS push, drop-oldest). F2 is a data flow. Keep F2 and **drop D04 unless timing matters for §3.4**. The packet→table mapping (D05) is still missing and could be a table. |
| F3 `fig03_logical_data_model` (erDiagram, keys from writers' ON CONFLICT) | **D06** | Strong. It already says the DDL is not in the repo and the FKs are unverified. | Good basis. Still wants a `pg_dump --schema-only` to verify. The never-written tables (`recommendations`, `session_summary`, …) and the `all_car_lap` view are not shown; decide whether to show them greyed. |
| F4 `fig04_use_case_diagram` (.mmd + .puml; UC1–UC9 with [I]/[AT]/[P]) | **D03** | Strong. Status tags match the INVENTORY buckets. | Missing implemented use cases: **plan pre-race strategy (Phase 10, non-operational)** and **calibrate/select personalised driver model / generate Driver DNA (Phase 7, shadow)**. Both have FE pages and API routes on baseline. The Plant & Go style needs coloured actor heads and yellow ellipses via a PlantUML skin. UC2 "Receive pit-window / BOX call" is correct as Phase 5 only. |
| F5 `fig05_seq_pit_decision` (sequence: poll → Phase 4 → Phase 5 → decision_engine → radio → feed → FE render) | **D09** + **D08** | Strong. F5 merges both. | Keep F5 as the sequence. D08 (activity for the cost model, `_rule_ok`, SC/red-flag branches) becomes **optional** and is only worth drawing if §3.9 explains the simulator in detail. |
| F6 `fig06_seq_ptt_v1` | **D13** | Strong. | none |
| F7 `fig07_seq_v2_live_turn` (PR #40 + FE #8; labelled not merged / not live-validated) | **D11** (+ D12 as a note) | Content consistent with the PR #40 body. | **Timing conflict with the Project Director's rule:** V2 sequence diagrams should be finalised after the M1 live test. Keep F7 as a DRAFT and re-verify against code after the merge. The preemption path is only a note, so D12 is still a gap (or add an `alt` fragment). The STT/latency caps (2.5 s / 1.5 s / 2.0 s) are missing and should come from the live-test log. |
| F8 `fig08_ml_pipeline` (offline evaluation vs live refit) | **D07** | Strong. F8 is richer than my D07. | Adopt F8. Retire D07 as a separate item. |
| F9 `fig09_package_view` (module grouping of `telemetry/`, appendix) | ≈ D18 (lighter) | n/a | A good lightweight substitute for a class diagram. `engineer_v2/` is correctly absent at baseline and needs a V2 overlay after the merge. Appendix placement depends on the supervisor (unspecified in the VIA docs). |
| F10 `fig10_testing_validation` (four evidence levels; live = "NOT YET PERFORMED") | **D15** | Strong. | none. Update L4 after M1. |
| F11 `fig11_process_timeline` (Mermaid timeline, Process Report) | **P01** | Overlaps with the Gantt already in `process_report.md` §4.1. | **Two schedule figures:** the Report Writer should choose either the Gantt (planned vs actual) or the timeline (evidence), or keep both with distinct captions. |

**Gaps in the Report Writer's set that this plan still recommends:** **D10** (V2 component view, §3.13), **D12** (critical preemption + Phase 5 authority in V2), **D02** (authority/layer diagram; partly implied by F1's "sole BOX / STAY_OUT authority" label), **D14** (Phase 8 opponent data flow and shadow boundary, §3.11), **D05** (packet→table mapping, possibly as a table), **D16** (Phase 7 lifecycle, §3.10), **D17** (FE component hierarchy), and **P02** (branch/PR flow, optional).
**Items in this plan that the Report Writer's drafts make redundant:** D07 (→ F8), D04 (→ F2 unless timing is needed), D09 (→ F5), D18 (→ F9 unless the supervisor wants UML classes).

Also visible in the text drafts: `project_report.md` §3.3 "[Figure needed: architecture diagram …]" (→ F1/D01). `missing_information.md` Q-G6 and `evidence_tracker.md` row 18 ask for **charts** (residuals, regret), which are outside this diagram plan.

## 5. Open questions (for Mathias / supervisor)
1. Does the supervisor or course expect formal UML (use case, class, sequence), or are architecture/data-flow figures sufficient? (PR-GL §3 defers to the supervisor.)
2. Are appendices allowed? This decides whether D06 (full ER) and D18 (class) go in the body or an appendix.
3. A Timescale schema-only dump (`pg_dump --schema-only telemetry`) is needed for D06, because the DDL is not in the repo.
4. Tool choice: PlantUML (recommended, text-versioned, can mimic the Astah look) or Astah/draw.io as in Plant & Go?
5. May the EA UDP specification be reproduced or adapted in D05? (Third-party IP is unspecified in the VIA docs.)

## Round 4 (2026-11-14, ~18:30 Europe/Paris) — Grok accuracy review applied

Source: `/workspace/reports/diagram_check.md` (read-only). All corrections applied to `src/`, all seven diagrams re-exported (PNG 150 dpi + SVG), every `notes/Dxx_notes.md` has a Round 4 section and "Verified by Dev Lead 2026-11-14".

| Diagram | Round 4 status |
|---|---|
| D01 | Fixed: GPT default radio planner (lap_radio/damage only), Realtime 410 under V2 live, WebRTC = FE baseline only, safety paths split (decision_engine vs InLapPulser) |
| D02 | Fixed: `strategy_safety_box`, `critical_tyre_condition` (70 %), in-lap `repair_box_reasons` (bypasses decision_engine); kept "SOLE authority for OPTIONAL BOX/STAY_OUT" |
| D03 | No change (confirmed); UC11 stays pending (PM call) |
| D05 | Fixed: driver/team, setup_adjust added; session/track via flush meta; packet 7 → tyre_state; packet 16 → TelemetryState |
| D08 | Fixed: pit_window.decide L212–278 branch order incl. `no_feasible_plan` |
| D10 | Rebased to PR #40 @b8e7449: 409 set, 6 s talkback cap, talkback_ack, policy.py not imported live; draft header kept |
| D18 | No diagram change; column names now verified from full pg_sink.py |

Resolved: FE PR #8 cited @8522094 only. D10 evidence @b8e7449; PR head will move (baseline merge 19e99c7 expected). Open: repo-doc wording fixes (`docs/architecture/FULL ARCHITECTURE.md`, `live_race_engineer.py` L28) are out of scope (read-only repos).

## Round 5 (2026-11-14, ~18:55 Europe/Paris) — readability pass before handoff (no fact changes)

Graphviz dot installed (conda-forge graphviz 14.1.2 via micromamba; apt mirror returned HTTP 500). Skin no longer forces smetana; ArrowFontSize/note font raised to 11 px; per-diagram fonts 15–18 px. Legibility measured with `tools/legibility.py` (print width 16 cm, max height 24 cm).

| Diagram | Change | Print size | Smallest text |
|---|---|---|---|
| D01 | Split: overview (processes + externals, legend [1]–[7]) | 16 × 20.1 cm | ≈ 7.8 pt |
| D01b (new) | live_race_engineer detail (from former D01) | 16 × 14.3 cm | ≈ 7.4 pt |
| D02 | Numbered legend, stacked layers | 16 × 21.5 cm | ≈ 7.0 pt |
| D03 | Re-render only | 15.8 × 24 cm | ≈ 7.4 pt |
| D05 | Wrapped labels, one-column tables | 13.2 × 24 cm | ≈ 7.1 pt |
| D08 | Merged steps, side-by-side guards | 16 × 22.4 cm (fits A4 portrait) | ≈ 5.0 pt (still dense) |
| D10 (draft) | Re-render, compact style | 16 × 8.0 cm | ≈ 2.8 pt (too dense; redraw at freeze) |
| D18 | Fonts up, legend wrapped | 16 × 22.6 cm | ≈ 6.6 pt |

FE PR #8 now cited @8522094 only. D10 evidence @b8e7449; PR head will move (baseline merge 19e99c7 expected).

## Round 6 (2026-11-14, ~18:50 Europe/Paris) — D08 split, D05 edge labels, figure numbers — BATCH FINAL

- D08 split (approved): D08 = outer flow with `pit_window.decide (see D08b)` collapsed (16 × 23.9 cm, ≈ 7.7 pt); D08b = `pit_window.decide` all branches, L212–278 (14.0 × 24 cm, ≈ 10.1 pt). Same facts, same evidence.
- D05: `opponent_stint` edges labelled `history` (packet 11) and `classification` (packet 8); evidence `opponent_telemetry.py` `_observe_classification` ≈ L391–411, docstring L12–13 (Grok). Open flag closed.
- D02, D05, D01b, D18 accepted at 6.6–7.4 pt; D10 unchanged (draft).

Figure numbers (provisional; each figure a separate file; Report Writer renumbers):

| Diagram | Figure |
|---|---|
| D01 | Fig 3.2(a) overview |
| D01b | Fig 3.2(b) live_race_engineer detail |
| D02 | Fig 3.6 |
| D03 | Fig 3.4 |
| D05 | Fig 3.3 |
| D08 | Fig 3.7(a) outer decision flow |
| D08b | Fig 3.7(b) pit_window.decide branches |
| D10 | Fig 3.11 (draft) |
| D18 | New figure in §3.2 (PD-approved) |

Status: D01(a)/D01b, D02, D03, D05, D08(a)/D08b, D18 FINAL; D10 draft (evidence @b8e7449; PR head will move).

## Round 7 (2026-11-14, ~18:50 Europe/Paris) — final figure numbers (Report Writer)

| Figure | Diagram | Source | Status |
|---|---|---|---|
| 3.1 | D03 — use cases | `src/D03_use_cases.puml` | Final |
| 3.2 | D18 — conceptual domain model (PD-approved) | `src/D18_domain_model.puml` | Final |
| 3.3(a) | D01 — system component view, overview | `src/D01_component_view.puml` | Final |
| 3.3(b) | D01b — live_race_engineer detail | `src/D01b_live_race_engineer.puml` | Final |
| 3.4 | Report Writer F2 — UDP flow | (Report Writer) | — |
| 3.5 | D05 — UDP packet → table map | `src/D05_packet_table_map.puml` | Final |
| 3.6 | Report Writer F8 — ML pipeline | (Report Writer) | — |
| 3.7 | D02 — decision authority and layers | `src/D02_authority_layers.puml` | Final |
| 3.8(a) | D08 — pit decision per lap, outer flow | `src/D08_pit_decision_activity.puml` | Final |
| 3.8(b) | D08b — pit_window.decide branches | `src/D08b_pit_window_decide.puml` | Final |
| 3.9 | Report Writer F5 — pit sequence | (Report Writer) | — |
| 3.10 | Report Writer F6 — PTT V1 | (Report Writer) | — |
| 3.11 | Report Writer F7 — V2 sequence | (Report Writer) | — |
| 3.12 | D10 — V2 component view | `src/D10_v2_component_draft.puml` | **Draft – to be frozen after M1 live test** |
| 3.13 | Report Writer F10 — testing | (Report Writer) | — |
| A.1 | Report Writer F3 — data model | (Report Writer) | — |
| A.2 | Report Writer F9 — module view | (Report Writer) | — |

Figure numbers are final, set by the Report Writer 2026-11-14. Each figure is a separate file. No figure number is drawn inside any PNG/SVG (numbers live in the report captions only). Earlier provisional numbers in this plan (Rounds 1–6) are superseded by this table.

Repo copy: `docs/diagrams/` in BE PR #49 — https://github.com/Tiaszz-03/BachelorProject_BE/pull/49 (head `41e27f9`).

