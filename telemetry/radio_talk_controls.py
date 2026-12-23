"""Driver-requested lap-radio verbosity (Build 2.2 PR B). Critical calls are never muted."""
from __future__ import annotations

from typing import Any, Mapping, Optional

MODE_NORMAL = "normal"
MODE_QUIET_LAP = "quiet_lap"
MODE_CRITICAL_ONLY = "critical"

_TALK_STAMP_KEYS = ("talk_mode", "talk_mode_until_lap", "talk_mode_quiet_live_lap")

_CRITICAL_SCORE = 5


def clear_talk_control_stamps(controls: Optional[dict[str, Any]]) -> dict[str, Any]:
    """Remove quiet/critical stamps (session change or flashback)."""
    base = dict(controls or {})
    base.pop("talk_mode_until_lap", None)
    base.pop("talk_mode_quiet_live_lap", None)
    if str(base.get("talk_mode") or MODE_NORMAL) in (MODE_QUIET_LAP, MODE_CRITICAL_ONLY):
        base["talk_mode"] = MODE_NORMAL
    elif "talk_mode" not in base:
        base["talk_mode"] = MODE_NORMAL
    return base


def sync_talk_controls_for_session(
    brief: Mapping[str, Any],
    *,
    session_uid: Any,
    write: bool = False,
    path: Any = None,
) -> dict[str, Any]:
    """Drop stale talk-control stamps when the brief belongs to another session."""
    from telemetry.race_brief import write_brief

    uid = None if session_uid in (None, "") else str(session_uid)
    stored_raw = brief.get("session_uid")
    stored_uid = None if stored_raw in (None, "") else str(stored_raw)
    if uid is None:
        return dict(brief)
    if stored_uid is not None and stored_uid == uid:
        return dict(brief)
    controls = brief.get("driver_controls") if isinstance(brief.get("driver_controls"), dict) else {}
    out = {**dict(brief), "session_uid": uid, "driver_controls": clear_talk_control_stamps(controls)}
    if write:
        write_brief(out, path)
    return out


def parse_talk_control(question: str) -> Optional[str]:
    folded = " ".join(str(question or "").lower().split())
    if re_quiet(folded):
        return MODE_QUIET_LAP
    if re_critical_only(folded):
        return MODE_CRITICAL_ONLY
    if re_normal(folded):
        return MODE_NORMAL
    return None


def re_quiet(folded: str) -> bool:
    import re

    return re.search(r"\bquiet for (?:a |one )?lap\b", folded) is not None


def re_critical_only(folded: str) -> bool:
    import re

    return re.search(r"\b(only critical calls|critical calls only)\b", folded) is not None


def re_normal(folded: str) -> bool:
    import re

    return re.search(r"\b(normal radio|full radio|radio back to normal)\b", folded) is not None


def apply_mode(brief: Mapping[str, Any], mode: str, *, live_lap: Optional[int] = None) -> dict[str, Any]:
    out = dict(brief)
    controls = dict(out.get("driver_controls") or {})
    controls["talk_mode"] = mode
    if mode == MODE_QUIET_LAP and live_lap is not None:
        # Live lap N completes as brief/radio live_lap N+1; mute only that stamped call.
        stamped = int(live_lap) + 1
        controls["talk_mode_quiet_live_lap"] = stamped
        controls["talk_mode_until_lap"] = stamped + 1
    else:
        controls.pop("talk_mode_until_lap", None)
        controls.pop("talk_mode_quiet_live_lap", None)
    out["driver_controls"] = controls
    return out


def effective_mode(brief: Mapping[str, Any], *, live_lap: Optional[int]) -> str:
    controls = brief.get("driver_controls") if isinstance(brief.get("driver_controls"), dict) else {}
    mode = str(controls.get("talk_mode") or MODE_NORMAL)
    until = controls.get("talk_mode_until_lap")
    try:
        if mode == MODE_QUIET_LAP and until is not None and live_lap is not None and int(live_lap) >= int(until):
            return MODE_NORMAL
    except (TypeError, ValueError):
        pass
    return mode


def radio_muted_for_mode(brief: Mapping[str, Any], hit: Mapping[str, Any], *, live_lap: Optional[int]) -> bool:
    """True when this hit must not open the radio under the current talk mode."""
    controls = brief.get("driver_controls") if isinstance(brief.get("driver_controls"), dict) else {}
    mode = effective_mode(brief, live_lap=live_lap)
    if mode == MODE_NORMAL:
        return False
    code = str(hit.get("code") or "")
    if code.startswith("track:") or code == "box":
        return False
    score = int(hit.get("score") or 0)
    if score >= _CRITICAL_SCORE:
        return False
    if mode == MODE_QUIET_LAP:
        quiet_for = controls.get("talk_mode_quiet_live_lap")
        try:
            if quiet_for is not None and live_lap is not None:
                return int(live_lap) == int(quiet_for)
        except (TypeError, ValueError):
            pass
        return True
    if mode == MODE_CRITICAL_ONLY:
        return score < _CRITICAL_SCORE
    return False