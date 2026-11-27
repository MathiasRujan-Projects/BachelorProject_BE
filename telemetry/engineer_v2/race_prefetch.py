"""Extract race-tool arguments from driver questions for v2 prefetch (rules path)."""
from __future__ import annotations

import re
from typing import Any, Optional

from telemetry.voice_talkback.understand import understand


def _fold(text: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9 #]+", " ", str(text or "").lower()).split())


def infer_gap_trend_target(question: str) -> Optional[str]:
    q = _fold(question)
    if re.search(r"\b(dietro|behind)\b", q) and not re.search(r"\b(davanti|ahead|in front)\b", q):
        return "behind"
    if re.search(r"\b(davanti|ahead|in front)\b", q):
        return "ahead"
    if re.search(r"\bguadagn", q) and re.search(r"\bdietro\b", q):
        return "behind"
    if re.search(r"\bguadagn", q) and re.search(r"\bdavanti\b", q):
        return "ahead"
    if re.search(r"\b(am i gaining|are we gaining|closing on)\b", q):
        return "ahead"
    return None


def infer_get_gap_args(question: str) -> Optional[dict[str, Any]]:
    q = _fold(question)
    if re.search(r"\b(leader|in testa|dal leader)\b", q) and re.search(r"\b(gap|distacco|distanza|far)\b", q):
        return {"to": "leader", "query": question}
    if re.search(r"\bgap\b", q) and re.search(r"\bp\s*(\d{1,2})\b", q):
        return {"to": "driver", "query": question}
    if re.search(r"\b(davanti|ahead|in front)\b", q) and re.search(r"\b(gap|distacco|distanza)\b", q):
        return {"to": "ahead", "query": question}
    if re.search(r"\b(dietro|behind)\b", q) and re.search(r"\b(gap|distacco|distanza)\b", q):
        return {"to": "behind", "query": question}
    if re.search(r"\b(gap|distacco|distanza)\b", q) and re.search(
        r"\b(with|con|con la|con il|to|da|between me and)\b", q
    ):
        if re.search(r"\b(leader|ahead|behind|davanti|dietro|in front|in testa)\b", q):
            return None
        return {"to": "driver", "query": question}
    if re.search(r"\b(gap|distacco)\b", q) and re.search(
        r"\b(car number|number\s+\d{1,2})\b", q
    ):
        return {"to": "driver", "query": question}
    if re.search(r"\b(gap|distacco)\b", q) and re.search(
        r"\b(hamilton|verstappen|leclerc|albon|russell|hadjar)\b", q
    ):
        return {"to": "driver", "query": question}
    return None


def infer_get_driver_args(question: str) -> Optional[dict[str, Any]]:
    q = _fold(question)
    if re.search(r"\b(where is|dove)\b", q):
        return {"query": question}
    if re.search(
        r"\b(hamilton|verstappen|leclerc|sainz|norris|stroll|russell|piastri|alonso|pitted|pit stop|changed.*wing|his wing)\b",
        q,
    ):
        return {"query": question}
    if re.search(r"\b(undercut|overcut)\b", q):
        return {"query": question}
    if re.search(r"\bhas\s+\w+\s+pitted\b", q):
        return {"query": question}
    return None


def prefetch_args_for_tool(name: str, question: str) -> Optional[dict[str, Any]]:
    if name == "get_gap":
        return infer_get_gap_args(question)
    if name == "get_driver":
        return infer_get_driver_args(question)
    if name == "get_gap_trend":
        target = infer_gap_trend_target(question)
        return {"target": target, "laps": 3} if target else None
    if name == "get_target_lap_time":
        if re.search(r"\b(target lap|tempo obiettivo)\b", _fold(question)):
            return {"query": question}
        return None
    if name == "evaluate_rejoin":
        if re.search(r"\b(rejoin|pit now|position will i|esco|mi fermo ora)\b", _fold(question)):
            return {"pit_lap": "now"}
        return None
    return None


def filtered_prefetch_names(intent: str, question: str, base: tuple[str, ...]) -> tuple[str, ...]:
    """Drop race tools that cannot be parameterized from this question."""
    out: list[str] = []
    for name in base:
        if name in ("get_gap", "get_driver", "get_gap_trend", "get_target_lap_time", "evaluate_rejoin"):
            if prefetch_args_for_tool(name, question) is None:
                continue
        out.append(name)
    if understand(question).intent in ("RAIN_BEFORE_PIT", "PIT_WINDOW") and "evaluate_overtake_strategy" in out:
        out.remove("evaluate_overtake_strategy")
    return tuple(out)