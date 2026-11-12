# Speech recognition

## Choice

The race PC has an RTX 2060 Super and must run F1 26 at the same time. A large GPU transcription model is the wrong default: it competes with the game for memory. The selected configuration is a small English model on CPU.

| Order | Engine | Model | Device |
| --- | --- | --- | --- |
| Preferred | faster-whisper | `tiny` | CPU, `int8` |
| Fallback | OpenAI audio transcriptions | `gpt-4o-mini-transcribe` | Network |
| Last | none | The service stays up and asks the driver to say it again | |

`TALKBACK_STT=auto` uses faster-whisper when the package imports, and otherwise the OpenAI transcriber already used by the realtime radio session. `TALKBACK_STT_DEVICE=cuda` is allowed. If that load fails, the recognizer retries on CPU.

On 11 November 2026 this environment did not have `faster-whisper`, `whisper`, `sounddevice`, `pygame`, or the `elevenlabs` package installed. `OPENAI_API_KEY` is present, so `auto` currently uses `gpt-4o-mini-transcribe`. No transcription request was sent during implementation, so speech latency on this PC was not measured.

Install the local engine before the race if you want talkback to survive a network loss:

```powershell
pip install faster-whisper
$env:TALKBACK_STT = "faster_whisper"
$env:TALKBACK_STT_MODEL = "tiny"
$env:TALKBACK_STT_DEVICE = "cpu"
$env:TALKBACK_STT_COMPUTE = "int8"
```

The first run downloads the tiny weights. Do that before the race, not on the formation lap.

## Language and vocabulary

The language is English. The recogniser is prompted with team-radio words: box, pit, undercut, overcut, tyres, fuel, gap, damage, position, safety car, DRS, strategy. The prompt biases the transcript. It does not decide the answer.

## Rejection

A transcript is dropped when:

- the clip is shorter than 0.25 s
- the RMS level is below `TALKBACK_SILENCE_RMS` (default 250)
- the text is empty
- faster-whisper confidence is below 0.35, or a segment's no-speech probability is above 0.6
- the request times out (default 12 s)

The driver hears "Say again." The telemetry query does not run on a rejected transcript.

## Audio retention

The PCM buffer lives in memory until transcription returns. It is deleted with the buffer. `TALKBACK_KEEP_AUDIO=1` writes a WAV under `logs/voice_talkback/debug/` for a debugging session. That directory is gitignored. Leave the flag off for the race.
