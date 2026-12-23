"""P6-9 capped live OpenAI eval manifest and report helpers."""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from telemetry.engineer_v2.p6_live_eval_budget import live_eval_caps_from_env

P6_LIVE_EVAL_SCHEMA = "p6_live_api_eval_v1"


def live_eval_max_turns() -> int:
    return live_eval_caps_from_env().max_turns


def live_eval_max_wall_s() -> float:
    return live_eval_caps_from_env().max_wall_s


def live_eval_enabled() -> bool:
    return os.environ.get("F1_P6_LIVE_EVAL", "0").strip().lower() in ("1", "true", "yes", "on")


def build_p6_live_eval_manifest(*, dry_run: bool = True) -> dict[str, Any]:
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    caps = live_eval_caps_from_env()
    return {
        "schema": P6_LIVE_EVAL_SCHEMA,
        "generated_at_utc": now,
        "dry_run": bool(dry_run),
        "live_eval_enabled": live_eval_enabled(),
        "caps": caps.__dict__,
        "required_env_for_live": [
            "F1_P6_LIVE_EVAL=1",
            "OPENAI_API_KEY",
            "ELEVENLABS_API_KEY",
            "ELEVENLABS_VOICE_ID",
            "F1_RADIO_PLANNER=rules",
            "F1_PG_ENABLED=0",
        ],
        "command": (
            "F1_P6_LIVE_EVAL=1 F1_PG_ENABLED=0 F1_RADIO_PLANNER=rules "
            "python3 scripts/run_p6_live_api_eval.py --live"
        ),
        "notes": "Automated pytest uses dry-run only; live HTTP is operator-driven.",
    }


def default_live_eval_report_path() -> Path:
    return Path(__file__).resolve().parents[2] / "reports" / "p6_live_api_eval.json"


def write_p6_live_eval_report(
    payload: dict[str, Any],
    *,
    path: Optional[Path] = None,
) -> Path:
    out = path or default_live_eval_report_path()
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return out


write_p6_live_eval_manifest = write_p6_live_eval_report


__all__ = [
    "P6_LIVE_EVAL_SCHEMA",
    "build_p6_live_eval_manifest",
    "default_live_eval_report_path",
    "live_eval_enabled",
    "live_eval_max_turns",
    "live_eval_max_wall_s",
    "write_p6_live_eval_manifest",
    "write_p6_live_eval_report",
]