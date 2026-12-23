"""
PHASE 4 — Decision Engine.

Consumes Race State + numeric ML predictions. Emits one action.
Never trains a model. Never reads L+1.

Live driving-mode scores (PUSH, ATTACK, MANAGE_TYRES, MANAGE_FUEL) use the
LORO-best naive baselines, not Ridge. Ridge fields stay on the payload for
diagnostics only.

Live BOX / STAY_OUT uses Phase 5 when the simulator is usable. When it is
not, the engine does not emit optional heuristic BOX from Ridge wear; only
critical observed tyre wear (or an explicit offline ridge-heuristic compare
mode) can BOX without Phase 5.

The ``confidence`` field is a quality indicator, not a calibrated
probability. Prediction quality uses out-of-sample MAE of the live naive
sources, not Ridge training MAE.

CLI is on ``telemetry.decision_replay``. This module is pure decision logic.
"""
from __future__ import annotations

import json
import math
import statistics
from dataclasses import asdict, dataclass, field
from functools import lru_cache
from typing import Any, Optional, Sequence

from telemetry.ml_models import ENGINE_MODEL, FEATURE_COLUMNS, is_usable_for_degradation, models_dir
from telemetry.race_state import LapSnapshot, is_green_lap

ENGINE_VERSION = "phase4_de_v4"

# Live default. "ridge" is offline comparison only (decision_replay --compare-scoring).
MODE_SOURCE_NAIVE = "naive"
MODE_SOURCE_RIDGE = "ridge"
MODE_RULES_V3 = "v3"
MODE_RULES_LEGACY = "legacy_v2"

# Live fallback when Phase 5 is missing. "ridge_heuristic" is offline comparison only.
BOX_FALLBACK_DEGRADED = "degraded_no_optional"
BOX_FALLBACK_RIDGE = "ridge_heuristic"

# Same a-priori cliff as Phase 5 (strategy_model.WEAR_CLIFF_PCT). Not fitted here.
WEAR_CLIFF_PCT = 70.0

# Live predictor quality uses LORO MAE of these naive sources, not Ridge train MAE.
LIVE_EVAL_MODELS: dict[str, str] = {
    "next_lap_time_ms": "naive_previous",
    "next_wear_delta": "naive_previous",
    "next_fuel_kg": "naive_rolling",
}
LIVE_MAE_SCALES: dict[str, float] = {
    "next_lap_time_ms": 1000.0,
    "next_wear_delta": 0.5,
    "next_fuel_kg": 0.15,
}
MIN_OOS_FOLDS = 15
MIN_OOS_N = 500
PREFERRED_PREDICTOR_EVAL = "eval_full_corpus_2026-11-10/metrics.json"

ACTIONS: tuple[str, ...] = (
    "STAY_OUT",
    "BOX",
    "PUSH",
    "MANAGE_TYRES",
    "MANAGE_FUEL",
    "ATTACK",
    "DEFEND",
    "NO_ACTION",
    "NOT_AVAILABLE",
)

# A priori constants. Not fitted on the seven races.
# Pit loss ~18 s is the PHASE 2.1 typical clean stop (inlap+box), not a per-race fit.
DEFAULT_PIT_LOSS_MS = 18_000.0
TYRE_AGE_BOX_START = 12.0
WEAR_BOX_THRESHOLD = 2.0
WEAR_MANAGE_THRESHOLD = 2.0
EARLY_STINT_LAPS = 4
PUSH_MARGIN_MS = 250.0
FUEL_SPIKE_RATIO = 1.12
# Fuel-to-finish. Observed early-stint burn already overstates remaining-race
# consumption (full tank, start laps), so the rate is not inflated. A 0.5-lap
# reserve covers measurement noise. Call only if the conservative margin is
# below this threshold. Not fitted on replay tallies.
FUEL_RATE_SAFETY = 1.00
FUEL_RESERVE_LAPS = 0.5
FUEL_CALL_MARGIN_LAPS = 0.5
FUEL_MIN_OBS = 3
FUEL_CRITICAL_LAPS_LEFT = 2.0
ATTACK_GAP_MS = 1_000.0
ATTACK_TREND_MS = 150.0
ATTACK_FLYER_MS = 800.0
ATTACK_MIN_STINT_LAPS = 3
MANAGE_TYRES_MIN_WEAR_OBS = 3
MANAGE_TYRES_URGENT_WEAR = 4.0
TIE_MARGIN = 0.25
MIN_MODE_SCORE = 0.15

# Score weights. Locked before looking at replay tallies. Not grid-searched.
DEFAULT_WEIGHTS: dict[str, float] = {
    "box_tyre_benefit_age": 0.5,
    "box_tyre_benefit_wear": 0.8,
    "box_pit_loss": 1.5,
    "box_position_risk": 0.4,
    "stay_reference": 0.0,
    "push_pace": 1.0,
    "manage_tyre": 1.0,
    "manage_fuel": 1.0,
    "attack_close": 1.0,
    "attack_pace": 0.5,
    "defend_lead": 1.0,
    "defend_gap": 0.5,
}


@dataclass(frozen=True)
class EngineConfig:
    weights: dict[str, float] = field(default_factory=lambda: dict(DEFAULT_WEIGHTS))
    pit_loss_ms: float = DEFAULT_PIT_LOSS_MS
    tyre_age_box_start: float = TYRE_AGE_BOX_START
    wear_box_threshold: float = WEAR_BOX_THRESHOLD
    wear_manage_threshold: float = WEAR_MANAGE_THRESHOLD
    early_stint_laps: int = EARLY_STINT_LAPS
    push_margin_ms: float = PUSH_MARGIN_MS
    fuel_spike_ratio: float = FUEL_SPIKE_RATIO
    attack_gap_ms: float = ATTACK_GAP_MS
    tie_margin: float = TIE_MARGIN
    min_mode_score: float = MIN_MODE_SCORE
    mode_prediction_source: str = MODE_SOURCE_NAIVE
    mode_rules: str = MODE_RULES_V3
    fuel_rate_safety: float = FUEL_RATE_SAFETY
    fuel_reserve_laps: float = FUEL_RESERVE_LAPS
    fuel_call_margin_laps: float = FUEL_CALL_MARGIN_LAPS
    fuel_min_obs: int = FUEL_MIN_OBS
    fuel_critical_laps_left: float = FUEL_CRITICAL_LAPS_LEFT
    attack_trend_ms: float = ATTACK_TREND_MS
    attack_flyer_ms: float = ATTACK_FLYER_MS
    attack_min_stint_laps: int = ATTACK_MIN_STINT_LAPS
    manage_tyres_min_wear_obs: int = MANAGE_TYRES_MIN_WEAR_OBS
    manage_tyres_urgent_wear: float = MANAGE_TYRES_URGENT_WEAR
    wear_cliff_pct: float = WEAR_CLIFF_PCT
    box_fallback: str = BOX_FALLBACK_DEGRADED
    predictor_eval_mae: Optional[dict[str, Optional[float]]] = None
    predictor_eval_meta: Optional[dict[str, Any]] = None
    load_predictor_eval: bool = True
    version: str = ENGINE_VERSION


