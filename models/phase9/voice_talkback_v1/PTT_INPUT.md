# Push-to-talk input

The Profile page is the normal way to choose the wheel button, Hold or Toggle, and the open and close sounds. Those settings are stored with the driver profile. See `PTT_PROFILE_SETTINGS.md`, `WHEEL_BUTTON_BINDING.md`, and `PTT_HOLD_TOGGLE.md`.

The talk key is polled. It is not registered as a global hotkey, so the game still receives the key. Choose a key F1 26 does not use. The default is Right Ctrl (`VK_RCONTROL`, `0xA3`).

Holding the key keeps one recording open. Further polls while it is down do not start another recording. Releasing the key stops the microphone. The recording timer defaults to 20 seconds. If the control is still down when that timer ends, talkback waits for the release before it will record again.

## Keyboard

```powershell
$env:TALKBACK_PTT_KEY = "RIGHT_CTRL"
```

Accepted names include `RIGHT_CTRL`, `LEFT_CTRL`, `RIGHT_ALT`, `LEFT_ALT`, `RIGHT_SHIFT`, `LEFT_SHIFT`, `SCROLL_LOCK`, and `PAUSE`. A numeric virtual-key code is also accepted.

This works while F1 26 has focus because `GetAsyncKeyState` reads the key state without taking focus from the game.

## Steering wheel

No button index is built in. Until a button is saved from the Profile page, or `TALKBACK_WHEEL_BUTTON` is set while the profile block is still unconfigured, only the keyboard talks. A saved profile overrides those environment values.

Discovery uses the Windows joystick API (WinMM) and XInput. It reads buttons only. It does not open a force-feedback effect, and it does not install a driver.

```powershell
cd C:\Users\mathi\Desktop\BachelorProject\Backend
python -m telemetry.voice_talkback --discover
python -m telemetry.voice_talkback --listen-button 15 --wheel-api winmm --wheel-index 0
```

`--listen-button` prints the first button that goes down. Put that number in the environment before the race:

```powershell
$env:TALKBACK_WHEEL_API = "winmm"
$env:TALKBACK_WHEEL_INDEX = "0"
$env:TALKBACK_WHEEL_BUTTON = "8"
```

If the controller disappears, talkback logs one warning and keeps the keyboard. A button that the game also uses will still perform its game function, because this process does not capture the device exclusively. Bind a button you do not need on track.

## What this PC showed on 12 November 2026

`--discover` listed the same microphones as before and one WinMM joystick. XInput was empty. The joystick's Windows product string is `Driver joystick Microsoft PC`. Its vendor and product ids are `044F` and `B696`, and the OEM name in the registry is `Thrustmaster Advanced Mode Racer`. PnP reports the same USB device as `Thrustmaster Advanced Mode Racer (USB)`. No button was down during that read. Binding is done from the Profile page, not by assuming an index. See `HARDWARE_VALIDATION.md`.

## What this PC showed on 11 November 2026

`--discover` listed nine recording endpoints and no joystick or XInput controller. The Thrustmaster T248R was not visible to Windows at that moment. Keyboard talk is usable. A wheel button still has to be bound on the physical wheel before the race. See `MEXICO_READINESS.md`.

## Microphone

The microphone is opened when the key goes down and closed when it is released. Capture is 16 kHz, mono, 16-bit PCM. A missing or unplugged microphone is logged. The race engineer process keeps running.

Do not select `Stereomix` or another loopback device. That records the game instead of the driver. Set `TALKBACK_MIC_DEVICE` to a headset or podcast microphone, for example:

```powershell
$env:TALKBACK_MIC_DEVICE = "PD200X"
```

An empty value uses the Windows default recording device (`WAVE_MAPPER`). Set that default in Windows sound settings to the headset, not the stereo mix.

Windows reports the device name in a 32-character field, so the discovery list is truncated. A short unique fragment of the name is enough to bind it.
