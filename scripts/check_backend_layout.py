#!/usr/bin/env python3
"""Fail if required model/layout files are missing under F1_BACKEND_DIR / backend root."""
from __future__ import annotations

import os
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from telemetry.lap_builder import find_backend_dir, missing_live_backend_artifacts
from telemetry.strategy_model import PRIOR_FILE, models_dir


def main() -> int:
    root = find_backend_dir()
    missing = missing_live_backend_artifacts(root)
    exit_code = 0
    prior_path = models_dir() / PRIOR_FILE
    if not prior_path.is_file():
        print(
            f"WARNING: {PRIOR_FILE} missing under {root} — "
            "plan_for_pit uses live DB refit after live_race_engineer starts, "
            "or copy strategy_prior.joblib read-only from the original Backend "
            "(optional until first lap radio / DB fit)."
        )
    if missing:
        print(f"Backend root: {root}")
        print("Missing artefacts (copy from a full Backend checkout or train; never read sibling Backend):")
        for rel in missing:
            print(f"  {rel}")
        exit_code = 1
    elif exit_code == 0:
        print(f"Backend layout OK under {root}")
    return exit_code


if __name__ == "__main__":
    sys.exit(main())