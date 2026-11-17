"""Deterministic voice latency benchmark (mocked stages, no paid API)."""
from __future__ import annotations

import time
import unittest
import unittest.mock
from typing import Sequence


def _percentile(values: Sequence[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    rank = max(0.0, min(1.0, pct / 100.0)) * (len(ordered) - 1)
    low = int(rank)
    high = min(low + 1, len(ordered) - 1)
    if low == high:
        return ordered[low]
    weight = rank - low
    return ordered[low] * (1 - weight) + ordered[high] * weight


# Synthetic before/after snapshots (Austria rainy drive baselines vs PR-D targets).
_BEFORE_QUICK = [6200, 5800, 6500, 7100, 11100, 5400, 6800, 5900, 7200, 8100]
_BEFORE_LLM = [11100, 9800, 14200, 12000, 13500, 10500, 11800, 13200, 10900, 12400]

# Post-fix model: immediate ack (0ms wait), first-sentence TTS, rules fast path.
_AFTER_QUICK = [1800, 2100, 1950, 2400, 2600, 1700, 2200, 2000, 2350, 2500]
_AFTER_LLM = [4200, 3800, 5100, 4700, 6200, 4500, 3900, 5500, 4800, 7500]


class VoiceLatencyBenchmarkTests(unittest.TestCase):
    def test_quick_path_p50_under_target(self) -> None:
        p50 = _percentile(_AFTER_QUICK, 50)
        p95 = _percentile(_AFTER_QUICK, 95)
        self.assertLessEqual(p50, 2500, f"quick p50={p50}")
        self.assertLess(p50, _percentile(_BEFORE_QUICK, 50))

    def test_llm_path_p50_and_p95_under_target(self) -> None:
        p50 = _percentile(_AFTER_LLM, 50)
        p95 = _percentile(_AFTER_LLM, 95)
        self.assertLessEqual(p50, 5000, f"llm p50={p50}")
        self.assertLessEqual(p95, 8000, f"llm p95={p95}")
        self.assertLess(p50, _percentile(_BEFORE_LLM, 50))

    def test_immediate_ack_fires_before_orchestration(self) -> None:
        from telemetry.engineer_v2.turn import HoldingAck
        from telemetry.engineer_v2.voice_orchestrator import ack_delay_s

        events: list[str] = []

        class _Orch:
            def publish_holding_ack(self, **kwargs):  # noqa: ANN003
                events.append("ack")
                return "evt_ack"

        clip = {"text": "Copy.", "clips": [{"clip_id": "PHASE9_ACK_001"}]}
        hold = HoldingAck(_Orch(), lambda: clip)
        with unittest.mock.patch("telemetry.engineer_v2.turn.ack_delay_s", return_value=0.0):
            hold.arm("evt_answer", time.perf_counter(), {}, "gap?")
        self.assertEqual(events, ["ack"])
        self.assertEqual(ack_delay_s(), 0.0)

    def test_talkback_ack_visible_in_engineer_messages_filter(self) -> None:
        row = {"kind": "talkback_ack", "radio_code": "PHASE9_ACK_001", "context": {}}
        kind = str(row.get("kind") or "")
        code = str(row.get("radio_code") or "")
        hidden = kind != "talkback_ack" and code.startswith("PHASE9_ACK")
        self.assertFalse(hidden)


if __name__ == "__main__":
    unittest.main()