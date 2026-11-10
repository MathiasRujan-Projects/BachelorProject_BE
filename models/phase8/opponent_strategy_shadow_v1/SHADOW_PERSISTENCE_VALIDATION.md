# Shadow persistence

Path: `logs/live_validation/session_<uid>/shadow_strategy.jsonl`. Gitignored.

Each successful line has `schema` fields inside `rejoin` and `strategy`, the session UID, the completed lap, the Phase 5 action already chosen, and `source_snapshot = decision_time_telemetry`.

A second evaluation of the same session and lap is `duplicate` and does not append another line. A full queue of 8 is `dropped` and logged. `close()` stops the worker and logs any items still queued. Those items are not called durable.

The live CLI keeps one worker for the process. A new session reuses it. The file name contains the session UID, so a restart does not mix rows.

`strategy_snapshot` in PostgreSQL is not updated by this writer. No migration is applied.
