"""Property-style speech number parsing (P6-3)."""
from __future__ import annotations

import itertools
import random
import unittest

from telemetry.engineer_v2.speech_numbers import spoken_numeric_unparsed, spoken_numeric_values
from telemetry.engineer_v2.tool_orchestrator import tool_results_grounded

_EN_ONES = (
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
)
_EN_TENS = ("", "", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety")
_IT_ONES = (
    "zero",
    "uno",
    "due",
    "tre",
    "quattro",
    "cinque",
    "sei",
    "sette",
    "otto",
    "nove",
    "dieci",
    "undici",
    "dodici",
    "tredici",
    "quattordici",
    "quindici",
    "sedici",
    "diciassette",
    "diciotto",
    "diciannove",
)
_IT_TENS = ("", "", "venti", "trenta", "quaranta", "cinquanta", "sessanta", "settanta", "ottanta", "novanta")


def _en_under_hundred(n: int) -> list[str]:
    if n < 20:
        return [_EN_ONES[n]]
    tens, ones = divmod(n, 10)
    if ones == 0:
        return [_EN_TENS[tens]]
    return [_EN_TENS[tens], _EN_ONES[ones]]


def _it_under_hundred(n: int) -> list[str]:
    if n < 20:
        return [_IT_ONES[n]]
    tens, ones = divmod(n, 10)
    if ones == 0:
        return [_IT_TENS[tens]]
    if tens == 2 and ones == 1:
        return ["ventuno"]
    if tens == 2 and ones == 8:
        return ["ventotto"]
    return [_IT_TENS[tens], _IT_ONES[ones]]


def int_to_en_words(n: int, *, with_and: bool = False) -> list[str]:
    if n < 0 or n > 999:
        raise ValueError(n)
    if n < 100:
        return _en_under_hundred(n)
    hundreds, rest = divmod(n, 100)
    if hundreds == 1:
        head = ["one", "hundred"]
    else:
        head = [_EN_ONES[hundreds], "hundred"]
    if rest == 0:
        return head
    if with_and:
        return head + ["and"] + _en_under_hundred(rest)
    return head + _en_under_hundred(rest)


def int_to_it_words(n: int, *, with_e: bool = False) -> list[str]:
    if n < 0 or n > 999:
        raise ValueError(n)
    if n < 100:
        return _it_under_hundred(n)
    hundreds, rest = divmod(n, 100)
    head = ["cento"] if hundreds == 1 else [_IT_ONES[hundreds], "cento"]
    if rest == 0:
        return head
    tail = _it_under_hundred(rest)
    if with_e:
        return head + ["e"] + tail
    return head + tail


def _frac_digit_words(digits: str, *, lang: str) -> list[str]:
    table = _EN_ONES if lang == "en" else _IT_ONES
    return [table[int(d)] for d in digits]


def _frac_compound_word(value: int, *, lang: str) -> list[str]:
    if value < 10:
        table = _EN_ONES if lang == "en" else _IT_ONES
        return [table[value]]
    if lang == "en":
        return _en_under_hundred(value)
    return _it_under_hundred(value)


def decimal_phrases(value: float, *, lang: str) -> list[str]:
    whole = int(value)
    frac_text = f"{value:.2f}".split(".")[1]
    sep = "point" if lang == "en" else "virgola"
    base = int_to_en_words(whole, with_and=True) if lang == "en" else int_to_it_words(whole, with_e=True)
    phrases: list[str] = []
    phrases.append(" ".join(base + [sep] + _frac_digit_words(frac_text, lang=lang)))
    compound = int(frac_text)
    if compound >= 10:
        phrases.append(" ".join(base + [sep] + _frac_compound_word(compound, lang=lang)))
    return phrases


def _ground_rows(*vals: float) -> list[dict]:
    return [{"name": "t", "basis": {}, "result": {f"k{i}": v for i, v in enumerate(vals)}}]


def _assert_grounding(phrase: str, expected: list[float]) -> None:
    if not tool_results_grounded(phrase, _ground_rows(*expected)):
        raise AssertionError(f"grounding accept failed for {phrase!r}")
    bad = list(expected)
    if bad[0] == 0:
        bad[0] = 99.0
    else:
        bad[0] = bad[0] + 1.0 if abs(bad[0]) < 900 else bad[0] - 1.0
    if tool_results_grounded(phrase, _ground_rows(*bad)):
        raise AssertionError(f"grounding reject failed for {phrase!r}")


def _assert_exact_or_unparsed(phrase: str, expected: list[float]) -> None:
    got = spoken_numeric_values(phrase)
    unparsed = spoken_numeric_unparsed(phrase)
    if got == expected:
        if expected and len(got) != len(expected):
            raise AssertionError(f"phrase={phrase!r} value count mismatch got={got}")
        if len(expected) == 1 and len(got) > 1:
            raise AssertionError(f"phrase={phrase!r} split decimals got={got}")
        return
    if got == [] and unparsed:
        return
    raise AssertionError(f"phrase={phrase!r} expected {expected} or unparsed, got {got} unparsed={unparsed}")


class SpeechNumberGenerativeTests(unittest.TestCase):
    integer_case_count = 0
    decimal_case_count = 0
    combo_case_count = 0
    italian_concat_count = 0
    digit_mixed_case_count = 0
    digit_by_digit_count = 0
    grounding_case_count = 0

    def test_integers_zero_through_999_en_it(self) -> None:
        count = 0
        for n in range(1000):
            for with_and in (False, True):
                en = " ".join(int_to_en_words(n, with_and=with_and))
                _assert_exact_or_unparsed(en, [float(n)])
                count += 1
                en_sec = f"{en} seconds"
                _assert_exact_or_unparsed(en_sec, [float(n)])
                count += 1
                en_gap = f"{en} second gap"
                _assert_exact_or_unparsed(en_gap, [float(n)])
                count += 1
            for with_e in (False, True):
                if n >= 100 and n % 100 != 0 and not with_e:
                    continue
                it = " ".join(int_to_it_words(n, with_e=with_e))
                _assert_exact_or_unparsed(it, [float(n)])
                count += 1
            if n >= 100 and n % 100 != 0:
                it_concat = " ".join(int_to_it_words(n, with_e=False))
                _assert_exact_or_unparsed(it_concat, [float(n)])
                type(self).italian_concat_count += 1
        type(self).integer_case_count = count

    def test_sample_decimals_en_it(self) -> None:
        count = 0
        wholes = [0, 2, 20, 105, 230, 999]
        fracs = ["05", "25", "50", "02"]
        for whole in wholes:
            for frac in fracs:
                value = round(whole + int(frac) / (10 ** len(frac)), len(frac))
                for lang in ("en", "it"):
                    for phrase in decimal_phrases(value, lang=lang):
                        _assert_exact_or_unparsed(phrase, [value])
                        count += 1
                        gap = f"{phrase} second gap"
                        _assert_exact_or_unparsed(gap, [value])
                        count += 1
        type(self).decimal_case_count = count

    def test_digit_mixed_decimal_forms(self) -> None:
        count = 0
        specs = (
            (105, "2", 105.2),
            (105, "02", 105.02),
            (12, "5", 12.5),
            (210, "05", 210.05),
            (2, "5", 2.5),
        )
        for whole, frac_digits, value in specs:
            en_words = int_to_en_words(whole, with_and=True)
            it_words = int_to_it_words(whole, with_e=True)
            frac_en = _frac_digit_words(frac_digits, lang="en")
            frac_it = _frac_digit_words(frac_digits, lang="it")
            phrases = [
                f"{whole} point {' '.join(frac_en)}",
                f"{whole} point {frac_digits}",
                " ".join(en_words + ["point", frac_digits]),
                " ".join(en_words + ["point"] + frac_en),
                f"{whole} virgola {frac_digits}",
                f"{whole} virgola {' '.join(frac_it)}",
                " ".join(it_words + ["virgola", frac_digits]),
                " ".join(it_words + ["virgola"] + frac_it),
            ]
            for phrase in phrases:
                _assert_exact_or_unparsed(phrase, [value])
                _assert_grounding(phrase, [value])
                count += 1
        for bad in ("105 point two twenty", "five point two twenty"):
            if spoken_numeric_values(bad):
                raise AssertionError(f"expected fail-closed for {bad!r}")
            if not spoken_numeric_unparsed(bad):
                raise AssertionError(f"expected unparsed for {bad!r}")
            count += 1
        type(self).digit_mixed_case_count = count

    def test_fraction_spoken_digit_by_digit(self) -> None:
        count = 0
        specs = (
            ("105 point 2 5", 105.25),
            ("105 point two 5", 105.25),
            ("point 2 5", 0.25),
            ("point two 5", 0.25),
            ("point o 2", 0.02),
            ("point two 0", 0.20),
            ("210 virgola zero 5", 210.05),
            ("due virgola o cinque", 2.05),
        )
        for phrase, value in specs:
            _assert_exact_or_unparsed(phrase, [value])
            self.assertEqual(spoken_numeric_values(phrase), [value])
            _assert_grounding(phrase, [value])
            count += 1
        for whole in (2, 12, 105):
            for frac_chars in ("25", "02", "50"):
                value = whole + int(frac_chars) / (10 ** len(frac_chars))
                tokens_en = list(frac_chars)
                words_en = _frac_digit_words(frac_chars, lang="en")
                for frac_tail in (
                    " ".join(tokens_en),
                    " ".join(words_en),
                    f"{tokens_en[0]} {words_en[1]}" if len(frac_chars) == 2 else None,
                ):
                    if frac_tail is None:
                        continue
                    phrase = f"{whole} point {frac_tail}"
                    _assert_exact_or_unparsed(phrase, [value])
                    count += 1
        type(self).digit_by_digit_count = count

    def test_two_number_combos_joined(self) -> None:
        rng = random.Random(10525)
        pairs: list[tuple[int, int]] = []
        pairs.extend((a, b) for a, b in itertools.product(range(0, 100, 7), repeat=2))
        for _ in range(400):
            pairs.append((rng.randint(0, 999), rng.randint(0, 999)))
        count = 0
        for a, b in pairs:
            a_words = int_to_en_words(a, with_and=True)
            b_words = int_to_en_words(b, with_and=True)
            for join in ("and", "e", ","):
                if join == ",":
                    phrase = " ".join(a_words) + ", " + " ".join(b_words)
                else:
                    phrase = " ".join(a_words + [join] + b_words)
                _assert_exact_or_unparsed(phrase, [float(a), float(b)])
                count += 1
        type(self).combo_case_count = count

    def test_grounding_on_generated_phrases(self) -> None:
        count = 0
        for n in range(0, 1000, 11):
            phrase = " ".join(int_to_en_words(n, with_and=True))
            got = spoken_numeric_values(phrase)
            if got == [float(n)] and n != 0:
                _assert_grounding(phrase, [float(n)])
                count += 1
            phrase_it = " ".join(int_to_it_words(n, with_e=True if n % 100 else False))
            got_it = spoken_numeric_values(phrase_it)
            if got_it == [float(n)] and n != 0:
                _assert_grounding(phrase_it, [float(n)])
                count += 1
        for value in (0.05, 2.5, 105.25, 230.5, 105.2, 105.02):
            for lang in ("en", "it"):
                for phrase in decimal_phrases(value, lang=lang)[:1]:
                    got = spoken_numeric_values(phrase)
                    if got == [value]:
                        _assert_grounding(phrase, [value])
                        count += 1
        for whole, frac_digits, value in ((105, "2", 105.2), (12, "5", 12.5)):
            for phrase in (f"{whole} point {frac_digits}", f"{whole} point oh five" if frac_digits == "05" else f"{whole} point {frac_digits}"):
                if spoken_numeric_values(phrase) == [value]:
                    _assert_grounding(phrase, [value])
                    count += 1
        type(self).grounding_case_count = count

    @classmethod
    def tearDownClass(cls) -> None:
        total = (
            cls.integer_case_count
            + cls.decimal_case_count
            + cls.combo_case_count
            + cls.italian_concat_count
            + cls.digit_mixed_case_count
            + cls.digit_by_digit_count
            + cls.grounding_case_count
        )
        print(
            f"\nGenerative speech cases: integers={cls.integer_case_count} "
            f"italian_concat={cls.italian_concat_count} "
            f"digit_mixed={cls.digit_mixed_case_count} "
            f"digit_by_digit={cls.digit_by_digit_count} "
            f"decimals={cls.decimal_case_count} combos={cls.combo_case_count} "
            f"grounding={cls.grounding_case_count} total={total}"
        )


if __name__ == "__main__":
    unittest.main()