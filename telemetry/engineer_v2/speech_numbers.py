"""Parse spoken English/Italian number phrases into numeric values."""
from __future__ import annotations

import re
import unicodedata
from typing import Any, Optional, Sequence

from telemetry.engineer_v2.llm import _NUMBER, _has_number

_DIGIT = re.compile(r"\d+(?:\.\d+)?")
_TOKEN = re.compile(r"\d+(?:\.\d+)?|[a-zA-Zàèéìòù]+")

_ONES_EN = {
    "zero": 0,
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
    "thirteen": 13,
    "fourteen": 14,
    "fifteen": 15,
    "sixteen": 16,
    "seventeen": 17,
    "eighteen": 18,
    "nineteen": 19,
}
_TENS_EN = {
    "twenty": 20,
    "thirty": 30,
    "forty": 40,
    "fifty": 50,
    "sixty": 60,
    "seventy": 70,
    "eighty": 80,
    "ninety": 90,
}
_ORDINAL_EN = {
    "first": 1,
    "second": 2,
    "third": 3,
    "fourth": 4,
    "fifth": 5,
    "sixth": 6,
    "seventh": 7,
    "eighth": 8,
    "ninth": 9,
    "tenth": 10,
    "eleventh": 11,
    "twelfth": 12,
    "thirteenth": 13,
    "fourteenth": 14,
    "fifteenth": 15,
    "sixteenth": 16,
    "seventeenth": 17,
    "eighteenth": 18,
    "nineteenth": 19,
    "twentieth": 20,
}
_ONES_IT = {
    "zero": 0,
    "uno": 1,
    "un": 1,
    "due": 2,
    "tre": 3,
    "tré": 3,
    "quattro": 4,
    "cinque": 5,
    "sei": 6,
    "sette": 7,
    "otto": 8,
    "nove": 9,
    "dieci": 10,
    "undici": 11,
    "dodici": 12,
    "tredici": 13,
    "quattordici": 14,
    "quindici": 15,
    "sedici": 16,
    "diciassette": 17,
    "diciotto": 18,
    "diciannove": 19,
}
_TENS_IT = {
    "venti": 20,
    "trenta": 30,
    "quaranta": 40,
    "cinquanta": 50,
    "sessanta": 60,
    "settanta": 70,
    "ottanta": 80,
    "novanta": 90,
}
_SCALE_EN = {"hundred": 100, "thousand": 1000}
_SCALE_IT = {"cento": 100, "mille": 1000, "mila": 1000}

_ARTICLES = frozenset({"un", "una", "a", "an"})
_TIME_UNIT = frozenset({"second", "seconds", "sec", "secs", "secondo", "secondi"})
_ORDINAL_PLACE = frozenset({"place", "posto", "position", "platz"})

_ALL_STEMS = tuple(
    sorted(
        set(_ONES_EN)
        | set(_TENS_EN)
        | set(_ORDINAL_EN)
        | set(_SCALE_EN)
        | set(_ONES_IT)
        | set(_TENS_IT)
        | set(_SCALE_IT)
        | {"half", "mezzo", "point", "virgola", "punto"},
        key=len,
        reverse=True,
    )
)


def _strip_accents(word: str) -> str:
    folded = unicodedata.normalize("NFD", word.lower())
    return "".join(ch for ch in folded if unicodedata.category(ch) != "Mn")


def _norm(word: str) -> str:
    w = _strip_accents(word)
    if w == "tre":
        return "tre"
    return w


def _word_value(word: str) -> Optional[int]:
    w = _norm(word)
    if w in _ONES_EN or w in _TENS_EN or w in _SCALE_EN:
        return _ONES_EN.get(w) or _TENS_EN.get(w) or _SCALE_EN.get(w)
    if w in _ONES_IT or w in _TENS_IT or w in _SCALE_IT:
        return _ONES_IT.get(w) or _TENS_IT.get(w) or _SCALE_IT.get(w)
    return None


def _combine_parts(parts: Sequence[str]) -> Optional[float]:
    if not parts:
        return None
    if any(_norm(p) in {"half", "mezzo"} for p in parts) and len(parts) == 1:
        return 0.5
    total = 0
    current = 0
    for raw in parts:
        w = _norm(raw)
        if w in _ONES_EN or w in _ONES_IT:
            val = _ONES_EN.get(w, _ONES_IT.get(w))
            current += val
            continue
        if w in _TENS_EN or w in _TENS_IT:
            current += _TENS_EN.get(w, _TENS_IT.get(w))
            continue
        if w in _SCALE_EN:
            current = max(1, current) * _SCALE_EN[w]
            continue
        if w in _SCALE_IT:
            if w in {"mille", "mila"} and current > 0:
                current *= 1000
            else:
                current = max(1, current) * _SCALE_IT[w]
            continue
        if w == "cento":
            current = max(1, current) * 100
            continue
        return None
    return float(total + current)


