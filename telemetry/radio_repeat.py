"""State-based radio repeat rules for lap radio (no timer cooldowns)."""
from __future__ import annotations
from typing import Any, Optional

# Speak the first warning when the margin is negative. Clear only above the
# positive hysteresis band so small wobble around zero does not re-arm.
FUEL_CRITICAL_ENTER_LAPS = 0.0
FUEL_CRITICAL_CLEAR_LAPS = 0.15
FUEL_CRITICAL_WORSEN_LAPS = 0.45
PIT_WINDOW_PREFIX = "pit_window:"
MEMORY_KEY_PIT_WINDOW = "pit_window"
_SAFETY_EVERY_LAP_CODES = frozenset({"tyres_limit"})
BOX_EPISODE_REMINDER_LAPS = 2

def memory_key(code: str) -> str:
    if code.startswith(PIT_WINDOW_PREFIX):
        return MEMORY_KEY_PIT_WINDOW
    return code

def window_fingerprint(
    window: Optional[dict[str, Any]],
    phase: str,
    strategy: Optional[dict[str, Any]] = None,
) -> str:
    if not isinstance(window, dict):
        return str(phase or "")
    compound = window.get("compound")
    try:
        first = int(window["first"])
        last = int(window["last"])
    except (KeyError, TypeError, ValueError):
        first = last = None
    target = window.get("target")
    reason = ""
    if isinstance(strategy, dict) and strategy.get("call_reason"):
        reason = str(strategy["call_reason"])
    return f"{first}-{last}-{compound}|{phase}|{target}|{reason}"

def fuel_severity_bucket(margin_laps: float) -> str:
    if margin_laps < -2.0:
        return "severe"
    if margin_laps < -1.0:
        return "deep"
    if margin_laps < 0.0:
        return "critical"
    return "marginal"

def _disarm_fuel(memory: dict[str, Any]) -> None:
    topics = memory.get("topics")
    if isinstance(topics, dict) and isinstance(topics.get("fuel_critical"), dict):
        topics["fuel_critical"]["armed"] = False

def sync_fuel_armed_state(memory: dict[str, Any], *, margin_laps: Optional[float], pitted: bool) -> None:
    """Disarm only. Fuel is armed in ``store_spoken_topic`` when the line is spoken."""
    if pitted or margin_laps is None:
        _disarm_fuel(memory)
        return
    if float(margin_laps) > FUEL_CRITICAL_CLEAR_LAPS:
        _disarm_fuel(memory)

def adjust_tyres_limit_hits(
    hits: list[dict[str, Any]],
    *,
    strategy: Optional[dict[str, Any]],
    live_lap: Optional[int],
    total_laps: Optional[int],
    pitted: bool,
) -> list[dict[str, Any]]:
    """Suppress ``tyres_limit`` when Phase 5 has no remaining stop before the flag."""
    if pitted or not any(h.get("code") == "tyres_limit" for h in hits):
        return hits
    if not isinstance(strategy, dict) or not strategy.get("available"):
        return hits
    kept = [h for h in hits if h.get("code") != "tyres_limit"]
    live = live_lap
    if live is None:
        try:
            live = int(strategy.get("lap"))
        except (TypeError, ValueError):
            live = None
    stops = strategy.get("stops")
    if isinstance(stops, list):
        if not stops:
            return kept
        future = []
        for item in stops:
            if not isinstance(item, dict):
                continue
            try:
                lap = int(item.get("lap"))
            except (TypeError, ValueError):
                continue
            if live is None or lap > int(live):
                future.append(lap)
        if not future:
            return kept
    if total_laps is not None and live is not None and int(total_laps) - int(live) <= 2:
        return kept
    return hits


