"""Parse spoken English/Italian number phrases into numeric values."""
from __future__ import annotations

import re
import unicodedata
from typing import Any, Mapping, Optional, Sequence

from telemetry.engineer_v2.llm import _NUMBER, _has_measured_number, _has_number

_DIGIT = re.compile(r"\d+(?:\.\d+)?")
_TOKEN = re.compile(r"\d+(?:\.\d+)?|[a-zA-Zàèéìòù]+|,")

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

_ARTICLE = frozenset({"un", "una", "a", "an", "one"})
_FILLER_AFTER_ONE = frozenset({"moment", "momento", "attimo"})
_DETERMINER = frozenset({"the", "il", "lo", "la", "i", "gli", "le"})
_TIME_UNIT = frozenset({"second", "seconds", "sec", "secs", "secondo", "secondi"})
_SPAN_TRAILING_UNIT = (
    frozenset({"seconds", "secs", "secondi", "sec"})
    | frozenset(
        {
            "lap",
            "laps",
            "giro",
            "giri",
            "meter",
            "meters",
            "metre",
            "metres",
            "metro",
            "metri",
        }
    )
)
_DURATION_NOUN = frozenset(
    {
        "gap",
        "delta",
        "margin",
        "lead",
        "deficit",
        "penalty",
        "distacco",
        "margine",
        "vantaggio",
        "ritardo",
    }
)
_ORDINAL_CONTEXT = frozenset(
    {
        "place",
        "posto",
        "position",
        "platz",
        "car",
        "cars",
        "macchina",
        "pilota",
        "piloti",
        "driver",
        "drivers",
        "row",
        "fila",
    }
)
_JOINER = frozenset({"and", "e"})
_DECIMAL_MARKER = frozenset({"point", "virgola", "punto"})
_IT_ELIDE_TENS = {
    "vent": 20,
    "trent": 30,
    "quarant": 40,
    "cinquant": 50,
    "sessant": 60,
    "settant": 70,
    "ottant": 80,
    "novant": 90,
}

_ALL_STEMS = tuple(
    sorted(
        set(_ONES_EN)
        | set(_TENS_EN)
        | set(_ORDINAL_EN)
        | set(_SCALE_EN)
        | set(_ONES_IT)
        | set(_TENS_IT)
        | set(_SCALE_IT)
        | set(_IT_ELIDE_TENS)
        | {"half", "mezzo", "point", "virgola", "punto"},
        key=len,
        reverse=True,
    )
)

_NUM_WORDS = (
    set(_ONES_EN)
    | set(_TENS_EN)
    | set(_ORDINAL_EN)
    | set(_SCALE_EN)
    | set(_ONES_IT)
    | set(_TENS_IT)
    | set(_SCALE_IT)
    | {"half", "mezzo", "hundred", "cento", "mille", "mila"}
)

_IT_ELIDE_RE = re.compile(
    r"^(vent|trent|quarant|cinquant|sessant|settant|ottant|novant)"
    r"(uno|un|due|tre|tré|quattro|cinque|sei|sette|otto|nove)$"
)


def _strip_accents(word: str) -> str:
    folded = unicodedata.normalize("NFD", word.lower())
    return "".join(ch for ch in folded if unicodedata.category(ch) != "Mn")


def _norm(word: str) -> str:
    return _strip_accents(word)


def _is_time_unit_word(word: str) -> bool:
    return _norm(word) in _TIME_UNIT


def _word_value(word: str) -> Optional[int]:
    w = _norm(word)
    if w in _ONES_EN or w in _TENS_EN or w in _SCALE_EN:
        return _ONES_EN.get(w) or _TENS_EN.get(w) or _SCALE_EN.get(w)
    if w in _ONES_IT or w in _TENS_IT or w in _SCALE_IT:
        return _ONES_IT.get(w) or _TENS_IT.get(w) or _SCALE_IT.get(w)
    return None


def _italian_elided(word: str) -> Optional[float]:
    w = _norm(word)
    match = _IT_ELIDE_RE.match(w)
    if not match:
        return None
    tens = _IT_ELIDE_TENS[match.group(1)]
    suffix = match.group(2)
    suffix_val = _ONES_IT.get(suffix)
    if suffix == "un":
        suffix_val = 1
    if suffix_val is None:
        return None
    return float(tens + suffix_val)


def _combine_parts(parts: Sequence[str], *, allow_joiners: bool = True) -> Optional[float]:
    if not parts:
        return None
    filtered: list[str] = []
    for raw in parts:
        w = _norm(raw)
        if allow_joiners and w in _JOINER:
            continue
        if w == "a" and not filtered:
            filtered.append("one")
            continue
        filtered.append(raw)
    if not filtered:
        return None
    if any(_norm(p) in {"half", "mezzo"} for p in filtered) and len(filtered) == 1:
        return 0.5
    total = 0
    current = 0
    saw_scale = False
    for raw in filtered:
        w = _norm(raw)
        if w in _JOINER:
            continue
        if w in _ONES_EN or w in _ONES_IT:
            val = _ONES_EN.get(w, _ONES_IT.get(w))
            if saw_scale and val < 10:
                current += val
            else:
                current += val
            continue
        if w in _TENS_EN or w in _TENS_IT:
            current += _TENS_EN.get(w, _TENS_IT.get(w))
            continue
        if w in _SCALE_EN:
            saw_scale = True
            current = max(1, current) * _SCALE_EN[w]
            continue
        if w in _SCALE_IT:
            saw_scale = True
            if w in {"mille", "mila"} and current > 0:
                current *= 1000
            else:
                current = max(1, current) * _SCALE_IT[w]
            continue
        if w == "cento":
            saw_scale = True
            current = max(1, current) * 100
            continue
        return None
    return float(total + current)


