"""Provider-independent phrasing for the conversation layer.

``FakeLlm`` is the default. It classifies with keywords and returns the
template draft unchanged. A different provider is used only when the caller
passes an explicit config object. This module does not read an API key or import an HTTP library.

Any non-fake ``phrase`` result is checked before it can be spoken. A number,
or a car, position, or pit word, that is not already in the draft or in the
facts the draft used, is rejected and the draft is kept. That is the same
idea as ``radio_voice.keep_phrased``: the model may tidy a sentence, and it
may not add a fact.
"""
from __future__ import annotations

import json
import re
from typing import Any, Mapping, Optional, Protocol

from telemetry.engineer_v2.contract import REFERENT_CAR_AHEAD, REFERENT_CAR_BEHIND

UNKNOWN = "UNKNOWN"
TYRE_STATUS = "TYRE_STATUS"
EXTEND_STINT = "EXTEND_STINT"
GAP_BEHIND = "GAP_BEHIND"
GAP_AHEAD = "GAP_AHEAD"
CAR_BEHIND = "CAR_BEHIND"
CAR_AHEAD = "CAR_AHEAD"
PACE = "PACE"
PACE_BEHIND = "PACE_BEHIND"
PACE_AHEAD = "PACE_AHEAD"
SHOULD_BOX = "SHOULD_BOX"
FUEL = "FUEL"
ERS = "ERS"
POSITION = "POSITION"
LAPS_REMAINING = "LAPS_REMAINING"
RACE_CONTROL = "RACE_CONTROL"
WEATHER = "WEATHER"
FULL_UPDATE = "FULL_UPDATE"
REPEAT = "REPEAT"
RIVAL_INFO = "RIVAL_INFO"
OTHER_DRIVER = "OTHER_DRIVER"

_CARDINALS = (
    "zero",
    "one",
    "two",
    "three",
    "four",
    "five",
    "six",
    "seven",
    "eight",
    "nine",
    "ten",
    "eleven",
    "twelve",
    "thirteen",
    "fourteen",
    "fifteen",
    "sixteen",
    "seventeen",
    "eighteen",
    "nineteen",
    "twenty",
    "thirty",
    "forty",
    "fifty",
    "sixty",
    "seventy",
    "eighty",
    "ninety",
    "hundred",
    "thousand",
)
_CARDINAL_RE = re.compile(r"\b(" + "|".join(sorted(_CARDINALS, key=len, reverse=True)) + r")\b", re.I)
_GUARDED_WORD = re.compile(r"\b(box|boxing|pit|pitting|position|car|cars)\b", re.I)
_STAY_OUT = re.compile(r"\bstay out\b", re.I)
_P_TOKEN = re.compile(r"\bp(\d+)\b", re.I)
_NUMBER = re.compile(r"\d+(?:\.\d+)?")
_PHASE_FIVE = re.compile(r"\bphase\s+5\b", re.I)
_COMPOUND_WORD = re.compile(
    r"\b(intermediates|intermediate|softs|mediums|hards|inters|wets|soft|medium|hard|inter|wet|c0|c1|c2|c3|c4|c5|c6)\b",
    re.I,
)
_WEATHER_WORD = re.compile(r"\b(overcast|cloud|clear|storm|rain)\b", re.I)
_UNAVAILABLE = re.compile(
    r"not available|don'?t have|do not have|isn'?t current|is not current",
    re.I,
)
# A model reply longer than a radio sentence is rejected and the draft is kept.
MAX_PHRASE_CHARS = 160
MAX_PHRASE_WORDS = 28
_EXTEND = re.compile(
    r"\b(extend|stint|go longer)\b|\bhow many laps can\b|\b(?:tyre|tire) life\b",
    re.I,
)
_SHOULD_BOX = re.compile(
    r"\b(?:should|shall|do) (?:we|i) (?:box|pit)\b"
    r"|\b(?:box|pit) (?:now|this lap)\b"
    r"|\btime to box\b"
    r"|\bwhen (?:should|do) (?:we|i) (?:pit|box)\b"
    r"|\bpit window\b",
    re.I,
)
_PACE_WORD = re.compile(r"\b(faster|slower|pace|quicker|gaining|closing)\b", re.I)
_BEHIND = re.compile(r"\bbehind\b", re.I)
_AHEAD = re.compile(r"\b(ahead|in front)\b", re.I)
_REPEAT = re.compile(
    r"\b(say that again|say again|what did you say|come again|repeat that|repeat)\b",
    re.I,
)


