# UDP replay and race-engineer tests

Replay checks the race engineer against a recording or a processed session. It does not prove that a live F1 26 session would have played the same radio. A reconstructed or processed file is labelled as such. Phase 5 remains the only BOX / STAY_OUT authority. Phase 8 stays shadow-only. Phase 10 stays non-operational (`operational_promoted` false).

The file format, scenario documents, and safety checks live in `telemetry/replay/contract.py`. That module is frozen.

## Fidelity

| Mode | What is played | What it exercises | What it bypasses |
| --- | --- | --- | --- |
| `raw_udp` | Datagram bytes as received | The socket path and the production parser, then the engineer | Nothing on that path |
| `reconstructed_udp` | Synthetic datagrams built from stored rows. JSON `synthetic` is true | The same socket path and the production parser | The claim that the bytes were captured from the game |
| `processed` | Lap and telemetry dicts | A lap source and the engineer | `socket` and `parser` (`PROCESSED_BYPASS`) |

`raw_udp` is the only mode that is bytes from the game. `reconstructed_udp` must be labelled synthetic. `processed` never opens a socket and never calls the parser. None of the three modes is a live session.

## What historical data can be replayed

There is no historical raw UDP in this repository. The database holds decoded player rows (and opponent rows where those tables exist), not the original datagrams. A database export is `processed` fidelity. It cannot exercise the socket or the parser, and it cannot show bytes the game sent.

The Timescale SQL files are not in the repo. `database/` contains `schema_f1_telemetry_mysql.sql` only. An isolated test database cannot be built from the repo alone. The owner dumps the live schema from Docker, as below, and restores it into `telemetry_replay_test`.

Forecast samples are not stored. An old race cannot be replayed for its weather forecast.

## Recording a new F1 26 race

`recordings/` is gitignored. The stamp is UTC. The directory is created as `unknown` and renamed to the first non-zero session uid. A uid of 0 is the game's unset value: it is ignored, it is not stored in `session_uids`, and it does not name the directory. On Windows a directory that holds an open capture file cannot be renamed, so the rename is retried when recording stops and the file has been closed.

```text
recordings/<YYYYMMDD_HHMMSS>_<session_uid|unknown>/capture.f1udp
recordings/<YYYYMMDD_HHMMSS>_<session_uid|unknown>/meta.json
```

`F1_UDP_RECORD` accepts `1`, `true`, `yes` or `on`. Any other value leaves recording off.

```text
F1_RECORDINGS_DIR
F1_UDP_RECORD_QUEUE_MAX
F1_UDP_RECORD_MAX_FILE_BYTES
F1_UDP_RECORD_MAX_RECORDING_BYTES
F1_UDP_RECORD_MAX_DURATION_S
F1_UDP_RECORD_FLUSH_S
```

`F1_RECORDINGS_DIR` replaces the `recordings` root. The queue default is 8192. Each byte cap defaults to 8 GiB and `0` means unlimited. Duration is unlimited unless set. The flush interval defaults to 1 second.

`capture.f1udp` starts with `F1UDP` and a JSON metadata line, then one record per datagram from `recvfrom`. The packet id is the uint8 at byte 6.

Start a capture with the environment variable, or with:

```text
POST /api/recording/start
POST /api/recording/stop
GET  /api/recording/status
```

Do not point the recorder at an old file and overwrite it.

## Commands

The CLI loads `telemetry.replay.harness` lazily and calls `run_scenario`, `run_all`, and `compare`. Until that module and `python -m telemetry.replay` exist, the slow tier skips `test-all` and says so.

```text
python -m telemetry.replay list
python -m telemetry.replay run --recording <capture.f1udp>
python -m telemetry.replay test --scenario <scenario.json>
python -m telemetry.replay test-all --dir <scenarios> --out <dir>
python -m telemetry.replay compare <baseline-report.json> <new-report.json>
python -m telemetry.replay reconstruct --input <export-dir-or-jsonl> --out <file.f1udp>
python replay.py reconstruct --input <export-dir-or-jsonl> --out <file.f1udp>
```

`reconstruct --input` is an export directory, or `processed.jsonl` / `reconstruct_frames.jsonl` with `schema.json` beside it. Optional `--session-uid` and `--track` fill a row that omits them. `--out` is one `.f1udp` file, not a directory.