def _split_glued(word: str) -> Optional[float]:
    w = _norm(word)
    if not w.isalpha():
        return None
    elided = _italian_elided(word)
    if elided is not None:
        return elided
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
    spaced = re.sub(r",", " , ", str(text or ""))
    return [m.group(0) for m in _TOKEN.finditer(spaced)]


def _looks_numeric_token(token: str) -> bool:
    if _DIGIT.match(token):
        return True
    if _single_digit_value(token) is not None:
        return True
    w = _norm(token)
    if w in _NUM_WORDS or w in _ORDINAL_EN:
        return True
    if _split_glued(token) is not None:
        return True
    if _italian_elided(token) is not None:
        return True
    if _IT_ELIDE_RE.match(w):
        return True
    if any(w.startswith(p) and len(w) > len(p) for p in _IT_ELIDE_TENS):
        return True
    return False


def _has_scale_in_parts(parts: Sequence[str]) -> bool:
    return any(_norm(p) in _SCALE_EN or _norm(p) in _SCALE_IT or _norm(p) == "cento" for p in parts)


def _single_digit_value(word: str) -> Optional[int]:
    w = _norm(word)
    if w in {"zero", "oh", "o"}:
        return 0
    if w in _ONES_EN:
        v = _ONES_EN[w]
        return v if v <= 9 else None
    if w in _ONES_IT:
        v = _ONES_IT[w]
        return v if v <= 9 else None
    return None


def _contains_decimal_marker(parts: Sequence[str]) -> bool:
    return any(_norm(str(p)) in _DECIMAL_MARKER for p in parts)


def _split_at_decimal_marker(parts: Sequence[str]) -> tuple[Optional[list[str]], Optional[list[str]]]:
    indices = [i for i, p in enumerate(parts) if _norm(str(p)) in _DECIMAL_MARKER]
    if len(indices) != 1:
        return None, None
    split = indices[0]
    left = list(parts[:split])
    right = list(parts[split + 1 :])
    if not right:
        return None, None
    return left, right


def _fraction_digit_by_digit_values(frac_parts: Sequence[str]) -> Optional[list[int]]:
    """One digit per token: literal digits (incl. multi-char) or single-digit words (oh/zero/one…)."""
    digits: list[int] = []
    for part in frac_parts:
        raw = str(part)
        if _DIGIT.match(raw):
            if len(raw) == 1:
                digits.append(int(raw))
            else:
                digits.extend(int(ch) for ch in raw if ch.isdigit())
            continue
        single = _single_digit_value(raw)
        if single is None:
            return None
        digits.append(single)
    return digits if digits else None


def _parse_fractional_tail(frac_parts: Sequence[str]) -> Optional[float]:
    """Fraction after point/virgola/punto: digit-by-digit or one sub-hundred phrase, never mixed."""
    if not frac_parts:
        return None
    digit_vals = _fraction_digit_by_digit_values(frac_parts)
    if digit_vals is not None:
        number = int("".join(str(d) for d in digit_vals))
        return number / (10 ** len(digit_vals))
    if any(_DIGIT.match(str(p)) for p in frac_parts):
        return None
    normed = [_norm(str(p)) for p in frac_parts]
    combined = _combine_parts(frac_parts)
    if combined is None or combined < 0 or combined >= 100:
        return None
    if len(normed) > 1:
        singles = sum(1 for w in normed if _single_digit_value(w) is not None)
        if singles >= 2:
            return None
        if _single_digit_value(normed[0]) is not None and any(
            _norm(w) in _TENS_EN or _norm(w) in _TENS_IT for w in normed[1:]
        ):
            return None
    return combined / (10 ** len(str(int(combined))))


def _glued_or_elided_numeric(word: str) -> Optional[float]:
    glued = _split_glued(word)
    if glued is not None:
        return glued
    elided = _italian_elided(word)
    if elided is not None:
        return elided
    single = _word_value(word)
    return float(single) if single is not None else None


def _merge_scale_with_tail(left: Sequence[str], right: Sequence[str]) -> Optional[float]:
    base = _combine_parts(left)
    if base is None:
        return None
    if len(right) == 1:
        tail = _glued_or_elided_numeric(right[0])
        if tail is not None and tail < 100:
            return base + tail
    return _parts_numeric_value(list(left) + list(right))


def _parse_decimal_number(parts: Sequence[str]) -> Optional[float]:
    left, right = _split_at_decimal_marker(parts)
    if left is None or right is None:
        return None
    if _contains_decimal_marker(left):
        return None
    if left and len(left) == 1 and _DIGIT.match(str(left[0])):
        whole: Optional[float] = float(left[0])
    else:
        whole = _combine_parts(left) if left else 0.0
    if whole is None:
        return None
    frac = _parse_fractional_tail(right)
    if frac is None:
        return None
    return whole + frac


def _decimal_parts_value(parts: Sequence[str]) -> Optional[float]:
    if not _contains_decimal_marker(parts):
        return None
    return _parse_decimal_number(parts)


def _parts_numeric_value(parts: Sequence[str]) -> Optional[float]:
    dec = _decimal_parts_value(parts)
    if dec is not None:
        return dec
    if len(parts) == 1:
        glued = _glued_or_elided_numeric(parts[0])
        if glued is not None:
            return glued
    if len(parts) == 2 and _norm(parts[0]) == "cento":
        merged = _merge_scale_with_tail(parts[:1], parts[1:])
        if merged is not None:
            return merged
    if len(parts) >= 2:
        for split in range(1, len(parts)):
            left = list(parts[:split])
            right = list(parts[split:])
            if _has_scale_in_parts(left) and len(right) == 1:
                merged = _merge_scale_with_tail(left, right)
                if merged is not None:
                    return merged
    return _combine_parts(parts)


def _subhundred_parts(parts: Sequence[str]) -> bool:
    val = _parts_numeric_value(parts)
    return val is not None and val < 100


