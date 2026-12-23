#!/usr/bin/env python3
"""Print p50/p95 latency percentiles from logs/engineer_v2/trace.jsonl."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from telemetry.engineer_v2.trace import default_trace_path  # noqa: E402


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return float("nan")
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    rank = (len(ordered) - 1) * pct
    low = int(rank)
    high = min(low + 1, len(ordered) - 1)
    weight = rank - low
    return ordered[low] * (1.0 - weight) + ordered[high] * weight


def _collect(path: Path) -> dict[str, list[float]]:
    buckets: dict[str, list[float]] = {
        "stt_ms": [],
        "ack_ms": [],
        "tts_ms": [],
        "speech_end_to_audio_ms": [],
        "orchestration_ms": [],
        "llm_round_ms": [],
        "tool_ms": [],
        "tool_exec_ms": [],
        "llm_total_ms": [],
        "tts_first_byte_ms": [],
        "e2e_first_audio_ms": [],
    }
    if not path.is_file():
        return buckets
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        lat = row.get("latencies") if isinstance(row.get("latencies"), dict) else {}
        for key in (
            "stt_ms",
            "ack_ms",
            "tts_ms",
            "speech_end_to_audio_ms",
            "orchestration_ms",
            "tool_exec_ms",
            "llm_total_ms",
            "tts_first_byte_ms",
            "e2e_first_audio_ms",
        ):
            val = lat.get(key)
            if isinstance(val, (int, float)):
                buckets[key].append(float(val))
        for call in row.get("llm_calls") or []:
            if isinstance(call, dict) and isinstance(call.get("latency_ms"), (int, float)):
                buckets["llm_round_ms"].append(float(call["latency_ms"]))
        for tool in row.get("tools_called") or []:
            if isinstance(tool, dict) and isinstance(tool.get("latency_ms"), (int, float)):
                buckets["tool_ms"].append(float(tool["latency_ms"]))
    return buckets


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="p50/p95 from engineer_v2 trace.jsonl")
    parser.add_argument("--path", type=Path, default=None, help="trace file (default logs/engineer_v2/trace.jsonl)")
    args = parser.parse_args(argv)
    path = args.path or default_trace_path()
    buckets = _collect(path)
    print(f"file: {path}")
    print(f"rows_with_latencies: {max((len(v) for v in buckets.values()), default=0)}")
    for name, values in buckets.items():
        if not values:
            print(f"{name}: (no samples)")
            continue
        print(
            f"{name}: n={len(values)} p50={_percentile(values, 0.5):.1f} p95={_percentile(values, 0.95):.1f}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())