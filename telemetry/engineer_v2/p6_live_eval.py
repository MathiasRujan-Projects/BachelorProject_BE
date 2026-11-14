"""P6-9 capped live OpenAI eval manifest (manual; not invoked from CI)."""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

P6_LIVE_EVAL_SCHEMA = "p6_live_api_eval_v1"


def live_eval_max_turns() -> int:
    raw = os.environ.get("F1_P6_LIVE_EVAL_MAX_TURNS", "5").strip()
    try:
        return max(1, min(50, int(float(raw))))
    except ValueError:
        return 5


def live_eval_max_wall_s() -> float:
    raw = os.environ.get("F1_P6_LIVE_EVAL_MAX_WALL_S", "120").strip()
    try:
        return max(10.0, min(600.0, float(raw)))
    except ValueError:
        return 120.0


def live_eval_enabled() -> bool:
    return os.environ.get("F1_P6_LIVE_EVAL", "0").strip().lower() in ("1", "true", "yes", "on")


def build_p6_live_eval_manifest(*, dry_run: bool = True) -> dict[str, Any]:
    """Manifest and checklist for a capped manual session (no HTTP when ``dry_run``)."""
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {
        "schema": P6_LIVE_EVAL_SCHEMA,
        "generated_at_utc": now,
        "dry_run": bool(dry_run),
        "live_eval_enabled": live_eval_enabled(),
        "caps": {
            "max_turns": live_eval_max_turns(),
            "max_wall_s": live_eval_max_wall_s(),
            "llm_timeout_s_env": os.environ.get("F1_ENGINEER_V2_LLM_TIMEOUT_S", "5.0"),
        },
        "required_env_for_live": [
            "F1_P6_LIVE_EVAL=1",
            "OPENAI_API_KEY",
            "F1_RADIO_PLANNER=rules",
            "F1_PG_ENABLED=0",
        ],
        "checklist": [
            "Confirm caps before session (turns + wall clock).",
            "Run from replay or shadow lane only; never production DB.",
            "Record trace.jsonl proactive_p6 and ask turns with latency fields.",
            "Stop when max_turns or max_wall_s hit; append completion reason to notes.",
        ],
        "notes": "Automated tests use dry_run only; live HTTP is operator-driven.",
    }


def default_live_eval_report_path() -> Path:
    return Path(__file__).resolve().parents[2] / "reports" / "p6_live_api_eval.json"


def write_p6_live_eval_manifest(
    payload: dict[str, Any],
    *,
    path: Optional[Path] = None,
) -> Path:
    out = path or default_live_eval_report_path()
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return out


__all__ = [
    "P6_LIVE_EVAL_SCHEMA",
    "build_p6_live_eval_manifest",
    "default_live_eval_report_path",
    "live_eval_enabled",
    "live_eval_max_turns",
    "live_eval_max_wall_s",
    "write_p6_live_eval_manifest",
]