def _strip_trailing_span_unit(words: Sequence[str]) -> tuple[list[str], Optional[str]]:
    trailing: Optional[str] = None
    body = list(words)
    if body and _norm(body[-1]) in _SPAN_TRAILING_UNIT:
        trailing = body[-1]
        body = body[:-1]
    elif body and _norm(body[-1]) in ("second", "secondo"):
        trailing = body[-1]
        body = body[:-1]
    return body, trailing


def _joiner_phrase_valid(words: Sequence[str]) -> bool:
    """Joiner phrases must be a single and/e with a unique reading."""
    words, _ = _strip_trailing_span_unit(words)
    join_positions = [i for i, w in enumerate(words) if _norm(w) in _JOINER]
    if not join_positions:
        return True
    if len(join_positions) > 1:
        return False
    split = join_positions[0]
    left = list(words[:split])
    right = list(words[split + 1 :])
    left_dec = _contains_decimal_marker(left)
    right_dec = _contains_decimal_marker(right)
    if left_dec and right_dec:
        return False
    tens_pair = (
        not _has_scale_in_parts(words)
        and _subhundred_parts(left)
        and _subhundred_parts(right)
    )
    if tens_pair and (left_dec or right_dec):
        return False
    if _has_scale_in_parts(left) and left_dec:
        return False
    if _has_scale_in_parts(left) and _subhundred_parts(right):
        return True
    if _subhundred_parts(left) and _subhundred_parts(right):
        return True
    return False


def _scale_joined_values(words: list[str]) -> list[float]:
    """Scale-anchored and/e joins only the next sub-hundred chunk."""
    if not words:
        return []
    words, _ = _strip_trailing_span_unit(words)
    if not words:
        return []
    if not _joiner_phrase_valid(words):
        return []
    join_positions = [i for i, w in enumerate(words) if _norm(w) in _JOINER]
    if not join_positions:
        single = _combine_parts(words)
        return [single] if single is not None else []
    if not _has_scale_in_parts(words) and len(join_positions) == 1:
        left = words[: join_positions[0]]
        right = words[join_positions[0] + 1 :]
        if _subhundred_parts(left) and _subhundred_parts(right):
            left_val = _parts_numeric_value(left)
            right_val = _parts_numeric_value(right)
            if left_val is not None and right_val is not None:
                return [left_val, right_val]
    if not _has_scale_in_parts(words):
        single = _combine_parts(words)
        return [single] if single is not None else []

    values: list[float] = []
    index = 0
    while index < len(words):
        if _norm(words[index]) in _JOINER:
            index += 1
            continue
        next_join = next((j for j in range(index + 1, len(words)) if _norm(words[j]) in _JOINER), len(words))
        left = words[index:next_join]
        if next_join >= len(words):
            val = _combine_parts(left)
            if val is not None:
                values.append(val)
            break
        next_join2 = next((j for j in range(next_join + 1, len(words)) if _norm(words[j]) in _JOINER), len(words))
        right = words[next_join + 1 : next_join2]
        if _has_scale_in_parts(left) and _subhundred_parts(right):
            merged = _merge_scale_with_tail(left, right)
            if merged is None:
                merged = _parts_numeric_value(left + right)
            if merged is not None:
                values.append(merged)
                index = next_join2
                if index < len(words) and _norm(words[index]) in _JOINER:
                    index += 1
                tail = [_norm(w) for w in words[index:]]
                if index < len(words) and not any(w in _JOINER for w in tail):
                    tail_val = _combine_parts(words[index:])
                    if tail_val is not None:
                        values.append(tail_val)
                break
        val = _combine_parts(words[index:])
        if val is not None:
            values.append(val)
        break
    return values


def _is_filler_one_phrase(tokens: list[str], index: int) -> bool:
    word = _norm(tokens[index])
    if word not in _ARTICLE and word != "uno" and word != "one":
        return False
    if index + 1 >= len(tokens):
        return False
    nxt = _norm(tokens[index + 1])
    if nxt in _FILLER_AFTER_ONE:
        return True
    return False


def _is_pit_or_opinion_after_article(tokens: list[str], index: int) -> bool:
    word = _norm(tokens[index])
    if word not in _ARTICLE and word != "uno":
        return False
    if index + 1 >= len(tokens):
        if word in {"one", "uno", "un"}:
            return False
        return word in _ARTICLE
    nxt = _norm(tokens[index + 1])
    if _is_time_unit_word(tokens[index + 1]):
        return False
    if nxt in {"pit", "box", "stop"}:
        return True
    if word == "uno" and nxt not in _ONES_IT and nxt not in _TENS_IT and nxt not in _SCALE_IT:
        return True
    return word in {"un", "una", "a", "an"}


def _is_ordinal_second_context(tokens: list[str], index: int) -> bool:
    if index + 1 >= len(tokens):
        return False
    word = _norm(tokens[index])
    if word not in ("second", "secondo") and word not in _ORDINAL_EN:
        return False
    nxt = _norm(tokens[index + 1])
    if nxt in _DURATION_NOUN:
        return False
    if nxt in _ORDINAL_CONTEXT:
        return True
    if nxt in _DETERMINER and index + 2 < len(tokens):
        return _norm(tokens[index + 2]) in _ORDINAL_CONTEXT
    return False


def _is_time_unit(tokens: list[str], index: int) -> bool:
    word = _norm(tokens[index])
    if word not in _TIME_UNIT:
        return False
    if word in {"second", "secondo"}:
        if index + 1 >= len(tokens):
            return index > 0
        if _norm(tokens[index + 1]) in _DURATION_NOUN:
            return True
        if _is_ordinal_second_context(tokens, index):
            return False
    if index > 0 and _DIGIT.match(tokens[index - 1]):
        return True
    prev = _norm(tokens[index - 1])
    if index > 0 and (
        prev in _ONES_EN
        or prev in _TENS_EN
        or prev in _ONES_IT
        or prev in _TENS_IT
        or prev in _ARTICLE
        or prev == "uno"
    ):
        return True
    if index > 0 and _split_glued(tokens[index - 1]) is not None:
        return True
    if word in {"second", "seconds"}:
        if index > 0 and _norm(tokens[index - 1]) == "half":
            return True
    if word == "secondo" and index + 1 < len(tokens):
        nxt = _norm(tokens[index + 1])
        if nxt in {"me", "te"}:
            return True
    return True


