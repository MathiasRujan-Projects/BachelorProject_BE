"""Driver-requested lap-radio verbosity (Build 2.2 PR B). Critical calls are never muted."""
from __future__ import annotations

from typing import Any, Mapping, Optional

MODE_NORMAL = "normal"
MODE_QUIET_LAP = "quiet_lap"
MODE_CRITICAL_ONLY = "critical"

_CRITICAL_SCORE = 5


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