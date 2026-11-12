# Audio priority

One player owns the speakers. Talkback and a critical call do not play at the same time. An interrupted talkback line is marked stale and is not started again.

| Priority | What it is | What talkback does |
| --- | --- | --- |
| 1 | Critical box and safety. Live message importance 5 or higher | Stop talkback. Do not play the answer |
| 2 | Urgent damage and race control. Message kind `damage` or `track` | Same as critical |
| 3 | The driver's question | Play if nothing above is active |
| 4 | Ordinary engineer radio, importance 4 | Left to the existing radio page. It does not cut off a question already being answered |

The existing race engineer still decides which calls are important. Talkback does not change `radio_importance.py` and does not change a BOX rule. It watches `models/phase4/live_messages.json`. Messages that were already in the file when talkback started are ignored, so an old box call is not repeated at startup.

## Local playback of the critical call

`TALKBACK_PLAY_CRITICAL` defaults to off. The existing radio page already renders the recorded clip through `/api/radio/render`. Playing that same clip again in this process would double the voice.

With the default, a critical message stops talkback and the existing radio page says the box call. Set `TALKBACK_PLAY_CRITICAL=1` only when the browser radio is muted and this process is the only speaker. The critical clip is then rendered with the same `render_wav` path and played after talkback has stopped.

## Failures

A missing output device, a failed clip render, or an ElevenLabs timeout leaves the text in the event log and does not stop telemetry. The next question can still be asked.
