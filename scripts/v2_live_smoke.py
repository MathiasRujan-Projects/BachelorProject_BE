"""One opt-in live check of the real OpenAI and ElevenLabs providers.

Run it by hand on a machine that already has the keys. It refuses to call
anything unless ``--yes`` is present. Keys come from the existing dotenv
loader (``Backend/.env`` and ``../ElevenLabs-Radio/.env``). The script never
prints or logs a key.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Optional


class SmokeError(Exception):
    """A failure the operator can read. The message never includes a secret."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


def _load_env() -> None:
    try:
        from dotenv import load_dotenv
    except ImportError as exc:
        raise SmokeError("python-dotenv is not installed") from exc
    from telemetry.lap_builder import find_backend_dir

    backend = find_backend_dir()
    load_dotenv(backend / ".env")
    load_dotenv(backend.parent / "ElevenLabs-Radio" / ".env")


def _missing() -> list[str]:
    names: list[str] = []
    if not (os.getenv("OPENAI_API_KEY") or os.getenv("OPEN_AI_API_KEY") or "").strip():
        names.append("OPENAI_API_KEY")
    if not (os.getenv("ELEVENLABS_API_KEY") or "").strip():
        names.append("ELEVENLABS_API_KEY")
    if not (os.getenv("ELEVENLABS_VOICE_ID") or "").strip():
        names.append("ELEVENLABS_VOICE_ID")
    if not (os.getenv("ELEVENLABS_MODEL_ID") or "").strip():
        names.append("ELEVENLABS_MODEL_ID")
    return names


def _clip(text: str, limit: int = 120) -> str:
    cleaned = " ".join(str(text or "").split())
    if len(cleaned) <= limit:
        return cleaned
    cut = cleaned[:limit].rsplit(" ", 1)[0].strip()
    return cut or cleaned[:limit]


def _stamp(stages: dict[str, float], name: str, started: float) -> float:
    stages[name] = (time.perf_counter() - started) * 1000.0
    return time.perf_counter()


def sanitize_message(text: str) -> str:
    """Drop key-shaped text from an error line. The type name is printed separately."""
    cleaned = " ".join(str(text or "").split())
    for name in ("OPENAI_API_KEY", "OPEN_AI_API_KEY", "ELEVENLABS_API_KEY"):
        raw = (os.getenv(name) or "").strip()
        if len(raw) >= 8:
            cleaned = cleaned.replace(raw, "[redacted]")
    cleaned = re.sub(r"sk-[A-Za-z0-9_\-]{8,}", "[redacted]", cleaned)
    cleaned = re.sub(r"(?i)\b(bearer)\s+\S+", r"\1 [redacted]", cleaned)
    if len(cleaned) > 240:
        cleaned = cleaned[:240] + "..."
    return cleaned or "no detail"


def _openai_failed(exc: BaseException) -> SmokeError:
    cause = exc.__cause__
    timed_out = isinstance(exc, TimeoutError) or isinstance(cause, TimeoutError)
    if not timed_out and cause is not None and "timeout" in type(cause).__name__.lower():
        timed_out = True
    if timed_out:
        return SmokeError("OpenAI request timed out")
    return SmokeError("OpenAI request failed")


def _mock_facts() -> tuple[Any, dict[str, Any]]:
    from telemetry.engineer_v2.context import RaceContextBuilder, frame_inputs, load_mock_session
    from telemetry.engineer_v2.model_facts import merge_beside_race_facts
    from telemetry.engineer_v2.turn import _ReplyFacts

    frames = load_mock_session()["frames"]
    telemetry, brief, shadow = frame_inputs(frames[2])
    built = RaceContextBuilder().build(telemetry, brief, shadow)
    composed = merge_beside_race_facts(built, brief=brief, telemetry=telemetry, shadow=shadow)
    return _ReplyFacts(composed), telemetry if isinstance(telemetry, dict) else {}


