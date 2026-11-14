"""Deterministic proactive line variants (P6-7). All spoken words are vetted templates."""
from __future__ import annotations

import os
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


def format_sim_alternative_draft(loss: float) -> Optional[str]:
    """English draft for ``sim_alternative_loss`` (sign: positive alt slower, negative faster)."""
    rounded = round_sim_loss_for_speech(loss)
    mag = sim_spoken_magnitude(loss)
    if mag is None:
        return None
    token = format_sim_magnitude_token(mag)
    unit = en_duration_word(mag)
    if rounded > 0:
        return f"Alternative plan is about {token} {unit} slower on the sim."
    return f"Alternative plan is about {token} {unit} faster on the sim."


def _parse_cliff_laps_from_evidence(evidence: tuple[str, ...]) -> Optional[int]:
    for item in evidence:
        if item.startswith("tyre_laps_to_cliff="):
            try:
                return int(item.split("=", 1)[1])
            except ValueError:
                return None
    return None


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
    if detector_id == "forecast_tyre_cliff":
        laps = _parse_cliff_laps_from_evidence(evidence)
        if laps is None:
            return None
        draft = spoken_candidate or format_cliff_draft(laps)
        return ProactiveRenderContext(
            detector_id=detector_id,
            value_s=float(laps),
            direction="slower",
            phase5_action=facts.action if facts.decision_fresh else None,
            decision_fresh=bool(facts.decision_fresh),
            uncertainty="",
            draft=draft,
        )
    if detector_id != "sim_alternative_loss":
        return None
    loss = _parse_loss_from_evidence(evidence)
    if loss is None:
        return None
    mag = sim_spoken_magnitude(loss)
    if mag is None:
        return None
    direction: Direction = "slower" if loss > 0 else "faster"
    action = facts.action if facts.decision_fresh else None
    uncertainty = ""
    for item in evidence:
        if item.startswith("traffic="):
            uncertainty = item.split("=", 1)[1]
    draft = spoken_candidate or format_sim_alternative_draft(loss)
    if not draft:
        return None
    return ProactiveRenderContext(
        detector_id=detector_id,
        value_s=mag,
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


def _sim_token(ctx: ProactiveRenderContext) -> str:
    return format_sim_magnitude_token(ctx.value_s)

_SIM_ALT_VARIANTS: dict[str, _Renderer] = {
    "0": lambda ctx: ctx.draft,
    "sim_alt_en_1": lambda ctx: (
        f"Alternative plan is about {_sim_token(ctx)} {en_duration_word(ctx.value_s)} "
        f"{ctx.direction} on the sim."
    ),
    "sim_alt_en_2": lambda ctx: (
        f"On the sim, the other plan is about {_sim_token(ctx)} {en_duration_word(ctx.value_s)} "
        f"{ctx.direction}."
    ),
    "sim_alt_en_3": lambda ctx: (
        f"The sim shows the alternative is about {_sim_token(ctx)} {en_duration_word(ctx.value_s)} "
        f"{ctx.direction}."
    ),
    "sim_alt_it_1": lambda ctx: (
        f"Il piano alternativo è circa {_sim_token(ctx)} {it_duration_word(ctx.value_s)} "
        f"{_it_comparative(ctx.direction, feminine=False)} al sim."
    ),
    "sim_alt_it_2": lambda ctx: (
        f"Al sim, l'altro piano è circa {_sim_token(ctx)} {it_duration_word(ctx.value_s)} "
        f"{_it_comparative(ctx.direction, feminine=False)}."
    ),
    "sim_alt_it_3": lambda ctx: (
        f"Secondo il sim, l'alternativa è circa {_sim_token(ctx)} {it_duration_word(ctx.value_s)} "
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


def format_sim_magnitude_token(mag: float) -> str:
    """Format a already-rounded magnitude for templates (1.0 → ``1``, 2.4 → ``2.4``)."""
    value = float(mag)
    if value == 0:
        return "0"
    text = f"{value:g}"
    if text == "-0":
        return "0"
    return text


def sim_spoken_magnitude(loss: float, *, decimals: int = 1) -> Optional[float]:
    """Rounded magnitude for speech; ``None`` when rounded loss is zero."""
    rounded = round_sim_loss_for_speech(loss, decimals=decimals)
    if rounded == 0:
        return None
    mag = abs(rounded)
    return mag if mag != 0 else None


_CLIFF_VARIANTS: dict[str, Callable[[int], str]] = {
    "0": format_cliff_draft,
    "cliff_en_1": lambda laps: f"Tyre life is about {laps} {en_lap_word(laps)} to the cliff.",
    "cliff_en_2": lambda laps: f"About {laps} {en_lap_word(laps)} to the tyre cliff on the forecast.",
    "cliff_en_3": lambda laps: f"The forecast shows about {laps} {en_lap_word(laps)} to the cliff.",
    "cliff_it_1": lambda laps: f"Vita gomme circa {laps} {it_lap_word(laps)} al limite.",
    "cliff_it_2": lambda laps: (
        f"Circa {laps} {it_lap_word(laps)} al limite di degrado gomme secondo la previsione."
    ),
    "cliff_it_3": lambda laps: (
        f"La previsione indica circa {laps} {it_lap_word(laps)} al limite delle gomme."
    ),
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


_IT_LANGUAGE_TAGS = frozenset({"it", "it-it", "it_it"})


def normalize_p6_language(raw: str) -> str:
    """``it`` only for exact Italian tags (e.g. not ``item``)."""
    tag = str(raw or "").strip().lower().replace("_", "-")
    if tag in _IT_LANGUAGE_TAGS:
        return "it"
    return "en"


def p6_proactive_language() -> str:
    """Active radio language for proactive templates (``en`` or ``it``)."""
    for key in ("F1_ENGINEER_V2_P6_LANGUAGE", "TALKBACK_LANGUAGE"):
        raw = os.environ.get(key, "").strip()
        if raw:
            return normalize_p6_language(raw)
    return "en"


def proactive_variant_ids_for_language(detector_id: str, language: str) -> tuple[str, ...]:
    """Variant ids for the picker: ``0`` is locale draft; no cross-language ids."""
    all_ids = proactive_variant_ids(detector_id)
    lang = normalize_p6_language(str(language or ""))
    if lang == "it":
        localized = tuple(v for v in all_ids if "_it_" in v)
        return ("0",) + localized if localized else ("0",)
    localized = tuple(v for v in all_ids if "_en_" in v)
    return ("0",) + localized if localized else ("0",)


def default_localized_variant(detector_id: str, language: str) -> str:
    lang = normalize_p6_language(str(language or ""))
    for vid in proactive_variant_ids_for_language(detector_id, lang):
        if lang == "it" and "_it_" in vid:
            return vid
        if lang == "en" and "_en_" in vid:
            return vid
    return "0"


def render_localized_proactive(ctx: ProactiveRenderContext, *, language: Optional[str] = None) -> str:
    """Render the default vetted line for ``language`` (no LLM)."""
    lang = language or p6_proactive_language()
    variant_id = default_localized_variant(ctx.detector_id, lang)
    if variant_id == "0":
        return ctx.draft
    rendered = render_proactive_variant(variant_id, ctx)
    return rendered or ctx.draft


def render_proactive_variant(variant_id: str, ctx: ProactiveRenderContext) -> Optional[str]:
    allowed = _DETECTORS.get(ctx.detector_id)
    picker_allowed = frozenset(proactive_variant_ids_for_language(ctx.detector_id, p6_proactive_language()))
    if variant_id not in picker_allowed:
        return None
    if variant_id == "0":
        return render_localized_proactive(ctx)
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
    "default_localized_variant",
    "normalize_p6_language",
    "p6_proactive_language",
    "proactive_variant_ids",
    "proactive_variant_ids_for_language",
    "render_localized_proactive",
    "render_cliff_variant",
    "render_proactive_variant",
    "format_sim_magnitude_token",
    "round_sim_loss_for_speech",
    "sim_spoken_magnitude",
]