class UnknownProvider(ValueError):
    """The config named a provider this build will not call."""


class LlmProvider(Protocol):
    """Classify a question and optionally rephrase a grounded draft.

    ``phrase`` receives the template and the fact values that draft already
    used. It does not receive the rest of the race, and it does not choose
    BOX or STAY_OUT.
    """

    def classify_intent(self, question: str, dialogue: Any = None) -> str:
        """Return an intent name. A pronoun follow-up may read ``dialogue``."""

    def phrase(self, draft: str, facts_allowed: Mapping[str, Any]) -> str:
        """Return spoken text. Numbers must already be in ``draft`` or ``facts_allowed``."""


def normalize(text: str) -> str:
    raw = str(text or "").lower().replace("'", "").replace("’", "").replace("`", "")
    return " ".join(re.sub(r"[^a-z0-9]+", " ", raw).split())


def _rules(text: str) -> str:
    question = normalize(text)
    if not question:
        return UNKNOWN
    if _REPEAT.search(question):
        return REPEAT
    if _EXTEND.search(question):
        return EXTEND_STINT
    if _SHOULD_BOX.search(question) or question in {"box", "box now", "pit now"}:
        return SHOULD_BOX
    if _PACE_WORD.search(question):
        behind = _BEHIND.search(question)
        ahead = _AHEAD.search(question)
        if behind and not ahead:
            return PACE_BEHIND
        if ahead and not behind:
            return PACE_AHEAD
        return PACE
    if re.search(r"\b(gap|how close)\b", question):
        behind = _BEHIND.search(question)
        ahead = _AHEAD.search(question)
        if behind and not ahead:
            return GAP_BEHIND
        if ahead and not behind:
            return GAP_AHEAD
    if re.search(r"\b(?:car|guy|bloke) behind\b|\b(?:who is|whos) behind\b|\bbehind (?:me|us)\b", question):
        return CAR_BEHIND
    if re.search(
        r"\b(?:car|guy) (?:ahead|in front)\b|\b(?:who is|whos) (?:ahead|in front)\b|\bahead of me\b",
        question,
    ):
        return CAR_AHEAD
    if re.search(r"\b(tyres|tires|tyre|tire|degradation|deg)\b", question):
        return TYRE_STATUS
    if re.search(r"\bfuel\b", question):
        return FUEL
    if re.search(r"\b(ers|battery)\b", question) or "energy store" in question:
        return ERS
    if re.search(r"\b(position|where am i|where are we)\b", question):
        return POSITION
    if re.search(r"\b(laps remaining|laps left|laps to go|how many laps)\b", question):
        return LAPS_REMAINING
    if re.search(r"\b(safety car|virtual safety car|red flag|yellow flag|race control|vsc)\b", question):
        return RACE_CONTROL
    if re.search(r"\b(hamilton|verstappen|leclerc|sainz|norris|stroll|russell|piastri|alonso)\b", question):
        if re.search(r"\b(undercut|overcut|gap|pace|faster|slower|where is)\b", question):
            return RIVAL_INFO
        return OTHER_DRIVER
    if re.search(r"\bp\s*(\d{1,2})\b", question) and re.search(
        r"\b(gap|who|where|position|lap)\b", question
    ):
        return RIVAL_INFO
    if re.search(r"\b(car ahead|car behind|ahead car|behind car)\b", question):
        return RIVAL_INFO
    if re.search(r"\b(weather|forecast|rain|temperature|raining|training)\b", question):
        return WEATHER
    if re.search(
        r"\b(meteo|previsione|previsioni|pioggia|piove|temperatura|che tempo fa|com e il tempo|com il tempo)\b",
        question,
    ):
        return WEATHER
    if re.search(
        r"\b(full update|race update|give me an update|status update|hows the race|how is the race)\b",
        question,
    ):
        return FULL_UPDATE
    return UNKNOWN


