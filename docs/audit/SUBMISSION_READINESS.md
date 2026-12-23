# Academic submission readiness

## Merge-readiness verdict

**READY FOR OWNER MERGE** (after personal live smoke test) — PR #111, branch `cleanup/build-2.3-audit`.

| Gate | Status |
| --- | --- |
| External delta review | READY WITH NITS (addressed) |
| CI `safe-regression` + `slow-replay-s2` | Green on latest head |
| Freeze contracts | FastAPI title, CLI paths, `.bak` archive preserved |
| Behaviour | No runtime logic changes in final pass (docstring/README/docs only) |

Agent does **not** merge. PR #74 remains untouched.

## Ready for examiners

- Examiner-facing [`README.md`](../../README.md) with map, entry points, limitations, Future Work links
- Audit bundle [`docs/audit/`](AUDIT_REPORT.md) (items 1–12)
- Architecture: [`docs/architecture/FULL ARCHITECTURE.md`](../architecture/FULL%20ARCHITECTURE.md) (historical; README is the live index)
- Evidence: `models/phase*`, `docs/archive/validation/`, `archive/track-map-configs/*.bak`
- `.env.example` lists variable **names** only; no secrets in git

## Owner actions before merge

1. Local smoke test per `docs/LIVE_TEST_BUILD1.md` / `docs/V2_LIVE_TEST.md`
2. If an empty **`scratch/`** folder remains on Windows, inspect with commands in [`docs/LOCAL_WORKSPACE.md`](../LOCAL_WORKSPACE.md) (not tracked on branch)
3. Confirm thesis figure paths (`docs/diagrams/export/`) and citation of eval JSON under `models/`
4. Supply gitignored `.pkl`/`.joblib` locally if examiners must rerun live refit
5. Review and approve PR #111 merge into `feature/v2-orchestrator`

## This cleanup PR contribution

Root declutter, audit documentation, README and workspace hygiene, without changing demonstrated race-engineering behaviour.