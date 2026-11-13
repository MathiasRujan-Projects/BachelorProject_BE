"""Developer CLI for UDP replay: list, run, reconstruct, and the harness commands."""
from __future__ import annotations

import io
import json
import os
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import types
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from telemetry.parser import HEADER_FORMAT  # noqa: E402
from telemetry.replay import __main__ as cli  # noqa: E402
from telemetry.replay.contract import (  # noqa: E402
    CAPTURE_FILENAME,
    HARNESS_MODULE,
    LIVE_UDP_PORT,
    AssertionResult,
    CaptureMetadata,
    CaptureRecord,
    Fidelity,
    ReplayReport,
    Scenario,
    write_header,
    write_record,
)
from telemetry.replay.player import ReplayPlayer  # noqa: E402

UID = 424242


def _payload(packet_id: int, uid: int = UID, session_time: float = 1.0) -> bytes:
    return struct.pack(HEADER_FORMAT, 2026, 26, 0, 0, 0, packet_id, uid, session_time, 0, 0, 0, 0)


def _capture(path: Path, payloads: list[bytes]) -> None:
    counts: dict[int, int] = {}
    for payload in payloads:
        counts[payload[6]] = counts.get(payload[6], 0) + 1
    metadata = CaptureMetadata(
        created_utc="2026-11-13T20:45:00Z",
        host="127.0.0.1",
        port=20778,
        fidelity=Fidelity.RECONSTRUCTED_UDP,
        packet_format=2026,
        game_year=26,
        session_uids=(UID,),
        packet_id_counts=counts,
        record_count=len(payloads),
        notes="synthetic test data, not a live capture",
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as handle:
        write_header(handle, metadata)
        for index, payload in enumerate(payloads):
            write_record(handle, CaptureRecord(index, index, "127.0.0.1", 1, payload))


def _report(*, passed: bool = True, severity: str = "info", scenario_id: str = "demo") -> ReplayReport:
    return ReplayReport(
        scenario_id=scenario_id,
        fidelity=Fidelity.PROCESSED,
        code_sha="abc",
        started_unix_ns=1,
        duration_s=0.1,
        packets_sent=0,
        packets_parsed=0,
        assertions=(AssertionResult("demo_check", passed, "checked", severity),),
    )


def _scenario_file(folder: Path, scenario_id: str = "demo", tags: tuple[str, ...] = ("pit",)) -> Path:
    scenario = Scenario(
        id=scenario_id,
        description="Synthetic CLI scenario.",
        fidelity=Fidelity.PROCESSED,
        source_path="tests/fixtures/demo.json",
        pace="flat",
        speed=1.0,
        session_uid=UID,
        track="Austria",
        tags=tags,
    )
    path = folder / f"{scenario_id}.json"
    path.write_text(scenario.to_json(), encoding="utf-8")
    return path


def _invoke(argv: list[str]) -> tuple[int, str, str]:
    stdout = io.StringIO()
    stderr = io.StringIO()
    with redirect_stdout(stdout), redirect_stderr(stderr):
        code = cli.main(argv)
    return code, stdout.getvalue(), stderr.getvalue()


class ListAndRunTests(unittest.TestCase):
    def test_list_shows_recordings_and_scenarios(self) -> None:
        folder = Path(tempfile.mkdtemp(prefix="replay-cli-list-"))
        capture = folder / "20261113_204500_424242" / CAPTURE_FILENAME
        _capture(capture, [_payload(1), _payload(2)])
        scenarios = folder / "scenarios"
        scenarios.mkdir()
        _scenario_file(scenarios, "austria_pit", ("pit", "red_flag"))
        with mock.patch.object(cli, "SCENARIO_DIR", scenarios):
            code, out, err = _invoke(["list", "--dir", str(folder)])
        self.assertEqual(code, 0, err)
        self.assertIn("id=20261113_204500_424242", out)
        self.assertIn("fidelity=reconstructed_udp", out)
        self.assertIn("synthetic=true", out)
        self.assertIn("packet_ids=1:1,2:1", out)
        self.assertIn(f"session_uids={UID}", out)
        self.assertIn("id=austria_pit", out)
        self.assertIn("track=Austria", out)
        self.assertIn("tags=pit,red_flag", out)
        self.assertIn("synthetic=false", out)

    def test_list_missing_explicit_directory_is_a_usage_error(self) -> None:
        code, _out, err = _invoke(["list", "--dir", str(Path(tempfile.mkdtemp()) / "missing")])
        self.assertEqual(code, 2)
        self.assertIn("not found", err)

    def test_run_sends_to_loopback_and_writes_a_summary(self) -> None:
        folder = Path(tempfile.mkdtemp(prefix="replay-cli-run-"))
        capture = folder / "session" / CAPTURE_FILENAME
        payloads = [_payload(1, session_time=1.0), _payload(2, session_time=2.0)]
        _capture(capture, payloads)
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.settimeout(1.0)
        report = folder / "report"
        try:
            code, out, err = _invoke(
                [
                    "run",
                    "--recording",
                    str(capture),
                    "--host",
                    "127.0.0.1",
                    "--port",
                    str(port),
                    "--speed",
                    "max",
                    "--pace",
                    "flat",
                    "--report-dir",
                    str(report),
                ]
            )
            received = [sock.recvfrom(65535)[0] for _ in payloads]
        finally:
            sock.close()
        self.assertEqual(code, 0, err)
        self.assertEqual(received, payloads)
        self.assertIn("replay", out)
        self.assertIn("sent=2", out)
        summary = json.loads((report / "summary.json").read_text(encoding="utf-8"))
        self.assertEqual(summary["sent"], 2)
        self.assertEqual(summary["malformed"], 0)

    def test_run_finds_a_session_directory(self) -> None:
        root = Path(tempfile.mkdtemp(prefix="replay-cli-session-"))
        capture = root / "20261113_204500_424242" / CAPTURE_FILENAME
        payload = _payload(1)
        _capture(capture, [payload])
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.settimeout(1.0)
        previous = os.environ.get("F1_RECORDINGS_DIR")
        os.environ["F1_RECORDINGS_DIR"] = str(root)
        try:
            code, out, err = _invoke(
                ["run", "--session", str(UID), "--port", str(port), "--speed", "max"]
            )
            received = sock.recvfrom(65535)[0]
        finally:
            sock.close()
            if previous is None:
                os.environ.pop("F1_RECORDINGS_DIR", None)
            else:
                os.environ["F1_RECORDINGS_DIR"] = previous
        self.assertEqual(code, 0, err)
        self.assertEqual(received, payload)
        self.assertIn("sent=1", out)

    def test_live_port_and_remote_host_are_refused(self) -> None:
        code, _out, err = _invoke(["run", "--recording", "missing.f1udp"])
        self.assertEqual(code, 2)
        self.assertIn(str(LIVE_UDP_PORT), err)
        self.assertIn("game", err.lower())
        self.assertIn("--allow-live-port", err)
        code, _out, err = _invoke(
            ["run", "--recording", "missing.f1udp", "--host", "8.8.8.8", "--port", "19999"]
        )
        self.assertEqual(code, 2)
        self.assertIn("non-loopback", err)
        self.assertIn("does not send", err)

    def test_bad_speed_and_repeat_are_usage_errors(self) -> None:
        folder = Path(tempfile.mkdtemp(prefix="replay-cli-usage-"))
        capture = folder / CAPTURE_FILENAME
        _capture(capture, [_payload(1)])
        code, _out, err = _invoke(
            ["run", "--recording", str(capture), "--port", "19999", "--speed", "nope"]
        )
        self.assertEqual(code, 2)
        self.assertIn("speed", err)
        code, _out, err = _invoke(
            ["run", "--recording", str(capture), "--port", "19999", "--repeat", "0"]
        )
        self.assertEqual(code, 2)
        self.assertIn("repeat", err)

    def test_reconstruct_command_labels_the_file(self) -> None:
        folder = Path(tempfile.mkdtemp(prefix="replay-cli-rebuild-"))
        source = folder / "rows.json"
        source.write_text(
            json.dumps(
                {
                    "packet_format": 2026,
                    "rows": [
                        {
                            "kind": "session",
                            "session_time": 1.0,
                            "weather": 1,
                            "session_type": 15,
                            "total_laps": 10,
                            "track_length": 4318,
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        out = folder / "out.f1udp"
        code, stdout, err = _invoke(
            [
                "reconstruct",
                "--input",
                str(source),
                "--out",
                str(out),
                "--session-uid",
                str(UID),
                "--track",
                "Austria",
            ]
        )
        self.assertEqual(code, 0, err)
        self.assertIn("synthetic=true", stdout)
        self.assertIn("RECONSTRUCTED_UDP", stdout)
        self.assertIn("zero", stdout)
        self.assertTrue(out.is_file())

    def test_reconstruct_export_directory_and_a_missing_column(self) -> None:
        folder = Path(tempfile.mkdtemp(prefix="replay-cli-export-"))
        schema = {
            "tables": [
                {
                    "name": "race_state",
                    "columns": [
                        {"name": "session_uid"},
                        {"name": "session_time"},
                        {"name": "frame_id"},
                        {"name": "vehicle_idx"},
                    ],
                }
            ]
        }
        (folder / "schema.json").write_text(json.dumps(schema), encoding="utf-8")
        (folder / "processed.jsonl").write_text(
            json.dumps(
                {
                    "table": "race_state",
                    "row": {
                        "session_uid": 1,
                        "session_time": 1.0,
                        "frame_id": 1,
                        "vehicle_idx": 0,
                        "lap_number": 2,
                    },
                }
            )
            + "\n",
            encoding="utf-8",
        )
        code, _out, err = _invoke(
            ["reconstruct", "--input", str(folder), "--out", str(folder / "out.f1udp")]
        )
        self.assertEqual(code, 2)
        self.assertIn("lap_number", err)
        self.assertIn("missing columns", err)


class HarnessCommandTests(unittest.TestCase):
    def tearDown(self) -> None:
        sys.modules.pop(HARNESS_MODULE, None)

    def test_missing_harness_exits_2(self) -> None:
        sys.modules[HARNESS_MODULE] = None  # type: ignore[assignment]
        for argv in (
            ["test", "--scenario", "demo"],
            ["test-all"],
            ["compare", "a.json", "b.json"],
        ):
            with self.subTest(argv=argv):
                code, _out, err = _invoke(argv)
                self.assertEqual(code, 2)
                self.assertIn("telemetry.replay.harness is not available", err)

    def test_scenario_pass_fail_and_id_lookup(self) -> None:
        folder = Path(tempfile.mkdtemp(prefix="replay-cli-harness-"))
        scenario_path = _scenario_file(folder)
        out = folder / "out"
        seen: dict[str, object] = {}

        def run_scenario(scenario: Scenario, out_dir: str | Path) -> ReplayReport:
            seen["id"] = scenario.id
            seen["out"] = Path(out_dir)
            Path(out_dir).mkdir(parents=True, exist_ok=True)
            report = _report(passed=True, severity="info", scenario_id=scenario.id)
            (Path(out_dir) / "report.json").write_text(report.to_json(), encoding="utf-8")
            return report

        module = self._install(run_scenario=run_scenario)
        with mock.patch.object(cli, "SCENARIO_DIR", folder):
            code, out_text, err = _invoke(["test", "--scenario", "demo", "--out", str(out)])
        self.assertEqual(code, 0, err)
        self.assertEqual(seen["id"], "demo")
        self.assertIn("result=pass", out_text)
        self.assertTrue((out / "report.json").is_file())

        def fail(scenario: Scenario, out_dir: str | Path) -> ReplayReport:
            return _report(passed=False, severity="fail", scenario_id=scenario.id)

        module.run_scenario = fail
        code, out_text, err = _invoke(["test", "--scenario", str(scenario_path), "--out", str(out / "fail")])
        self.assertEqual(code, 1, err)
        self.assertIn("result=fail", out_text)

    def test_test_all_passes_tags_and_fails_on_a_bad_assertion(self) -> None:
        folder = Path(tempfile.mkdtemp(prefix="replay-cli-all-"))
        _scenario_file(folder)
        seen: dict[str, object] = {}

        def run_all(directory: str | Path, out_dir: str | Path, tags: list[str] | None = None) -> list[ReplayReport]:
            seen["dir"] = Path(directory)
            seen["tags"] = tags
            return [_report(passed=False, severity="fail")]

        self._install(run_all=run_all)
        code, out_text, err = _invoke(
            ["test-all", "--dir", str(folder), "--tags", "pit,red_flag", "--out", str(folder / "out")]
        )
        self.assertEqual(code, 1, err)
        self.assertEqual(seen["tags"], ["pit", "red_flag"])
        self.assertEqual(seen["dir"], folder)
        self.assertIn("failed=true", out_text)
        code, _out, err = _invoke(["test-all", "--dir", str(folder), "--tags", ""])
        self.assertEqual(seen["tags"], [])
        self.assertEqual(code, 1, err)

    def test_compare_exit_codes(self) -> None:
        folder = Path(tempfile.mkdtemp(prefix="replay-cli-compare-"))
        baseline = folder / "baseline.json"
        new = folder / "new.json"
        baseline.write_text(_report().to_json(), encoding="utf-8")
        new.write_text(_report().to_json(), encoding="utf-8")
        results = {
            "clean": {
                "regression": [],
                "unexpected_difference": [],
                "expected_improvement": ["packets_sent"],
            },
            "regression": {
                "regression": ["duration_s"],
                "unexpected_difference": [],
                "expected_improvement": [],
            },
            "unexpected": {
                "regression": [],
                "unexpected_difference": ["latency_ms"],
                "expected_improvement": [],
            },
        }
        mode = {"name": "clean"}

        def compare(baseline_report: ReplayReport, new_report: ReplayReport, expectations: list[str] | None = None) -> dict[str, object]:
            self.assertEqual(baseline_report.scenario_id, "demo")
            self.assertEqual(new_report.scenario_id, "demo")
            if expectations is not None:
                mode["expect"] = list(expectations)
            return results[str(mode["name"])]

        self._install(compare=compare)
        code, out, err = _invoke(["compare", str(baseline), str(new), "--expect", "packets_sent"])
        self.assertEqual(code, 0, err)
        self.assertIn("expected_improvement", out)
        self.assertEqual(mode["expect"], ["packets_sent"])
        mode["name"] = "regression"
        code, out, err = _invoke(["compare", str(baseline), str(new)])
        self.assertEqual(code, 1, err)
        self.assertIn("duration_s", out)
        mode["name"] = "unexpected"
        code, _out, err = _invoke(["compare", str(baseline), str(new)])
        self.assertEqual(code, 1, err)

    def test_keys_and_sigusr1_toggle_pause(self) -> None:
        player = ReplayPlayer("missing.f1udp", host="127.0.0.1", port=19999)
        self.assertEqual(cli.apply_key(player, "p"), "paused")
        self.assertTrue(player.is_paused)
        self.assertEqual(cli.apply_key(player, "r"), "resumed")
        self.assertFalse(player.is_paused)
        self.assertEqual(cli.apply_key(player, "q"), "stop")
        self.assertTrue(player.is_stopped)
        player.resume()
        player._stop.clear()
        if not hasattr(signal, "SIGUSR1"):
            self.skipTest("SIGUSR1 is not available")
        previous = signal.getsignal(signal.SIGUSR1)
        signal.signal(signal.SIGUSR1, lambda _signum, _frame: cli.toggle_pause(player))
        try:
            os.kill(os.getpid(), signal.SIGUSR1)
            self.assertTrue(player.is_paused)
            os.kill(os.getpid(), signal.SIGUSR1)
            self.assertFalse(player.is_paused)
        finally:
            signal.signal(signal.SIGUSR1, previous)

    def _install(self, **functions: object) -> types.ModuleType:
        module = types.ModuleType(HARNESS_MODULE)

        def missing(*_args: object, **_kwargs: object) -> None:
            raise AssertionError("harness function was not stubbed")

        module.run_scenario = functions.get("run_scenario", missing)  # type: ignore[attr-defined]
        module.run_all = functions.get("run_all", missing)  # type: ignore[attr-defined]
        module.compare = functions.get("compare", missing)  # type: ignore[attr-defined]
        sys.modules[HARNESS_MODULE] = module
        return module


class ShimTests(unittest.TestCase):
    def test_replay_py_and_module_list(self) -> None:
        empty = Path(tempfile.mkdtemp(prefix="replay-cli-shim-"))
        module = subprocess.run(
            [sys.executable, "-m", "telemetry.replay", "list", "--dir", str(empty)],
            cwd=BACKEND,
            capture_output=True,
            text=True,
            check=False,
        )
        shim = subprocess.run(
            [sys.executable, str(BACKEND / "replay.py"), "list", "--dir", str(empty)],
            cwd=BACKEND,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(module.returncode, 0, module.stderr)
        self.assertEqual(shim.returncode, 0, shim.stderr)
        self.assertIn("recordings", module.stdout)
        self.assertIn("scenarios", shim.stdout)


if __name__ == "__main__":
    unittest.main()