Reconstruct maps only `session`, `race_state` and `session_event`. `session_condition` is not mapped, so weather and safety-car fields that live only on that table are not in the synthetic datagrams. Rows from every other table are skipped. The capture is `reconstructed_udp` and `synthetic` is true.

`test-all` runs every `*.json` file directly inside the scenario directory. A tag filter keeps a scenario when any of its tags is requested. An empty tag list runs nothing. Recommended tags are `red_flag`, `pit`, `battle`, and `multi_circuit`.

`reconstruct` reads the processed export described below. It must take column names from `schema.json` and fail if a column it needs is missing. `require_columns` in `telemetry/replay/export_db.py` is that check:

```python
from telemetry.replay.export_db import require_columns
require_columns(schema, "race_state", ["session_uid", "session_time", "frame_id"])
```

## Speed, pace, and safety

A scenario's `pace` is `session_time` (follow `m_sessionTime`), `as_received` (follow capture receive gaps), or `flat` (ignore the original gaps). `speed` is a multiplier for the first two and packets per second for `flat`. It is a finite number greater than zero.

`ReplayClock` (`telemetry/replay/clock.py`) follows game session time. One session second is one clock second at 1x and at 10x, so the in-lap pulse and the radio planner's pause land on the same session timestamps. `wall_delay(session_dt, speed=10)` is the real wait: 20 session seconds take 2 wall seconds at 10x. `run_loop(clock=..., sleep=...)` and `orchestrate(..., clock=...)` default to `time.monotonic` and `time.sleep`.

`LAP_RECORD_WAIT_POLLS` counts polls, not seconds. Keep `poll_interval` in session seconds. Do not shrink it to imitate 10x.

These still read the wall clock, because the replay clock is not passed into them:

- the arbiter
- the lease
- audio_bus
- talkback service PTT polling

10x is not valid for audio or latency checks. Run those at 1x. `radio_delivery.stable_event_id(now=)` and `message_age_s(now=)` already accept a time. A harness that cares about those stamps passes the replay clock. If it does not, they use wall time.

Port 20777 is refused unless the send is explicitly configured with `--allow-live-port`. A non-loopback host is refused unless `allow_remote` is set (`assert_safe_target`). Do not run a replay against an active game, even with those overrides.

## Scenarios, assertions, and the expectations allowlist

A scenario is one JSON object: `id`, `description`, `fidelity` (or `mode`), `synthetic`, `source_path`, `session_uid`, `track`, `pace`, `speed`, `expected`, `assertions`, and `tags`. `synthetic` is true for synthetic data: always for `reconstructed_udp`, and for a processed scenario whose `expected.data_origin` is `synthetic` (the Phase 6 Catalunya races S2, S3 and S4). `source_path` is not opened by the loader.

Every report has `result` (`pass`, `fail` or `skip`), `coverage` and `coverage_gaps`. A scenario with `expected.skip_reason` reports `skip`, never `pass`, and a skip is not a failure (exit code 0). `test-all` ends with `scenarios: N pass=a fail=b skip=c failed=false`. `coverage` is `real` (REAL_PROCESSED rows or a raw UDP capture), `partial` (real data with documented gaps, such as the derived S1 fixture), `synthetic` (generated or reconstructed data), or `none` for a skip. `coverage_gaps` says what is missing; a processed run always lists that the socket, parser, listener and database writer were not run. `expected.coverage` may lower the class but never raise it, and `expected.coverage_gaps` adds scenario-specific gaps. Capture metadata keeps the stricter rule: `synthetic` is true only for `reconstructed_udp` captures.

An assertion is `{ "name", "params" }`. Plugins register with `register_assertion`. The function is `fn(report, scenario, **params) -> AssertionResult`. Registering a second function under the same name is an error.

The expectations allowlist is a list of exact dotted paths. `classify_change` marks a path on that list as `expected_improvement`. Any other change that is worse is a `regression`. Anything left is an `unexpected_difference`. Matching is exact: `latency_ms` does not allow `latency_ms.p95`. There are no globs. Add a path only when the new value is an accepted improvement.

