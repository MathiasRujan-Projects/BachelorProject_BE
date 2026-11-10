"""
PHASE 7.4 — Personalized Driver Model lifecycle.

Calibrates versioned, inspectable models from 5–7 real races using the
existing Phase 5 v2 historical estimator (``fit_prior``). Selected models
feed an isolated shadow forecast path. Live BOX activation is blocked.

Descriptive Driver DNA scores are never used as forecast multipliers.

Does not modify Phase 5 equations, pit-window, ns1 freeze, or production DB.
"""
from __future__ import annotations

import hashlib
import json
import logging
import threading
import uuid
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional, Sequence

import joblib
import numpy as np

from telemetry.driver_dna import (
    MAX_RACES,
    MIN_RACES,
    is_synthetic_session_uid,
    list_eligible_races,
    load_session_laps,
    parse_uid,
    session_inventory_row,
    uid_str,
    validate_session_uids,
)
from telemetry.feature_validator import COMPOUND_NAMES
from telemetry.lap_builder import connect, find_backend_dir
from telemetry.ml_models import to_jsonable
from telemetry.race_state import LapSnapshot, is_green_lap, recent_fuel_mean_kg, snapshots_from_db
from telemetry.strategy_model import (
    ANCHOR_LAPS,
    COMPOUND_SOFTNESS,
    MIN_PRIOR_STINTS,
    MIN_PRIOR_WEAR_LAPS,
    MODEL_VERSION as PHASE5_VERSION,
    SLOPE_PRIOR_WEIGHT_LAPS,
    StrategyPrior,
    WEAR_HALF_LIFE_LAPS,
    _phase5_prediction,
    build_state,
    clean_stint_laps,
    corrected_time_ms,
    fit_prior,
    ols_slope,
    softness,
    stint_slope_rows,
    wear_rows,
)

logger = logging.getLogger("telemetry.driver_model_lifecycle")

SCHEMA_VERSION = "personalized_driver_model_v1"
IMPLEMENTATION_VERSION = "pdm_lifecycle_v1"
REGISTRY_SCHEMA = "pdm_registry_v1"
KIND_REAL = "real"
KIND_SYNTHETIC = "synthetic"
PLAYER_VEHICLE = 21
_IO_LOCK = threading.RLock()

LIVE_ACTIVATION_REASON = (
    "Live BOX activation is blocked in Phase 7.4. A selected model is available "
    "for offline inspection and shadow forecasting only. Independent confirmation "
    "and strategy-gate evidence are required before live activation."
)


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def _atomic_write_json(path: Path, payload: Any) -> None:
    _atomic_write_text(path, json.dumps(to_jsonable(payload), indent=2) + "\n")


def models_root(backend: Optional[Path] = None) -> Path:
    return (backend or find_backend_dir()) / "models" / "phase7" / "driver_models"


def synthetic_models_root(backend: Optional[Path] = None) -> Path:
    return (backend or find_backend_dir()) / "models" / "phase7" / "synthetic_driver_models"


def artifacts_root(backend: Optional[Path] = None) -> Path:
    return (backend or find_backend_dir()) / "models" / "phase7" / "personalization_lifecycle_v1"


def registry_path(backend: Optional[Path] = None, *, kind: str = KIND_REAL) -> Path:
    root = synthetic_models_root(backend) if kind == KIND_SYNTHETIC else models_root(backend)
    return root / "registry.json"


def empty_registry() -> dict[str, Any]:
    return {
        "schema_version": REGISTRY_SCHEMA,
        "selected_model_id": None,
        "live_active_model_id": None,
        "live_activation_available": False,
        "live_activation_reason": LIVE_ACTIVATION_REASON,
        "models": [],
        "updated_utc": _now(),
    }


def load_registry(backend: Optional[Path] = None, *, kind: str = KIND_REAL) -> dict[str, Any]:
    path = registry_path(backend, kind=kind)
    if not path.exists():
        return empty_registry()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"corrupt registry at {path}: {exc}") from exc
    if not isinstance(raw, dict):
        raise ValueError("registry is not a JSON object")
    raw.setdefault("models", [])
    raw["live_activation_available"] = False
    raw["live_activation_reason"] = LIVE_ACTIVATION_REASON
    raw["live_active_model_id"] = None
    return raw


