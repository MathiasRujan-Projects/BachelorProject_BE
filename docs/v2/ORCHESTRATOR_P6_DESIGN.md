# Orchestrator + P6 Proactive Radio — Design Note (Phase 6)

**Status:** design only at `build-1` (`3ccef67`). No production code in this step.  
**Branch:** `feature/v2-orchestrator`.  
**Scope:** OpenAI **orchestrates** read-only tool calls and phrasing; ML, Phase 5 strategy, and `strategy_sim` remain the reasoning core.

---

## 0. Owner clarifications (20:07 CET)

### 0.1 E0 scope (forecast gate only)

§7.3 **E0** (Phase 5 forecast vs persistence) gates **only** model-dependent proactive messages that need it: today **`forecast_tyre_cliff`** and any **future forecast-derived** proactive candidate. It does **not** gate P6 live wiring as a whole. **Safety** lines (SC, penalty, damage, mandatory stop) and **`sim_alternative_loss`** (simulator-backed via `strategy_alternatives`) may go **production** once **P6’s own** shadow/replay validation (`F1_ENGINEER_V2_P6_SHADOW`, §6.3) passes.

### 0.2 Dynamic tools (not intent-limited)

On the tools path (`F1_ENGINEER_V2_TOOLS=1`), OpenAI **chooses and combines** read-only tools freely for complex questions. In **one model round** it may issue **several parallel `tool_calls`**; **round 2** may request more based on results. The **19 V2 intents** do **not** cap tool selection: intent classify + §3.3 prefetch is a **latency optimisation** and the **flag-off** fallback only. **Unknown or compound** questions use the tool loop (with `_render` fallback on grounding/timeout), **not** default “Say again?” (`turn.py:111`, `conversation.py` draft path). Keep the **shared deadline** and **max 2 model rounds**; each round may carry **N parallel** tool executions (in-process). **Test:** compound question invoking **≥3 tools** (§8, P6-3).

### 0.3 Latency in trace + critical bypass

Each driver-turn trace row carries **per-stage timing**: `latencies.stt_ms`, `latencies.ack_ms`, `llm_calls[i].latency_ms`, each `tools_called[i].latency_ms`, `latencies.tts_ms`, `latencies.speech_end_to_audio_ms`, plus `fallback_reason` (§4.1). **`scripts/trace_latency_summary.py`** reports **p50/p95** from `logs/engineer_v2/trace.jsonl` for live tests.

**Critical communications bypass the LLM** and **preempt** conversational audio: recorded **BOX** / stay-out authority lines (`radio_delivery.py:35-47`), Phase 9 rules-only calls that skip GPT delay (`radio_orchestrator.py:10-11`, `30-33`), V2 **priority 40** preemption (`voice_orchestrator.py:567-588`, `arbiter.py:91-99`), and `LiveTurn.preempt_critical` (`turn.py:413-414`). Safety SC / damage / critical tyre-fuel templates on the P6 path use **recorded** or **rules** lines without `tool_orchestrator`.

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

- **Caps:** `telemetry/engineer_v2/turn.py:104-107` (`STT_CAP_S=2.5`, `TURN_BUDGET_S=12.0`); LLM wall clock from `live_llm_cap_s()` at `turn.py:133-143` (min of env timeout and `12 − talkback_synth_cap`; **5.0 s** at defaults).
- **Holding ack:** armed after STT ends (`turn.py:486`); fires after `max(0, ack_delay_s() − since_speech_end)` default **1.5 s** (`voice_orchestrator.py:128-142`, `turn.py:251`).
- **OpenAI today:** `classify_intent` / `phrase` via Chat Completions (`llm_openai.py:217`, `llm_openai.py:253`); config defaults at `llm_openai.py:71-79`; live turns pass `timeout_s=self.llm_cap_s` (`turn.py:683`), not the config’s 1.5 s alone.
- **Grounding today:** `phrasing_grounded` (`llm.py:255-301`) on phrase output; rules draft from `_render` in `conversation.py`.

### 1.2 V1 talkback path (parallel entry)

`telemetry/voice_talkback/v2/orchestrator.py:122-175` — `collect_tools(ctx)` attaches read-only `ToolReport`s; answer still from `answer_text` + `guard_phase5_quote`. Tools are **metadata only**, not spoken.

### 1.3 Unknown-question fallback

`telemetry/engineer_v2/v1_bridge.py:39-89` — `UNKNOWN` + question class → capped V1 `answer_text`, then `guard_phase5_quote` + `guard_phase5_text`. Under the tool-orchestrator path this is **one tool inside** the shared LLM deadline, not an extra 2.0 s stack.

### 1.4 Proactive radio (designed, not live)

`telemetry/engineer_v2/policy.py:46-84` — pure `decide(previous, facts, dialogue, ptt_down)`; **`policy.py` is not imported on the live stack** (`docs/diagrams/notes/D10_notes.md:24`, `voice_orchestrator.py` imports only `intro.py` per `D10_notes.md:37`).

### 1.5 Safety BOX clips (bypass orchestrator)

