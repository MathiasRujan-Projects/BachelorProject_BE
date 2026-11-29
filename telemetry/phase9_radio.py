"""Pre-generated race-start, final-lap, and pit-reminder clips.

The files are recorded ahead of the race. Playback only looks up an id that
already has an MP3. A missing file is skipped. Nothing here calls ElevenLabs
and nothing here chooses BOX or STAY_OUT.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Optional

from telemetry.lap_builder import find_backend_dir
from telemetry.pit_instruction import is_box_call, visual_tyre_name

RACE_SESSIONS = frozenset({15, 16, 17})
FORMATION = 3
LONG_RACE_LAPS = 40

# Personality (calm / concise / firm) is the talkback voice style.
# These levels are the emotion baked into a pre-recorded clip, not a second voice.
INTENSITY = {
    "routine": 0,
    "strategy": 1,
    "start": 2,
    "final": 2,
    "box": 1,
    "urgent_box": 2,
}


def _clip(
    clip_id: str,
    text: str,
    tts: str,
    *,
    group: str,
    emotion: str,
    intensity: int,
    trigger: str,
    priority: int = 4,
) -> dict[str, Any]:
    if "[" in text or "]" in text:
        raise ValueError(f"{clip_id} clean text contains an audio tag")
    return {
        "id": clip_id,
        "text": text,
        "tts_text": tts,
        "group": group,
        "emotion": emotion,
        "intensity": intensity,
        "trigger": trigger,
        "priority": priority,
        "filename": f"PHASE9/{clip_id}.mp3",
    }


CATALOG: tuple[dict[str, Any], ...] = (
    _clip("PHASE9_SOFT", "Soft tyres.", "[clear, professional] Soft tyres.", group="pit", emotion="firm", intensity=1, trigger="box_compound"),
    _clip("PHASE9_MEDIUM", "Medium tyres.", "[clear, professional] Medium tyres.", group="pit", emotion="firm", intensity=1, trigger="box_compound"),
    _clip("PHASE9_HARD", "Hard tyres.", "[clear, professional] Hard tyres.", group="pit", emotion="firm", intensity=1, trigger="box_compound"),
    _clip("PHASE9_INTER", "Intermediate tyres.", "[clear, professional] Intermediate tyres.", group="pit", emotion="firm", intensity=1, trigger="box_compound"),
    _clip("PHASE9_WET", "Full wet tyres.", "[clear, professional] Full wet tyres.", group="pit", emotion="firm", intensity=1, trigger="box_compound"),
    _clip(
        "PHASE9_MFD",
        "Select them on the MFD and confirm the stop.",
        "[firm, concise] Select them on the M. F. D. and confirm the stop.",
        group="pit",
        emotion="firm",
        intensity=1,
        trigger="box_mfd",
    ),
    _clip(
        "PHASE9_MFD_UNKNOWN",
        "Check tyre selection on the MFD and confirm the stop.",
        "[firm, focused] Check tyre selection on the M. F. D. and confirm the stop.",
        group="pit",
        emotion="firm",
        intensity=2,
        trigger="box_mfd_unknown",
    ),
    _clip(
        "PHASE9_FORMATION_001",
        "Formation lap. Bring the tyres, brakes, and engine up to temperature.",
        "[calm, professional] Formation lap. Bring the tyres, brakes, and engine up to temperature.",
        group="formation",
        emotion="calm",
        intensity=0,
        trigger="formation_lap",
    ),
    _clip(
        "PHASE9_FORMATION_002",
        "Formation lap. Warm the tyres and brakes.",
        "[calm, professional] Formation lap. Warm the tyres and brakes.",
        group="formation",
        emotion="calm",
        intensity=0,
        trigger="formation_lap",
    ),
    _clip(
        "PHASE9_FORMATION_003",
        "Formation lap. Build temperatures before the start.",
        "[calm, professional] Formation lap. Build temperatures before the start.",
        group="formation",
        emotion="calm",
        intensity=0,
        trigger="formation_lap",
    ),
    _clip("PHASE9_START_001", "Focus on the lights now. Let's get a good start.", "[calm] Focus on the lights now. Let's get a good start.", group="start", emotion="neutral", intensity=0, trigger="race_start"),
    _clip("PHASE9_START_002", "All right. Eyes on the lights. Let's make this count.", "[calm, determined] All right. Eyes on the lights. Let's make this count.", group="start", emotion="calm", intensity=1, trigger="race_start"),
    _clip("PHASE9_START_003", "Stay sharp. Good launch, clean first corner.", "[encouraging, focused] Stay sharp. Good launch, clean first corner.", group="start", emotion="encouraging", intensity=2, trigger="race_start"),
    _clip("PHASE9_START_004", "Five lights coming. Stay focused.", "[focused, tense] Five lights coming. Stay focused.", group="start", emotion="focused", intensity=2, trigger="lights_unverified"),
    _clip("PHASE9_START_005", "Smooth launch. Keep it clean into turn one.", "[calm, reassuring] Smooth launch. Keep it clean into turn one.", group="start", emotion="calm", intensity=1, trigger="race_start"),
    _clip("PHASE9_START_006", "Everything's ready. Let's have a strong start.", "[optimistic, focused] Everything's ready. Let's have a strong start.", group="start", emotion="optimistic", intensity=2, trigger="race_start"),
    _clip("PHASE9_START_007", "Eyes forward. Hit your marks.", "[serious, focused] Eyes forward. Hit your marks.", group="start", emotion="serious", intensity=1, trigger="race_start"),
    _clip("PHASE9_START_008", "All right, let's have a good one. Focus on the start.", "[encouraging, confident] All right, let's have a good one. Focus on the start.", group="start", emotion="encouraging", intensity=2, trigger="race_start"),
    _clip("PHASE9_START_009", "Stay patient into the first corner. We have a long race ahead.", "[calm] Stay patient into the first corner. We have a long race ahead.", group="start", emotion="neutral", intensity=0, trigger="race_start_long"),
    _clip("PHASE9_START_010", "Here we go. Eyes on the lights.", "[focused, confident] Here we go. Eyes on the lights.", group="start", emotion="focused", intensity=2, trigger="race_start"),
    _clip("PHASE9_GREEN_001", "Good start. Settle into the rhythm.", "[encouraging, focused] Good start. Settle into the rhythm.", group="green", emotion="encouraging", intensity=1, trigger="first_green"),
    _clip("PHASE9_GREEN_002", "We're racing now. Keep it clean.", "[calm, focused] We're racing now. Keep it clean.", group="green", emotion="calm", intensity=1, trigger="first_green"),
    _clip("PHASE9_FINAL_001", "Final lap now. Bring it home.", "[encouraging, focused] Final lap now. Bring it home.", group="final", emotion="encouraging", intensity=2, trigger="final"),
    _clip("PHASE9_FINAL_002", "Last lap. Keep it clean.", "[calm, determined] Last lap. Keep it clean.", group="final", emotion="calm", intensity=1, trigger="final_careful"),
    _clip("PHASE9_FINAL_003", "One lap to go. Stay focused.", "[focused, confident] One lap to go. Stay focused.", group="final", emotion="focused", intensity=2, trigger="final_close"),
    _clip("PHASE9_FINAL_004", "Final lap. Let's finish this.", "[optimistic, encouraging] Final lap. Let's finish this.", group="final", emotion="optimistic", intensity=2, trigger="final"),
    _clip("PHASE9_FINAL_005", "Last lap now. Hit your marks.", "[firm, focused] Last lap now. Hit your marks.", group="final", emotion="firm", intensity=2, trigger="final_close"),
    _clip("PHASE9_FINAL_006", "One more lap. Keep pushing.", "[calm] One more lap. Keep pushing.", group="final", emotion="neutral", intensity=0, trigger="final_push"),
    _clip("PHASE9_FINAL_007", "Final lap. No mistakes.", "[serious, focused] Final lap. No mistakes.", group="final", emotion="serious", intensity=2, trigger="final_close"),
    _clip("PHASE9_FINAL_008", "Last lap. Bring the car home.", "[calm, supportive] Last lap. Bring the car home.", group="final", emotion="calm", intensity=1, trigger="final_careful"),
    _clip("PHASE9_FINAL_009", "One to go. Stay sharp.", "[encouraging, determined] One to go. Stay sharp.", group="final", emotion="encouraging", intensity=2, trigger="final"),
    _clip("PHASE9_FINAL_010", "Final lap now. Finish strong.", "[proud, encouraging] Final lap now. Finish strong.", group="final", emotion="proud", intensity=2, trigger="final"),
    _clip("PHASE9_EMO_NEUTRAL", "All right, let's get a good start.", "[calm] All right, let's get a good start.", group="preview", emotion="neutral", intensity=0, trigger="preview"),
    _clip("PHASE9_EMO_FIRM", "All right, let's get a good start.", "[firm, focused] All right, let's get a good start.", group="preview", emotion="firm", intensity=2, trigger="preview"),
    _clip("PHASE9_EMO_EXCITED", "All right, let's get a good start.", "[excited] All right, let's get a good start.", group="preview", emotion="excited", intensity=3, trigger="preview"),
    _clip("PHASE9_ACK_001", "Copy.", "[calm] Copy.", group="ack", emotion="calm", intensity=0, trigger="holding_ack"),
    _clip(
        "PHASE9_ACK_002",
        "Copy, checking.",
        "[calm] Copy, checking.",
        group="ack",
        emotion="calm",
        intensity=0,
        trigger="holding_ack",
    ),
    _clip(
        "PHASE9_ACK_003",
        "Got that, I'll get back to you.",
        "[calm] Got that, I'll get back to you.",
        group="ack",
        emotion="calm",
        intensity=0,
        trigger="holding_ack",
    ),
    _clip(
        "PHASE9_ACK_004",
        "We're checking.",
        "[calm] We're checking.",
        group="ack",
        emotion="calm",
        intensity=0,
        trigger="holding_ack",
    ),
    _clip(
        "PHASE9_ACK_005",
        "Understood, give me a second.",
        "[calm] Understood, give me a second.",
        group="ack",
        emotion="calm",
        intensity=0,
        trigger="holding_ack",
    ),
    _clip(
        "PHASE9_ACK_006",
        "Copy, stand by.",
        "[calm] Copy, stand by.",
        group="ack",
        emotion="calm",
        intensity=0,
        trigger="holding_ack",
    ),
    _clip(
        "PHASE9_ACK_007",
        "Roger, looking into it.",
        "[calm] Roger, looking into it.",
        group="ack",
        emotion="calm",
        intensity=0,
        trigger="holding_ack",
    ),
    _clip(
        "PHASE9_ACK_GAP_001",
        "Copy, checking gaps.",
        "[calm] Copy, checking gaps.",
        group="ack",
        emotion="calm",
        intensity=0,
        trigger="holding_ack_gap",
    ),
    _clip(
        "PHASE9_ACK_GAP_002",
        "On it, pulling gap data.",
        "[calm] On it, pulling gap data.",
        group="ack",
        emotion="calm",
        intensity=0,
        trigger="holding_ack_gap",
    ),
    _clip(
        "PHASE9_ACK_WEATHER_001",
        "Copy, checking weather.",
        "[calm] Copy, checking weather.",
        group="ack",
        emotion="calm",
        intensity=0,
        trigger="holding_ack_weather",
    ),
    _clip(
        "PHASE9_ACK_WEATHER_002",
        "Roger, looking at the forecast.",
        "[calm] Roger, looking at the forecast.",
        group="ack",
        emotion="calm",
        intensity=0,
        trigger="holding_ack_weather",
    ),
    _clip(
        "PHASE9_ACK_STRAT_001",
        "Copy, running strategy.",
        "[calm] Copy, running strategy.",
        group="ack",
        emotion="calm",
        intensity=0,
        trigger="holding_ack_strategy",
    ),
    _clip(
        "PHASE9_ACK_STRAT_002",
        "On it, checking tyres and pit window.",
        "[calm] On it, checking tyres and pit window.",
        group="ack",
        emotion="calm",
        intensity=0,
        trigger="holding_ack_strategy",
    ),
)

# Spoken while a talkback answer is still being prepared (rotated at runtime).
HOLDING_ACK_IDS = (
    "PHASE9_ACK_001",
    "PHASE9_ACK_002",
    "PHASE9_ACK_003",
    "PHASE9_ACK_004",
    "PHASE9_ACK_005",
    "PHASE9_ACK_006",
    "PHASE9_ACK_007",
)

BY_ID = {row["id"]: row for row in CATALOG}
_COMPOUND_CLIP = {
    "Softs": "PHASE9_SOFT",
    "Mediums": "PHASE9_MEDIUM",
    "Hards": "PHASE9_HARD",
    "Intermediates": "PHASE9_INTER",
    "Full wets": "PHASE9_WET",
}


def pack_root() -> Path:
    """Production clips shipped with this repository."""
    return find_backend_dir() / "models" / "phase9" / "voice_talkback_v1" / "pack"


def radio_root() -> Path:
    return find_backend_dir().parent / "ElevenLabs-Radio"


def manifest_path(root: Optional[Path] = None) -> Path:
    return (root or pack_root()) / "metadata" / "phase9_radio.json"


def load_available(root: Optional[Path] = None) -> dict[str, Path]:
    """Clip id to MP3 path, only when the file matches the manifest checksum."""
    root = root or pack_root()
    path = manifest_path(root)
    if not path.is_file():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    found: dict[str, Path] = {}
    for clip_id, entry in (payload.get("messages") or {}).items():
        if not isinstance(entry, dict) or not entry.get("available"):
            continue
        audio = root / "audio" / str(entry.get("filename") or "")
        digest = entry.get("sha256")
        if not digest or not audio.is_file():
            continue
        if hashlib.sha256(audio.read_bytes()).hexdigest() != digest:
            continue
        found[str(clip_id)] = audio
    return found


def holding_ack_clip(root: Optional[Path] = None) -> Optional[dict[str, Any]]:
    """Backward-compatible alias for :func:`next_holding_ack_clip`."""
    return next_holding_ack_clip(root)


def next_holding_ack_clip(
    root: Optional[Path] = None,
    *,
    question: str = "",
) -> Optional[dict[str, Any]]:
    """Next rotated prerecorded holding line, or None when no ack MP3 exists.

    Nothing is synthesized on the hot path. Clips are cached under the ElevenLabs
    radio library (``python -m telemetry.phase9_radio_build``). Contextual pools
    (gap, weather, strategy) fall back to generic ``PHASE9_ACK_*`` clips.
    """
    from telemetry.engineer_v2.holding_ack_context import (
        holding_ack_category,
        holding_ack_pool,
        pick_from_pool,
    )
    from telemetry.engineer_v2.holding_ack_rotation import clip_payload

    category = holding_ack_category(question)
    pool = holding_ack_pool(category)
    roots = [root] if root is not None else [radio_root(), pack_root()]
    for candidate in roots:
        try:
            have = load_available(candidate)
        except Exception:
            continue
        clip_id = pick_from_pool(list(have.keys()), pool)
        if clip_id is None:
            continue
        payload = clip_payload(clip_id)
        if payload is not None:
            return payload
    return None


def supplement_box_clips(radio: Optional[Mapping[str, Any]], available: Optional[set[str]] = None) -> list[dict[str, str]]:
    """Clips that follow the existing BOX line. Empty when the files are not recorded yet."""
    if not is_box_call(radio):
        return []
    have = available if available is not None else set(load_available())
    strategy = radio.get("strategy") if isinstance(radio, Mapping) else None
    name = visual_tyre_name(strategy if isinstance(strategy, Mapping) else None)
    compound = _COMPOUND_CLIP.get(name or "")
    if compound and compound in have and "PHASE9_MFD" in have:
        return [{"message": compound}, {"message": "PHASE9_MFD"}]
    if "PHASE9_MFD_UNKNOWN" in have:
        return [{"message": "PHASE9_MFD_UNKNOWN"}]
    return []


def register_clips(engine: Any, root: Optional[Path] = None) -> int:
    """Add recorded Phase 9 lines to an already loaded radio engine."""
    root = root or pack_root()
    added = 0
    for clip_id, audio in load_available(root).items():
        row = BY_ID.get(clip_id) or {}
        engine.messages[clip_id] = audio
        engine.message_entries[clip_id] = {
            "id": clip_id,
            "text": row.get("text") or clip_id,
            "priority": row.get("priority", 4),
            "category": "PHASE9",
            "generated": True,
        }
        added += 1
    return added


def _uid(value: Any) -> Optional[int]:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number else None


def _pick(uid: int, rows: list[dict[str, Any]], avoid: Optional[str]) -> Optional[dict[str, Any]]:
    ordered = sorted(rows, key=lambda row: row["id"])
    if not ordered:
        return None
    index = abs(int(uid)) % len(ordered)
    chosen = ordered[index]
    if avoid and chosen["id"] == avoid and len(ordered) > 1:
        chosen = ordered[(index + 1) % len(ordered)]
    return chosen


def formation_lap_pool() -> list[dict[str, Any]]:
    """Lines while ``safety_car_status`` is formation (3). Not race-start motivation."""
    return [row for row in CATALOG if row["group"] == "formation" and row["trigger"] == "formation_lap"]


def start_pool(total_laps: Optional[int]) -> list[dict[str, Any]]:
    """Race-start motivation at lights out (LGOT). The five-lights line stays out: the game does not send a light count."""
    rows = []
    for row in CATALOG:
        if row["group"] != "start":
            continue
        if row["trigger"] == "lights_unverified":
            continue
        if row["trigger"] == "race_start_long" and (total_laps is None or total_laps < LONG_RACE_LAPS):
            continue
        if row["trigger"] not in ("race_start", "race_start_long"):
            continue
        rows.append(row)
    return rows


def fuel_margin_is_short(remaining: Optional[float]) -> bool:
    """Deficit or margin under 1.5 laps. Exactly 0 / missing is unknown (not short)."""
    if remaining is None:
        return False
    try:
        laps = float(remaining)
    except (TypeError, ValueError):
        return False
    if laps == 0:
        return False
    if laps < 0:
        return True
    return laps < 1.5


def final_pool(*, fuel_short: bool, damaged: bool, close: bool, push: bool = False) -> list[dict[str, Any]]:
    if damaged or fuel_short:
        triggers = {"final_careful"}
    elif close:
        triggers = {"final_close"}
    elif push:
        triggers = {"final_push"}
    else:
        triggers = {"final"}
    return [row for row in CATALOG if row["group"] == "final" and row["trigger"] in triggers]


@dataclass
class Cue:
    clip_id: str
    text: str
    lap: int
    kind: str


class RaceCues:
    """One start line and one final-lap line per session. In memory only."""

    def __init__(self) -> None:
        self.uid: Optional[int] = None
        self.formation_done = False
        self.start_done = False
        self.green_done = False
        self.final_done = False
        self.saw_formation = False
        self.last_lap: Optional[int] = None
        self.last_clip: Optional[str] = None

    def consider(self, telemetry: Mapping[str, Any]) -> Optional[Cue]:
        uid = _uid(telemetry.get("session_uid"))
        if uid is None:
            return None
        if uid != self.uid:
            self.__init__()
            self.uid = uid
        session = telemetry.get("session") if isinstance(telemetry.get("session"), dict) else {}
        try:
            session_type = int(session.get("session_type"))
        except (TypeError, ValueError):
            return None
        if session_type not in RACE_SESSIONS:
            return None
        lap = _live_lap(telemetry)
        if lap is None:
            return None
        # Track lap progression but do not reset done flags on flashback.
        # One-shot informational messages (start, final lap) should not repeat.
        self.last_lap = lap
        try:
            safety = int(session.get("safety_car_status") or 0)
        except (TypeError, ValueError):
            safety = 0
        try:
            total = int(session.get("total_laps") or 0)
        except (TypeError, ValueError):
            total = 0
        if _finished(telemetry):
            return None
        from telemetry.formation_hold import in_formation_hold

        in_hold = in_formation_hold(dict(telemetry)) or safety == FORMATION
        if in_hold and not self.formation_done:
            self.saw_formation = True
            chosen = _pick(uid, formation_lap_pool(), self.last_clip)
            if chosen is None:
                return None
            self.formation_done = True
            self.last_clip = chosen["id"]
            return Cue(chosen["id"], chosen["text"], lap, "formation")
        if (
            safety == 0
            and self.saw_formation
            and self.formation_done
            and not self.start_done
            and lap <= 1
        ):
            chosen = _pick(uid, start_pool(total or None), self.last_clip)
            if chosen is None:
                return None
            self.start_done = True
            self.last_clip = chosen["id"]
            return Cue(chosen["id"], chosen["text"], lap, "start")
        if safety == 0 and not self.start_done and not self.green_done and lap <= 1 and not self.saw_formation:
            from telemetry.formation_hold import pre_race_start_cue_hold

            if pre_race_start_cue_hold(dict(telemetry)):
                return None
            greens = [row for row in CATALOG if row["group"] == "green"]
            chosen = _pick(uid, greens, self.last_clip)
            if chosen is None:
                return None
            self.green_done = True
            self.last_clip = chosen["id"]
            return Cue(chosen["id"], chosen["text"], lap, "green")
        if total >= 2 and lap == total and safety == 0 and not self.final_done:
            return self._final(telemetry, uid, lap)
        return None

    def _final(self, telemetry: Mapping[str, Any], uid: int, lap: int) -> Optional[Cue]:
        fuel = telemetry.get("fuel") if isinstance(telemetry.get("fuel"), dict) else {}
        raw = fuel.get("fuel_surplus_laps", fuel.get("remaining_laps"))
        remaining: Optional[float]
        if raw is None:
            remaining = None
        else:
            try:
                remaining = float(raw)
            except (TypeError, ValueError):
                remaining = None
        fuel_short = fuel_margin_is_short(remaining)
        damage = telemetry.get("car_damage") if isinstance(telemetry.get("car_damage"), dict) else {}
        try:
            wing = int(damage.get("front_wing_damage") or 0)
        except (TypeError, ValueError):
            wing = 0
        gap = _gap_ahead(telemetry)
        chosen = _pick(
            uid,
            final_pool(
                fuel_short=fuel_short,
                damaged=wing >= 30,
                close=gap is not None and gap < 1500,
                push=gap is not None and 1500 <= gap <= 4000 and not fuel_short and wing < 30,
            ),
            self.last_clip,
        )
        if chosen is None:
            return None
        self.final_done = True
        self.last_clip = chosen["id"]
        return Cue(chosen["id"], chosen["text"], lap, "final")


def _live_lap(telemetry: Mapping[str, Any]) -> Optional[int]:
    lap = telemetry.get("lap") if isinstance(telemetry.get("lap"), dict) else {}
    try:
        number = int(lap.get("current_lap_num") or 0)
    except (TypeError, ValueError):
        return None
    return number if number >= 1 else None


def _gap_ahead(telemetry: Mapping[str, Any]) -> Optional[int]:
    race = telemetry.get("race_state") if isinstance(telemetry.get("race_state"), dict) else {}
    try:
        gap = int(race.get("delta_to_car_in_front") or 0)
    except (TypeError, ValueError):
        return None
    return gap if gap > 0 else None


def _finished(telemetry: Mapping[str, Any]) -> bool:
    index = telemetry.get("player_car_index")
    rows = telemetry.get("cars_progress")
    if not isinstance(rows, list):
        return False
    for row in rows:
        if not isinstance(row, dict):
            continue
        try:
            if int(row.get("index")) != int(index):
                continue
            return int(row.get("result_status") or 0) == 3
        except (TypeError, ValueError):
            continue
    return False
