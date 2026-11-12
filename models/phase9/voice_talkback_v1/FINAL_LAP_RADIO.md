# Final-lap radio

The line is published when the live lap number equals `session.total_laps`, the session is a race, the safety-car status is green, and the player has not finished. It is not tied to a circuit length.

It is sent once. A later sample on the same lap is ignored. If the lap number goes backwards, as on a flashback, the flag is cleared and the last lap can be announced again. A finished result status does not get the line.

The pool depends on the car, not on a story:

- Front-wing damage at or above 30, or fuel remaining between 0 and 1.5 laps: "Keep it clean" or "Bring the car home." The pushing line is not used.
- Gap ahead under 1.5 seconds: the focused lines ("Stay focused", "Hit your marks", "No mistakes").
- Gap ahead from 1.5 to 4 seconds, with fuel and damage not in the careful band: "One more lap. Keep pushing."
- Otherwise the general final-lap lines.

No championship position is invented. The same uid rule picks the line inside the pool.
