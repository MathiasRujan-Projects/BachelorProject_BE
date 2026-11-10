# Fault injection

These are unit tests in `tests/test_live_snapshots.py`. They do not open the race database and they do not insert a synthetic session.

| Case | Result |
|---|---|
| Completed lap L uses that lap's official time | Pass |
| A `future_plan` on the poll is not stored | Pass |
| Estimated gap is not `gap_usable` | Pass |
| Duplicate lap keeps the first payload | Pass |
| Queue capacity 1; the next lap is `failed` | Pass |
| Missing table returns `skipped_absent` and `durable` is false | Pass |
| Connection error is `failed` and names the error | Pass |
| Synthetic provenance never opens a cursor | Pass |
| Disabled recorder does not connect | Pass |
| Decision dict is unchanged by capture | Pass |

Safety car and red flag still follow the existing engineer: an untimed lap is not completed, so it is not snapshotted. A VSC status on a built snapshot makes the shadow call `not_eligible` and does not change the Phase 5 action.
