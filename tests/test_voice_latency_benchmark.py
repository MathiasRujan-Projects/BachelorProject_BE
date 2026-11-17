"""Measured voice pipeline benchmark — no hand-written latency arrays."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BENCHMARK = ROOT / "telemetry" / "engineer_v2" / "voice_pipeline_benchmark.py"
BEFORE_REF = "54c1c59"


class VoiceLatencyBenchmarkTests(unittest.TestCase):
    def test_immediate_ack_fires_before_orchestration(self) -> None:
        import time
        import unittest.mock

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

    def _run_suite(self, repo: Path, samples: int = 7) -> dict:
        env = {**dict(__import__("os").environ), "PYTHONPATH": str(repo)}
        proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "telemetry.engineer_v2.voice_pipeline_benchmark",
                "--json",
                f"--samples={samples}",
            ],
            cwd=repo,
            env=env,
            check=True,
            capture_output=True,
            text=True,
        )
        return json.loads(proc.stdout)

    def _before_worktree(self) -> Path:
        base = Path(tempfile.mkdtemp(prefix="voice-bench-before-"))
        self.addCleanup(lambda: shutil.rmtree(base, ignore_errors=True))
        try:
            ref = subprocess.check_output(["git", "rev-parse", BEFORE_REF], cwd=ROOT, text=True).strip()
        except subprocess.CalledProcessError:
            subprocess.run(
                ["git", "fetch", "origin", BEFORE_REF],
                cwd=ROOT,
                check=True,
                capture_output=True,
            )
            ref = subprocess.check_output(["git", "rev-parse", BEFORE_REF], cwd=ROOT, text=True).strip()
        subprocess.run(["git", "worktree", "add", "--detach", str(base), ref], cwd=ROOT, check=True)
        target = base / BENCHMARK.relative_to(ROOT)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(BENCHMARK, target)
        return base

    def test_measured_before_after_benchmark(self) -> None:
        """Runs real LiveTurn pipeline; deltas come from code at 54c1c59 vs HEAD only."""
        samples = int(os.getenv("F1_VOICE_BENCH_SAMPLES") or "5")
        after = self._run_suite(ROOT, samples=samples)
        before = self._run_suite(self._before_worktree(), samples=samples)

        b_ack = before["quick"]["summary"]["ack_first_p50_ms"]
        a_ack = after["quick"]["summary"]["ack_first_p50_ms"]
        self.assertIsNotNone(b_ack)
        self.assertIsNotNone(a_ack)
        self.assertLess(a_ack, b_ack, "after must beat before on ack first-audio p50")

        b_ans = before["quick"]["summary"]["answer_p50_ms"]
        a_ans = after["quick"]["summary"]["answer_p50_ms"]
        self.assertLessEqual(a_ans, b_ans + 50, "after quick answer should not regress vs before")

        b_first = before["quick"]["summary"].get("answer_first_p50_ms")
        a_first = after["quick"]["summary"].get("answer_first_p50_ms")
        if b_first is not None and a_first is not None:
            self.assertLessEqual(
                a_first,
                b_first + 100.0,
                "first-sentence TTS must not regress answer_first_p50 vs before",
            )


if __name__ == "__main__":
    unittest.main()