Recorded safety BOX lines (in-lap repair, critical tyre, mandatory stop templates) are emitted on the existing Phase 9 / race-engineer path and **never** enter `tool_orchestrator` or proactive LLM phrasing. Fresh operational **BOX** from Phase 5 is **quoted** in conversation (`conversation.py:1167-1168`, `policy.py:467-474` mandatory text quotes `action`). The model **never** writes `brief.action` and **never** calls `decide`, `simulate`, or `search_plans` (`v2/orchestrator.py:17-18`, §2.1).

---

## 2. Target: tool-orchestrated turns (`F1_ENGINEER_V2_TOOLS=1`)

### 2.1 Principle

The LLM is a **controller**, not a strategist:

1. Interpret driver text (intent + slots).
2. Call **read-only** tools (below).
3. Produce spoken text that **states tool findings**; **every number** in speech must appear in a tool `result` (or `basis`) payload.
4. Never write `brief.action`, never call `decide`, `simulate`, or `search_plans`.

When `F1_ENGINEER_V2_TOOLS` is unset/`0`, keep the current `ConversationLayer` path (`turn._resolve_llm` at `turn.py:663-697`, `conversation.py:1197-1265`).

**Fallback only:** `conversation._render` → rules draft → optional phrase runs when grounding fails, the shared LLM deadline is hit, or `F1_ENGINEER_V2_TOOLS=0`. It is **not** the success path for the orchestrator.

### 2.2 Function-calling loop (new module: `telemetry/engineer_v2/tool_orchestrator.py`)

Uses the **existing Chat Completions client** in `llm_openai.py` extended with `tools[]` / tool-choice (same HTTP surface as `classify_intent` / `phrase`, not a new SDK).

```
DriverQuestion
  → STT completes → arm holding ack (`turn.py:486`, `turn.py:251`)
  → single worker thread with deadline = live_llm_cap_s()  [default 5.0 s, turn.py:133-143]
  → build RaceFacts (RaceContextBuilder.build, context.py:537-543)
  → merge_beside_race_facts (model_facts.py:384+)
  → optional prefetch hints (§3.3; not a tool whitelist)
  → at most **two model rounds** (round 1: parallel tool_calls + optional speak; round 2: more tools or final phrasing)
        each HTTP timeout = remaining time until deadline
        each round may execute **N parallel** read-only tool handlers in-process (turn.py:699-723)
  → SUCCESS: model utterance grounded in tool payloads only
  → FALLBACK: conversation._render(intent, …) + FakeLlm/phrase (same guards)
  → guard_phase5_text
  → trace.jsonl append
  → Utterance → arbiter
```

**Latency (one shared deadline after STT):**

| Stage | Behaviour | Reference |
|-------|-----------|-----------|
| STT | ≤ 2.5 s; **ends before** ack is armed | `turn.py:104`, `turn.py:486` |
| Shared orchestration | ≤ `live_llm_cap_s()` (**5.0 s** default) | `turn.py:133-143` |
| Holding ack delay | `max(0, ack_delay_s() − since_speech_end)`; parallel to orchestration | `turn.py:251`, `voice_orchestrator.py:128-142` |
| OpenAI calls | **Max 2 rounds**; each round may include **N parallel** `tool_calls`; per-request timeout = time left | §0.2 |
| V1 bridge | Only as `v1_bridge_answer` **inside** the 5 s budget | §3.2 |
| TTS | ≤ `talkback_synth_cap_s()` default 6 s | `voice_orchestrator.py:35-36`, `turn.py:140` |
| **Post-STT path** | **5 s** orchestration + **6 s** TTS (`live_llm_cap_s` + `talkback_synth_cap_s`, `turn.py:133-143`, `turn.py:140`) | design |
| STT (wall clock) | up to **2.5 s** **before** post-STT join | `turn.py:104`, `turn.py:486` |

`TURN_BUDGET_S = 12` (`turn.py:106`) caps the **post-STT** orchestration+TTS slice, not STT itself. **Speech-end → audio-done** can therefore exceed 12 s when STT uses the full 2.5 s (2.5 + 5 + 6 = 13.5 s worst case). Do **not** assume 2.5 + 5 + 6 ≤ 12.

No separate `max_rounds=3` loop; no extra 2.0 s V1 bridge on top of `live_llm_cap_s()` (pass `timeout_s=<time left>` to `bridge_question` or the 2.0 s default applies — `v1_bridge.py:62`).

### 2.3 Grounding validator (orchestrator path)

1. **Numeric (success path):** every spoken number must appear in a **tool** `result`/`basis` field allowed for that turn (stricter than draft-only `llm.py:279-282`).
2. **Pit words:** `guard_phase5_text` (`conversation.py:1164-1194`) + `_call_order_supported` (`llm.py:328-341`).
3. **Tool claims:** `tool_results_grounded(spoken, tool_payloads)` — reject claims not backed by payloads (`llm.py:255-301` pattern).
4. **Phase 8 / undercut:** §5 gates before any advisory number is speakable.

On failure → **`conversation._render` fallback** (`llm.py:344-362` pattern).

---

## 3. Read-only tool catalog

All tools return an envelope compatible with `ToolReport` (`voice_talkback/v2/contract.py:109-128`). Trace rows store each tool’s full `ToolReport.public()` shape (`contract.py:119-127`).

