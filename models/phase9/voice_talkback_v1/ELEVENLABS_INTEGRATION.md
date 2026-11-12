# ElevenLabs integration

Talkback uses the radio that is already in the project. It does not create a second voice.

## Recorded clips

`telemetry/radio_clips.py` still assembles the ElevenLabs library in `ElevenLabs-Radio`. Talkback asks for a clip only when the line is one of those templates:

| Answer | Clip plan |
| --- | --- |
| Measured gap | `GAP_AHEAD` or `GAP_BEHIND`, seconds below 10 to one decimal |
| Pit window opening lap | `PIT_WINDOW_OPENS` |
| Laps remaining | `LAPS_REMAINING` |
| Fresh Phase 5 BOX while the driver is on the entry lap | `PIT_002` ("Box this lap. Box, box.") |

The spoken log still contains the explicit entry lap, for example "Box at the end of lap 24." The clip is used only when the live lap is that entry lap. A stale BOX does not play `PIT_002`.

If the library cannot render the plan, talkback falls through to dynamic speech.

## Dynamic speech

Everything else goes to the ElevenLabs text-to-speech HTTP API. The voice is `ELEVENLABS_VOICE_ID`. The model is `ELEVENLABS_MODEL_ID`, which is `eleven_v4` on this account, the same model as the clip library. v4 understands the delivery tag. Flash and Multilingual v2 are not used, because they can read the brackets aloud.

The tag follows the radio style:

| Style | Tag | Preference value |
| --- | --- | --- |
| calm | `[calm]` | `balanced` |
| concise | `[focused]` | `minimal` |
| firm | `[firm]` | `detailed` |

The words stay the same. The tag only changes delivery. The male/female dashboard preference is still stored and still does not retarget the voice.

Requests time out after `TALKBACK_TTS_TIMEOUT_S` (6 s). HTTP 429 is logged as a rate limit and the answer is not retried in a loop. Other HTTP failures and timeouts are logged without the API key or the request header. A cache file under `logs/voice_talkback/cache/` is the hash of the voice, model, style, and sentence. The cache is trimmed to 200 files. It is gitignored.

## What is not sent

The transcript log contains the recognised text and the latency. It does not contain the API key, the microphone WAV, or the raw PCM, unless debug audio was turned on deliberately.