## Comparing with a baseline

`harness.compare(baseline_report, new_report, expectations)` omits equal fields. Each remaining difference is classified as above. The return value is the dict from `compare_result`: `changes`, `expected_improvement`, `unexpected_difference`, and `regression`. Investigate a regression before changing the allowlist. A processed or reconstructed run is not evidence about live gameplay.

## Database export

`python -m telemetry.replay.export_db` is read-only. The owner runs it locally. Agents do not point it at the live database. It discovers tables and columns from `information_schema.columns`, `pg_catalog`, and `pg_enum`. It does not carry a hardcoded column list.

A table is exported when it has `session_uid` or `session_id`, or one foreign key to a table that has that key. The default schema is `public`. `--schemas public,flashback_backup` opts in to other schemas. Every meta row, `schema.json` entry and JSONL object carries `schema`, `name` and `qualified` (`public.race_state`). One schema never shares a file with another.

`--profile replay-min` (or `--exclude-high-rate`) keeps the tables the completed-lap path reads: `session`, `session_participant`, `lap`, `lap_feature`, `race_state`, `session_event`, `session_condition`, `strategy_state`, `tyre_set`, `tyre_state`, and the `opponent_*` tables. It skips `car_motion`, `driver_input` and `car_damage`. `tyre_state` stays because `lap_builder` reads compound and tyre age from it. `strategy_state` stays because that same query reads fuel. `--profile full` is the default.

Large tables are read with a server-side cursor (`fetchmany`, default batch 1000). `--max-rows` caps each table. `--single-file` also writes the old `processed.jsonl`. The default is one gzip file per table. The export is written in a sibling directory named `<out>.partial-<pid>` and renamed onto `<out>` only after it succeeds. A failure deletes that sibling, so the same `--out` can be retried. An existing export is left unchanged unless `--overwrite` is passed.

```text
python -m telemetry.replay.export_db schema
python -m telemetry.replay.export_db --list-sessions
python -m telemetry.replay.export_db --session-uid <uid> --out replay_exports/session_<uid> --profile replay-min
python -m telemetry.replay.export_db --session-uid <uid> --out replay_exports/session_<uid> --schemas public,flashback_backup
```

Re-export one session after this change, from the backend directory. This is the command to run for Austria:

```powershell
$env:F1_PG_HOST = "127.0.0.1"
$env:F1_PG_PORT = "5433"
$env:F1_PG_USER = "postgres"
$env:F1_PG_PASSWORD = "<typed in this shell only>"
$env:F1_PG_DATABASE = "telemetry"
python -m telemetry.replay.export_db --session-uid 2700679692537707 --out replay_exports\austria_2700679692537707 --profile replay-min
```

`--list-sessions` prints `laps` from `public.lap` and row counts for `public.race_state`, `public.session_event`, `public.car_motion` and `public.opponent_lap`. It does not print a `frames` total. The previous `frames` column was `COUNT(*)` of the `race_state` whose schema name sorted first. `flashback_backup` sorts before `public`, and that backup copy is empty for every session except Madrid (`-401192628050706849`, 730 rows). `public.race_state` is the live table. This repository does not create `flashback_backup`; nothing in git writes it. `public.race_state` has been written by `telemetry/pg_sink.py` since commit `7216144` (2026-08-19). Session rows have `first_seen_at` and `last_seen_at`.

The connection is `F1_PG_HOST`, `F1_PG_PORT`, `F1_PG_USER`, `F1_PG_PASSWORD`, and `F1_PG_DATABASE`, or a DSN in `F1_PG_DSN` or `--dsn`. Put the password in the environment only. It is not written to `meta.json`, `schema.json`, or any other output. A DSN is stored only in redacted form (`password=***`).

`schema` prints the introspection and, with `--out`, writes `schema.json` and `schema_mismatch.json`. The mismatch report compares the live columns with the INSERT and SELECT text in:

- `telemetry/pg_sink.py`
- `telemetry/opponent_telemetry.py`
- `telemetry/lap_builder.py`
- `telemetry/feature_builder.py`
- `telemetry/strategy_snapshot.py`
- `telemetry/live_race_engineer.py` (the `DbLapSource` queries)

