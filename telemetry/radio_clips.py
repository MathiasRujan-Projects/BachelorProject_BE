"""The recorded ElevenLabs radio (ElevenLabs-Radio project) as the engineer's voice.

Two jobs, both without any API key or network:
- ``clips_for`` says which recorded lines speak a call the engineer has just decided;
- ``render_wav`` plays them through the project's own RadioEngine (radio click, the lines,
  radio click) and returns a WAV for the browser.

The engineer decides what to say. Nothing is invented here: a call with no recorded line
returns None. Dynamic speech then uses the configured ElevenLabs voice, or stays silent.
It does not use the operating-system voice. A number is only spoken when the decision
carries it, and the engine refuses a value outside its range. A missing extra line does
not drop a critical recorded clip such as PIT_002.
"""
from __future__ import annotations

import io
import json
import logging
import os
import re
import sys
import threading
import time
import wave
from pathlib import Path
from typing import Any, Optional

from telemetry.lap_builder import find_backend_dir

logger = logging.getLogger("telemetry.radio_clips")

# Whole recorded lines for each reason the engineer opens the radio.
_BY_CODE: dict[str, list[dict[str, Any]]] = {
    "box": [{"message": "PIT_002"}],  # Box this lap. Box, box.
    "tyres_limit": [{"message": "TYRE_008"}],  # Tyre life is critical. We need to stop.
    "pace_hold": [{"message": "STRAT_003"}],  # We are extending this stint.
    "manage_watch": [{"message": "TYRE_007"}],  # Protect these tyres.
    "push": [{"message": "PACE_008"}],  # Push now. Maximum pace.
    "manage_tyres": [{"message": "TYRE_007"}],  # Protect these tyres.
    "manage_fuel": [{"message": "FUEL_004"}],  # Fuel saving now.
    "fuel_critical": [{"message": "FUEL_007"}],  # Fuel is critical. Save fuel now.
    "position_lead": [{"message": "PACE_004"}],  # Manage the gap. No extra push.
    "pace_drop": [{"message": "PACE_002"}],  # More pace is required.
    "track:sc_deployed": [{"message": "FLAG_002"}],  # Safety car deployed.
    "track:vsc_deployed": [{"message": "FLAG_003"}],  # Virtual safety car.
    "track:sc_ending": [{"message": "FLAG_004"}],  # Safety car ending. Prepare for the restart.
    "track:restart": [{"message": "FLAG_005"}],  # Green flag.
    "track:red_flag": [{"message": "FLAG_006"}],  # Red flag. Session stopped.
}
_BY_DECISION: dict[str, list[dict[str, Any]]] = {
    "BOX": [{"message": "PIT_002"}],  # Box this lap. Box, box.
    "STAY_OUT": [{"message": "PIT_003"}],  # Stay out. Stay out.
    "STAND_BY": [{"message": "COMMS_003"}],  # Stand by.
}
_GAP = re.compile(r"[Gg]ap(?: ahead| behind)? is (\d+(?:\.\d+)?) seconds")


