# Rejoin model

Schema `pit_rejoin_shadow_v1`.

Player gap to the leader is 0 when the player leads. Otherwise it is the car-ahead gap to the leader plus the player's measured gap to that car. Both parts must be `observed_udp` or `simulated_observed`.

On the in-lap, each car's gap moves by `(car last lap - player last lap)` once per lap still raced before the stop. The pit loss is then added to the player's gap. A car passes only if that projected gap is ahead of the player at pit exit. Cars already `in_pit` are excluded. If a last-lap time is missing, that pace term is omitted and the result says so.

Output includes the car immediately ahead of the rejoin slot, the car immediately behind, their gaps, a traffic class, and a pit-loss sensitivity of 16.0 s, 20.855 s, and 26.0 s. That band is around the Phase 6 pooled fallback. It is not a Mexico measurement.

A later entry than L+1 reuses the decision-time gaps. The laps in between are not resimulated. That assumption is written on the result.
