# Mexico readiness

**READY WITH LIMITATIONS.**

Phase 5 is still the only operational pit decision. The additions are words, clips, and shadow readings.

## Voice and weather

The driver can hold Right Ctrl, or a button registered on the Profile page, and ask about gaps, tyres, fuel, the pit call, and the weather. Answers use live UDP, the Phase 5 brief, or the Phase 8 shadow file, and they say when a figure is missing. A weather idea does not order a pit. On 12 November 2026 the wheel was visible to WinMM as Thrustmaster vendor `044F`, product `B696`, under the OEM name Thrustmaster Advanced Mode Racer. No physical button was pressed during that check, so a race button is not yet bound. Speech latency on a live call was not measured. Forecast samples are not stored in the database, so an old race cannot be replayed for its forecast.

Detail is in `MEXICO_WEATHER_READINESS.md` and `ARCHITECTURE.md`.

## Expressive radio

| Item | State |
| --- | --- |
| Start radio | One formation-lap line, or a first-green line if that lap was missed. The five-lights line is recorded and not used. |
| Final-lap radio | Once, when the live lap equals the race distance, with a quieter pool for damage or short fuel. |
| Emotion | New clips use `eleven_v4` and the existing voice. Listen before treating the tone as settled. |
| Compound box audio | Existing `PIT_002`, then the visual compound, then the MFD line, in one WAV. |
| MFD reminder | In that WAV. The recording spells "M. F. D." The card still says "MFD". |
| Critical priority | The box clip stays first and is not synthesized during the race. |
| Overlap | Start and final lap use the existing radio feed. |
| Phase 5 | Not modified. |

The five listening files are listed in `MP3_PREVIEWS.md`.

## Radio control

Hold and Toggle, the wheel binding, and the open and close sounds are implemented. The voice process owns the wheel and the microphone. The Profile page reaches it only through localhost. A critical BOX clip keeps the speaker; the open and close sounds yield.

The physical button press, headphone playback, and an F1 26 session were not run as part of this check. Until those are done, treat the binding as ready to test, not as a completed track validation. Detail is in `HARDWARE_VALIDATION.md`.
