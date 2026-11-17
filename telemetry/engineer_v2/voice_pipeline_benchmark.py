"""Measured voice pipeline benchmark (STT → route/tools/LLM → TTS) with injected externals.

Run from the repo root::

    python -m telemetry.engineer_v2.voice_pipeline_benchmark --json

Or compare SHAs::

    python scripts/run_voice_pipeline_benchmark.py --before 54c1c59

External services are replaced by fixed sleeps (STT, OpenAI classify/complete, ElevenLabs).
In-process code is real: ``LiveTurn``, ``run_tool_turn``, ``HoldingAck``, playback submit.

### Austria rainy session (16 Nov) — calibration targets

Observed ``speech_end_to_audio_ms`` aggregates (Mathias PC, not re-run here):

| Path | p50 | p95 |
|------|-----|-----|
| rules / quick | 6200 ms | 11100 ms |
| LLM / tools | 11100 ms | 14200 ms |

Stage logging was sparse on that drive; injected delays decompose totals as follows
(**assumptions**, tuned so *before* code at ``54c1c59`` reproduces the Austria p50/p95
with identical injections per sample index):

| Stage | Quick p50 | Quick p95 | LLM p50 | LLM p95 |
|-------|-----------|-----------|---------|---------|
| STT final | 1050 | 1750 | 1050 | 1750 |
| Intent route (OpenAI) | — | — | 420 | 680 |
| Tool exec (parallel) | 120 | 220 | 1650 | 2600 |
| LLM complete (1–2 rounds) | — | — | 3100 | 4200 |
| Rules / orchestration in-process | 180 | 320 | — | — |
| TTS first byte (ElevenLabs) | 620 | 1100 | 720 | 1250 |
| TTS remainder | 2450 | 4800 | 2280 | 3880 |

Samples: 41 indices with quantile ``i / (n - 1)`` lerping each stage between p50 and p95.
The same index uses the same injected delays for before and after runs; only code differs.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import threading
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Optional, Sequence

# Benchmark env (no paid APIs, no Postgres).
os.environ.setdefault("F1_RADIO_PLANNER", "rules")
os.environ.setdefault("F1_PG_ENABLED", "0")
os.environ.setdefault("F1_ENGINEER_V2_TRACE", "0")

from telemetry.engineer_v2.context import frame_inputs, load_mock_session  # noqa: E402
from telemetry.engineer_v2.tool_orchestrator import ToolRound  # noqa: E402
from telemetry.engineer_v2.turn import LiveTurn  # noqa: E402
from telemetry.engineer_v2.voice_orchestrator import talkback_tts_first_sentence  # noqa: E402
from telemetry.radio_delivery import library_voice_id  # noqa: E402

_QUICK_QUESTION = "How's the car behind?"
_LLM_QUESTION = "What's our pit window and tyre life looking like?"

_ACK_CLIP = {
    "text": "Copy, give me a second.",
    "clips": [{"message": "PHASE9_ACK_001"}],
}


def _lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * max(0.0, min(1.0, t))


def _percentile(values: Sequence[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    rank = max(0.0, min(1.0, pct / 100.0)) * (len(ordered) - 1)
    low = int(rank)
    high = min(low + 1, len(ordered) - 1)
    if low == high:
        return ordered[low]
    weight = rank - low
    return ordered[low] * (1 - weight) + ordered[high] * weight


@dataclass(frozen=True)
class StageDelaysMs:
    stt: float
    intent: float
    tools: float
    llm: float
    rules_orch: float
    tts_first_byte: float
    tts_remainder: float


@dataclass
class TurnMeasurement:
    sample: int
    path: str
    ack_first_audio_ms: Optional[float]
    answer_first_audio_ms: Optional[float]
    answer_audio_ms: float
    ack_played: bool


@dataclass
class PathSummary:
    path: str
    ack_first_p50_ms: Optional[float]
    answer_first_p50_ms: Optional[float]
    answer_p50_ms: float
    answer_p95_ms: float
    samples: int


def delays_for_sample(path: str, sample: int, *, total_samples: int = 41) -> StageDelaysMs:
    t = sample / max(1, total_samples - 1)
    if path == "quick":
        return StageDelaysMs(
            stt=_lerp(1050, 1750, t),
            intent=0.0,
            tools=_lerp(120, 220, t),
            llm=0.0,
            rules_orch=_lerp(180, 320, t),
            tts_first_byte=_lerp(620, 1100, t),
            tts_remainder=_lerp(2450, 4800, t),
        )
    return StageDelaysMs(
        stt=_lerp(1050, 1750, t),
        intent=_lerp(420, 680, t),
        tools=_lerp(1650, 2600, t),
        llm=_lerp(3100, 4200, t),
        rules_orch=0.0,
        tts_first_byte=_lerp(720, 1250, t),
        tts_remainder=_lerp(2280, 3880, t),
    )


class BenchmarkLlmController:
  """Two-round tool controller with injected OpenAI wall time (no network)."""

  def __init__(self, delays: StageDelaysMs) -> None:
      self._delays = delays
      self._round = 0

  def classify_intent(self, question: str, dialogue: Any = None) -> str:
      del question, dialogue
      time.sleep(self._delays.intent / 1000.0)
      return "TYRE_WEAR"

  def complete_round(
      self,
      messages: list[dict[str, Any]],
      tools: list[dict[str, Any]],
      *,
      timeout_s: float,
  ) -> ToolRound:
      del messages, tools, timeout_s
      self._round += 1
      if self._round == 1:
          time.sleep(self._delays.tools / 1000.0)
          time.sleep(self._delays.llm / 2000.0)
          return ToolRound(
              tool_calls=[
                  {"id": "c1", "name": "relevant_telemetry", "arguments": {}},
                  {"id": "c2", "name": "tyre_wear_forecast", "arguments": {}},
              ]
          )
      time.sleep(self._delays.llm / 2000.0)
      return ToolRound(content="Copy. Tyres are at forty percent. Pit window opens lap twenty-two.")


class InstrumentedPlayer:
    def __init__(self) -> None:
        self.started: list[Any] = []
        self.stopped: list[str] = []
        self.events: list[tuple[float, str, str]] = []

    def start(self, ticket: Any) -> None:
        self.started.append(ticket)
        kind = str(getattr(ticket, "kind", "") or "")
        eid = str(getattr(ticket, "event_id", "") or "")
        self.events.append((time.perf_counter(), kind, eid))

    def stop(self, event_id: str | None = None) -> None:
        self.stopped.append(str(event_id or ""))


class InjectedAnswerSynth:
    """Stand-in for ``/api/radio/speak`` buffering (ElevenLabs)."""

    def __init__(self, delays: StageDelaysMs) -> None:
        self.delays = delays
        self.first_byte_at: Optional[float] = None
        self.done_at: Optional[float] = None

    def __call__(self, text: str) -> bytes:
        del text
        t0 = time.perf_counter()
        first = self.delays.tts_first_byte / 1000.0
        rest = self.delays.tts_remainder / 1000.0
        if talkback_tts_first_sentence():
            time.sleep(first)
            self.first_byte_at = time.perf_counter()
            time.sleep(rest)
        else:
            time.sleep(first + rest)
            self.first_byte_at = t0 + first
        self.done_at = time.perf_counter()
        return b"fake-wav"


def _frame():
    frames = load_mock_session()["frames"]
    telemetry, brief, shadow = frame_inputs(frames[2])
    return dict(telemetry), dict(brief), shadow


def _tool_sleep(delays: StageDelaysMs) -> None:
    if delays.tools > 0:
        time.sleep(delays.tools / 1000.0)


class RulesSleepController:
    """Wrap rules-fast orchestration with injected tool-slot time on quick path."""

    def __init__(self, delays: StageDelaysMs) -> None:
        self._delays = delays

    def classify_intent(self, question: str, dialogue: Any = None) -> str:
        from telemetry.engineer_v2.llm import FakeLlm

        time.sleep(self._delays.rules_orch / 1000.0)
        return FakeLlm().classify_intent(question, dialogue)

    def complete_round(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        *,
        timeout_s: float,
    ) -> ToolRound:
        del messages, tools, timeout_s
        _tool_sleep(self._delays)
        return ToolRound()


def measure_live_turn(
    path: str,
    sample: int,
    *,
    root: Optional[Path] = None,
) -> TurnMeasurement:
    delays = delays_for_sample(path, sample)
    telemetry, brief, _shadow = _frame()
    player = InstrumentedPlayer()
    synth = InjectedAnswerSynth(delays)
    tmp = tempfile.TemporaryDirectory(dir=root)
    base = Path(tmp.name)
    feed = base / "messages.json"
    bus = base / "owner.json"
    claims = base / "claims.json"
    log = base / "delivery.jsonl"
    memory = base / "memory"

    if path == "llm":
        controller: Any = BenchmarkLlmController(delays)
        question = _LLM_QUESTION
        rules_fast = "0"
    else:
        controller = RulesSleepController(delays)
        question = _QUICK_QUESTION
        rules_fast = "1"

    saved: dict[str, Optional[str]] = {}
    patch = {
        "ELEVENLABS_API_KEY": "test-key-not-a-real-credential",
        "ELEVENLABS_VOICE_ID": library_voice_id(),
        "F1_ENGINEER_V2_LLM": None,
        "F1_ENGINEER_V2_TOOLS": "1",
        "F1_ENGINEER_V2_RULES_FAST": rules_fast,
    }
    for key, value in patch.items():
        saved[key] = os.environ.get(key)
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value

    speech_end = time.perf_counter()
    from unittest import mock

    from telemetry.voice_talkback import fast_path as _fast_path

    _orig_fast = _fast_path.try_rules_fast_answer

    def _sleep_after_fast(*args: Any, **kwargs: Any) -> Any:
        result = _orig_fast(*args, **kwargs)
        if result is not None and path == "quick":
            time.sleep(delays.rules_orch / 1000.0)
            _tool_sleep(delays)
        return result

    try:
        with mock.patch.object(_fast_path, "try_rules_fast_answer", _sleep_after_fast):
            turn = LiveTurn(
                player=player,
                snapshot_provider=lambda: telemetry,
                brief_provider=lambda: brief,
                feed_path=feed,
                bus_path=bus,
                claims_path=claims,
                log_path=log,
                memory_root=memory,
                answer_synth=synth,
                ack_clip=_ACK_CLIP,
                tool_controller=controller,
            )
            stt_gate = threading.Event()

            def _stt_worker() -> None:
                time.sleep(delays.stt / 1000.0)
                stt_gate.set()

            threading.Thread(target=_stt_worker, daemon=True).start()
            original_reply = turn._reply

            def _reply_after_stt(*args: Any, **kwargs: Any) -> Any:
                stt_gate.wait(timeout=60.0)
                return original_reply(*args, **kwargs)

            turn._reply = _reply_after_stt  # type: ignore[method-assign]
            facts, snapshot = turn._load_facts()
            turn._from_question(
                question,
                facts,
                snapshot,
                time.perf_counter(),
                stt_ms=delays.stt,
                speech_ended=speech_end,
                client_timing={"stt_ms": delays.stt, "speech_end_unix_ms": speech_end * 1000.0},
            )
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        tmp.cleanup()

    ack_ms: Optional[float] = None
    ack_played = False
    for ts, kind, _eid in player.events:
        if kind == "talkback_ack":
            ack_played = True
            ack_ms = (ts - speech_end) * 1000.0
            break
    first_byte_ms = (
        (synth.first_byte_at - speech_end) * 1000.0 if synth.first_byte_at is not None else None
    )
    end = synth.done_at or time.perf_counter()
    answer_ms = (end - speech_end) * 1000.0
    return TurnMeasurement(
        sample=sample,
        path=path,
        ack_first_audio_ms=ack_ms,
        answer_first_audio_ms=first_byte_ms,
        answer_audio_ms=answer_ms,
        ack_played=ack_played,
    )


def run_suite(*, samples: int = 41) -> dict[str, Any]:
    quick: list[TurnMeasurement] = []
    llm: list[TurnMeasurement] = []
    for i in range(samples):
        quick.append(measure_live_turn("quick", i))
        llm.append(measure_live_turn("llm", i))

    def summarize(path: str, rows: list[TurnMeasurement]) -> PathSummary:
        acks = [r.ack_first_audio_ms for r in rows if r.ack_first_audio_ms is not None]
        first_audio = [r.answer_first_audio_ms for r in rows if r.answer_first_audio_ms is not None]
        answers = [r.answer_audio_ms for r in rows]
        return PathSummary(
            path=path,
            ack_first_p50_ms=_percentile(acks, 50) if acks else None,
            answer_first_p50_ms=_percentile(first_audio, 50) if first_audio else None,
            answer_p50_ms=_percentile(answers, 50),
            answer_p95_ms=_percentile(answers, 95),
            samples=len(rows),
        )

    git_sha = _git_head()
    return {
        "git_sha": git_sha,
        "samples": samples,
        "delay_model": "austria_rainy_2026-11-16_injected",
        "quick": {
            "summary": asdict(summarize("quick", quick)),
            "measurements": [asdict(r) for r in quick],
        },
        "llm": {
            "summary": asdict(summarize("llm", llm)),
            "measurements": [asdict(r) for r in llm],
        },
        "env": {
            "F1_TALKBACK_ACK_S": os.getenv("F1_TALKBACK_ACK_S"),
            "F1_TALKBACK_TTS_FIRST_SENTENCE": os.getenv("F1_TALKBACK_TTS_FIRST_SENTENCE"),
        },
    }


def _git_head() -> str:
    try:
        import subprocess

        out = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True, cwd=Path(__file__).resolve().parents[2])
        return out.strip()
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Voice pipeline benchmark (injected external delays)")
    parser.add_argument("--json", action="store_true", help="Print JSON report on stdout")
    parser.add_argument("--samples", type=int, default=41)
    args = parser.parse_args(list(argv) if argv is not None else None)
    report = run_suite(samples=args.samples)
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        for key in ("quick", "llm"):
            s = report[key]["summary"]
            ack = s.get("ack_first_p50_ms")
            ack_s = f"{ack:.0f}" if ack is not None else "n/a"
            ans_first = s.get("answer_first_p50_ms")
            ans_first_s = f"{ans_first:.0f}" if ans_first is not None else "n/a"
            print(
                f"{key}: ack_p50={ack_s}ms answer_first_p50={ans_first_s}ms "
                f"answer_p50={s['answer_p50_ms']:.0f}ms answer_p95={s['answer_p95_ms']:.0f}ms (n={s['samples']})"
            )
    return 0


if __name__ == "__main__":
    sys.exit(main())