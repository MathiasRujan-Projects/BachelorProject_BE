# MP3 previews

The race-start preview was rebuilt on 12 November 2026 after the first listening pass.

The first `preview_race_start.mp3` was not a lower-bitrate file than `preview_final_lap.mp3`. Both had been encoded the same way, about 85 kb/s. The source file `PHASE9_START_001.mp3` was the outlier: 128 kb/s, 44.1 kHz, mono, the same format as the final-lap source, but speech level was −26.4 dB against −17.7 dB for the final-lap source and −22.9 dB for the preferred neutral take. Its peak was −12.4 dB. The synthesis line was `[focused, quietly confident]`, which is what pulled the level down. The radio mix then had to turn that quiet take up, which is the thin sound in the preview.

That line was recorded again as `[calm]`, the same direction as the first section of `preview_emotion_comparison.mp3`. The new source is −24.3 dB speech and −8.3 dB peak, still 128 kb/s. `PHASE9_START_009` was the next-quietest start line and was recorded again the same way. `PHASE9_FINAL_006` used `[excited, controlled]` and was recorded again as `[calm]` so the pushing line does not change voice. The other start and final files were left. Their speech levels sit between about −23 and −18 dB, next to the neutral reference and `PIT_002`.

The rebuilt previews are 192 kb/s, 44.1 kHz, stereo, from the radio engine. After that mix, the new start preview and the final-lap preview are both about −18.5 dB speech. The emotion comparison file was not re-encoded.

| File | Bytes | Duration | Bitrate |
| --- | --- | --- | --- |
| `logs\voice_talkback\previews\preview_race_start.mp3` | 102234 | 4.23 s | 192 kb/s |
| `logs\voice_talkback\previews\preview_final_lap.mp3` | 84679 | 3.50 s | 192 kb/s |
| `logs\voice_talkback\previews\preview_pit_medium_mfd.mp3` | 220725 | 9.17 s | 192 kb/s |
| `logs\voice_talkback\previews\preview_race_engineer_demo.mp3` | 432630 | 18.00 s | 192 kb/s |
| `logs\voice_talkback\previews\preview_emotion_comparison.mp3` | 83162 | 8.83 s | 75 kb/s, unchanged |
| `logs\voice_talkback\previews\preview_race_start_quality_comparison.mp3` | 215710 | 8.96 s | 192 kb/s |

The comparison file is the previous race-start preview, a short gap, then the corrected one. Full paths start at `C:\Users\mathi\Desktop\BachelorProject\Backend\`.
