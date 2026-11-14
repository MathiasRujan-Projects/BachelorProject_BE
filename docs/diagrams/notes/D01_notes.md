# D01 System component view (baseline)

- **Placement:** Project Report §3.3, **Fig 3.3(a)** (overview, D01) and **Fig 3.3(b)** (live_race_engineer detail, D01b). Final, set by the Report Writer 2026-11-14 (replaces Report Writer fig01).
- **Files:** `src/D01_component_view.puml` → `export/png/D01_component_view.png`, `export/svg/D01_component_view.svg`
- **Type:** UML component diagram (PlantUML, smetana layout, Plant & Go skin).
- **Status labels:** UDP ingestion = "Live data captured (recorded real sessions)" (prescribed; no live-validated claim). All other components: status per PM.
- **Time:** ≈ 25 min agent time (incl. evidence reads, three layout iterations). Within budget.

## Evidence (every element)
| Element | Evidence (BE @287f2131c477 unless noted) |
|---|---|
| UDP :20777, listener thread, recvfrom(4096), 0.5 s timeout, packet id byte 6 | `telemetry/udp_listener.py` |
| parser → TelemetryState → PgSink | `udp_listener.py` (`parse_f1_packet`, `state.update`, `pg_sink.offer`); `FULL ARCHITECTURE.md` §1 |
| FastAPI :8000, REST, `WS /ws` 0.1 s push | `main.py` (`@app.get("/telemetry")` l.135, `@app.websocket("/ws")` l.1808); `FULL ARCHITECTURE.md` §1 |
| Radio endpoints, audio_bus claim, `/api/radio/speak` → `RadioSynthesizer` | `main.py` l.419–509 |
| Realtime proxy `/api/race-engineer/realtime/connect` (optional, dashed) | `main.py` l.936 (`connect_realtime`); FE @45c0e8f `race-radio.js` WebRTC code |
| live_race_engineer process, 1 s poll | `live_race_engineer.py` `DEFAULT_POLL_S = 1.0` (l.129) |
| LiveOrchestrator (tick, InLapPulser, track events) | `live_race_engineer.py` l.948, 1058, 1475, 1531, 1643 |
| Phase 4 decision_engine, Phase 5 strategy_model/strategy_sim/pit_window | `live_race_engineer.py` imports; `decision_engine.py` docstring; `strategy_sim.py` `simulate` |
| sc_strategy / red_flag_strategy, reuse of simulator | `live_race_engineer.track_decision`, `red_flag_decision`; `strategy_sim.simulate` docstring (`pit_loss_for_lap` used by `sc_strategy`) |
| Phase 8 shadow worker | `live_race_engineer.py` (`ShadowStrategyWorker`, `shadow_worker.submit`) |
| radio_orchestrator, `gpt-4.1-mini`, F1_RADIO_PLANNER | `radio_orchestrator.py` l.29 `MODEL = "gpt-4.1-mini"`; RW README F1 |
| race_brief.json / live_messages.json | `FULL ARCHITECTURE.md` §1 "Key characteristics" |
| voice_talkback control 127.0.0.1:8765 | `models/phase9/voice_talkback_v1/ARCHITECTURE.md`; BE README Push-to-talk (via INVENTORY) |
| Talkback reads GET /telemetry + race brief + shadow row | `voice_talkback/service.py` `_live_context` (`_get_json(telemetry_url)`, `read_brief()`, `load_shadow_row`) |
| STT: faster-whisper local, fallback OpenAI `gpt-4o-mini-transcribe` | `voice_talkback/stt.py` `build_recognizer` |
| llm_intent (gpt-4o-mini) optional, only for UNKNOWN_INTENT | `voice_talkback/understand.py` l.39–56 (LLM called only if rules return `UNKNOWN_INTENT`); `llm_intent.py` l.47–91 `build_interpreter` returns None without `OPENAI_API_KEY` (per Grok answer relayed by parent; the `llm_intent.py` lines were not re-read by me) |
| RadioSynthesizer: clips → ElevenLabs `eleven_v4` | `voice_talkback/synth.py` (`_model()` default `eleven_v4`, authoritative clips never re-voiced) |
| ElevenLabs-Radio local clip library (RadioEngine) | `FULL ARCHITECTURE.md` §1 |
| TimescaleDB :5433, db `telemetry`, opt-in `F1_PG_ENABLED=1` | `FULL ARCHITECTURE.md` §1/§3; RW README F1; `docs/REPLAY.md` |
| Frontend :5173, `/simulated_final/`, `/analytics/` (React/Vite) | FE @45c0e8f `README.md`; `FULL ARCHITECTURE.md` §1 |

