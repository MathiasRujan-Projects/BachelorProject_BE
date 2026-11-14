# Orchestrator + P6 Proactive Radio — Design Note (Phase 6)

**Status:** design only at `build-1` (`3ccef67`). No production code in this step.  
**Branch:** `feature/v2-orchestrator`.  
**Scope:** OpenAI **orchestrates** read-only tool calls and phrasing; ML, Phase 5 strategy, and `strategy_sim` remain the reasoning core.

---

## 0. Fixed requirements (Mathias)

| # | Requirement | Grounding in `build-1` |
|---|-------------|-------------------------|
| 1 | ML / strategy central; LLM does not invent numbers or replace simulators | `telemetry/engineer_v2/llm.py:1-11`, `telemetry/voice_talkback/v2/orchestrator.py:17-19`, `telemetry/engineer_v2/conversation.py:1217-1225` |
| 2 | Phase 5 sole authority for BOX/STAY_OUT; LLM never issues pit calls | `telemetry/engineer_v2/conversation.py:1164-1194`, `telemetry/voice_talkback/v2/orchestrator.py:39-74`, `telemetry/engineer_v2/turn.py:118-119` |
| 3 | Undercut/overcut advisory only from telemetry, models, sims; uncertainty stated; Phase 8 shadow → speakable, never pit call | `telemetry/voice_talkback/v2/tools.py:225-267`, `telemetry/engineer_v2/model_facts.py:264-279`, `telemetry/voice_talkback/v2/contract.py:47-48` |
| 4 | Per-recommendation TRACE RECORD → JSONL | *Designed below; not wired at `build-1`.* |
| 5 | P6 proactive driven by model deltas + `policy.py` detectors; LLM phrasing/priority only | `telemetry/engineer_v2/policy.py:46-84`, `telemetry/engineer_v2/arbiter.py:72-99` |
| 6 | Models worse than naive baseline do not drive production decisions; document Phase 4 vs Phase 5 roles | `PHASE_4_VALIDATION.md:222-224`, `telemetry/strategy_sim.py:1-7`, `telemetry/engineer_v2/model_facts.py:136-174` |

**Constraints for implementation:** keep `F1_PG_ENABLED=0`, `F1_RADIO_PLANNER=rules`; no DB writes; no `validate_e2e.py`; no API keys in logs/commits.

---

## 1. Current architecture (`build-1`)

### 1.1 Live driver turn (engineer_v2)

```
PTT → STT (cap 2.5 s) → RaceContextBuilder + merge_beside_race_facts
     → ConversationLayer (intent → rules draft → optional OpenAI phrase)
     → guard_phase5_text → VoiceOrchestrator / RadioArbiter → TTS
```

- **Caps:** `telemetry/engineer_v2/turn.py:104-107` (`STT_CAP_S=2.5`, `TURN_BUDGET_S=12.0`); LLM wall clock from `live_llm_cap_s()` at `turn.py:133-143` (min of env timeout and `12 − talkback_synth_cap`).
- **Holding ack:** fires after `ack_delay_s()` default **1.5 s** (`telemetry/engineer_v2/voice_orchestrator.py:128-142`, armed at `turn.py:251`).
- **OpenAI today:** classify + phrase only (`telemetry/engineer_v2/llm_openai.py:71-79`, default timeout **1.5 s**); not tool-calling.
- **Grounding today:** `phrasing_grounded` (`telemetry/engineer_v2/llm.py:255-301`) on phrase output; rules draft from `_render` in `conversation.py`.

### 1.2 V1 talkback path (parallel entry)

`telemetry/voice_talkback/v2/orchestrator.py:122-175` — `collect_tools(ctx)` attaches read-only `ToolReport`s; answer still from `answer_text` + `guard_phase5_quote`. Tools are **metadata only**, not spoken.

### 1.3 Unknown-question fallback

`telemetry/engineer_v2/v1_bridge.py:39-89` — `UNKNOWN` + question class → capped V1 `answer_text`, then `guard_phase5_quote` + `guard_phase5_text`.

### 1.4 Proactive radio (designed, not live)

`telemetry/engineer_v2/policy.py:46-84` — pure `decide(previous, facts, dialogue, ptt_down)`; **not imported** on live stack (`docs/diagrams/notes/D10_notes.md:24-37`).

