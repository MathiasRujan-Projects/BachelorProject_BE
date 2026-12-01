# Review findings

## Implementer self-review

Self-check over the diff vs `1d0676f` after the initial cleanup commits.

| Question | Result |
| --- | --- |
| Any change under `telemetry/engineer_v2/` decision paths? | No |
| Any change to `strategy_sim`, `pit_window`, `decision_engine`? | No |
| Any change to replay contract/assertions? | No |
| Any model binary or dataset diff? | No |
| Any test assertion weakened? | No |
| Imports still resolve after archive moves? | Yes — scratch/ml were not imported |
| `.bak` removal affect map loading? | No (`*.json` glob only) |

## External independent review (2026-12-01)

**Verdict (initial, `e5e00ab`):** NOT READY — tests/CI matched baseline, `env_bool` semantics verified, but freeze rules violated.

| Finding | Resolution on branch |
| --- | --- |
| FastAPI title changed to F1 26 | **Reverted** to `F1 2025 Telemetry Bridge`; FW-11 |
| `feature_validator` default report path moved | **Reverted** to repo-root `PHASE_2_1_VALIDATION.md`; FW-12 |
| Seven `track-map-configs/*.bak` deleted | **Restored** under `archive/track-map-configs/` (SHA-256 = baseline); removed from live config dir |
| PHASE 3/4 CLIs still write repo root | **Unchanged** (by design); documented in README + FW-13 |
| Audit metrics / trees / REMOVED_AND_ARCHIVED accuracy | **Updated** in follow-up commits |

## External delta review (`5409e241`)

**Verdict: READY WITH NITS** (no blockers).

| Check | Result |
| --- | --- |
| Archive moves (21/21) | Byte-identical to baseline (rename similarity **R100**); no pure deletes |
| `archive/track-map-configs/*.bak` (7) | SHA-256 match vs `1d0676f` |
| Runtime code delta | `env_bool` dedup + `start-live-race-engineer.ps1` comment + `.gitignore` only (contracts reverted) |
| Tests | **2411** run, **0** fail, **45** skip |
| CI | `safe-regression` + `slow-replay-s2` **green** on `5409e241` |

Remaining nits: diagram doc path strings, audit prose polish (addressed in follow-up docs commits).