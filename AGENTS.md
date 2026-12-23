# Agent instructions

These rules apply to every change in this repository.

## Replay on every feature

Before a feature pull request is opened, decide whether replay can validate it.

- If it can: add or update a scenario and its assertions, run the fast suite and the relevant slow tier, and compare the report with the baseline. Update an expectations allowlist only when the difference is an accepted improvement, and say so in the pull request.
- If it cannot: say why in the pull request and name the alternative check (a unit test, a shadow report, a hardware note). Do not claim that replay proved live gameplay.

Fast suite:

```text
python models/phase8/opponent_foundation_v1/run_safe_regression.py
```

That command already collects `tests/test_*.py`, including `tests/test_replay_*.py`.

Slow tier, with no paid planner calls and no live database:

```text
python scripts/run_replay_tier.py
```

The procedure, fidelity modes, and the database export are in `docs/REPLAY.md`.

## Phase 5, Phase 8, and Phase 10

Phase 5 is the only BOX / STAY_OUT authority. Do not change its decision rules.

Phase 8 stays shadow-only. It is not a radio command and it does not order a pit stop.

Phase 10 stays non-operational. `operational_promoted` remains false. Do not promote Phase 8 or Phase 10.

## Branches, keys, and databases

Merging fully validated work into `feature/race-engineer-baseline`, the frontend baseline (`feature/race-engineer-ui-baseline`), and `main` is allowed under the owner's standing authorization (D06, 14 Nov 2026) when: all required automated tests and CI pass; dependencies and merge order are correct; the combined integration is verified before merging into `main`; a rollback point (tag or recorded SHA) is created before every merge; no force-push and no discarding existing work; and there are no known regressions or unverified changes. Changes reach `main` only through pull requests, never direct commits.

Do not force-push. Feature work targets `feature/race-engineer-baseline`.

Do not add real API keys. Do not call paid ElevenLabs or OpenAI endpoints. Tests set `F1_RADIO_PLANNER=rules` and mock those clients.

Do not connect tests or agents to `F1_PG_DATABASE=telemetry`. `require_isolated_db()` refuses that name. `telemetry_replay_test` is an accepted isolated name. The read-only exporter in `telemetry/replay/export_db.py` is the owner's local exception: it only runs `SELECT` inside `SET TRANSACTION READ ONLY`, and agents do not run it against the live database.

Replay must not send to port 20777 or to a non-loopback host unless that target is explicitly configured (`assert_safe_target`). Do not run a replay against an active game.

Do not overwrite historical recordings or database rows. `recordings/` and `replay_exports/` are gitignored. Do not commit secrets, logs, or generated reports.

`telemetry/replay/contract.py` is frozen. Recorders, assertions, the harness, and the CLI import it and do not edit it. Additive report fields only: optional `result` (`pass`/`fail`/`skip`), `coverage` (`real`/`partial`/`synthetic`/`none`), `coverage_gaps`, and report/scenario `data_synthetic` for processed sources labelled synthetic; older reports without these keys still load with defaults.
