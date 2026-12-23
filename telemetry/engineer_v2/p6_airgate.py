"""Per-detector on-air vs shadow decisions for P6 proactive speech."""
from __future__ import annotations

import os
from typing import Optional

from telemetry.engineer_v2.p6_tick import P6Candidate
from telemetry.engineer_v2.tools_registry import forecast_beats_naive_from_e0

# Validated for on-air at Build 2 (tests + offline eval). Overridable via env.
_DEFAULT_ON_AIR = frozenset({"sim_alternative_loss"})
_ENV_ON_AIR = "F1_ENGINEER_V2_P6_ON_AIR"
_ENV_ON_AIR_FORCE_SHADOW = "F1_ENGINEER_V2_P6_FORCE_SHADOW"

# ML-dependent kinds that stay shadow until E0 passes (independent of allowlist).
_ML_GATED = frozenset({"forecast_tyre_cliff"})


def p6_live_enabled() -> bool:
    return (os.getenv("F1_ENGINEER_V2_P6_LIVE") or "0").strip().lower() in {"1", "true", "yes", "on"}


def p6_on_air_detectors() -> frozenset[str]:
    raw = (os.getenv(_ENV_ON_AIR) or "").strip()
    if not raw:
        return _DEFAULT_ON_AIR
    parts = {item.strip() for item in raw.split(",") if item.strip()}
    return frozenset(parts) if parts else _DEFAULT_ON_AIR


def p6_force_shadow_detectors() -> frozenset[str]:
    raw = (os.getenv(_ENV_ON_AIR_FORCE_SHADOW) or "").strip()
    if not raw:
        return frozenset()
    return frozenset(item.strip() for item in raw.split(",") if item.strip())


def detector_air_decision(detector_id: Optional[str], candidate: Optional[P6Candidate] = None) -> str:
    """Return ``on_air``, ``shadow``, or ``blocked``."""
    if not detector_id:
        return "shadow"
    if detector_id in p6_force_shadow_detectors():
        return "shadow"
    if detector_id in _ML_GATED:
        if candidate is not None and candidate.disposition == "shadow":
            return "shadow"
        if not forecast_beats_naive_from_e0():
            return "shadow"
    if detector_id not in p6_on_air_detectors():
        return "shadow"
    if candidate is not None and candidate.disposition == "shadow":
        return "shadow"
    return "on_air"


def may_publish_on_air(
    *,
    live_mode: bool,
    detector_id: Optional[str],
    candidate: Optional[P6Candidate],
    spoken: str,
    grounding: str,
) -> bool:
    if not live_mode or not spoken or grounding != "passed":
        return False
    return detector_air_decision(detector_id, candidate) == "on_air"


__all__ = [
    "detector_air_decision",
    "may_publish_on_air",
    "p6_force_shadow_detectors",
    "p6_live_enabled",
    "p6_on_air_detectors",
]