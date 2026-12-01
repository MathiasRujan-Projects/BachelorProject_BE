# Academic submission readiness

## Ready

- Frozen behaviour with replay-heavy regression (2400+ tests)
- Clear authority model in `AGENTS.md` and `README.md`
- Academic evidence preserved under `models/phase*`, archived validation markdown, and diagram exports in `docs/diagrams/export/`
- CI workflow `replay.yml` defines `safe-regression` and `slow-replay-s2` gates

## Before defence (owner actions)

1. Merge cleanup PR after green CI and personal smoke test (live kit per `docs/LIVE_TEST_BUILD1.md`)
2. Align thesis figures with `docs/diagrams/` exports and note any FULL ARCHITECTURE path change
3. Confirm eval JSON packs cited in report match committed paths
4. Decide whether to publish trained `.pkl` / `.joblib` artefacts (gitignored) for examiner reproduction

## This cleanup PR contribution

Improves navigability (less root clutter, audit bundle under `docs/audit/`) without altering demonstrated system behaviour.