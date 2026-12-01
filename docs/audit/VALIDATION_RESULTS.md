# Baseline vs final validation

**Environment:** Ubuntu, Python 3.12.3 (CI uses 3.11)  
**Env:** `F1_RADIO_PLANNER=rules`, `F1_PG_ENABLED=0`

## Safe regression

Command: `python models/phase8/opponent_foundation_v1/run_safe_regression.py`

| | Baseline `1d0676f` | Final PR |
| --- | --- | --- |
| Tests run | 2411 | 2411 |
| Failures | 0 | 0 |
| Skipped | 45 | 45 |
| Excluded by name | 6 DB/mutation tests | same |

## Slow replay s2

Command: `python -m unittest tests.test_replay_harness.SlowHarnessTests.test_s2_full_race_passes -v` with `F1_REPLAY_SLOW=1`.

| | Baseline | Final PR |
| --- | --- | --- |
| Result | OK | OK |

**CI:** `safe-regression` + `slow-replay-s2` on branch `cleanup/build-2.3-audit` (see latest commit on PR #111).

## Final presentation pass (2026-12-01)

| Check | Result |
| --- | --- |
| Markdown relative links | **50** checked at pass start → **1** broken (`EVIDENCE_INDEX` FULL ARCH) → **0** broken after fix (`python3 scripts/check_markdown_links.py`) |
| Secrets scan (tracked tree) | No live API keys; one intentional test fixture `sk-testtrace…` in `tests/test_engineer_v2_trace.py` |
| Executable AST (docstring-only `.py` edit) | `telemetry/live_race_engineer.py`: module body AST identical vs `a43aad6` after stripping module docstring |
| Tracked files | **905** at `5409e24` presentation baseline → see `REPOSITORY_TREES.md` after final commit |

## Not run locally (owner)

- Live UDP session in F1 26
- Postgres integration tests (excluded from safe regression)
- Full replay tier matrix beyond s2