class FakeLlm:
    """Deterministic classifier. ``phrase`` returns the draft unchanged."""

    def classify_intent(self, question: str, dialogue: Any = None) -> str:
        intent = _rules(question)
        if intent != PACE:
            return intent
        referent = getattr(dialogue, "last_referent", None)
        if referent == REFERENT_CAR_BEHIND:
            return PACE_BEHIND
        if referent == REFERENT_CAR_AHEAD:
            return PACE_AHEAD
        return PACE

    def phrase(self, draft: str, facts_allowed: Mapping[str, Any]) -> str:
        del facts_allowed
        return draft

    def choose_proactive_variant(
        self,
        *,
        variant_ids: list[str] | tuple[str, ...],
        detector_id: str = "",
        timeout_s: Optional[float] = None,
    ) -> str:
        del detector_id, timeout_s
        preferred = "0" if "0" in variant_ids else (variant_ids[0] if variant_ids else "0")
        return json.dumps(
            {
                "decision": "keep",
                "variant_id": preferred,
                "priority": "normal",
                "reason": "fake_default",
            }
        )


def _numbers_equal(left: float, right: float) -> bool:
    scale = max(1.0, abs(right))
    return abs(left - right) <= 1e-6 * scale


def _grounding_skip_metadata_key(key: Any) -> bool:
    """Keys whose values are labels or trace ids, not measured quantities."""
    raw = str(key).strip().lower().replace("-", "_")
    if raw in ("model_versions", "version", "trace_id", "schema"):
        return True
    if raw.endswith("_version") or raw.endswith("_id") or raw.endswith("_schema"):
        return True
    return False


_NON_MEASURED_GROUNDING_KEY = re.compile(
    r"(?:^position$|race_number|vehicle_idx|car_index|player_index|"
    r"lap_number|lap_count|total_laps|live_lap|completed_lap|"
    r"resolve_kind|player_leading|pit_lap|is_outlap|result_status|"
    r"two_stop|pit_laps|stop_count|^stops$|"
    r"session_uid|data_kind|available|source$|name$|kind$|notes?$|"
    r"^index$|^count$|delta_sign|mode$|query$)",
    re.I,
)
_MEASURED_GROUNDING_KEY = re.compile(
    r"(delta|gap|lap_time|pace|duration|seconds|spoken_phrase|"
    r"time_ms|time_s|_ms$|_s$|wear_pct|surplus|best_lap)",
    re.I,
)
_MEASURED_CONTAINER_KEY = frozenset({"player", "rival", "result", "laps", "spoken_phrases", "basis"})


def _measured_grounding_payload(obj: Any) -> Any:
    """Strip positions, race numbers, and lap indices from a grounding corpus."""
    if isinstance(obj, bool) or obj is None:
        return None
    if isinstance(obj, (int, float, str)):
        return obj
    if isinstance(obj, Mapping):
        out: dict[Any, Any] = {}
        for key, value in obj.items():
            if _grounding_skip_metadata_key(key):
                continue
            raw = str(key).strip().lower().replace("-", "_")
            if _NON_MEASURED_GROUNDING_KEY.search(raw):
                if isinstance(value, Mapping):
                    nested = _measured_grounding_payload(value)
                    if nested:
                        out[key] = nested
                continue
            if raw in _MEASURED_CONTAINER_KEY or _MEASURED_GROUNDING_KEY.search(raw):
                if isinstance(value, (Mapping, list, tuple)):
                    out[key] = _measured_grounding_payload(value)
                else:
                    out[key] = value
            elif isinstance(value, (int, float)) and not isinstance(value, bool):
                out[key] = value
            elif isinstance(value, Mapping):
                nested = _measured_grounding_payload(value)
                if nested:
                    out[key] = nested
            elif isinstance(value, (list, tuple)):
                nested = _measured_grounding_payload(value)
                if nested:
                    out[key] = nested
        return out or None
    if isinstance(obj, (list, tuple)):
        items = [_measured_grounding_payload(value) for value in obj]
        kept = [item for item in items if item is not None]
        return kept if kept else None
    return None