def window_clips(radio: dict[str, Any]) -> Optional[list[dict[str, Any]]]:
    """Recorded assembly for a competitive-window announcement. None if the lap cannot be spoken."""
    code = str(radio.get("radio_code") or "")
    if not code.startswith("pit_window:"):
        return None
    phase = code.split(":", 1)[1]
    state = radio.get("window_radio") if isinstance(radio.get("window_radio"), dict) else {}
    try:
        first = int(state["first"])
        last = int(state["last"])
        target = int(state["target"])
    except (KeyError, TypeError, ValueError):
        first = last = target = None
    compound = state.get("compound_index")
    try:
        compound_i = int(compound) if compound is not None else None
    except (TypeError, ValueError):
        compound_i = None
    if compound_i is not None and not 0 <= compound_i <= 4:
        compound_i = None

    def lap_ok(n: Optional[int]) -> bool:
        return n is not None and 1 <= n <= 80

    if phase == "approaching" and lap_ok(first) and lap_ok(last) and lap_ok(target):
        return [{"template": "WINDOW_APPROACHING", "values": {"opens": first, "closes": last, "target": target}}]
    if phase == "open" and lap_ok(target) and compound_i is not None:
        return [{"template": "WINDOW_OPEN", "values": {"target": target, "compound": compound_i}}]
    if phase == "target" and compound_i is not None:
        return [{"template": "WINDOW_TARGET", "values": {"compound": compound_i}}]
    if phase == "strategy_update" and lap_ok(target) and compound_i is not None:
        return [{"template": "WINDOW_UPDATE", "values": {"target": target, "compound": compound_i}}]
    if phase == "open" and lap_ok(target) and compound_i is None:
        return [{"message": "PIT_005"}]
    if (
        phase == "strategy_update"
        and compound_i is None
        and lap_ok(first)
        and lap_ok(last)
        and lap_ok(target)
    ):
        try:
            before_open = int(radio.get("live_lap")) < int(first)
        except (TypeError, ValueError):
            before_open = False
        if before_open:
            return [{"template": "WINDOW_APPROACHING", "values": {"opens": first, "closes": last, "target": target}}]
    if phase == "closing":
        return [{"template": "WINDOW_CLOSING", "values": {}}]
    if phase == "expired":
        return [{"template": "WINDOW_EXPIRED", "values": {}}]
    if phase == "staying_out":
        return [{"template": "WINDOW_STAYING", "values": {}}]
    return None


def clips_for(code: Optional[str], line: Optional[str] = None) -> Optional[list[dict[str, Any]]]:
    """Recorded lines for a radio call, or None when none of them says it."""
    code = str(code or "")
    if code.startswith("repair:"):
        return [{"message": "CAR_005"}]  # Significant damage. Box, box.
    if code.startswith("track:decision:"):
        plan = _BY_DECISION.get(code.rsplit(":", 1)[1].upper())
        return [dict(c) for c in plan] if plan else None
    if code in ("behind_close", "window", "attack", "defend", "ahead_close"):
        found = _GAP.search(str(line or ""))
        gap = float(found.group(1)) if found else None
        if code == "behind_close":
            if gap is None:
                return None
            return [{"message": "TRAFFIC_003"}, {"template": "GAP_BEHIND", "values": {"gap": gap}}]
        if code == "window":
            if gap is None:
                return None
            return [{"message": "PIT_005"}, {"template": "GAP_AHEAD", "values": {"gap": gap}}]
        if code == "attack":
            plan = [{"message": "TRAFFIC_001"}]
            if gap is not None:
                plan.append({"template": "GAP_AHEAD", "values": {"gap": gap}})
            return plan
        if code == "ahead_close":
            plan = [{"message": "TRAFFIC_002"}]
            if gap is not None:
                plan.append({"template": "GAP_AHEAD", "values": {"gap": gap}})
            return plan
        plan = [{"message": "TRAFFIC_004"}]
        if gap is not None:
            plan.append({"template": "GAP_BEHIND", "values": {"gap": gap}})
        return plan
    plan = _BY_CODE.get(code)
    return [dict(c) for c in plan] if plan else None


# --------------------------------------------------------------------------- rendering

_CACHE_MAX = 48


def clips_root() -> Path:
    override = os.getenv("F1_RADIO_CLIPS_DIR")
    return Path(override) if override else find_backend_dir().parent / "ElevenLabs-Radio"


