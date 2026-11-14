"""Write ``reports/phase5_forecast_vs_persistence.json`` (E0, §7.3). No database."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from telemetry.engineer_v2.e0_forecast_eval import (  # noqa: E402
    build_e0_forecast_report,
    write_e0_forecast_report,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Phase 5 forecast vs persistence (E0).")
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help="Output JSON path (default: reports/phase5_forecast_vs_persistence.json)",
    )
    parser.add_argument(
        "sources",
        nargs="*",
        help="Optional replay jsonl paths (default: Barcelona v2 scenarios A–D)",
    )
    args = parser.parse_args(argv)
    payload = build_e0_forecast_report(args.sources or None)
    path = write_e0_forecast_report(payload, path=args.out)
    print(f"beats_persistence={payload['beats_persistence']} laps={payload['laps_evaluated']} -> {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())