# Driver DNA v1 methodology

Descriptive measurements of one human F1 26 driver on selected real races.
Not a classifier trained on multiple drivers. Not a population percentile.
Not a probability. Live strategy is unchanged.

- Schema: `driver_dna_v1`
- Methodology: `driver_dna_v1`
- Fuel correction: `30.0 ms/kg` (same a-priori constant as Phase 5)
- Green laps: timed, not in/out/pit, not SC, damage delta < 40, not a wear reset
- Pooling: equal-race median of session medians (one long race cannot dominate)
- Player car: the vehicle with stored `lap` rows (corpus vehicle_idx 21)
- Synthetic Barcelona UIDs are never eligible

## Score scales
- **aggressiveness:** 100 = every green lap is 100% full-throttle and at least 20% heavy braking. 0 = no full-throttle and no heavy braking. Circuit layout still affects the mix.
- **smoothness:** 100 = steering-rate RMS at 0.15 rad/s (very progressive). 0 = RMS at 0.70 rad/s. Coasting is reported raw and is not treated as smoothness.
- **consistency:** 100 = 0 ms MAD of fuel-and-age-detrended green-lap residuals. 0 = 1200 ms MAD. Pit, SC, out/in and damaged laps are excluded.
- **tyre_management:** Wear %/lap divided by driving intensity (full-throttle/heavy-brake mix). 100 = 1.0 wear-unit per intensity; 0 = 4.0. Slow laps are not rewarded.
- **racecraft:** Share of green laps with 0 < gap-ahead ≤ 1.2 s, plus net position change from first to last green lap. Gap 0 is treated as no car ahead, not a battle. Position change is not counted as an overtake.
- **adaptability:** Structured intensity change across dry compounds in the same race, plus optional SC restart response. Variation without a condition change is not adaptability.

## Archetypes
Assigned only when the leading evidence score is at least 52 and leads the runner-up by 8. Otherwise Mixed. Adaptive is never inferred from the other three being similar.

## Stability
Leave-one-race-out on the selected set. A dimension is flagged unstable if the presentation score moves by 12 or more when any one race is dropped.

Generated profile `dna_5adb75477e98` uses 7 races.