---

## 2. Target: tool-orchestrated turns (`F1_ENGINEER_V2_TOOLS=1`)

### 2.1 Principle

The LLM is a **controller**, not a strategist:

1. Interpret driver text (intent + slots).
2. Call **read-only** tools (below).
3. Optionally call `phrase_answer` with a **pre-built draft** and `facts_allowed` map.
4. Never write `brief.action`, never call `decide`, `simulate`, or `search_plans`.

When `F1_ENGINEER_V2_TOOLS` is unset/`0`, keep the current `ConversationLayer` path (`turn.py:663-697`, `conversation.py:1197-1265`).

### 2.2 Function-calling loop (new module: `telemetry/engineer_v2/tool_orchestrator.py`)

```
DriverQuestion
  → build RaceFacts (existing RaceContextBuilder.build, context.py:534-543)
  → merge_beside_race_facts (model_facts.py:384+)
  → loop (max_rounds=3, max_tools=6):
        OpenAI responses with tools[]
        → dispatch READ_ONLY handler
        → append tool result to messages
  → rules_draft = conversation._render(intent, …)  // unchanged math
  → merge tool summaries into draft only via templates
  → phrase (OpenAI or FakeLlm) with facts_allowed = union(tool numeric fields, draft)
  → guard_phase5_text
  → trace.jsonl append
  → Utterance → arbiter
```

**Latency budget (must fit holding ack + 12 s turn):**

| Stage | Budget | Reference |
|-------|--------|-----------|
| STT | ≤ 2.5 s | `turn.py:104` |
| Holding ack delay | 1.5 s (parallel to LLM work) | `voice_orchestrator.py:128-142` |
| Tool orchestration (classify + N tool rounds + phrase) | ≤ `live_llm_cap_s()` | `turn.py:133-143` |
| V1 bridge (optional) | ≤ 2.0 s | `v1_bridge.py:17-36` |
| TTS | ≤ `talkback_synth_cap_s()` default 6 s | `voice_orchestrator.py:35-36`, `turn.py:140` |
| **Total** | ≤ 12 s | `turn.py:106` |

**Design choice:** run tool handlers **in-process** on the snapshot/brief already loaded in `LiveTurn._load_facts` (`turn.py:699-723`) to avoid duplicate I/O. Each handler records `latency_ms`.

### 2.3 Grounding validator (orchestrator path)

Reuse and extend existing checks:

1. **Numeric:** every spoken number must appear in draft, `facts_allowed`, or a tool result field whitelisted for that intent (`llm.py:279-282`).
2. **Pit words:** `guard_phase5_text` (`conversation.py:1164-1194`) + `_call_order_supported` (`llm.py:328-341`).
3. **Tool claims:** new `tool_results_grounded(spoken, draft, tool_payloads)` — reject if spoken cites a tool name/field not present in payloads (mirror `phrasing_grounded` structure at `llm.py:255-301`).
4. **Phase 8:** any undercut/overcut line must include `NOT_A_PIT_CALL` semantics in trace and must not add imperative pit verbs unless quoting `facts.action` (`tools.py:251`, `orchestrator.py:39-74`).

On failure → fall back to rules draft (same as `ValidatingLlm`, `llm.py:344-362`).

---

## 3. Read-only tool catalog

All tools return a envelope compatible with `ToolReport` (`voice_talkback/v2/contract.py:109-128`). JSON Schema below is the **OpenAI function parameter + return shape** (return passed as function output JSON).

### 3.1 Already implemented (`telemetry/voice_talkback/v2/tools.py`)

| Tool | Wraps | Backend entry |
|------|--------|----------------|
| `current_race_state` | Live snapshot fields on `RaceContext` | `build_context` via ctx (`tools.py:45-62`, `context.py` via `RaceContextBuilder` `context.py:547`) |
| `operational_strategy` | Phase 5 brief action/plan | `tools.py:65-81` |
| `pit_window` | Brief `pit_window` | `tools.py:84-96` |
| `player_recent_laps` | `ctx.player_last_lap_ms`, `pace_delta_ms` | `tools.py:99-108` |
| `opponent_recent_laps` | `ctx.field_cars` | `tools.py:111-134` |
| `tyre_state` | wear/age/life | `tools.py:137-152` |
| `relevant_telemetry` | gaps, fuel, damage | `tools.py:155-174` |
| `strategy_alternatives` | brief `alternative` / `alternative_loss_s` | `tools.py:177-192` |
| `degradation_estimate` | `tyre_life` when `tyre_life_source==phase5_forecast` | `tools.py:195-204` |
| `race_conditions` | weather/SC/track | `tools.py:207-222` |
| `shadow_strategy_evidence` | Phase 8 shadow file | `tools.py:225-267` |
| `prerace_strategy_snapshot` | Phase 10 `load_snapshot` | `tools.py:378-453`, `prerace_strategy.load_snapshot` |