def _classify_and_phrase(question: str, stages: dict[str, float]) -> dict[str, Any]:
    started = time.perf_counter()
    from telemetry.engineer_v2.contract import Dialogue
    from telemetry.engineer_v2.conversation import ConversationLayer
    from telemetry.engineer_v2.llm import FakeLlm, phrasing_grounded
    from telemetry.engineer_v2.llm_openai import (
        OpenAiLlmConfig,
        OpenAiLlmError,
        OpenAiLlmProvider,
        estimate_cost,
    )

    started = _stamp(stages, "stage_import_ms", started)
    facts, telemetry = _mock_facts()
    started = _stamp(stages, "stage_context_ms", started)
    draft = ConversationLayer(llm=FakeLlm()).reply(question, facts, Dialogue(), telemetry)
    started = _stamp(stages, "stage_draft_ms", started)
    provider = OpenAiLlmProvider(OpenAiLlmConfig(timeout_s=8.0))
    started = _stamp(stages, "stage_llm_setup_ms", started)
    try:
        provider.classify_intent(question, Dialogue())
        spoken = provider.phrase(draft.text, {})
    except OpenAiLlmError as exc:
        raise _openai_failed(exc) from None
    except TimeoutError:
        raise SmokeError("OpenAI request timed out") from None
    _stamp(stages, "stage_llm_ms", started)
    if not isinstance(spoken, str) or not phrasing_grounded(spoken, draft.text, {}):
        spoken = draft.text
    reply = _clip(spoken)
    classify = provider.last_classify_usage
    phrase = provider.last_phrase_usage
    prompt = int(getattr(classify, "prompt_tokens", 0) or 0) + int(getattr(phrase, "prompt_tokens", 0) or 0)
    completion = int(getattr(classify, "completion_tokens", 0) or 0) + int(getattr(phrase, "completion_tokens", 0) or 0)
    model = str(getattr(phrase, "model", None) or getattr(classify, "model", None) or provider._config.resolved_model())
    llm_ms = float(getattr(classify, "llm_ms", 0.0) or 0.0) + float(getattr(phrase, "llm_ms", 0.0) or 0.0)
    return {
        "provider": "openai",
        "model": model,
        "llm_ms": (time.perf_counter() - started) * 1000.0 if llm_ms <= 0 else llm_ms,
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "llm_est_cost_usd": estimate_cost(prompt, completion, model),
        "reply": reply,
    }


def _tts(text: str, stages: dict[str, float]) -> dict[str, Any]:
    started = time.perf_counter()
    from telemetry.radio_delivery import library_voice_id, voice_decision
    from telemetry.engineer_v2.tts_log import estimate_elevenlabs_cost
    from telemetry.engineer_v2.voice_orchestrator import TALKBACK_STREAM_LATENCY, talkback_tts_model
    from telemetry.tls import context as tls_context

    decision = voice_decision()
    started = _stamp(stages, "stage_tts_setup_ms", started)
    matches = bool(decision.get("allow_tts")) and decision.get("voice_id") == library_voice_id()
    if not matches:
        raise SmokeError("voice_id_matches_library: false")
    voice = str(decision.get("voice_id") or "")
    model = talkback_tts_model()
    key = (os.getenv("ELEVENLABS_API_KEY") or "").strip()
    url = (
        f"https://api.elevenlabs.io/v1/text-to-speech/{voice}"
        f"?output_format=mp3_44100_128&optimize_streaming_latency={TALKBACK_STREAM_LATENCY}"
    )
    req = urllib.request.Request(
        url,
        data=json.dumps({"text": text, "model_id": model}).encode("utf-8"),
        headers={
            "xi-api-key": key,
            "Content-Type": "application/json",
            "Accept": "audio/mpeg",
        },
        method="POST",
    )
    started = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=15.0, context=tls_context()) as resp:
            audio = resp.read()
    except TimeoutError:
        raise SmokeError("ElevenLabs request timed out") from None
    except urllib.error.HTTPError:
        raise SmokeError("ElevenLabs request failed") from None
    except urllib.error.URLError as exc:
        reason = getattr(exc, "reason", None)
        if isinstance(reason, TimeoutError):
            raise SmokeError("ElevenLabs request timed out") from None
        raise SmokeError("ElevenLabs request failed") from None
    except OSError:
        raise SmokeError("ElevenLabs request failed") from None
    if not audio:
        raise SmokeError("ElevenLabs returned no audio")
    stages["stage_tts_ms"] = (time.perf_counter() - started) * 1000.0
    return {
        "audio": audio,
        "tts_ms": stages["stage_tts_ms"],
        "tts_chars": len(text),
        "voice_id_matches_library": True,
        "tts_est_cost_usd": estimate_elevenlabs_cost(len(text)),
        "tts_model": model,
    }