def _ordinal_value(tokens: list[str], start: int) -> tuple[Optional[float], int]:
    index = start
    if index < len(tokens) and _norm(tokens[index]) in _DETERMINER:
        index += 1
    if index >= len(tokens):
        return None, 0
    w0 = _norm(tokens[index])
    if w0 in _ORDINAL_EN:
        nxt = _norm(tokens[index + 1]) if index + 1 < len(tokens) else ""
        if nxt in _ORDINAL_CONTEXT:
            return float(_ORDINAL_EN[w0]), (index - start) + 2
        return None, 0
    if w0 == "second" and index + 1 < len(tokens) and _norm(tokens[index + 1]) in _ORDINAL_CONTEXT:
        return 2.0, (index - start) + 2
    if w0 == "secondo" and index + 1 < len(tokens) and _norm(tokens[index + 1]) in _ORDINAL_CONTEXT:
        return 2.0, (index - start) + 2
    return None, 0


def _parse_article_time(tokens: list[str], start: int) -> tuple[Optional[float], int]:
    if start >= len(tokens):
        return None, 0
    w0 = _norm(tokens[start])
    if w0 not in _ARTICLE and w0 != "uno":
        return None, 0
    if start + 1 >= len(tokens) or not _is_time_unit_word(tokens[start + 1]):
        return None, 0
    end = start + 2
    value = 1.0
    if end < len(tokens) and _norm(tokens[end]) in _JOINER:
        if end + 1 < len(tokens) and _norm(tokens[end + 1]) in {"half", "mezzo"}:
            value = 1.5
            end += 3
            if end < len(tokens) and _is_time_unit_word(tokens[end]):
                end += 1
        elif end + 2 < len(tokens) and _norm(tokens[end + 1]) in {"a", "un"} and _norm(tokens[end + 2]) == "half":
            value = 1.5
            end += 3
            if end < len(tokens) and _is_time_unit_word(tokens[end]):
                end += 1
    return value, end - start


def _parse_one_and_a_half(tokens: list[str], start: int) -> tuple[Optional[float], int]:
    if start + 3 >= len(tokens):
        return None, 0
    if _norm(tokens[start]) != "one":
        return None, 0
    if _norm(tokens[start + 1]) not in _JOINER:
        return None, 0
    if _norm(tokens[start + 2]) not in {"a", "an"}:
        return None, 0
    if _norm(tokens[start + 3]) != "half":
        return None, 0
    end = start + 4
    if end < len(tokens) and _is_time_unit_word(tokens[end]):
        end += 1
    return 1.5, end - start


def _parse_digit_decimal_tokens(tokens: list[str], start: int, end: int) -> tuple[Optional[list[float]], int]:
    if start >= end or not _DIGIT.match(tokens[start]):
        return None, 0
    if start + 1 >= end or _norm(tokens[start + 1]) not in _DECIMAL_MARKER:
        return None, 0
    whole = float(tokens[start])
    body_end = min(end, _contiguous_numeric_span_end(tokens, start))
    frac_words: list[str] = []
    index = start + 2
    while index < body_end:
        if tokens[index] == ",":
            break
        if _norm(tokens[index]) in _JOINER:
            break
        if not _looks_numeric_token(tokens[index]):
            break
        frac_words.append(tokens[index])
        index += 1
    if not frac_words:
        return None, 0
    frac = _parse_fractional_tail(frac_words)
    if frac is None:
        return None, 0
    if index < body_end and _looks_numeric_token(tokens[index]) and tokens[index] != ",":
        return None, 0
    return [whole + frac], index - start


def _parse_marker_decimal_tokens(tokens: list[str], start: int, end: int) -> tuple[Optional[list[float]], int]:
    if start >= end or _norm(tokens[start]) not in _DECIMAL_MARKER:
        return None, 0
    body_end = min(end, _contiguous_numeric_span_end(tokens, start))
    frac_words: list[str] = []
    index = start + 1
    while index < body_end:
        if tokens[index] == ",":
            break
        if _norm(tokens[index]) in _JOINER:
            break
        if not _looks_numeric_token(tokens[index]):
            break
        frac_words.append(tokens[index])
        index += 1
    if not frac_words:
        return None, 0
    frac = _parse_fractional_tail(frac_words)
    if frac is None:
        return None, 0
    if index < body_end and _looks_numeric_token(tokens[index]) and tokens[index] != ",":
        return None, 0
    return [frac], index - start


def _span_end(start: int, step: int, token_count: int) -> int:
    return min(start + max(step, 0), token_count)


def _empty_consume_is_benign(tokens: list[str], start: int) -> bool:
    if start >= len(tokens):
        return False
    if tokens[start] == ",":
        return True
    if _is_filler_one_phrase(tokens, start):
        return True
    if _is_pit_or_opinion_after_article(tokens, start):
        return True
    if _is_time_unit(tokens, start):
        return True
    if start > 0 and _norm(tokens[start]) == "me" and _norm(tokens[start - 1]) == "secondo":
        return True
    return False