@dataclass
class Predictions:
    next_lap_time_ms: Optional[float] = None
    next_wear_delta: Optional[float] = None
    next_fuel_kg: Optional[float] = None
    naive_next_lap_time_ms: Optional[float] = None
    naive_next_wear_delta: Optional[float] = None
    naive_next_fuel_kg: Optional[float] = None
    naive_rolling_next_fuel_kg: Optional[float] = None
    model_name: str = ENGINE_MODEL
    train_mae: dict[str, Optional[float]] = field(default_factory=dict)
    eval_mae: Optional[dict[str, Optional[float]]] = None
    eval_meta: Optional[dict[str, Any]] = None
    raw: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_bundle_output(cls, payload: dict[str, Any]) -> "Predictions":
        eval_mae = None
        if any(f"{t}__eval_mae" in payload for t in LIVE_EVAL_MODELS):
            eval_mae = {t: _f(payload.get(f"{t}__eval_mae")) for t in LIVE_EVAL_MODELS}
        return cls(
            next_lap_time_ms=_f(payload.get("next_lap_time_ms")),
            next_wear_delta=_f(payload.get("next_wear_delta")),
            next_fuel_kg=_f(payload.get("next_fuel_kg")),
            naive_next_lap_time_ms=_f(payload.get("next_lap_time_ms__naive_previous")),
            naive_next_wear_delta=_f(payload.get("next_wear_delta__naive_previous")),
            naive_next_fuel_kg=_f(payload.get("next_fuel_kg__naive_previous")),
            naive_rolling_next_fuel_kg=_f(payload.get("next_fuel_kg__naive_rolling")),
            model_name=str(payload.get("model_name") or ENGINE_MODEL),
            train_mae={
                "next_lap_time_ms": _f(payload.get("next_lap_time_ms__train_mae")),
                "next_wear_delta": _f(payload.get("next_wear_delta__train_mae")),
                "next_fuel_kg": _f(payload.get("next_fuel_kg__train_mae")),
            },
            eval_mae=eval_mae,
            eval_meta=payload.get("eval_meta") if isinstance(payload.get("eval_meta"), dict) else None,
            raw=payload,
        )


@dataclass
class GapContext:
    avg_delta_to_front_ms: Optional[float] = None
    avg_delta_to_leader_ms: Optional[float] = None


def _f(v: Any) -> Optional[float]:
    if v is None:
        return None
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    if math.isnan(x) or math.isinf(x):
        return None
    return x


def _finite(v: Optional[float]) -> bool:
    return v is not None and not math.isnan(v) and not math.isinf(v)


def _mode_source(cfg: EngineConfig) -> str:
    src = (cfg.mode_prediction_source or MODE_SOURCE_NAIVE).strip().lower()
    if src not in (MODE_SOURCE_NAIVE, MODE_SOURCE_RIDGE):
        raise ValueError(f"unknown mode_prediction_source: {cfg.mode_prediction_source!r}")
    return src


def _mode_rules(cfg: EngineConfig) -> str:
    rules = (cfg.mode_rules or MODE_RULES_V3).strip().lower()
    if rules not in (MODE_RULES_V3, MODE_RULES_LEGACY):
        raise ValueError(f"unknown mode_rules: {cfg.mode_rules!r}")
    return rules


def _box_fallback(cfg: EngineConfig) -> str:
    mode = (cfg.box_fallback or BOX_FALLBACK_DEGRADED).strip().lower()
    if mode not in (BOX_FALLBACK_DEGRADED, BOX_FALLBACK_RIDGE):
        raise ValueError(f"unknown box_fallback: {cfg.box_fallback!r}")
    return mode


def critical_tyre_condition(current: LapSnapshot, cfg: Optional[EngineConfig] = None) -> bool:
    """Observed tyre cliff. Independent of Ridge and of Phase 5 remaining-time."""
    cfg = cfg or EngineConfig()
    end = _f(current.wear_avg_end)
    return end is not None and float(end) >= float(cfg.wear_cliff_pct)


def strategy_safety_box(strategy: Optional[dict[str, Any]]) -> bool:
    """Mandatory / last-option / damage-repair BOX from Phase 5, not optional heuristic."""
    if not isinstance(strategy, dict):
        return False
    if strategy.get("mandatory_stop"):
        return True
    if strategy.get("call_reason") in ("mandatory", "only_option"):
        return True
    if strategy.get("repair_front_wing"):
        return True
    reasons = strategy.get("repair_reasons")
    return bool(reasons)


def phase5_wet_crossover_box(strategy: Optional[dict[str, Any]]) -> bool:
    """Phase 5 wet crossover BOX this lap (rule-based crossover, not Ridge heuristic)."""
    if not isinstance(strategy, dict) or not strategy.get("available"):
        return False
    return (
        strategy.get("call_reason") == "wet_crossover"
        and str(strategy.get("call") or "").upper() == "BOX"
        and bool(strategy.get("box_this_lap"))
    )


def count_valid_wear_obs(current: LapSnapshot, history: Optional[Sequence[LapSnapshot]]) -> int:
    """Usable tyre-degradation samples in the current stint at or before L."""
    hist = [s for s in (history or (current,)) if s.lap_number <= current.lap_number]
    if current.stint_id is None:
        members = [s for s in hist if s.vehicle_idx == current.vehicle_idx]
    else:
        members = [s for s in hist if s.stint_id == current.stint_id]
    n = 0
    for s in members:
        if is_usable_for_degradation(s, hist):
            n += 1
    return n


def manage_tyres_applicable(
    current: LapSnapshot,
    cfg: EngineConfig,
    history: Optional[Sequence[LapSnapshot]] = None,
) -> bool:
    if _mode_rules(cfg) == MODE_RULES_LEGACY:
        return True
    wear = _f(current.wear_delta_avg)
    if wear is not None and wear >= cfg.manage_tyres_urgent_wear:
        return True
    return count_valid_wear_obs(current, history) >= int(cfg.manage_tyres_min_wear_obs)


def _green_fuel_samples(
    current: LapSnapshot, history: Optional[Sequence[LapSnapshot]]
) -> list[float]:
    vals: list[float] = []
    for s in history or (current,):
        if s.lap_number > current.lap_number:
            continue
        if not is_green_lap(s):
            continue
        v = _f(s.fuel_consumed_kg)
        if v is not None and v > 0:
            vals.append(float(v))
    return vals