def _split_glued(word: str) -> Optional[float]:
    w = _norm(word)
    if not w.isalpha():
        return None
    parts: list[str] = []
    pos = 0
    while pos < len(w):
        matched = False
        for stem in _ALL_STEMS:
            stem_n = _norm(stem)
            if w.startswith(stem_n, pos):
                parts.append(stem_n)
                pos += len(stem_n)
                matched = True
                break
        if not matched:
            return None
    if len(parts) < 2:
        return None
    return _combine_parts(parts)


def _tokens(text: str) -> list[str]:
    return [m.group(0) for m in _TOKEN.finditer(text)]


def _is_article(tokens: list[str], index: int) -> bool:
    word = _norm(tokens[index])
    if word in _ARTICLES:
        return True
    if word == "uno" and index + 1 < len(tokens):
        nxt = _norm(tokens[index + 1])
        if nxt not in _ONES_IT and nxt not in _TENS_IT and nxt not in _SCALE_IT and nxt not in {"half", "mezzo", "point", "virgola"}:
            return True
    return False


def _is_time_unit(tokens: list[str], index: int) -> bool:
    word = _norm(tokens[index])
    if word not in _TIME_UNIT:
        return False
    if index > 0 and _DIGIT.match(tokens[index - 1]):
        return True
    if index > 0 and _norm(tokens[index - 1]) in _ONES_EN | _TENS_EN | _ONES_IT | _TENS_IT:
        return True
    if index > 0 and _split_glued(tokens[index - 1]) is not None:
        return True
    if word in {"second", "seconds"} and index + 1 < len(tokens) and _norm(tokens[index + 1]) in _ORDINAL_PLACE:
        return False
    if word == "secondo" and index + 1 < len(tokens):
        nxt = _norm(tokens[index + 1])
        if nxt in {"me", "te"}:
            return True
        if nxt == "posto":
            return False
    return True


def _parse_phrase(tokens: list[str], start: int) -> tuple[Optional[float], int]:
    if start >= len(tokens):
        return None, 0
    w0 = _norm(tokens[start])
    if w0 in {"half", "mezzo"} and (start + 1 >= len(tokens) or _norm(tokens[start + 1]) not in _TIME_UNIT):
        return 0.5, 1
    if w0 in _ORDINAL_EN:
        nxt = _norm(tokens[start + 1]) if start + 1 < len(tokens) else ""
        if nxt in _ORDINAL_PLACE:
            return float(_ORDINAL_EN[w0]), 2
        return None, 0
    if w0 == "second" and start + 1 < len(tokens) and _norm(tokens[start + 1]) in _ORDINAL_PLACE:
        return 2.0, 2
    if w0 == "secondo" and start + 1 < len(tokens) and _norm(tokens[start + 1]) == "posto":
        return 2.0, 2

    max_end = min(len(tokens), start + 8)
    for end in range(max_end, start, -1):
        chunk = tokens[start:end]
        for sep in range(1, len(chunk)):
            if _norm(chunk[sep]) not in {"point", "virgola", "punto"}:
                continue
            left = [_norm(x) for x in chunk[:sep] if not _DIGIT.match(x)]
            right = [_norm(x) for x in chunk[sep + 1 :] if not _DIGIT.match(x)]
            whole = _combine_parts(left)
            frac = _combine_parts(right)
            if whole is not None and frac is not None:
                return whole + frac / (10 ** len(str(int(frac)))), end - start
        words = []
        for raw in chunk:
            if _DIGIT.match(raw):
                continue
            if "-" in raw:
                words.extend(_norm(x) for x in raw.split("-") if x)
            else:
                words.append(_norm(raw))
        val = _combine_parts(words)
        if val is not None and words:
            return val, end - start
    glued = _split_glued(tokens[start])
    if glued is not None:
        return glued, 1
    single = _word_value(tokens[start])
    if single is not None:
        return float(single), 1
    return None, 0


def spoken_numeric_values(text: str) -> list[float]:
    """Return numeric values asserted in ``text`` (digits and spoken phrases)."""
    cleaned = " ".join(str(text or "").split())
    if not cleaned:
        return []
    values: list[float] = []
    for token in _NUMBER.findall(cleaned):
        values.append(float(token))
    tokens = _tokens(cleaned)
    index = 0
    while index < len(tokens):
        if _DIGIT.match(tokens[index]):
            index += 1
            continue
        if _is_article(tokens, index):
            index += 1
            continue
        if index > 0 and _norm(tokens[index]) == "me" and _norm(tokens[index - 1]) == "secondo":
            index += 1
            continue
        if _is_time_unit(tokens, index):
            index += 1
            continue
        parsed, step = _parse_phrase(tokens, index)
        if parsed is not None and step > 0:
            values.append(parsed)
            index += step
            continue
        index += 1
    return values


def spoken_values_grounded(text: str, allowed: Any) -> bool:
    for value in spoken_numeric_values(text):
        if not _has_number(allowed, value):
            return False
    return True


__all__ = ["spoken_numeric_values", "spoken_values_grounded"]