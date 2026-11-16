import os
import tempfile
import unittest
from pathlib import Path

from telemetry import lap_builder
from telemetry.lap_builder import assert_path_under_backend, find_backend_dir, missing_live_backend_artifacts
from telemetry.live_message_feed import live_messages_path
from telemetry.race_brief import brief_path
from telemetry.engineer_v2.trace import default_trace_path
from telemetry.live_race_engineer import default_progress_path


class BackendRootTests(unittest.TestCase):
    def setUp(self) -> None:
        self._old = os.environ.get("F1_BACKEND_DIR")
        self._old_cwd = os.getcwd()
        if "F1_BACKEND_DIR" in os.environ:
            del os.environ["F1_BACKEND_DIR"]

    def tearDown(self) -> None:
        os.chdir(self._old_cwd)
        if self._old is None:
            os.environ.pop("F1_BACKEND_DIR", None)
        else:
            os.environ["F1_BACKEND_DIR"] = self._old

    def test_f1_backend_dir_pins_paths_under_clone(self) -> None:
        repo = Path(__file__).resolve().parents[1]
        os.environ["F1_BACKEND_DIR"] = str(repo)
        root = find_backend_dir()
        self.assertEqual(root, repo.resolve())
        for path in (
            brief_path(),
            live_messages_path(),
            default_progress_path(),
            default_trace_path(),
        ):
            assert_path_under_backend(path)
            self.assertTrue(str(path.resolve()).startswith(str(root)))

    def test_sibling_backend_env_does_not_win_over_clone_marker(self) -> None:
        repo = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as td:
            parent = Path(td)
            clone = parent / "Backend-build21"
            sibling = parent / "Backend"
            clone.mkdir()
            sibling.mkdir()
            (sibling / "telemetry").mkdir()
            (sibling / ".env").write_text("SECRET=1\n", encoding="utf-8")
            (sibling / "main.py").write_text("# stub\n", encoding="utf-8")
            (clone / "telemetry").mkdir()
            (clone / "main.py").write_text("# stub\n", encoding="utf-8")
            os.chdir(clone)
            os.environ.pop("F1_BACKEND_DIR", None)
            picked = find_backend_dir()
            self.assertEqual(picked.resolve(), clone.resolve())

    def test_missing_artefacts_reported_for_empty_clone(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "telemetry").mkdir()
            (root / "main.py").write_text("# stub\n", encoding="utf-8")
            os.environ["F1_BACKEND_DIR"] = str(root)
            missing = missing_live_backend_artifacts(root)
            self.assertIn("models/phase5/config.json", missing)


if __name__ == "__main__":
    unittest.main()