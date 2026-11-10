"""Grow the recorded radio library: a line GPT finds missing is recorded by ElevenLabs and kept.

    GPT says "no line covers this"  ->  checked here  ->  ElevenLabs records it  ->  saved in the library

The new line is recorded in the background and never plays for the call that asked for it (a few
seconds late is no use on the radio). It is saved in ``ElevenLabs-Radio/audio/GENERATED`` and listed
in ``metadata/generated.json``, so from the next call on it is in the catalog GPT chooses from, and
it is still there next race.

Recording spends ElevenLabs credits (one per character), so the gate is strict: the text may carry
no number or unit, may not copy a recorded line, and a run is limited to a few lines. The same rules
are checked again by ``generate_extra.py``, which also caps the total and the day.
``F1_RADIO_GROW=0`` turns the whole thing off.
"""
from __future__ import annotations

import json
import logging
import os
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional

from telemetry.radio_clips import clips_root, shared

logger = logging.getLogger("telemetry.radio_grow")

MAX_PER_RUN = 3
MIN_GAP_S = 30.0
TIMEOUT_S = 120
DEFAULT_PYTHON = Path(r"C:\elr\Scripts\python.exe")

_lock = threading.Lock()
_started = 0
_last_start = 0.0
_pending: set[str] = set()
_jobs: "queue.Queue[dict[str, Any]]" = queue.Queue(maxsize=4)
_worker: Optional[threading.Thread] = None


def enabled() -> bool:
    return os.getenv("F1_RADIO_GROW", "1").strip().lower() not in ("0", "off", "false", "no")


def generator_python() -> Optional[str]:
    """The interpreter that has the ElevenLabs SDK. None: growing is off, the 96 lines still work."""
    chosen = os.getenv("F1_RADIO_GEN_PYTHON", "").strip()
    if chosen:
        return chosen if Path(chosen).is_file() else None
    return str(DEFAULT_PYTHON) if DEFAULT_PYTHON.is_file() else None


def _extra_lines() -> Any:
    root = clips_root()
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    from radio_assembly import extra_lines

    return extra_lines


def _known_texts(catalog_texts: list[str]) -> list[str]:
    return catalog_texts + [line["text"] for line in shared().generated_lines()] + sorted(_pending)


def request(
    proposals: Any,
    *,
    catalog_texts: list[str],
    reason: str = "",
    submit: Optional[Callable[[dict[str, Any]], None]] = None,
) -> list[dict[str, Any]]:
    """Check what GPT proposed and queue the lines worth recording. Returns the queued lines. Never raises."""
    if not enabled() or not isinstance(proposals, list) or not proposals:
        return []
    queued: list[dict[str, Any]] = []
    try:
        extra = _extra_lines()
        for raw in proposals[:1]:  # one new line per call is plenty
            if not isinstance(raw, dict):
                continue
            with _lock:
                if _started + len(_pending) >= MAX_PER_RUN:
                    logger.info("radio library: limit of %d new lines per run reached", MAX_PER_RUN)
                    break
                try:
                    text, category, priority = extra.validate_line(
                        raw.get("text"), raw.get("category"), raw.get("priority"), _known_texts(catalog_texts)
                    )
                except extra.LineRejected as exc:
                    logger.info("radio library: proposed line refused (%s): %r", exc, raw.get("text"))
                    continue
                _pending.add(text)
            job = {"text": text, "category": category, "priority": priority, "reason": reason}
            (submit or _submit)(job)
            queued.append(job)
    except Exception:
        logger.exception("radio library: could not queue the proposed line")
    return queued


def _submit(job: dict[str, Any]) -> None:
    global _worker
    try:
        _jobs.put_nowait(job)
    except queue.Full:
        with _lock:
            _pending.discard(job["text"])
        return
    with _lock:
        if _worker is None or not _worker.is_alive():
            _worker = threading.Thread(target=_loop, name="radio-grow", daemon=True)
            _worker.start()


def _loop() -> None:
    while True:
        try:
            job = _jobs.get(timeout=60)
        except queue.Empty:
            return
        try:
            record(job)
        finally:
            with _lock:
                _pending.discard(job["text"])


def record(job: dict[str, Any], *, run: Optional[Callable[..., Any]] = None) -> bool:
    """Ask ElevenLabs (through generate_extra.py) to record one checked line. True when it was saved."""
    global _started, _last_start
    python = generator_python()
    if python is None:
        logger.info("radio library: no ElevenLabs Python found (set F1_RADIO_GEN_PYTHON); line not recorded")
        return False
    with _lock:
        wait = MIN_GAP_S - (time.monotonic() - _last_start)
    if wait > 0 and _last_start:
        time.sleep(min(wait, MIN_GAP_S))
    with _lock:
        _started += 1
        _last_start = time.monotonic()
    cmd = [
        python, "generate_extra.py",
        "--text", job["text"], "--category", job["category"], "--priority", str(job["priority"]),
        "--reason", str(job.get("reason") or ""), "--requested-by", "gpt", "--confirm",
    ]
    try:
        done = (run or subprocess.run)(
            cmd, cwd=str(clips_root()), capture_output=True, text=True, timeout=TIMEOUT_S
        )
    except Exception as exc:
        logger.warning("radio library: recording failed (%s)", type(exc).__name__)
        return False
    if done.returncode != 0:
        logger.warning("radio library: recording failed (%s)", (done.stderr or "").strip()[:200])
        return False
    try:
        saved = json.loads((done.stdout or "").strip().splitlines()[-1])
    except (ValueError, IndexError):
        saved = {}
    logger.info("radio library: new line recorded %s: %r", saved.get("id"), job["text"])
    return True


def reset_for_tests() -> None:
    global _started, _last_start
    with _lock:
        _started = 0
        _last_start = 0.0
        _pending.clear()
