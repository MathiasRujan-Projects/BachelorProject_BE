# Baseline vs final validation

**Environment:** Ubuntu, Python 3.12.3 (CI uses 3.11; suite passed locally)  
**Env:** `F1_RADIO_PLANNER=rules`, `F1_PG_ENABLED=0`

## Safe regression

Command: `python models/phase8/opponent_foundation_v1/run_safe_regression.py`

| | Baseline `1d0676f` | Cleanup branch |
| --- | --- | --- |
| Tests run | 2411 | 2411 |
| Failures | 0 | 0 |
| Skipped | 45 | 45 |
| Excluded by name | 6 DB/mutation tests | same |

## Slow replay s2

Command: `python -m unittest tests.test_replay_harness.SlowHarnessTests.test_s2_full_race_passes -v`  
With `F1_REPLAY_SLOW=1`.

| | Baseline | Cleanup |
| --- | --- | --- |
| Result | OK (~3.9 s) | OK (~4.0 s) |

**Note:** CI job `slow-replay-s2` on GitHub Actions is the authoritative gate for the PR.

## Not run locally

- Live UDP against F1 26
- Postgres integration tests (excluded from safe regression)
- Full slow replay matrix beyond s2