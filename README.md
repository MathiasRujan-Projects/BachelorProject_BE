# F1 26 AI Race Engineer

Personalised race engineer for EA SPORTS F1 26. The backend ingests UDP telemetry, stores it, and keeps operational pit calls separate from experimental predictions.

This is an academic prototype. A shadow result is not a pit instruction.

[Frontend](https://github.com/Tiaszz-03/BachelorProject_FE) · [Radio library](https://github.com/Tiaszz-03/ElevenLabs-Radio)

## Overview

The service listens for F1 26 telemetry on UDP port 20777, keeps a live snapshot, and can write that snapshot to PostgreSQL. A separate process turns completed laps into a Phase 5 pit call. Voice questions and weather forecasts do not change that call.

| Layer | What it may do |
| --- | --- |
| Operational | Phase 5 chooses BOX or STAY_OUT. The recorded `PIT_002` clip speaks a box call. |
| Experimental | Phase 8 opponent strategy, pit-rejoin estimates, and the weather reading. They are labelled shadow and are not radio commands. |
| Informational | Push-to-talk answers, formation-lap lines, and final-lap lines. |

## Features

- Live UDP decode for the 2026 packet format, including the session weather forecast.
- FastAPI snapshot at `GET /telemetry`, plus session analytics under `/sessions` and `/session/{id}/...`.
- Optional PostgreSQL recording. TimescaleDB is the intended store. Recording stays off unless `F1_PG_ENABLED=1`.
- Phase 5 strategy on completed laps, including the five-lap no-stop rule and the dry-compound obligation.
- Phase 7 Driver DNA profile and the personalised model lifecycle API.
- Phase 8 opponent field, strategic snapshots, and shadow undercut, overcut, and rejoin output.
- Phase 9 push-to-talk on Right Ctrl, OpenAI transcription, and answers spoken with the existing ElevenLabs voice.
- Weather questions and a shadow comparison of the forecast with the Phase 5 pit window.
- Compound and MFD lines appended after `PIT_002` when a visual tyre name already exists.

## Architecture

```mermaid
flowchart LR
  subgraph car [On track]
    Game[F1 26]
    Driver[Driver]
  end
  Game -->|UDP 20777| Api[FastAPI]
  Api --> Live[Live snapshot]
  Live --> Pg[(PostgreSQL)]
  Api --> Dash[Frontend]
  Lap[Completed-lap engineer] --> P5[Phase 5 BOX or STAY_OUT]
  Lap --> P8[Phase 8 shadow]
  P5 --> Radio[Recorded radio]
  Radio --> Lib[ElevenLabs-Radio clips]
  Driver -->|Right Ctrl| Talk[Talkback]
  Live --> Talk
  P5 --> Talk
  P8 --> Talk
  Talk --> Stt[OpenAI transcription]
  Talk --> Tts[ElevenLabs speech]
```

Phase 5 is the only arrow that authorises a pit call. Talkback reads it. It does not write it.

## Technology

| Piece | Role |
| --- | --- |
| Python 3.11 | Language used for the test runs in this project |
| FastAPI and uvicorn | HTTP API and WebSocket |
| psycopg | PostgreSQL client |
| scikit-learn | Installed for the model code. Live pit calls do not retrain it |
| OpenAI `gpt-4o-mini-transcribe` | Push-to-talk transcription when no local model is installed |
| ElevenLabs `eleven_v4` | Dynamic answers and the prerecorded clips |

## Installation

From this directory on Windows:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

Create a `.env` in this directory and keep it out of Git. The process loads it from here. There is no `.env.example` in the repository.

PostgreSQL is optional. To record:

```text
F1_PG_ENABLED=1
F1_PG_HOST=127.0.0.1
F1_PG_PORT=5433
F1_PG_USER=postgres
F1_PG_PASSWORD=
F1_PG_DATABASE=telemetry
```

Speech and dynamic radio need:

```text
OPENAI_API_KEY=
ELEVENLABS_API_KEY=
ELEVENLABS_VOICE_ID=
ELEVENLABS_MODEL_ID=eleven_v4
```

Do not commit those values.

## Quick start

From the BachelorProject folder, `.\start-dev.ps1` opens the database, the API, the frontend, the live race engineer, and voice talkback. Talkback is not started again when `http://127.0.0.1:8765/status` already answers. Close the Voice Talkback window to stop that process.

From this directory the same programs can be started separately:

```powershell
.\start-dev.ps1
```

```powershell
python -m telemetry.live_race_engineer
```

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\start_voice_talkback.ps1
```

Point the game's UDP telemetry at this PC, port 20777. The API is `http://127.0.0.1:8000`. Useful routes:

| Route | Purpose |
| --- | --- |
| `GET /telemetry` | Latest decoded snapshot |
| `GET /api/udp/status` | Whether packets are arriving |
| `GET /api/race-engineer/brief` | Latest Phase 5 brief |
| `POST /api/radio/render` | WAV for a recorded clip plan |
| `POST /api/race-engineer/ask` | Typed question against the brief |

Push-to-talk defaults to Right Ctrl and Hold to Talk. A wheel button stays unbound until you register one on the Profile page under Radio settings. That page talks only to this PC: the API forwards the request to the voice process on `127.0.0.1:8765`. Saved settings live in the driver profile and override the launch script the next time the voice process reloads them.

```powershell
python -m telemetry.voice_talkback --discover
```

## Testing

The safe suite skips six tests that write the database or frozen ns1 metadata:

```powershell
python models/phase8/opponent_foundation_v1/run_safe_regression.py
```

The command does not call ElevenLabs and does not write the database.

## Layout

```text
telemetry/                 UDP, strategy, radio, talkback
models/phase9/             Phase 9 notes and the shipped MP3 pack
scripts/start_voice_talkback.ps1
main.py                    FastAPI app
```

The 32 Phase 9 clips and `pack/metadata/phase9_radio.json` are loaded by checksum. `PIT_002` still comes from the [ElevenLabs-Radio](https://github.com/Tiaszz-03/ElevenLabs-Radio) project next to this repo. A clone of this repo alone can play the new lines. It cannot assemble `PIT_002` until that library is present.

## Limitations

- Shadow undercut, rejoin, and weather readings are not pit calls.
- The game does not send the MFD highlight, so the engineer cannot confirm a tyre selection.
- The five-lights line is recorded and is not selected. There is no light-counter field.
- A final-lap line can be said again after a flashback rewinds the lap.
- Forecast samples are live only. They are not written to PostgreSQL.
- A Thrustmaster T248R button has not been bound on the development machine.
- Live microphone, weather, and full-race audio still need a session in F1 26.

## Bachelor project

The work is a personalised race engineer for one driver: telemetry in, a pit call out, and a radio the driver can answer. Operational decisions stay on the Phase 5 path that was already validated. Later phases add evidence beside that path. They do not replace it.

## Related repositories

| Repository | What it holds |
| --- | --- |
| [BachelorProject_FE](https://github.com/Tiaszz-03/BachelorProject_FE) | Live view and analytics dashboard |
| [ElevenLabs-Radio](https://github.com/Tiaszz-03/ElevenLabs-Radio) | The 96-message library and the Phase 9 source recordings |
