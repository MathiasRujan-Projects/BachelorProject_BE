# Migration 13 review

File: `database/13_strategy_snapshot.sql`. Applied to database `telemetry` on `127.0.0.1:5433` in one transaction. Migration 12 was not applied. Later live races wrote only `provenance = live` rows. Historical sessions were not rewritten by the migration.

It does not reference migration 12 or the opponent tables. It only creates `strategy_snapshot` with a foreign key to `session`, which already exists. It can be applied on its own.

| Check | Result |
|---|---|
| Primary key | `(session_uid, completed_lap)` |
| Session UID | BIGINT, same as `session` |
| Conflict | `ON CONFLICT DO NOTHING` in the writer |
| Provenance | CHECK allows only `live` |
| Payload | JSONB, not null |
| Index | `(session_uid, created_at)` |
| Historical rows | No UPDATE or DELETE |
| Idempotent | `CREATE TABLE IF NOT EXISTS`, `CREATE INDEX IF NOT EXISTS` |

The writer refuses `provenance != live` before it opens a cursor. If the table is missing it returns `skipped_absent` and does not insert anywhere else. Other SQL errors propagate to the recorder, which counts a failure and does not stop the lap loop.

## Install, only after approval

From the backend directory, using the same database as `F1_PG_*` (default host `127.0.0.1`, port `5433`, database `telemetry`):

```
psql "host=127.0.0.1 port=5433 dbname=telemetry user=postgres" -v ON_ERROR_STOP=1 -f "..\database\13_strategy_snapshot.sql"
```

That command is the one that was approved and applied. Do not run it again, and do not apply migration 12. Do not load synthetic sessions into this table.
