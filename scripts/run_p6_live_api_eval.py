"""P6-9 capped live API eval (dry-run default). Operator: ``--live`` with keys in .env."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from telemetry.engineer_v2.p6_live_eval import (  # noqa: E402
    live_eval_enabled,
    write_p6_live_eval_report,
)
from telemetry.engineer_v2.p6_live_eval_runner import (  # noqa: E402
    load_p6_live_eval_env,
    run_p6_live_eval,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="P6-9 live API eval (capped, manual).")
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help="Output JSON (default: reports/p6_live_api_eval.json, gitignored)",
    )
    parser.add_argument(
        "--live",
        action="store_true",
        help="Run capped live stack (requires F1_P6_LIVE_EVAL=1 and API keys in .env).",
    )
    args = parser.parse_args(argv)
    if args.live:
        if not live_eval_enabled():
            print("F1_P6_LIVE_EVAL=1 required for --live", file=sys.stderr)
            return 2
        load_p6_live_eval_env()
    payload = run_p6_live_eval(live=bool(args.live))
    if payload.get("error"):
        print(payload["error"], file=sys.stderr)
        return 2
    path = write_p6_live_eval_report(payload, path=args.out)
    dry = payload.get("dry_run", True)
    turns = payload.get("turns") or []
    print(f"dry_run={dry} turns={len(turns)} -> {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())