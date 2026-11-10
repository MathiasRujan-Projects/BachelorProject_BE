# Regression

Safe suite on `feature/live-strategy-snapshots` after the Mexico gap-provenance check: **885 passed**, 0 failed.

Excluded:

- `test_second_run_does_not_duplicate_laps`
- `test_second_run_does_not_duplicate_features`
- `test_no_validation_errors_on_corpus`
- `test_pace_columns_match_causal_recompute`
- `test_feature_row_count_matches_lap`
- `test_prepare_skip_db_does_not_write_active_or_change_production`

`strategy_model.py`, Phase 6 JSON, and Phase 7 files were not edited. `strategy_sim.py` and `decision_engine.py` gained the race-distance compound rule and the mandatory-call path when no legal stay-out plan exists. Frontend was not edited.