def fuel_to_finish(
    current: LapSnapshot,
    cfg: EngineConfig,
    features: Optional[dict[str, Optional[float]]] = None,
    forecast: Optional[dict[str, Any]] = None,
    total_laps: Optional[int] = None,
    history: Optional[Sequence[LapSnapshot]] = None,
) -> dict[str, Any]:
    """Conservative laps of fuel after the current completed lap.

    Prefer Phase 5 ``fuel_margin_laps`` when the forecast is available. Otherwise
    use remaining fuel, the median green-lap consumption so far, and configured
    race distance. Missing race distance or consumption does not invent a
    save-fuel call. Opening-lap burn is not projected to the flag until enough
    samples exist, unless remaining fuel is already critically low.
    """
    fuel = _f(current.fuel_at_end_kg)
    samples = _green_fuel_samples(current, history)
    n_obs = len(samples)
    if n_obs >= 1:
        rate = float(statistics.median(samples))
        rate_source = "median_green_fuel" if n_obs >= int(cfg.fuel_min_obs) else "mean_or_median_green_fuel"
    else:
        rate = _f(features.get("recent_fuel_mean_kg")) if features else None
        if rate is None:
            rate = _f(current.fuel_consumed_kg)
        rate_source = "recent_or_current"
    laps_remaining = None
    if total_laps is not None and int(total_laps) > 0:
        laps_remaining = max(0, int(total_laps) - int(current.lap_number))
    fc = forecast if isinstance(forecast, dict) else {}
    fc_margin = _f(fc.get("fuel_margin_laps")) if fc.get("available") else None
    if fc_margin is not None:
        conservative = float(fc_margin) - float(cfg.fuel_reserve_laps)
        return {
            "available": True,
            "source": "phase5_forecast",
            "remaining_fuel_kg": fuel,
            "rate_kg": rate,
            "rate_source": rate_source,
            "n_fuel_obs": n_obs,
            "laps_remaining": laps_remaining,
            "nominal_margin_laps": float(fc_margin),
            "conservative_margin_laps": conservative,
            "reason": None,
        }
    if laps_remaining is None:
        return {
            "available": False,
            "source": "unavailable",
            "remaining_fuel_kg": fuel,
            "rate_kg": rate,
            "rate_source": rate_source,
            "n_fuel_obs": n_obs,
            "laps_remaining": None,
            "nominal_margin_laps": None,
            "conservative_margin_laps": None,
            "reason": "missing_race_distance",
        }
    if laps_remaining <= 0:
        return {
            "available": False,
            "source": "unavailable",
            "remaining_fuel_kg": fuel,
            "rate_kg": rate,
            "rate_source": rate_source,
            "n_fuel_obs": n_obs,
            "laps_remaining": laps_remaining,
            "nominal_margin_laps": None,
            "conservative_margin_laps": None,
            "reason": "race_complete",
        }
    if fuel is None:
        return {
            "available": False,
            "source": "unavailable",
            "remaining_fuel_kg": None,
            "rate_kg": rate,
            "rate_source": rate_source,
            "n_fuel_obs": n_obs,
            "laps_remaining": laps_remaining,
            "nominal_margin_laps": None,
            "conservative_margin_laps": None,
            "reason": "missing_remaining_fuel",
        }
    if rate is None or rate <= 0:
        return {
            "available": False,
            "source": "unavailable",
            "remaining_fuel_kg": fuel,
            "rate_kg": rate,
            "rate_source": rate_source,
            "n_fuel_obs": n_obs,
            "laps_remaining": laps_remaining,
            "nominal_margin_laps": None,
            "conservative_margin_laps": None,
            "reason": "missing_consumption_rate",
        }
    fuel_laps_left = float(fuel) / float(rate)
    critical = fuel_laps_left < float(cfg.fuel_critical_laps_left)
    if n_obs < int(cfg.fuel_min_obs) and not critical:
        return {
            "available": False,
            "source": "unavailable",
            "remaining_fuel_kg": fuel,
            "rate_kg": float(rate),
            "rate_source": rate_source,
            "n_fuel_obs": n_obs,
            "laps_remaining": laps_remaining,
            "nominal_margin_laps": None,
            "conservative_margin_laps": None,
            "reason": "insufficient_consumption_samples",
        }
    rate_adj = float(rate) * float(cfg.fuel_rate_safety)
    nominal = fuel_laps_left - float(laps_remaining)
    conservative = float(fuel) / rate_adj - float(laps_remaining) - float(cfg.fuel_reserve_laps)
    return {
        "available": True,
        "source": "observed_fuel_to_finish_critical" if critical and n_obs < int(cfg.fuel_min_obs) else "observed_fuel_to_finish",
        "remaining_fuel_kg": fuel,
        "rate_kg": float(rate),
        "rate_source": rate_source,
        "rate_adj_kg": rate_adj,
        "n_fuel_obs": n_obs,
        "laps_remaining": laps_remaining,
        "nominal_margin_laps": nominal,
        "conservative_margin_laps": conservative,
        "reason": None,
    }


def _attack_observed_pace(current: LapSnapshot, cfg: EngineConfig) -> tuple[float, str]:
    """Causal stint-baseline trend. A single flyer does not count as overtaking pace."""
    lis = current.lap_in_stint
    if lis is None or int(lis) < int(cfg.attack_min_stint_laps):
        return 0.0, "insufficient_prior_laps"
    baseline_delta = _f(current.pace_delta_from_stint_baseline_ms)
    if baseline_delta is None:
        return 0.0, "insufficient_prior_laps"
    advantage_ms = -float(baseline_delta)
    if advantage_ms < float(cfg.attack_trend_ms):
        return 0.0, "observed_stint_baseline"
    prev = _f(current.delta_previous_lap_ms)
    if prev is not None and float(prev) <= -float(cfg.attack_flyer_ms):
        return 0.0, "single_lap_flyer"
    return max(0.0, advantage_ms / 1000.0), "observed_stint_baseline"


def _mode_pace_ms(
    current: LapSnapshot, pred: Predictions, cfg: EngineConfig
) -> tuple[Optional[float], str]:
    """Pace input for PUSH/ATTACK. Live default is naive previous, never silent Ridge."""
    if _mode_source(cfg) == MODE_SOURCE_RIDGE:
        if _finite(pred.next_lap_time_ms):
            return float(pred.next_lap_time_ms), "ridge"
        return None, "unavailable"
    if _finite(pred.naive_next_lap_time_ms):
        return float(pred.naive_next_lap_time_ms), "naive_previous"
    obs = _f(current.lap_time_ms)
    if obs is not None:
        return float(obs), "observed_lap_time"
    return None, "unavailable"


def _mode_wear_delta(
    current: LapSnapshot,
    pred: Predictions,
    cfg: EngineConfig,
    *,
    allow_observed: bool = True,
) -> tuple[Optional[float], str]:
    """Wear input for MANAGE_TYRES / PUSH wear cost. Live default is naive previous."""
    if _mode_source(cfg) == MODE_SOURCE_RIDGE:
        if _finite(pred.next_wear_delta):
            return float(pred.next_wear_delta), "ridge"
        if allow_observed:
            obs = _f(current.wear_delta_avg)
            if obs is not None:
                return float(obs), "observed_wear"
        return None, "unavailable"
    if _finite(pred.naive_next_wear_delta):
        return float(pred.naive_next_wear_delta), "naive_previous"
    if allow_observed:
        obs = _f(current.wear_delta_avg)
        if obs is not None:
            return float(obs), "observed_wear"
    return None, "unavailable"


