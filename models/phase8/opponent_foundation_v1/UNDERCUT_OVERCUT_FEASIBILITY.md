# Undercut / overcut / traffic / opponent strategy — feasibility

## Undercut — partially supported

Estimate: player boxes, fits a fresh set, gains on the car ahead who stays out.

| Input | Live | Historical (5 races) |
|---|---|---|
| Player fresh-tyre pace | Phase 5 `fresh_pace` / next-stint (player only) | player `lap` + `lap_feature` |
| Opponent current pace | `last_lap_time_ms`, session-history cache | `opponent_lap.lap_time_ms` |
| Opponent tyre age | `cars_compounds.tyres_age_laps` | `tyre_age_start` / `_end` |
| Gap to opponent | live deltas (udp or reconstructed) | **position only**, no gap |
| Pit-loss | player pit-loss model | player pit-loss; opponent stationary time unknown |
| Short-horizon gain | can be computed from the above with uncertainty | *ex post* from lap times after the stop |

Do **not** assume the opponent will pit on a known lap. Stint tables show what they **did**, not a published strategy.

A transparent heuristic (player pit loss vs expected delta of a fresh vs aged set over 1–3 laps, vs the car ahead) can be **shadowed** on live telemetry and scored *ex post* on the five races using positions + lap times. It cannot be scored on the 15 older races.

## Overcut — partially supported / requires additional data

Needs the opponent’s **pace after they box**. Live: we see their pit status and the next `last_lap_time_ms` / history lap, plus new compound/age 0. Historical: the pit lap is flagged; the following laps have the new compound. Missing: their pit-loss seconds (only player pit timers exist) and the gap at the moment they boxed.

Overcut risk (tyre cliff, SC) is only as good as the player wear model plus SC flags. Opponent wear % is not stored and is restricted in MP.

## Traffic prediction — partially supported (observed order only)

Live `cars_progress` gives who is ahead/behind **now**. `neighbours_after_rejoin` reports that order around a candidate rejoin slot. Time lost behind a slower car is **inferred**, not observed, unless we later log post-rejoin lap times vs a clear-air baseline.

Packet 15 would give lap-start position charts; it is not in the database and not confirmed from a real capture.

## Opponent strategy forecasting — requires additional data for ML; heuristics OK

Five AI races, three dry compounds (C3–C5), no wet. That is not an opponent-specific ML dataset. Prefer: current compound + age + laps remaining + SC state → “typical AI stint length on this track from the five races” with explicit n and variance. Classification stints are outcomes, not forecasts.

## SC/VSC strategy awareness — partially supported

Green/SC/VSC flag is in `session_condition` for all 20 races. SCAR events for 10. Opponent pit reaction is only on the five races (three of which have SCAR). Period **counts** from the session packet are now live, not historical. VSC is rare (one typed SCAR, two status=2 sessions).

## Summary ratings

| Feature | Rating |
|---|---|
| Pit rejoin prediction | Partially supported |
| Traffic prediction | Partially supported (order now; loss inferred) |
| Undercut | Partially supported |
| Overcut | Partially supported; opponent pit-loss missing |
| Opponent stint analysis | Ready to implement as a **descriptive** board / heuristic; not ML |
| SC/VSC strategy awareness | Partially supported |