### 3.1 Already implemented (`telemetry/voice_talkback/v2/tools.py`)

| Tool | Wraps | Backend entry |
|------|--------|----------------|
| `current_race_state` | Live snapshot fields on `RaceContext` | `build_context` via ctx (`tools.py:45-62`, `context.py:547`) |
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
| `prerace_strategy_snapshot` | Phase 10 `load_snapshot` | `tools.py:378-453` |

`collect_tools` registry: `tools.py:456-487`.

### 3.2 New tools (orchestrator PR 2+)

| Tool | Wraps | Backend function |
|------|--------|------------------|
| `get_telemetry_snapshot` | Raw `/telemetry` slice | `LiveTurn.snapshot_provider` (`turn.py:699-704`) |
| `get_phase5_brief` | Current brief dict | `LiveTurn.brief_provider` (`turn.py:705-710`) |
| `get_race_facts` | `RaceFacts` + `ModelFacts` public view | `RaceContextBuilder.build` (`context.py:537-543`) + `merge_beside_race_facts` (`model_facts.py:384`) |
| `forecast_outlook` | Read `brief["forecast"]` when `available` + fresh brief | Direct brief read (`model_facts.py:136-173`); **`beats_naive`** only from §7.3 E0 artifact (`reports/phase5_forecast_vs_persistence.json`) — **`false` until that file exists**; never from Ridge `naive_*` keys |
| `next_lap_predictions` | Read `brief["predictions"]` including Ridge + `naive_next_lap_time_ms`, `naive_next_wear_delta`, `naive_next_fuel_kg` | `decision_engine.py:1178-1180`; **`beats_naive`** = Ridge beats those naive fields per target; `_apply_predictions` does not copy naive keys (`model_facts.py:176-216`) |
| `evaluate_stop_counterfactual` | Lap/compound what-if | Build `RaceContext` via `build_context(snapshot, brief, shadow)`; call `evaluate_proposal(ctx, lap, compound=..., two_stop=...)` (`counterfactual.py:89-207`); `cost_explicit_stops` (`strategy_sim.py:841-852`). Missing `cost_basis` → `status=insufficient_data`, **no** `delta_s` (`counterfactual.py:147-151`) |
| `weather_speech_bundle` | Grounded weather Q&A | `weather_speech.snap_from_value` (`weather_speech.py:53-69`), `speak_weather_answer` (`weather_speech.py:217`) |
| `v1_bridge_answer` | Residual unknowns | Build `RaceContext` with `build_context`; then `bridge_question(question, ctx, facts, timeout_s=<time left>)` — omitting `timeout_s` uses the **2.0 s** default (`v1_bridge.py:54-62`); expects talkback `RaceContext`, not `RaceFacts` alone (`v1_bridge.py:70-72`) |

**Example JSON Schema — `evaluate_stop_counterfactual`:** parameters `lap`, optional `compound`, `two_stop`; return mirrors `evaluate_proposal` with `status`, `delta_s`, `uncertainty`, `model_versions`.

**Example — `forecast_outlook` return (tool reads brief directly):**

```json
{
  "available": true,
  "source": "phase5_forecast",
  "tyre_laps_to_cliff": 4,
  "wear_rate_pct": 2.1,
  "slope_ms_per_lap": 35.0,
  "fuel_margin_laps": 1.2,
  "decision_fresh": true,
  "beats_naive": false,
  "evaluation_note": "Set true only when reports/phase5_forecast_vs_persistence.json (E0) says forecast beats persistence"
}
```

### 3.3 Intent → prefetch hints (optional, not exclusive)

When `F1_ENGINEER_V2_TOOLS=0`, intents still drive `conversation._render` (`llm.py:22-39`). When tools are on, the model may call **any** catalog tool; the table below is injected as **hints** only (warm-cache / lower latency):

| Intent hint | Suggested first tools |
|-------------|----------------------|
| `SHOULD_BOX` | `operational_strategy`, `pit_window`, `strategy_alternatives` |
| `EXTEND_STINT` / `TYRE_STATUS` | `tyre_state`, `degradation_estimate`, `forecast_outlook` |
| `PACE*` / `GAP*` / `CAR_*` | `relevant_telemetry`, `opponent_recent_laps`, `player_recent_laps` |
| `WEATHER` | `race_conditions`, `weather_speech_bundle` |
| `UNKNOWN` / compound | start from `get_race_facts`; add tools until answered or deadline |

Compound / multi-topic questions **must not** stop at “Say again?”; they continue the tool loop until grounded speech or `_render` fallback (§0.2).

---

## 4. TRACE RECORD (JSONL)

**Path:** `logs/engineer_v2/trace.jsonl` (parent pattern: `dialogue_state.py:13-14`).

