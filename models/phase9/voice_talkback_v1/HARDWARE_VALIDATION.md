# Hardware validation

Checked on this PC on 12 November 2026, with the wheel connected.

## What Windows reported

PnP, present and working:

`Thrustmaster Advanced Mode Racer (USB)`

`USB\VID_044F&PID_B696\...`

WinMM joystick 0:

| Field | Value |
| --- | --- |
| Product string | `Driver joystick Microsoft PC` |
| OEM registry name | `Thrustmaster Advanced Mode Racer` |
| Vendor / product | `044F` / `B696` |
| Buttons | 26 |
| Axes | 6 |
| Driver key | `DINPUT.DLL` |
| Buttons down at the read | none |

XInput slots 0–3 were empty. The wheel is in the DirectInput / advanced path, not the XInput path. The voice process therefore uses WinMM for this device. Discovery reads button state only. It does not open a force-feedback effect.

The generic product string is what WinMM returns for this driver. The page shows the OEM name, and it also shows the raw product string when the two differ. The code does not rename the device to T248R by itself. `044F` is Thrustmaster's vendor id, and this is the only joystick Windows enumerated.

## What was not done

No button was pressed during the read, so no button number was learned from the hardware. Reconnect, focus changes, and F1 26 in the foreground were not exercised. `GetAsyncKeyState` and `joyGetPosEx` do not require this application's window to be focused. That is a property of those APIs. It is not a result from a session with the game in front.

The same physical button can still be mapped inside F1 26. This project does not change that mapping. Pick a button you can spare on track.

## Manual check

From `Backend`:

```powershell
.\start-dev.ps1
python -m telemetry.live_race_engineer
powershell -ExecutionPolicy Bypass -File .\scripts\start_voice_talkback.ps1
```

From `Frontend`:

```powershell
.\start-dev.ps1
```

Open `http://localhost:5173/analytics/#profile`.

1. The device line should name Thrustmaster Advanced Mode Racer, WinMM index 0, 26 buttons.
2. Register Button, press one wheel button, and confirm the number that appears.
3. Hold to Talk: press and release. You should hear the open sound, then the close sound, then the engineer if the microphone and the speech keys are configured.
4. Toggle to Talk: one press opens, the release does nothing, the next press closes.
5. The microphone line should move through Recording, Processing, and Responding while that happens.
6. Stop and start the voice process. The same button should still be bound.
7. Unplug the wheel. Right Ctrl should still talk, and the page should say the wheel is disconnected.

A BOX call is still the Phase 5 clip. The open and close sounds stay out of its way.
