"""Forecast cliff lap normalization and tool-row lookup (P6-8)."""
from __future__ import annotations

import math
from typing import Any, Mapping, Optional, Sequence

from telemetry.engineer_v2.p6_render import format_cliff_draft, render_cliff_variant

_CLIFF_INT_EPS = 1e-9


def normalize_cliff_laps(value: Any) -> Optional[int]:
    """Accept only finite integers ≥1 within ``1e-9``; fail closed otherwise."""
    if isinstance(value, bool) or value is None:
        return None
    if not isinstance(value, (int, float)):
        return None
    number = float(value)
    if not math.isfinite(number):
        return None
    if number < 1.0:
        return None
    nearest = round(number)
    if abs(number - nearest) > _CLIFF_INT_EPS:
        return None
    return int(nearest)


def cliff_laps_from_forecast_row(tool_rows: Sequence[Mapping[str, Any]]) -> Optional[int]:
    for row in tool_rows:
        if str(row.get("name") or "") != "forecast_outlook":
            continue
        if row.get("available") is not True:
            continue
        block = row.get("result")
        if not isinstance(block, Mapping):
            continue
        return normalize_cliff_laps(block.get("tyre_laps_to_cliff"))
    return None


def render_cliff_candidate(laps: int, *, variant_id: str = "0") -> str:
    if variant_id == "0":
        return format_cliff_draft(laps)
    return render_cliff_variant(variant_id, laps)


__all__ = [
    "cliff_laps_from_forecast_row",
    "normalize_cliff_laps",
    "render_cliff_candidate",
]