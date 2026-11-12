# Pit audio sequence

`clips_for("box")` is still only `PIT_002`. That clip is immediate and does not depend on the network.

When the Phase 9 files are present, the published plan adds, after that clip:

1. The visual compound clip, only if `recommended_tyre` is softs, mediums, hards, inters, or wets.
2. "Select them on the MFD and confirm the stop."

If the visual name is missing, including when the plan only has a C-code, the addition is the generic line: "Check tyre selection on the MFD and confirm the stop."

A stay-out call adds nothing. The radio engine builds one WAV, so the box words are in the same transmission as the reminder and are not held for a synthesis request.

The card text still carries the written reminder from `pit_instruction.py`. The audio is the clips above. The spoken compound is the visual name, not a guess from C1–C6.
