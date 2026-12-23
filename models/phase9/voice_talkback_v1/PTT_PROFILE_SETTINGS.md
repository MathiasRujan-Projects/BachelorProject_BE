# Profile radio settings

Radio controls are part of the driver profile in `models/phase7/engineer_preferences.json`, under `radio_ptt`. The Profile page writes them through `PUT /api/profile/preferences`. Saving any other preference does not clear this block.

`configured` stays false until the page, or another caller, saves `radio_ptt`. Until then the voice process keeps the environment values, including `TALKBACK_PTT_KEY` and `TALKBACK_WHEEL_BUTTON`. After a save, the profile wins for the mode, key, wheel identity, feedback switches, and recording timeout.

The voice-talkback process is the one that reads the wheel and the microphone. FastAPI does not poll the controller. It accepts radio routes only from `127.0.0.1` or `::1`, and only when the browser `Origin` is this machine. It then calls `http://127.0.0.1:8765`. If that process is down, the profile still saves and the next launch loads it.

A change that arrives while the microphone is open is held and applied when the recording ends. It does not cut the current take.

These settings do not change Phase 5, Phase 8, or the weather shadow.

One profile file is shared by every browser that uses this backend. A second browser profile on the same PC does not get a separate radio binding.
