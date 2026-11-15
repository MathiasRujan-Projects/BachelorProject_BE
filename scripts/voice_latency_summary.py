#!/usr/bin/env python3
"""Print p50/p95 from logs/voice_talkback/voice_latency.jsonl."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from telemetry.engineer_v2.voice_latency import default_path  # noqa: E402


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
    keys = (
        "stt_ms",
        "orchestration_ms",
        "tool_exec_ms",
        "llm_total_ms",
        "talk_wall_ms",
        "tts_ms",
        "speech_end_to_audio_ms",
    )
    buckets: dict[str, list[float]] = {key: [] for key in keys}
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
        lat = row.get("latencies_ms") if isinstance(row.get("latencies_ms"), dict) else {}
        for key in keys:
            val = lat.get(key)
            if isinstance(val, (int, float)):
                buckets[key].append(float(val))
    return buckets


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="p50/p95 from voice_latency.jsonl")
    parser.add_argument("--path", type=Path, default=None, help="latency file (default logs/voice_talkback/voice_latency.jsonl)")
    args = parser.parse_args(argv)
    path = args.path or default_path()
    buckets = _collect(path)
    print(f"file: {path}")
    print(f"rows: {max((len(v) for v in buckets.values()), default=0)}")
    for name, values in buckets.items():
        if not values:
            print(f"{name}: (no samples)")
            continue
        print(f"{name}: n={len(values)} p50={_percentile(values, 0.5):.1f} p95={_percentile(values, 0.95):.1f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())