def save_registry(reg: dict[str, Any], backend: Optional[Path] = None, *, kind: str = KIND_REAL) -> dict[str, Any]:
    reg = dict(reg)
    reg["schema_version"] = REGISTRY_SCHEMA
    reg["live_activation_available"] = False
    reg["live_activation_reason"] = LIVE_ACTIVATION_REASON
    reg["live_active_model_id"] = None
    reg["updated_utc"] = _now()
    with _IO_LOCK:
        _atomic_write_json(registry_path(backend, kind=kind), reg)
    return load_registry(backend, kind=kind)


def activation_status() -> dict[str, Any]:
    return {
        "available": False,
        "active_model_id": None,
        "reason": LIVE_ACTIVATION_REASON,
        "shadow_only": True,
    }


def new_model_id() -> str:
    return "pdm_" + uuid.uuid4().hex[:16]


def data_fingerprint(races: Sequence[dict[str, Any]]) -> str:
    payload = [
        {
            "session_uid": str(r.get("session_uid")),
            "n_laps": r.get("n_laps"),
            "n_green_laps": r.get("n_green_laps", r.get("n_green")),
            "n_stints": r.get("n_stints"),
            "first_seen_at": r.get("first_seen_at"),
            "track": r.get("track"),
        }
        for r in races
    ]
    blob = json.dumps(payload, sort_keys=True, default=str).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


def _player_snaps(snaps: Sequence[LapSnapshot]) -> list[LapSnapshot]:
    player = [s for s in snaps if s.vehicle_idx == PLAYER_VEHICLE]
    return player if player else list(snaps)


def load_snaps_for_uids(uids: Sequence[int]) -> list[LapSnapshot]:
    wanted = {int(u) for u in uids}
    if not wanted:
        return []
    all_snaps = snapshots_from_db()
    return [s for s in all_snaps if int(s.session_uid) in wanted]


def inventory_for_uids(uids: Sequence[int]) -> list[dict[str, Any]]:
    conn = connect()
    try:
        rows = []
        for uid in uids:
            laps = load_session_laps(uid, conn=conn)
            rows.append(session_inventory_row(uid, laps))
        return rows
    finally:
        conn.close()


def _residual_mad_ms(snaps: Sequence[LapSnapshot]) -> Optional[float]:
    by: dict[tuple[int, int], list[LapSnapshot]] = defaultdict(list)
    for s in snaps:
        if s.stint_id is None:
            continue
        by[(int(s.session_uid), int(s.stint_id))].append(s)
    mads: list[float] = []
    for members in by.values():
        last = max(members, key=lambda x: x.lap_number)
        clean = clean_stint_laps(members, last)
        if len(clean) < 5:
            continue
        ages = [float(s.tyre_age_at_start) for s in clean if s.tyre_age_at_start is not None]
        ys = [corrected_time_ms(s) for s in clean]
        ys_f = [float(y) for y in ys if y is not None]
        if len(ages) != len(ys_f) or len(ages) < 5:
            continue
        slope = ols_slope(ages, ys_f)
        if slope is None:
            continue
        intercepts = [y - slope * a for a, y in zip(ages, ys_f)]
        intercept = float(np.median(intercepts))
        resid = np.asarray([y - (intercept + slope * a) for a, y in zip(ages, ys_f)], dtype=float)
        med = float(np.median(resid))
        mads.append(float(np.median(np.abs(resid - med))))
    if not mads:
        return None
    return float(np.median(mads))


def _compound_coverage(snaps: Sequence[LapSnapshot]) -> dict[str, Any]:
    counts: dict[str, int] = defaultdict(int)
    for s in snaps:
        if not is_green_lap(s) or s.compound_at_start is None:
            continue
        name = COMPOUND_NAMES.get(int(s.compound_at_start), str(int(s.compound_at_start)))
        counts[name] += 1
    return {"compounds": sorted(counts), "green_laps_by_compound": dict(counts)}


def _slope_grid(prior: StrategyPrior) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for code, soft in COMPOUND_SOFTNESS.items():
        if soft <= 0:
            continue
        name = COMPOUND_NAMES.get(int(code), str(int(code)))
        out[name] = {
            "softness": soft,
            "slope_ms_temp25": prior.slope_ms(soft, 25.0),
            "slope_ms_temp35": prior.slope_ms(soft, 35.0),
            "wear_pct_age8_temp35": prior.wear_rate_pct(soft, 35.0, 8.0),
        }
    return out


