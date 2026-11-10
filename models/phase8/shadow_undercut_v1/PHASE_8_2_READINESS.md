# Phase 8.2 readiness

Not started.

## Ready to build on

- A reproducible 22-car harness and a causal snapshot schema.
- An early-pit comparison that states its horizon and does not call itself an undercut.
- `database/13_strategy_snapshot.sql`, reviewed and not applied. Install only after a live hook is reviewed: run migration 11 if opponent tables are required, leave migration 12 unapplied, then apply 13. `write_snapshot_if_table` no-ops when the table is missing, refuses `provenance != live`, and does not catch other database errors.
- JSONL replay for synthetic sessions. The first write for a `(session, lap)` wins, so a flashback must not reuse this writer until a rewind rule exists.

## Not ready

- Live BOX or radio changes.
- Treating 16 box calls as a strategy to deploy.
- A two-lap undercut of the car ahead. Pit loss is about 21 s and the horizon is two laps, so feasibility stayed at zero.
- A Singapore pit-loss measurement. The 20.855 s figure is the Phase 6 pool from other circuits. This study cannot estimate it, because the matched comparison cancels it.
- Decision-time gaps from the five historical opponent races. They were not stored.

## Real races still required

A logged live snapshot per completed lap, including measured gaps and the actual pit loss at the circuit, before any shadow call is compared with a real out-lap. Safety-car and wet races need their own sample. The synthetic grid stays out of player ML training.
