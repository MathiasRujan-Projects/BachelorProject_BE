# Phase 9 architecture

Talkback is a second process. It does not run inside UDP ingestion and it does not run inside `process_completed_lap`. The live race engineer keeps choosing BOX and STAY_OUT. Talkback only reads what that loop already published.

```text
PTT press
  -> microphone opens
PTT release
  -> microphone closes
  -> speech recognition
  -> intent
  -> telemetry query
  -> response text
  -> recorded clip or ElevenLabs
  -> audio arbiter
```

The worker queue holds at most two waiting questions. A newer question pushes the oldest waiting question out. A session change, a race finish, or a critical radio message invalidates the question that is already in flight. That answer is not spoken afterwards.

## Processes

Start the existing backend and the live race engineer the same way as before. Then start talkback:

```powershell
cd C:\Users\mathi\Desktop\BachelorProject\Backend
python -m telemetry.voice_talkback
```

Talkback reads:

- `GET http://127.0.0.1:8000/telemetry` for the live UDP snapshot
- `models/phase4/race_brief.json` for the Phase 5 call
- `logs/live_validation/session_<uid>/shadow_strategy.jsonl` for Phase 8.3 and 8.4
- `models/phase4/live_messages.json` so a critical engineer call can cut talkback off

It writes `logs/voice_talkback/events.jsonl` and, when dynamic speech is generated, `logs/voice_talkback/cache/`. Both paths are gitignored. Microphone audio is kept only when `TALKBACK_KEEP_AUDIO=1`, and then only under `logs/voice_talkback/debug/`.

## Modules

| Module | Role |
| --- | --- |
| `ptt.py` | Press and release edges for one key and one optional wheel button |
| `devices.py` | Microphone, WinMM joystick, and XInput discovery |
| `capture.py` | Mono PCM only while the button is held |
| `stt.py` | Local tiny Whisper when installed, otherwise OpenAI mini transcribe |
| `intents.py` | Phrase table, first match wins |
| `context.py` | Separates live UDP, the Phase 5 brief, and the shadow file |
| `query.py` | One short answer from the authoritative source |
| `synth.py` | Existing clip renderer, then ElevenLabs for everything else |
| `arbiter.py` | One playback stream and a generation token |
| `service.py` | Threads, queue, session isolation, shutdown |

## What talkback will not do

- It does not import the decision engine.
- It does not call the completed-lap function.
- It does not write the race brief.
- It does not write PostgreSQL.
- It does not turn a shadow undercut into a box instruction.
- It does not let an unconstrained model invent a number or a rival's name.

## Configuration

Copy `talkback_config.example.json` to `logs/voice_talkback/config.json` if you want a local file. Environment variables override the file. The API keys stay in `.env` and are never written into this config.

| Variable | Default | Meaning |
| --- | --- | --- |
| `TALKBACK_PTT_KEY` | `RIGHT_CTRL` | Keyboard talk key |
| `TALKBACK_WHEEL_API` | `winmm` | `winmm` or `xinput` |
| `TALKBACK_WHEEL_INDEX` | empty | Controller index from `--discover` |
| `TALKBACK_WHEEL_BUTTON` | empty | 1-based button. Empty means the wheel cannot talk |
| `TALKBACK_MIC_DEVICE` | Windows default | Name fragment or device index |
| `TALKBACK_MAX_RECORD_S` | `8` | Recording stops even if the key is held |
| `TALKBACK_SILENCE_RMS` | `250` | Quieter clips are rejected |
| `TALKBACK_POLL_S` | `0.01` | Key poll interval |
| `TALKBACK_STT` | `auto` | `auto`, `faster_whisper`, `openai`, or `none` |
| `TALKBACK_STT_DEVICE` | `cpu` | `cuda` is optional and falls back to CPU |
| `TALKBACK_STT_MODEL` | `tiny` | Used only by faster-whisper |
| `TALKBACK_STYLE` | from radio style | `calm`, `concise`, or `firm` |
| `TALKBACK_DECISION_STALE_S` | `180` | Phase 5 call older than this is not current |
| `TALKBACK_PLAY_CRITICAL` | `0` | Also play the critical clip locally |
| `TALKBACK_KEEP_AUDIO` | `0` | Keep a debug WAV of the microphone |

`TALKBACK_STYLE` empty follows `models/phase7/engineer_preferences.json`: `minimal` is concise, `balanced` is calm, `detailed` is firm. The stored male/female voice preference is not applied. Recorded clips and dynamic speech both use the ElevenLabs voice already configured for the radio library.
