# Mexico weather readiness

**READY WITH LIMITATIONS.**

The live session packet already carries current weather and the forecast array. Talkback can read them. A weather-based pit idea stays in the shadow result and does not change Phase 5. A BOX call that already has a visual tyre name tells the driver that name and asks them to check the MFD.

| Question | Now |
| --- | --- |
| Can the driver ask the current weather? | Yes, from the latest session packet, if it is not stale |
| Can the driver ask when rain is expected? | Yes, as "around N minutes" from the game's offset |
| Can the driver ask whether rain affects the stop? | Yes, as a shadow reading. It will not order a pit |
| Will a genuine BOX name the compound? | Only when Phase 5 already published a visual tyre name |
| Is there an MFD reminder? | Yes, in the published box text and in the talkback answer |
| Is there a confirmation reminder? | Yes. The engineer also says it cannot see whether the stop was confirmed |
| Do urgent box calls still play? | Yes. `PIT_002` is unchanged and is not waiting on a network voice |

Still to hear in the game: one live forecast sentence, one real BOX with a known visual compound, and confirmation that the card text is acceptable beside the existing "Box, box" clip. The forecast has never been stored in PostgreSQL, so a past race cannot be replayed for its forecast samples.