def _parse_cardinal_tenths(tokens: list[str], start: int) -> tuple[Optional[float], int]:
    if start + 1 >= len(tokens):
        return None, 0
    unit = _norm(tokens[start + 1])
    if unit not in ("tenth", "tenths"):
        return None, 0
    if _DIGIT.match(tokens[start]):
        try:
            value = int(tokens[start]) / 10.0
        except ValueError:
            return None, 0
        end = start + 2
        if end < len(tokens) and _norm(tokens[end]) in _TIME_UNIT:
            end += 1
        return value, end - start
    head = _norm(tokens[start])
    if head in _ONES_EN:
        value = _ONES_EN[head] / 10.0
        end = start + 2
        if end < len(tokens) and _norm(tokens[end]) in _TIME_UNIT:
            end += 1
        return value, end - start
    return None, 0


def _collect_spoken_phrases(allowed: Any) -> list[str]:
    phrases: list[str] = []

    def walk(obj: Any) -> None:
        if isinstance(obj, Mapping):
            for key, value in obj.items():
                if key == "spoken_phrases" and isinstance(value, list):
                    for phrase in value:
                        if isinstance(phrase, str) and phrase.strip():
                            phrases.append(phrase.strip())
                elif str(key).startswith("spoken_") and isinstance(value, str) and value.strip():
                    phrases.append(value.strip())
                walk(value)
        elif isinstance(obj, (list, tuple)):
            for item in obj:
                walk(item)

    walk(allowed)
    out: list[str] = []
    seen: set[str] = set()
    for phrase in phrases:
        key = phrase.lower()
        if key not in seen:
            seen.add(key)
            out.append(phrase)
    return sorted(out, key=len, reverse=True)


def _strip_spoken_phrases(text: str, phrases: Sequence[str]) -> str:
    work = str(text or "")
    for phrase in phrases:
        if not phrase:
            continue
        escaped = re.escape(phrase)
        if re.fullmatch(r"[\d.:]+", phrase.strip()):
            pattern = re.compile(rf"(?<![\d.]){escaped}(?![\d.])", re.I)
        else:
            pattern = re.compile(escaped, re.I)
        work = pattern.sub(" ", work)
    return " ".join(work.split())


def _consume_numeric_span(tokens: list[str], start: int) -> tuple[list[float], int]:
    """Left-to-right: parse one numeric phrase and return values plus exclusive end index."""
    token_count = len(tokens)
    if start >= token_count:
        return [], start
    if tokens[start] == ",":
        return [], start + 1
    tenths, t_step = _parse_cardinal_tenths(tokens, start)
    if tenths is not None and t_step > 0:
        return [tenths], _span_end(start, t_step, token_count)
    if _DIGIT.match(tokens[start]):
        span_end = _contiguous_numeric_span_end(tokens, start)
        dec, step = _parse_digit_decimal_tokens(tokens, start, span_end)
        if dec is not None:
            return dec, _span_end(start, step, token_count)
        if start + 1 < token_count and _norm(tokens[start + 1]) in _DECIMAL_MARKER:
            return [], span_end if span_end > start else start + 1
        return [float(tokens[start])], start + 1
    if _norm(tokens[start]) in _DECIMAL_MARKER:
        span_end = _contiguous_numeric_span_end(tokens, start)
        dec, step = _parse_marker_decimal_tokens(tokens, start, span_end)
        if dec is not None:
            return dec, _span_end(start, step, token_count)
        return [], span_end if span_end > start else start + 1
    one_half, oh_step = _parse_one_and_a_half(tokens, start)
    if one_half is not None and oh_step > 0:
        return [one_half], _span_end(start, oh_step, token_count)
    sec_half, sh_step = _parse_sec_and_a_half(tokens, start)
    if sec_half is not None and sh_step > 0:
        return [sec_half], _span_end(start, sh_step, token_count)
    if _is_filler_one_phrase(tokens, start):
        return [], _span_end(start, 2, token_count)
    if start > 0 and _norm(tokens[start]) == "me" and _norm(tokens[start - 1]) == "secondo":
        step = 2 if start + 1 < token_count else 1
        return [], _span_end(start, step, token_count)
    if _is_pit_or_opinion_after_article(tokens, start):
        return [], start + 1
    if _is_time_unit(tokens, start):
        return [], start + 1
    fail_closed, span_end = _joiner_span_fail_closed(tokens, start)
    if fail_closed:
        return [], min(span_end, token_count)
    parsed_list, step = _parse_phrase_list(tokens, start)
    if parsed_list and step > 0:
        return parsed_list, _span_end(start, step, token_count)
    if _norm(tokens[start]) in _DETERMINER or _norm(tokens[start]) in _ARTICLE:
        article_time, at_step = _parse_article_time(tokens, start)
        if article_time is not None and at_step > 0:
            return [article_time], _span_end(start, at_step, token_count)
        ordinal, ord_step = _ordinal_value(tokens, start)
        if ordinal is not None and ord_step > 0:
            return [ordinal], _span_end(start, ord_step, token_count)
        return [], start
    return [], start


def _two_whole_numbers_joined(parts: Sequence[str]) -> bool:
    """True when ``and``/``e`` joins two independent whole numbers before a decimal marker."""
    words = [_norm(str(p)) for p in parts]
    if sum(1 for w in words if w in _JOINER) != 1:
        return False
    split = next(i for i, w in enumerate(words) if w in _JOINER)
    left = words[:split]
    right = words[split + 1 :]
    if not left or not right:
        return False
    left_val = _combine_parts(left)
    right_val = _combine_parts(right)
    if left_val is None or right_val is None:
        return False
    if _has_scale_in_parts(left) or _has_scale_in_parts(right):
        return False
    return left_val >= 10 and right_val >= 10


def _decimal_token_parts(tokens: Sequence[str]) -> list[str]:
    """Words plus digit literals when the chunk contains a decimal marker."""
    has_marker = any(_norm(str(t)) in _DECIMAL_MARKER for t in tokens)
    parts: list[str] = []
    for raw in tokens:
        if _norm(str(raw)) in _DETERMINER:
            continue
        if _DIGIT.match(str(raw)):
            if has_marker:
                parts.append(str(raw))
            continue
        parts.append(str(raw))
    return parts