def inspect_prior(prior: StrategyPrior, snaps: Sequence[LapSnapshot]) -> dict[str, Any]:
    stints = stint_slope_rows(snaps)
    wrows = wear_rows(snaps)
    fuels = [float(s.fuel_consumed_kg) for s in snaps if is_green_lap(s) and s.fuel_consumed_kg is not None]
    mad = _residual_mad_ms(snaps)
    slope_identifiable = prior.slope_model is not None and prior.n_stints >= MIN_PRIOR_STINTS
    wear_identifiable = prior.wear_model is not None and prior.n_wear_laps >= MIN_PRIOR_WEAR_LAPS
    fuel_identifiable = prior.fuel_rate_kg is not None and len(fuels) >= 10
    return {
        "slope_fallback_ms": prior.slope_fallback_ms,
        "slope_model_fitted": prior.slope_model is not None,
        "slope_identifiable": bool(slope_identifiable),
        "slope_n_stints": prior.n_stints,
        "slope_unit": "ms/lap",
        "wear_fallback_pct": prior.wear_fallback_pct,
        "wear_model_fitted": prior.wear_model is not None,
        "wear_identifiable": bool(wear_identifiable),
        "wear_n_laps": prior.n_wear_laps,
        "wear_unit": "%/lap",
        "fuel_rate_kg": prior.fuel_rate_kg,
        "fuel_identifiable": bool(fuel_identifiable),
        "fuel_n_laps": len(fuels),
        "fuel_unit": "kg/lap",
        "residual_mad_ms": mad,
        "residual_mad_identifiable": mad is not None,
        "residual_mad_unit": "ms",
        "residual_mad_role": "diagnostic_uncertainty_not_a_point_forecast",
        "compound_grid": _slope_grid(prior),
        "coverage": _compound_coverage(snaps),
        "train_tracks": list(prior.train_tracks),
        "n_green": sum(1 for s in snaps if is_green_lap(s)),
        "n_stint_rows": len(stints),
        "n_wear_rows": len(wrows),
        "phase5_estimator": PHASE5_VERSION,
        "blend": {
            "slope_prior_weight_laps": SLOPE_PRIOR_WEIGHT_LAPS,
            "wear_half_life_laps": WEAR_HALF_LIFE_LAPS,
            "anchor_laps": ANCHOR_LAPS,
            "note": "Unmodified Phase 5 v2 blending weights.",
        },
    }


def _quality(params: dict[str, Any], n_races: int) -> dict[str, Any]:
    missing: list[str] = []
    if not params.get("slope_identifiable"):
        missing.append("slope_model")
    if not params.get("wear_identifiable"):
        missing.append("wear_model")
    if not params.get("fuel_identifiable"):
        missing.append("fuel_rate")
    overall = "high"
    if missing:
        overall = "medium" if params.get("slope_identifiable") else "low"
    if n_races < MIN_RACES:
        overall = "low"
    return {
        "overall": overall,
        "missing_or_unidentifiable": missing,
        "n_races": n_races,
        "validation_status": "calibrated_not_production_ready",
        "production_ready": False,
        "independent_confirmation": False,
    }


def _model_dir(model_id: str, backend: Optional[Path], kind: str) -> Path:
    root = synthetic_models_root(backend) if kind == KIND_SYNTHETIC else models_root(backend)
    return root / model_id


def persist_model(
    model: dict[str, Any],
    prior: StrategyPrior,
    backend: Optional[Path] = None,
) -> dict[str, Any]:
    kind = str(model.get("kind") or KIND_REAL)
    d = _model_dir(str(model["model_id"]), backend, kind)
    d.mkdir(parents=True, exist_ok=True)
    joblib.dump({f: getattr(prior, f) for f in StrategyPrior.__dataclass_fields__}, d / "prior.joblib")
    public = dict(model)
    public["prior_file"] = "prior.joblib"
    with _IO_LOCK:
        _atomic_write_json(d / "model.json", public)
        reg = load_registry(backend, kind=kind)
        entry = {
            "model_id": public["model_id"],
            "kind": kind,
            "created_utc": public["created_utc"],
            "n_races": public["n_races"],
            "session_uids": public["session_uids"],
            "tracks": public.get("tracks") or [],
            "quality": (public.get("quality") or {}).get("overall"),
            "data_fingerprint": public.get("data_fingerprint"),
            "label": public.get("label"),
        }
        others = [m for m in reg.get("models") or [] if m.get("model_id") != public["model_id"]]
        others.append(entry)
        others.sort(key=lambda m: str(m.get("created_utc") or ""), reverse=True)
        reg["models"] = others
        save_registry(reg, backend, kind=kind)
    return public