`schema_mismatch.json` classifies every name it looks at:

| Class | Meaning |
| --- | --- |
| `real_missing` | The code reads or writes this column on a resolved table, and no selected table has it. `file` and `line` are included. |
| `derived_alias` | An `AS` name or a CTE name, not a stored column. |
| `wrong_attribution_resolved` | The name was next to the wrong table. `resolved_table` is the table that has the column. |
| `keyword` | A SQL function, or a `FROM`/`JOIN` alias such as `l` or `r`. |
| `unused_table` | A session-scoped table the scanned writers never mention. |
| `bookkeeping` | `id`, `created_at`, `updated_at`, `last_updated_at` or `last_seen_at` on a table the code does use. |
| `genuinely_unused_column` | A column on a used table that the scanned SQL never names. |

`summary` is one line of those counts. Catalog schemas such as `information_schema` are not tables.

`--list-sessions` prints the database totals. It does not treat a published corpus count as a pass or a fail. One run of the previous exporter reported 30 sessions, 20 circuits and 1216 laps, with a misleading frames total of 730.

An export directory contains:

| File | Role |
| --- | --- |
| `schema.json` | Discovered columns, types, enums, and `qualified` names |
| `schema_mismatch.json` | Classified comparison with the writers |
| `meta.json` | `fidelity` `processed`, `synthetic` false, one entry per qualified table |
| `tables/<schema>.<table>.jsonl.gz` | That table's rows |
| `processed.jsonl` | Only with `--single-file` |
| `reconstruct_frames.jsonl` | Only with `--reconstruct`, and only `race_state` and `session_event` |

`python -m telemetry.replay reconstruct --input` reads `processed.jsonl` when it is present, otherwise the gzip files for `session`, `race_state` and `session_event`. It does not load `car_motion`.

`replay_exports/` is gitignored. Copy a small fixture out of that folder if it should be committed. Do not write an export under `recordings/`.

### schema.json

```json
{
  "replay_format_version": 1,
  "kind": "database_schema",
  "connection": {"database": "telemetry", "dsn_redacted": "postgresql://owner:***@127.0.0.1/telemetry"},
  "tables": [
    {
      "schema": "public",
      "name": "race_state",
      "session_key": "session_uid",
      "session_via": null,
      "columns": [
        {
          "name": "session_uid",
          "data_type": "bigint",
          "udt_name": "int8",
          "nullable": false,
          "position": 1,
          "enum_labels": null
        }
      ]
    }
  ],
  "enums": [{"schema": "public", "name": "weather_kind", "labels": ["dry", "wet"]}]
}
```

A downstream tool maps from this document. If it needs a column that is absent, it fails. It does not guess a column that the file does not list.

### tables/<schema>.<table>.jsonl.gz

One JSON object per line, gzip-compressed:

```json
{"qualified": "public.race_state", "schema": "public", "table": "race_state", "row": {"frame_id": 10, "session_time": 1.5, "session_uid": 7}}
```

Numbers stay numbers. `datetime` values are ISO-8601 text. This file is `processed` fidelity. It is not raw UDP. `--single-file` writes the same objects to `processed.jsonl` as well.

### reconstruct_frames.jsonl

Rows that have both `session_time` and `frame_id`, grouped and sorted by those two keys. Tables without both columns stay in `processed.jsonl` only.

```json
{"session_time": 1.5, "frame_id": 10, "rows": {"race_state": [{"frame_id": 10, "session_time": 1.5, "session_uid": 7}]}}
```

`session_time` is a JSON number. `frame_id` is a JSON integer. Each table value is a list of row objects, even when the list has one row.

### meta.json

`kind` is `processed_scenario_source`. `fidelity` is `processed`. `synthetic` is false. `tables` lists each exported table with `present`, `row_count`, `truncated`, `columns_present`, and `columns_missing` (columns the writers name and this database lacks). `connection` is the redacted summary. `notes` say that the file is not raw UDP and does not prove live gameplay.

## Windows, PowerShell, and Docker Desktop

The live Postgres container is reached from the host. Beekeeper Studio can see it. The database name is `telemetry`. Find the container, then dump the schema inside it so the password does not appear in a host command line.

