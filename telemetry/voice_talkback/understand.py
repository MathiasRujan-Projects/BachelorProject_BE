"""Read-only race questions. This does not call the strategy decision.

A lap number is taken from the words. Follow-ups reuse the previous pit
comparison only. An optional interpreter may name an intent. It does not
supply lap times, gaps, or a pit instruction.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Callable, Optional

from telemetry.voice_talkback.intents import classify

_LAP = re.compile(r"\blap\s+(\d{1,3})\b", re.I)
_LAP_WORD = re.compile(
    r"\blap\s+(one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|twenty|thirty|forty|fifty)(?:\s|$|\?)",
    re.I,
)
_BARE_LAP = re.compile(r"^(?:what about|how about|and|instead)?\s*lap\s+(\d{1,3})\??$", re.I)
_PIT = re.compile(r"\b(pit|pitting|box|boxing|stop|stopping)\b", re.I)
_AHEAD = re.compile(r"\b(ahead|in front|car ahead|davanti|quello davanti|macchina davanti)\b", re.I)
_BEHIND = re.compile(r"\b(behind|car behind|dietro|quello dietro|macchina dietro)\b", re.I)
_DISTACCO = re.compile(r"\b(gap|distacco|distanza)\b", re.I)
_COPY = re.compile(
    r"\b(do you copy|you hear me|can you hear me|radio check|copy that|mi senti)\b", re.I
)
_NUMBERS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10}
_WORD_LAPS = {
    **{k: v for k, v in _NUMBERS.items()},
    "eleven": 11,
    "twelve": 12,
    "thirteen": 13,
    "fourteen": 14,
    "fifteen": 15,
    "twenty": 20,
    "thirty": 30,
    "forty": 40,
    "fifty": 50,
}
_RIVAL_NAMES = re.compile(
    r"\b(verstappen|hamilton|leclerc|norris|sainz|russell|piastri|alonso|stroll|albon|gasly|bottas|ocon|hadjar|hajar|tsunoda)\b",
    re.I,
)


def _rival_multi_lap_delta_question(folded: str) -> bool:
    """Gain/loss vs a named or relative rival over multiple completed laps."""
    has_compare = bool(
        re.search(r"\b(gain(?:ed|ing)?|gained|losing time|guadagn\w*|delta chang\w*|closing on)\b", folded)
        or re.search(r"\bbetween me and\b", folded)
        or re.search(r"\btra me e\b", folded)
    )
    has_window = bool(
        re.search(r"\blast\s+(?:one|two|three|four|five|six|seven|eight|nine|ten|\d{1,2})\s*(?:laps?|giri?)\b", folded)
        or re.search(r"\b(?:ultimi|negli ultimi)\s+(?:uno|un|una|due|tre|quattro|\d{1,2})\s*giri?\b", folded)
        or re.search(r"\bover the last\b", folded)
        or (
            re.search(r"\blast lap\b", folded)
            and has_compare
            and (_RIVAL_NAMES.search(folded) or _AHEAD.search(folded) or _BEHIND.search(folded))
        )
    )
    if not has_compare or not has_window:
        return False
    if _RIVAL_NAMES.search(folded) or _AHEAD.search(folded) or _BEHIND.search(folded):
        return True
    return bool(re.search(r"\b(?:on|over|against|su|con)\s+\w+", folded))


def _player_rival_lap_compare_question(folded: str) -> bool:
    """Player lap vs another car (leader, number, name, ahead/behind) — not solo lap history."""
    if re.search(r"\bcompare\b", folded) and re.search(r"\b(two|2)\s+before\b", folded):
        if not (
            _RIVAL_NAMES.search(folded)
            or re.search(r"\b(leader|race leader|car\s+(?:number\s*)?\d{1,2}|number\s+\d{1,2})\b", folded)
            or _AHEAD.search(folded)
            or _BEHIND.search(folded)
        ):
            return False
    rival = bool(
        _RIVAL_NAMES.search(folded)
        or re.search(r"\b(leader|race leader|in testa|il leader)\b", folded)
        or re.search(r"\b(car\s+(?:number\s*)?\d{1,2}|number\s+\d{1,2}|macchina\s+\d{1,2})\b", folded)
        or re.search(r"\b(?:p|on p|position)\s*(\d{1,2})\b", folded)
        or _AHEAD.search(folded)
        or _BEHIND.search(folded)
        or (
            re.search(r"\b(he|him|her)\b", folded)
            and re.search(r"\b(faster|slower|quicker)\b", folded)
            and re.search(r"\blast\s+lap\b", folded)
        )
    )
    if not rival:
        return False
    player_lap = bool(
        (re.search(r"\b(my|our|mine|mio|nostro)\b", folded) and re.search(r"\b(last|previous|lap|pace|giro)\b", folded))
        or re.search(r"\bmy\s+lap\b", folded)
        or re.search(r"\bil\s+mio\s+giro\b", folded)
        or re.search(r"\bcompared\s+to\s+(mine|me|mio)\b", folded)
        or (re.search(r"\b(mine|me)\b", folded) and re.search(r"\bcompared\b", folded))
    )
    compare = bool(
        re.search(
            r"\b(compare|comparison|compared|versus|vs\.?|difference|delta|between|confronta|contro|rispetto)\b",
            folded,
        )
        or re.search(r"\b(faster|slower|quicker)\s+than\b", folded)
        or re.search(r"\b(am i|are we|was i|were we|did i)\s+(faster|slower|quicker)\b", folded)
        or re.search(r"\b(was i|were we|was it|is it)\b.*\b(faster|slower)\b", folded)
        or re.search(r"\b(faster|slower)\s+or\s+(faster|slower)\b", folded)
        or re.search(r"\bhow much (slower|faster|quicker)\b", folded)
        or re.search(r"\bsono\s+pi[uù]\s+veloce\b", folded)
        or re.search(r"\bsono\s+pi[uù]\s+lent[oa]\b", folded)
    )
    if compare and (player_lap or re.search(r"\bmy\s+lap\b", folded)):
        return True
    if re.search(r"\b(compare|confronta)\b", folded) and re.search(r"\bmy\s+(last\s+)?lap\b|\bmio\s+giro\b", folded):
        return True
    if re.search(r"\b(difference|delta|between|differenza)\b", folded) and player_lap:
        return True
    if re.search(r"\b(am i|are we|was i|were we|did i)\s+(faster|slower|quicker)\b", folded):
        return True
    if re.search(r"\bconfronta\s+il\s+mio\s+giro\b", folded):
        return True
    if re.search(r"\bdifferenza\s+tra\s+il\s+mio\s+giro\b", folded):
        return True
    if re.search(r"\bil\s+mio\s+giro\s+contro\b", folded):
        return True
    if re.search(r"\brispetto\s+(?:alla|al)\s+macchina\b", folded) and re.search(
        r"\b(mio|nostro)\s+giro\b", folded
    ):
        return True
    if re.search(r"\bil\s+distacco\s+rispetto\b", folded):
        return bool(re.search(r"\b(giro|giri|lap)\b", folded))
    if re.search(r"\b(last lap|previous lap|lap time|pace|tempo giro)\b", folded) and re.search(
        r"\b(leader|race leader)\b", folded
    ):
        if re.search(r"\b(my|our|mine|difference|delta|compare|compared|between|vs|mio)\b", folded):
            return True
    if re.search(r"\b(car\s+(?:number\s*)?\d{1,2}|number\s+\d{1,2}|macchina\s+\d{1,2})\b", folded) and re.search(
        r"\b(last lap|lap time|pace|tempo giro|previous lap)\b", folded
    ):
        if re.search(r"\b(my|our|mine|difference|delta|compare|compared|between|mio)\b", folded):
            return True
    if re.search(r"\b(was i|were we|did i|am i|are we)\b", folded) and re.search(
        r"\b(faster|slower|quicker)\b", folded
    ) and rival:
        return True
    if re.search(r"\bsono\s+pi[uù]\s+veloce\b", folded) and _RIVAL_NAMES.search(folded):
        return True
    if re.search(r"\bsono\s+pi[uù]\s+lent[oa]\b", folded) and _RIVAL_NAMES.search(folded):
        return True
    return False


@dataclass
class Understanding:
    intent: str
    lap: Optional[int] = None
    compound: Optional[str] = None
    follow_up: bool = False
    source: str = "rules"
    pit_now: bool = False
    extend_laps: Optional[int] = None
    two_stop: bool = False
    explain: bool = False
    recommend: bool = False
    stops: Optional[int] = None


def understand(
    text: str,
    previous: Optional[Understanding] = None,
    llm: Optional[Callable[[str], Optional[Understanding]]] = None,
) -> Understanding:
    parsed = _rules(text, previous)
    if parsed.intent != "UNKNOWN_INTENT" or llm is None:
        return parsed
    try:
        guessed = llm(text)
    except Exception:
        return parsed
    if guessed is None or guessed.intent in ("", "UNKNOWN_INTENT"):
        return parsed
    guessed.source = "llm"
    if guessed.lap is None:
        guessed.lap = parsed.lap
    return guessed


def _rules(text: str, previous: Optional[Understanding]) -> Understanding:
    raw = " ".join(str(text or "").strip().split())
    folded = raw.lower()
    if re.search(r"\btraining\b", folded) and re.search(
        r"\b(is it|is he|gonna|going to|weather|rain|soon)\b", folded
    ):
        folded = re.sub(r"\btraining\b", "raining", folded)
    if re.fullmatch(r"why\??", folded.strip(" ?.!")) or re.fullmatch(r"perch[eé]?\??", folded.strip(" ?.!")):
        if previous is not None and previous.intent in (
            "WHY_STOPS",
            "STOP_COUNT",
            "FULL_UPDATE",
            "SHOULD_BOX",
            "CURRENT_STRATEGY",
            "PIT_PROPOSAL",
            "STOP_COMPARE",
            "NEXT_PLANNED_STOP",
        ):
            target = (
                "WHY_STOPS"
                if previous.intent in ("SHOULD_BOX", "CURRENT_STRATEGY", "NEXT_PLANNED_STOP")
                else previous.intent
            )
            return Understanding(target, follow_up=True, explain=True, stops=previous.stops)
        return Understanding("SHOULD_BOX", explain=True, follow_up=True)
    if re.search(r"^\s*(with who|with whom|con chi)\s*\??\s*$", folded):
        return Understanding("RIVAL_INFO", follow_up=True)
    if re.search(r"^\s*(what about mine|and mine|how about mine)\s*\??\s*$", folded):
        return Understanding("PLAYER_LAP_HISTORY", follow_up=True)
    if re.search(r"\bwhat was mine\b", folded) or re.search(r"\bmine on (?:the )?last lap\b", folded):
        return Understanding("PLAYER_LAP_HISTORY")
    if re.search(r"\b(drivers?|cars?)\s+behind\s+me\b", folded) and re.search(r"\blast\s+lap\b", folded):
        return Understanding("OPPONENT_LAP")
    if re.search(r"\b(he|him)\b", folded) and re.search(r"\b(faster|slower|quicker)\b", folded) and re.search(
        r"\b(last|previous)\s+lap\b", folded
    ):
        return Understanding("RIVAL_LAP_DELTA", follow_up=True)
    if re.search(r"^\s*(and )?(him|her|lui|lei)\s*\??\s*$", folded):
        return Understanding("OPPONENT_LAP", follow_up=True)
    if previous is not None and previous.intent in ("RIVAL_LAP_DELTA", "OPPONENT_LAP"):
        if re.search(r"\b(is it|was it)\b", folded) and re.search(r"\b(faster|slower)\b", folded):
            return Understanding("RIVAL_LAP_DELTA", follow_up=True)
        if re.search(r"\b(faster|slower)\s+or\s+(faster|slower)\b", folded) and re.search(
            r"\b(my last lap|my lap)\b", folded
        ):
            return Understanding("RIVAL_LAP_DELTA", follow_up=True)
        if re.fullmatch(r"\bwas it (faster|slower)( or (faster|slower))?\??", folded.strip(" ?.!")):
            return Understanding("RIVAL_LAP_DELTA", follow_up=True)
    if not folded:
        return Understanding("UNKNOWN_INTENT")
    if re.search(r"\b(quiet for (?:a |one )?lap|only critical calls|critical calls only|normal radio|full radio|radio back to normal)\b", folded):
        return Understanding("TALK_CONTROL")
    if re.search(r"\bnext stop\b", folded):
        return Understanding("NEXT_PLANNED_STOP")
    if re.search(r"\bback to (your|the|model) plan\b", folded):
        return Understanding("DRIVER_PLAN_REVERT")
    if previous is not None and previous.intent in ("DRIVER_PIT_INTENT", "PIT_PROPOSAL") and re.search(
        r"\b(confirm|confirmed|copy that|that's the plan|that is the plan)\b", folded
    ):
        return Understanding("PIT_PLAN_CONFIRM")
    if previous is not None and previous.intent == "PIT_PROPOSAL" and re.search(
        r"\b(why|how much|are you sure|is the difference significant|what do you recommend|so what do you recommend)\b",
        folded,
    ):
        return Understanding(
            "PIT_PROPOSAL",
            lap=previous.lap,
            compound=previous.compound,
            follow_up=True,
            explain="why" in folded or "how much" in folded or "sure" in folded or "significant" in folded,
            recommend="recommend" in folded,
        )
    follow = _BARE_LAP.match(folded)
    if follow and previous is not None and previous.intent == "PIT_PROPOSAL":
        return Understanding(
            "PIT_PROPOSAL",
            lap=int(follow.group(1)),
            compound=_compound(folded) or previous.compound,
            follow_up=True,
            source="follow_up",
        )
    if re.search(r"\bwhich position\b", folded) and re.search(r"\bpit\b", folded):
        return Understanding("PIT_REJOIN")
    if re.search(r"\b(end up|rejoin|come out)\b", folded) and re.search(r"\bpit\b", folded):
        return Understanding("PIT_REJOIN")
    if re.search(r"\b(pit|box|stop) now\b", folded) or folded.strip(" ?.!") in {"box now", "pit now"}:
        if re.search(r"\b(position|rejoin|where)\b", folded):
            return Understanding("PIT_REJOIN")
        return Understanding("PIT_PROPOSAL", pit_now=True)
    extend = re.search(r"\b(one|two|three|four|five|six|seven|eight|nine|ten|\d+)\s+more laps\b", folded)
    if extend and re.search(r"\b(stay out|extend|stint)\b", folded):
        token = extend.group(1)
        count = _NUMBERS.get(token, int(token) if token.isdigit() else None)
        if count:
            return Understanding("PIT_PROPOSAL", extend_laps=count)
    lap_match = _LAP.search(folded)
    lap = int(lap_match.group(1)) if lap_match else None
    if lap is None:
        word_match = _LAP_WORD.search(folded)
        if word_match:
            lap = _WORD_LAPS.get(word_match.group(1).lower())
    two_stop = bool(
        re.search(r"\btwo[- ]stops?\b", folded)
        or re.search(r"\btwo[- ]stop\s+(plan|strategy)\b", folded)
        or re.search(r"\b(i want|give me|do a)\b.*\btwo[- ]stops?\b", folded)
    )
    compound = _compound(folded)
    driver_decl = _maybe_driver_pit_intent(folded, lap, compound)
    if driver_decl is not None:
        return driver_decl
    if previous is not None and previous.intent == "PIT_PROPOSAL" and compound and re.search(r"\b(instead|hards|softs|mediums|hard|soft|medium|wet|inter)\b", folded):
        return Understanding("PIT_PROPOSAL", lap=previous.lap, compound=compound, follow_up=True, two_stop=two_stop)
    if lap is not None and (_PIT.search(folded) or two_stop):
        return Understanding("PIT_PROPOSAL", lap=lap, compound=compound, two_stop=two_stop)
    counted = _stop_count(folded)
    if counted is not None and re.search(r"\b(switch|can we|could we)\b", folded):
        return Understanding("STOP_COMPARE", stops=counted, two_stop=counted == 2)
    if re.search(r"\btime difference\b", folded) and re.search(r"\blast lap\b", folded) and _BEHIND.search(
        folded
    ):
        return Understanding("RIVAL_LAP_DELTA")
    if _rival_multi_lap_delta_question(folded):
        return Understanding("RIVAL_LAP_DELTA")
    if _player_rival_lap_compare_question(folded):
        return Understanding("RIVAL_LAP_DELTA")
    if re.search(r"\b(gain|gained|gaining|lost|losing|guadagn\w*)\b", folded) and re.search(
        r"\b(him|her|lui|lei)\b", folded
    ):
        return Understanding("RIVAL_LAP_DELTA", follow_up=True)
    if re.search(r"\b(car\s+(?:number\s*)?\d{1,2}|number\s+\d{1,2}|macchina\s+\d{1,2})\b", folded) and re.search(
        r"\b(last lap|previous lap|lap time|tempo giro|tempo sul giro)\b", folded
    ):
        if _player_rival_lap_compare_question(folded):
            return Understanding("RIVAL_LAP_DELTA")
        return Understanding("OPPONENT_LAP")
    if re.search(
        r"\b((?:my|our)\s+(?:last|previous)\s+lap|my previous lap time|what was my last|how was my last lap|(?:my|our)\s+previous lap time|giro precedente|tempo (?:del )?mio giro(?:\s+precedente)?)\b",
        folded,
    ):
        return Understanding("PLAYER_LAP_HISTORY")
    if re.search(r"\bprevious lap time\b", folded) and not re.search(
        r"\b(car\s+(?:number\s*)?\d{1,2}|number\s+\d{1,2}|macchina\s+\d{1,2}|of\s+car)\b", folded
    ):
        return Understanding("PLAYER_LAP_HISTORY")
    if re.search(r"\bcompare\b", folded) and re.search(
        r"\b(last lap|my lap|two before|the 2 before|due prima)\b", folded
    ):
        if not _player_rival_lap_compare_question(folded):
            return Understanding("PLAYER_LAP_HISTORY")
    if re.search(r"\b(my best lap|fastest lap)\b", folded) and re.search(r"\b(my|our)\b", folded):
        return Understanding("PLAYER_LAP_HISTORY")
    if re.search(r"\b(my last lap|my previous lap|what was my last|how was my last lap)\b", folded):
        return Understanding("PLAYER_PACE")
    if re.search(r"\b(how'?s|how is|how are)\s+(my|our)\s+pace\b", folded):
        return Understanding("PLAYER_PACE")
    if re.search(r"\b(am i|are we)\s+(catching|closing on)\b", folded):
        return Understanding("GAP_TREND")
    if re.search(r"\b(delta|difference)\b", folded) and re.search(r"\blap\s+\d{1,3}\b", folded):
        if _RIVAL_NAMES.search(folded) or re.search(r"\b(me and|between me and)\b", folded):
            lap_m = re.search(r"\blap\s+(\d{1,3})\b", folded)
            return Understanding("RIVAL_LAP_DELTA", lap=int(lap_m.group(1)) if lap_m else None)
    if re.search(r"\b(what is|what'?s)\s+(my|our)\s+(next\s+)?target\b", folded):
        return Understanding("TARGET_LAP_TIME")
    if re.search(r"\b(i'?m|we'?re)\s+(boxing|pitting|coming in)\b", folded):
        return Understanding("DRIVER_PIT_INTENT")
    if re.search(r"\b(stop again|need to stop again|one more stop|another stop)\b", folded) and re.search(
        r"\b(soft|medium|hard|tyre|tire|stint|tires|tyres)\b", folded
    ):
        return Understanding("PIT_PROPOSAL", two_stop=True)
    pit_compound = _compound(folded)
    if pit_compound and re.search(
        r"\b(pit stop|this pit|at this stop|at the stop|box for|going to put|put on)\b", folded
    ) and re.search(r"\b(hard|medium|soft|tyre|tire|compound|gomm)\w*\b", folded):
        return Understanding("TYRE_CHOICE_NOW", compound=pit_compound)
    if re.search(r"\b(which tyre now|what tyre now|che gomma adesso)\b", folded):
        return Understanding("TYRE_CHOICE_NOW", compound=_compound(folded))
    if re.search(
        r"\b(which tyre|what tyre|che gomma)\b",
        folded,
    ) and re.search(r"\b(now|pit|box|stop|ferm|adesso)\b", folded):
        return Understanding("TYRE_CHOICE_NOW", compound=_compound(folded))
    if re.fullmatch(r"pit\??", folded.strip()) or re.fullmatch(r"box\??", folded.strip()):
        return Understanding("SHOULD_BOX")
    if re.search(r"\b(wing feels fine|i continue)\b", folded):
        return Understanding("DAMAGE_ACK")
    if re.search(r"\b(car slides|slides on exit|feedback)\b", folded):
        return Understanding("DRIVER_FEEDBACK")
    if re.search(r"\b(full race update|race update|give me an update)\b", folded):
        return Understanding("FULL_UPDATE")
    if re.search(r"\bhow many stops\b", folded) or (
        counted is not None and re.search(r"\b(are we|doing|what.?s our|what.?s the plan)\b", folded)
    ):
        return Understanding("STOP_COUNT", stops=counted)
    if re.search(r"\bwhy\b", folded) and re.search(r"\b(one|two|three|four)[- ]stops?\b|\binstead\b", folded):
        alternative = counted
        if re.search(r"\binstead\b", folded) and re.search(r"\btwo\b", folded):
            alternative = 2
        elif re.search(r"\binstead\b", folded) and re.search(r"\bone\b", folded):
            alternative = 1
        elif re.search(r"\bone[- ]stop\b", folded) and re.search(r"\btwo[- ]stops?\b", folded):
            alternative = 2
        return Understanding("WHY_STOPS", explain=True, stops=alternative)
    if previous is not None and previous.intent in (
        "WHY_STOPS",
        "STOP_COUNT",
        "FULL_UPDATE",
        "SHOULD_BOX",
        "CURRENT_STRATEGY",
        "PIT_PROPOSAL",
        "STOP_COMPARE",
        "NEXT_PLANNED_STOP",
    ) and re.search(r"\b(why|are you sure|you sure)\b", folded):
        target = "WHY_STOPS" if previous.intent in ("SHOULD_BOX", "CURRENT_STRATEGY", "NEXT_PLANNED_STOP") else previous.intent
        return Understanding(target, follow_up=True, explain=True, stops=previous.stops)
    if re.search(r"\bwhat'?s our position\b|\bour position\b", folded):
        return Understanding("CURRENT_POSITION")
    if re.search(
        r"\bfull plan\b|\bwhat strategy\b|\bpit again\b|\btell me about the stop\b|\b(another|more) stops?\b",
        folded,
    ):
        return Understanding("CURRENT_STRATEGY")
    if re.search(r"\b(am i gaining|are we gaining)\b", folded):
        return Understanding("GAP_TREND")
    if re.search(r"\bgap to\s+p\s*(\d{1,2})\b", folded) or (
        _DISTACCO.search(folded) and re.search(r"\b(driver on p|on p)\s*(\d{1,2})\b", folded)
    ):
        pos_m = re.search(r"\b(?:gap to p|driver on p|on p)\s*(\d{1,2})\b", folded)
        return Understanding("GAP_TARGET", lap=int(pos_m.group(1)) if pos_m else None)
    if re.search(r"\bhow long was\b", folded) and re.search(r"\b(stop|pit)\b", folded):
        return Understanding("DRIVER_LOOKUP")
    if re.search(r"\b(how long on these|laps left on these)\b", folded):
        return Understanding("TYRE_LIFE")
    if re.search(r"\bwear\b", folded) and re.search(r"\b(rear|front|rl|rr|fl|fr)\b", folded):
        return Understanding("TYRE_STATUS")
    if re.search(r"\blaps on hards?\b", folded):
        return Understanding("TYRE_STATUS")
    if _compound(folded) and re.search(r"\blaps on\b", folded):
        return Understanding("TYRE_STATUS")
    if re.search(r"\bweather forecast\b", folded):
        return Understanding("WEATHER_FORECAST")
    if re.search(r"\bhow far\b", folded) and re.search(r"\b(lead|leader)\b", folded):
        return Understanding("GAP_LEADER")
    if _DISTACCO.search(folded) and re.search(r"\b(leader|in testa|dal leader)\b", folded):
        return Understanding("GAP_LEADER")
    if (
        _DISTACCO.search(folded)
        and (
            re.search(r"\bwith\b", folded)
            or re.search(r"\b(con|con la|con il)\b", folded)
            or re.search(r"\bto\b", folded)
            or re.search(r"\bda\b", folded)
        )
        and not _AHEAD.search(folded)
        and not _BEHIND.search(folded)
        and "in front" not in folded
    ):
        return Understanding("GAP_TARGET")
    if re.search(r"\b(where is the pit window|pit window)\b", folded) and not re.search(r"\b(rejoin|position)\b", folded):
        return Understanding("PIT_WINDOW")
    if (
        re.search(r"\b(gaining|gained|closing on|guadagn\w*|losing time)\b", folded)
        and (_BEHIND.search(folded) or _AHEAD.search(folded))
    ):
        return Understanding("GAP_TREND")
    if re.search(r"\b(target lap|tempo obiettivo)\b", folded) and not re.search(
        r"\bpit window\b", folded
    ):
        return Understanding("TARGET_LAP_TIME")
    if re.fullmatch(r"[a-z]+", folded.strip(" ?.!")) and folded.strip(" ?.!") in (
        "hamilton",
        "verstappen",
        "leclerc",
        "norris",
        "sainz",
        "stroll",
    ):
        return Understanding("DRIVER_LOOKUP")
    if re.search(r"\b(where is|dove)\b", folded) and not re.search(r"\bpit window\b", folded):
        return Understanding("DRIVER_LOOKUP")
    if re.search(r"\b(wing|ala)\b", folded) and re.search(
        r"\b(broke|broken|damage|damaged|lost)\b", folded
    ) and re.search(r"\b(my|our|i|me)\b", folded):
        return Understanding("DAMAGE_STATUS")
    if re.search(r"\b(wing|ala|front wing)\b", folded) and re.search(
        r"\b(change|changed|changing|damage|broken|repair|should i|shall we|also)\b", folded
    ):
        if re.search(r"\b(pit|stop|box|lap)\b", folded) and not re.search(
            r"\b(has|did)\s+(verstappen|hamilton|leclerc|sainz|norris|stroll|russell)\b", folded
        ):
            return Understanding("DAMAGE_STATUS")
    if re.search(r"\b(wing|ala|front wing)\b", folded) and re.search(
        r"\b(change|changed|damage|broken|repair|should i|shall we|also)\b", folded
    ):
        if re.search(r"\b(my|our|me|i|should i|shall we|also)\b", folded) and not re.search(
            r"\b(has|did|verstappen|hamilton|leclerc|sainz|norris|stroll|russell)\b", folded
        ):
            return Understanding("DAMAGE_STATUS")
        if re.search(r"\b(has|did)\b", folded) and re.search(
            r"\b(verstappen|hamilton|leclerc|sainz|norris|stroll|russell|alonso|piastri)\b", folded
        ):
            return Understanding("DRIVER_LOOKUP")
    if re.search(r"\b(pitted|pit stop|boxed)\b", folded) and re.search(r"\b(has|did|how long)\b", folded):
        return Understanding("DRIVER_LOOKUP")
    if re.search(r"\b(wait|should we).*(rain).*(before).*(pit|box)\b", folded) or re.search(
        r"\b(pit|box).*(before|after).*(rain)\b", folded
    ):
        return Understanding("RAIN_BEFORE_PIT")
    if re.search(r"\b(pass|overtake)\b", folded) and re.search(r"\bpit\b", folded):
        return Understanding("OVERTAKE_STRATEGY")
    if re.search(r"\bwait\b", folded) and re.search(r"\b(pit|they pit|their pit)\b", folded):
        return Understanding("OVERTAKE_STRATEGY")
    if re.search(r"\b(mi fermo ora|pit now)\b", folded) and re.search(r"\b(posizione|position|esco|rejoin)\b", folded):
        return Understanding("PIT_REJOIN")
    if re.search(r"\b(delta chang\w*|gained|gain\w*|closing)\b", folded) and _RIVAL_NAMES.search(
        folded
    ):
        return Understanding("RIVAL_LAP_DELTA")
    if re.search(r"\bhow much have i gained\b", folded) and _RIVAL_NAMES.search(folded):
        return Understanding("RIVAL_LAP_DELTA")
    if re.search(r"\b(difference|delta)\b", folded) and re.search(r"\blast lap\b", folded) and (
        _RIVAL_NAMES.search(folded) or _AHEAD.search(folded) or _BEHIND.search(folded)
    ):
        return Understanding("RIVAL_LAP_DELTA")
    if re.search(r"\b(last lap|previous lap|lap time|pace)\b", folded) and re.search(
        r"\b(leader|race leader|in testa|il leader)\b", folded
    ):
        if _player_rival_lap_compare_question(folded):
            return Understanding("RIVAL_LAP_DELTA")
        return Understanding("OPPONENT_LAP")
    if re.search(r"\b(last lap|previous lap)\b", folded) and not re.search(r"\b(my|our)\b", folded):
        if re.search(r"\bprevious lap time\b", folded) and not re.search(
            r"\b(car\s+(?:number\s*)?\d{1,2}|number\s+\d{1,2}|of\s+car)\b", folded
        ):
            return Understanding("PLAYER_LAP_HISTORY")
        if _AHEAD.search(folded):
            return Understanding("LAP_TIME_AHEAD")
        return Understanding("OPPONENT_LAP")
    if re.search(r"\b(car\s+(?:number\s*)?\d{1,2}|number\s+\d{1,2})\b", folded) and re.search(
        r"\b(last lap|lap time|pace)\b", folded
    ):
        if _player_rival_lap_compare_question(folded):
            return Understanding("RIVAL_LAP_DELTA")
        return Understanding("OPPONENT_LAP")
    if re.search(r"\b(tyres|tires|compound)\b", folded) and (_AHEAD.search(folded) or _BEHIND.search(folded)):
        return Understanding("TYRE_RIVAL")
    if re.search(r"\b(fastest lap|quickest lap)\b", folded):
        return Understanding("FASTEST_LAP")
    if re.search(r"\b(am i improving|losing pace|last three laps|my fastest lap|how consistent)\b", folded):
        return Understanding("PLAYER_PACE")
    if two_stop:
        return Understanding("PIT_PROPOSAL", two_stop=True, compound=compound)
    if re.search(r"\b(when|which lap|what lap)\b", folded) and _PIT.search(folded):
        return Understanding("PIT_WINDOW")
    if re.search(r"\b(tempo sul giro|lap time)\b", folded) and _AHEAD.search(folded):
        return Understanding("LAP_TIME_AHEAD")
    if re.search(r"\b(losing|lose)\b", folded) and _AHEAD.search(folded):
        return Understanding("GAP_AHEAD")
    if _DISTACCO.search(folded) and re.search(
        r"\b(p\s*\d{1,2}|position\s+\d{1,2}|on\s+p\s*\d{1,2})\b", folded
    ):
        return Understanding("GAP_TARGET")
    if _DISTACCO.search(folded) and re.search(
        r"\b(hamilton|verstappen|leclerc|norris|sainz|russell|piastri|alonso|stroll|albon|gasly|bottas|ocon|hadjar|tsunoda)\b",
        folded,
    ) and not _AHEAD.search(folded) and not _BEHIND.search(folded):
        return Understanding("GAP_TARGET")
    if re.search(r"\bgap\b", folded) and re.search(r"\bin front\b", folded):
        return Understanding("GAP_AHEAD")
    if re.search(r"\bgap\b", folded) and _BEHIND.search(folded) and "ahead" not in folded:
        return Understanding("GAP_BEHIND")
    if _COPY.search(folded):
        return Understanding("RADIO_CHECK")
    if re.fullmatch(r"(my )?position", folded.strip(" ?.!")):
        return Understanding("CURRENT_POSITION")
    compound = _compound(folded)
    if compound and re.search(r"\b(switch|change|fit|go to|onto)\b", folded):
        return Understanding("NEXT_COMPOUND", compound=compound)
    if re.search(r"\b(gonna rain|going to rain|see rain|smell rain|is it gonna rain)\b", folded):
        return Understanding("WEATHER_FORECAST")
    wet_compound = _compound(folded)
    if wet_compound in ("intermediates", "wets") and (
        re.search(r"\b(put on|box for|pit for|switch to|go to|what if|should we)\b", folded)
        or re.fullmatch(r"(inters?|intermediates?|wets?)", folded.strip(" ?.!"))
    ):
        return Understanding("WET_TYRE_CHOICE", compound=wet_compound)
    if re.search(r"\b(what'?s the weather|weather looking|how's the weather|hows the weather)\b", folded):
        return Understanding("CURRENT_WEATHER")
    if re.search(r"\b(pre-race|prerace|provisional plan|saved plan)\b", folded):
        return Understanding("CURRENT_STRATEGY")
    if re.search(r"\b(why).*(stay out|staying out)\b", folded):
        return Understanding("SHOULD_BOX")
    if re.search(r"\bfastest lap\b", folded) and re.search(r"\b(race|session|until now|so far)\b", folded):
        return Understanding("FASTEST_LAP")
    if re.search(r"\b(?:who is the fastest on track|fastest on track)\b", folded):
        return Understanding("FASTEST_LAP")
    if re.search(r"\b(define manageable|what does manageable mean)\b", folded):
        return Understanding("TYRE_STATUS", explain=True, follow_up=True)
    if re.search(
        r"\b(which lap.*come in|on which lap do you want me to come in|when do you want me to pit)\b", folded
    ):
        return Understanding("CURRENT_STRATEGY")
    if re.search(r"\b(gain\w*|gained).*\b(last|past)\s+(one|two|three|\d+)\s+laps?\b", folded) and _RIVAL_NAMES.search(
        folded
    ):
        return Understanding("RIVAL_LAP_DELTA")
    if re.search(r"\b(two[- ]stop|give me a two[- ]stop)\b", folded) and re.search(
        r"\bstrateg", folded
    ):
        return Understanding("PIT_PROPOSAL", two_stop=two_stop or True, lap=lap)
    if re.search(r"\b(undercut|overcut)\b", folded) and re.search(
        r"\b(hamilton|verstappen|leclerc|sainz|norris|stroll|russell|piastri|alonso)\b",
        folded,
    ):
        return Understanding(
            "OVERCUT_OPPORTUNITY" if "overcut" in folded else "UNDERCUT_OPPORTUNITY"
        )
    if re.search(r"\b(undercut)\b", folded):
        return Understanding("UNDERCUT_OPPORTUNITY")
    if re.search(r"\b(overcut)\b", folded):
        return Understanding("OVERCUT_OPPORTUNITY")
    if re.search(r"\b(is it raining|is he raining|is it training)\b", folded):
        return Understanding("RAIN_ETA")
    intent = classify(raw)
    return Understanding(intent, lap=lap, compound=compound)


def _stop_count(text: str) -> Optional[int]:
    match = re.search(r"\b(zero|one|two|three|four)[- ]stops?\b", text)
    if not match:
        return None
    return {"zero": 0, "one": 1, "two": 2, "three": 3, "four": 4}[match.group(1)]


def _compound(text: str) -> Optional[str]:
    code = re.search(r"\b(c[1-5])\b", text, re.I)
    if code:
        return code.group(1).upper()
    pairs = (
        (r"\b(intermediate|inters|inter)\b", "intermediates"),
        (r"\b(wet|wets|pioggia)\b", "wets"),
        (r"\b(soft|softs|morbide|morbida)\b", "soft tyres"),
        (r"\b(medium|mediums|medie|media)\b", "medium tyres"),
        (r"\b(hard|hards|dure|dura)\b", "hard tyres"),
    )
    for pattern, label in pairs:
        if re.search(pattern, text, re.I):
            return label
    return None


_DRIVER_DECL = re.compile(
    r"\b(i want(?:\s+to)?|i'd like to|i'll|i'm going to|want to|vorrei|voglio|metto le)\b",
    re.I,
)
_COMING_IN = re.compile(r"\b(i'm coming in|coming in|entro|rientro)\b", re.I)
_ASKS_TWO_STOP = re.compile(r"\b(?:two|2)[- ]stops?\b|\btwo[- ]stop\b", re.I)


def _asks_two_stop(folded: str) -> bool:
    return _ASKS_TWO_STOP.search(folded) is not None


def _maybe_driver_pit_intent(
    folded: str,
    lap: Optional[int],
    compound: Optional[str],
) -> Optional[Understanding]:
    comp = compound or _compound(folded)
    declared = _DRIVER_DECL.search(folded) or _COMING_IN.search(folded)
    if _asks_two_stop(folded) and (
        declared
        or re.search(r"\b(give me|do a|i want)\b", folded)
    ):
        return Understanding("PIT_PROPOSAL", lap=lap, compound=comp, two_stop=True)
    pit_words = (
        _PIT.search(folded)
        or _COMING_IN.search(folded)
        or re.search(r"\b(box|ferm|gomma|tyre|tyres|compound)\b", folded)
        or (re.search(r"\bstop\b", folded) and not _asks_two_stop(folded))
    )
    if re.search(r"\b(box next lap|pit next lap|voglio fermarmi|che gomma metto)\b", folded):
        declared = True
    if re.search(r"\bbox on lap\b", folded) and lap is not None:
        two = bool(re.search(r"\btwo[- ]stops?\b", folded))
        return Understanding("DRIVER_PIT_INTENT", lap=lap, compound=comp, pit_now=False, two_stop=two)
    if re.search(r"\b(two stops?|one stop)\b", folded) and re.search(r"\b(plan|strategy|do|run)\b", folded):
        return Understanding(
            "DRIVER_PIT_INTENT",
            lap=lap,
            compound=comp,
            two_stop=bool(re.search(r"\btwo\b", folded)),
        )
    if declared and (pit_words or comp):
        pit_now = bool(
            _COMING_IN.search(folded)
            or re.search(r"\b(now|mi fermo ora|adesso)\b", folded)
        )
        return Understanding("DRIVER_PIT_INTENT", lap=lap, compound=comp, pit_now=pit_now)
    if declared and comp and not _PIT.search(folded):
        return Understanding("DRIVER_PIT_INTENT", lap=lap, compound=comp, pit_now=False)
    return None