`collect_tools` registry: `tools.py:456-487`.

### 3.2 New tools (orchestrator PR 2+)

| Tool | Wraps | Backend function |
|------|--------|------------------|
| `get_telemetry_snapshot` | Raw `/telemetry` JSON slice used by turn | `LiveTurn.snapshot_provider` (`turn.py:699-704`) |
| `get_phase5_brief` | Current brief dict | `LiveTurn.brief_provider` (`turn.py:705-710`) |
| `get_race_facts` | `RaceFacts` + `ModelFacts` public view | `RaceContextBuilder.build` (`context.py:537-543`) + `merge_beside_race_facts` (`model_facts.py:384`) |
| `forecast_outlook` | `brief.forecast` tyre/fuel/slope fields | `model_facts._apply_forecast` (`model_facts.py:136-173`) |
| `next_lap_predictions` | Ridge display block + naive comparison | `model_facts._apply_predictions` (`model_facts.py:176-216`); naive keys from brief `predictions` (`decision_engine.py:1178-1180`) |
| `evaluate_stop_counterfactual` | Lap/compound what-if | `counterfactual.evaluate_proposal` (`counterfactual.py:89-207`) → `cost_explicit_stops` (`strategy_sim.py:841-852`) |
| `weather_speech_bundle` | Grounded weather Q&A | `weather_speech.speak_weather_answer` / `snap_from_value` (`weather_speech.py:49-69`, used in `conversation.py:62-67`) |
| `v1_bridge_answer` | Residual unknowns | `v1_bridge.bridge_question` (`v1_bridge.py:54-89`) |

**Example JSON Schema (OpenAI tool definition) — `evaluate_stop_counterfactual`:**

```json
{
  "name": "evaluate_stop_counterfactual",
  "description": "Read-only Phase 5 counterfactual: compare requested stop vs published plan using strategy_sim costs. Does not change BOX/STAY_OUT.",
  "parameters": {
    "type": "object",
    "properties": {
      "lap": { "type": "integer", "minimum": 1 },
      "compound": { "type": "string", "description": "Spoken compound e.g. mediums, C3" },
      "two_stop": { "type": "boolean", "default": false }
    },
    "required": ["lap"]
  }
}
```

**Return shape:** mirror `evaluate_proposal` dict (`counterfactual.py:109-207`) including `delta_s`, `uncertainty`, `model_versions.sim`, `assumptions`, `status`.

**Example — `forecast_outlook` return:**

```json
{
  "available": true,
  "source": "phase5_forecast",
  "tyre_laps_to_cliff": 4,
  "wear_rate_pct": 2.1,
  "slope_ms_per_lap": 35.0,
  "fuel_margin_laps": 1.2,
  "decision_fresh": true
}
```

### 3.3 Intent → default tool set (deterministic prefetch)

Before the LLM loop, prefetch tools by intent (reduces tokens/latency):

| Intent | Prefetch tools |
|--------|----------------|
| `SHOULD_BOX` | `operational_strategy`, `pit_window`, `strategy_alternatives`, `forecast_outlook` |
| `EXTEND_STINT` / `TYRE_STATUS` | `tyre_state`, `degradation_estimate`, `forecast_outlook` |
| `PACE*` / `GAP*` / `CAR_*` | `relevant_telemetry`, `opponent_recent_laps`, `player_recent_laps` |
| `WEATHER` | `race_conditions`, `weather_speech_bundle` |
| `UNKNOWN` | minimal set + optional `v1_bridge_answer` after cap |

Intent names: `llm.py:22-39`, `llm_openai.py:23-43`.

---

## 4. TRACE RECORD (JSONL)