## Not shown / unverified
- Phase 7 profile/model routes and Phase 10 pre-race routes exist in `main.py` (l.519–693, l.1189–1506) but are left out to keep the figure readable; they appear in D02 and D03.
- **Conflict with RW README:** it says "FE Realtime was removed in FE #7/#8", but BE @287f213 still has `/api/race-engineer/realtime/connect` and FE @45c0e8f `race-radio.js` still holds WebRTC code. D01 draws it as an optional dashed path. Open question Q8.
- OpenF1 is left out (Q12 unanswered).
- PgSink internals (queue 8000, 50 ms / 250 rows) are from the audit; `pg_sink.py` could not be read in full (connector truncation).

## Revision 2026-11-14 ~18:30 (Europe/Paris)
- Phase 5 label changed from "(sole BOX/STAY_OUT authority)" to "**(sole authority for optional BOX/STAY_OUT)**" (PD wording).
- Added a separate component "Safety BOX paths (not optional calls)": mandatory / repair BOX from Phase 5 (`decision_engine.strategy_safety_box`), critical tyre >= 70 % in degraded mode (`critical_tyre_condition`, `WEAR_CLIFF_PCT`), in-lap damage repair (`InLapPulser.maybe_emit` → `repair_box_reasons`). Edges: LiveOrchestrator → Safety (in-lap pulse) → decision_engine. Note updated. PNG and SVG re-exported.

## Round 4 — Grok accuracy review applied (`/workspace/reports/diagram_check.md`)

Refs: BE baseline @7e631d3 (compare 287f213...7e631d3 lists only `tests/test_replay_tier.py`, so code lines equal 287f213), BE V2 PR #40 @b8e7449, FE PR #8 `race-radio.js` @8522094 (current head, Grok-confirmed).

| Change | Evidence (Grok-verified) |
|---|---|
| `radio_orchestrator` relabelled: GPT planner `gpt-4.1-mini` is the default, only for `lap_radio` and `damage`; BOX / pit window / repair / track always rules | `radio_orchestrator.py` L27 `MODEL`; L270–272 `_gpt_enabled` (`F1_RADIO_PLANNER` default `"gpt"`, off only for `"rules"`); L31–33 `GPT_KINDS`; L200–203 `_rules_only` for `pit_window:*`, `repair:*`, `track:*`; L334 |
| `RO → OpenAI` edge now solid, label "default F1_RADIO_PLANNER=gpt ("rules" disables GPT)" | same |
| Realtime proxy: kept dashed (optional on baseline), label adds "HTTP 410 when F1_ENGINEER_V2_LIVE=1" | `main.py` v2-live @b8e7449 L1085–1093; `voice_orchestrator.py` L44–56 `REALTIME_DISABLED_STATUS = 410` (re-read by Dev Lead @b8e7449) |
| WebRTC edge labelled "FE baseline 45c0e8f only; FE #8 asks via /api/race-engineer/talk" | FE #8 `race-radio.js` L286–297 (POST `/api/race-engineer/talk`), no Realtime/WebRTC in file |
| Safety split into (a) "Safety BOX in decision_engine": `strategy_safety_box` (mandatory / only_option / repair) + `critical_tyre_condition` (wear >= 70 %) → `decision_engine`; (b) `InLapPulser` `repair_box_reasons` (in-lap BOX, bypasses decision_engine) → live_messages kind damage | `decision_engine.py` L243–254, L47, L236–240, L1087–1154; `live_race_engineer.py` L11–13, L983–1015; `race_engineer_message.py` L392–418; pulse default 20 s `DEFAULT_LIVE_PULSE_S` L130 |
| Note: Phase 5 = sole authority for OPTIONAL BOX/STAY_OUT; safety paths named | `decision_engine.py` docstring L11–14 |
| Removed the earlier "in-lap → decision_engine" edge (was wrong) | `live_race_engineer.py` L983–1015 |

Not applied: `FULL ARCHITECTURE.md` L20/L30/L264–265 and `live_race_engineer.py` L28 wording ("only BOX/STAY_OUT authority" → "optional") are repo-doc fixes; repos are read-only.


Verified by Dev Lead 2026-11-14

## Round 5 — readability pass (no fact changes)

- Split into **D01 overview** (`src/D01_component_view.puml`: four processes + externals, details as numbered legend [1]–[7]) and **D01b** (`src/D01b_live_race_engineer.puml`: live_race_engineer detail, legend [1], [2], [6], [8]–[10]). Every Round 4 label survives verbatim or as a legend line in one of the two.
- Overview simplifications: each process is one box listing its parts; externals (TimescaleDB, OpenAI, ElevenLabs) grouped in one package; F1 26 game next to the API process. Detail that moved out of the overview drawing: Analytics REST routes (`/sessions`, `/session/{uid}/*`) and the RadioApi → RadioSynthesizer edge label `/api/radio/speak` (now "speak"); both are still in the evidence table above.
- Layout engine: Graphviz dot 14.1.2 (was smetana). Fonts 15–18 px.
- Printed at 16 cm wide: D01 20.1 cm tall, smallest text ≈ 7.8 pt; D01b 14.3 cm tall, ≈ 7.4 pt.
