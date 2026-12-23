# Isolated schema dump

The live database is named `telemetry`. These commands read a schema-only dump inside the container, then create a separate database named `telemetry_replay_test`. They do not write to `telemetry`.

`pg_dump --schema-only` includes tables, constraints, indexes, enums and types, sequences, and extensions (`CREATE EXTENSION`, including TimescaleDB). It does not recreate TimescaleDB hypertable chunks. After the sanitized file is loaded into `telemetry_replay_test` only, list the real hypertables from the live database and call `create_hypertable` there. Never run `create_hypertable` against `telemetry`.

```sql
SELECT hypertable_schema, hypertable_name
FROM timescaledb_information.hypertables;
```

```sql
SELECT create_hypertable('<table>', '<time_column>', if_not_exists => TRUE);
```

Use the table and time column from that list. Do not invent them.

## Dump, still inside the container

```text
docker exec <container> pg_dump -U <user> -d telemetry --schema-only --no-owner --no-privileges -f /tmp/telemetry_schema.sql
docker cp <container>:/tmp/telemetry_schema.sql telemetry_schema.sql
python scripts/replay_db/sanitize_schema.py telemetry_schema.sql -o telemetry_schema.sanitized.sql
```

## Isolated database in the same container

```text
docker exec <container> psql -U <user> -d postgres -c "CREATE DATABASE telemetry_replay_test"
docker cp telemetry_schema.sanitized.sql <container>:/tmp/telemetry_schema.sql
docker exec <container> psql -U <user> -d telemetry_replay_test -f /tmp/telemetry_schema.sql
```

## Throwaway container

Publish the port on `127.0.0.1` only. Take the image from the live container. Pass the password with the environment, not in the command text.

```text
docker inspect -f "{{.Config.Image}}" <container>
docker run -d --name telemetry-replay-test -p 127.0.0.1:5434:5432 -e POSTGRES_PASSWORD -e POSTGRES_DB=telemetry_replay_test <image>
```

`require_isolated_db()` accepts `F1_PG_DATABASE=telemetry_replay_test`. It refuses `telemetry`.

The Windows PowerShell form of these commands is in `docs/REPLAY.md`.
