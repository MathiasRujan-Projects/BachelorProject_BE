"""Model, profile, and opponent-context facts beside RaceFacts.

Reads the Phase 5 brief (``forecast``, ``predictions``, strategy recommendation),
on-disk driver profile and preferences, and opponent pace from an existing
``RaceFacts`` build. Does not call ``forecast``, ``simulate``, ``decide``, or
``predict_bundle``. Missing or stale inputs stay absent and are named in
``ModelFacts.unknown``.
"""
from __future__ import annotations

import importlib.util
import sys
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping, Optional

from telemetry.driver_dna import load_preferences, load_profile
from telemetry.engineer_v2.contract import Fact, RaceFacts, SOURCE_PACE_DELTA

SOURCE_PHASE5_FORECAST = "phase5_forecast"
SOURCE_PHASE4_RIDGE = "phase4_ridge"
SOURCE_DRIVER_DNA = "driver_dna_v1"
SOURCE_ENGINEER_PREFS = "engineer_preferences_v1"
SOURCE_PHASE5_STRATEGY = "phase5_strategy"
SOURCE_PHASE8_SHADOW = "phase8_shadow"

_DECISION_STALE_S = 180.0
_FRESH_BRIEF_AGE_S = 12
_STALE_BRIEF_AGE_S = 600
_UNDERCUT_KEYS = frozenset(
    {"undercut_opportunity", "overcut_opportunity", "hold_strategy", "insufficient_evidence"}
)
_RADIO_STYLE_TO_TAG = {"minimal": "calm", "balanced": "focused", "detailed": "firm"}

MODEL_FACT_NAMES = (
    "tyre_laps_to_cliff",
    "fuel_margin_laps",
    "fuel_laps_left",
    "wear_rate_pct",
    "slope_ms_per_lap",
    "next_lap_time_ms",
    "next_wear_delta",
    "next_fuel_kg",
    "prediction_model_name",
    "driver_archetype",
    "driver_radio_style",
    "driver_radio_style_tag",
    "car_ahead_pace_delta_ms",
    "car_behind_pace_delta_ms",
    "undercut_overcut_threat",
)

_talkback_context = None


def _load_talkback_context() -> Any:
    global _talkback_context
    if _talkback_context is not None:
        return _talkback_context
    path = Path(__file__).resolve().parents[1] / "voice_talkback" / "context.py"
    name = "telemetry.engineer_v2._model_facts_talkback_context"
    module = sys.modules.get(name)
    if module is None:
        spec = importlib.util.spec_from_file_location(name, path)
        if spec is None or spec.loader is None:
            raise ImportError(f"cannot load {path}")
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    _talkback_context = module
    return module


