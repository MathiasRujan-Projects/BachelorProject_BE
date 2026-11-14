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

`F1_ENGINEER_V2_LLM=openai` uses `OpenAiLlmProvider` inside `ValidatingLlm` when the key is present. A missing key or a timeout falls back to `FakeLlm` and the turn log says `fallback=fake` or `fallback=timeout`. Talkback speech is rendered by `InstrumentedRadioSynthesizer` through `POST /api/radio/speak`. The talkback cap defaults to 6 seconds (`F1_TALKBACK_SYNTH_CAP_S`). Other callers of that route keep the 6 second synthesizer cap. A missing or mismatched ElevenLabs voice plays nothing.

Classify and phrase wait `F1_ENGINEER_V2_LLM_TIMEOUT_S` seconds (default 5). A missing key, an error, or a timeout falls back to the rules draft. That wait is also cut so it plus the talkback synth cap stays inside 12 seconds. With the defaults that is 5 + 6. The holding acknowledgement is on its own 1.5 second clock and does not change this budget. A feed row older than 120 seconds is still refused as stale. Phase 5 remains the only pit call. The talkback process waits `F1_ENGINEER_V2_TALK_TIMEOUT_S` seconds (default 13) for `POST /api/race-engineer/talk`, which covers that 12 second budget.

The rules draft is a short radio sentence. A general tyre question uses the compound, wear, and age it has, for example "Tyres, twenty-seven point five percent wear on the C4s, twelve laps in." It does not add that some other fact is unavailable. Stint length is spoken when the driver asked about the stint or tyre life, and when a full update already has the number. Fuel margin is called unavailable only when the question asked for the margin.

`F1_TALKBACK_TTS_MODEL` overrides the ElevenLabs model for talkback only and keeps the library voice id. Unset, talkback uses `ELEVENLABS_MODEL_ID` or `eleven_v4`. Talkback requests send `optimize_streaming_latency=3` on the existing text-to-speech URL. The audio format stays `pcm_16000`. Critical preemption is unchanged.

The API warms the live stack once at startup (context, profile, preferences, and the OpenAI client object) before the intro. A live turn does not import scikit-learn. `driver_dna` loads the synthetic-race helper only when a profile is generated, not when it is read.

Before the live test, record the two holding lines once. From `Backend/`:

```text
python -m telemetry.phase9_radio_build
```

That writes any catalog MP3 that is not already in the `ElevenLabs-Radio` manifest, including `PHASE9_ACK_001` ("Copy, give me a second.") and `PHASE9_ACK_002` ("Copy, I'll come back to you."). Clips that are already present are skipped. The two new lines are the tagged texts `[calm] Copy, give me a second.` and `[calm] Copy, I'll come back to you.` (65 characters). At the labelled rate of $0.00003 per character that is about $0.002. A live turn is separate: one gpt-4.1-mini classify and phrase (labelled $0.40 per million input tokens and $1.60 per million output tokens; the earlier smoke was 404 and 37 tokens, about $0.00022) plus one talkback synthesis of the reply (about $0.0036 for 120 characters). The holding clips are not billed again on each question.

## 0. One paid smoke check, only when you mean it

From `Backend/`, after the keys above are in `.env` (the loader also reads `../ElevenLabs-Radio/.env`):

```text
python scripts/v2_live_smoke.py --yes
```

Without `--yes` it exits and calls nothing. It runs one OpenAI classify-and-phrase turn on the mock race ("How are the tyres?") and one ElevenLabs mp3 of that reply, at most 120 characters, with the library voice and the talkback model. The file is `logs/engineer_v2/smoke.mp3` and is gitignored. The printout is provider, model, `llm_ms`, prompt and completion tokens, `llm_est_cost_usd`, `tts_ms`, `tts_chars`, whether the voice id matches the library, `tts_est_cost_usd`, total milliseconds, and the reply text. It then prints `stage_import_ms`, `stage_context_ms`, `stage_draft_ms`, `stage_llm_setup_ms`, `stage_llm_ms`, `stage_tts_setup_ms`, `stage_tts_ms`, `stage_write_ms`, and `unaccounted_ms` (total minus those stages). A missing key or a timeout prints a short line and no traceback. Any other failure prints the exception type and a short message with key-shaped text replaced by `[redacted]`, and no traceback. Do not run this from CI.

On a cold Windows process the old gap inside `total_ms` was the scikit-learn import pulled in by `driver_dna` reading a profile. That import is deferred. The stage lines show whatever is left.

## 1. Start the API, the lap engineer, then talkback

From `Backend/`:

```text
python -m uvicorn main:app --host 127.0.0.1 --port 8000
python -m telemetry.live_race_engineer
python -m telemetry.voice_talkback
```