def _decimal_words_fail_closed(words: Sequence[str]) -> bool:
    if not _contains_decimal_marker(words):
        return False
    if _parse_decimal_number(list(words)) is not None:
        return False
    return True


def _numeric_body_span_end(tokens: list[str], start: int, span_cap: int) -> int:
    end = span_cap
    while end > start:
        w = _norm(tokens[end - 1])
        if w in _SPAN_TRAILING_UNIT or w in ("second", "secondo") or w in _DURATION_NOUN:
            end -= 1
            continue
        break
    return end


def _parse_sec_and_a_half(tokens: list[str], start: int) -> tuple[Optional[float], int]:
    if start + 4 >= len(tokens):
        return None, 0
    w0 = _norm(tokens[start])
    if w0 not in _ARTICLE and w0 != "uno":
        return None, 0
    if _norm(tokens[start + 1]) != "sec":
        return None, 0
    if _norm(tokens[start + 2]) not in _JOINER:
        return None, 0
    if _norm(tokens[start + 3]) not in {"a", "an", "un"}:
        return None, 0
    if _norm(tokens[start + 4]) != "half":
        return None, 0
    return 1.5, 5


def _parse_phrase_list(tokens: list[str], start: int) -> tuple[list[float], int]:
    if start >= len(tokens):
        return [], 0

    ordinal_val, ordinal_step = _ordinal_value(tokens, start)
    if ordinal_val is not None:
        return [ordinal_val], ordinal_step

    article_time, at_step = _parse_article_time(tokens, start)
    if article_time is not None:
        return [article_time], at_step

    sec_half, sh_step = _parse_sec_and_a_half(tokens, start)
    if sec_half is not None:
        return [sec_half], sh_step

    one_half, oh_step = _parse_one_and_a_half(tokens, start)
    if one_half is not None:
        return [one_half], oh_step

    w0 = _norm(tokens[start])
    if w0 in {"half", "mezzo"} and (start + 1 >= len(tokens) or not _is_time_unit_word(tokens[start + 1])):
        return [0.5], 1

    max_end = min(len(tokens), start + 10)
    span_cap = _contiguous_numeric_span_end(tokens, start)
    if span_cap > start:
        max_end = min(max_end, span_cap)
    body_cap = _numeric_body_span_end(tokens, start, span_cap)
    digit_dec, digit_step = _parse_digit_decimal_tokens(tokens, start, body_cap)
    if digit_dec is not None:
        return digit_dec, digit_step
    if span_cap > start:
        span_words: list[str] = []
        for raw in tokens[start:span_cap]:
            if _DIGIT.match(raw):
                span_words.append(raw)
            elif _norm(raw) not in _DETERMINER:
                span_words.append(raw)
        words_full: list[str] = []
        for raw in tokens[start:span_cap]:
            if _DIGIT.match(raw):
                continue
            if _norm(raw) in _DETERMINER:
                continue
            if "-" in raw:
                words_full.extend(_norm(x) for x in raw.split("-") if x)
            else:
                words_full.append(_norm(raw))
        words_full, _ = _strip_trailing_span_unit(words_full)
        span_words = _decimal_token_parts(tokens[start:body_cap])
        if _contains_decimal_marker(span_words):
            span_dec = _parse_decimal_number(span_words)
            if span_dec is not None:
                return [span_dec], span_cap - start
            if _decimal_words_fail_closed(span_words):
                return [], span_cap - start
        if any(_norm(w) in _JOINER for w in words_full):
            joined_full = _scale_joined_values(words_full)
            if joined_full:
                return joined_full, span_cap - start
        if len(words_full) >= 2 and _has_scale_in_parts(words_full):
            merged_cento = _parts_numeric_value(words_full)
            if merged_cento is not None and merged_cento >= 100 and not any(
                _norm(w) in _JOINER for w in words_full
            ):
                return [merged_cento], span_cap - start
    for end in range(max_end, start, -1):
        chunk = tokens[start:end]
        chunk_words = _decimal_token_parts(chunk)
        if _decimal_words_fail_closed(chunk_words):
            continue
        dec_val = _parse_decimal_number(chunk_words)
        if dec_val is not None and end == body_cap:
            return [dec_val], end - start
        if dec_val is not None and end < body_cap:
            continue
        if dec_val is not None:
            return [dec_val], end - start

        if _norm(chunk[-1]) in _JOINER:
            continue

        trailing_non_number = _norm(chunk[-1]) not in _NUM_WORDS and _norm(chunk[-1]) not in _JOINER
        if trailing_non_number and len(chunk) > 1 and not _is_time_unit_word(chunk[-1]):
            continue

        words: list[str] = []
        for raw in chunk:
            if _DIGIT.match(raw):
                continue
            if _norm(raw) in _DETERMINER:
                continue
            if "-" in raw:
                words.extend(_norm(x) for x in raw.split("-") if x)
            else:
                words.append(_norm(raw))

        joined = _scale_joined_values(words)
        if joined:
            return joined, end - start

        has_joiner = any(_norm(w) in _JOINER for w in words)
        if has_joiner and not _joiner_phrase_valid(words):
            continue

        val = _combine_parts(words)
        if val is not None and words:
            return [val], end - start

    glued = _split_glued(tokens[start])
    if glued is not None:
        return [glued], 1
    elided = _italian_elided(tokens[start])
    if elided is not None:
        return [elided], 1
    single = _word_value(tokens[start])
    if single is not None:
        return [float(single)], 1
    return [], 0


def _parse_phrase(tokens: list[str], start: int) -> tuple[Optional[float], int]:
    values, step = _parse_phrase_list(tokens, start)
    if values:
        return values[0], step
    return None, 0


def _token_ends_span_before_ordinal(tokens: list[str], index: int) -> bool:
    return _is_ordinal_second_context(tokens, index)


