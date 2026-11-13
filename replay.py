"""Run the UDP replay CLI: ``python replay.py <cmd>``.

This is a thin shim around ``python -m telemetry.replay``.
"""
from __future__ import annotations

import sys

from telemetry.replay.__main__ import main

if __name__ == "__main__":
    sys.exit(main())