### 4.1 Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "title": "EngineerV2TraceRecord",
  "type": "object",
  "required": [
    "trace_id", "timestamp_utc", "session_uid", "lap", "kind",
    "trigger", "telemetry_inputs", "tools_called",
    "models_used", "predicted_outcomes", "phase5_action",
    "evidence", "spoken_text", "guards", "llm_calls", "candidates", "fallback_reason", "latencies"
  ],
  "properties": {
    "trace_id": { "type": "string" },
    "timestamp_utc": { "type": "string", "format": "date-time" },
    "session_uid": { "type": ["string", "null"] },
    "lap": { "type": ["integer", "null"] },
    "kind": { "enum": ["driver_turn", "proactive_p6"] },
    "trigger": { "type": "object" },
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
        "required": ["name", "args", "latency_ms", "available", "basis", "result", "error"],
        "properties": {
          "name": { "type": "string" },
          "args": { "type": "object" },
          "latency_ms": { "type": "number" },
          "available": { "type": "boolean" },
          "basis": { "type": "object" },
          "result": { "type": "object" },
          "error": { "type": ["string", "null"] }
        }
      }
    },
    "models_used": {
      "type": "array",
      "items": {
        "type": "object",
        "required": ["name", "version"],
        "properties": {
          "name": { "type": "string" },
          "version": { "type": "string" },
          "role": { "type": "string" }
        }
      }
    },
    "predicted_outcomes": { "type": "array" },
    "phase5_action": {
      "type": "object",
      "required": ["action", "decision_fresh"],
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
      "required": ["phase5_text", "grounding", "reason"],
      "properties": {
        "phase5_text": { "enum": ["allowed", "held"] },
        "phase5_quote": { "enum": ["allowed", "stripped", "n/a"] },
        "grounding": { "enum": ["passed", "rejected", "n/a"] },
        "reason": { "type": ["string", "null"] }
      }
    },
    "llm_calls": {
      "type": "array",
      "items": {
        "type": "object",
        "required": ["model", "prompt_tokens", "completion_tokens", "est_cost_usd"],
        "properties": {
          "model": { "type": "string" },
          "prompt_tokens": { "type": "integer" },
          "completion_tokens": { "type": "integer" },
          "est_cost_usd": { "type": "number" },
          "role": { "enum": ["prefetch", "speak", "proactive_phrase"] }
        }
      }
    },
    "candidates": {
      "type": "array",
      "description": "Proactive turns only: detector output before LLM phrasing",
      "items": {
        "type": "object",
        "required": ["detector_id", "evidence", "spoken_candidate", "disposition"],
        "properties": {
          "detector_id": { "type": "string" },
          "evidence": { "type": "array", "items": { "type": "string" } },
          "spoken_candidate": { "type": "string" },
          "disposition": { "enum": ["kept", "dropped"] }
        }
      }
    },
    "fallback_reason": { "type": ["string", "null"] },
    "latencies": {
      "type": "object",
      "required": ["stt_ms", "ack_ms", "tts_ms", "speech_end_to_audio_ms"],
      "properties": {
        "stt_ms": { "type": ["number", "null"] },
        "ack_ms": { "type": ["number", "null"] },
        "tts_ms": { "type": ["number", "null"] },
        "speech_end_to_audio_ms": { "type": ["number", "null"] },
        "orchestration_ms": { "type": ["number", "null"] }
      }
    }
  }
}
```

`llm_calls[]` items add optional **`latency_ms`**. `basis`, `result`, and `error` on each tool align with `ToolReport.public()` (`contract.py:119-127`; basis pattern `tools.py:15-22`). Driver turns set **`candidates`: []`** (required field).

### 4.1.2 Live-test latency summary

`scripts/trace_latency_summary.py` reads `logs/engineer_v2/trace.jsonl` and prints **p50/p95** for `stt_ms`, `ack_ms`, each LLM round, tool latency, `tts_ms`, and `speech_end_to_audio_ms` (P6-1).

### 4.1.1 `candidates` on driver turns

`candidates` is required on every trace row. Driver turns use an empty array; proactive rows populate §6 detectors before phrasing.

