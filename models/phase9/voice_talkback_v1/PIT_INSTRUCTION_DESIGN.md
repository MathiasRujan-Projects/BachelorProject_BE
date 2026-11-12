# Pit instruction design

`telemetry/pit_instruction.py` only rewrites words for a call that is already a box.

The published line still starts with the existing box sentence, then:

- known visual target: "Mediums. Check the MFD and confirm the stop."
- no visual target: "Check tyre selection on the MFD and confirm the stop."

Softs, mediums, hards, intermediates, and full wets are the only names. Damage and mandatory stops keep the word "Box" at the front. A stay-out call is not given the reminder.

One sentence is added. There is no separate planning call, entry call, and confirmation call, because that would stack three messages on the same decision. The existing dedupe in the radio importance gate is unchanged. `PIT_002` is still the clip for a box, so a missing compound phrase cannot silence "Box, box."

Talkback "Should I box?" uses the same suffix and still states the entry lap: a decision after completed lap L is entry at the end of L+1.

No controller input, macro, or MFD navigation was added.
