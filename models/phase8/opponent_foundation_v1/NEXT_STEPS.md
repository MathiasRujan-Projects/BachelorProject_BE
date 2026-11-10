# Next steps — recommended Phase 8.1

Do **not** start a new BOX optimizer. **Defer `database/12_opponent_foundation.sql`.** Phase 8.1 stores a decision-time snapshot, not line-crossing gap columns, and Packet 15 has not been seen from the game. The SQL is corrected (trigger via `EXECUTE`) but not applied. Current inserts would survive an apply because they name their columns and the new columns are nullable; they still would not fill those columns.

The contract is `PHASE_8_1_SPEC.md`. Summary:

## Smallest useful opponent-aware feature

**Shadow undercut check vs the car currently ahead**, logged on a decision-time snapshot.

On each completed player lap (same trigger as today’s engineer, not UDP ticks):

1. Write one immutable snapshot from `snapshot_from_telemetry` at that moment.
2. Consider the car in position − 1 only when `gap_usable` is true (`observed_udp`, not stale). `estimated_from_distance` withholds the check.
3. Inputs: existing pit-loss, the lap’s Phase 5 forecast, opponent last lap, compound, tyre age, and a green-flag SC state.
4. Log a signed two-lap delta and a shadow label. Never a BOX/STAY_OUT override and never a radio call.
5. Score only races recorded after snapshots exist. The five historical opponent races have no decision-time gaps. Game `pit_rejoin_position` is a comparison column, not the target. The actual pit lap is not the correct-action label.

Why this and not a full traffic model: future gaps are not stored; Packet 15 is unconfirmed; opponent pit-loss seconds do not exist. One car, two laps, measured gaps only.

## After 8.1, only if the shadow is honest

1. Persist **observed_udp** gaps inside the decision-time snapshot. Do not store `estimated_from_distance` as a measured gap.
2. Confirm Packet 15 on a real capture before creating `opponent_lap_position`. Migration 12 stays deferred until then.
3. Shadow-log `track_position.estimate_rejoin` vs actual out-lap position vs game rejoin (SC vs green separately).
4. Descriptive opponent stint board (compound, age, last lap, pit) — API later; frontend not required for 8.1.

## Still out of scope

- Opponent-specific ML
- Wet / VSC models (sample size)
- Changing Decision Engine weights
- Backfilling the 15 pre-opponent races
- High-frequency opponent `driver_input` tables