```powershell
docker ps
```

Replace `<container>` with the name from that list, and `<user>` with the Postgres user (often `postgres`).

```powershell
New-Item -ItemType Directory -Force -Path replay_exports | Out-Null
docker exec <container> pg_dump -U <user> -d telemetry --schema-only --no-owner --no-privileges -f /tmp/telemetry_schema.sql
docker cp <container>:/tmp/telemetry_schema.sql .\replay_exports\telemetry_schema.sql
python scripts/replay_db/sanitize_schema.py .\replay_exports\telemetry_schema.sql -o .\replay_exports\telemetry_schema.sanitized.sql
```

The dump includes tables, constraints, indexes, enums and types, sequences, and extensions such as `CREATE EXTENSION timescaledb`. TimescaleDB hypertable metadata is not recreated by a plain schema dump. On the live database, read-only:

```sql
SELECT hypertable_schema, hypertable_name
FROM timescaledb_information.hypertables;
```

After the sanitized file is loaded into `telemetry_replay_test` only, call `create_hypertable` for each name that query returned. Never run it against `telemetry`.

```sql
SELECT create_hypertable('<table>', '<time_column>', if_not_exists => TRUE);
```

Create the isolated database in the same container. These commands do not connect to `telemetry` except for the schema-only dump above.

```powershell
docker exec <container> psql -U <user> -d postgres -c "CREATE DATABASE telemetry_replay_test"
docker cp .\replay_exports\telemetry_schema.sanitized.sql <container>:/tmp/telemetry_schema.sql
docker exec <container> psql -U <user> -d telemetry_replay_test -f /tmp/telemetry_schema.sql
```

A throwaway container is an alternative. Publish the port on `127.0.0.1` only, never `0.0.0.0`. Use the live container's image. The password comes from `$env:POSTGRES_PASSWORD` and is not written into the command.

```powershell
$image = docker inspect -f "{{.Config.Image}}" <container>
docker run -d --name telemetry-replay-test -p 127.0.0.1:5434:5432 -e POSTGRES_PASSWORD -e POSTGRES_DB=telemetry_replay_test $image
```

Run the exporter from this repo. Set the password in the shell only.

```powershell
$env:F1_PG_HOST = "127.0.0.1"
$env:F1_PG_PORT = "5433"
$env:F1_PG_USER = "postgres"
$env:F1_PG_PASSWORD = "<typed in this shell only>"
$env:F1_PG_DATABASE = "telemetry"
python -m telemetry.replay.export_db --list-sessions
python -m telemetry.replay.export_db schema --out replay_exports\schema
python -m telemetry.replay.export_db --session-uid 2700679692537707 --out replay_exports\austria_2700679692537707 --profile replay-min
```

### Export several sessions

Put the password in this shell only. `--session-uid=$uid` keeps a negative uid, such as Madrid, from being read as another flag. `--profile replay-min` skips `car_motion`, `driver_input` and `car_damage`.

```powershell
$env:F1_PG_HOST = "127.0.0.1"
$env:F1_PG_PORT = "5433"
$env:F1_PG_USER = "postgres"
$env:F1_PG_PASSWORD = "<typed in this shell only>"
$env:F1_PG_DATABASE = "telemetry"

$uids = @(
    2700679692537707
    -401192628050706849
)
New-Item -ItemType Directory -Force -Path replay_exports | Out-Null
$uids | ForEach-Object { "$_" } | Set-Content -Encoding utf8 replay_exports\sessions.txt

python -m telemetry.replay.export_db schema --out replay_exports\schema

foreach ($uid in $uids) {
    python -m telemetry.replay.export_db --session-uid=$uid --out "replay_exports\session_$uid" --profile replay-min
}

$pack = @(
    "replay_exports\sessions.txt",
    "replay_exports\schema"
)
foreach ($uid in $uids) {
    $pack += "replay_exports\session_$uid"
}
Compress-Archive -Path $pack -DestinationPath replay_exports\sessions.zip -Force

Remove-Item Env:F1_PG_PASSWORD
```

`sessions.zip` contains the export folders, `sessions.txt`, and the schema folder. It does not contain `replay_exports\telemetry_schema.sql`. Leave that unsanitized dump out of the archive.

