# Simulator design

Seed `810`, 62 laps, 22 cars, player index 21. Session uid `8100000000000001` is synthetic and is never written to Postgres.

## Truth versus observation

`CarTruth` holds the pit laps, the compound plan, and the pre-drawn noise. `observe` returns lap, position, elapsed-time gaps, last lap, compound, tyre age, fuel, and pit status after the laps already run. Gaps are labeled `simulated_observed`, not `observed_udp`. The game rejoin field is left null. Future pit laps are not in the observation or in `strategy_snapshot_v1`.

## Lap model

Lap-synchronous: after lap k every car has completed k laps. Position is the rank of cumulative time. A gap is the difference of those times, so it cannot be negative.

```
lap = base + car offset + compound offset + 37.5 ms * age + 30 ms/kg * fuel + AR(1) noise + traffic
```

Traffic uses `traffic_loss_ms`: up to 700 ms, and only when the car ahead is slower and less than 0.8 s ahead. A pit lap adds 20855 ms, then the next stint starts at age 0 on the next compound in that car's plan.

## Strategies (seed 810)

| Plan | Cars | Shape |
|---|---|---|
| early one-stop | 4 | around lap 22, C4 then C3 |
| standard one-stop | 4 | around lap 31, C4 then C3 |
| late one-stop | 3 | around lap 40, C5 then C3 |
| two-stop | 11, including the player | around laps 18 and 40 |

Pit laps are jittered by the seed, kept at least 12 laps apart, and never on lap 1 or the last lap. The finished race had 11 one-stop cars and 11 two-stop cars. Consistency checks reported no errors. The player finished P4.

## Reproduce

```
python -m telemetry.shadow_undercut_eval
```

from the backend directory. That rewrites the JSON artifacts in this folder. It does not open Postgres.
