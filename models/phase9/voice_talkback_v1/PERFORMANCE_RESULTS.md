# Performance results

Measurements below were taken on this Windows PC on 11 November 2026. F1 26 was not running. The T248R was not connected. No microphone clip was recorded. No ElevenLabs or OpenAI request was sent, so speech and synthesis latency are not claimed.

## Software

| Step | Result |
| --- | --- |
| Intent classification, 200 identical questions | 0.0575 s total, about 0.29 ms each |
| Telemetry query, 50 gap questions on one in-memory snapshot | 0.0133 s total, about 0.27 ms each |
| `poll_once` on a fake keyboard, 1000 calls | 0.00026 ms each |
| Press edge on that fake keyboard | 0.003 ms |

The live loop sleeps `TALKBACK_POLL_S` between polls. The default is 10 ms, so a key change is noticed on the next poll. That 10 ms figure is the configured wait, not a measurement of a physical key.

## Not measured

| Step | Why |
| --- | --- |
| Physical PTT key | No timed key press was captured |
| T248R button | No controller was enumerated |
| Microphone open and record | Discovery listed devices. No clip was recorded |
| Speech recognition | `faster-whisper` is not installed. The OpenAI fallback was not called |
| ElevenLabs generation | The key and voice are configured. No synthesis request was sent |
| End-to-end release-to-voice | Requires the two steps above |
| CPU while F1 26 is running | The game was not started |
| GPU memory | Talkback defaults to CPU and did not load a GPU model |

## Resource choice

Default speech is CPU `tiny` / `int8` when faster-whisper is installed, specifically so the RTX 2060 Super can stay with the game. That trade-off was not timed against a frame-time capture.