def load_model_document(model_id: str, backend: Optional[Path] = None) -> dict[str, Any]:
    for kind in (KIND_REAL, KIND_SYNTHETIC):
        path = _model_dir(model_id, backend, kind) / "model.json"
        if path.exists():
            try:
                return json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise ValueError(f"corrupt model document {model_id}: {exc}") from exc
    raise ValueError(f"unknown model_id {model_id}")


def load_model_prior(model_id: str, backend: Optional[Path] = None) -> tuple[StrategyPrior, dict[str, Any]]:
    doc = load_model_document(model_id, backend)
    kind = str(doc.get("kind") or KIND_REAL)
    path = _model_dir(model_id, backend, kind) / "prior.joblib"
    if not path.exists():
        raise ValueError(f"prior file missing for {model_id}")
    raw = joblib.load(path)
    if not isinstance(raw, dict):
        raise ValueError(f"incompatible prior payload for {model_id}")
    try:
        prior = StrategyPrior(**raw)
    except TypeError as exc:
        raise ValueError(f"incompatible Phase 5 prior for {model_id}: {exc}") from exc
    if getattr(prior, "model_version", None) and prior.model_version != PHASE5_VERSION:
        logger.warning("prior model_version %s != %s", prior.model_version, PHASE5_VERSION)
    return prior, doc


def baseline_prior(exclude_session_uid: Optional[int] = None) -> StrategyPrior:
    snaps = snapshots_from_db()
    if exclude_session_uid is not None:
        snaps = [s for s in snaps if int(s.session_uid) != int(exclude_session_uid)]
    real = [s for s in snaps if not is_synthetic_session_uid(s.session_uid)]
    if not real:
        return StrategyPrior(
            slope_model=None,
            slope_fallback_ms=0.0,
            wear_model=None,
            wear_fallback_pct=0.0,
            fuel_rate_kg=None,
            train_session_uids=[],
            train_tracks=[],
            n_stints=0,
            n_wear_laps=0,
            model_version=PHASE5_VERSION,
        )
    return fit_prior(real)