**Path:** `logs/engineer_v2/trace.jsonl` (create parent like `dialogue_state.dialogue_path` at `telemetry/voice_talkback/dialogue_state.py:13-14`).

### 4.1 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "title": "EngineerV2TraceRecord",
  "type": "object",
  "required": [
    "trace_id", "timestamp_utc", "session_uid", "lap",
    "trigger", "telemetry_inputs", "tools_called",
    "models_used", "predicted_outcomes", "phase5_action",
    "evidence", "spoken_text", "guards", "llm", "fallback_reason"
  ],
  "properties": {
    "trace_id": { "type": "string" },
    "timestamp_utc": { "type": "string", "format": "date-time" },
    "session_uid": { "type": ["string", "null"] },
    "lap": { "type": ["integer", "null"] },
    "kind": { "enum": ["driver_turn", "proactive_p6"] },
    "trigger": {
      "type": "object",
      "properties": {
        "driver_text": { "type": ["string", "null"] },
        "intent": { "type": ["string", "null"] },
        "detector_id": { "type": ["string", "null"] },
        "source": { "enum": ["typed", "keyboard_ptt", "wheel_ptt", "voice", "proactive"] }
      }
    },
    "telemetry_inputs": {
      "type": "array",
      "items": {
        "type": "object",
        "required": ["field", "value", "source", "fresh", "age_s"],
        "properties": {
          "field": { "type": "string" },
          "value": {},
          "source": { "type": "string" },
          "fresh": { "type": "boolean" },
          "age_s": { "type": ["number", "null"] }
        }
      }
    },
    "tools_called": {
      "type": "array",
      "items": {
        "type": "object",
        "required": ["name", "args", "latency_ms", "available", "summary"],
        "properties": {
          "name": { "type": "string" },
          "args": { "type": "object" },
          "latency_ms": { "type": "number" },
          "available": { "type": "boolean" },
          "summary": { "type": "string" }
        }
      }
    },
    "models_used": {
      "type": "array",
      "items": {
        "type": "object",
        "properties": {
          "name": { "type": "string" },
          "version": { "type": "string" },
          "role": { "type": "string" }
        }
      }
    },
    "predicted_outcomes": {
      "type": "array",
      "items": {
        "type": "object",
        "properties": {
          "option": { "type": "string" },
          "delta_race_time_s": { "type": ["number", "null"] },
          "confidence": { "type": ["string", "null"] },
          "uncertainty_note": { "type": ["string", "null"] }
        }
      }
    },
    "phase5_action": {
      "type": "object",
      "properties": {
        "action": { "type": ["string", "null"] },
        "decision_fresh": { "type": "boolean" },
        "target_lap": { "type": ["integer", "null"] }
      }
    },
    "evidence": { "type": "array", "items": { "type": "string" } },
    "spoken_text": { "type": "string" },
    "guards": {
      "type": "object",
      "properties": {
        "phase5_text": { "enum": ["allowed", "held"] },
        "phase5_quote": { "enum": ["allowed", "stripped", "n/a"] },
        "grounding": { "enum": ["passed", "rejected", "n/a"] },
        "reason": { "type": ["string", "null"] }
      }
    },
    "llm": {
      "type": "object",
      "properties": {
        "provider": { "type": "string" },
        "model": { "type": ["string", "null"] },
        "prompt_tokens": { "type": "integer" },
        "completion_tokens": { "type": "integer" },
        "est_cost_usd": { "type": "number" }
      }
    },
    "fallback_reason": { "type": ["string", "null"] }
  }
}
```

### 4.2 Example row (driver turn, undercut question)

```json
{
  "trace_id": "tr_01HYZ9K2XQ",
  "timestamp_utc": "2026-11-14T18:55:00Z",
  "session_uid": "2700679692537707",
  "lap": 18,
  "kind": "driver_turn",
  "trigger": {
    "driver_text": "Is there an undercut chance?",
    "intent": "UNKNOWN",
    "detector_id": null,
    "source": "voice"
  },
  "telemetry_inputs": [
    { "field": "gap_ahead_s", "value": 1.8, "source": "observed_udp", "fresh": true, "age_s": 0.4 },
    { "field": "action", "value": "STAY_OUT", "source": "phase5", "fresh": true, "age_s": 3.1 }
  ],
  "tools_called": [
    {
      "name": "shadow_strategy_evidence",
      "args": {},
      "latency_ms": 1.2,
      "available": true,
      "summary": "recommendation=undercut_opportunity feasible=true NOT_A_PIT_CALL"
    },
    {
      "name": "operational_strategy",
      "args": {},
      "latency_ms": 0.1,
      "available": true,
      "summary": "action=STAY_OUT target_lap=22"
    }
  ],
  "models_used": [
    { "name": "phase8_shadow", "version": "shadow_file", "role": "advisory_undercut" },
    { "name": "phase5_forecast", "version": "brief.forecast", "role": "tyre_life" }
  ],
  "predicted_outcomes": [
    {
      "option": "undercut_advisory",
      "delta_race_time_s": null,
      "confidence": "low",
      "uncertainty_note": "shadow only; traffic not costed"
    }
  ],
  "phase5_action": { "action": "STAY_OUT", "decision_fresh": true, "target_lap": 22 },
  "evidence": ["phase8_shadow:undercut_opportunity", "phase5:STAY_OUT"],
  "spoken_text": "Undercut looks possible on paper, but it's advisory only. We're staying out per the current call.",
  "guards": {
    "phase5_text": "allowed",
    "phase5_quote": "n/a",
    "grounding": "passed",
    "reason": null
  },
  "llm": {
    "provider": "openai",
    "model": "gpt-4.1-mini",
    "prompt_tokens": 820,
    "completion_tokens": 48,
    "est_cost_usd": 0.0004
  },
  "fallback_reason": null
}
```

**TTS economics:** reuse pattern from `tts_log.py:24-43` for spoken cost fields when needed in report aggregates.

---

## 5. Phase 8 shadow → speakable undercut/overcut

**Today:** `shadow_strategy_evidence` exposes `shadow_label: NOT_A_PIT_CALL` (`tools.py:251-257`); `model_facts._undercut_threat` prefers Phase 5 `strategy.recommendation` then shadow (`model_facts.py:264-279`).

**Target speech rules (new template layer, not LLM invention):**

1. Require `shadow_state == ok` (`tools.py:231-238`).
2. Require recommendation ∈ `undercut_opportunity`, `overcut_opportunity`, `hold_strategy`, `insufficient_evidence` (`model_facts.py:31-33`).
3. Spoken line **must** include uncertainty from shadow fields (`traffic_high`, `evidence_quality` in `tools.py:254-264`) and explicit “advisory / not a pit call”.
4. If Phase 5 `action` is BOX/STAY_OUT, spoken line **quotes** action from facts; shadow cannot override (`conversation.py:1182-1187`).
5. Apply `guard_phase5_text` and `guard_phase5_quote` on final string (`conversation.py:1164-1194`, `orchestrator.py:39-74`).

**Counterfactual overlap:** driver proposals use `proposals.py:1-29` + `evaluate_proposal`; trace links `model_versions.sim` from `counterfactual.py:206-207`.

---

## 6. P6 proactive radio architecture

### 6.1 Loop (per telemetry tick, when live)

```
snapshot/brief tick
  → RaceContextBuilder.build + previous RaceFacts
  → ModelDeltaDetectors (new) + policy.decide()
  → CandidateUtterance[] (each with detector_id, evidence, priority)
  → ProactiveArbiterFilter (dedup, PTT hold, priority)
  → optional LlmProactivePhrase (pick 0–1 lines to speak; phrasing only)
  → guard_phase5_text (mandatory_stop uses action facts — policy.py:459-475)
  → RadioArbiter.submit
  → trace.jsonl kind=proactive_p6
