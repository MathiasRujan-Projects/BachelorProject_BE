"""Slow replay tier.

Sets ``F1_RADIO_PLANNER=rules`` and ``F1_REPLAY_SLOW=1``, refuses the live
``telemetry`` database, then runs ``tests/test_replay_*.py`` and everything
under ``tests/replay/``. Fast replay tests stay in the safe regression
through ``tests/test_*.py``. This script does not replace that run.

``--harness-out`` also runs ``python -m telemetry.replay test-all`` when
``telemetry.replay.harness`` and the replay CLI are installed. If either is
missing the step is skipped with a message. A failure exits non-zero.

    python scripts/run_replay_tier.py
    python scripts/run_replay_tier.py --harness-out reports/replay
"""
from __future__ import annotations

import argparse
import importlib.util
import subprocess
import sys
import unittest
from pathlib import Path
from typing import Callable, Sequence

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from telemetry.replay.contract import ReplaySafetyError, require_isolated_db  # noqa: E402

SpecLookup = Callable[[str], object]


def replay_test_paths(root: Path) -> list[Path]:
    """``tests/test_replay_*.py`` plus ``tests/replay/**/test_*.py``."""
    tests = root / "tests"
    paths = sorted(path for path in tests.glob("test_replay_*.py") if path.is_file())
    nested = tests / "replay"
    if nested.is_dir():
        paths.extend(sorted(path for path in nested.rglob("test_*.py") if path.is_file()))
    unique: list[Path] = []
    seen: set[Path] = set()
    for path in paths:
        resolved = path.resolve()
        if resolved in seen:
            continue
        seen.add(resolved)
        unique.append(path)
    return unique


def harness_command(
    out: Path,
    *,
    spec_lookup: SpecLookup | None = None,
) -> tuple[str | None, list[str] | None]:
    """The ``test-all`` command, or a skip message when the harness is absent."""
    lookup = spec_lookup or importlib.util.find_spec
    if lookup("telemetry.replay.harness") is None:
        return (
            "skip: telemetry.replay.harness is not available; "
            "not running python -m telemetry.replay test-all",
            None,
        )
    if lookup("telemetry.replay.__main__") is None:
        return (
            "skip: python -m telemetry.replay is not available; not running test-all",
            None,
        )
    return None, [sys.executable, "-m", "telemetry.replay", "test-all", "--out", str(out)]


def _load_suite(paths: Sequence[Path], root: Path) -> unittest.TestSuite:
    loader = unittest.TestLoader()
    suite = unittest.TestSuite()
    for path in paths:
        relative = path.resolve().relative_to(root.resolve()).with_suffix("")
        module_name = "replay_tier_" + "_".join(relative.parts)
        spec = importlib.util.spec_from_file_location(module_name, path)
        if spec is None or spec.loader is None:
            raise RuntimeError(f"cannot load {path}")
        module = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = module
        try:
            spec.loader.exec_module(module)
            suite.addTests(loader.loadTestsFromModule(module))
        finally:
            sys.modules.pop(module_name, None)
    return suite


def _print_counts(ran: int, failed: int, errors: int, skipped: int) -> None:
    passed = ran - failed - errors - skipped
    print(f"Ran {ran}")
    print(f"passed {passed}")
    print(f"failed {failed}")
    print(f"errors {errors}")
    print(f"skipped {skipped}")


def _subprocess(command: list[str]) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(command, cwd=str(REPO), check=False)


def run_tier(
    argv: Sequence[str] | None = None,
    *,
    runner: Callable[[list[str]], subprocess.CompletedProcess[bytes]] | None = None,
    spec_lookup: SpecLookup | None = None,
) -> int:
    """Run the slow tier. Restores the two env vars it sets."""
    import os

    parser = argparse.ArgumentParser(description="Slow replay test tier. No production database.")
    parser.add_argument("--root", type=Path, default=REPO, help="Repository root that contains tests/.")
    parser.add_argument(
        "--harness-out",
        type=Path,
        default=None,
        help="Also run python -m telemetry.replay test-all --out DIR when the harness exists.",
    )
    args = parser.parse_args(list(argv) if argv is not None else None)
    previous = {
        "F1_RADIO_PLANNER": os.environ.get("F1_RADIO_PLANNER"),
        "F1_REPLAY_SLOW": os.environ.get("F1_REPLAY_SLOW"),
    }
    os.environ["F1_RADIO_PLANNER"] = "rules"
    os.environ["F1_REPLAY_SLOW"] = "1"
    try:
        try:
            require_isolated_db()
        except ReplaySafetyError as exc:
            print(exc)
            return 1
        root = args.root
        paths = replay_test_paths(root)
        if not paths:
            print("no replay tests found")
            _print_counts(0, 0, 1, 0)
            return 1
        print("replay tests: " + ", ".join(str(path.relative_to(root)) for path in paths))
        try:
            suite = _load_suite(paths, root)
        except Exception as exc:
            print(f"error loading replay tests: {exc}")
            _print_counts(0, 0, 1, 0)
            return 1
        result = unittest.TextTestRunner(verbosity=1, stream=sys.stderr).run(suite)
        failed = len(result.failures)
        errors = len(result.errors)
        skipped = len(result.skipped)
        _print_counts(result.testsRun, failed, errors, skipped)
        status = 0 if result.wasSuccessful() else 1
        if args.harness_out is not None:
            reason, command = harness_command(args.harness_out, spec_lookup=spec_lookup)
            if reason:
                print(reason)
            elif command is not None:
                completed = (runner or _subprocess)(command)
                if completed.returncode != 0:
                    print(f"python -m telemetry.replay test-all exited {completed.returncode}")
                    status = completed.returncode or 1
        return status
    finally:
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def main(argv: Sequence[str] | None = None) -> int:
    return run_tier(argv)


if __name__ == "__main__":
    sys.exit(main())