def _mode_fuel_kg(
    current: LapSnapshot,
    pred: Predictions,
    cfg: EngineConfig,
    features: Optional[dict[str, Optional[float]]] = None,
) -> tuple[Optional[float], str]:
    """Fuel input for MANAGE_FUEL. Live default is naive rolling, never silent Ridge."""
    if _mode_source(cfg) == MODE_SOURCE_RIDGE:
        if _finite(pred.next_fuel_kg):
            return float(pred.next_fuel_kg), "ridge"
        return None, "unavailable"
    if _finite(pred.naive_rolling_next_fuel_kg):
        return float(pred.naive_rolling_next_fuel_kg), "naive_rolling"
    if features:
        recent = _f(features.get("recent_fuel_mean_kg"))
        if recent is not None:
            return float(recent), "observed_recent_fuel_mean"
    obs = _f(current.fuel_consumed_kg)
    if obs is not None:
        return float(obs), "observed_fuel"
    return None, "unavailable"


def mode_scoring_inputs(
    current: LapSnapshot,
    pred: Predictions,
    cfg: EngineConfig,
    features: Optional[dict[str, Optional[float]]] = None,
) -> dict[str, Any]:
    pace_ms, pace_source = _mode_pace_ms(current, pred, cfg)
    wear, wear_source = _mode_wear_delta(current, pred, cfg)
    fuel_kg, fuel_source = _mode_fuel_kg(current, pred, cfg, features)
    return {
        "mode_prediction_source": _mode_source(cfg),
        "pace_ms": pace_ms,
        "pace_source": pace_source,
        "wear_delta": wear,
        "wear_source": wear_source,
        "fuel_kg": fuel_kg,
        "fuel_source": fuel_source,
    }


def input_quality(features: dict[str, Optional[float]]) -> float:
    present = 0
    for col in FEATURE_COLUMNS:
        if _finite(features.get(col)):
            present += 1
    return present / len(FEATURE_COLUMNS) if FEATURE_COLUMNS else 0.0


def pred_quality_from_mae(mae: Optional[float], scale: float) -> float:
    """1 / (1 + MAE/scale). Not a probability. Missing MAE is 0, not 0.5."""
    if mae is None or not _finite(mae) or scale <= 0:
        return 0.0
    return 1.0 / (1.0 + max(0.0, float(mae)) / scale)


def _missing_eval_meta(*, source_path: Optional[str] = None, reason: str = "missing") -> dict[str, Any]:
    return {
        "status": "missing",
        "stale": True,
        "missing": True,
        "protocol": None,
        "n_folds": None,
        "n": None,
        "models": dict(LIVE_EVAL_MODELS),
        "source_path": source_path,
        "kind": "quality_indicator",
        "reason": reason,
        "note": (
            "Live predictor quality uses LORO MAE of naive_previous pace/wear "
            "and naive_rolling fuel. Missing or stale metrics contribute 0, "
            "not a default 0.5. This is not a probability."
        ),
    }


def _eval_meta_from_metrics(metrics: dict[str, Any], source_path: str) -> tuple[dict[str, Optional[float]], dict[str, Any]]:
    loro = metrics.get("loro") if isinstance(metrics.get("loro"), dict) else {}
    agg = loro.get("aggregate") if isinstance(loro.get("aggregate"), dict) else {}
    mae: dict[str, Optional[float]] = {}
    for target, model in LIVE_EVAL_MODELS.items():
        block = ((agg.get(target) or {}).get("models") or {}).get(model) or {}
        mae[target] = _f(block.get("mae")) if isinstance(block, dict) else None
    n_folds = loro.get("n_folds")
    n = (agg.get("next_lap_time_ms") or {}).get("n") if isinstance(agg.get("next_lap_time_ms"), dict) else None
    missing = any(mae[t] is None for t in LIVE_EVAL_MODELS)
    try:
        folds_ok = n_folds is not None and int(n_folds) >= MIN_OOS_FOLDS
    except (TypeError, ValueError):
        folds_ok = False
    try:
        n_ok = n is not None and int(n) >= MIN_OOS_N
    except (TypeError, ValueError):
        n_ok = False
    stale = missing or not folds_ok or not n_ok
    status = "missing" if missing else ("stale" if stale else "ok")
    meta = {
        "status": status,
        "stale": stale,
        "missing": missing,
        "protocol": loro.get("protocol") or "leave_one_race_out",
        "n_folds": n_folds,
        "n": n,
        "models": dict(LIVE_EVAL_MODELS),
        "source_path": source_path,
        "kind": "quality_indicator",
        "reason": None if status == "ok" else status,
        "note": (
            "LORO MAE of the live naive predictors. Not Ridge training MAE. "
            "Not a calibrated probability."
        ),
    }
    return mae, meta


@lru_cache(maxsize=1)
def load_predictor_eval_table() -> tuple[dict[str, Optional[float]], dict[str, Any]]:
    """Read frozen LORO metrics for live naive sources. Does not train or promote."""
    preferred = models_dir() / PREFERRED_PREDICTOR_EVAL
    fallback = models_dir() / "metrics.json"
    for path in (preferred, fallback):
        if not path.is_file():
            continue
        try:
            metrics = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(metrics, dict):
            continue
        return _eval_meta_from_metrics(metrics, str(path))
    return {}, _missing_eval_meta(reason="no_metrics_file")


def resolve_predictor_eval(
    pred: Predictions, cfg: EngineConfig
) -> tuple[dict[str, Optional[float]], dict[str, Any]]:
    if cfg.predictor_eval_mae is not None:
        meta = dict(cfg.predictor_eval_meta or {})
        meta.setdefault("kind", "quality_indicator")
        meta.setdefault("models", dict(LIVE_EVAL_MODELS))
        meta.setdefault("status", "injected")
        meta.setdefault("stale", bool(meta.get("stale")))
        meta.setdefault("missing", bool(meta.get("missing")))
        return dict(cfg.predictor_eval_mae), meta
    if pred.eval_mae is not None:
        meta = dict(pred.eval_meta or {})
        meta.setdefault("kind", "quality_indicator")
        meta.setdefault("models", dict(LIVE_EVAL_MODELS))
        missing = any(_f(pred.eval_mae.get(t)) is None for t in LIVE_EVAL_MODELS)
        meta.setdefault("missing", missing)
        meta.setdefault("stale", bool(meta.get("stale")) or missing)
        meta.setdefault("status", meta.get("status") or ("missing" if missing else "injected"))
        return dict(pred.eval_mae), meta
    if not cfg.load_predictor_eval:
        return {}, _missing_eval_meta(reason="load_disabled")
    return load_predictor_eval_table()


