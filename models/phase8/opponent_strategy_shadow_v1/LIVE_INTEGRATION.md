# Live integration

`ShadowStrategyWorker` is a daemon queue of 8 jobs, separate from `SnapshotRecorder`. The live CLI attaches it after the snapshot recorder. `process_completed_lap` calls `decide` first, submits the snapshot, then copies the telemetry into the shadow queue. The decision dict is not passed through and is not modified.

A full queue logs a drop and returns `dropped`. An evaluation error is logged and counted. Neither path raises into the lap loop or the radio.

Results append to `logs/live_validation/session_<uid>/shadow_strategy.jsonl`. That directory is gitignored. Each line has the session UID, completed lap, decision action that was already chosen, the rejoin object, the strategy object, and any error.

The live forecast view does not invent a fresh-tyre pace. When that pace is absent the strategy result is `insufficient_evidence` and the rejoin result is still written. A five-lap race is `not_eligible` before that check.