### 4.2 Example row (driver turn, undercut — valid per §5)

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
      "basis": { "session_uid": "2700679692537707", "live_lap": 19, "completed_lap": 18, "decision_fresh": true, "decision_age_s": 3.1 },
      "result": {
        "shadow_label": "NOT_A_PIT_CALL",
        "recommendation": "undercut_opportunity",
        "undercut_overcut": { "feasible": true, "traffic_high": true }
      },
      "error": null
    },
    {
      "name": "strategy_alternatives",
      "args": {},
      "latency_ms": 0.1,
      "available": true,
      "basis": { "session_uid": "2700679692537707", "live_lap": 19, "completed_lap": 18, "decision_fresh": true, "decision_age_s": 3.1 },
      "result": { "alternative_loss_s": 2.4, "alternative": "undercut" },
      "error": null
    },
    {
      "name": "operational_strategy",
      "args": {},
      "latency_ms": 0.1,
      "available": true,
      "basis": { "session_uid": "2700679692537707", "live_lap": 19, "completed_lap": 18, "decision_fresh": true, "decision_age_s": 3.1 },
      "result": { "action": "STAY_OUT", "target_lap": 22 },
      "error": null
    }
  ],
  "models_used": [
    { "name": "phase8_shadow", "version": "shadow_file" },
    { "name": "phase5_sim", "version": "alternative_loss_s" }
  ],
  "predicted_outcomes": [
    {
      "option": "undercut_advisory",
      "delta_race_time_s": 2.4,
      "confidence": "low",
      "uncertainty_note": "traffic not costed; no validated uncertainty"
    }
  ],
  "phase5_action": { "action": "STAY_OUT", "decision_fresh": true, "target_lap": 22 },
  "evidence": ["shadow:undercut_opportunity", "sim:alternative_loss_s=2.4", "phase5:STAY_OUT"],
  "spoken_text": "Undercut could cost about 2.4 seconds versus the published plan — advisory only, not a pit call. Traffic not costed. Current call is stay out.",
  "guards": {
    "phase5_text": "allowed",
    "phase5_quote": "n/a",
    "grounding": "passed",
    "reason": null
  },
  "llm_calls": [
    {
      "model": "gpt-4.1-mini",
      "prompt_tokens": 640,
      "completion_tokens": 52,
      "est_cost_usd": 0.0003,
      "latency_ms": 820.5,
      "role": "prefetch"
    },
    {
      "model": "gpt-4.1-mini",
      "prompt_tokens": 420,
      "completion_tokens": 38,
      "est_cost_usd": 0.0002,
      "latency_ms": 410.2,
      "role": "speak"
    }
  ],
  "latencies": {
    "stt_ms": 1100.0,
    "ack_ms": 1500.0,
    "tts_ms": 2200.0,
    "speech_end_to_audio_ms": 5800.0,
    "orchestration_ms": 1230.7
  },
  "candidates": [],
  "fallback_reason": null
}
```

**TTS economics:** `tts_log.py:24-43`.

---

## 5. Phase 8 shadow → speakable undercut/overcut

**Today:** `shadow_strategy_evidence` labels `NOT_A_PIT_CALL` (`tools.py:251-257`); recommendations ∈ `model_facts._UNDERCUT_KEYS` (`model_facts.py:31-33`).

**Speak only when all hold:**

1. `shadow_state == "ok"` as set on the context (`telemetry/voice_talkback/context.py:457` when shadow data is present and not stale/other-session); `shadow_strategy_evidence` returns unavailable for `missing` / `other_session` / `stale` (`tools.py:231-238`).
2. `recommendation` ∈ `{undercut_opportunity, overcut_opportunity, hold_strategy, insufficient_evidence}`.
3. **Sim figure present:** `strategy_alternatives.alternative_loss_s` **or** `evaluate_proposal.delta_s` on the same turn (shadow label alone is insufficient — no “looks possible” wording). Missing published `cost_basis` → `evaluate_proposal` returns `status=insufficient_data` with no `delta_s` (`counterfactual.py:147-151`).
4. Uncertainty stated explicitly, including **“traffic not costed”** and/or **“no validated uncertainty”** (`counterfactual.py:121`, `counterfactual.py:103-104`).
5. If no sim number → spoken answer is **unavailable** for undercut/overcut (or `_render` fallback without inventing a figure).
6. Line includes **not a pit call**; quotes `facts.action` when BOX/STAY_OUT (`conversation.py:1182-1187`).
7. `guard_phase5_text` + `guard_phase5_quote` on output (`conversation.py:1164-1194`, `orchestrator.py:39-74`).

Driver lap proposals: `telemetry/engineer_v2/proposals.py` (`evaluate_proposal` import `proposals.py:29`); trace `model_versions.sim` from `counterfactual.py:206-207`.

---

## 6. P6 proactive radio architecture

### 6.1 Loop (named tick thread — **not** in UDP handler)

Run on a dedicated **`engineer_v2_p6_tick`** thread (periodic, e.g. 1 Hz), fed by the same snapshot/brief readers as `LiveTurn`. **Do not** call from the UDP receive loop.

```
tick thread: snapshot + brief
  → RaceContextBuilder.build + previous RaceFacts
  → policy.decide() + ModelDeltaDetectors (production-speakable subset only)
  → CandidateUtterance[] (detector_id, evidence, template text, priority)
  → ProactiveArbiterFilter (dedup, PTT hold)
  → LlmProactiveStructured (`F1_ENGINEER_V2_P6_LLM`): JSON {keep|drop, variant_id, priority, reason}; spoken line from vetted templates (`p6_render.py`) — **never** free-text paraphrase or new facts
  → guard_phase5_text (safety lines quote action where required)
  → RadioArbiter.submit (or shadow-only publish skip)
  → trace.jsonl kind=proactive_p6 + candidates[]