def live_predictor_quality(
    mae: dict[str, Optional[float]], meta: dict[str, Any]
) -> float:
    """OOS quality of the live naive sources. 0 when missing or stale. Not a probability."""
    if meta.get("missing") or meta.get("stale") or meta.get("status") in ("missing", "stale"):
        return 0.0
    parts = [
        pred_quality_from_mae(mae.get(target), LIVE_MAE_SCALES[target])
        for target in LIVE_EVAL_MODELS
    ]
    return sum(parts) / len(parts) if parts else 0.0


def prediction_quality(pred: Predictions, cfg: Optional[EngineConfig] = None) -> float:
    mae, meta = resolve_predictor_eval(pred, cfg or EngineConfig())
    return live_predictor_quality(mae, meta)


def completeness_ratio(state: dict[str, Any]) -> float:
    comp = (state.get("data_quality") or {}).get("completeness") or {}
    ratio = comp.get("ratio")
    if _finite(_f(ratio)):
        return float(ratio)
    return 0.0


def pit_entry_before_finish(current: LapSnapshot, total_laps: Optional[int]) -> bool:
    """True when a BOX after completed lap L can still pit at the end of L+1 before the flag.

    Stop convention: pit entry at the end of L+1, new tyres from L+2. A call whose
    entry lap is the last racing lap or later cannot occur before the finish.
    Unknown ``total_laps`` does not invent a suppression.
    """
    if total_laps is None:
        return True
    try:
        t = int(total_laps)
    except (TypeError, ValueError):
        return True
    if t <= 0:
        return True
    return int(current.lap_number) + 1 < t


def applicable_actions(
    current: LapSnapshot,
    pred: Predictions,
    gaps: GapContext,
    cfg: Optional[EngineConfig] = None,
    history: Optional[Sequence[LapSnapshot]] = None,
    features: Optional[dict[str, Optional[float]]] = None,
    forecast: Optional[dict[str, Any]] = None,
    total_laps: Optional[int] = None,
) -> list[str]:
    cfg = cfg or EngineConfig()
    if not is_green_lap(current):
        return ["NOT_AVAILABLE"]
    out: list[str] = ["STAY_OUT", "NO_ACTION"]
    age = current.tyre_age_at_start
    lis = current.lap_in_stint
    early_ok = lis is not None and int(lis) >= cfg.early_stint_laps
    if pit_entry_before_finish(current, total_laps) and critical_tyre_condition(current, cfg):
        out.append("BOX")
    elif (
        pit_entry_before_finish(current, total_laps)
        and _box_fallback(cfg) == BOX_FALLBACK_RIDGE
        and age is not None
        and early_ok
        and pred.next_wear_delta is not None
    ):
        out.append("BOX")
    out.append("PUSH")
    if manage_tyres_applicable(current, cfg, history):
        out.append("MANAGE_TYRES")
    if _mode_rules(cfg) == MODE_RULES_LEGACY:
        if (
            current.fuel_consumed_kg is not None
            or pred.next_fuel_kg is not None
            or pred.naive_rolling_next_fuel_kg is not None
            or pred.naive_next_fuel_kg is not None
        ):
            out.append("MANAGE_FUEL")
    else:
        fuel = fuel_to_finish(current, cfg, features, forecast, total_laps, history)
        if fuel.get("available") and fuel.get("conservative_margin_laps") is not None:
            if float(fuel["conservative_margin_laps"]) < float(cfg.fuel_call_margin_laps):
                out.append("MANAGE_FUEL")
    pos = current.end_position
    if pos is not None and int(pos) > 1:
        out.append("ATTACK")
    if pos is not None:
        out.append("DEFEND")
    # Preserve documented order, unique.
    ordered = [a for a in ACTIONS if a in set(out)]
    return ordered


def _score_box(current: LapSnapshot, pred: Predictions, cfg: EngineConfig) -> dict[str, float]:
    """Offline Ridge age/wear heuristic. Not the live fallback.

    Live optional BOX is Phase 5. This scorer remains for
    ``box_fallback=ridge_heuristic`` comparison only. It still uses Ridge
    ``next_wear_delta`` and the fixed 18 s pit-loss scale; it is not a
    remaining-time model and is not switched to naive wear.
    """
    age = float(current.tyre_age_at_start or 0.0)
    wear = float(pred.next_wear_delta) if _finite(pred.next_wear_delta) else 0.0
    pos = int(current.end_position) if current.end_position is not None else 99
    w = cfg.weights
    tyre_benefit_age = w["box_tyre_benefit_age"] * max(0.0, age - cfg.tyre_age_box_start) / 10.0
    tyre_benefit_wear = w["box_tyre_benefit_wear"] * max(0.0, wear - cfg.wear_box_threshold)
    pit_loss = -w["box_pit_loss"] * (cfg.pit_loss_ms / DEFAULT_PIT_LOSS_MS)
    position_risk = -w["box_position_risk"] * (1.0 if pos == 1 else 0.0)
    total = tyre_benefit_age + tyre_benefit_wear + pit_loss + position_risk
    return {
        "tyre_benefit_age": tyre_benefit_age,
        "tyre_benefit_wear": tyre_benefit_wear,
        "pit_loss": pit_loss,
        "position_risk": position_risk,
        "expected_gain": tyre_benefit_age + tyre_benefit_wear,
        "total": total,
        "box_score_kind": "ridge_heuristic",
    }


def _score_box_critical(current: LapSnapshot, cfg: EngineConfig) -> dict[str, float]:
    """Safety BOX when observed wear is at the cliff. Independent of Ridge."""
    wear_end = float(current.wear_avg_end) if _finite(_f(current.wear_avg_end)) else 0.0
    total = 10.0 + max(0.0, wear_end - float(cfg.wear_cliff_pct)) / 10.0
    return {
        "observed_wear_pct": wear_end,
        "wear_cliff_pct": float(cfg.wear_cliff_pct),
        "total": total,
        "box_score_kind": "critical_tyre",
    }


def strategy_usable(strategy: Optional[dict[str, Any]]) -> bool:
    return bool(strategy and strategy.get("available") and strategy.get("box_now_vs_stay_s") is not None)


def _score_box_strategy(strategy: dict[str, Any]) -> dict[str, float]:
    """Seconds gained by boxing this lap vs the best plan that stays out (PHASE 5 simulator).

    BOX can only win when the simulator calls box this lap (``pit_window.decide``).
    """
    gain = -float(strategy["box_now_vs_stay_s"])
    total = gain if strategy.get("box_this_lap") else min(gain, 0.0)
    return {"box_now_gain_s": gain, "total": total}


def _score_stay(cfg: EngineConfig) -> dict[str, float]:
    """Stay is the reference. Track position is kept; no pit loss."""
    total = cfg.weights["stay_reference"]
    return {
        "expected_pace": 0.0,
        "track_position_value": 0.0,
        "tyre_degradation_cost": 0.0,
        "total": total,
    }