class RadioClips:
    def __init__(self, root: Optional[Path] = None) -> None:
        self.root = Path(root) if root else clips_root()
        self._lock = threading.Lock()
        self._engine: Any = None
        self._mods: Any = None
        self._cache: dict[str, bytes] = {}
        self.error: Optional[str] = None
        self._ledger_stamp: Any = None
        self._retry_after = 0.0
        self.load_attempts = 0
        self._render_failures = 0
        self._logged_missing: Any = None

    def _load(self) -> bool:
        if self._engine is not None:
            return True
        # One failed import used to stick for the life of the process, so every
        # later message was silent. Retry after a short pause instead.
        now = time.monotonic()
        if self.error and now < self._retry_after:
            return False
        self.load_attempts += 1
        try:
            if not (self.root / "radio_assembly").is_dir():
                raise FileNotFoundError(f"{self.root} has no radio_assembly folder")
            if str(self.root) not in sys.path:
                sys.path.insert(0, str(self.root))
            from radio_assembly.engine import MessageCall, RadioEngine, TemplateCall
            from radio_assembly.readings import Reading
            from radio_assembly.templates import TEMPLATES

            self._mods = (MessageCall, TemplateCall, Reading, TEMPLATES)
            self._engine = RadioEngine.from_project(self.root)
            self._sync_generated()
            self.error = None
            self._retry_after = 0.0
            self._render_failures = 0
            return True
        except Exception as exc:  # missing folder, missing numpy/ffmpeg, bad manifest
            self.error = f"{type(exc).__name__}: {exc}"
            self._retry_after = now + 5.0
            logger.error("recorded radio unavailable: %s", self.error)
            return False

    def _sync_generated(self) -> None:
        """Make the lines recorded after the first 96 playable. Cheap: one stat unless the ledger changed."""
        try:
            from radio_assembly import extra_lines

            ledger = extra_lines.ledger_path(self.root)
            stamp = (ledger.stat().st_mtime_ns, ledger.stat().st_size) if ledger.is_file() else None
            if stamp == self._ledger_stamp:
                self._register_phase9()
                return
            self._ledger_stamp = stamp
            for stale in [k for k, v in self._engine.message_entries.items() if v.get("generated")]:
                self._engine.message_entries.pop(stale, None)
                self._engine.messages.pop(stale, None)
            manifest = json.loads((self.root / "metadata" / "manifest.json").read_text(encoding="utf-8"))
            for line in extra_lines.usable(self.root, manifest.get("settings_signature")):
                self._engine.messages[line["id"]] = line["path"]
                self._engine.message_entries[line["id"]] = {
                    "id": line["id"],
                    "category": line.get("category"),
                    "priority": line.get("priority"),
                    "text": line["text"],
                    "generated": True,
                }
            self._cache.clear()
        except Exception:
            logger.exception("could not read the list of recorded extra lines")
        self._register_phase9()

    def _register_phase9(self) -> None:
        if self._engine is None:
            return
        try:
            from telemetry.phase9_radio import radio_root, register_clips

            added = register_clips(self._engine)
            added += register_clips(self._engine, radio_root())
            if added:
                self._cache.clear()
        except Exception:
            logger.exception("phase 9 radio clips were not registered")

    def generated_lines(self) -> list[dict[str, Any]]:
        """Extra recorded lines that can play now: [{"id", "priority", "text", "category"}]."""
        with self._lock:
            if not self._load():
                return []
            self._sync_generated()
            return [
                {"id": k, "priority": v.get("priority"), "text": v["text"], "category": v.get("category")}
                for k, v in self._engine.message_entries.items()
                if v.get("generated") and k in self._engine.messages
            ]

    def _calls(self, plan: list[dict[str, Any]]) -> list[Any]:
        message_call, template_call, reading, templates = self._mods
        calls: list[Any] = []
        for item in plan:
            if not isinstance(item, dict):
                raise ValueError("clip must be an object")
            if item.get("message"):
                calls.append(message_call(str(item["message"])))
                continue
            template = str(item.get("template") or "")
            spec = templates.get(template)
            values = item.get("values")
            if spec is None or not isinstance(values, dict) or set(values) != {s.name for s in spec.slots}:
                raise ValueError(f"template {template!r} is not available")
            readings = {
                s.name: reading(s.quantity, float(values[s.name]), s.unit, "telemetry", True)
                for s in spec.slots
            }
            calls.append(template_call(template, readings))
        return calls

    def _plan_key(self, plan: Any) -> str:
        return json.dumps(plan, sort_keys=True, default=str)

    def _render_cached(self, plan: Any) -> Optional[bytes]:
        """WAV of one plan, or None when a line is missing or a number is out of range."""
        if not isinstance(plan, list) or not plan or len(plan) > 6:
            return None
        key = self._plan_key(plan)
        with self._lock:
            if key in self._cache:
                return self._cache[key]
            if not self._load():
                return None
            self._sync_generated()
            try:
                transmission = self._engine.plan(self._calls(plan))
                if transmission.status != "ready":
                    logger.warning("recorded radio not ready (%s): %s", transmission.status, key)
                    return None
                rendered = self._engine.render(transmission)
                wav = _wav_bytes(rendered.samples)
            except ValueError:
                logger.warning("recorded radio refused a plan: %s", key)
                return None
            except Exception:
                self._render_failures += 1
                logger.exception("recorded radio failed for %s", key)
                if self._render_failures >= 3:
                    # Drop the engine so the next call can load it again.
                    self._engine = None
                    self._mods = None
                    self._render_failures = 0
                    self.error = None
                    self._retry_after = 0.0
                return None
            self._render_failures = 0
            if len(self._cache) >= _CACHE_MAX:
                self._cache.pop(next(iter(self._cache)))
            self._cache[key] = wav
            return wav

    def render_wav(self, plan: Any) -> Optional[bytes]:
        """WAV of the transmission. Critical clips still play if an extra line is missing."""
        if not isinstance(plan, list) or not plan or len(plan) > 6:
            return None
        wav = self._render_cached(plan)
        if wav is not None:
            return wav
        from telemetry.radio_delivery import authoritative_plan, clip_signature, log_delivery

        reduced = authoritative_plan(plan)
        if reduced and reduced != plan:
            logger.warning("recorded radio incomplete; playing authoritative clips only")
            wav = self._render_cached(reduced)
            if wav is not None:
                with self._lock:
                    self._cache[self._plan_key(plan)] = wav
                    if len(self._cache) > _CACHE_MAX:
                        self._cache.pop(next(iter(self._cache)))
                return wav
        log_delivery("failed", clip_signature(plan) or "render", reason="clip_unavailable")
        return None

    def describe(self, plan: Any) -> Optional[str]:
        """The words of a transmission, exactly as the recorded lines say them. None if it cannot play."""
        if not isinstance(plan, list) or not plan or len(plan) > 6:
            return None
        with self._lock:
            if not self._load():
                return None
            self._sync_generated()
            try:
                transmission = self._engine.plan(self._calls(plan))
            except Exception:
                return None
            if transmission.status != "ready":
                return None
            return " ".join(str(s.display_text) for s in transmission.segments if s.display_text)

    def template_slots(self) -> dict[str, list[tuple[str, str, str]]]:
        """template id -> [(slot, snapshot field, unit)]. Empty when the library is not available."""
        with self._lock:
            if not self._load():
                return {}
            return {tid: [(s.name, s.quantity, s.unit) for s in t.slots] for tid, t in self._mods[3].items()}

    def status(self) -> dict[str, Any]:
        from telemetry.radio_delivery import AUTHORITATIVE_MESSAGES

        with self._lock:
            ready = self._load()
            missing: list[str] = []
            if ready and self._engine is not None:
                have = getattr(self._engine, "messages", {}) or {}
                missing = sorted(mid for mid in AUTHORITATIVE_MESSAGES if mid not in have)
            elif not ready:
                missing = sorted(AUTHORITATIVE_MESSAGES)
            if missing and missing != self._logged_missing:
                self._logged_missing = list(missing)
                logger.error("recorded radio missing authoritative clips: %s", ", ".join(missing))
        return {"ready": ready, "root": str(self.root), "error": self.error, "missing_authoritative": missing}


def _wav_bytes(samples: Any) -> bytes:
    import numpy as np

    from radio_assembly import audio

    pcm = np.round(np.clip(samples, -1.0, 1.0) * 32767.0).astype("<i2")
    channels = pcm.shape[1] if pcm.ndim == 2 else 1
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(int(audio.RATE))
        w.writeframes(pcm.tobytes())
    return out.getvalue()


_shared: Optional[RadioClips] = None


def shared() -> RadioClips:
    global _shared
    if _shared is None:
        _shared = RadioClips()
    return _shared


def render_wav(plan: Any) -> Optional[bytes]:
    return shared().render_wav(plan)