```

`policy.py` wiring is new; today it is test-only (`D10_notes.md:24`).

### 6.2 Detectors

**Safety / operational (always eligible; quote current Phase 5 action on BOX paths):**

| Source | topic | priority | Reference |
|--------|-------|----------|-----------|
| SC deploy/clear | `safety_car` | 40 | `policy.py:192-220` |
| Penalty | `penalty` | 40 | `policy.py:430-456` |
| Damage | `damage` | commentary | `policy.py:410-427` |
| Mandatory stop | `mandatory_stop` | 40 | `policy.py:459-475` |
| Pit window change | `pit_window` | 15 | `policy.py:223-243` |
| Gap / pace / wear / fuel / ERS | see topics below | 15 | `policy.py:261-407` |

Wear proactive topic is **`tyre_wear`** (`policy.py:35`, `policy.py:356-371`).

**Production-speakable strategy candidates (model-grounded; LLM may phrase or drop only):**

| detector_id | Fires when | Evidence |
|-------------|------------|----------|
| `forecast_tyre_cliff` | `brief.forecast.tyre_laps_to_cliff` crosses threshold **and** `forecast_outlook.beats_naive` is **true** (E0 file only, §7.3) | **shadow** until `reports/phase5_forecast_vs_persistence.json` exists and passes |
| `sim_alternative_loss` | `alternative_loss_s` crosses band | `strategy_alternatives` `tools.py:177-192` |

**Shadow / conditional (not production-speakable until gates pass):**

| detector_id | Rule |
|-------------|------|
| `shadow_undercut_open` | §5: shadow rec + sim figure; otherwise trace only |
| `counterfactual_large_delta` | Only when driver **actually proposed a lap** this session (`proposals.py` / memory pending); not on generic ticks |

**Other `policy.py` detectors** (gaps, pace, fuel, ERS) stay as today; they do not require LLM invention.

### 6.3 De-duplication, priority, shadow mode

- **Dedup:** `RadioArbiter.submit` `duplicate_logical` (`arbiter.py:81-83`); `policy._already_spoken` (`policy.py:132-141`).
- **Priority:** `contract.py:17-23`; PTT hold `arbiter.py:93-98`.
- **Shadow mode:** `F1_ENGINEER_V2_P6_SHADOW=1` — detectors + `candidates[]` + trace; no `VoiceOrchestrator.publish` (replay: `tests/test_replay_harness.py`).

### 6.4 P6 production gates

| Gate | What it blocks | What it does **not** block |
|------|----------------|----------------------------|
| **P6 shadow** (`F1_ENGINEER_V2_P6_SHADOW` replay) | First **production** proactive publish | — |
| **E0** (§7.3) | **`forecast_tyre_cliff`** and future **forecast-derived** proactive candidates only | Safety lines, `sim_alternative_loss`, gap/fuel/ERS commentary |

**P6-6** enables the tick thread in **shadow** first; **production** proactive speech rolls out per-detector: sim + safety when shadow passes; forecast cliff only after E0 file passes (§0.1).

---

## 7. Model evaluation and production gates

### 7.1 Phase 4 Ridge (display-only)

- Worse-than-naive: `PHASE_4_VALIDATION.md:222-224`.
- Ridge in speech must say **“model estimate”**; **`beats_naive: false`** on `next_lap_predictions` tool output.
- Models **not beating naive** stay **shadow**: cannot feed a **production sentence** or any pit decision (`model_facts.py:211-214` is display path only).
- Engineer never uses Ridge for BOX/STAY_OUT.

### 7.2 Phase 5 forecast + strategy_sim (production path)

- **Forecast** informs MANAGE_FUEL-style modes when margin tight (`decision_engine.py:729-735` lists `MANAGE_FUEL` in applicable modes).
- **Simulator** `cost_explicit_stops` for counterfactuals (`strategy_sim.py:841-852`, `counterfactual.py:181-194`).
- **Contribution:** Phase 5 per-lap model + stop costing sets `alternative_loss_s` on brief (`strategy_sim.py:4-7`); Ridge does not.

### 7.3 Evaluation plan (offline)

| Step | Action | Artifact |
|------|--------|----------|
| **E0** | Phase 5 **forecast** vs **persistence baseline** on replay laps — **required only** before **`forecast_tyre_cliff`** (and future forecast-derived proactive candidates) leave shadow; **not** a global P6 gate | `reports/phase5_forecast_vs_persistence.json` |
| E1 | Phase 4 `decision_eval` + `PHASE_4_VALIDATION` | `reports/phase4_vs_naive.json` |
| E2 | `cost_explicit_stops` vs observed race time | `tests/replay/real/*.json` |
| E3 | P6 shadow ablation | `logs/engineer_v2/trace.jsonl` `candidates[]` |
| E4 | Ridge re-fit only if LORO beats naive; display-only until then | `models/phase4/` |

**`beats_naive` split:** `next_lap_predictions.beats_naive` compares Ridge outputs in `brief["predictions"]` to `naive_next_lap_time_ms`, `naive_next_wear_delta`, and `naive_next_fuel_kg` (`decision_engine.py:1178-1180`). **`forecast_outlook.beats_naive`** comes **only** from the E0 persistence report (`reports/phase5_forecast_vs_persistence.json`); it is **`false` until that file exists**, so `forecast_tyre_cliff` stays shadow. Never compute the forecast flag from Ridge naive keys.

---

## 8. Test plan

| Tier | What | Files / approach |
|------|------|-------------------|
| Unit | Tool adapters, identity, shadow stale | `tests/test_v2_tools.py` |
| Unit | Pit guards | `tests/test_engineer_v2_phase5_pit_guard.py`, `tests/test_talkback_integration.py:136-177` |
| Unit | Grounding on tool payloads | `tests/test_engineer_v2_tool_grounding.py` |
| Unit | Trace schema + latencies | `tests/test_engineer_v2_trace.py` |
| Integration | FakeLlm / scripted tool sequence | `llm.py:195-211`, `ToolScriptLlm` |
| Integration | Compound question **≥3 parallel tools** (tools flag on) | P6-3 `tests/test_engineer_v2_tool_orchestrator.py` |
| Integration | P6 candidates | policy + tick tests |
| **Not now** | Real OpenAI ~$0.05 | `scripts/eval_tool_orchestrator_once.py`; `llm_openai.py:104-110` |
| **Never** | `validate_e2e.py` | excluded |

---

## 9. Work breakdown (small PRs)

| PR | Title | Effort | Delivers |
|----|-------|--------|----------|
| P6-0 | *This design note* | S | `docs/v2/ORCHESTRATOR_P6_DESIGN.md` |
| P6-1 | Trace writer + schema tests + `trace_latency_summary.py` | S | `trace.jsonl`, §4.1 latencies |
| P6-2 | Tool registry + new tools (§3.2) | M | read-only handlers |
| P6-3 | `F1_ENGINEER_V2_TOOLS=1` + **grounding validator in same PR**; default off | M | `tool_orchestrator.py`, `turn.py` |
| P6-5 | Grounded undercut/overcut speech (§5) | S | sim+shadow gates |
| P6-6 | P6 tick thread + detectors; shadow then staged production (§6.4) | L | `F1_ENGINEER_V2_P6_SHADOW` |
| P6-7 | Proactive structured variant JSON (`p6_phrase.py`, `p6_render.py`) | S | **done** — ≤1 line / tick; `F1_ENGINEER_V2_P6_LLM` |
| P6-8 | Model eval: E0 artifact + `beats_naive` on tools; **E0 unblocks forecast cliff only** | M | §7.3; see §9.1 |
| P6-9 | Capped live API eval (manual) | S | not in CI |

(P6-4 merged into P6-3 per review.)

**Effort key:** S / M / L = isolated / cross-cutting / live integration.

### 9.1 P6-8 slice (E0 forecast report — **next PR**)

**Goal:** Offline **E0** from §7.3 so `reports/phase5_forecast_vs_persistence.json` can gate **`forecast_tyre_cliff`** without blocking `sim_alternative_loss` or safety detectors (§0.1).

| Deliverable | Location | Acceptance |
|-------------|----------|------------|
| E0 replay runner | `scripts/eval_phase5_forecast_vs_persistence.py` (new) | Reads replay fixtures under `tests/replay/`; compares Phase 5 tyre-cliff / wear forecast vs a lap-to-lap **persistence** baseline; writes JSON; `F1_PG_ENABLED=0`, no production DB |
| Artifact schema | `reports/phase5_forecast_vs_persistence.json` | **`beats_persistence`** (bool, required); `generated_at_utc`, `laps_evaluated`, `sources[]` recommended; read by `forecast_beats_naive_from_e0()` (`tools_registry.py:80-91`) — **never** from Ridge `naive_*` keys |
| Tool surface | `telemetry/engineer_v2/tools_registry.py` | `forecast_outlook.beats_naive` stays E0-only (tests: `tests/test_engineer_v2_tools_registry.py`) |
| Shadow detector | `telemetry/engineer_v2/p6_tick.py` | `detect_forecast_tyre_cliff`: candidate only when forecast available + fresh brief; **shadow** until E0 file passes; trace `candidates[]` |
| Tests | `tests/test_e0_forecast_report.py` (new), P6 tick tests | Fixture artifact in tmp; false-without-file regression; cliff detector does not speak in shadow without E0 |

**Empty tool rows + proactive drop (P6-7):** valid `drop` is honored without tool rows (fail-safe silence); `keep` requires rows for grounding.

**Out of scope here:** P6-9 capped live API eval; Ridge per-target `next_lap_predictions.beats_naive` (E1).

**E0 gate (Nov 2026, `tests/replay/real` only):** configurable `F1_E0_MIN_LAPS` (default 200) and `F1_E0_MAE_MARGIN` (default 5%). Phase 5 must beat **both** `naive_last` and `naive_stint_mean` on wear horizons 1/3/5 and on laps-to-cliff when scored, on aggregate **and** fold majority. Current corpus: **109** scored h=1 wear rows (`insufficient_laps`); wear MAE h1 phase5 **0.118** vs stint_mean **0.118** (phase5 does not clear 5% margin vs stint_mean). **`beats_persistence` stays `false`** → `forecast_tyre_cliff` remains **shadow**.

**Laps-to-cliff metric:** scored rows need a tyre cliff prior and enough future laps in each replay stint; many real fixtures lack both, so the artifact often reports **`laps_to_cliff.n = 0`** until replay coverage improves. The gate does not treat zero cliff rows as a pass.

### 9.2 P6-9 slice (capped live API eval — **manual**)

**Why next:** P6-8 (E0) is merged; offline gates and shadow detectors are in place. P6-9 is the design’s last planned P6 slice before E1 work — it gives operators a **capped** paid-key session (Mathias req. 3: E2E latency + cost, critical lines bypassing the LLM).

| Deliverable | Location | Acceptance |
|-------------|----------|------------|
| Caps / budget | `telemetry/engineer_v2/p6_live_eval_budget.py` | Pre-call gate: `max_calls_openai`, `max_calls_elevenlabs`, `max_tokens_per_call`, `max_usd_total`, `max_wall_s` |
| Runner | `telemetry/engineer_v2/p6_live_eval_runner.py` | Fixed scenarios: driver tools, **critical_rules** (no LLM), P6 shadow tick, TTS; p50/p95 on e2e ms |
| Report | `reports/p6_live_api_eval.json` (gitignored) | Per-call `est_cost_usd`; trace append for driver + proactive turns |
| CLI | `scripts/run_p6_live_api_eval.py` | Dry-run default; live below |

**Operator command (keys in `.env` / `ElevenLabs-Radio/.env` only — never logged):**

```bash
F1_P6_LIVE_EVAL=1 F1_PG_ENABLED=0 F1_RADIO_PLANNER=rules \
python3 scripts/run_p6_live_api_eval.py --live
```

**Not in CI:** pytest uses dry-run / mocked gateways only; cap tests assert the blocked call is never made.

---

## 10. Environment flags (summary)

| Flag | Default | Purpose |
|------|---------|---------|
| `F1_ENGINEER_V2_TOOLS` | `0` | Tool-orchestrated turns |
| `F1_ENGINEER_V2_LLM` | off | OpenAI (`turn.py:666-668`) |
| `F1_ENGINEER_V2_LLM_TIMEOUT_S` | 5.0 | Capped by `live_llm_cap_s` (`turn.py:114-143`) |
| `F1_TALKBACK_ACK_S` | 1.5 | Holding ack (`voice_orchestrator.py:128-142`) |
| `F1_ENGINEER_V2_P6_SHADOW` | `0` | Proactive shadow/replay |
| `F1_ENGINEER_V2_P6_LLM` | `0` | Structured proactive variant JSON (`p6_phrase.py`, `p6_render.py`) |
| `F1_P6_LIVE_EVAL` | `0` | P6-9 manual live eval arm (`run_p6_live_api_eval.py --live`) |
| `F1_P6_LIVE_EVAL_MAX_TURNS` | `5` | Cap live eval turns (P6-9) |
| `F1_P6_LIVE_EVAL_MAX_OPENAI` | `10` | Cap OpenAI HTTP calls (P6-9) |
| `F1_P6_LIVE_EVAL_MAX_ELEVENLABS` | `10` | Cap ElevenLabs TTS calls (P6-9) |
| `F1_P6_LIVE_EVAL_MAX_TOKENS` | `4096` | Cap tokens estimate per OpenAI call (P6-9) |
| `F1_P6_LIVE_EVAL_MAX_USD` | `0.50` | Cap total estimated USD (P6-9) |
| `F1_ENGINEER_V2_P6_LANGUAGE` | `en` | Proactive templates (`it` / `it-IT` / `it_IT` only for Italian) |
| `F1_P6_LIVE_EVAL_MAX_WALL_S` | `120` | Cap live eval wall clock seconds (P6-9) |
| `F1_PG_ENABLED` | `0` | No DB |
| `F1_RADIO_PLANNER` | `rules` | Unchanged |

---

## 11. References (code index)

| Concern | Location |
|---------|----------|
| Pit text guard | `telemetry/engineer_v2/conversation.py:1164-1194` |
| Pit quote guard | `telemetry/voice_talkback/v2/orchestrator.py:39-74` |
| Tool reports | `telemetry/voice_talkback/v2/tools.py:456-487` |
| Turn budget / STT / ack arm | `telemetry/engineer_v2/turn.py:104-143`, `turn.py:251`, `turn.py:486`, `turn.py:699-723` |
| LLM resolve (live cap) | `telemetry/engineer_v2/turn.py:663-697` |
| OpenAI client | `telemetry/engineer_v2/llm_openai.py:71-79`, `llm_openai.py:217`, `llm_openai.py:253` |
| Proactive policy (not live) | `telemetry/engineer_v2/policy.py:46-84`; `docs/diagrams/notes/D10_notes.md:24` |
| Proposals / counterfactual | `telemetry/engineer_v2/proposals.py:29`, `telemetry/voice_talkback/counterfactual.py:89-207` |
| Strategy cost | `telemetry/strategy_sim.py:841-852` |
| Brief predictions / naive | `telemetry/decision_engine.py:1178-1180` |
| MANAGE_FUEL applicability | `telemetry/decision_engine.py:729-735` |
| Model facts (no naive in _apply) | `telemetry/engineer_v2/model_facts.py:136-216` |
| Weather speech | `telemetry/engineer_v2/weather_speech.py:53`, `weather_speech.py:217` |
| V1 bridge | `telemetry/voice_talkback/v2/orchestrator.py:39-74`, `telemetry/engineer_v2/v1_bridge.py:54-72` |
| Arbiter | `telemetry/engineer_v2/arbiter.py:72-99` |
| ToolReport.public | `telemetry/voice_talkback/v2/contract.py:119-127` |

---

*End of design note. Implementation PRs must not modify `build-1` tag, `main`, or `feature/race-engineer-baseline`.*