# Live snapshot implementation

Capture runs at the end of `LiveOrchestrator.process_completed_lap`, after `decide()` and the diagnostic write, and before the result is returned. The decision dict is not modified. Radio is still built later in `tick()` from that same result.

The snapshot uses the live UDP poll held in `last_telemetry` and the official time of completed lap L. It does not read opponent laps after L from the database. A field named `future_plan` on the poll is not copied. The player's pace on the snapshot is `current.lap_time_ms` for lap L, not whatever the car has started on lap L+1.

`SnapshotRecorder` is disabled in library use, so existing tests do not open Postgres. The live CLI enables it and passes the normal `connect`. A daemon thread drains a queue of 32 snapshots. A full queue increments `failed` and logs an error. A missing table increments `skipped`, sets `table_present` false, and logs once that recording is not durable. Other database errors increment `failed` and are logged. None of these paths change the lap decision.

The first insert for `(session_uid, completed_lap)` wins. A flashback that re-completes the lap does not replace that row.

Shadow pit timing is stored on the snapshot under `shadow_pit_timing`. It reads a copy of the causal fields. The Phase 5 brief does not carry a fresh-tyre lap time, so the shadow call is `insufficient_evidence` rather than a fabricated pace. It does not change BOX/STAY_OUT and it does not call radio.

Migration 13 is applied. A normal shutdown drains the queue for up to five seconds, off the racing loop. The racing loop logs `queued`; the writer logs `inserted` only after PostgreSQL accepts the row. A killed process can still drop items that have not been inserted. Session `8855599828151813276` confirmed four inserted laps. The session UID stored in the BIGINT column is the signed form of the UDP value.
