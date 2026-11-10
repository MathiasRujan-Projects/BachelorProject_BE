# Phase 8.3 design

Shadow only. `predict_rejoin` in `telemetry/pit_rejoin_shadow.py` does not call the Decision Engine or the radio.

A decision after completed lap L is a pit entry at the end of lap L+1. The player is treated as losing `pit_loss_s` of track time. A same-lap car behind whose measured gap to the leader exceeds the player's gap by no more than that pit loss reaches the rejoin slot.

Measured gaps are `observed_udp` and `simulated_observed` only when `gap_usable` is true and the sample is not stale. `estimated_from_distance` is counted and not used. Cars on a different `current_lap_num` are listed and are not positional rivals. If lap numbers are missing, usable gaps are treated as race order and that assumption is stored.

The game's `pit_rejoin_position` is copied as `game_rejoin_position` with role `separate_reference_not_truth`.
