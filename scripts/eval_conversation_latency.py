#!/usr/bin/env python3
"""Summarize rules fast path vs LLM path latency (voice_latency.jsonl or mocked)."""
from __future__ import annotations

import json
import os
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.setdefault("F1_RADIO_PLANNER", "rules")
os.environ.setdefault("F1_PG_ENABLED", "0")

from tests.test_engineer_v2_tools_race import _synthetic_20_car  # noqa: E402
from telemetry.voice_talkback.context import build_context  # noqa: E402
from telemetry.voice_talkback.fast_path import try_rules_fast_answer  # noqa: E402


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = int(round((pct / 100.0) * (len(ordered) - 1)))
    return ordered[max(0, min(len(ordered) - 1, idx))]


def _bench_fast(samples: int = 50) -> dict[str, float]:
    telem, brief = _synthetic_20_car()
    ctx = build_context(telem, brief)
    timings: list[float] = []
    for _ in range(samples):
        t0 = time.perf_counter()
        try_rules_fast_answer("gap to the leader", ctx)
        timings.append((time.perf_counter() - t0) * 1000.0)
    return {
        "fast_path_p50_ms": round(_percentile(timings, 50), 3),
        "fast_path_p95_ms": round(_percentile(timings, 95), 3),
        "samples": float(samples),
        "mode": "mocked_rules_only",
    }


def _read_jsonl(path: Path) -> list[dict]:
    out: list[dict] = []
    if not path.exists():
        return out
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(row, dict):
            out.append(row)
    return out


def main() -> int:
    log = ROOT / "logs" / "voice_talkback" / "voice_latency.jsonl"
    rows = _read_jsonl(log)
    report: dict[str, object] = {"jsonl_path": str(log), "jsonl_rows": len(rows), "mocked_fast_path": _bench_fast()}
    if rows:
        first_audio = [float(r["first_audio_ms"]) for r in rows if isinstance(r.get("first_audio_ms"), (int, float))]
        orch = [float(r["orchestration_ms"]) for r in rows if isinstance(r.get("orchestration_ms"), (int, float))]
        if first_audio:
            report["real_first_audio_p50_ms"] = round(_percentile(first_audio, 50), 3)
            report["real_first_audio_p95_ms"] = round(_percentile(first_audio, 95), 3)
        if orch:
            report["real_orchestration_p50_ms"] = round(_percentile(orch, 50), 3)
    else:
        report["note"] = "No voice_latency.jsonl rows; LLM path numbers are not measured (mocked fast path only)."
        report["llm_path_design_target_first_audio_p50_ms"] = 6000.0
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())