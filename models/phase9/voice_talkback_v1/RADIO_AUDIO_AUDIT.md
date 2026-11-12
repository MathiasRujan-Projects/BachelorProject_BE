# Radio audio audit

The recorded library is `ElevenLabs-Radio`. Playback is `RadioEngine`: radio open, the spoken lines, radio close. The browser asks `POST /api/radio/render` for one WAV. Talkback does not play those engineer calls itself. It only stops if a critical message arrives.

`PIT_002` is the operational box clip. Its clean text is "Box this lap. Box, box." The delivery tag already on that file is `[firm, decisive, controlled]`. It was not regenerated. Before this change, a box call played only that clip. The tyre name and the MFD sentence were written onto the message card and were not in the audio.

`PIT_001` is a separate clip, "Box, box." It is not the clip the live box call selects.

The 96-message catalog was left as it is. The new lines live in `audio/PHASE9/` and `metadata/phase9_radio.json`. They are registered onto the same engine, so one transmission can be `PIT_002`, then the compound, then the MFD line.

| Group | State |
| --- | --- |
| Existing 96 clips, including `PIT_002` | Valid. Not regenerated. |
| `PIT_002` emotion | Already firm and controlled. Left in place. |
| Compound, MFD, start, final, and the three emotion samples | New. 32 files recorded with `eleven_v4`. |
| Text-only MFD sentence from the previous phase | Still on the card. It is now also a clip when the file is present. |
| Unused new clip | `PHASE9_START_004` ("Five lights coming") is recorded but not selected. The game does not send a light count. |

No API key is stored in the manifest. The voice id is the same one already recorded for `PIT_002`.