def _default_out() -> Path:
    from telemetry.lap_builder import find_backend_dir

    return find_backend_dir() / "logs" / "engineer_v2" / "smoke.mp3"


def _print_report(report: dict[str, Any]) -> None:
    print(f"provider: {report['provider']}")
    print(f"model: {report['model']}")
    print(f"llm_ms: {report['llm_ms']:.1f}")
    print(f"prompt_tokens: {report['prompt_tokens']}")
    print(f"completion_tokens: {report['completion_tokens']}")
    print(f"llm_est_cost_usd: {report['llm_est_cost_usd']:.6f}")
    print(f"tts_ms: {report['tts_ms']:.1f}")
    print(f"tts_chars: {report['tts_chars']}")
    print(f"voice_id_matches_library: {str(bool(report['voice_id_matches_library'])).lower()}")
    print(f"tts_est_cost_usd: {report['tts_est_cost_usd']:.6f}")
    print(f"total_ms: {report['total_ms']:.1f}")
    print(f"reply: {report['reply']}")
    for name in (
        "stage_import_ms",
        "stage_context_ms",
        "stage_draft_ms",
        "stage_llm_setup_ms",
        "stage_llm_ms",
        "stage_tts_setup_ms",
        "stage_tts_ms",
        "stage_write_ms",
        "unaccounted_ms",
    ):
        if name in report:
            print(f"{name}: {float(report[name]):.1f}")


def run(argv: Optional[list[str]] = None, *, out_path: Optional[Path] = None) -> int:
    parser = argparse.ArgumentParser(description="One live OpenAI plus ElevenLabs check. Requires --yes.")
    parser.add_argument("--yes", action="store_true", help="Call the real providers once.")
    parser.add_argument("--question", default="How are the tyres?")
    args = parser.parse_args(argv)
    if not args.yes:
        print("Refusing to call OpenAI or ElevenLabs without --yes.")
        return 2
    try:
        _load_env()
    except SmokeError as exc:
        print(exc.message)
        return 1
    missing = _missing()
    if missing:
        print("Missing configuration: " + ", ".join(missing))
        return 2
    stages: dict[str, float] = {}
    started = time.perf_counter()
    try:
        report = _classify_and_phrase(args.question, stages)
        spoken = _tts(report["reply"], stages)
    except SmokeError as exc:
        print(exc.message)
        return 1
    write_started = time.perf_counter()
    destination = out_path or _default_out()
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(spoken["audio"])
    stages["stage_write_ms"] = (time.perf_counter() - write_started) * 1000.0
    report.update(spoken)
    report.update(stages)
    report["total_ms"] = (time.perf_counter() - started) * 1000.0
    accounted = sum(float(stages.get(name) or 0.0) for name in stages)
    report["unaccounted_ms"] = report["total_ms"] - accounted
    report.pop("audio", None)
    _print_report(report)
    return 0


def main(argv: Optional[list[str]] = None) -> int:
    try:
        return run(argv)
    except SmokeError as exc:
        print(exc.message)
        return 1
    except Exception as exc:
        print(f"{type(exc).__name__}: {sanitize_message(str(exc))}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
