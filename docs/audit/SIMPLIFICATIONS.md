# Simplified implementations

## Implemented

| Change | Files | Risk |
| --- | --- | --- |
| Shared `env_bool()` | `telemetry/env_bool.py`; imports in `mysql_sink.py`, `pg_sink.py`, `userdb/config.py` | LOW — identical parsing logic |

## Proposed but not implemented

| Idea | Why deferred |
| --- | --- |
| Move `parsed_to_db_rows` out of `mysql_sink` for neutral naming | Touches import graph for PG path; needs dedicated regression slice |
| Merge duplicate PS1 launch scripts | Behavioural risk if wrong default flags |
| Remove `cryptography` from requirements | PyMySQL SSL may require it when `F1_MYSQL_ENABLED=1` |
| Split `pillow` to dev requirements | Would change default install surface for `tools/generate_track_paths.py` |