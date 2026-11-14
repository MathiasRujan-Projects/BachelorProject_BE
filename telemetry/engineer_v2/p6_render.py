"""Deterministic proactive line variants (P6-7). All spoken words are vetted templates."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Literal, Optional

from telemetry.engineer_v2.contract import RaceFacts

Direction = Literal["slower", "faster"]


@dataclass(frozen=True)
class ProactiveRenderContext:
    detector_id: str
    value_s: float
    direction: Direction
    phase5_action: Optional[str]
    decision_fresh: bool
    uncertainty: str
    draft: str


def _spoken_number_g(value_s: float) -> str:
    return f"{value_s:g}"


def en_duration_word(value_s: float) -> str:
    return "second" if _spoken_number_g(value_s) == "1" else "seconds"


def it_duration_word(value_s: float) -> str:
    return "secondo" if _spoken_number_g(value_s) == "1" else "secondi"


def format_sim_alternative_draft(loss: float) -> str:
    """English draft for ``sim_alternative_loss`` (sign: positive alt slower, negative faster)."""
    mag = abs(loss)
    unit = en_duration_word(mag)
    if loss > 0:
        return f"Alternative plan is about {mag:g} {unit} slower on the sim."
    return f"Alternative plan is about {mag:g} {unit} faster on the sim."


def _parse_loss_from_evidence(evidence: tuple[str, ...]) -> Optional[float]:
    for item in evidence:
        if item.startswith("alternative_loss_s="):
            try:
                return float(item.split("=", 1)[1])
            except ValueError:
                return None
    return None


def build_proactive_render_context(
    *,
    detector_id: str,
    evidence: tuple[str, ...],
    spoken_candidate: str,
    facts: RaceFacts,
) -> Optional[ProactiveRenderContext]:
    if detector_id != "sim_alternative_loss":
        return None
    loss = _parse_loss_from_evidence(evidence)
    if loss is None or loss == 0:
        return None
    direction: Direction = "slower" if loss > 0 else "faster"
    action = facts.action if facts.decision_fresh else None
    uncertainty = ""
    for item in evidence:
        if item.startswith("traffic="):
            uncertainty = item.split("=", 1)[1]
    draft = spoken_candidate or format_sim_alternative_draft(loss)
    return ProactiveRenderContext(
        detector_id=detector_id,
        value_s=abs(loss),
        direction=direction,
        phase5_action=action,
        decision_fresh=bool(facts.decision_fresh),
        uncertainty=uncertainty,
        draft=draft,
    )


def _it_comparative(direction: Direction, *, feminine: bool) -> str:
    if direction == "slower":
        return "più lenta" if feminine else "più lento"
    return "più veloce"


_Renderer = Callable[[ProactiveRenderContext], str]

_SIM_ALT_VARIANTS: dict[str, _Renderer] = {
    "0": lambda ctx: ctx.draft,
    "sim_alt_en_1": lambda ctx: (
        f"Alternative plan is about {ctx.value_s:g} {en_duration_word(ctx.value_s)} "
        f"{ctx.direction} on the sim."
    ),
    "sim_alt_en_2": lambda ctx: (
        f"On the sim, the other plan is about {ctx.value_s:g} {en_duration_word(ctx.value_s)} "
        f"{ctx.direction}."
    ),
    "sim_alt_en_3": lambda ctx: (
        f"The sim shows the alternative is about {ctx.value_s:g} {en_duration_word(ctx.value_s)} "
        f"{ctx.direction}."
    ),
    "sim_alt_it_1": lambda ctx: (
        f"Il piano alternativo è circa {ctx.value_s:g} {it_duration_word(ctx.value_s)} "
        f"{_it_comparative(ctx.direction, feminine=False)} al sim."
    ),
    "sim_alt_it_2": lambda ctx: (
        f"Al sim, l'altro piano è circa {ctx.value_s:g} {it_duration_word(ctx.value_s)} "
        f"{_it_comparative(ctx.direction, feminine=False)}."
    ),
    "sim_alt_it_3": lambda ctx: (
        f"Secondo il sim, l'alternativa è circa {ctx.value_s:g} {it_duration_word(ctx.value_s)} "
        f"{_it_comparative(ctx.direction, feminine=True)}."
    ),
}

def en_lap_word(laps: int) -> str:
    return "lap" if f"{laps:d}" == "1" else "laps"


def it_lap_word(laps: int) -> str:
    return "giro" if f"{laps:d}" == "1" else "giri"


def format_cliff_draft(laps: int) -> str:
    return f"Tyre life is about {laps} {en_lap_word(laps)} to the cliff."


def round_sim_loss_for_speech(loss: float, *, decimals: int = 1) -> float:
    return round(float(loss), decimals)


_CLIFF_VARIANTS: dict[str, Callable[[int], str]] = {
    "0": format_cliff_draft,
    "cliff_en_1": lambda laps: f"Tyre life is about {laps} {en_lap_word(laps)} to the cliff.",
    "cliff_en_2": lambda laps: f"About {laps} {en_lap_word(laps)} to the tyre cliff on the forecast.",
    "cliff_en_3": lambda laps: f"The forecast shows about {laps} {en_lap_word(laps)} to the cliff.",
    "cliff_it_1": lambda laps: f"Vita gomme circa {laps} {it_lap_word(laps)} al limite.",
    "cliff_it_2": lambda laps: f"Circa {laps} {it_lap_word(laps)} al cliff delle gomme secondo il forecast.",
    "cliff_it_3": lambda laps: f"Il forecast indica circa {laps} {it_lap_word(laps)} al limite gomme.",
}


def render_cliff_variant(variant_id: str, laps: int) -> str:
    renderer = _CLIFF_VARIANTS.get(variant_id) or _CLIFF_VARIANTS["0"]
    return " ".join(renderer(laps).split())


def cliff_variant_ids() -> tuple[str, ...]:
    return tuple(sorted(_CLIFF_VARIANTS, key=lambda k: (k != "0", k)))


_DETECTORS: dict[str, frozenset[str]] = {
    "sim_alternative_loss": frozenset(_SIM_ALT_VARIANTS),
    "forecast_tyre_cliff": frozenset(_CLIFF_VARIANTS),
}


def proactive_variant_ids(detector_id: str) -> tuple[str, ...]:
    keys = _DETECTORS.get(detector_id)
    if not keys:
        return ("0",)
    return tuple(sorted(keys, key=lambda k: (k != "0", k)))


def render_proactive_variant(variant_id: str, ctx: ProactiveRenderContext) -> Optional[str]:
    allowed = _DETECTORS.get(ctx.detector_id)
    if not allowed or variant_id not in allowed:
        return None
    if ctx.detector_id == "forecast_tyre_cliff":
        laps = int(ctx.value_s)
        return render_cliff_variant(variant_id, laps)
    renderer = _SIM_ALT_VARIANTS.get(variant_id)
    if renderer is None:
        return None
    text = renderer(ctx)
    return " ".join(str(text).split())


__all__ = [
    "ProactiveRenderContext",
    "build_proactive_render_context",
    "cliff_variant_ids",
    "en_duration_word",
    "en_lap_word",
    "format_cliff_draft",
    "format_sim_alternative_draft",
    "it_duration_word",
    "it_lap_word",
    "proactive_variant_ids",
    "render_cliff_variant",
    "render_proactive_variant",
    "round_sim_loss_for_speech",
]