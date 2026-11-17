#!/usr/bin/env python3
"""Run the injected-delay voice pipeline benchmark at two git refs and print a comparison table."""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BENCHMARK_REL = Path("telemetry/engineer_v2/voice_pipeline_benchmark.py")


def _run_in_repo(repo: Path, *, samples: int) -> dict:
    env = dict(**__import__("os").environ)
    env["PYTHONPATH"] = str(repo)
    proc = subprocess.run(
        [sys.executable, "-m", "telemetry.engineer_v2.voice_pipeline_benchmark", "--json", f"--samples={samples}"],
        cwd=repo,
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )
    return json.loads(proc.stdout)


def _sync_benchmark_into(worktree: Path) -> None:
    target = worktree / BENCHMARK_REL
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(ROOT / BENCHMARK_REL, target)


def _line(label: str, report: dict) -> None:
    print(f"\n=== {label} @ {report.get('git_sha', '?')[:12]} ===")
    for path in ("quick", "llm"):
        s = report[path]["summary"]
        print(
            f"  {path}: ack_p50={s.get('ack_first_p50_ms')} "
            f"answer_first_p50={s.get('answer_first_p50_ms')} "
            f"answer_p50={s['answer_p50_ms']:.1f} answer_p95={s['answer_p95_ms']:.1f}"
        )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--before", default="54c1c59", help="git ref for pre-PR code (worktree or fetch)")
    parser.add_argument("--samples", type=int, default=41)
    parser.add_argument("--worktree", type=Path, default=Path("/tmp/dry-ref-54c1"))
    args = parser.parse_args()

    after = _run_in_repo(ROOT, samples=args.samples)
    _line("after (HEAD)", after)

    wt = args.worktree
    if not (wt / ".git").exists() and not (wt / "telemetry").exists():
        subprocess.run(["git", "fetch", "origin", args.before], cwd=ROOT, check=True)
        subprocess.run(["git", "worktree", "add", str(wt), args.before], cwd=ROOT, check=True)
    _sync_benchmark_into(wt)
    before = _run_in_repo(wt, samples=args.samples)
    _line(f"before ({args.before})", before)

    print("\n| path | metric | before | after |")
    print("|------|--------|--------|-------|")
    for path in ("quick", "llm"):
        b = before[path]["summary"]
        a = after[path]["summary"]
        for metric in ("ack_first_p50_ms", "answer_first_p50_ms", "answer_p50_ms", "answer_p95_ms"):
            print(f"| {path} | {metric} | {b.get(metric)} | {a.get(metric)} |")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())