def _score_push(current: LapSnapshot, pred: Predictions, cfg: EngineConfig) -> dict[str, Any]:
    current_t = _f(current.lap_time_ms)
    roll = _f(current.rolling_mean_3_lap_ms)
    pred_t, pace_source = _mode_pace_ms(current, pred, cfg)
    ref = roll if roll is not None else current_t
    pace_margin = 0.0
    if ref is not None and pred_t is not None:
        pace_margin = (ref - pred_t) / 1000.0
    # Positive when predicted faster than recent pace by more than the margin.
    adjusted = pace_margin - (cfg.push_margin_ms / 1000.0)
    total = cfg.weights["push_pace"] * adjusted
    # Live PUSH must not take a Ridge wear penalty. Ridge-compare keeps Ridge-only wear.
    allow_obs = _mode_source(cfg) == MODE_SOURCE_NAIVE
    wear, wear_source = _mode_wear_delta(current, pred, cfg, allow_observed=allow_obs)
    wear_cost = 0.0
    if _finite(wear) and wear > cfg.wear_manage_threshold:
        wear_cost = -0.5 * (float(wear) - cfg.wear_manage_threshold)
        total += wear_cost
    return {
        "expected_pace_benefit_s": pace_margin,
        "wear_cost": wear_cost,
        "pace_source": pace_source,
        "wear_source": wear_source,
        "total": total,
    }


def _score_manage_tyres(current: LapSnapshot, pred: Predictions, cfg: EngineConfig) -> dict[str, Any]:
    wear, wear_source = _mode_wear_delta(current, pred, cfg, allow_observed=True)
    cur = _f(current.wear_delta_avg)
    if (
        _mode_rules(cfg) == MODE_RULES_V3
        and cur is not None
        and float(cur) >= float(cfg.manage_tyres_urgent_wear)
        and (wear is None or float(cur) > float(wear))
    ):
        wear = float(cur)
        wear_source = "observed_urgent_wear"
    age = float(current.tyre_age_at_start or 0.0)
    signal = 0.0
    if _finite(wear):
        signal = float(wear) - cfg.wear_manage_threshold
    if age >= 15:
        signal += 0.3
    total = cfg.weights["manage_tyre"] * signal
    return {
        "recent_degradation": cur,
        "predicted_degradation": wear,
        "wear_source": wear_source,
        "total": total,
    }


def _score_manage_fuel(
    current: LapSnapshot,
    pred: Predictions,
    cfg: EngineConfig,
    features: Optional[dict[str, Optional[float]]] = None,
    forecast: Optional[dict[str, Any]] = None,
    total_laps: Optional[int] = None,
    history: Optional[Sequence[LapSnapshot]] = None,
) -> dict[str, Any]:
    if _mode_rules(cfg) == MODE_RULES_LEGACY:
        recent = None
        if features:
            recent = _f(features.get("recent_fuel_mean_kg"))
        if recent is None:
            recent = _f(current.fuel_consumed_kg)
        pred_f, fuel_source = _mode_fuel_kg(current, pred, cfg, features)
        ratio = None
        if _finite(pred_f) and _finite(recent) and recent and recent > 0:
            ratio = float(pred_f) / float(recent)
        signal = 0.0
        if ratio is not None:
            signal = ratio - cfg.fuel_spike_ratio
        return {
            "predicted_over_current_ratio": ratio,
            "fuel_source": fuel_source,
            "total": cfg.weights["manage_fuel"] * signal,
        }
    assessment = fuel_to_finish(current, cfg, features, forecast, total_laps, history)
    margin = assessment.get("conservative_margin_laps")
    shortfall = None
    signal = 0.0
    if assessment.get("available") and _finite(_f(margin)):
        shortfall = float(cfg.fuel_call_margin_laps) - float(margin)
        if shortfall > 0:
            signal = shortfall
    return {
        "fuel_source": assessment.get("source"),
        "fuel_to_finish": assessment,
        "conservative_margin_laps": margin,
        "shortfall_laps": shortfall,
        "predicted_over_current_ratio": None,
        "total": cfg.weights["manage_fuel"] * signal,
    }


def _score_attack(current: LapSnapshot, pred: Predictions, gaps: GapContext, cfg: EngineConfig) -> dict[str, Any]:
    pos = int(current.end_position) if current.end_position is not None else 99
    gap = gaps.avg_delta_to_front_ms
    close = 0.0
    if _finite(gap) and pos > 1:
        close = max(0.0, (cfg.attack_gap_ms - float(gap)) / cfg.attack_gap_ms)
    if _mode_rules(cfg) == MODE_RULES_LEGACY:
        pace = 0.0
        cur_t = _f(current.lap_time_ms)
        pred_t, pace_source = _mode_pace_ms(current, pred, cfg)
        if cur_t is not None and pred_t is not None:
            pace = max(0.0, (cur_t - pred_t) / 1000.0)
    else:
        pace, pace_source = _attack_observed_pace(current, cfg)
    total = cfg.weights["attack_close"] * close + cfg.weights["attack_pace"] * pace
    if pos <= 1:
        total = -1.0
    return {
        "gap_to_front_ms": gap,
        "close_component": close,
        "pace_component": pace,
        "pace_source": pace_source,
        "total": total,
    }


def _score_defend(current: LapSnapshot, gaps: GapContext, cfg: EngineConfig) -> dict[str, float]:
    pos = int(current.end_position) if current.end_position is not None else 99
    lead = 1.0 if pos == 1 else 0.0
    gap_lead = gaps.avg_delta_to_leader_ms
    gap_comp = 0.0
    if pos == 1 and _finite(gaps.avg_delta_to_front_ms):
        # P1: a tiny "front" gap is not interpreted as a car ahead.
        gap_comp = 0.0
    elif _finite(gap_lead) and pos > 1:
        gap_comp = 0.0
    gained = current.positions_gained
    lost = 0.0
    if gained is not None and int(gained) < 0:
        lost = 0.4
    total = cfg.weights["defend_lead"] * lead + cfg.weights["defend_gap"] * gap_comp + lost
    return {"is_leader": lead, "positions_gained": gained, "total": total}


def _score_no_action() -> dict[str, float]:
    return {"total": 0.0}


def score_actions(
    current: LapSnapshot,
    pred: Predictions,
    gaps: GapContext,
    cfg: EngineConfig,
    applicable: Sequence[str],
    features: Optional[dict[str, Optional[float]]] = None,
    forecast: Optional[dict[str, Any]] = None,
    total_laps: Optional[int] = None,
    history: Optional[Sequence[LapSnapshot]] = None,
) -> dict[str, dict[str, Any]]:
    scores: dict[str, dict[str, Any]] = {}
    for action in applicable:
        if action == "BOX":
            scores[action] = _score_box(current, pred, cfg)
        elif action == "STAY_OUT":
            scores[action] = _score_stay(cfg)
        elif action == "PUSH":
            scores[action] = _score_push(current, pred, cfg)
        elif action == "MANAGE_TYRES":
            scores[action] = _score_manage_tyres(current, pred, cfg)
        elif action == "MANAGE_FUEL":
            scores[action] = _score_manage_fuel(
                current, pred, cfg, features, forecast, total_laps, history
            )
        elif action == "ATTACK":
            scores[action] = _score_attack(current, pred, gaps, cfg)
        elif action == "DEFEND":
            scores[action] = _score_defend(current, gaps, cfg)
        elif action == "NO_ACTION":
            scores[action] = _score_no_action()
        elif action == "NOT_AVAILABLE":
            scores[action] = {"total": 0.0}
    return scores