def adjust_fuel_critical_hits(hits: list[dict[str, Any]], *, margin_laps: Optional[float], pitted: bool, memory: dict[str, Any]) -> list[dict[str, Any]]:
    kept = [h for h in hits if h.get("code") != "fuel_critical"]
    if pitted or margin_laps is None:
        _disarm_fuel(memory)
        return kept
    margin = float(margin_laps)
    prev = (memory.setdefault("topics", {}).get("fuel_critical") or {}) if isinstance(memory.get("topics"), dict) else {}
    armed = bool(prev.get("armed"))
    spoken_margin_f = None
    try:
        if prev.get("spoken_margin") is not None:
            spoken_margin_f = float(prev["spoken_margin"])
    except (TypeError, ValueError):
        pass
    if margin > FUEL_CRITICAL_CLEAR_LAPS:
        _disarm_fuel(memory)
        return kept
    # Not spoken yet (including a lap where another call won): say it once.
    if not armed or spoken_margin_f is None:
        if margin < FUEL_CRITICAL_ENTER_LAPS:
            kept.append(_fuel_hit(margin))
        return kept
    if margin < spoken_margin_f - FUEL_CRITICAL_WORSEN_LAPS:
        kept.append(_fuel_hit(margin, reminder="worsening"))
    return kept

def _fuel_hit(margin: float, *, reminder: Optional[str] = None) -> dict[str, Any]:
    hit = {"score": 5, "code": "fuel_critical", "line": "Fuel is critical. Save fuel now.", "token": fuel_severity_bucket(margin), "fuel_margin_laps": margin}
    if reminder:
        hit["reminder"] = reminder
    return hit

def _strategy_stint_key(strategy: Optional[dict[str, Any]]) -> str:
    if not isinstance(strategy, dict):
        return ""
    basis = strategy.get("cost_basis") if isinstance(strategy.get("cost_basis"), dict) else {}
    compound = basis.get("current_compound")
    if compound is not None:
        return str(compound)
    stops = strategy.get("stops")
    if isinstance(stops, list) and stops:
        first = stops[0]
        if isinstance(first, dict) and first.get("compound") is not None:
            return str(first["compound"])
    return ""

def _window_span(strategy: Optional[dict[str, Any]]) -> str:
    if not isinstance(strategy, dict):
        return ""
    raw = strategy.get("pit_window")
    if not isinstance(raw, dict):
        return ""
    try:
        return f"{int(raw['first_lap'])}-{int(raw['last_lap'])}"
    except (KeyError, TypeError, ValueError):
        return ""

def box_call_token(strategy: Optional[dict[str, Any]], repair_reasons: list[str]) -> str:
    repairs = "|".join(repair_reasons) if repair_reasons else ""
    if not isinstance(strategy, dict):
        return f"|{repairs}"
    reason = str(strategy.get("call_reason") or "")
    stint = _strategy_stint_key(strategy)
    window = _window_span(strategy)
    if reason in ("mandatory", "only_option"):
        last = ""
        raw = strategy.get("pit_window")
        if isinstance(raw, dict) and raw.get("last_lap") is not None:
            last = str(raw["last_lap"])
        return f"mandatory|{last}|{stint}|{repairs}"
    if reason == "window_closing" and strategy.get("mandatory_stop"):
        return f"mandatory_closing|{window}|{stint}|{repairs}"
    if reason in ("box_now_cheaper", "window_hysteresis", "window_closing"):
        return f"{reason}|{stint}|{repairs}"
    return f"{reason}|{stint}|{window}|{repairs}"

