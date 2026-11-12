# ElevenLabs emotion tags

The model used for the new files is `eleven_v4`, the same model as the existing library. Tags are written only into the synthesis string. The clean `text` field, which is what the card shows, has no brackets.

Personality and emotion stay separate. Calm, concise, and firm still choose the talkback delivery tag for a live answer. The event clips below were recorded once, at a fixed intensity, in the same voice.

| Context | Intensity | Tag used on the new clips |
| --- | --- | --- |
| Routine talkback | 0 | existing `[calm]`, `[focused]`, or `[firm]` |
| Normal strategy | 1 | not re-recorded |
| Formation lap | 1 or 2 | focused, calm, encouraging, serious, optimistic |
| First green, if the formation lap was missed | 1 | encouraging or calm |
| Normal compound line | 1 | `[clear, professional]` |
| MFD reminder | 1 or 2 | `[firm, concise]` or `[firm, focused]` |
| Urgent box | 2 | still the existing `PIT_002` first. The extra lines do not replace it. |
| Final lap, normal | 2 | encouraging, optimistic, proud, determined |
| Final lap, damage or short fuel | 1 | calm |
| Final lap, close gap | 2 | focused, firm, serious |
| Emotion comparison only | 0, 2, 3 | `[calm]`, `[firm, focused]`, `[excited]` on the same sentence |

A calm preference does not retake these files. An urgent box does not wait for a new synthesis, and it does not use `[shouts]` or panic tags.

`PHASE9_MFD` was synthesized as "M. F. D." so the letters are more likely to be spelled. The card still says "MFD". Whether that pronunciation is right has to be checked by ear.

The first section of `preview_emotion_comparison.mp3` is `PHASE9_EMO_NEUTRAL`, synthesized as `[calm]`. That take is the reference. Race-start and final-lap lines stay in the same voice. A line that was recorded quiet (`quietly confident`) or excited was recorded again with `[calm]`. The words did not change. Routine talkback was already neutral. A box call still opens with the existing firm `PIT_002` clip.