For the isolated database, change only the database name and, if you used the throwaway container, the port:

```powershell
$env:F1_PG_PORT = "5434"
$env:F1_PG_DATABASE = "telemetry_replay_test"
```

`require_isolated_db()` accepts `telemetry_replay_test`. It refuses `telemetry`. The exporter itself is the read-only exception for the owner's machine. The slow tier and CI do not use that exception.

### What can be shared or committed

Safe after a look through the file: `telemetry_schema.sanitized.sql`, `schema.json`, `schema_mismatch.json`, and a small exported session folder the owner copies out of `replay_exports/`.

Not safe: anything with a password or a raw DSN, an unsanitized dump the sanitizer rejected, `.env`, and a Beekeeper connection export. `replay_exports/` is gitignored so a local export is not committed by accident.

## Real-data replay (REAL_PROCESSED)

The owner's export (`export_db --profile replay-min`, seven races, November 2026) is decoded Postgres rows. Every session folder says `fidelity=processed` and `synthetic=false`. There is no raw UDP in it.

`tests/replay/real_processed.py` is test wiring. It turns the lap-level rows into `LapSnapshot` objects with the same production functions the database path uses (`feature_validator.row_from_sql`, `LapSnapshot.from_view`, `race_state.mark_standing_starts`). Each lap gets one poll that carries that lap's real race-control events (`RDFL`, `LGOT`, `SCAR`, `CHQF`) and the real `safety_car_status` at the end of the lap. The harness's `_play_jsonl` then drives the real orchestrator: Phase 5 simulate and forecast, the pit window, the safety-car and red-flag deciders, and the rules radio planner. The loader is swapped for that one run with `mock.patch`. Production code is not changed.

The fixtures in `tests/replay/real/` are trimmed slices labelled `REAL_PROCESSED`. Each one has its session uid, track, track id, lap range and source. Values are copied unchanged. A lap that is not in the database stays missing. High-rate tables (`race_state`, `tyre_state`, `strategy_state`) are not copied. The full export stays out of git.

```text
python -m tests.replay.real_processed build --export replay_exports/session_<uid> --track Austria --laps 1-36 --out tests/replay/real/<name>.json
python -m tests.replay.real_processed run --out reports/real
python -m tests.replay.real_processed run --tags red_flag --out reports/real
```

Use a new `--out` folder for every run. The harness keeps `<out>/<scenario>/_sandbox` between runs, so a second run into the same folder counts the first run's radio again.

Limits of this path:

- One poll per lap. The live engineer polls about once a second. The safety-car status is debounced over two readings, so a safety car shorter than two lap ends is not seen here. The event packets (`RDFL`, `LGOT`, `SCAR`) are exact.
- A window that starts after lap 1 seeds the progress store at the lap before it. The Phase 5 prior then sees only the laps in the window, so a window can decide differently from the full race (Madrid lap 42 is BOX in the full race and STAY_OUT in the 36-46 window).
- A lap decided inside a safety-car or red-flag decider's catch-up `tick()` is not in `laps_processed`. The harness only records what its own `tick()` returns (Madrid lap 42 and Monza lap 46 in the full races).
- Engineer outputs in `tests/replay/real_scenarios/*.json` (`box_laps`, `decided_laps`, `critical_codes`) are the observed baseline at 48faca7. They are not ground truth. The real driver's in-laps are in each description for comparison.

## What each fidelity proves

| Component | `raw_udp` capture | `reconstructed_udp` from export rows | `processed` / `REAL_PROCESSED` |
| --- | --- | --- | --- |
| UDP socket and `recvfrom` | Yes, game bytes | Yes, synthetic bytes | No |
| Packet parser (`telemetry/parser.py`) | Yes, every family the game sent | Only session (1), lap data (2) and RDFL/SCAR events (3), player car only | No |
| Listener, `TelemetryState`, session lifecycle | Yes | Yes | No (lifecycle row says no UDP session) |
| Postgres writer (`pg_sink`), lap builder, feature builder | Only with an isolated database | Only with an isolated database | No. The lap features are the ones the live writer stored |
| Completed-lap engineer path (`LiveOrchestrator`, Phase 5, decision engine, pit window) | Needs an isolated database for `race_state` rows | Same | Yes, through `MemoryLapSource` |
| Track status watcher, SC/VSC/red-flag deciders | Yes | RDFL and SCAR only. `LGOT` is not rebuilt, so a red flag never restarts | Yes, lap-granular |
| Strategy arbiter, lease, audio bus, PTT polling | Wall clock | Wall clock | Wall clock. Not paced by the replay clock |
| Radio planner | Rules | Rules | Rules (`F1_RADIO_PLANNER=rules`) |
| ElevenLabs / system TTS / audio playback | Mocked or off | Off | Off. Recorded clip library is not loaded on CI |
| Frontend WebSocket | No | No | No |