def enrich_box_hit(hit: dict[str, Any], *, strategy, live_lap: int, repair_reasons: list[str], prev_topic, lap: int) -> None:
    hit["token"] = box_call_token(strategy, repair_reasons)
    token = str(hit.get("token") or "")
    imminent = False
    if isinstance(strategy, dict):
        if strategy.get("box_this_lap"):
            imminent = True
        elif isinstance(strategy.get("pit_window"), dict):
            try:
                pw = strategy["pit_window"]
                first = int(pw["first_lap"])
                last = int(pw["last_lap"])
                if first < last and int(lap) >= last:
                    if token.startswith("mandatory_closing|"):
                        prev_lap = None
                        if isinstance(prev_topic, dict) and prev_topic.get("lap") is not None:
                            prev_lap = int(prev_topic["lap"])
                        if int(lap) == last and (prev_lap is None or prev_lap <= last - 2):
                            imminent = True
                    else:
                        imminent = True
            except (KeyError, TypeError, ValueError):
                pass
    if (
        not hit.get("reminder")
        and isinstance(prev_topic, dict)
        and prev_topic.get("armed")
        and str(prev_topic.get("token") or "") == token
        and token.startswith(("box_now_cheaper|", "window_closing|", "window_hysteresis|"))
    ):
        try:
            since = int(lap) - int(prev_topic.get("lap"))
            last_rem = prev_topic.get("reminder_lap")
            since_rem = int(lap) - int(last_rem) if last_rem is not None else since
        except (TypeError, ValueError):
            since = 0
            since_rem = 0
        if since >= BOX_EPISODE_REMINDER_LAPS and since_rem >= BOX_EPISODE_REMINDER_LAPS:
            hit["reminder"] = "still_box"
            hit["line"] = "Box, box. This is the stop."
    ignored = isinstance(prev_topic, dict) and prev_topic.get("armed") and int(lap) == int(prev_topic.get("lap")) + 1
    hit["pit_imminent"] = imminent
    hit["essential_ignored"] = ignored

def pit_window_context_reminder(*, window_radio, strategy, live_lap: int, wear_delta, tyre_age):
    if not isinstance(window_radio, dict) or not window_radio.get("announced"):
        return None
    from telemetry.pit_window_radio import _window_from_strategy
    window = _window_from_strategy(strategy) if isinstance(strategy, dict) else None
    if window is None:
        return None
    phase = str(window_radio.get("announced") or "")
    fp = window_fingerprint(window, phase, strategy)
    try:
        last = int(window["last"])
    except (KeyError, TypeError, ValueError):
        return None
    if int(live_lap) == last - 1 and phase == "open":
        return {"score": 4, "code": "pit_window:closing", "priority_code": "pit_window_now", "line": "Pit window closing. One lap remaining. Recommend boxing soon.", "token": phase, "window_fp": fp, "reminder": "window_last_lap_approach"}
    if phase == "open" and wear_delta is not None and tyre_age is not None and wear_delta >= 1.5 and tyre_age >= 10:
        return {
            "score": 4,
            "code": f"pit_window:{phase}",
            "priority_code": "pit_window_now",
            "line": f"Wear is climbing. Box on lap {window.get('target')}. Box when ready.",
            "token": phase,
            "window_fp": fp,
            "reminder": "wear_threshold",
        }
    return None

