# Race Engineer V2

This document tracks the V2 conversation stack (Packages A–C) on `feature/race-engineer-baseline`.

## Pre-race intro and missing UDP (F1 26)

F1 26 often sends **no usable session UDP** until the engine is running. Before that moment the API snapshot has no authoritative `session_uid`, grid, weather, or fuel.

### Design options

| Option | Source | What the driver hears |
|--------|--------|------------------------|
| **Established session** | `session_lifecycle.phase = live_confirmed` with fresh fields in `RaceFacts.intro_allowed_facts` | Motivational lead-in plus only verified facts (circuit, distance, grid, weather, fresh Phase 5 plan). |
| **POST provisional circuit** | `POST /api/race-engineer/session/provisional` → `pre_race_provisional` | Circuit name with an explicit “not confirmed by telemetry” label. No weather, grid, or strategy. |
| **Frontend manual confirm** | Same lifecycle block via offline prerace calculate | Same as provisional POST. |

If none of the above apply, the engineer uses the fixed line: **“Alright mate, let's go win this race.”** Nothing invents circuit, weather, grid, or strategy.

### Implemented now (Package C)

- `telemetry/engineer_v2/intro.py` — `PreRaceIntro.maybe_intro` once per session key; blocked after lap > 1, after a critical race-control event, or while PTT is held.
- `telemetry/engineer_v2/policy.py` — proactive lines from material fact changes; battle proximity silence; safety-critical at priority 40 with recorded audio (no timer cooldowns).
- `telemetry/engineer_v2/arbiter.py` — in-memory scheduler mirroring `audio_bus` priority and logical-key rules for tests.

### Next integration steps

1. **Live audio bus** — wire `RadioArbiter.submit` to `audio_bus.claim` / `claim_event` / `release` (read-only today). Browser `race-radio.js` still queues clips without preemption; generation watch only pauses after another claim wins.
2. **Browser queue preemption** — critical jobs must claim the speaker before waiting on `audioChain`, not only inside `.then`.
3. **Single renderer** — align OpenAI Realtime (FE) and talkback `WindowsPlayer` with `radio_delivery.voice_decision` (no voice mismatch, no OS fallback unless policy allows).
4. **Startup replay** — talkback `_prime_feed` / `_watch` should not re-preempt historical `event_id` rows after restart.
5. **`claimSpeaker` 404** — today fail-open; production should fail-closed like `claimEvent`.
6. **Mic / PTT** — defer non-critical proactive and intro lines while `TalkbackService` is recording; still emit critical recorded clips.
7. **ElevenLabs dynamic TTS** — measure latency and per-answer cost on the existing `RadioSynthesizer` path; log to `radio_delivery.jsonl` without calling the API in unit tests.