Processed-only coverage means the engineer's decisions are checked on real laps, real pit stops, real safety cars and real red flags. It does not show that the game's bytes are parsed correctly for F1 26, that the listener keeps up with a full packet rate, that the database writer builds the same lap rows live, or that the frontend shows the result. Those need a `raw_udp` capture recorded with `F1_UDP_RECORD=1` and a replay into an isolated database.

The 11 `real_missing` columns in `schema_mismatch.json` (`strategy_state.fuel_start`, `fuel_end`, `dep_first`, `dep_last`, `dep_decreased`, `k_first`, `k_last`, `k_decreased`, `h_first`, `h_last`, `h_decreased`) are a checker false positive. They are output aliases of the `LEFT JOIN LATERAL (...) st` subquery in `feature_builder.FEATURES_SQL`. That subquery is also named `st`, the same alias the inner query gives `strategy_state`, so the checker credits them to that table. They are computed from `strategy_state.fuel_in_tank`, `ers_deployed_this_lap`, `ers_harvested_mguk` and `ers_harvested_mguh`, which are in the export. The stored results are in `lap_feature` (`fuel_consumed_kg`, `fuel_at_end_kg`, `ers_deployed_total_j`, `ers_harvested_total_j`). Replay fidelity is not affected.

## Slow tier and CI

```text
python scripts/run_replay_tier.py
python scripts/run_replay_tier.py --harness-out reports/replay
```

The script sets `F1_RADIO_PLANNER=rules` and `F1_REPLAY_SLOW=1`, calls `require_isolated_db()`, and runs `tests/test_replay_*.py` plus `tests/replay/**/test_*.py`. It prints `Ran`, `passed`, `failed`, `errors`, and `skipped`, and exits non-zero on a failure. `--harness-out` runs `python -m telemetry.replay test-all --out <dir>` when `telemetry.replay.harness` and the CLI exist, and skips with a message when they do not.

`models/phase8/opponent_foundation_v1/run_safe_regression.py` is unchanged. It already collects `tests/test_*.py`, so the fast replay tests run there too. A test that is only meaningful in the slow tier should skip unless `F1_REPLAY_SLOW=1`.

`.github/workflows/replay.yml` runs the safe regression on push and pull request to `feature/race-engineer-baseline`. It installs from `requirements.txt`, sets `F1_PG_ENABLED=0` and `F1_RADIO_PLANNER=rules`, and does not start a database or read a secret. The repository owner must enable GitHub Actions before that workflow runs.

## Feature PR workflow

Every feature pull request follows this checklist.

1. Implement the feature without changing Phase 5 decision rules, without promoting Phase 8 or Phase 10, and without editing `telemetry/replay/contract.py`.
2. Add or update unit tests. The fast suite is `python models/phase8/opponent_foundation_v1/run_safe_regression.py`.
3. Decide whether replay can validate the feature. Select scenarios by tag (`red_flag`, `pit`, `battle`, `multi_circuit`, or a new tag).
4. Run those scenarios (`python -m telemetry.replay test-all --out <dir>` once the harness exists, and `python scripts/run_replay_tier.py` for the slow tier).
5. Compare the new report with the baseline.
6. Investigate every regression and unexpected difference.
7. Update the expectations allowlist only for a difference that is an accepted improvement, and name that path in the pull request.
8. State in the pull request whether the feature is replay-validatable. If it is not, say why and what alternative validation was used (unit test, shadow report, or a hardware note). Do not claim that replay proved live gameplay.
