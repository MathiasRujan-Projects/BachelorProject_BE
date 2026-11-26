# Orchestrator Build 2.3 (`build-2.3-orchestrator-v2`)

## Summary

Build 2.3 makes the GPT tool-orchestrator behave like a race engineer on radio rather than a chatbot:

- **Prompt** (`orchestrator_prompt.py`): version `build-2.3-orchestrator-v2`, structured dialogue JSON, Italian/English comprehension, one-sentence default.
- **Structured context** (`dialogue_structured_context.py`): referents, rival identity, Phase 5 **labels only** (no window/target/wear figures), scenario hints, stale history flags.
- **Guards** (`orchestrator_guards.py`): `guard_whatif_no_pit_order` blocks imperative pit orders when hypothetical tools are present unless Phase 5 operational call is fresh BOX (prefetched `operational_strategy` does not bypass this).
- **Derived numbers** (`derived_metrics.py` + `compute_derived_metrics` tool): gap trend, laps to catch, lap deltas, stint/race laps remaining — all `data_kind: derived`.
- **Tool session** (`tools_registry.py`): `ToolSession.for_turn` deep-freezes snapshot, brief, shadow, and **facts**; per-turn `call_cache` dedupes identical tool+args.
- **Loop** (`tool_orchestrator.py`): regeneration with violation feedback within `F1_ORCHESTRATOR_REGEN_BUDGET_S` (default 1.25s); `_turn_stability_token` drops conversational answers when SC/VSC/**red**/formation, damage, penalties, or Phase 5 action/compound/target call change mid-turn — **not** on a lone `live_lap` tick (`stale_critical` → empty text, `suppressed=True`, no TTS in `LiveTurn`; driver must ask again, no auto re-answer); holding ack cancelled via `mark_ready`.
- **Radio finalize** (`orchestrator_radio_finalize.py`): conservative echo strip; sentence cap keeps operational BOX/compound pairs and grounded second sentences.
- **Radio finalize** (`orchestrator_radio_finalize.py`): one sentence default; two only for why/explain (incl. perché/spiega).

## Environment

| Variable | Default | Purpose |
|----------|---------|---------|
| `F1_ORCHESTRATOR_REGEN_BUDGET_S` | `1.25` | Max wall time for one validation regeneration call |
| `F1_TALKBACK_ACK_S` | `1.5` | Unchanged holding ack delay (PR #90) |

## Tests

- `tests/test_orchestrator_v2_build23.py` — frozen turn state, Italian/English scenarios, what-if + prefetch, data_kind, regen/fallback, stale critical, referent follow-ups, radio finalize.
- Existing Build 2.2 / P6 tests unchanged apart from version string.

## Bahrain fixes

Live race 26 Nov 2026 (Sakhir, PR #92 baseline `e5ab243`): intent routing, gap grounding, follow-ups, wing radio, user DB.

1. **Intent before driver lookup** — Wing/stop/strategy phrases route to `DAMAGE_STATUS` / `OPPONENT_LAP` / `GAP_TARGET` instead of forced `DRIVER_LOOKUP`. Leader, car number, position, and fuzzy names use `resolve_driver` on the fast path.
2. **Gap grounding** — `tool_results_grounded` scopes numbers to the matching `get_gap` row (leader vs named rival vs ahead). Fallback prefers `get_gap` for gap questions.
3. **Follow-ups** — `follow_up_expand.py` plus gate allowlist for `Why?` / `what about mine?` / `him`. `memory.resolve_reference` expands mine/lap follow-ups.
4. **Wing damage radio** — Pit window target lines and box reminders mention a new front wing when `repair_front_wing` is set; damage info call reflects imminent Phase 5 stops instead of “stay out” only.
5. **User DB** — Live engineer registers recorder hooks; signed/unsigned `session_uid` aliases; live `cars_progress` lap summaries; car-status/damage UDP rows; session `ended_at` without final classification when `result_status=3`.

Tests: `tests/test_bahrain_build23_fixes.py` (unit + stubbed replay for transcript regressions).

## Live-only

Formation lap, wet circuit nuance, real GPT phrasing quality/latency, and penalty radio (not implemented).