def _pick_action(scores: dict[str, dict[str, Any]], cfg: EngineConfig) -> tuple[str, str]:
    if "NOT_AVAILABLE" in scores and len(scores) == 1:
        return "NOT_AVAILABLE", "lap is not green; race-pace actions are not applicable"

    box_total = scores.get("BOX", {}).get("total")
    stay_total = scores.get("STAY_OUT", {}).get("total", 0.0)
    if box_total is not None and box_total > stay_total and box_total > 0:
        return "BOX", "BOX score beat STAY_OUT reference after pit-loss penalty"

    mode_keys = [k for k in scores if k not in ("BOX", "NOT_AVAILABLE")]
    ranked = sorted(mode_keys, key=lambda k: scores[k].get("total", 0.0), reverse=True)
    if not ranked:
        return "NO_ACTION", "no applicable mode"
    best = ranked[0]
    best_s = scores[best].get("total", 0.0)
    second_s = scores[ranked[1]].get("total", 0.0) if len(ranked) > 1 else None

    if best in ("PUSH", "MANAGE_TYRES", "MANAGE_FUEL", "ATTACK", "DEFEND") and best_s < cfg.min_mode_score:
        return "STAY_OUT", f"best mode {best} below min_mode_score ({best_s:.3f})"
    if best == "NO_ACTION":
        return "STAY_OUT", "NO_ACTION was top; default STAY_OUT on green lap"
    if second_s is not None and abs(best_s - second_s) < cfg.tie_margin and best != "STAY_OUT":
        if "STAY_OUT" in scores:
            return "STAY_OUT", f"tie-margin between {best} and {ranked[1]}; prefer STAY_OUT"
    return best, f"highest score among applicable modes ({best_s:.3f})"


def _confidence(
    state: dict[str, Any],
    features: dict[str, Optional[float]],
    pred: Predictions,
    scores: dict[str, dict[str, Any]],
    action: str,
    cfg: EngineConfig,
) -> tuple[float, dict[str, float], dict[str, Optional[float]], dict[str, Any]]:
    state_q = completeness_ratio(state)
    in_q = input_quality(features)
    mae, meta = resolve_predictor_eval(pred, cfg)
    pred_q = live_predictor_quality(mae, meta)
    totals = [s.get("total", 0.0) for a, s in scores.items() if a != "NOT_AVAILABLE"]
    totals_sorted = sorted(totals, reverse=True)
    if len(totals_sorted) >= 2:
        margin = min(1.0, abs(totals_sorted[0] - totals_sorted[1]) / 1.0)
    elif action == "NOT_AVAILABLE":
        margin = 1.0
    else:
        margin = 0.0
    parts = {
        "race_state_completeness": state_q,
        "input_feature_fraction": in_q,
        "live_predictor_eval_quality": pred_q,
        "action_score_margin": margin,
    }
    conf = sum(parts.values()) / len(parts)
    return conf, parts, mae, meta


