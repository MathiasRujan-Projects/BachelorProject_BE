# Limitations

The race is a lap-synchronous model calibrated on one dry Singapore race. It is not an F1 26 replay and it is not evidence that the shadow call would help a real race.

- Compound offsets mix the tyre with the cars that used it. C5 was only two stints.
- Pit loss is transferred from other circuits (20.855 s). It was not measured at Singapore.
- Fuel burn, the noise process, and the 0.8 s traffic gap are assumptions.
- No retirements, no safety car, no wet, no red flag, no mistakes beyond the noise term.
- Cars cannot be on different lap numbers. A real gap at the player's crossing, while others are mid-lap, is not represented.
- Over two laps the shadow does not repay a 20 s pit loss. `opponent_undercut_feasibility` was not feasible on any baseline decision lap. `box_shadow` means the earlier stop is faster than stopping two laps later.
- The baseline emitted no `stay_out_shadow` calls. A false-negative rate is therefore undefined. Near-ties are not counted as misses.
- The matched comparison cancels pit loss, so varying it from 16 s to 28 s does not test whether 20.855 s is the right Singapore value.
- `deadband_s = 0.5` is exploratory.
- Synthetic sessions must not be inserted into `lap`, `opponent_lap`, or the player ML tables. The prepared `strategy_snapshot` table rejects provenance other than `live`, and it has not been created.
