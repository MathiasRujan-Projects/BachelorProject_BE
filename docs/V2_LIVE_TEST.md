# V2 live voice test

Manual test for the owner, on the owner's machine, with the owner's keys. Do not run it from CI and do not commit the key file.

This is the critical path: one desktop push-to-talk capture, one grounded reply, one browser speaker. The desktop process does not play audio and does not open an OpenAI Realtime `alloy` session.

## Before you start

In `Backend/.env` (this repo root, not committed):

- `OPENAI_API_KEY`
- `ELEVENLABS_API_KEY`
- `ELEVENLABS_VOICE_ID` exactly `VsQmyFHffusQDewmHB5v` (the recorded library voice)
- `ELEVENLABS_MODEL_ID=eleven_v4`
- `F1_RADIO_PLANNER=rules`
- `F1_ENGINEER_V2_LIVE=1`
- `F1_ENGINEER_V2_LLM=openai`

Do not set `F1_RADIO_GROW`. Leave `F1_PG_ENABLED` unset or `0` unless you are pointing the engineer at your own database on purpose.

`F1_ENGINEER_V2_LLM=openai` is used only when `telemetry/engineer_v2/llm_openai.py` imports and a key is present. Otherwise the turn stays on `FakeLlm` and the log says `fallback=fake`. Dynamic speech is rendered only by `InstrumentedRadioSynthesizer` when that module is installed, through `POST /api/radio/speak`. A missing or mismatched ElevenLabs voice plays nothing.

## 1. Start the two processes

From `Backend/`:

```text
python -m uvicorn main:app --host 127.0.0.1 --port 8000
python -m telemetry.voice_talkback
```

The talkback window should capture the microphone. It must not call `winsound`. With `F1_ENGINEER_V2_LIVE=1` the process is built without `WindowsPlayer`.

Leave the Realtime button on the page unused.

## 2. Health shows configuration, not secrets

```text
GET http://127.0.0.1:8000/api/race-engineer/health
```

Expect booleans:

- `openai_key_configured` / `openai_configured`
- `elevenlabs_key_configured`
- `voice_id_configured`
- `elevenlabs_configured` (true only when both the key and the voice id are set)
- `engineer_v2_live`

The body must not contain the key strings or the voice id.

## 3. One question, one speaker

Hold the existing push-to-talk control (Right Ctrl, or the wheel button already bound in talkback). Ask "How's the car behind?".

The reply is a row on `GET /api/race-engineer/messages`:

- `kind` = `talkback`
- unique `event_id`
- `emitted_utc`
- `priority` = 20
- `audio` = `dynamic`
- `text` = the grounded reply

The page plays that row through `POST /api/radio/event` and `POST /api/radio/speak`. You should hear the library voice once. The gap, if any, has to be on the live `/telemetry` snapshot. A stale or missing gap is "I don't have the gap behind right now."

A typed check of the same path, without the microphone:

```text
POST /api/race-engineer/talk
{"text": "How's the car behind?"}
```

The JSON has `text`, `event_id`, `playback`, and `ticket`. `voice` is `elevenlabs` or `text`. It is never `alloy`.

At session start the pre-race intro from the intro module is published on this same feed, once per session. A provisional circuit is named as not confirmed by telemetry. A race already under way does not get a late intro.

## 4. A critical call cuts the reply

While the answer is playing, trigger a critical clip the usual way (safety car, or a recorded `FLAG_002`).

- `GET /api/radio/owner` shows `priority` 40 and a new `generation` immediately. The page uses that generation to stop the current sample.
- The critical clip plays once, from the browser, not from the talkback process.
- The preempted talkback row is `playback` `interrupted`. Asking the radio bus to play that `event_id` again is refused.

## 5. The pit call stays Phase 5

Ask "Should we box?" or "box now".

The sentence quotes the current Phase 5 line ("Stay out." or "Box this lap.") or says "The call isn't current." Then read `GET /api/race-engineer/brief`. `action` is the same value as before the question. The turn does not write the brief.

## 6. No key, no second voice

Stop the processes, remove `OPENAI_API_KEY` from the environment, start them again, and ask the same question.

You still get the rules sentence. Nothing plays: not `alloy`, not an operating-system voice. The delivery log contains `fallback=fake`. With the ElevenLabs key removed as well, the same row is text only and `fallback` also contains `voice_unconfigured`.

## 7. Read the latency log

File: `logs/voice_talkback/radio_delivery.jsonl` (one JSON object per line).

A turn line (`kind` `engineer_v2_turn`) carries:

| Field | Meaning |
| --- | --- |
| `stt_ms` | Speech recognition after the button release. Also `stt_s` in seconds. Cap 2.5 s, then "Say again." and no model call. |
| `llm_ms` | Classify and phrase. Cap 1.5 s, then the rules draft. |
| `prompt_tokens`, `completion_tokens` | From the OpenAI provider when that module is installed. Null on `FakeLlm`. |
| `llm_est_cost_usd` | `estimate_cost` from the provider module when it imports. A labelled estimate, not an invoice. |
| `tts_ms`, `tts_chars`, `tts_cache_hit`, `cache_hit` | Filled when `/api/radio/speak` renders. The turn line has `tts_chars` immediately. `tts_ms` is 0 when the voice is not configured. Cap 2 s; a miss returns no audio. |
| `voice_id` | The library voice id when dynamic speech is allowed. Never the API key. |
| `tts_est_cost_usd` | Character estimate when the TTS log module is installed. |
| `total_ms` | Button release (or request start) to the turn result. |
| `fallback` | `fake`, `timeout`, `grounding`, `voice_unconfigured`, or a comma-separated list. |

Confirm the file does not contain `OPENAI_API_KEY`, `ELEVENLABS_API_KEY`, PCM, or an SDP secret.

Caps, with no retry when a stage misses:

| Stage | Cap | On miss |
| --- | --- | --- |
| Capture | 8 s record, 20 s wait | Discard. No recognition. |
| Speech recognition | 2.5 s | "Say again." No model call. |
| Classify and phrase | 1.5 s | Rules draft. |
| Dynamic speech | 2.0 s | Show the text. Play nothing. |

Critical radio does not wait on any of these. A critical claim during `/api/radio/speak` drops the WAV.
