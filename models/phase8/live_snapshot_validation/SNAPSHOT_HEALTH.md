# Snapshot health

`SnapshotRecorder.health()` reports:

| Counter | Meaning |
|---|---|
| created | Snapshot object built |
| queued | Accepted by the queue |
| persisted | Inserted |
| skipped | Table missing, or the lap was already stored |
| failed | Queue full, connection error, or any other write error |

`durable` is true only when the recorder is enabled, the table has been seen, and `failed` is 0.

`strategy_snapshot` exists. A real insert sets `table_present`. `durable` is true for that process only while `failed` stays 0. Session `8855599828151813276` has four inserted laps.

On a normal shutdown the recorder drains the queue for up to five seconds. That wait is not on the racing loop. A killed process can still drop snapshots that were only queued.

A flashback does not delete or replace the first snapshot for that lap. The reprocessed lap is `conflict` and counted as skipped.