def _mapping(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def _num(value: Any) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number:
        return None
    return number


def _int(value: Any) -> Optional[int]:
    number = _num(value)
    return int(number) if number is not None else None


def _prepare_brief(brief: Optional[Mapping[str, Any]], now: datetime) -> dict[str, Any]:
    data = dict(brief or {})
    stamp = data.get("updated_utc")
    if stamp == "fresh":
        moment = now - timedelta(seconds=_FRESH_BRIEF_AGE_S)
        data["updated_utc"] = moment.strftime("%Y-%m-%dT%H:%M:%S+00:00")
    elif stamp == "stale":
        moment = now - timedelta(seconds=_STALE_BRIEF_AGE_S)
        data["updated_utc"] = moment.strftime("%Y-%m-%dT%H:%M:%S+00:00")
    return data


def _decision_fresh(
    brief: Mapping[str, Any],
    telemetry: Mapping[str, Any],
    moment: datetime,
    *,
    race_facts: Optional[RaceFacts] = None,
) -> bool:
    if race_facts is not None:
        return bool(race_facts.decision_fresh)
    module = _load_talkback_context()
    fresh, _age = module._decision_fresh(brief, telemetry, moment, _DECISION_STALE_S)
    return bool(fresh)


def _model_fact(value: Any, source: str, *, fresh: bool, unit: Optional[str] = None) -> Fact:
    return Fact(value=value, source=source, fresh=fresh, unit=unit)


def _predictions_block(brief: Mapping[str, Any]) -> dict[str, Any]:
    top = brief.get("predictions")
    if isinstance(top, dict) and top:
        return top
    decision = brief.get("decision")
    if isinstance(decision, dict):
        nested = decision.get("predictions")
        if isinstance(nested, dict) and nested:
            return nested
    return {}


def _apply_forecast(
    out: ModelFacts,
    brief: Mapping[str, Any],
    *,
    decision_fresh: bool,
    missing: set[str],
) -> None:
    forecast = _mapping(brief.get("forecast"))
    if not forecast or not forecast.get("available") or not decision_fresh:
        for name in (
            "tyre_laps_to_cliff",
            "fuel_margin_laps",
            "fuel_laps_left",
            "wear_rate_pct",
            "slope_ms_per_lap",
        ):
            missing.add(name)
        return
    fields = (
        ("tyre_laps_to_cliff", forecast.get("tyre_laps_to_cliff"), "laps", _int),
        ("fuel_margin_laps", forecast.get("fuel_margin_laps"), "laps", _num),
        ("fuel_laps_left", forecast.get("fuel_laps_left"), "laps", _num),
        ("wear_rate_pct", forecast.get("wear_rate_pct"), "pct", _num),
        ("slope_ms_per_lap", forecast.get("slope_ms_per_lap"), "ms", _num),
    )
    for name, raw, unit, coerce in fields:
        if raw is None:
            missing.add(name)
            continue
        value = coerce(raw)
        if value is None:
            missing.add(name)
            continue
        if unit == "laps" and name == "tyre_laps_to_cliff":
            value = int(value)
        elif unit in ("laps", "pct", "ms") and isinstance(value, float):
            value = round(value, 3) if unit == "laps" else round(value, 1) if unit == "pct" else round(value, 1)
        setattr(out, name, _model_fact(value, SOURCE_PHASE5_FORECAST, fresh=True, unit=unit))


def _apply_predictions(
    out: ModelFacts,
    brief: Mapping[str, Any],
    *,
    decision_fresh: bool,
    missing: set[str],
) -> None:
    if not decision_fresh:
        missing.update(
            ("next_lap_time_ms", "next_wear_delta", "next_fuel_kg", "prediction_model_name")
        )
        return
    pred = _predictions_block(brief)
    if not pred:
        missing.update(
            ("next_lap_time_ms", "next_wear_delta", "next_fuel_kg", "prediction_model_name")
        )
        return
    mapping = (
        ("next_lap_time_ms", pred.get("next_lap_time_ms"), "ms", _int),
        ("next_wear_delta", pred.get("next_wear_delta"), "pct", _num),
        ("next_fuel_kg", pred.get("next_fuel_kg"), "kg", _num),
    )
    for name, raw, unit, coerce in mapping:
        if raw is None:
            missing.add(name)
            continue
        value = coerce(raw)
        if value is None:
            missing.add(name)
            continue
        if unit == "pct" and isinstance(value, float):
            value = round(value, 2)
        if unit == "kg" and isinstance(value, float):
            value = round(value, 2)
        setattr(out, name, _model_fact(value, SOURCE_PHASE4_RIDGE, fresh=True, unit=unit))
    model_name = pred.get("model_name")
    if model_name not in (None, ""):
        out.prediction_model_name = _model_fact(str(model_name), SOURCE_PHASE4_RIDGE, fresh=True)
    else:
        missing.add("prediction_model_name")


def _apply_profile(out: ModelFacts, backend: Optional[Path], missing: set[str]) -> None:
    profile = load_profile(backend)
    if not profile.get("available"):
        missing.update(("driver_archetype",))
        return
    archetype = _mapping(profile.get("archetype"))
    primary = archetype.get("primary")
    if primary in (None, ""):
        missing.add("driver_archetype")
        return
    out.driver_archetype = _model_fact(str(primary), SOURCE_DRIVER_DNA, fresh=True)

    prefs = load_preferences(backend)
    style = _mapping(prefs.get("radio_style"))
    style_value = style.get("value")
    if style_value in ("minimal", "balanced", "detailed"):
        out.driver_radio_style = _model_fact(str(style_value), SOURCE_ENGINEER_PREFS, fresh=True)
        tag = _RADIO_STYLE_TO_TAG.get(str(style_value))
        if tag:
            out.driver_radio_style_tag = _model_fact(tag, SOURCE_ENGINEER_PREFS, fresh=True)
    else:
        missing.add("driver_radio_style")


def _pace_delta_from_car(car: Any, *, slot: str, out: ModelFacts, missing: set[str]) -> None:
    if car is None:
        missing.add(slot)
        return
    if getattr(car, "source", "") == "leading" and slot == "car_ahead_pace_delta_ms":
        missing.add(slot)
        return
    delta = getattr(car, "pace_delta_per_lap_ms", None)
    if delta is None or not isinstance(delta, Fact) or not delta.fresh:
        missing.add(slot)
        return
    if delta.source != SOURCE_PACE_DELTA:
        missing.add(slot)
        return
    setattr(
        out,
        slot,
        _model_fact(delta.value, SOURCE_PACE_DELTA, fresh=True, unit="ms"),
    )


def _undercut_threat(
    brief: Mapping[str, Any],
    shadow: Optional[Mapping[str, Any]],
    *,
    decision_fresh: bool,
) -> tuple[Optional[str], Optional[str]]:
    strategy = _mapping(brief.get("strategy"))
    rec = strategy.get("recommendation")
    if decision_fresh and isinstance(rec, str) and rec in _UNDERCUT_KEYS:
        return rec, SOURCE_PHASE5_STRATEGY
    shadow_map = _mapping(shadow)
    shadow_strategy = _mapping(shadow_map.get("strategy"))
    shadow_rec = shadow_strategy.get("recommendation")
    if isinstance(shadow_rec, str) and shadow_rec in _UNDERCUT_KEYS:
        return shadow_rec, SOURCE_PHASE8_SHADOW
    return None, None


@dataclass
class ModelFacts:
    """ML, profile, and battle-context facts that RaceFacts does not carry."""

    tyre_laps_to_cliff: Optional[Fact] = None
    fuel_margin_laps: Optional[Fact] = None
    fuel_laps_left: Optional[Fact] = None
    wear_rate_pct: Optional[Fact] = None
    slope_ms_per_lap: Optional[Fact] = None
    next_lap_time_ms: Optional[Fact] = None
    next_wear_delta: Optional[Fact] = None
    next_fuel_kg: Optional[Fact] = None
    prediction_model_name: Optional[Fact] = None
    driver_archetype: Optional[Fact] = None
    driver_radio_style: Optional[Fact] = None
    driver_radio_style_tag: Optional[Fact] = None
    car_ahead_pace_delta_ms: Optional[Fact] = None
    car_behind_pace_delta_ms: Optional[Fact] = None
    undercut_overcut_threat: Optional[Fact] = None
    built_at_utc: Optional[str] = None
    unknown: list[str] = field(default_factory=list)

    def fact(self, name: str) -> Optional[Fact]:
        value = getattr(self, name, None)
        return value if isinstance(value, Fact) else None

    def public(self) -> dict[str, Any]:
        body: dict[str, Any] = {
            "built_at_utc": self.built_at_utc,
            "unknown": list(self.unknown),
        }
        for name in MODEL_FACT_NAMES:
            item = getattr(self, name)
            body[name] = None if item is None else item.public()
        return body


@dataclass(frozen=True)
class ComposedRaceFacts:
    """RaceFacts plus ModelFacts for ConversationLayer and policy consumers."""

    race: RaceFacts
    model: ModelFacts

    def fact(self, name: str) -> Optional[Fact]:
        item = self.race.fact(name)
        if item is not None:
            return item
        return self.model.fact(name)

    def unknown(self) -> list[str]:
        seen = set(self.race.unknown)
        extra = [name for name in self.model.unknown if name not in seen]
        return list(self.race.unknown) + extra

    def public(self) -> dict[str, Any]:
        return {"race": self.race.public(), "model": self.model.public(), "unknown": self.unknown()}


def build_model_facts(
    *,
    brief: Optional[Mapping[str, Any]] = None,
    telemetry: Optional[Mapping[str, Any]] = None,
    race_facts: Optional[RaceFacts] = None,
    shadow: Optional[Mapping[str, Any]] = None,
    backend: Optional[Path] = None,
    now: Optional[datetime] = None,
) -> ModelFacts:
    moment = now or datetime.now(timezone.utc)
    prepared = _prepare_brief(brief, moment)
    tel = _mapping(telemetry)
    missing: set[str] = set()
    out = ModelFacts(built_at_utc=moment.strftime("%Y-%m-%dT%H:%M:%S+00:00"))

    decision_fresh = _decision_fresh(prepared, tel, moment, race_facts=race_facts)
    _apply_forecast(out, prepared, decision_fresh=decision_fresh, missing=missing)
    _apply_predictions(out, prepared, decision_fresh=decision_fresh, missing=missing)
    _apply_profile(out, backend, missing)

    if race_facts is not None:
        _pace_delta_from_car(race_facts.car_ahead, slot="car_ahead_pace_delta_ms", out=out, missing=missing)
        _pace_delta_from_car(race_facts.car_behind, slot="car_behind_pace_delta_ms", out=out, missing=missing)
    else:
        missing.add("car_ahead_pace_delta_ms")
        missing.add("car_behind_pace_delta_ms")

    threat, threat_source = _undercut_threat(prepared, shadow, decision_fresh=decision_fresh)
    if threat and threat_source:
        out.undercut_overcut_threat = _model_fact(threat, threat_source, fresh=True)
    else:
        missing.add("undercut_overcut_threat")

    optional = frozenset({"driver_radio_style_tag", "prediction_model_name"})
    for name in MODEL_FACT_NAMES:
        if name in optional:
            continue
        if out.fact(name) is None and name not in missing:
            missing.add(name)
    out.unknown = [name for name in MODEL_FACT_NAMES if name in missing]
    return out


def merge_beside_race_facts(race: RaceFacts, model: Optional[ModelFacts] = None, **build_kwargs: Any) -> ComposedRaceFacts:
    """Attach model facts next to an existing RaceFacts snapshot (composition only)."""
    if model is None:
        model = build_model_facts(race_facts=race, **build_kwargs)
    return ComposedRaceFacts(race=race, model=model)