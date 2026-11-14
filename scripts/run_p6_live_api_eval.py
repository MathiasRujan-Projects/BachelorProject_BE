"""P6-9 capped live API eval manifest (manual). Default: dry-run manifest only."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from telemetry.engineer_v2.p6_live_eval import (  # noqa: E402
    build_p6_live_eval_manifest,
    live_eval_enabled,
    write_p6_live_eval_manifest,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="P6-9 live API eval manifest (manual, capped).")
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help="Output JSON (default: reports/p6_live_api_eval.json)",
    )
    parser.add_argument(
        "--live",
        action="store_true",
        help="Acknowledge live eval (requires F1_P6_LIVE_EVAL=1); still writes manifest only in this slice.",
    )
    args = parser.parse_args(argv)
    if args.live and not live_eval_enabled():
        print("F1_P6_LIVE_EVAL=1 required for --live", file=sys.stderr)
        return 2
    dry_run = not args.live
    payload = build_p6_live_eval_manifest(dry_run=dry_run)
    path = write_p6_live_eval_manifest(payload, path=args.out)
    print(f"dry_run={payload['dry_run']} max_turns={payload['caps']['max_turns']} -> {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())