```

Wire site: `LiveRaceEngineer` tick or `LiveTurn` companion thread (exact call site in implementation PR; **not** in `build-1`).

### 6.2 Detectors

**Existing** (`policy.py`):

| detector | topic | priority | lines |
|----------|-------|----------|-------|
| `_critical_lines` / SC | `_TOPIC_SC` | 40 | `policy.py:192-220` |
| `_pit_window_change` | `_TOPIC_WINDOW` | 15 | `policy.py:223-243` |
| `_gap_ahead_crossing` | `gap_ahead` | 15 | `policy.py:261-285` |
| `_gap_behind_crossing` | `gap_behind` | 15 | `policy.py:288-312` |
| `_pace_behind_jump` | `pace_behind` | 15 | `policy.py:315-353` |
| `_wear_slope` | `wear` | 15 | `policy.py:356-371` |
| `_fuel_threshold` | `fuel` | 15 | `policy.py:374-389` |
| `_ers_threshold` | `ers` | 15 | `policy.py:392-407` |
| `_new_damage` | `damage` | 15/40 | `policy.py:410-427` |
| `_new_penalty` | `penalty` | 40 | `policy.py:430-456` |
| `_mandatory_stop` | `mandatory_stop` | 40 | `policy.py:459-475` |

**New (model-grounded, candidate-only):**

| detector_id | Fires when | Evidence sources |
|-------------|------------|------------------|
| `forecast_tyre_cliff` | `tyre_laps_to_cliff` drops below threshold Δ | `model_facts._apply_forecast` `model_facts.py:154-173` |
| `sim_alternative_loss` | `alternative_loss_s` crosses band | `strategy_alternatives` `tools.py:177-192` |
| `shadow_undercut_open` | shadow `undercut_opportunity` fresh | `shadow_strategy_evidence` |
| `counterfactual_large_delta` | `evaluate_proposal` \|delta_s\| > NEAR_TIE_S | `counterfactual.py:35-36`, `212-214` |

LLM receives **only** candidates with `detector_id`, template text, and numeric fields; it may shorten wording or suppress if duplicate/low value — not add facts.

### 6.3 De-duplication, priority, shadow mode

- **V1 / logical dedup:** `RadioArbiter.submit` denies `duplicate_logical` (`arbiter.py:81-83`); `make_logical_key` (`contract.py`); `policy._already_spoken` (`policy.py:132-141`, `note_policy_spoken` `policy.py:126-129`).
- **Audio bus alignment:** priority constants `contract.py:17-23`; proactive commentary at 15, conversation PTT at 20, critical SC/penalty at 40; PTT queues non-critical (`arbiter.py:93-98`).
- **Shadow mode (replay validation):** env `F1_ENGINEER_V2_P6_SHADOW=1` — run detectors + trace + arbiter decisions **without** `VoiceOrchestrator.publish` (mirror replay harness patterns `tests/test_replay_harness.py`). Compare to expectations JSON under `tests/replay/expectations/`.

---

## 7. Model evaluation and production gates

### 7.1 Phase 4 Ridge (display / legacy DE)

- Documented worse-than-naive on all targets: `PHASE_4_VALIDATION.md:222-224`, `FULL ARCHITECTURE.md:137`.
- Engineer V2 exposes Ridge predictions only as facts with `SOURCE_PHASE4_RIDGE` (`model_facts.py:211-214`); speech is informational (`conversation.py:127` prediction intent).
- **Gate:** new `forecast_outlook` / `next_lap_predictions` tools include `beats_naive: false` when `next_lap_time_ms` MAE > naive (`decision_eval.py:212-216` pattern). Spoken predictions must say “model estimate” and prefer **naive** for any **decision** (engineer never decides pit).

### 7.2 Phase 5 forecast + strategy_sim (production path)

- **Forecast** fields drive degradation speech (`tools.py:195-204`, `decision_engine.py:729-735` fuel margin).
- **Simulator** `cost_explicit_stops` is the cost authority for counterfactuals (`strategy_sim.py:841-852`, `counterfactual.py:181-194`).
- **Genuine contribution (document in report):** Phase 5 per-lap model + explicit stop costing chooses alternatives and `alternative_loss_s` on brief; Ridge does not (`strategy_sim.py:4-7` vs Phase 4 header `PHASE_4_VALIDATION.md:3`).

### 7.3 Evaluation plan (offline)

| Step | Action | Artifact |
|------|--------|----------|
| E1 | Re-run `decision_eval` + `PHASE_4_VALIDATION` metrics on stored laps | `reports/phase4_vs_naive.json` |
| E2 | Replay `cost_explicit_stops` vs observed race time on replay captures | `tests/replay/real/*.json` |
| E3 | Ablation: proactive detectors on/off — precision of “worth saying” | shadow P6 logs |
| E4 | Ridge improvement attempt: enable naive fallback in brief `predictions` display only; optional re-fit Ridge only if beats naive on LORO (no change to Phase 5 sim weights without owner sign-off) | `models/phase4/` |

---

## 8. Test plan

| Tier | What | Files / approach |
|------|------|-------------------|
| Unit | Tool adapters, identity, shadow stale | extend `tests/test_v2_tools.py` |
| Unit | `guard_phase5_text` / quote on orchestrator output | `tests/test_engineer_v2_phase5_pit_guard.py`, `tests/test_talkback_integration.py:136-177` |
| Unit | Grounding validator on synthetic tool payloads | new `tests/test_engineer_v2_tool_grounding.py` |
| Unit | Trace schema validation | new `tests/test_engineer_v2_trace.py` (jsonschema) |
| Integration | FakeLlm scripted tool call sequence | extend `FakeLlm` (`llm.py:195-211`) with `ToolScriptLlm` fixture |
| Integration | P6 detector → candidate list | `tests/test_engineer_v2_intro.py` / new policy integration |
| **Not now** | Real OpenAI eval ~$0.05 cap | script `scripts/eval_tool_orchestrator_once.py` (skipped in CI; documents token budget like `llm_openai.py:104-110`) |
| **Never** | `validate_e2e.py` | excluded per project rule |

---

## 9. Work breakdown (small PRs)

| PR | Title | Effort | Delivers |
|----|-------|--------|----------|
| P6-0 | *This design note* | S | `docs/v2/ORCHESTRATOR_P6_DESIGN.md` |
| P6-1 | Trace writer + schema tests | S (~150 LoC) | `trace.jsonl`, no OpenAI |
| P6-2 | Tool registry unify (`engineer_v2/tools_registry.py`) wrapping `v2/tools.py` + new tools | M | read-only handlers, unit tests |
| P6-3 | `F1_ENGINEER_V2_TOOLS=1` loop behind flag; default off | M | `tool_orchestrator.py`, `turn.py` hook |
| P6-4 | Grounding validator + trace integration | M | failures → rules draft |
| P6-5 | Phase 8 speakable templates + guards | S | no new pit authority |
| P6-6 | P6 detectors (model deltas) + shadow replay mode | L | `policy` wiring + env shadow |
| P6-7 | Proactive LLM phrasing (optional) | S | phrasing-only provider |
| P6-8 | Phase 4 evaluation report + naive display gate | M | docs + brief fields |
| P6-9 | Capped live API eval script (manual) | S | not run in CI |

**Effort key:** S = isolated module; M = cross-cutting turn path; L = live tick integration.

---

## 10. Environment flags (summary)

| Flag | Default | Purpose |
|------|---------|---------|
| `F1_ENGINEER_V2_TOOLS` | `0` | Tool-orchestrated turns |
| `F1_ENGINEER_V2_LLM` | off | OpenAI classify/phrase (`turn.py:666-668`) |
| `F1_ENGINEER_V2_LLM_TIMEOUT_S` | 5.0 | Capped by `live_llm_cap_s` (`turn.py:114-143`) |
| `F1_TALKBACK_ACK_S` | 1.5 | Holding ack (`voice_orchestrator.py:128-142`) |
| `F1_ENGINEER_V2_P6_SHADOW` | `0` | Proactive shadow/replay |
| `F1_PG_ENABLED` | `0` | No DB |
| `F1_RADIO_PLANNER` | `rules` | Unchanged |

---

## 11. References (code index)

| Concern | Location |
|---------|----------|
| Pit text guard | `telemetry/engineer_v2/conversation.py:1164-1194` |
| Pit quote guard | `telemetry/voice_talkback/v2/orchestrator.py:39-74` |
| Tool reports | `telemetry/voice_talkback/v2/tools.py:456-487` |
| Turn budget | `telemetry/engineer_v2/turn.py:104-143, 699-723` |
| Proactive policy | `telemetry/engineer_v2/policy.py:46-84` |
| Counterfactual sim | `telemetry/voice_talkback/counterfactual.py:89-207` |
| Strategy cost | `telemetry/strategy_sim.py:841-852` |
| Model facts | `telemetry/engineer_v2/model_facts.py:136-279` |
| Arbiter | `telemetry/engineer_v2/arbiter.py:72-99` |
| V1 bridge | `telemetry/engineer_v2/v1_bridge.py:39-89` |

---

*End of design note. Implementation PRs must not modify `build-1` tag, `main`, or `feature/race-engineer-baseline`.*