def call_is_new(hit, memory, lap, *, mode_gap: int, modes):
    code = str(hit.get("code") or "")
    # Race control is spoken by plan_track_radio and is never a repeatable topic.
    # Driver questions and holding lines are turns, not lap-radio state.
    if code.startswith("track:") or code in {"talkback", "talkback_ack"}:
        return True
    if hit.get("suppressed") or int(hit.get("score") or 0) < 4:
        return False
    topics = memory.get("topics") if isinstance(memory.get("topics"), dict) else {}
    prev = topics.get(memory_key(code))
    if code == "weather:crossover_box":
        cross = topics.get("weather_crossover_box")
        cross = cross if isinstance(cross, dict) else {}
        if hit.get("reminder"):
            try:
                last = int(cross.get("last_queued_lap") or (prev.get("lap") if isinstance(prev, dict) else 0) or 0)
            except (TypeError, ValueError):
                last = 0
            if lap is None:
                return False
            cur = int(lap)
            if hit.get("reminder") == "wet_crossover_next":
                try:
                    armed = int(cross.get("armed_lap") or 0)
                except (TypeError, ValueError):
                    armed = 0
                return cur == armed + 1
            if hit.get("reminder") == "wet_crossover_cadence":
                from telemetry.wet_weather_radio import crossover_reminder_lap

                try:
                    armed = int(cross.get("armed_lap") or 0)
                except (TypeError, ValueError):
                    armed = 0
                return crossover_reminder_lap(armed_lap=armed, live_lap=cur) and cur > armed + 1
            return False
        if not isinstance(prev, dict) or not prev.get("armed"):
            return True
        return str(hit.get("token")) != str(prev.get("token"))
    if code.startswith("weather:"):
        if not isinstance(prev, dict) or not prev.get("armed"):
            return True
        return str(hit.get("token")) != str(prev.get("token"))
    if code.startswith("repair:") or code in _SAFETY_EVERY_LAP_CODES:
        return not isinstance(prev, dict) or not prev.get("armed") or (lap is not None and int(lap) > int(prev.get("lap")))
    if code == "fuel_critical":
        if hit.get("reminder"):
            return True
        if not isinstance(prev, dict) or not prev.get("armed"):
            return True
        if prev.get("spoken_margin") is None:
            return True
        return str(hit.get("token")) != str(prev.get("token"))
    if code.startswith(PIT_WINDOW_PREFIX):
        if hit.get("reminder"):
            if not isinstance(prev, dict) or not prev.get("armed"):
                return True
            if (
                str(hit.get("reminder")) == str(prev.get("last_reminder"))
                and str(hit.get("window_fp")) == str(prev.get("window_fp"))
            ):
                return False
            return True
        if not isinstance(prev, dict) or not prev.get("armed"):
            return True
        if str(hit.get("window_fp")) != str(prev.get("window_fp")) or str(hit.get("token")) != str(prev.get("phase")):
            return True
        return False
    if not isinstance(prev, dict) or not prev.get("armed"):
        if code in modes and isinstance(prev, dict) and lap is not None:
            try:
                if int(lap) - int(prev.get("lap")) < mode_gap:
                    return False
            except (TypeError, ValueError):
                pass
        return True
    if code == "box":
        token = str(hit.get("token") or "")
        if hit.get("reminder"):
            if not isinstance(prev, dict) or not prev.get("armed"):
                return True
            if str(hit.get("reminder")) == str(prev.get("last_reminder")):
                return False
            return True
        if token.strip("|") == "":
            return lap is not None and int(lap) > int(prev.get("lap"))
        if token.startswith("mandatory|") and not token.startswith("mandatory_closing"):
            return lap is not None and int(lap) > int(prev.get("lap"))
        if token.startswith("mandatory_closing|"):
            if not hit.get("pit_imminent"):
                return False
            return token != str(prev.get("token") or "") or (
                lap is not None and int(lap) > int(prev.get("lap"))
            )
        if not isinstance(prev, dict) or not prev.get("armed"):
            return True
        if token != str(prev.get("token") or ""):
            return True
        return False
    if int(hit.get("score") or 0) >= 5:
        return lap is not None and int(lap) > int(prev.get("lap"))
    if code in ("behind_close", "ahead_close", "window"):
        try:
            return float(hit.get("token")) < float(prev.get("token"))
        except (TypeError, ValueError):
            return False
    return False

def store_spoken_topic(topics, hit, lap):
    code = str(hit.get("code") or "")
    key = memory_key(code)
    row = {"lap": None if lap is None else int(lap), "token": hit.get("token"), "armed": True, "score": int(hit.get("score") or 0), "code": code}
    if code.startswith(PIT_WINDOW_PREFIX):
        row["window_fp"] = hit.get("window_fp")
        row["phase"] = hit.get("token")
        if hit.get("reminder"):
            row["last_reminder"] = hit.get("reminder")
    if code == "fuel_critical" and hit.get("fuel_margin_laps") is not None:
        row["spoken_margin"] = hit.get("fuel_margin_laps")
    if code == "box":
        if hit.get("reminder"):
            row["last_reminder"] = hit.get("reminder")
            row["reminder_lap"] = lap
        if hit.get("essential_ignored"):
            row["ignore_reminded"] = True
    topics[key] = row