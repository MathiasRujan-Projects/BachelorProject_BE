"""Trace enrichment for P6-9 live eval (TTS cost on engineer trace rows)."""
from __future__ import annotations

from typing import Any, Optional


def enrich_trace_tts(
    trace: dict[str, Any],
    *,
    tts_ms: Optional[float],
    tts_chars: int,
    tts_est_cost_usd: float,
) -> dict[str, Any]:
    latencies = dict(trace.get("latencies") or {})
    if tts_ms is not None:
        latencies["tts_ms"] = round(float(tts_ms), 3)
    latencies["tts_chars"] = int(tts_chars)
    latencies["tts_est_cost_usd"] = round(float(tts_est_cost_usd), 8)
    trace["latencies"] = latencies
    return trace


__all__ = ["enrich_trace_tts"]