def decide(
    *,
    state: dict[str, Any],
    current: LapSnapshot,
    features: dict[str, Optional[float]],
    predictions: Predictions,
    gaps: Optional[GapContext] = None,
    config: Optional[EngineConfig] = None,
    strategy: Optional[dict[str, Any]] = None,
    setup: Optional[dict[str, Any]] = None,
    forecast: Optional[dict[str, Any]] = None,
    total_laps: Optional[int] = None,
    history: Optional[Sequence[LapSnapshot]] = None,
) -> dict[str, Any]:
    """Decision at lap L. Must not be given L+1 snapshots.

    ``strategy`` is the compact PHASE 5 simulator output (``strategy_sim.brief_strategy``).
    When usable, BOX is scored as the time gained by boxing this lap. Without
    it, live mode suppresses optional Ridge-heuristic BOX. Mandatory stops,
    damage repairs and observed tyre-cliff BOX remain available.

    ``forecast`` is the compact Phase 5 outlook (``brief_forecast``). MANAGE_FUEL
    uses it for fuel-to-finish when present. ``history`` must be laps ``<= L``.
    """
    cfg = config or EngineConfig()
    _mode_source(cfg)
    _mode_rules(cfg)
    _box_fallback(cfg)
    gaps = gaps or GapContext()
    hist = [s for s in (history or (current,)) if s.lap_number <= current.lap_number]
    applicable = applicable_actions(
        current, predictions, gaps, cfg, hist, features, forecast, total_laps
    )
    scoring_inputs = mode_scoring_inputs(current, predictions, cfg, features)
    scoring_inputs["fuel_to_finish"] = fuel_to_finish(
        current, cfg, features, forecast, total_laps, hist
    )
    scoring_inputs["wear_obs"] = count_valid_wear_obs(current, hist)
    use_strategy = strategy_usable(strategy) and is_green_lap(current)
    critical_tyre = critical_tyre_condition(current, cfg) and is_green_lap(current)
    safety_box = strategy_safety_box(strategy) and bool(strategy and strategy.get("box_this_lap"))
    wet_crossover_box = phase5_wet_crossover_box(strategy) and is_green_lap(current)
    # A real mandatory/repair call with no legal stay-out plan has no
    # box_now_vs_stay_s. That missing comparison must not be read as "ignore it".
    regulatory_only = (
        is_green_lap(current)
        and safety_box
        and isinstance(strategy, dict)
        and strategy.get("available")
        and strategy.get("box_now_vs_stay_s") is None
    )
    # Optional Phase 5 BOX must not bypass the early-stint guard (start-compound
    # dumps). Mandatory / repair / cliff BOX may, because those are safety paths.
    stint_ok = current.lap_in_stint is not None and int(current.lap_in_stint) >= cfg.early_stint_laps
    can_box = pit_entry_before_finish(current, total_laps)
    if (
        (use_strategy or regulatory_only or wet_crossover_box)
        and can_box
        and "BOX" not in applicable
        and (stint_ok or safety_box or wet_crossover_box)
    ):
        applicable = [a for a in ACTIONS if a in set(applicable) | {"BOX"}]
    if not can_box:
        applicable = [a for a in applicable if a != "BOX"]
    scores = score_actions(
        current, predictions, gaps, cfg, applicable, features, forecast, total_laps, hist
    )
    if wet_crossover_box and "BOX" in applicable:
        scores["BOX"] = {
            "wet_crossover": 1.0,
            "total": 1.0,
            "box_score_kind": "phase5_wet_crossover",
            "box_now_vs_stay_s": strategy.get("box_now_vs_stay_s") if isinstance(strategy, dict) else None,
        }
    elif use_strategy and "BOX" in applicable:
        scores["BOX"] = _score_box_strategy(strategy)  # type: ignore[arg-type]
    elif regulatory_only and "BOX" in applicable:
        scores["BOX"] = {"regulatory_stop": 1.0, "total": 1.0}
    elif critical_tyre and "BOX" in applicable:
        scores["BOX"] = _score_box_critical(current, cfg)
    action, reason = _pick_action(scores, cfg)
    if action == "BOX" and regulatory_only:
        reason = (
            "strategy safety BOX "
            f"({strategy.get('call_reason') or 'mandatory/repair'}): no legal stay-out plan"
        )
    elif action == "BOX" and wet_crossover_box:
        tyre = strategy.get("recommended_tyre") or strategy.get("recommended_compound") or "wet tyres"
        reason = f"strategy wet crossover: box this lap for {tyre}"
    elif action == "BOX" and use_strategy:
        reason = f"strategy: box now gains {scores['BOX']['total']:.1f}s over staying out"
        if safety_box:
            reason = f"strategy safety BOX ({strategy.get('call_reason') or 'mandatory/repair'}): " + reason
    elif action == "BOX" and critical_tyre:
        wear_end = _f(current.wear_avg_end) or 0.0
        reason = (
            f"critical observed tyre wear ({wear_end:.1f}% >= {cfg.wear_cliff_pct:.0f}% cliff); "
            "degraded-mode safety BOX"
        )
    conf, conf_parts, eval_mae, eval_meta = _confidence(
        state, features, predictions, scores, action, cfg
    )
    ranked = sorted(
        ((a, s.get("total", 0.0)) for a, s in scores.items()),
        key=lambda kv: kv[1],
        reverse=True,
    )
    alternatives = [
        {"action": a, "total": t} for a, t in ranked if a != action
    ]
    na_reason = None
    if action == "NOT_AVAILABLE":
        na_reason = reason
    items = _decision_items(action, reason, conf, strategy, setup, current.lap_number)
    if wet_crossover_box and action == "BOX":
        box_source = "phase5_wet_crossover"
    elif use_strategy or regulatory_only:
        box_source = "phase5_strategy_sim"
    elif critical_tyre:
        box_source = "phase4_critical_tyre"
    elif _box_fallback(cfg) == BOX_FALLBACK_RIDGE:
        box_source = "phase4_ridge_heuristic"
    else:
        box_source = "phase4_degraded_no_optional"
    optional_box_suppressed = (
        not use_strategy
        and not critical_tyre
        and _box_fallback(cfg) == BOX_FALLBACK_DEGRADED
    )
    return {
        "engine_version": cfg.version,
        "action": action,
        "reason": reason,
        "not_available_reason": na_reason,
        "confidence": conf,
        "confidence_kind": "quality_indicator",
        "confidence_parts": conf_parts,
        "confidence_is_probability": False,
        "predictor_eval": eval_meta,
        "scores": scores,
        "alternatives": alternatives,
        "applicable": applicable,
        "predictions": {
            "model_name": predictions.model_name,
            "next_lap_time_ms": predictions.next_lap_time_ms,
            "next_wear_delta": predictions.next_wear_delta,
            "next_fuel_kg": predictions.next_fuel_kg,
            "naive_next_lap_time_ms": predictions.naive_next_lap_time_ms,
            "naive_next_wear_delta": predictions.naive_next_wear_delta,
            "naive_next_fuel_kg": predictions.naive_next_fuel_kg,
            "naive_rolling_next_fuel_kg": predictions.naive_rolling_next_fuel_kg,
            "train_mae": predictions.train_mae,
            "eval_mae": eval_mae,
            "eval_meta": eval_meta,
            "mode_prediction_source": scoring_inputs["mode_prediction_source"],
            "scoring_inputs": scoring_inputs,
        },
        "weights": dict(cfg.weights),
        "pit_loss_ms": cfg.pit_loss_ms,
        "box_source": box_source,
        "degraded_mode": {
            "active": not use_strategy,
            "reason": None if use_strategy else "phase5_unavailable",
            "box_policy": _box_fallback(cfg),
            "optional_box_suppressed": optional_box_suppressed,
            "critical_tyre": critical_tyre,
            "strategy_safety_box": safety_box,
            "fixed_pit_loss_ms": cfg.pit_loss_ms,
            "measured_pit_loss_used": False,
        },
        "strategy": strategy if strategy else None,
        "setup": setup if setup else None,
        "items": items,
        "lap_number": current.lap_number,
        "session_uid": str(current.session_uid),
    }


# Lower number is more urgent. Setup never outranks BOX / NOT_AVAILABLE.
PRIORITY_CRITICAL = 1
PRIORITY_STRATEGY = 2
PRIORITY_CAR = 3
PRIORITY_SETUP = 4
PRIORITY_MODE = 5


def _decision_items(
    action: str,
    reason: str,
    confidence: float,
    strategy: Optional[dict[str, Any]],
    setup: Optional[dict[str, Any]],
    lap_number: Optional[int] = None,
) -> list[dict[str, Any]]:
    """Prioritised list of what the engineer wants, independent of radio."""
    if action == "BOX":
        kind, priority = "strategy", PRIORITY_STRATEGY
    elif action == "NOT_AVAILABLE":
        kind, priority = "critical", PRIORITY_CRITICAL
    elif action in ("PUSH", "MANAGE_TYRES", "MANAGE_FUEL", "ATTACK", "DEFEND"):
        kind, priority = "mode", PRIORITY_MODE
    else:
        kind, priority = "strategy", PRIORITY_STRATEGY
    items = [
        {
            "type": kind,
            "action": action,
            "reason": reason,
            "confidence": confidence,
            "priority": priority,
            "lap": lap_number,
            "evidence": {"strategy": strategy} if kind == "strategy" and strategy else {},
        }
    ]
    if setup and setup.get("action"):
        items.append(
            {
                "type": "setup",
                "action": setup["action"],
                "reason": setup.get("reason"),
                "confidence": setup.get("confidence"),
                "priority": PRIORITY_SETUP,
                "lap": lap_number,
                "evidence": setup.get("evidence") or {},
                "control": setup.get("control"),
                "delta": setup.get("delta"),
                "from_value": setup.get("from_value"),
                "to_value": setup.get("to_value"),
            }
        )
    items.sort(key=lambda row: int(row["priority"]))
    return items


def always_stay_out(current: LapSnapshot) -> str:
    """Decision-engine baseline. Does not use ML or historical pits."""
    if not is_green_lap(current):
        return "NOT_AVAILABLE"
    return "STAY_OUT"


def config_public_dict(cfg: Optional[EngineConfig] = None) -> dict[str, Any]:
    c = cfg or EngineConfig()
    d = asdict(c)
    return d
