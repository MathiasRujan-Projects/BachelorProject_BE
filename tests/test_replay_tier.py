"""The slow replay tier discovers replay tests and refuses the live database."""
from __future__ import annotations

import importlib.util
import io
import subprocess
import sys
import textwrap
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

SPEC = importlib.util.spec_from_file_location(
    "run_replay_tier",
    BACKEND / "scripts" / "run_replay_tier.py",
)
assert SPEC is not None and SPEC.loader is not None
tier = importlib.util.module_from_spec(SPEC)
sys.modules["run_replay_tier"] = tier
SPEC.loader.exec_module(tier)


def _write(root: Path, relative: str, source: str) -> None:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(source), encoding="utf-8")


class ReplayTierTests(unittest.TestCase):
    def test_discovers_fast_files_and_the_replay_package(self) -> None:
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(
                root,
                "tests/test_replay_env.py",
                """
                import os
                import unittest
                class EnvTests(unittest.TestCase):
                    def test_planner_and_slow_flag(self):
                        self.assertEqual(os.environ.get("F1_RADIO_PLANNER"), "rules")
                        self.assertEqual(os.environ.get("F1_REPLAY_SLOW"), "1")
                    @unittest.skip("held")
                    def test_held(self):
                        pass
                """,
            )
            _write(
                root,
                "tests/replay/test_extra.py",
                """
                import unittest
                class ExtraTests(unittest.TestCase):
                    def test_ok(self):
                        self.assertTrue(True)
                """,
            )
            invoked: list[list[str]] = []

            def runner(command: list[str]) -> subprocess.CompletedProcess[bytes]:
                invoked.append(list(command))
                return subprocess.CompletedProcess(command, 0)

            stdout = io.StringIO()
            with mock.patch.dict("os.environ", {"F1_PG_ENABLED": "0"}, clear=False), redirect_stdout(stdout):
                code = tier.run_tier(
                    ["--root", str(root), "--harness-out", str(root / "out")],
                    runner=runner,
                )
            text = stdout.getvalue()
        self.assertIsNotNone(importlib.util.find_spec("telemetry.replay.harness"))
        self.assertIsNotNone(importlib.util.find_spec("telemetry.replay.__main__"))
        reason, command = tier.harness_command(root / "out")
        self.assertIsNone(reason)
        self.assertIsNotNone(command)
        self.assertIn("test-all", command or [])
        self.assertEqual(invoked, [command])
        self.assertEqual(code, 0)
        self.assertIn("Ran 3", text)
        self.assertIn("passed 2", text)
        self.assertIn("failed 0", text)
        self.assertIn("errors 0", text)
        self.assertIn("skipped 1", text)
        self.assertNotIn("not available", text)
        self.assertIn("test_replay_env.py", text)
        self.assertIn("tests/replay/test_extra.py", text.replace("\\", "/"))

    def test_a_failure_exits_non_zero(self) -> None:
        import os
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(
                root,
                "tests/test_replay_bad.py",
                """
                import unittest
                class BadTests(unittest.TestCase):
                    def test_bad(self):
                        self.fail("no")
                """,
            )
            env = dict(os.environ)
            env["F1_PG_ENABLED"] = "0"
            completed = subprocess.run(
                [sys.executable, str(BACKEND / "scripts" / "run_replay_tier.py"), "--root", str(root)],
                cwd=str(BACKEND),
                env=env,
                capture_output=True,
                text=True,
            )
            for name in list(sys.modules):
                if name.startswith("replay_tier_tests_"):
                    sys.modules.pop(name, None)
        self.assertNotEqual(completed.returncode, 0)

    def test_live_database_is_refused_before_tests(self) -> None:
        stdout = io.StringIO()
        with mock.patch.dict(
            "os.environ",
            {"F1_PG_ENABLED": "1", "F1_PG_DATABASE": "telemetry"},
            clear=False,
        ), redirect_stdout(stdout):
            code = tier.run_tier(["--root", str(BACKEND)])
        self.assertEqual(code, 1)
        self.assertIn("telemetry", stdout.getvalue())

    def test_harness_command_is_skipped_until_the_module_exists(self) -> None:
        reason, command = tier.harness_command(Path("out"), spec_lookup=lambda name: None)
        self.assertIsNone(command)
        self.assertIn("telemetry.replay.harness", reason or "")
        reason, command = tier.harness_command(
            Path("out"),
            spec_lookup=lambda name: object() if name.endswith("harness") else None,
        )
        self.assertIsNone(command)
        self.assertIn("python -m telemetry.replay", reason or "")
        reason, command = tier.harness_command(Path("out"), spec_lookup=lambda name: object())
        self.assertIsNone(reason)
        self.assertEqual(command[-3:], ["test-all", "--out", "out"])


if __name__ == "__main__":
    unittest.main()