`python -m telemetry.live_race_engineer` has to run beside the API. The API ingests UDP and serves `/telemetry`, the brief, and the feed. It does not decide laps and it does not watch the safety car. That process polls `/telemetry` and completed laps, writes the Phase 5 brief, and publishes safety-car, VSC, red-flag, and lap radio. Without it, V2 live has no current call to quote and no track radio. Talkback and `talkback_ack` are published by the API. The lap-radio dedup does not apply to those rows, and it does not suppress a safety call. Two safety-car, VSC, or red-flag lines on the same lap stay on the feed when they are different events. Publishing the same event id again is the only replay that is dropped. The API does not claim a talkback, intro, or holding-ack event. The browser claims it when it plays. A critical line marks a still-speakable talkback or holding-ack row `playback` `interrupted` and `speak` false.

Open the race control page from the frontend branch. With `F1_ENGINEER_V2_LIVE=1` the API publishes the pre-race intro once. With the flag off, `POST /api/race-engineer/talk` does not publish that intro. The talkback process only captures, transcribes, and posts to `POST /api/race-engineer/talk`. It also posts button state to `POST /api/race-engineer/ptt`. It must not call `winsound`.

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

Ask "Can we extend this stint?" when the Phase 5 brief has a fresh `forecast.tyre_laps_to_cliff`. The sentence quotes that stint length. If the figure is missing or stale, the sentence says stint length is not available, because this question asked for it. "How are the tyres?" does not add that sentence when stint length is missing. "What's the fuel margin?" says the margin is not available when it is missing. "How's my fuel?" still quotes the fuel figure it has and does not volunteer the missing margin. "What does the model predict?" says predictions are not available only when none of them can be used.

### Holding acknowledgement

If the answer audio is not ready within `F1_TALKBACK_ACK_S` (default 1.5 seconds) after the driver stops speaking, the API publishes one prerecorded line and the local player starts it. The clock for `/talk` is the request. The clock for push-to-talk is the button release, before recognition. The lines are "Copy, give me a second." (`PHASE9_ACK_001`) and "Copy, I'll come back to you." (`PHASE9_ACK_002`). They are catalog rows, not speech synthesized on the turn.

Generate them once, from `Backend/`, with the existing clip tooling:

```text
python -m telemetry.phase9_radio_build
```

That writes the MP3s and checksums under `ElevenLabs-Radio`. If neither file is present, the ack is skipped and only the answer is published. The live server never calls ElevenLabs for this line.

The ack row is its own feed message: `kind` `talkback_ack`, `priority` 20, `audio` `recorded`, `speak` true, and `context.answer_event_id` set to the answer's `event_id`. It is not repeated for that turn. It plays at about 1.5 seconds. The real answer plays when classify, phrase, and talkback speech have finished, still inside the 12 second budget. If the answer audio is ready before the clip starts, the clip is dropped. A critical call cuts it the same way it cuts any other line (`playback` `interrupted`, `speak` false). The answer is still published when it is ready. If that answer later becomes stale or interrupted, nothing further is said. The 120 second stale check is unchanged.

Frontend playback (PR #8, `race-radio.js`) plays `lap_radio`, `damage`, `track`, and `talkback`. An unknown kind plays only when its effective priority is at least 30. This backend keeps `talkback_ack` at priority 20 so it cannot cut the answer. Until the page is updated, the row is visible and not heard. The page change is: add `"talkback_ack"` to `RADIO_KINDS`, and in `linePriority` return `PRIORITY_TALKBACK` for `message.kind === "talkback_ack"` as well as `talkback`. Do not raise the row's priority to 30.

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
| `llm_ms` | Classify and phrase. Cap 5 s (`F1_ENGINEER_V2_LLM_TIMEOUT_S`), cut so the model wait plus the talkback synth cap stays within 12 s. Then the rules draft. |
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
| Classify and phrase | 5.0 s (`F1_ENGINEER_V2_LLM_TIMEOUT_S`) | Rules draft. Phase 5 is unchanged. |
| Model wait plus talkback speech | 12 s | The model wait is shortened so the two caps sum to at most 12 s. Past that, the rules draft. |
| Talkback speech | 6.0 s (`F1_TALKBACK_SYNTH_CAP_S`) | Show the text. Play nothing. |
| Holding acknowledgement | 1.5 s (`F1_TALKBACK_ACK_S`) | Play `PHASE9_ACK_001` or `PHASE9_ACK_002` if that file exists. Otherwise say nothing extra. |
| Stale feed row | 120 s | `POST /api/radio/speak` returns 409 `stale`. |
| Other `/api/radio/speak` callers | 6.0 s | The previous synthesizer cap. |

Critical radio does not wait on these. A critical claim during a talkback `/api/radio/speak` drops the WAV.
