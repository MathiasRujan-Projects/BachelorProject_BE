"""Live DB-refit Phase 5 prior shared between live_race_engineer and plan_for_pit."""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from telemetry.strategy_model import (
    MODEL_VERSION,
    StrategyPrior,
    fit_prior,
    load_prior,
    models_dir,
    save_prior,
)

logger = logging.getLogger("telemetry.strategy_prior_live")

LIVE_PRIOR_MANIFEST = "live_prior_manifest.json"
_JOB: dict[int, StrategyPrior] = {}


def _manifest_path() -> Path:
    return models_dir() / LIVE_PRIOR_MANIFEST


def _coerce_session_uid(value: Any) -> Optional[int]:
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def publish_live_db_prior(session_uid: int, prior: StrategyPrior) -> None:
    """In-process cache + persisted joblib for cross-process plan_for_pit (talkback child)."""
    uid = int(session_uid)
    _JOB[uid] = prior
    save_prior(prior)
    manifest = {
        "session_uid": str(uid),
        "prior_source": "live_db_refit",
        "model_version": MODEL_VERSION,
        "saved_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "train_session_uids": [str(u) for u in prior.train_session_uids],
        "n_stints": prior.n_stints,
    }
    path = _manifest_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    logger.info(
        "published live DB Phase 5 prior for session %s (%s train races)",
        uid,
        len(prior.train_session_uids),
    )


def _manifest_for_session(session_uid: int) -> Optional[dict[str, Any]]:
    path = _manifest_path()
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    try:
        uid = int(data.get("session_uid"))
    except (TypeError, ValueError):
        return None
    if uid != session_uid:
        return None
    if data.get("prior_source") != "live_db_refit":
        return None
    return data


def resolve_prior_for_plan_for_pit(brief: Optional[dict[str, Any]]) -> tuple[StrategyPrior, str]:
    """Priority: in-process live DB refit → persisted live refit → joblib → no_prior."""
    uid = _coerce_session_uid((brief or {}).get("session_uid"))
    if uid is not None and uid in _JOB:
        return _JOB[uid], "live_db_refit"
    if uid is not None and _manifest_for_session(uid) is not None:
        prior = load_prior()
        if prior is not None:
            return prior, "live_db_refit"
    prior = load_prior()
    if prior is not None:
        return prior, "joblib"
    return fit_prior([]), "no_prior"


def clear_live_prior_cache() -> None:
    _JOB.clear()