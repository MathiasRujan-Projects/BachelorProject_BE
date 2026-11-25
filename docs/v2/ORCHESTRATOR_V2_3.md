# Orchestrator Build 2.3 (`build-2.3-orchestrator-v2`)

## Summary

Build 2.3 makes the GPT tool-orchestrator behave like a race engineer on radio rather than a chatbot:

- **Prompt** (`orchestrator_prompt.py`): version `build-2.3-orchestrator-v2`, structured dialogue JSON, Italian/English comprehension, one-sentence default.
- **Structured context** (`dialogue_structured_context.py`): referents, rival, Phase 5 plan labels, scenario hints, stale history flags — no live numbers from history.
- **Guards** (`orchestrator_guards.py`): `guard_whatif_no_pit_order` blocks imperative pit orders from hypothetical-only tool rows unless Phase 5 says BOX.
- **Derived numbers** (`derived_metrics.py` + `compute_derived_metrics` tool): gap trend, laps to catch, lap deltas, stint/race laps remaining — all `data_kind: derived`.
- **Tool session** (`tools_registry.py`): `ToolSession.for_turn` freezes snapshot; per-turn `call_cache` dedupes identical tool+args.
- **Loop** (`tool_orchestrator.py`): regeneration with violation feedback within `F1_ORCHESTRATOR_REGEN_BUDGET_S` (default 1.25s); stale Phase 5 token drops conversational answer; dialogue `lap_at_turn` on spoken lines.

## Environment

| Variable | Default | Purpose |
|----------|---------|---------|
| `F1_ORCHESTRATOR_REGEN_BUDGET_S` | `1.25` | Max wall time for one validation regeneration call |
| `F1_TALKBACK_ACK_S` | `1.5` | Unchanged holding ack delay (PR #90) |

## Tests

- `tests/test_orchestrator_v2_build23.py` — context, what-if guard, derived tool cache, regen path.
- Existing Build 2.2 tests remain; bump version assertions where needed.

## Live-only

Formation lap, wet circuit nuance, real GPT phrasing quality/latency, and penalty radio (not implemented).