# Pit rejoin prediction — feasibility

## Rating: partially supported (live); requires additional data (historical gaps)

A **causal** estimate of where the player rejoins after a stop is already sketched in `telemetry/track_position.py`:

Inputs used today: live `cars_progress` (position, `delta_to_leader_ms`, pit status, result status), player index, stop cost in seconds.

It does **not** use `m_pitStopRejoinPosition`. That field is the game’s player-car estimate, persisted on `session_condition` for the five opponent races, and is documented as wrong under SC (called P5/P9, rejoined P1).

## What 8.0 adds

- Source labels on position/gap (`observed_udp`, `estimated_from_distance`, `unavailable`). `strategy_gap_to_leader_ms` is null unless the gap was measured.
- Live SC period counts and weather forecast on `session`.
- `opponent_field.neighbours_after_rejoin` — **current** order around a candidate slot, explicitly not a future traffic-loss prediction.
- Prepared columns for storing measured gaps at the line (not applied).

## Feasible now (live, offline AI)

| Input | Status |
|---|---|
| Player position, total distance | observed |
| Opponent total distance, position, pit status | observed live |
| Relative gaps | observed when UDP deltas ≠ 0; otherwise reconstructed |
| Circuit pit loss | player `pit_loss` model (existing) |
| Opponent last-lap pace | live `last_lap_time_ms` + session-history cache |
| Safety car state | `session_condition` / live `safety_car_status` |
| Game rejoin (reference) | persisted, 5 races |

A live estimate comparable to the game field is **ready to shadow-log** (compare `track_position.estimate_rejoin` vs `pit_rejoin_position` vs actual position after the next pit). That is calibration, not a new BOX rule.

## Not feasible without more data

- Historical replay of the gap picture at a past decision frame (gaps were not stored).
- Online restricted lobbies if the game zeros positions (decoder already ranks by distance; evidence = reconstructed).
- Treating game rejoin as a label for supervised learning (it is not the outcome).

## Actual rejoin outcome

After a pit, player `race_state.position` and opponent `position_end` on the out-lap **are** stored on the five races. That is the ground truth for calibration. Do not train on `m_pitStopRejoinPosition`.
