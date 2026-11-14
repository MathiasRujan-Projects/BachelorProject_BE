"""P6-9 live eval manifest (dry-run only in CI)."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from telemetry.engineer_v2.p6_live_eval import (
    P6_LIVE_EVAL_SCHEMA,
    build_p6_live_eval_manifest,
    live_eval_enabled,
    write_p6_live_eval_manifest,
)


class P6LiveEvalTests(unittest.TestCase):
    def test_manifest_schema_and_caps(self) -> None:
        payload = build_p6_live_eval_manifest(dry_run=True)
        self.assertEqual(payload["schema"], P6_LIVE_EVAL_SCHEMA)
        self.assertTrue(payload["dry_run"])
        self.assertGreaterEqual(payload["caps"]["max_turns"], 1)
        self.assertGreater(payload["caps"]["max_wall_s"], 0)
        self.assertFalse(live_eval_enabled())

    def test_write_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "p6_live_api_eval.json"
            payload = build_p6_live_eval_manifest()
            write_p6_live_eval_manifest(payload, path=path)
            self.assertTrue(path.is_file())


if __name__ == "__main__":
    unittest.main()