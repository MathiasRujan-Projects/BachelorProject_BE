# Mexican Grand Prix

Autódromo Hermanos Rodríguez is track id **19**, name **Mexico**, when the session packet says so. The code does not hardcode 71 laps. `m_totalLaps` on the session packet is what the snapshot and the strategy use. A 100% race is 71 laps only if the game sends 71.

Tyre compounds, weather, and pit-speed limit come from the UDP session and car-status packets. Nothing is filled in for Mexico in advance.

## Pit loss

The frozen Phase 6 profile has measured stops for 11 circuits. Mexico is not one of them. `pit_loss_for` will use the pooled mean, about **20.855 s**, with `reliability: fallback` and `n_stops: 0`. That number is not a Hermanos Rodríguez measurement. The snapshot stores that evidence beside the value. It is not presented as a circuit measurement.

## Can the race be recorded?

Migration 13 is applied. A five-lap Mexican Grand Prix, session `8855599828151813276`, stored four live snapshots for completed laps 1–4. Each opponent gap on those laps is `observed_udp`, fresh against the snapshot session clock, and strategy-usable. The leader's gap is 0 ms and stays observed. Lap 5 has no timed lap and no snapshot, which is the completed-lap rule.

A standard five-lap dry race no longer forces a two-compound stop. 25%, 35%, 50%, and 100% dry presets still do. Packet 15 is merged only if the game sends it.
