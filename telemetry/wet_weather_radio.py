"""Proactive wet-weather radio lines (one topic at a time via radio memory)."""
from __future__ import annotations

from typing import Any, Mapping, Optional

from telemetry.strategy_sim import INTER_COMPOUND, WET_COMPOUND, compound_label
from telemetry.wet_crossover import DEFAULT_CONFIG, _field_shares, _track_wet_now


def _fingerprint_forecast(snapshot: Mapping[str, Any]) -> str:
    rows = snapshot.get("forecast_samples") or []
    bits: list[str] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        bits.append(
            f"{row.get('minutes_ahead')}:{row.get('weather_code')}:{row.get('rain_percentage')}:{row.get('wet')}"
        )
    return "|".join(bits)


def _spoken_compound(name: Optional[str]) -> str:
    if not name:
        return "wet tyres"
    low = str(name).lower()
    if low in ("inter", "intermediate", "inters"):
        return "inters"
    if "wet" in low:
        return "wets"
    return low


def append_wet_weather_hits(
    hits: list[dict[str, Any]],
    memory: dict[str, Any],
    *,
    weather_snapshot: Optional[Mapping[str, Any]],
    crossover_trace: Optional[Mapping[str, Any]],
    field_tyres: Optional[Mapping[int, tuple[int, int]]],
    player_index: Optional[int],
    live_lap: int,
    pitted: bool,
    strategy: Optional[Mapping[str, Any]],
    session_weather: Optional[int] = None,
) -> list[dict[str, Any]]:
    if pitted:
        return hits
    topics = memory.setdefault("topics", {})
    shares = _field_shares(field_tyres, player_index=player_index)
    track_wet = _track_wet_now(session_weather, weather_snapshot)

    if isinstance(weather_snapshot, Mapping) and weather_snapshot.get("freshness_status") not in ("stale", "unclocked"):
        fp = _fingerprint_forecast(weather_snapshot)
        topic = topics.get("weather_forecast") if isinstance(topics.get("weather_forecast"), dict) else {}
        if fp and fp != topic.get("fingerprint"):
            wet = next((r for r in weather_snapshot.get("forecast_samples") or [] if isinstance(r, dict) and r.get("wet")), None)
            if wet is not None:
                try:
                    eta = int(wet.get("minutes_ahead"))
                    pct = int(wet.get("rain_percentage") or 0)
                except (TypeError, ValueError):
                    eta, pct = None, None
                if eta is not None and pct >= DEFAULT_CONFIG.forecast_rain_min_pct:
                    line = f"Rain expected in about {eta} minutes, {pct} percent."
                    hits.append(
                        {
                            "score": 4,
                            "code": "weather:forecast_rain",
                            "line": line,
                            "token": fp,
                            "memory_commit": {"weather_forecast": {"fingerprint": fp, "armed_lap": live_lap}},
                        }
                    )
                    if not track_wet:
                        ready_topic = topics.get("weather_inters_ready") if isinstance(topics.get("weather_inters_ready"), dict) else {}
                        if not ready_topic.get("armed"):
                            hits.append(
                                {
                                    "score": 3,
                                    "code": "weather:inters_ready",
                                    "line": "Inters ready. We'll call it when it starts.",
                                    "token": fp,
                                    "memory_commit": {"weather_inters_ready": {"armed": True, "fingerprint": fp}},
                                }
                            )

    if shares["inters"] >= DEFAULT_CONFIG.field_inters_share_box or shares["wets"] >= DEFAULT_CONFIG.field_wets_share_box:
        topic = topics.get("weather_field_tyres") if isinstance(topics.get("weather_field_tyres"), dict) else {}
        token = f"{shares['inters']:.2f}:{shares['wets']:.2f}"
        if token != topic.get("token"):
            pct_i = int(round(shares["inters"] * 100))
            pct_w = int(round(shares["wets"] * 100))
            line = f"Field on inters about {pct_i} percent, full wets about {pct_w} percent."
            hits.append(
                {
                    "score": 4,
                    "code": "weather:field_crossover",
                    "line": line,
                    "token": token,
                    "memory_commit": {"weather_field_tyres": {"token": token, "armed_lap": live_lap}},
                }
            )

    decision = (crossover_trace or {}).get("decision") if isinstance(crossover_trace, Mapping) else None
    strat_call = str((strategy or {}).get("call") or "").upper()
    call_reason = str((strategy or {}).get("call_reason") or "")
    crossover_active = call_reason == "wet_crossover" and strat_call == "BOX"
    if isinstance(decision, dict) and (crossover_active or strat_call == "BOX"):
        target = _spoken_compound(decision.get("target_compound_name") or compound_label(int(decision.get("target_compound") or INTER_COMPOUND)))
        rule = str((crossover_trace or {}).get("rule") or "crossover")
        token = f"{rule}:{target}"
        topic = topics.get("weather_crossover_box") if isinstance(topics.get("weather_crossover_box"), dict) else {}
        try:
            last_spoke = int(topic.get("last_queued_lap") or topic.get("armed_lap") or 0)
        except (TypeError, ValueError):
            last_spoke = 0
        first_cross = token != topic.get("token")
        remind = (
            crossover_active
            and token == topic.get("token")
            and live_lap - last_spoke >= DEFAULT_CONFIG.hysteresis_laps
        )
        if first_cross or remind:
            rain_bits = ""
            wet = next((r for r in (weather_snapshot or {}).get("forecast_samples") or [] if isinstance(r, dict) and r.get("wet")), None)
            if isinstance(wet, dict):
                try:
                    rain_bits = f" Rain is {int(wet.get('rain_percentage') or 0)} percent in {int(wet.get('minutes_ahead'))} minutes."
                except (TypeError, ValueError):
                    rain_bits = ""
            field_bits = ""
            if shares["inters"] >= DEFAULT_CONFIG.field_inters_share_box:
                field_bits = " Field is on inters."
            line = f"Box this lap for {target}.{field_bits}{rain_bits}".strip()
            hits.append(
                {
                    "score": 5 if first_cross else 4,
                    "code": "weather:crossover_box",
                    "line": line,
                    "token": token,
                    "memory_commit": {
                        "weather_crossover_box": {"token": token, "armed_lap": live_lap, "last_queued_lap": live_lap},
                    },
                }
            )
    return hits


def commit_wet_weather_memory(
    memory: dict[str, Any],
    *,
    chosen_code: str,
    hits: list[dict[str, Any]],
    spoke: bool,
) -> None:
    """Arm dedupe topics only when a wet line was actually queued."""
    if not spoke:
        return
    topics = memory.setdefault("topics", {})
    for hit in hits:
        if str(hit.get("code") or "") != chosen_code:
            continue
        commit = hit.get("memory_commit")
        if isinstance(commit, dict):
            topics.update(commit)
        break