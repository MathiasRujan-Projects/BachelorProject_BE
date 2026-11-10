# Data quality

## Synthetic observations

Every gap in the sim is `simulated_observed` with evidence category `simulated`. A distance-ranked 83.3 m/s gap is not created. `strategy_gap_*` is filled for these rows and stays null for `estimated_from_distance` or a stale row.

Fuel, tyre age, and position carry the same simulated label. Restricted-telemetry zeros are not involved: every synthetic car is marked public, and the values are model outputs.

The game pit-rejoin field is null. Packet 15 is not invented.

## Snapshots

62 snapshots, one per completed lap, provenance `synthetic`. A second JSONL append of the same lap is refused, including a different payload, so a flashback cannot overwrite a stored lap with this writer. The document has no pit plan and no noise draw. The game rejoin field is null.

## Real database

The calibration queries were `READ ONLY`. `strategy_snapshot` was not created. Migration 12 was not applied. `write_snapshot_if_table` returns `skipped_absent` when the table is missing and does not insert into any other table. The live Race Engineer does not call it.

## Counterfactual pairing

Both branches keep the opponents' pit laps and the same noise table. The player's pit lap is the only plan that changes. Traffic can still differ, because it depends on who is ahead after the player stops.
