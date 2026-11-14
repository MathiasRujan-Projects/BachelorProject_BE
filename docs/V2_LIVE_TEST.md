# V2 live voice test

Manual test for the owner, on the owner's machine, with the owner's keys. Do not run it from CI and do not commit the key file.

Run the backend from this branch, `cursor/v2-live` (PR #40), and the page from frontend PR #8, branch `cursor/v2-live-audio-b96c` (`Tiaszz-03/BachelorProject_FE`). That page's `RadioAudioBus` is the only player.

One desktop push-to-talk capture is transcribed and posted to the API. The API process owns the dialogue, the pre-race intro, and the feed row. The talkback process does not publish and does not play audio.

## Before you start

Backend checkout: `cursor/v2-live`. Frontend checkout: `cursor/v2-live-audio-b96c`.

In `Backend/.env` (this repo root, not committed):

- `OPENAI_API_KEY`
- `ELEVENLABS_API_KEY`
- `ELEVENLABS_VOICE_ID` exactly `VsQmyFHffusQDewmHB5v` (the recorded library voice)
- `ELEVENLABS_MODEL_ID=eleven_v4`
- `F1_RADIO_PLANNER=rules`
- `F1_PG_ENABLED=0`
- `F1_ENGINEER_V2_LIVE=1`
- `F1_ENGINEER_V2_LLM=openai`

Do not set `F1_RADIO_GROW`.

`F1_ENGINEER_V2_LLM=openai` uses `OpenAiLlmProvider` inside `ValidatingLlm` when the key is present. A missing key or a timeout falls back to `FakeLlm` and the turn log says `fallback=fake` or `fallback=timeout`. Talkback speech is rendered by `InstrumentedRadioSynthesizer` through `POST /api/radio/speak` with a 2 second cap. Other callers of that route keep the 6 second cap. A missing or mismatched ElevenLabs voice plays nothing.

## 0. One paid smoke check, only when you mean it

From `Backend/`, after the keys above are in `.env` (the loader also reads `../ElevenLabs-Radio/.env`):

```text
python scripts/v2_live_smoke.py --yes
```

Without `--yes` it exits and calls nothing. It runs one OpenAI classify-and-phrase turn on the mock race ("How are the tyres?") and one ElevenLabs mp3 of that reply, at most 120 characters, with the library voice. The file is `logs/engineer_v2/smoke.mp3` and is gitignored. The printout is provider, model, `llm_ms`, prompt and completion tokens, `llm_est_cost_usd`, `tts_ms`, `tts_chars`, whether the voice id matches the library, `tts_est_cost_usd`, total milliseconds, and the reply text. A missing key or a timeout prints a short line and no traceback. Do not run this from CI.

## 1. Start the API, then talkback

From `Backend/`:

```text
python -m uvicorn main:app --host 127.0.0.1 --port 8000
python -m telemetry.voice_talkback
```

Open the race control page from the frontend branch. With `F1_ENGINEER_V2_LIVE=1` the API publishes the pre-race intro once. The talkback process only captures, transcribes, and posts to `POST /api/race-engineer/talk`. It also posts button state to `POST /api/race-engineer/ptt`. It must not call `winsound`.

`POST /api/race-engineer/realtime/connect` returns HTTP 410 while the flag is on, so a second voice cannot start. With the flag off, that route behaves as it does today.

## 2. Health shows configuration, not secrets

```text
GET http://127.0.0.1:8000/api/race-engineer/health
```

Expect booleans, and only booleans, for the keys:

- `openai_key_configured` / `openai_configured` true when `OPENAI_API_KEY` or `OPEN_AI_API_KEY` is set
- `elevenlabs_key_configured` true when `ELEVENLABS_API_KEY` is set
- `voice_id_configured` true when `ELEVENLABS_VOICE_ID` is set
- `elevenlabs_configured` true only when both the key and the voice id are set
- `engineer_v2_live` true

The body must not contain the key strings or the voice id.

## 3. One question, one speaker

Hold the existing push-to-talk control (Right Ctrl, or the wheel button already bound in talkback). Ask "How's the car behind?".

The talkback process posts the transcript. The reply is one row on `GET /api/race-engineer/messages`:

- `kind` = `talkback`. The page plays only `lap_radio`, `damage`, `track`, and `talkback`. This backend does not publish a feed row with kind `critical`; a priority-40 line uses `track` (or `damage` / `lap_radio` when that caller already named one).
- unique `event_id`
- `emitted_utc`
- `priority` = 20
- `dynamic` = true and `audio` = `dynamic`
- `text` = the grounded reply

The page plays that row through `POST /api/radio/event` and `POST /api/radio/speak` (`{text, event_id}`). You should hear the library voice once. The gap has to be on the live `/telemetry` snapshot. A stale or missing gap is "I don't have the gap behind right now."

A typed check of the same API turn, without the microphone:

```text
POST /api/race-engineer/talk
{"text": "How's the car behind?"}
```

The JSON has `text`, `event_id`, `playback`, and `ticket`. `voice` is `elevenlabs` or `text`. The page plays the feed row, not the HTTP body. A second question such as "Is he faster?" uses the same dialogue, so "he" is the car from the previous line.

At API startup the pre-race intro is on this same feed, once. A provisional circuit is named as not confirmed by telemetry. Starting talkback as well must not add a second intro.

Ask "Can we extend this stint?" when the Phase 5 brief has a fresh `forecast.tyre_laps_to_cliff`. The sentence quotes that stint length. If the figure is missing or stale, the sentence says stint length is not available. The same rule applies to fuel margin and to "What does the model predict?".

## 4. A critical call cuts the reply

While the answer is playing, trigger a critical clip the usual way (safety car, or a recorded `FLAG_002`).

- `GET /api/radio/owner` shows `priority` 40 and a new `generation` immediately. The page watches that generation and pauses the current sample.
- The critical clip plays once, from the browser, not from the talkback process.
- The preempted talkback row is `playback` `interrupted` and `speak` false, so a page reload does not play it again.
- `POST /api/radio/speak` with that `event_id` returns HTTP 409 `interrupted` and does not render. A feed row older than 120 seconds returns 409 `stale`.

## 5. The pit call stays Phase 5

Ask "Should we box?".

The sentence quotes the current Phase 5 line ("Stay out." or "Box this lap.") or says "The call isn't current." Then read `GET /api/race-engineer/brief`. `action` is the same value as before the question.

A proposal such as "What if we box on lap 19" is a comparison, not a new call. "Yes" stores the proposal. The stored record has `adopted_by_strategy` false. The brief `action` is still the Phase 5 value.

## 6. No key, no second voice

Stop the processes, remove `OPENAI_API_KEY` from the environment, start them again, and ask the same question.

You still get the rules sentence. Nothing plays: not a second realtime voice, not an operating-system voice. The delivery log contains `fallback=fake`. With the ElevenLabs key removed as well, the same row is text only and `fallback` also contains `voice_unconfigured`. `POST /api/race-engineer/realtime/connect` is still 410 while `F1_ENGINEER_V2_LIVE=1`.

## 7. Read the latency and cost log

File: `logs/voice_talkback/radio_delivery.jsonl` (one JSON object per line). Session memory, which is not a strategy output, is under `logs/engineer_v2/` and is gitignored.

A turn line (`kind` `engineer_v2_turn`) carries:

| Field | Meaning |
| --- | --- |
| `stt_ms` | Speech recognition after the button release. Also `stt_s` in seconds. Cap 2.5 s, then "Say again." and no model call. |
| `llm_ms` | Classify and phrase. Cap 1.5 s, then the rules draft. |
| `prompt_tokens`, `completion_tokens` | Sum of `last_classify_usage` and `last_phrase_usage` when the OpenAI provider ran. Null on `FakeLlm`. |
| `llm_est_cost_usd` | `estimate_cost` for those token counts. A labelled estimate, not an invoice. |
| `tts_chars`, `tts_cache_hit`, `cache_hit` | On the turn line, `tts_chars` is the reply length and the cache flags are false. |
| `tts_ms`, `voice_id`, `tts_est_cost_usd` | On the turn line, `tts_ms` is 0 when the voice is not configured, and null when the browser will render. The speak-route line for that `event_id` has the measured `tts_ms`, `voice_id`, cache flag, and `tts_est_cost_usd`. |
| `total_ms` | Button release (or request start) to the turn result. |
| `fallback` | `fake`, `timeout`, `grounding`, `voice_unconfigured`, or a comma-separated list. |

Example, after a keyed question, on the turn line: `llm_ms`, `prompt_tokens`, `completion_tokens`, and `llm_est_cost_usd`. On the later speak line for the same `event_id`: `tts_ms`, `tts_chars`, `cache_hit`, `voice_id`, `tts_est_cost_usd`.

Confirm the file does not contain `OPENAI_API_KEY`, `ELEVENLABS_API_KEY`, PCM, or an SDP secret.

Caps, with no retry when a stage misses:

| Stage | Cap | On miss |
| --- | --- | --- |
| Capture | 8 s record, 20 s wait | Discard. No recognition. |
| Speech recognition | 2.5 s | "Say again." No model call. |
| Classify and phrase | 1.5 s | Rules draft. |
| Talkback speech | 2.0 s | Show the text. Play nothing. |
| Other `/api/radio/speak` callers | 6.0 s | The previous synthesizer cap. |

Critical radio does not wait on these. A critical claim during a talkback `/api/radio/speak` drops the WAV.
