"""Developer CLI for UDP replay.

``python -m telemetry.replay <cmd>`` and ``python replay.py <cmd>`` both call
:func:`main`.

Commands:

* ``list`` shows captures and scenario files.
* ``run`` sends a capture. Port 20777 is refused unless ``--allow-live-port``
  is set, because a running game may be using that port.
* ``reconstruct`` writes a synthetic ``.f1udp`` file from processed rows.
* ``test``, ``test-all`` and ``compare`` call ``telemetry.replay.harness``
  lazily. If that module is missing they exit 2.

Exit codes: 0 when the command succeeded, 1 when an assertion failed or a
comparison regressed, 2 on a usage or configuration error.
"""
from __future__ import annotations

import argparse
import importlib
import json
import os
import select
import signal
import sys
import time
from pathlib import Path
from typing import Any, Callable, Sequence

from telemetry.replay.contract import (
    CAPTURE_FILENAME,
    HARNESS_MODULE,
    LIVE_UDP_PORT,
    PACE_SESSION_TIME,
    PACES,
    RECORDINGS_ROOT,
    SEVERITY_FAIL,
    ReplayContractError,
    ReplayReport,
    ReplaySafetyError,
    Scenario,
    assert_safe_target,
    read_header,
)
from telemetry.replay.player import (
    DEFAULT_HOST,
    ReplayPlayer,
    format_progress,
    format_summary,
    parse_speed,
)
from telemetry.replay.export_db import ExportError
from telemetry.replay.reconstruct import ReconstructError, reconstruct_capture

REPO_ROOT = Path(__file__).resolve().parents[2]
SCENARIO_DIR = REPO_ROOT / "tests" / "replay" / "scenarios"


def apply_key(player: ReplayPlayer, key: str) -> str:
    """Map one stdin key. ``p`` pauses, ``r`` resumes, ``q`` stops."""
    if key in ("p", "P"):
        player.pause()
        return "paused"
    if key in ("r", "R"):
        player.resume()
        return "resumed"
    if key in ("q", "Q"):
        player.stop()
        return "stop"
    return ""


