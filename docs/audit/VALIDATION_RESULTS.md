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

**CI:** `safe-regression` + `slow-replay-s2` on branch `cleanup/build-2.3-audit` (PR #111).

## Out-of-band checks (not shipped in repo)

These were run locally during the audit; executable helper scripts were **not** merged per freeze scope.

### Markdown relative links

- **65** relative links scanned under `README.md` and `docs/**/*.md`
- **0** broken (after `EVIDENCE_INDEX` FULL ARCHITECTURE path fix)

### AST proof (docstring-only Python edit)

Compared vs commit `a43aad6` with module docstrings stripped:

| File | Result |
| --- | --- |
| `telemetry/live_race_engineer.py` | **AST identical** (executable nodes only); docstring text updated |

No other `.py` files changed between `a43aad6` and the presentation/doc commits.

### Secrets scan (tracked tree)

No live API keys; intentional test fixture `sk-testtrace…` in `tests/test_engineer_v2_trace.py` only.

## Tracked inventory (PR head)

See `REPOSITORY_TREES.md` for counts at the latest commit on this branch.

## Not run locally (owner)

- Live UDP session in F1 26
- Postgres integration tests (excluded from safe regression)
- Full replay tier matrix beyond s2