def _span_trailing_duration_unit(tokens: list[str], index: int) -> bool:
    raw = tokens[index]
    w = _norm(raw)
    if w in _SPAN_TRAILING_UNIT:
        return True
    if w in ("second", "secondo"):
        if index + 1 >= len(tokens):
            return True
        if _norm(tokens[index + 1]) in _DURATION_NOUN:
            return True
        return not _is_ordinal_second_context(tokens, index)
    if w in _TIME_UNIT:
        return True
    return False


def _contiguous_numeric_span_end(tokens: list[str], start: int) -> int:
    end = start
    saw_number = False
    while end < len(tokens) and end < start + 12:
        raw = tokens[end]
        if raw == ",":
            if saw_number:
                break
            end += 1
            continue
        if _DIGIT.match(raw):
            saw_number = True
            end += 1
            continue
        w = _norm(raw)
        if w in _DETERMINER:
            if saw_number:
                break
            end += 1
            continue
        if w in _JOINER and saw_number:
            end += 1
            continue
        if w in _DECIMAL_MARKER:
            saw_number = True
            end += 1
            continue
        if _looks_numeric_token(raw):
            if saw_number and _token_ends_span_before_ordinal(tokens, end):
                break
            saw_number = True
            end += 1
            continue
        if saw_number and _span_trailing_duration_unit(tokens, end):
            end += 1
            break
        break
    return end if saw_number else start


def _span_word_list(tokens: list[str], start: int, end: int) -> list[str]:
    words: list[str] = []
    for raw in tokens[start:end]:
        if _DIGIT.match(raw):
            continue
        w = _norm(raw)
        if w in _DETERMINER:
            continue
        words.append(w)
    return words


def _joiner_span_fail_closed(tokens: list[str], start: int) -> tuple[bool, int]:
    """True when a contiguous numeric span must not yield parsed values."""
    if _parse_one_and_a_half(tokens, start)[0] is not None:
        return False, start
    if _parse_sec_and_a_half(tokens, start)[0] is not None:
        return False, start
    if _parse_article_time(tokens, start)[0] is not None:
        return False, start
    end = _contiguous_numeric_span_end(tokens, start)
    if end <= start:
        return False, start
    body_end = _numeric_body_span_end(tokens, start, end)
    dec_parts = _decimal_token_parts(tokens[start:body_end])
    if _contains_decimal_marker(dec_parts) and _parse_decimal_number(dec_parts) is not None:
        marker = next(i for i, p in enumerate(dec_parts) if _norm(str(p)) in _DECIMAL_MARKER)
        if not _two_whole_numbers_joined(dec_parts[:marker]):
            return False, end
    words = _span_word_list(tokens, start, end)
    if any(w in _DECIMAL_MARKER for w in words):
        marker_i = next(i for i, w in enumerate(words) if w in _DECIMAL_MARKER)
        if _two_whole_numbers_joined(words[:marker_i]):
            return True, end
    join_count = sum(1 for w in words if w in _JOINER)
    if join_count > 1:
        return True, end
    if join_count == 1 and not _joiner_phrase_valid(words):
        return True, end
    span_words = _decimal_token_parts(tokens[start:end])
    stripped, _ = _strip_trailing_span_unit([_norm(w) for w in span_words])
    span_words = stripped
    if _decimal_words_fail_closed(span_words):
        return True, end
    return False, end


def _phrase_looks_numeric(tokens: list[str], start: int) -> bool:
    if start >= len(tokens):
        return False
    if _DIGIT.match(tokens[start]):
        return False
    if _parse_article_time(tokens, start)[0] is not None:
        return False
    if _parse_one_and_a_half(tokens, start)[0] is not None:
        return False
    if _parse_sec_and_a_half(tokens, start)[0] is not None:
        return False
    if _ordinal_value(tokens, start)[0] is not None:
        return False
    end = _contiguous_numeric_span_end(tokens, start)
    if end <= start and not _looks_numeric_token(tokens[start]):
        return False
    parsed, step = _parse_phrase(tokens, start)
    if parsed is not None and step > 0:
        return False
    span_end = end if end > start else start + 1
    if any(_IT_ELIDE_RE.match(_norm(t)) or _italian_elided(t) is not None for t in tokens[start:span_end] if not _DIGIT.match(t)):
        return True
    return _looks_numeric_token(tokens[start])


def spoken_numeric_values(text: str) -> list[float]:
    """Return numeric values asserted in ``text`` (digits and spoken phrases)."""
    cleaned = " ".join(str(text or "").split())
    if not cleaned:
        return []
    tokens = _tokens(cleaned)
    consumed = [False] * len(tokens)
    values: list[float] = []
    index = 0
    while index < len(tokens):
        if consumed[index]:
            index += 1
            continue
        parsed, end = _consume_numeric_span(tokens, index)
        if end > index:
            for pos in range(index, end):
                consumed[pos] = True
            if parsed:
                values.extend(parsed)
            index = end
            continue
        index += 1
    return values


def spoken_numeric_unparsed(text: str) -> bool:
    cleaned = " ".join(str(text or "").split())
    if not cleaned:
        return False
    tokens = _tokens(cleaned)
    consumed = [False] * len(tokens)
    index = 0
    while index < len(tokens):
        if consumed[index]:
            index += 1
            continue
        parsed, end = _consume_numeric_span(tokens, index)
        if end > index:
            for pos in range(index, end):
                consumed[pos] = True
            if not parsed and not _empty_consume_is_benign(tokens, index):
                return True
            index = end
            continue
        if _phrase_looks_numeric(tokens, index):
            return True
        index += 1
    for pos, tok in enumerate(tokens):
        if consumed[pos]:
            continue
        if _phrase_looks_numeric(tokens, pos):
            return True
    return False