def toggle_pause(player: ReplayPlayer) -> None:
    """SIGUSR1 handler body: pause if playing, resume if paused."""
    if player.is_paused:
        player.resume()
    else:
        player.pause()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m telemetry.replay",
        description=(
            "Replay a .f1udp capture, list recordings, or build a synthetic "
            "reconstructed capture from processed rows."
        ),
    )
    commands = parser.add_subparsers(dest="command", required=True)

    listing = commands.add_parser("list", help="list recordings and scenarios")
    listing.add_argument(
        "--dir",
        dest="directory",
        default=None,
        help="recordings directory (default: F1_RECORDINGS_DIR or recordings/)",
    )

    run = commands.add_parser("run", help="send a capture to a UDP port")
    target = run.add_mutually_exclusive_group(required=True)
    target.add_argument("--recording", help="path to a capture.f1udp file or its directory")
    target.add_argument("--session", help="recording directory name or session uid")
    run.add_argument("--host", default=DEFAULT_HOST)
    run.add_argument("--port", type=int, default=LIVE_UDP_PORT)
    run.add_argument(
        "--allow-live-port",
        action="store_true",
        help=(
            f"allow sending to port {LIVE_UDP_PORT}. A running game may be using that port; "
            "without this flag the send is refused."
        ),
    )
    run.add_argument("--speed", default="1", help="1, 2, 5, 10, any positive float, or max")
    run.add_argument(
        "--pace",
        choices=PACES,
        default=PACE_SESSION_TIME,
        help="session_time (default; falls back to as_received), as_received, or flat",
    )
    run.add_argument("--repeat", type=int, default=1)
    run.add_argument("--report-dir", default=None, help="write summary.json here")

    rebuild = commands.add_parser(
        "reconstruct",
        help="build a synthetic RECONSTRUCTED_UDP capture from processed rows",
    )
    rebuild.add_argument(
        "--input",
        required=True,
        help=(
            "JSON, JSONL, or an export_db directory. "
            "processed.jsonl needs schema.json beside it."
        ),
    )
    rebuild.add_argument("--out", required=True, help="output .f1udp path (not overwritten)")
    rebuild.add_argument("--session-uid", type=int, default=None)
    rebuild.add_argument("--track", default=None, help="track id or name used when the row omits track_id")

    test = commands.add_parser("test", help="run one harness scenario")
    test.add_argument("--scenario", required=True, help="scenario JSON path or id")
    test.add_argument("--out", default=None, help="directory for report.json")

    test_all = commands.add_parser("test-all", help="run harness scenarios in a directory")
    test_all.add_argument("--dir", dest="directory", default=None)
    test_all.add_argument("--tags", default=None, help="comma-separated tags; empty string runs nothing")
    test_all.add_argument("--out", default=None)

    compare = commands.add_parser("compare", help="compare two harness reports")
    compare.add_argument("baseline", help="baseline report.json")
    compare.add_argument("new", help="new report.json")
    compare.add_argument(
        "--expect",
        action="append",
        default=None,
        help="dotted path to treat as an expected improvement (repeatable)",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(list(argv) if argv is not None else None)
    except SystemExit as exc:
        code = exc.code
        if code is None:
            return 0
        return int(code)
    command = args.command
    if command == "list":
        return _cmd_list(args.directory)
    if command == "run":
        return _cmd_run(args)
    if command == "reconstruct":
        return _cmd_reconstruct(args)
    if command == "test":
        return _cmd_test(args)
    if command == "test-all":
        return _cmd_test_all(args)
    if command == "compare":
        return _cmd_compare(args)
    print(f"unknown command {command}", file=sys.stderr)
    return 2


def _cmd_list(directory: str | None) -> int:
    root, required = _recordings_root(directory)
    if not root.is_dir():
        if required:
            print(f"recordings directory not found: {root}", file=sys.stderr)
            return 2
        print(f"recordings: none ({root} does not exist)")
    else:
        captures = _capture_files(root)
        print(f"recordings ({root}): {len(captures)}")
        if not captures:
            print("  (no capture.f1udp files)")
        for path in captures:
            print("  " + _format_recording(path))
    scenario_dir = SCENARIO_DIR
    print(f"scenarios ({scenario_dir}):")
    if not scenario_dir.is_dir():
        print("  (no scenario directory)")
        return 0
    found = False
    for path in sorted(scenario_dir.glob("*.json")):
        found = True
        print("  " + _format_scenario(path))
    if not found:
        print("  (no scenario files)")
    return 0


def _cmd_run(args: argparse.Namespace) -> int:
    try:
        speed = parse_speed(args.speed)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    if isinstance(args.repeat, bool) or args.repeat < 1:
        print("repeat must be an integer >= 1", file=sys.stderr)
        return 2
    try:
        assert_safe_target(args.host, int(args.port), bool(args.allow_live_port), allow_remote=False)
    except ReplaySafetyError as exc:
        print(_safety_message(exc), file=sys.stderr)
        return 2
    except ReplayContractError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    root, _required = _recordings_root(None)
    try:
        recording = _resolve_recording(args.recording, args.session, root)
    except _Usage as exc:
        print(str(exc), file=sys.stderr)
        return 2
    player = ReplayPlayer(
        recording,
        host=args.host,
        port=args.port,
        allow_live_port=bool(args.allow_live_port),
        speed=speed,
        pace=args.pace,
        repeat=args.repeat,
        on_progress=_progress_printer(),
    )
    previous = _install_usr1(player)
    keys = _start_key_thread(player)
    try:
        try:
            summary = player.run()
        except ReplaySafetyError as exc:
            print(_safety_message(exc), file=sys.stderr)
            return 2
        except ReplayContractError as exc:
            print(f"invalid recording: {exc}", file=sys.stderr)
            return 2
        except OSError as exc:
            print(f"recording error: {exc}", file=sys.stderr)
            return 2
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 2
    finally:
        player.stop()
        if previous is not None and hasattr(signal, "SIGUSR1"):
            signal.signal(signal.SIGUSR1, previous)
        if keys is not None:
            keys.join(timeout=0.5)
    if summary.get("interrupted"):
        print("stopped after interrupt")
    print(format_summary(summary))
    if args.report_dir:
        try:
            destination = _write_summary(args.report_dir, summary)
        except OSError as exc:
            print(f"could not write the report: {exc}", file=sys.stderr)
            return 2
        print(f"summary: {destination}")
    return 0


def _cmd_reconstruct(args: argparse.Namespace) -> int:
    try:
        metadata = reconstruct_capture(
            args.input,
            args.out,
            session_uid=args.session_uid,
            track=args.track,
        )
    except (ReconstructError, ReplayContractError, ExportError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(
        f"wrote {metadata.record_count} synthetic packets to {args.out} "
        f"fidelity={metadata.fidelity.value} synthetic={str(metadata.synthetic).lower()}"
    )
    print(f"notes: {metadata.notes}")
    return 0


def _cmd_test(args: argparse.Namespace) -> int:
    harness = load_harness()
    if harness is None:
        return 2
    try:
        scenario = _resolve_scenario(args.scenario, SCENARIO_DIR)
    except (OSError, ReplayContractError, _Usage) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    out = Path(args.out) if args.out else Path("replay-out") / scenario.id
    try:
        report = harness.run_scenario(scenario, out)
    except (OSError, ReplayContractError) as exc:
        print(f"scenario {scenario.id} failed to run: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"scenario {scenario.id} failed: {exc}", file=sys.stderr)
        return 1
    if not isinstance(report, ReplayReport):
        print("harness run_scenario did not return a ReplayReport", file=sys.stderr)
        return 2
    _print_report(report)
    return 1 if _report_failed(report) else 0


def _cmd_test_all(args: argparse.Namespace) -> int:
    harness = load_harness()
    if harness is None:
        return 2
    directory = Path(args.directory) if args.directory else SCENARIO_DIR
    if not directory.is_dir():
        print(f"scenario directory not found: {directory}", file=sys.stderr)
        return 2
    out = Path(args.out) if args.out else Path("replay-out")
    try:
        tags = _parse_tags(args.tags)
    except _Usage as exc:
        print(str(exc), file=sys.stderr)
        return 2
    try:
        reports = harness.run_all(directory, out, tags)
    except (OSError, ReplayContractError) as exc:
        print(f"test-all failed to run: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"test-all failed: {exc}", file=sys.stderr)
        return 1
    if not isinstance(reports, list):
        print("harness run_all did not return a list", file=sys.stderr)
        return 2
    failed = False
    counts = {"pass": 0, "fail": 0, "skip": 0}
    for report in reports:
        if not isinstance(report, ReplayReport):
            print("harness run_all returned a non-report", file=sys.stderr)
            return 2
        _print_report(report)
        counts[_result(report)] += 1
        failed = failed or _report_failed(report)
    print(
        f"scenarios: {len(reports)} pass={counts['pass']} fail={counts['fail']} "
        f"skip={counts['skip']} failed={str(failed).lower()}"
    )
    return 1 if failed else 0


def _cmd_compare(args: argparse.Namespace) -> int:
    harness = load_harness()
    if harness is None:
        return 2
    baseline = _read_report(args.baseline)
    new = _read_report(args.new)
    if baseline is None or new is None:
        return 2
    expectations = args.expect
    try:
        result = harness.compare(baseline, new, expectations)
    except ReplayContractError as exc:
        print(f"compare failed: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"compare failed: {exc}", file=sys.stderr)
        return 1
    if not isinstance(result, dict):
        print("harness compare did not return an object", file=sys.stderr)
        return 2
    for key in ("regression", "unexpected_difference", "expected_improvement"):
        if key not in result or not isinstance(result[key], list):
            print(f"harness compare result is missing {key}", file=sys.stderr)
            return 2
    print(json.dumps(result, indent=2, sort_keys=True))
    if result["regression"] or result["unexpected_difference"]:
        return 1
    return 0


def load_harness() -> Any | None:
    """Import ``telemetry.replay.harness``. None means the CLI should exit 2."""
    try:
        module = importlib.import_module(HARNESS_MODULE)
    except ImportError as exc:
        print(
            "telemetry.replay.harness is not available "
            f"({exc}). The test, test-all, and compare commands need that module. "
            "It is built separately from this CLI.",
            file=sys.stderr,
        )
        return None
    missing = [
        name
        for name in ("run_scenario", "run_all", "compare")
        if not callable(getattr(module, name, None))
    ]
    if missing:
        print(
            "telemetry.replay.harness is missing "
            + ", ".join(missing)
            + ".",
            file=sys.stderr,
        )
        return None
    return module


class _Usage(Exception):
    """A command-line or path error. The CLI exits 2."""


def _recordings_root(explicit: str | None) -> tuple[Path, bool]:
    if explicit is not None:
        return Path(explicit), True
    env = os.environ.get("F1_RECORDINGS_DIR")
    if env:
        return Path(env), True
    return Path(RECORDINGS_ROOT), False


def _capture_files(root: Path) -> list[Path]:
    direct = root / CAPTURE_FILENAME
    if direct.is_file():
        return [direct]
    return sorted(path for path in root.glob(f"*/{CAPTURE_FILENAME}") if path.is_file())


def _format_recording(path: Path) -> str:
    identity = path.parent.name
    size = path.stat().st_size
    try:
        with path.open("rb") as handle:
            metadata = read_header(handle)
    except (OSError, ReplayContractError) as exc:
        return f"id={identity} error={exc}"
    counts = ",".join(f"{packet_id}:{count}" for packet_id, count in sorted(metadata.packet_id_counts.items()))
    uids = ",".join(str(uid) for uid in metadata.session_uids) or "-"
    return (
        f"id={identity} fidelity={metadata.fidelity.value} "
        f"synthetic={str(metadata.synthetic).lower()} size={size} "
        f"packet_ids={counts or '-'} session_uids={uids} track=- tags=-"
    )


def _format_scenario(path: Path) -> str:
    size = path.stat().st_size
    try:
        scenario = Scenario.load(path)
    except (OSError, ReplayContractError) as exc:
        return f"id={path.stem} error={exc}"
    uids = "-" if scenario.session_uid is None else str(scenario.session_uid)
    track = scenario.track or "-"
    tags = ",".join(scenario.tags) or "-"
    return (
        f"id={scenario.id} fidelity={scenario.fidelity.value} "
        f"synthetic={str(scenario.synthetic).lower()} size={size} "
        f"packet_ids=- session_uids={uids} track={track} tags={tags}"
    )


def _resolve_recording(recording: str | None, session: str | None, root: Path) -> Path:
    if recording and session:
        raise _Usage("pass only one of --recording and --session")
    if recording:
        path = Path(recording)
        if path.is_dir():
            path = path / CAPTURE_FILENAME
        if not path.is_file():
            raise _Usage(f"recording not found: {recording}")
        return path
    if not session:
        raise _Usage("pass --recording or --session")
    if not root.is_dir():
        raise _Usage(f"recordings directory not found: {root}")
    matches: list[Path] = []
    direct = root / session
    if (direct / CAPTURE_FILENAME).is_file():
        matches.append(direct / CAPTURE_FILENAME)
    suffix = f"_{session}"
    for child in sorted(root.iterdir()):
        capture = child / CAPTURE_FILENAME
        if not child.is_dir() or not capture.is_file():
            continue
        if child == direct:
            continue
        if child.name == session or child.name.endswith(suffix):
            matches.append(capture)
    if not matches:
        raise _Usage(f"no recording named {session!r} under {root}")
    if len(matches) > 1:
        names = ", ".join(str(path.parent.name) for path in matches)
        raise _Usage(f"session {session!r} matches more than one recording: {names}")
    return matches[0]


def _resolve_scenario(spec: str, directory: Path) -> Scenario:
    path = Path(spec)
    if path.is_file():
        return Scenario.load(path)
    candidate = directory / f"{spec}.json"
    if candidate.is_file():
        return Scenario.load(candidate)
    raise _Usage(f"scenario not found: {spec}")


def _parse_tags(value: str | None) -> list[str] | None:
    if value is None:
        return None
    if value.strip() == "":
        return []
    tags = [part.strip() for part in value.split(",")]
    if any(part == "" for part in tags):
        raise _Usage("tags must not contain an empty entry")
    return tags


def _read_report(path: str) -> ReplayReport | None:
    try:
        return ReplayReport.from_json(Path(path).read_text(encoding="utf-8"))
    except (OSError, ReplayContractError) as exc:
        print(f"cannot read report {path}: {exc}", file=sys.stderr)
        return None


def _result(report: ReplayReport) -> str:
    """pass, fail or skip. A skip is not a failure and is never shown as pass."""
    if report.result == "skip":
        return "skip"
    return "fail" if _report_failed(report) else "pass"


def _report_failed(report: ReplayReport) -> bool:
    if report.result == "skip" and not report.exceptions:
        return False
    if report.exceptions:
        return True
    return any(item.severity == SEVERITY_FAIL and not item.passed for item in report.assertions)


def _print_report(report: ReplayReport) -> None:
    gaps = "; ".join(report.coverage_gaps)
    print(
        f"scenario={report.scenario_id} fidelity={report.fidelity.value} "
        f"synthetic={str(report.synthetic).lower()} "
        f"coverage={report.coverage or 'unknown'} "
        f"result={_result(report)}"
        + (f" gaps={gaps}" if gaps else "")
    )
    for item in report.assertions:
        print(f"  assertion {item.name} passed={str(item.passed).lower()} severity={item.severity}")


def _safety_message(exc: ReplaySafetyError) -> str:
    text = str(exc)
    if "non-loopback" in text:
        return text + " This CLI does not send to a non-loopback host."
    if str(LIVE_UDP_PORT) in text and "game" not in text.lower():
        return (
            text
            + f" A running game may be using port {LIVE_UDP_PORT}; "
            + "pass --allow-live-port to send there anyway."
        )
    return text


def _progress_printer() -> Callable[[Any], None]:
    state = {"last": 0.0}

    def on_progress(progress: Any) -> None:
        now = time.monotonic()
        finished = progress.total > 0 and progress.sent >= progress.total
        if progress.total > 32 and not finished and now - state["last"] < 0.25 and progress.sent > 1:
            return
        state["last"] = now
        print(format_progress(progress), flush=True)

    return on_progress


def _write_summary(directory: str, summary: dict[str, Any]) -> Path:
    path = Path(directory)
    path.mkdir(parents=True, exist_ok=True)
    destination = path / "summary.json"
    destination.write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return destination


def _install_usr1(player: ReplayPlayer) -> Any:
    if not hasattr(signal, "SIGUSR1"):
        return None
    previous = signal.getsignal(signal.SIGUSR1)

    def handler(signum: int, frame: object) -> None:
        toggle_pause(player)

    signal.signal(signal.SIGUSR1, handler)
    return previous


def _start_key_thread(player: ReplayPlayer) -> Any:
    if not sys.stdin.isatty():
        return None
    try:
        import termios
        import tty
    except ImportError:
        print("stdin is a terminal but termios is unavailable; key controls are off.", file=sys.stderr)
        return None
    import threading

    fd = sys.stdin.fileno()
    previous = termios.tcgetattr(fd)

    def loop() -> None:
        try:
            tty.setcbreak(fd)
            while not player.done.is_set():
                readable, _unused, _also = select.select([sys.stdin], [], [], 0.1)
                if not readable:
                    continue
                key = sys.stdin.read(1)
                action = apply_key(player, key)
                if action == "paused":
                    print("paused", flush=True)
                elif action == "resumed":
                    print("resumed", flush=True)
                elif action == "stop":
                    print("stopping", flush=True)
                    return
        finally:
            termios.tcsetattr(fd, termios.TCSADRAIN, previous)

    thread = threading.Thread(target=loop, name="replay-keys", daemon=True)
    thread.start()
    return thread


if __name__ == "__main__":
    sys.exit(main())
