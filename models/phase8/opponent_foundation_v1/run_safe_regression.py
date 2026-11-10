"""Safe backend unittest suite for Phase 8.0.

Excludes database-mutating integration tests and the ns1 prepare test that
writes validation metadata. From the backend directory:

    python models/phase8/opponent_foundation_v1/run_safe_regression.py
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[3]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

EXCLUDE_NAMES = {
    "test_second_run_does_not_duplicate_laps",
    "test_second_run_does_not_duplicate_features",
    "test_no_validation_errors_on_corpus",
    "test_pace_columns_match_causal_recompute",
    "test_feature_row_count_matches_lap",
    "test_prepare_skip_db_does_not_write_active_or_change_production",
}


class SafeLoader(unittest.TestLoader):
    def getTestCaseNames(self, testCaseClass):
        return [name for name in super().getTestCaseNames(testCaseClass) if name not in EXCLUDE_NAMES]


def main() -> int:
    suite = SafeLoader().discover(str(BACKEND / "tests"), pattern="test_*.py")
    result = unittest.TextTestRunner(verbosity=1).run(suite)
    excluded = ", ".join(sorted(EXCLUDE_NAMES))
    print(f"Excluded by name: {excluded}")
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main())
