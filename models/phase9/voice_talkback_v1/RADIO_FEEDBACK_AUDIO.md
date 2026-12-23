# Radio feedback audio

The open and close sounds are the files supplied on the desktop:

| File | Copied to | Duration | Format | Peak |
| --- | --- | --- | --- | --- |
| `OpenRadio.mp3` | `telemetry/voice_talkback/assets/OpenRadio.mp3` | 1.18 s | 44.1 kHz stereo MP3, 320 kb/s | -14.8 dB |
| `CloseRadio.mp3` | `telemetry/voice_talkback/assets/CloseRadio.mp3` | 1.36 s | 44.1 kHz stereo MP3, 320 kb/s | -6.0 dB |

The originals on the desktop were not modified. ffmpeg decoded both to WAV (`RIFF`, 44.1 kHz, stereo, 16-bit). The voice process decodes them once and plays that WAV. They are not sent to ElevenLabs and they are not part of the race-radio library.

The opening sound is played to the end before the microphone is opened, so the recording does not contain it. The microphone is closed before the closing sound plays, so the recording does not contain that either. Each file starts about 25 ms after its encoder delay. That delay is left in place.

Either sound can be turned off. Preview plays the file even when its checkbox is off, so you can hear it before enabling it. A missing file is reported and does not stop push-to-talk.

If a critical race call is using the output, the feedback sound is skipped. It does not wait for the call and it does not start a second player. The critical path is the existing arbiter used for BOX and other importance-5 messages.
