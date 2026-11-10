# Phase 8.1 summary

Singapore session `-4194572955582415123` is the calibration race: 62 dry laps, 21 opponents, no safety car and no red flag. Re-checked read-only. Texas was the other clean race and has no C5. Madrid, Baku, and Austria were interrupted.

The seed-810 sim runs 22 cars. Positions are ranks of cumulative time. Eleven cars stop once and eleven stop twice. Consistency checks were empty. The player finished P4 on that seed.

The shadow module is an **early-pit timing** evaluator. After completed lap L it compares a stop at the end of L+1 with a stop at the end of L+2. Both pay the pit loss once. `box_shadow` means the earlier stop is faster by more than 0.5 s. It does not mean the car ahead was undercut. `opponent_undercut_feasibility` was `not_feasible_in_horizon` on every one of the 58 decision laps.

Of those 58 laps: 16 `box_shadow`, 0 `stay_out_shadow`, 42 `near_tie`, 0 `insufficient_evidence`. Among the 16 box calls, all 16 paired branches were also faster when stopping early, so the false-positive count on that slice is 0. There were no stay calls, so a false-negative rate is not defined. The 42 near-ties are not missed calls. Mean box-minus-stay time was −330 ms (median −313 ms). Mean regret on the 16 calls was 0 ms inside this model. Mean lap-synchronous rejoin error was 0.43 positions. That rejoin is not a pit-exit position.

Pit loss from 16 s to 28 s does not change that time delta, because both branches pay it. Degradation does. See `SENSITIVITY_ANALYSIS.md`.

Live BOX, radio, Phase 5, and the database were not changed. Migration 13 is prepared and not applied.

Reproduce: `python -m telemetry.shadow_undercut_eval`