def calibrate(
    session_uids: Sequence[Any],
    *,
    label: Optional[str] = None,
    kind: str = KIND_REAL,
    allow_synthetic: bool = False,
    min_races: Optional[int] = None,
    max_races: Optional[int] = None,
    snapshots: Optional[Sequence[LapSnapshot]] = None,
    inventory: Optional[Sequence[dict[str, Any]]] = None,
    backend: Optional[Path] = None,
) -> dict[str, Any]:
    """Fit a versioned Personalized Driver Model. Real path requires 5–7 eligible races."""
    kind = str(kind)
    if kind not in (KIND_REAL, KIND_SYNTHETIC):
        raise ValueError("kind must be real or synthetic")
    if kind == KIND_SYNTHETIC and not allow_synthetic:
        raise ValueError("synthetic calibration is not allowed on the production registry")
    if kind == KIND_REAL:
        uids = validate_session_uids(session_uids)
        floor, ceil = MIN_RACES, MAX_RACES
    else:
        parsed: list[int] = []
        seen: set[int] = set()
        for item in session_uids:
            uid = parse_uid(item) if not isinstance(item, int) else int(item)
            if uid in seen:
                raise ValueError(f"duplicate session_uid {uid_str(uid)}")
            seen.add(uid)
            parsed.append(uid)
        floor = min_races if min_races is not None else 1
        ceil = max_races if max_races is not None else 7
        if not (floor <= len(parsed) <= ceil):
            raise ValueError(f"synthetic harness requires {floor} to {ceil} races, got {len(parsed)}")
        uids = parsed

    if inventory is None and kind == KIND_REAL:
        inventory = inventory_for_uids(uids)
    inv_list = list(inventory or [])
    if kind == KIND_REAL:
        by_uid = {parse_uid(r["session_uid"]): r for r in inv_list}
        for uid in uids:
            row = by_uid.get(uid)
            if row is None:
                raise ValueError(f"no inventory for session {uid_str(uid)}")
            if row.get("synthetic"):
                raise ValueError(f"synthetic session is not eligible: {uid_str(uid)}")
            if not row.get("eligible"):
                reasons = ", ".join(row.get("eligibility_reasons") or []) or "ineligible"
                raise ValueError(f"session {uid_str(uid)} is not eligible: {reasons}")

    if snapshots is None:
        if kind == KIND_SYNTHETIC:
            raise ValueError("synthetic calibration requires in-memory snapshots; refusing DB load")
        snaps = load_snaps_for_uids(uids)
    else:
        snaps = [s for s in snapshots if int(s.session_uid) in set(uids)]
    snaps = _player_snaps(snaps)
    if not snaps:
        raise ValueError("no player telemetry for the selected sessions")
    leaked_future = [s for s in snaps if is_synthetic_session_uid(s.session_uid)] if kind == KIND_REAL else []
    if leaked_future:
        raise ValueError("synthetic telemetry leaked into a real calibration")

    prior = fit_prior(snaps)
    params = inspect_prior(prior, snaps)
    races_meta = []
    if inv_list:
        by = {str(r.get("session_uid")): r for r in inv_list}
        for uid in uids:
            row = by.get(uid_str(uid), {})
            races_meta.append(
                {
                    "session_uid": uid_str(uid),
                    "track": row.get("track"),
                    "first_seen_at": row.get("first_seen_at"),
                    "n_laps": row.get("n_laps"),
                    "n_green_laps": row.get("n_green_laps"),
                    "n_stints": row.get("n_stints"),
                    "compounds": row.get("compounds"),
                    "eligible": row.get("eligible"),
                    "synthetic": bool(row.get("synthetic")),
                }
            )
    else:
        tracks = sorted({s.track for s in snaps if s.track})
        races_meta = [
            {
                "session_uid": uid_str(uid),
                "track": tracks[0] if len(tracks) == 1 else None,
                "n_laps": sum(1 for s in snaps if int(s.session_uid) == int(uid)),
                "n_green_laps": sum(1 for s in snaps if int(s.session_uid) == int(uid) and is_green_lap(s)),
                "synthetic": kind == KIND_SYNTHETIC,
            }
            for uid in uids
        ]

    model = {
        "model_id": new_model_id(),
        "schema_version": SCHEMA_VERSION,
        "implementation_version": IMPLEMENTATION_VERSION,
        "phase5_version": PHASE5_VERSION,
        "kind": kind,
        "label": label or ("synthetic" if kind == KIND_SYNTHETIC else "personalized-driver-model"),
        "created_utc": _now(),
        "session_uids": [uid_str(u) for u in uids],
        "session_uids_pg": [int(u) for u in uids],
        "n_races": len(uids),
        "tracks": sorted({r.get("track") for r in races_meta if r.get("track")}),
        "races": races_meta,
        "data_fingerprint": data_fingerprint(races_meta),
        "parameters": params,
        "quality": _quality(params, len(uids)),
        "dna_scores_used": False,
        "live_strategy_affected": False,
        "shadow_eligible": kind == KIND_REAL,
        "activation_eligible": False,
        "activation_reason": LIVE_ACTIVATION_REASON,
        "fallback": {
            "on_incompatible_prior": "phase5_corpus_fit_prior",
            "on_missing_model": "phase5_corpus_fit_prior",
        },
        "note": (
            "Historical priors are the Phase 5 v2 estimator fitted on the selected races only. "
            "Live current-stint blending is unchanged. This artifact is not independently confirmed."
        ),
    }
    return persist_model(model, prior, backend=backend)


def list_models(backend: Optional[Path] = None, *, kind: str = KIND_REAL) -> dict[str, Any]:
    reg = load_registry(backend, kind=kind)
    return {
        "models": list(reg.get("models") or []),
        "selected_model_id": reg.get("selected_model_id"),
        "activation": activation_status(),
        "min_races": MIN_RACES,
        "max_races": MAX_RACES,
        "kind": kind,
    }


def get_model(model_id: str, backend: Optional[Path] = None) -> dict[str, Any]:
    doc = load_model_document(model_id, backend)
    doc["activation"] = activation_status()
    return doc


