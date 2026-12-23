# V1 baseline

Recorded at the start of the V2 conversation scaffold. This note describes the tree that was already present. It does not certify a full race, a headset, or a wheel.

The working tree was dirty. Nothing in it was reset, committed, or moved to another branch.

## Git

| Item | Value |
| --- | --- |
| Repository | `https://github.com/Tiaszz-03/BachelorProject_BE.git` |
| Branch | `feature/ptt-profile-controls` |
| HEAD | `2f0dedf7bdc9665a71b2137f040e93c646209873` |
| Tags | none in this clone |
| Branch created from | `origin/main` |

HEAD is behind the files on disk. Uncommitted work already included the live engineer, Phase 10 planner files, talkback, and profile radio. Those edits were left in place.

## Runtime

From `Backend`:

```text
python main.py
python -m telemetry.live_race_engineer
python -m telemetry.voice_talkback
```

Talkback listens on `127.0.0.1:8765`. Typed questions go to `POST /api/race-engineer/ask`. If that process is down, the API answers locally from the same race context. Automatic radio is written by the completed-lap process and played in the browser. A box call does not wait for a driver question.

The safe regression command is:

```text
python models/phase8/opponent_foundation_v1/run_safe_regression.py
```

Six database or ns1-metadata tests are excluded by name inside that runner. Passing that suite is not an in-game validation.

## What V1 answers from

`answer_text()` in `telemetry/voice_talkback/query.py` builds one sentence from live UDP, the Phase 5 brief, or the Phase 8 shadow file. Phase 5 remains the only BOX or STAY_OUT authority. A shadow undercut is spoken as an estimate. A missing figure is refused.

Push-to-talk records only while the button is held. Speech is faster-whisper on CPU when that package imports, otherwise OpenAI `gpt-4o-mini-transcribe`. `requirements.txt` does not install faster-whisper. ElevenLabs `eleven_v4` speaks lines that are not a recorded clip. The clip library is still the playback path for box, gap, window, and laps-remaining lines.

Profile radio and the new conversation version live in `models/phase7/engineer_preferences.json`. The stored voice choice does not retarget the ElevenLabs voice. The conversation version defaults to `v1`.

## Models

| Piece | Version in code | Live role |
| --- | --- | --- |
| Lap, wear, and fuel bundle | `phase4_v1`, Ridge | Completed-lap predictions |
| Strategy prior | `phase5_v2` | Operational pit call |
| Personalized residual experiments | Phase 7 artifacts | Offline. Not the live pit model |
| Opponent shadow | `opponent_strategy_shadow_v1` | Estimate only |

Phase 10 (`telemetry/strategy_planner.py`, `telemetry/prerace_strategy.py`) searches and stores plans. It does not replace the Phase 5 call.

## Known limits

- Speech latency, wheel latency, and frame time while F1 26 is running were not measured in `PERFORMANCE_RESULTS.md`.
- The profile file stores a Thrustmaster button. That binding has not been treated as a passed hardware test by this note.
- Questions outside the grounded handlers are refused or classified into an existing intent. The model does not invent a pit number.
- Follow-up memory is session-scoped and limited to the intents the dialogue file already stores.
- `gpt-4o-mini-transcribe` is a cloud fallback. Local transcription is the configuration that survives a network loss.
- Forecast samples and talkback logs are files. This baseline did not migrate the database.

## V2 boundary

V2 is selected with `race_engineer_conversation_version` or `RACE_ENGINEER_CONVERSATION_VERSION`. Until a later phase teaches it new reasoning, V2 calls the same grounded answer and does not change Phase 5.