def _has_measured_number(obj: Any, target: float) -> bool:
    """Like ``_has_number`` but ignores position, race numbers, and lap indices."""
    filtered = _measured_grounding_payload(obj)
    if filtered is None:
        return False
    return _has_number(filtered, target)


def _has_number(obj: Any, target: float) -> bool:
    if isinstance(obj, bool) or obj is None:
        return False
    if isinstance(obj, (int, float)):
        return _numbers_equal(float(obj), target)
    if isinstance(obj, str):
        return any(_numbers_equal(float(token), target) for token in _NUMBER.findall(obj))
    if isinstance(obj, Mapping):
        for key, value in obj.items():
            if _grounding_skip_metadata_key(key):
                continue
            if _has_number(value, target):
                return True
        for key in obj:
            if _grounding_skip_metadata_key(key):
                continue
            if _has_number(key, target):
                return True
        return False
    if isinstance(obj, (list, tuple)):
        return any(_has_number(value, target) for value in obj)
    return False


def _has_position(obj: Any, number: int, inherited: bool = False) -> bool:
    if isinstance(obj, bool) or obj is None:
        return False
    if inherited and isinstance(obj, (int, float)) and _numbers_equal(float(obj), float(number)):
        return True
    if isinstance(obj, Mapping):
        for key, value in obj.items():
            named = "position" in str(key).lower()
            if _has_position(value, number, inherited or named):
                return True
        return False
    if isinstance(obj, (list, tuple)):
        return any(_has_position(value, number, inherited) for value in obj)
    return False


def _word_in(word: str, corpus: str) -> bool:
    return re.search(r"\b" + re.escape(word.lower()) + r"\b", corpus) is not None


def phrasing_grounded(phrased: str, draft: str, facts_allowed: Optional[Mapping[str, Any]] = None) -> bool:
    """True when ``phrased`` adds no number and no car, position, or pit word.

    Comparison is case-insensitive. Underscores in the draft and the facts are
    spaces, so the action ``STAY_OUT`` already contains "stay out" and ``BOX``
    already contains "box". Spoken drafts use "Stay out" and "Box" rather
    than the raw codes. A bool is not the number 1.
    """
    spoken = " ".join(str(phrased or "").split())
    if not spoken or "!" in spoken:
        return False
    if len(spoken) > MAX_PHRASE_CHARS or len(spoken.split()) > MAX_PHRASE_WORDS:
        return False
    if _UNAVAILABLE.search(spoken) and not _UNAVAILABLE.search(draft):
        return False
    allowed = facts_allowed or {}
    try:
        blob = json.dumps(allowed, default=str, ensure_ascii=True)
    except (TypeError, ValueError):
        blob = str(allowed)
    corpus = f"{draft}\n{blob}".lower().replace("_", " ")
    draft_words = draft.lower().replace("_", " ")
    # "Phase 5" names the pit-call authority. The digit is not a measured gap.
    measured = _PHASE_FIVE.sub("phase five", spoken)
    for token in _NUMBER.findall(measured):
        in_draft = re.search(r"(?<![\d.])" + re.escape(token) + r"(?![\d.])", draft) is not None
        if not in_draft and not _has_number(allowed, float(token)):
            return False
    if not _claims_supported(spoken, corpus):
        return False
    if not _call_order_supported(spoken, allowed):
        return False
    for word in _CARDINAL_RE.findall(spoken):
        if not _word_in(word, draft_words):
            return False
    for word in _GUARDED_WORD.findall(spoken):
        if not _word_in(word, corpus):
            return False
    if _STAY_OUT.search(spoken) and not _STAY_OUT.search(corpus):
        return False
    for token in _P_TOKEN.findall(spoken):
        label = f"p{token}"
        in_draft = re.search(r"\bp" + re.escape(token) + r"\b", draft, re.I) is not None
        if not in_draft and not _has_position(allowed, int(token)):
            return False
        del label
    return True


