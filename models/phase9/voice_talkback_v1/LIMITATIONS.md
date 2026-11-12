# Limitations

- The T248R was not connected during implementation. `--discover` returned no WinMM joystick and no XInput controller. Keyboard talk works. A wheel button is unbound until you set one.
- `faster-whisper` is not installed. Speech uses the OpenAI mini transcriber when the network and key are available. There is no measured speech latency.
- ElevenLabs dynamic speech was not timed. Recorded gap, window, laps, and box clips do not need the network when the library can render them.
- Local playback of a critical box call is off by default so it does not double the existing radio page. Confirm that page is audible before the race, or set `TALKBACK_PLAY_CRITICAL=1` and mute the page.
- The browser talk button on the live radio page is a separate OpenAI realtime session. Do not hold it at the same time as this push-to-talk key.
- Windows device names are truncated at 32 characters. Bind a microphone with a short unique fragment, and do not bind Stereomix.
- A fuel reading of zero laps and an empty tank is reported as unavailable. F1 often sends zeros when the car's fuel telemetry is restricted. Talkback will not announce that the car is out of fuel from those zeros.
- Tyre-life laps are spoken only when the Phase 5 forecast publishes `tyre_laps_to_cliff`. No second tyre model was added.
- Opponent names are spoken only when the participant packet contains that name. A missing name stays "the car ahead".
- Distance-estimated gaps are refused.
- Shadow undercut, overcut, and rejoin lines are estimates. Mexico pit loss is the pooled fallback, and the rejoin line says so.
- Questions outside the phrase table are refused. There is no open conversation and no model that can change strategy.
- Talkback does not write the race brief and does not publish into the live message feed, so the on-screen radio card will not show the driver's question unless you are watching the talkback log.
- Force feedback is untouched. No Thrustmaster driver or firmware was modified.
