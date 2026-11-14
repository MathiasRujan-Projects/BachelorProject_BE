# Race Engineer V2 architecture

This note is the map for the conversational layer. Phase 5 is still the only BOX / STAY_OUT authority. The new code reads that call. It does not make another one.

## What already exists

UDP telemetry arrives on port 20777. `telemetry/udp_listener.py` decodes packets into the in-process `TelemetryState`. `GET /telemetry` in `main.py` is the live snapshot. The API process is the single writer of session lifecycle (`telemetry/session_lifecycle.py`): idle, pre-race provisional, live confirmed, mismatch, ended, interrupted. `telemetry/live_race_engineer.py` polls that snapshot and Postgres. It does not record a session of its own.

Phase 5 (`telemetry/strategy_sim.py`) is the pit-call authority. At the end of a lap it costs the remaining race and the brief stores `action` as BOX or STAY_OUT, plus the pit window and the forecast (`telemetry/race_brief.py`). The live engineer publishes that call. Nothing else may write it.

Phase 8 (opponent field, shadow undercut, shadow rejoin, weather shadow) is evidence beside the call. It is not radio and it does not order a stop. Phase 10 pre-race plans stay non-operational: `operational_promoted` remains false.

Radio for unsolicited calls is planned in `telemetry/race_brief.py` (`plan_radio`). `F1_RADIO_PLANNER=rules` is the deterministic planner. `llm` is the optional planner and is not used by this layer. Playback priority for urgent radio is 40. Talkback stays on 20 (`telemetry/voice_talkback/v2/contract.py`).

Push-to-talk from the earlier conversational work (`telemetry/voice_talkback/`, including `v2/`) is a separate path: speech to text, a fine-grained intent list, a grounded answer from `RaceContext`, then local or ElevenLabs synthesis. That path already refuses to invent a pit call. This package does not replace it and does not call ElevenLabs or a speech API.

`POST /api/race-engineer/ask` is that existing talkback path. `POST /engineer/ask` is the new read-only hook. It does not append a driver note, write the brief, or publish a radio row.

## What this layer reuses

- The live telemetry document and the Phase 5 brief, as read-only inputs.
- Weather names from `telemetry/weather_snapshot.py`.
- The same safety-car codes the track-status watcher already uses (0 green, 1 safety car, 2 virtual safety car, 3 formation), plus a red flag only when an `RDFL` event is still the latest race-control event.
- Visual tyre names that match the game codes already used on the radio (16 softs, 17 mediums, 18 hards, 7 inters, 8 wets).
- The talkback priority band (20). Urgent radio (40) is never submitted by this layer.

It does not import the strategy simulator, the decision engine, the pit-window radio module, or the live engineer loop.

## What is new

`telemetry/engineer_v2/` is the V2 foundation:

| Module | Role |
| --- | --- |
| `snapshot.py` | Pure snapshot. Every field is a `Fact` with value, source, fresh, reason, age. Missing is `None` plus a reason. |
| `intent.py` | Rules classifier: status query, strategy question, car issue, chit-chat, unknown. |
| `providers.py` | Deterministic radio lines. Optional model adapter, off unless env vars are set. |
| `grounding.py` | Rejects numbers, pit words, and weather or tyre claims that are not in the snapshot. |
| `conversation.py` | One question in, one line out. A rejected model reply falls back to the rules line. |
| `radio_port.py` | `submit_utterance(priority, topic, text)` for the arbitration module. |
| `sim.py` / `chat.py` | Synthetic lap-by-lap prototype. The fixture is labelled synthetic. |
| `api.py` | Body of `POST /engineer/ask`. |

A strategy answer repeats the current Phase 5 action when that fact is fresh. A stale or missing call is not spoken as a stop. Phase 8 input is stored only as the note `shadow_only_not_a_pit_call`. Phase 10 input is stored only as `non_operational`. The recommendation inside those objects is discarded so it cannot leak into a reply.

Gap seconds are stored only when the millisecond gap is an exact tenth of a second. That display value is marked `derived_from_gap_ms`. It is the same measurement, not a new one.

## Radio arbitration interface

Another branch owns arbitration and the pre-race intro. This layer does not queue, duck, or play audio. When a line is ready it calls:

```text
submit_utterance(priority, topic, text) -> utterance
```

`priority` is a hint. Ports in this package clamp it to 20 so a quoted BOX cannot outrank operational radio. `topic` is the classified topic (`gap_ahead`, `should_pit`, `damage`, and so on). `text` is the grounded sentence. `MemoryRadioPort` records the call for tests and the CLI. The arbitration module should implement the same method and decide whether the line is spoken.

## Model adapter

The adapter does nothing unless all three are set:

```text
F1_ENGINEER_V2_LLM=1
F1_ENGINEER_V2_LLM_URL=<operator-chosen OpenAI-compatible chat URL>
F1_ENGINEER_V2_LLM_KEY=<secret, never committed>
```

`F1_ENGINEER_V2_LLM_MODEL` is optional and defaults to the literal `local` inside the request body. There is no baked-in vendor URL and no key in the repository. Tests use the rules provider. A test that enables the adapter injects a fake transport and does not open a socket.

## Prototype

From this directory:

```text
python -m telemetry.engineer_v2.chat --demo
python -m telemetry.engineer_v2.chat --sim
python -m telemetry.engineer_v2.chat --replay telemetry/engineer_v2/fixtures/synthetic_race.json
```

`--demo` prints a scripted lap-by-lap conversation. `--sim` and `--replay` read the same kind of labelled fixture and then take typed questions. `next` advances a lap. The fixture is an invented Barcelona-style race, not a capture and not a Phase 5 calculation.