def _claims_supported(spoken: str, corpus: str) -> bool:
    """Compound, weather, and race-control words must already be in the draft or the facts."""
    lower = spoken.lower()
    for word in _COMPOUND_WORD.findall(spoken):
        if not _word_in(word, corpus):
            return False
    for word in _WEATHER_WORD.findall(spoken):
        if not _word_in(word, corpus):
            lowered_corpus = corpus.lower()
            if word.lower() == "rain" and "rain_percentage" in lowered_corpus:
                continue
            return False
    if "red flag" in lower and "red flag" not in corpus:
        return False
    virtual = "virtual safety car" in lower or re.search(r"\bvsc\b", lower) is not None
    if virtual and "virtual safety car" not in corpus and not _word_in("vsc", corpus):
        return False
    claims_safety = (
        "safety car" in lower and "virtual safety car" not in lower and "no safety car" not in lower
    )
    if claims_safety and "safety car" not in corpus.replace("no safety car", " "):
        return False
    if re.search(r"\bgreen flag\b", lower) and "green flag" not in corpus and not _word_in("green", corpus):
        return False
    return True


def _call_order_supported(spoken: str, allowed: Mapping[str, Any]) -> bool:
    """A phrase may not put box ahead of a fresh STAY_OUT, or stay out in place of BOX."""
    action = str(allowed.get("action") or "").upper()
    lower = spoken.lower()
    says_box = re.search(r"\bbox", lower) is not None
    says_stay = "stay out" in lower
    if action == "STAY_OUT" and says_box:
        stay_at = lower.find("stay out")
        box_at = lower.find("box")
        if stay_at < 0 or box_at < stay_at:
            return False
    if action == "BOX" and says_stay and not says_box:
        return False
    return True


class ValidatingLlm:
    """Run ``phrase`` through :func:`phrasing_grounded`. Rejected text becomes the draft."""

    def __init__(self, inner: LlmProvider) -> None:
        self._inner = inner

    def classify_intent(self, question: str, dialogue: Any = None) -> str:
        return self._inner.classify_intent(question, dialogue)

    def phrase(self, draft: str, facts_allowed: Mapping[str, Any]) -> str:
        try:
            spoken = self._inner.phrase(draft, facts_allowed)
        except Exception:
            return draft
        if not isinstance(spoken, str):
            return draft
        if phrasing_grounded(spoken, draft, facts_allowed):
            return " ".join(spoken.split())
        return draft


def provider_from_config(config: Optional[Mapping[str, Any]] = None) -> LlmProvider:
    """Select a provider from an explicit mapping. The default is :class:`FakeLlm`.

    Environment variables are not read. A name other than ``fake`` is accepted
    only with an in-process ``impl``. There is no HTTP provider in this build.
    """
    if not config:
        return FakeLlm()
    name = str(config.get("provider") or "fake").strip().lower()
    if name in {"", "fake", "default"}:
        return FakeLlm()
    impl = config.get("impl")
    if impl is None or not callable(getattr(impl, "phrase", None)):
        raise UnknownProvider(
            f"Only the fake provider is configured. Refusing {name!r} without a network call."
        )
    return ValidatingLlm(impl)