def compare_models(model_ids: Sequence[str], backend: Optional[Path] = None) -> dict[str, Any]:
    if len(model_ids) < 2:
        raise ValueError("compare requires at least two model ids")
    docs = [load_model_document(mid, backend) for mid in model_ids]
    keys = (
        "slope_fallback_ms",
        "wear_fallback_pct",
        "fuel_rate_kg",
        "residual_mad_ms",
        "slope_n_stints",
        "wear_n_laps",
        "fuel_n_laps",
    )
    table: dict[str, Any] = {}
    for key in keys:
        table[key] = {d["model_id"]: (d.get("parameters") or {}).get(key) for d in docs}
    return {
        "model_ids": [d["model_id"] for d in docs],
        "parameters": table,
        "fingerprints": {d["model_id"]: d.get("data_fingerprint") for d in docs},
        "races": {d["model_id"]: d.get("session_uids") for d in docs},
        "quality": {d["model_id"]: d.get("quality") for d in docs},
        "note": "Parameter differences are functional personalization, not claimed accuracy gains.",
    }


def select_model(model_id: str, backend: Optional[Path] = None) -> dict[str, Any]:
    doc = load_model_document(model_id, backend)
    if doc.get("kind") != KIND_REAL:
        raise ValueError("synthetic models cannot be selected on the real registry")
    if not doc.get("shadow_eligible", True):
        raise ValueError("model is not eligible for shadow selection")
    with _IO_LOCK:
        reg = load_registry(backend, kind=KIND_REAL)
        ids = {m.get("model_id") for m in reg.get("models") or []}
        if model_id not in ids:
            raise ValueError(f"model {model_id} is not in the real registry")
        reg["selected_model_id"] = model_id
        save_registry(reg, backend, kind=KIND_REAL)
    return selected_status(backend)


def deselect_model(backend: Optional[Path] = None) -> dict[str, Any]:
    with _IO_LOCK:
        reg = load_registry(backend, kind=KIND_REAL)
        reg["selected_model_id"] = None
        save_registry(reg, backend, kind=KIND_REAL)
    return selected_status(backend)


def selected_status(backend: Optional[Path] = None) -> dict[str, Any]:
    reg = load_registry(backend, kind=KIND_REAL)
    mid = reg.get("selected_model_id")
    doc = None
    if mid:
        try:
            doc = load_model_document(str(mid), backend)
        except ValueError:
            doc = None
    return {
        "selected_model_id": mid,
        "model": None if doc is None else {
            "model_id": doc.get("model_id"),
            "label": doc.get("label"),
            "n_races": doc.get("n_races"),
            "created_utc": doc.get("created_utc"),
            "quality": doc.get("quality"),
            "session_uids": doc.get("session_uids"),
        },
        "prior_source": "personalized_driver_model" if mid and doc else "phase5_corpus",
        "activation": activation_status(),
        "live_strategy_affected": False,
    }


def refuse_activation(model_id: Optional[str] = None) -> dict[str, Any]:
    return {
        "ok": False,
        "activated": False,
        "model_id": model_id,
        "reason": LIVE_ACTIVATION_REASON,
        "live_strategy_affected": False,
    }


def resolve_shadow_prior(
    *,
    selected_model_id: Optional[str] = None,
    exclude_session_uid: Optional[int] = None,
    backend: Optional[Path] = None,
) -> tuple[StrategyPrior, dict[str, Any]]:
    """Load the selected PDM prior, or the standard Phase 5 corpus prior.

    Never raises into a live path: incompatible models fall back to Phase 5.
    """
    meta = {
        "prior_source": "phase5_corpus",
        "model_id": None,
        "fallback_reason": None,
        "exclude_session_uid": None if exclude_session_uid is None else uid_str(exclude_session_uid),
    }
    if not selected_model_id:
        return baseline_prior(exclude_session_uid), meta
    try:
        prior, doc = load_model_prior(selected_model_id, backend)
    except (ValueError, OSError, KeyError) as exc:
        meta["fallback_reason"] = f"incompatible_or_missing_model: {exc}"
        return baseline_prior(exclude_session_uid), meta
    if doc.get("kind") != KIND_REAL:
        meta["fallback_reason"] = "synthetic_model_blocked"
        return baseline_prior(exclude_session_uid), meta
    if exclude_session_uid is not None and int(exclude_session_uid) in set(doc.get("session_uids_pg") or []):
        meta["fallback_reason"] = "target_session_in_calibration"
        return baseline_prior(exclude_session_uid), meta
    meta["prior_source"] = "personalized_driver_model"
    meta["model_id"] = doc.get("model_id")
    meta["data_fingerprint"] = doc.get("data_fingerprint")
    return prior, meta


