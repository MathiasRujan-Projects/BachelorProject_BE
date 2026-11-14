"""P6-9 live eval manifest and cap enforcement (mocked; no live HTTP)."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from telemetry.engineer_v2.p6_live_eval import (
    P6_LIVE_EVAL_SCHEMA,
    build_p6_live_eval_manifest,
    write_p6_live_eval_report,
)
from telemetry.engineer_v2.p6_live_eval_budget import LiveEvalBudget, LiveEvalCaps
from telemetry.engineer_v2.p6_live_eval_runner import (
    LiveEvalGateways,
    latency_percentiles,
    run_p6_live_eval,
)


class P6LiveEvalManifestTests(unittest.TestCase):
    def test_manifest_schema(self) -> None:
        payload = build_p6_live_eval_manifest(dry_run=True)
        self.assertEqual(payload["schema"], P6_LIVE_EVAL_SCHEMA)
        self.assertIn("command", payload)
        self.assertIn("max_calls_openai", payload["caps"])

    def test_write_report(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "p6_live_api_eval.json"
            write_p6_live_eval_report(build_p6_live_eval_manifest(), path=path)
            self.assertTrue(path.is_file())

    def test_dry_run_runner(self) -> None:
        payload = run_p6_live_eval(live=False)
        self.assertTrue(payload.get("dry_run"))


class P6LiveEvalCapTests(unittest.TestCase):
    def test_preflight_blocks_excess_openai_calls(self) -> None:
        caps = LiveEvalCaps(max_calls_openai=1, max_usd_total=10.0, max_tokens_per_call=4096)
        budget = LiveEvalBudget(caps=caps)
        budget.record_openai(
            model="gpt-4.1-mini",
            prompt_tokens=100,
            completion_tokens=50,
            latency_ms=10.0,
            role="test",
        )
        reason = budget.preflight_openai(prompt_tokens=100, completion_tokens=50, model="gpt-4.1-mini")
        self.assertEqual(reason, "max_calls_openai")

    def test_preflight_prevents_gateway_call(self) -> None:
        called: list[int] = []
        budget = LiveEvalBudget(caps=LiveEvalCaps(max_calls_openai=0))
        reason = budget.preflight_openai(prompt_tokens=10, completion_tokens=5, model="gpt-4.1-mini")
        self.assertEqual(reason, "max_calls_openai")

        def mock_chat(_body, _key, _timeout):
            called.append(1)
            return {"usage": {"prompt_tokens": 1, "completion_tokens": 1}, "choices": []}, 1.0

        if reason:
            with self.assertRaises(RuntimeError):
                if budget.preflight_openai(prompt_tokens=10, completion_tokens=5, model="gpt-4.1-mini"):
                    mock_chat({}, "", 1.0)
        self.assertEqual(called, [])

    def test_latency_percentiles(self) -> None:
        stats = latency_percentiles([10.0, 20.0, 30.0, 40.0])
        self.assertEqual(stats["p50"], 25.0)


if __name__ == "__main__":
    unittest.main()