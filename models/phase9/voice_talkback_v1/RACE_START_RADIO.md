# Race-start radio

The game does not send a starting-light counter. `safety_car_status` 3 is the formation lap. That is the pre-start signal.

While the status stays on formation, one line is chosen from the **formation-lap** pool (`PHASE9_FORMATION_*`: warm tyres, brakes, engine). The choice is `session uid % pool size`, so the same session repeats the same line and tests do not draw at random. A different session tries not to repeat the previous clip id when the pool has more than one line.

At lights out (green racing, after formation was seen), one **race-start** motivational line is chosen from the start pool (`PHASE9_START_*`). Formation-lap lines are not repeated at LGOT.

`PHASE9_START_004` ("Five lights coming") is recorded and is not in that pool.

`PHASE9_START_009` ("long race ahead") is included only when `total_laps` is at least 40.

If the first racing sample is already green, on lap 1, and formation was never seen, the line comes from the first-green pair instead:

- "Good start. Settle into the rhythm."
- "We're racing now. Keep it clean."

Those lines do not mention the lights. A second sample does not speak again. Practice and qualifying session types are ignored. A new session uid starts the choice over.

The in-lap pulse publishes the line only when the MP3 is present, with importance 4, through the same radio feed as the other engineer calls. A missing file is skipped rather than spoken by another voice.
