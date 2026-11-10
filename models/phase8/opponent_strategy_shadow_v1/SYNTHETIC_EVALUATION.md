# Synthetic evaluation

Command: `python models/phase8/opponent_strategy_shadow_v1/run_eval.py`

Singapore-style full grid from `telemetry.race_sim`, seed 810, 62 laps, observed after completed lap 20.

The player's lap-boundary rank was P12. The shadow pit-exit place for a 20.855 s stop was P18. Across 16.0–26.0 s the place range was P18–P20. Traffic class was `clean_air`. Relative pace on the in-lap is included. The lap-boundary rank is still not a pit-exit measurement.

That lap-boundary rank is not a pit-exit position. The simulator orders cars at a shared lap boundary. The shadow model was not scored against it as truth.

Fresh pace in this run was set equal to the player's last lap, so no undercut pace was invented. The strategy call was `hold_strategy` / `no_positional_pass`.

A separate unit test, with an explicit faster fresh lap, checks that a positional undercut is labeled only when the stop is also faster than staying out and the player ends ahead of the car in front.