def _pit_lap_indices(allowed: Any) -> set[int]:
    found: set[int] = set()

    def walk(obj: Any) -> None:
        if isinstance(obj, Mapping):
            for key, value in obj.items():
                if str(key).lower() == "pit_laps" and isinstance(value, list):
                    for item in value:
                        try:
                            found.add(int(item))
                        except (TypeError, ValueError):
                            continue
                walk(value)
        elif isinstance(obj, (list, tuple)):
            for item in obj:
                walk(item)

    walk(allowed)
    return found


def _duration_grounds_on_pit_lap(text: str, allowed: Any, value: float) -> bool:
    if value != int(value):
        return False
    lap = int(value)
    if lap not in _pit_lap_indices(allowed):
        return False
    return bool(
        re.search(rf"\b(?:about|around)\s+{lap}\s+seconds?\b", text, re.I)
        or re.search(rf"\b{lap}\s+seconds?\s+slower\b", text, re.I)
        or re.search(rf"\b{lap}\s+seconds?\s+faster\b", text, re.I)
        or re.search(rf"\b(?:gap|the gap)\b[^.]*\b{lap}\s+seconds?\b", text, re.I)
        or re.search(rf"\b{lap}\s+seconds?\b", text, re.I)
    )


def _duration_grounds_on_lap_clock(text: str, allowed: Any, value: float) -> bool:
    if value != 1.0:
        return False
    if not re.search(r"\b(?:one|1)\s+seconds?\b", text, re.I):
        return False
    if not _has_number(allowed, 1.0):
        return False
    stripped = _drop_lap_time_fields(allowed)
    if _has_number(stripped, 1.0):
        return False
    return True


def _drop_lap_time_fields(obj: Any) -> Any:
    if isinstance(obj, Mapping):
        out: dict[Any, Any] = {}
        for key, value in obj.items():
            key_s = str(key).lower()
            if "lap_time" in key_s:
                continue
            out[key] = _drop_lap_time_fields(value)
        return out
    if isinstance(obj, (list, tuple)):
        return type(obj)(_drop_lap_time_fields(v) for v in obj)
    return obj


def _strip_lap_clock_literals(text: str, allowed: Any) -> str:
    literals: list[str] = []

    def walk(obj: Any) -> None:
        if isinstance(obj, Mapping):
            for key, value in obj.items():
                key_s = str(key).lower()
                if key_s in {"lap_clock", "lap_time_colon"} and isinstance(value, str):
                    literals.append(value.strip())
                walk(value)
        elif isinstance(obj, (list, tuple)):
            for item in obj:
                walk(item)

    walk(allowed)
    residual = str(text or "")
    for literal in sorted(set(literals), key=len, reverse=True):
        if literal:
            residual = re.sub(re.escape(literal), " ", residual, flags=re.I)
    return " ".join(residual.split())


def spoken_values_grounded(text: str, allowed: Any) -> bool:
    phrases = _collect_spoken_phrases(allowed)
    residual = _strip_lap_clock_literals(text, allowed)
    residual = _strip_spoken_phrases(residual, phrases) if phrases else residual
    if spoken_numeric_unparsed(residual):
        return False
    for value in spoken_numeric_values(residual):
        if _duration_grounds_on_pit_lap(residual, allowed, value):
            return False
        if _duration_grounds_on_lap_clock(residual, allowed, value):
            return False
        if not _measurement_grounds(allowed, value, text=residual):
            return False
    return True


def _delta_seconds_phrase(text: str, value: float) -> bool:
    """True when *value* names ``delta_s`` in a seconds comparison clause, not wear/gap/laps."""
    if value != int(value):
        return False
    whole = int(value)
    lower = " ".join(str(text or "").lower().split())
    if not re.search(rf"(?<![\d.]){whole}(?![\d.])", lower):
        return False
    if re.search(rf"\b{whole}\s*percent\b", lower) or re.search(r"\bpercent\b", lower):
        return False
    if re.search(rf"\b(?:about|around|roughly)?\s*{whole}\s+laps?\b", lower):
        return False
    if re.search(rf"\blaps?\s+{whole}\b", lower):
        return False
    if re.search(r"\blaps?\b", lower) and re.search(rf"\band\s+{whole}\b", lower):
        return False
    if re.search(r"\b(?:last\s+lap|lap\s+time|your\s+lap)\b", lower):
        return False
    if re.search(r"\bgap\b", lower):
        return False
    if re.search(r"\bposition\b", lower):
        return False
    if not re.search(r"\bseconds?\b", lower):
        return False
    return bool(
        re.search(
            r"\b(?:slower|faster|gain|lose|lost|cost|costs|delta|difference)\b",
            lower,
        )
    )


def _ms_seconds_equivalent(allowed: Any, value: float) -> bool:
    if value <= 0 or value > 180:
        return False
    for ms in (int(round(value * 1000)), int(round(-value * 1000))):
        if _has_measured_number(allowed, float(ms)):
            return True
        if _has_measured_number(allowed, ms / 1000.0):
            return True
    return False


def _measurement_grounds(allowed: Any, value: float, *, text: str) -> bool:
    """Numeric values in facts, or half-up whole-second rounding of ``delta_s`` in a delta clause."""
    from telemetry.engineer_v2.llm import _has_position

    if _has_measured_number(allowed, value):
        return True
    if not _delta_seconds_phrase(text, value):
        if value == int(value) and 1 <= int(value) <= 30 and _has_position(allowed, int(value)):
            return True
        if _has_number(allowed, value):
            return True
        return False
    if _ms_seconds_equivalent(allowed, value):
        return True
    if not isinstance(allowed, Mapping):
        return False
    try:
        delta = float(allowed["delta_s"])  # type: ignore[index]
    except (KeyError, TypeError, ValueError):
        return False
    from decimal import ROUND_HALF_UP, Decimal

    rounded = int(Decimal(str(delta)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    return int(value) == rounded


__all__ = ["spoken_numeric_values", "spoken_numeric_unparsed", "spoken_values_grounded"]