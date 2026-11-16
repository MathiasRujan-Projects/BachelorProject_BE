"""Live DB-refit Phase 5 prior for plan_for_pit (never overwrites offline train artefacts)."""
from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import joblib

from telemetry.strategy_model import (
    MODEL_VERSION,
    StrategyPrior,
    fit_prior,
    load_prior,
    models_dir,
)

logger = logging.getLogger("telemetry.strategy_prior_live")

LIVE_SUBDIR = "live"
LIVE_PRIOR_FILE = "strategy_prior_live.joblib"
LIVE_MANIFEST = "live_prior_manifest.json"

_JOB: dict[tuple[int, str], StrategyPrior] = {}


def live_dir() -> Path:
    return models_dir() / LIVE_SUBDIR


def live_prior_path() -> Path:
    return live_dir() / LIVE_PRIOR_FILE


def live_manifest_path() -> Path:
    return live_dir() / LIVE_MANIFEST


def clear_live_prior_cache() -> None:
    _JOB.clear()


def live_track_key_from_telemetry(live: Any) -> Optional[str]:
    if not isinstance(live, dict):
        return None
    session = live.get("session") if isinstance(live.get("session"), dict) else {}
    tid = session.get("track_id")
    if tid is not None and int(tid) != -1:
        try:
            return str(int(tid))
        except (TypeError, ValueError):
            pass
    name = session.get("track_name") or session.get("track")
    if name is not None and str(name).strip():
        return str(name).strip()
    return None


def _coerce_session_uid(value: Any) -> Optional[int]:
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def track_key_from_brief(brief: Optional[dict[str, Any]]) -> Optional[str]:
    if not isinstance(brief, dict):
        return None
    tid = brief.get("track_id")
    if tid is not None:
        try:
            return str(int(tid))
        except (TypeError, ValueError):
            pass
    strategy = brief.get("strategy") if isinstance(brief.get("strategy"), dict) else {}
    state = strategy.get("state") if isinstance(strategy.get("state"), dict) else {}
    st_tid = state.get("track_id")
    if st_tid is not None:
        try:
            return str(int(st_tid))
        except (TypeError, ValueError):
            pass
    forecast = brief.get("forecast") if isinstance(brief.get("forecast"), dict) else {}
    fstate = forecast.get("state") if isinstance(forecast.get("state"), dict) else {}
    ft = fstate.get("track_id")
    if ft is not None:
        try:
            return str(int(ft))
        except (TypeError, ValueError):
            pass
    name = brief.get("track_name")
    if name is not None and str(name).strip():
        return str(name).strip()
    return None


def _atomic_replace(path: Path, writer) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    try:
        writer(tmp)
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _prior_payload(prior: StrategyPrior) -> dict[str, Any]:
    return {field: getattr(prior, field) for field in StrategyPrior.__dataclass_fields__}


def publish_live_db_prior(session_uid: int, prior: StrategyPrior, *, track: str) -> None:
    """Persist under models/phase5/live/ only; manifest written last."""
    uid = int(session_uid)
    track_key = str(track).strip()
    if not track_key:
        raise ValueError("track is required for live prior publish")
    _JOB[(uid, track_key)] = prior
    fitted_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    def write_joblib(dst: Path) -> None:
        joblib.dump(_prior_payload(prior), dst)

    _atomic_replace(live_prior_path(), write_joblib)

    manifest = {
        "session_uid": str(uid),
        "track": track_key,
        "fitted_utc": fitted_utc,
        "n_stints": prior.n_stints,
        "model_version": MODEL_VERSION,
        "prior_source": "live_db_refit",
    }

    def write_manifest(dst: Path) -> None:
        dst.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

    _atomic_replace(live_manifest_path(), write_manifest)
    logger.info(
        "published live DB Phase 5 prior session=%s track=%s (%s train races)",
        uid,
        track_key,
        len(prior.train_session_uids),
    )


def _read_live_manifest() -> Optional[dict[str, Any]]:
    path = live_manifest_path()
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, ValueError):
        logger.warning("unreadable live prior manifest %s", path, exc_info=True)
        return None
    return data if isinstance(data, dict) else None


def _manifest_matches_brief(data: dict[str, Any], *, session_uid: int, track: str) -> bool:
    try:
        uid = int(data.get("session_uid"))
    except (TypeError, ValueError):
        return False
    if uid != session_uid:
        return False
    manifest_track = str(data.get("track") or "").strip()
    if manifest_track != str(track).strip():
        return False
    if data.get("prior_source") != "live_db_refit":
        return False
    return True


def _load_live_prior_file() -> Optional[StrategyPrior]:
    path = live_prior_path()
    if not path.is_file():
        return None
    try:
        raw = joblib.load(path)
    except Exception:
        logger.warning("corrupt live prior joblib %s", path, exc_info=True)
        return None
    if not isinstance(raw, dict) or raw.get("model_version") != MODEL_VERSION:
        logger.warning("ignoring live prior at %s: wrong model version", path)
        return None
    try:
        return StrategyPrior(**raw)
    except (TypeError, ValueError):
        logger.warning("invalid live prior payload at %s", path, exc_info=True)
        return None


def _try_live_db_refit(brief: dict[str, Any]) -> Optional[tuple[StrategyPrior, str]]:
    uid = _coerce_session_uid(brief.get("session_uid"))
    track = track_key_from_brief(brief)
    if uid is None or track is None:
        return None
    cached = _JOB.get((uid, track))
    if cached is not None:
        return cached, "live_db_refit"
    manifest = _read_live_manifest()
    if manifest is None or not _manifest_matches_brief(manifest, session_uid=uid, track=track):
        return None
    prior = _load_live_prior_file()
    if prior is None:
        return None
    return prior, "live_db_refit"


def resolve_prior_for_plan_for_pit(brief: Optional[dict[str, Any]]) -> tuple[StrategyPrior, str]:
    """live_db_refit (session+track) → offline joblib → no_prior."""
    b = brief if isinstance(brief, dict) else {}
    try:
        live = _try_live_db_refit(b)
        if live is not None:
            return live
        prior = load_prior()
        if prior is not None:
            return prior, "joblib"
    except Exception:
        logger.warning("prior resolution failed; using no_prior", exc_info=True)
    return fit_prior([]), "no_prior"