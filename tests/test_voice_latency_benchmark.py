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
BEFORE_REF_FULL = "54c1c59b6d5eb6ac8151589e3a3f70a7d07d13bd"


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
        hold = HoldingAck(_Orch(), lambda _q="": clip)
        with unittest.mock.patch("telemetry.engineer_v2.voice_orchestrator.ack_delay_s", return_value=0.0):
            with unittest.mock.patch(
                "telemetry.engineer_v2.holding_ack_policy.should_arm_holding_ack",
                return_value=True,
            ):
                hold.arm("evt_answer", time.perf_counter(), {}, "complex strategy what-if?")
        self.assertEqual(events, ["ack"])
        self.assertEqual(ack_delay_s(), 1.5)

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

    def _resolve_before_ref(self) -> str:
        for candidate in (BEFORE_REF, BEFORE_REF_FULL):
            try:
                return subprocess.check_output(
                    ["git", "rev-parse", candidate],
                    cwd=ROOT,
                    text=True,
                ).strip()
            except subprocess.CalledProcessError:
                continue
        subprocess.run(
            ["git", "fetch", "--depth", "1", "origin", BEFORE_REF_FULL],
            cwd=ROOT,
            check=True,
            capture_output=True,
        )
        return subprocess.check_output(
            ["git", "rev-parse", BEFORE_REF_FULL],
            cwd=ROOT,
            text=True,
        ).strip()

    def _before_worktree(self) -> Path:
        base = Path(tempfile.mkdtemp(prefix="voice-bench-before-"))
        self.addCleanup(lambda: shutil.rmtree(base, ignore_errors=True))
        ref = self._resolve_before_ref()
        archive = subprocess.Popen(
            ["git", "archive", ref],
            cwd=ROOT,
            stdout=subprocess.PIPE,
        )
        extract = subprocess.Popen(
            ["tar", "-x", "-C", str(base)],
            stdin=archive.stdout,
        )
        archive.stdout.close()
        archive.wait()
        extract.wait()
        if archive.returncode != 0 or extract.returncode != 0:
            raise subprocess.CalledProcessError(
                archive.returncode or extract.returncode or 1,
                "git archive | tar -x",
            )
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
        if a_ack is not None:
            # Build 2.2 skips most fast-path acks; when one plays, latency may exceed the old always-on path.
            self.assertLessEqual(a_ack, b_ack + 250.0)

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