def shadow_prediction(
    current: LapSnapshot,
    history: Sequence[LapSnapshot],
    prior: StrategyPrior,
    horizon: int = 1,
) -> dict[str, Optional[float]]:
    if any(s.lap_number > current.lap_number for s in history):
        raise AssertionError("future lap leaked into shadow prediction")
    seen = [s for s in history if s.lap_number <= current.lap_number]
    return _phase5_prediction(current, seen, prior, horizon)


def adaptation_trace(
    current: LapSnapshot,
    history: Sequence[LapSnapshot],
    prior: StrategyPrior,
    *,
    model_id: Optional[str] = None,
    prior_source: str = "phase5_corpus",
    fallback_reason: Optional[str] = None,
    horizon: int = 1,
) -> dict[str, Any]:
    seen = [s for s in history if s.lap_number <= current.lap_number]
    state = build_state(current, seen, prior)
    pred = _phase5_prediction(current, seen, prior, horizon)
    fuel_live, _n = recent_fuel_mean_kg(seen, current.lap_number)
    if state is None:
        return {
            "available": False,
            "reason": "no_clean_stint_lap",
            "model_id": model_id,
            "prior_source": prior_source,
            "fallback_reason": fallback_reason,
            "lap_number": current.lap_number,
            "session_uid": uid_str(current.session_uid),
        }
    live_weight = max(0.0, float(state.n_slope_laps - 2))
    prior_w = float(SLOPE_PRIOR_WEIGHT_LAPS)
    wear_source = "historical_prior" if state.n_wear_laps <= 0 else "current_stint_live"
    fuel_source = "historical_prior" if fuel_live is None else "current_stint_live"
    return {
        "available": True,
        "model_id": model_id,
        "prior_source": prior_source,
        "fallback_reason": fallback_reason,
        "phase5_version": PHASE5_VERSION,
        "session_uid": uid_str(current.session_uid),
        "lap_number": current.lap_number,
        "stint_id": current.stint_id,
        "compound": COMPOUND_NAMES.get(int(current.compound_at_start), str(current.compound_at_start))
        if current.compound_at_start is not None
        else None,
        "historical_slope_ms": state.slope_prior_ms,
        "current_stint_slope_ms": state.slope_observed_ms,
        "effective_blended_slope_ms": state.slope_ms_per_lap,
        "slope_prior_weight_laps": prior_w,
        "slope_live_weight_laps": live_weight,
        "usable_stint_laps": state.n_slope_laps,
        "wear_rate_pct": state.wear_rate_pct,
        "wear_prior_pct": state.wear_prior_pct,
        "wear_source": wear_source,
        "n_wear_laps": state.n_wear_laps,
        "fuel_rate_kg": state.fuel_rate_kg,
        "fuel_source": fuel_source,
        "forecast_h1_cum_ms": pred.get("cum_time_ms"),
        "forecast_h1_wear_end_pct": pred.get("wear_end_pct"),
        "forecast_h1_fuel_end_kg": pred.get("fuel_end_kg"),
        "diagnostic_only": {
            "residual_mad_ms": "not used in the Phase 5 point forecast",
            "driver_dna_scores": "not used",
        },
    }


def traces_for_race(
    snaps: Sequence[LapSnapshot],
    prior: StrategyPrior,
    *,
    model_id: Optional[str] = None,
    prior_source: str = "phase5_corpus",
    fallback_reason: Optional[str] = None,
    every: int = 1,
) -> list[dict[str, Any]]:
    hist = sorted(snaps, key=lambda s: s.lap_number)
    out: list[dict[str, Any]] = []
    for i, current in enumerate(hist):
        if every > 1 and current.lap_number % every != 0:
            continue
        prefix = hist[: i + 1]
        out.append(
            adaptation_trace(
                current,
                prefix,
                prior,
                model_id=model_id,
                prior_source=prior_source,
                fallback_reason=fallback_reason,
            )
        )
    return out


def eligible_real_races() -> dict[str, Any]:
    races = list_eligible_races()
    return {"races": races, "min_races": MIN_RACES, "max_races": MAX_RACES}
