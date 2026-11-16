#!/usr/bin/env python3
"""Fail if required model/layout files are missing under F1_BACKEND_DIR / backend root."""
from __future__ import annotations

import os
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from telemetry.lap_builder import find_backend_dir, missing_live_backend_artifacts


def main() -> int:
    root = find_backend_dir()
    missing = missing_live_backend_artifacts(root)
    if missing:
        print(f"Backend root: {root}")
        print("Missing artefacts (copy from a full Backend checkout or train; never read sibling Backend):")
        for rel in missing:
            print(f"  {rel}")
        return 1
    print(f"Backend layout OK under {root}")
    return 0


if __name__ == "__main__":
    sys.exit(main())