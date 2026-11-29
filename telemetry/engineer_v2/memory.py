"""Session memory around the existing Dialogue.

Package 5 owns this module. It does not edit the dialogue contract. Each
turn stores the four-way class (suggestion, concern, question, instruction),
the V2 intent, the last referent, the facts the reply quoted, and the last
few radio feed rows. A new session id clears that history. The same session
is reloaded from ``logs/engineer_v2/`` (gitignored when this module writes).

The four-way class only chooses a route. It is not a strategy input.
A concern is acknowledged from fresh facts and is never a pit instruction.
A question goes to ``ConversationLayer``. A strategy suggestion or
instruction goes to ``proposals``. Nothing here writes a brief action.
"""
from __future__ import annotations

import copy
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Sequence

from telemetry.engineer_v2.contract import (
    REFERENT_CAR_AHEAD,
    REFERENT_CAR_BEHIND,
    REFERENT_PIT,
    REFERENT_TYRES,
    REFERENTS,
    Dialogue,
    Fact,
    RaceFacts,
    SpokenFact,
)
from telemetry.engineer_v2.conversation import ConversationLayer
from telemetry.engineer_v2.llm import FakeLlm, LlmProvider

CLASS_SUGGESTION = "suggestion"
CLASS_CONCERN = "concern"
CLASS_QUESTION = "question"
CLASS_INSTRUCTION = "instruction"
TURN_CLASSES = frozenset(
    {CLASS_SUGGESTION, CLASS_CONCERN, CLASS_QUESTION, CLASS_INSTRUCTION}
)

FEED_LIMIT = 8

_CONCERN_SUPPORTED = "Copy. We're losing pace on the rears."
_CONCERN_STAY = "The current strategy still favors staying out, but I'll keep an eye on it."
_CONCERN_MISSING = "Copy. I don't have a fresh rear pace or wear figure."
_CALL_STALE = "The call isn't current."
_HELD = "The plan stays Phase 5's. I have not changed the call."

_UNQUOTED = frozenset(
    {"", "missing", "stale", "estimated_from_distance", "different_lap", "unclocked", "unknown"}
)
_REAR_KEYS = frozenset(
    {"rl", "rr", "rear", "rears", "rear_left", "rear_right", "rl_wear", "rr_wear"}
)
_CONFIRM = re.compile(
    r"(?:yes|yeah|yep|yup|confirm|confirmed|do it|go ahead|yes do that|yes confirm|yes please|confirm that)"
)
_SUGGESTION = re.compile(
    r"\bwhat if\b|\bhow about\b|\bmaybe\b|\bcould we\b|\bshall we\b|"
    r"\bwhat about\b.+\b(?:box|pit|stop|extend|two stop)"
)
_QUESTION_START = re.compile(
    r"(?:how|hows|what|whats|when|where|who|whos|why|is|are|do|does|did|can|could|should|would|will)\b"
)
_CONCERN = re.compile(
    r"\b("
    r"starting to go"
    r"|feel(?:s|ing)? (?:gone|dead|shot|heavy|off)"
    r"|tyres? (?:are|feel)"
    r"|tires? (?:are|feel)"
    r"|rears? (?:are|feel)"
    r"|losing (?:the )?(?:tyres|tires|rears)"
    r"|these tyres"
    r"|these tires"
    r"|these rears"
    r"|degradation"
    r"|graining"
    r")\b"
)
_INSTRUCTION = re.compile(
    r"\b(?:lets|let us)\b"
    r"|\b(?:box|pit|stop) now\b"
    r"|\b(?:box|pit|stop) this lap\b"
    r"|\b(?:box|pit|stop) in\b"
    r"|\b(?:box|pit|stop) on lap\b"
    r"|\b(?:box|pit) lap\b"
    r"|\bextend\b"
    r"|\btwo stops?\b"
    r"|\bstay out\b"
)
_HE = re.compile(r"\b(he|him|his)\b", re.I)
_THAT = re.compile(r"\b(that|it)\b", re.I)
_REARS = re.compile(r"\brears?\b", re.I)
_TYRE_WORD = re.compile(r"\b(tyres|tires|rears?)\b", re.I)
_BEHIND = re.compile(r"\b(car behind|behind us|behind me|guy behind|bloke behind)\b")
_AHEAD = re.compile(r"\b(car ahead|in front|ahead of)\b")
_PIT_WORD = re.compile(r"\b(box|pit|pitting|boxing)\b")


def fold_text(text: str) -> str:
    """Lower-case words with apostrophes removed, matching the V2 rules fold."""
    raw = (
        str(text or "")
        .lower()
        .replace("'", "")
        .replace("\u2019", "")
        .replace("\u2018", "")
        .replace("`", "")
    )
    return " ".join(re.sub(r"[^a-z0-9]+", " ", raw).split())


def is_confirmation(text: str) -> bool:
    """True only for an explicit yes or confirm, with nothing else in the line."""
    folded = fold_text(text)
    return bool(folded) and _CONFIRM.fullmatch(folded) is not None


def rules_classify(text: str) -> str:
    """Deterministic four-way class. A matched concern is never an instruction.

    Question-shaped lines stay questions, including "Should we box?".
    "What if we box now?" is a suggestion. "Box now" and "let's extend"
    are instructions. "Yes" is an instruction only so the proposal flow
    can see an explicit confirmation; it is not itself a pit call.
    """
    folded = fold_text(text)
    if not folded:
        return CLASS_QUESTION
    if is_confirmation(text):
        return CLASS_INSTRUCTION
    if _SUGGESTION.search(folded):
        return CLASS_SUGGESTION
    # Folding removes the question mark, so the raw line is what carries it.
    if str(text or "").strip().endswith("?") or _QUESTION_START.match(folded):
        return CLASS_QUESTION
    if _CONCERN.search(folded):
        return CLASS_CONCERN
    if _INSTRUCTION.search(folded):
        return CLASS_INSTRUCTION
    return CLASS_QUESTION


def classify_turn(
    text: str,
    memory: Any = None,
    classifier: Any = None,
) -> str:
    """Rules first. An injected classifier may label only a residual question.

    A rules match for concern, suggestion, or instruction stands, including
    when the injected classifier throws or returns another class. ``FakeLlm``
    does not implement this hook; it still supplies the V2 intent.
    """
    ruled = rules_classify(text)
    if classifier is None or ruled != CLASS_QUESTION:
        return ruled
    guessed = _call_classifier(classifier, text, memory)
    if guessed in TURN_CLASSES:
        return guessed
    return ruled


def _call_classifier(classifier: Any, text: str, memory: Any) -> Optional[str]:
    fn = getattr(classifier, "classify_turn", None)
    if fn is None and callable(classifier):
        fn = classifier
    if fn is None:
        return None
    try:
        guessed = fn(text, memory)
    except TypeError:
        try:
            guessed = fn(text)
        except Exception:
            return None
    except Exception:
        return None
    if not isinstance(guessed, str):
        return None
    cleaned = guessed.strip().lower()
    return cleaned if cleaned in TURN_CLASSES else None


@dataclass(frozen=True)
class FeedRow:
    """One radio feed row the engineer has already seen."""

    event_id: str
    kind: str = ""
    text: str = ""
    playback: str = ""

    def public(self) -> dict[str, Any]:
        return {
            "event_id": self.event_id,
            "kind": self.kind,
            "text": self.text,
            "playback": self.playback,
        }


@dataclass(frozen=True)
class Resolution:
    """What a follow-up pronoun or noun pointed at."""

    referent: Optional[str]
    source: str
    token: Optional[str]
    intent_text: str
    binds_proposal: bool = False

    def public(self) -> dict[str, Any]:
        return {
            "referent": self.referent,
            "source": self.source,
            "token": self.token,
            "intent_text": self.intent_text,
            "binds_proposal": self.binds_proposal,
        }


@dataclass(frozen=True)
class ConfirmedProposal:
    """A driver proposal stored only after an explicit yes.

    ``adopted_by_strategy`` stays false. This record is not a pit call.
    Phase 5 remains the only writer of brief action. A later owner-approved
    change could pass this record into ``strategy_for`` as a new argument.
    """

    session_uid: str
    driver_text: str
    confirmation_text: str
    requested_lap: Optional[int]
    baseline_lap: Optional[int]
    kind: str
    two_stop: bool
    extend: bool
    compound: Optional[str]
    status: str
    preferred: str
    delta_s: Optional[float]
    published_action: Optional[str]
    adopted_by_strategy: bool = False

    def public(self) -> dict[str, Any]:
        return {
            "session_uid": self.session_uid,
            "driver_text": self.driver_text,
            "confirmation_text": self.confirmation_text,
            "requested_lap": self.requested_lap,
            "baseline_lap": self.baseline_lap,
            "kind": self.kind,
            "two_stop": self.two_stop,
            "extend": self.extend,
            "compound": self.compound,
            "status": self.status,
            "preferred": self.preferred,
            "delta_s": self.delta_s,
            "published_action": self.published_action,
            "adopted_by_strategy": False,
        }


def _finite(value: Any) -> Optional[float]:
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number:
        return None
    return number


def _quotable(fact: Optional[Fact], facts: RaceFacts, name: str) -> Optional[Fact]:
    if name in set(facts.unknown or []):
        return None
    if not isinstance(fact, Fact) or not fact.fresh or fact.value is None:
        return None
    source = str(fact.source or "")
    if source in _UNQUOTED or "estimated" in source:
        return None
    return fact


def _supports_rear_pace(value: Any) -> bool:
    """True when a fresh wear or pace reading is actually about the rears.

    A bare average, or a pace slope with no rear label, does not support
    "losing pace on the rears".
    """
    if not isinstance(value, dict):
        return False
    rear_wear = False
    rear_pace = False
    saw_rear = False
    loose_pace = False
    for key, item in value.items():
        label = str(key).lower().replace("-", "_").replace(" ", "_")
        rearish = label in _REAR_KEYS or label.startswith("rear")
        if rearish:
            saw_rear = True
        number = _finite(item)
        if number is None or number <= 0:
            continue
        paceish = "pace" in label or "slope" in label or "delta" in label
        if rearish and paceish:
            rear_pace = True
        elif rearish:
            rear_wear = True
        elif label in {"slope_ms_per_lap", "pace_loss_ms", "pace_delta_ms"}:
            loose_pace = True
    if rear_wear or rear_pace:
        return True
    return loose_pace and saw_rear


def _action_token(facts: RaceFacts) -> str:
    if not facts.decision_fresh or not facts.action:
        return ""
    return re.sub(r"[^A-Za-z0-9]+", "_", str(facts.action).strip()).strip("_").upper()


def acknowledge_concern(facts: RaceFacts) -> tuple[str, tuple[tuple[str, Any], ...]]:
    """Concern reply. The pace sentence is used only when a fresh fact supports it."""
    wear = _quotable(facts.tyre_wear, facts, "tyre_wear")
    supported = wear is not None and _supports_rear_pace(wear.value)
    quoted: list[tuple[str, Any]] = []
    if supported and wear is not None:
        lead = _CONCERN_SUPPORTED
        quoted.append(("tyre_wear", wear.value))
    else:
        lead = _CONCERN_MISSING
    token = _action_token(facts)
    if not facts.decision_fresh:
        stance = _CALL_STALE
        quoted.append(("decision_fresh", False))
    elif token == "STAY_OUT" and supported:
        stance = _CONCERN_STAY
        quoted.append(("action", facts.action))
    elif token == "STAY_OUT":
        stance = "The current strategy still favors staying out."
        quoted.append(("action", facts.action))
    elif token == "BOX":
        stance = "The current strategy is to box this lap."
        quoted.append(("action", facts.action))
    elif token:
        stance = "The current strategy is unchanged."
        quoted.append(("action", facts.action))
    else:
        stance = _CALL_STALE
        quoted.append(("decision_fresh", False))
    return f"{lead} {stance}", tuple(quoted)


def resolve_reference(text: str, dialogue: Dialogue, last_proposal: Any = None) -> Resolution:
    """Bind he, that, a box line, or the rears to the dialogue referent.

    Explicit nouns win over pronouns. ``he`` binds only to the last car,
    never to the tyres or the pit. ``that`` after a pit proposal binds the
    follow-up to the proposal that was just compared.
    """
    folded = fold_text(text)
    last = dialogue.last_referent if dialogue.last_referent in REFERENTS else None
    if _TYRE_WORD.search(folded):
        intent = text
        if not re.search(r"\b(tyres|tires)\b", folded):
            intent = _REARS.sub("tyres", text)
        return Resolution(REFERENT_TYRES, "explicit", "rears" if "rear" in folded else "tyres", intent, False)
    if _BEHIND.search(folded):
        return Resolution(REFERENT_CAR_BEHIND, "explicit", "car behind", text, False)
    if _AHEAD.search(folded):
        return Resolution(REFERENT_CAR_AHEAD, "explicit", "car ahead", text, False)
    if re.search(r"^\s*(what about mine|and mine|how about mine)\s*\??\s*$", folded):
        prior = dialogue.recent_questions[-1] if dialogue.recent_questions else text
        if re.search(r"\blast lap\b", str(prior), re.I):
            return Resolution(None, "mine", "mine", "What was my last lap time?", False)
        return Resolution(None, "mine", "mine", "What was my last lap time?", False)
    if _PIT_WORD.search(folded):
        return Resolution(REFERENT_PIT, "explicit", "box", text, False)
    he = _HE.search(text)
    if he:
        if last in (REFERENT_CAR_BEHIND, REFERENT_CAR_AHEAD):
            noun = "the car behind" if last == REFERENT_CAR_BEHIND else "the car ahead"
            intent = _HE.sub(noun, text, count=1)
            return Resolution(last, "pronoun", he.group(1).lower(), intent, False)
        return Resolution(None, "unresolved", "he", text, False)
    that = _THAT.search(folded)
    if that:
        if last == REFERENT_PIT and last_proposal is not None:
            return Resolution(REFERENT_PIT, "that", "that", text, True)
        if last == REFERENT_TYRES:
            intent = text if re.search(r"\b(tyres|tires)\b", folded) else f"{text} tyres"
            return Resolution(REFERENT_TYRES, "that", "that", intent, False)
        if last == REFERENT_CAR_BEHIND:
            return Resolution(last, "that", "that", f"{text} car behind", False)
        if last == REFERENT_CAR_AHEAD:
            return Resolution(last, "that", "that", f"{text} car ahead", False)
        return Resolution(None, "unresolved", "that", text, False)
    return Resolution(last, "none", None, text, False)


@dataclass
class TurnRecord:
    """One stored turn. ``spoken`` is the engineer line. ``text`` is the same line."""

    driver_text: str
    turn_class: str
    intent: str
    last_referent: Optional[str]
    facts_quoted: tuple[tuple[str, Any], ...]
    feed: tuple[FeedRow, ...]
    spoken: str
    resolution: Optional[Resolution] = None
    route: str = ""
    delta_s: Optional[float] = None
    evaluation: Optional[dict[str, Any]] = None
    asked_confirmation: bool = False
    confirmed: bool = False

    @property
    def text(self) -> str:
        return self.spoken

    def public(self) -> dict[str, Any]:
        evaluation = None
        if isinstance(self.evaluation, dict):
            evaluation = {
                "status": self.evaluation.get("status"),
                "preferred": self.evaluation.get("preferred"),
                "delta_s": self.evaluation.get("delta_s"),
                "baseline_lap": self.evaluation.get("baseline_lap"),
                "requested_lap": self.evaluation.get("requested_lap"),
                "missing": list(self.evaluation.get("missing") or []),
            }
        return {
            "driver_text": self.driver_text,
            "turn_class": self.turn_class,
            "intent": self.intent,
            "last_referent": self.last_referent,
            "facts_quoted": [[name, value] for name, value in self.facts_quoted],
            "feed": [row.public() for row in self.feed],
            "spoken": self.spoken,
            "resolution": None if self.resolution is None else self.resolution.public(),
            "route": self.route,
            "delta_s": self.delta_s,
            "evaluation": evaluation,
            "asked_confirmation": self.asked_confirmation,
            "confirmed": self.confirmed,
        }


def _feed_row(item: Any) -> Optional[FeedRow]:
    if isinstance(item, FeedRow):
        if not item.event_id:
            return None
        return item
    if not isinstance(item, Mapping):
        return None
    event_id = str(item.get("event_id") or "").strip()
    if not event_id:
        return None
    return FeedRow(
        event_id=event_id,
        kind=str(item.get("kind") or ""),
        text=str(item.get("text") or ""),
        playback=str(item.get("playback") or ""),
    )


def _dialogue_public(dialogue: Dialogue) -> dict[str, Any]:
    return dialogue.public()


def _dialogue_from_public(data: Mapping[str, Any]) -> Dialogue:
    dialogue = Dialogue()
    for question in data.get("recent_questions") or []:
        dialogue.note_question(str(question))
    for item in data.get("recent_spoken") or []:
        if not isinstance(item, Mapping):
            continue
        facts = tuple(
            SpokenFact(str(name), value) for name, value in (item.get("facts") or {}).items()
        )
        lap_at = item.get("lap_at_turn")
        try:
            lap_at_turn = int(lap_at) if lap_at is not None else None
        except (TypeError, ValueError):
            lap_at_turn = None
        dialogue.note_spoken(
            str(item.get("topic") or ""),
            facts,
            str(item.get("text") or ""),
            lap_at_turn=lap_at_turn,
        )
    referent = data.get("last_referent")
    dialogue.last_referent = referent if referent in REFERENTS else None
    return dialogue


def _confirmed_from_public(item: Mapping[str, Any]) -> ConfirmedProposal:
    return ConfirmedProposal(
        session_uid=str(item.get("session_uid") or ""),
        driver_text=str(item.get("driver_text") or ""),
        confirmation_text=str(item.get("confirmation_text") or ""),
        requested_lap=item.get("requested_lap"),
        baseline_lap=item.get("baseline_lap"),
        kind=str(item.get("kind") or ""),
        two_stop=bool(item.get("two_stop")),
        extend=bool(item.get("extend")),
        compound=item.get("compound"),
        status=str(item.get("status") or ""),
        preferred=str(item.get("preferred") or ""),
        delta_s=item.get("delta_s"),
        published_action=item.get("published_action"),
        adopted_by_strategy=False,
    )


def default_log_root() -> Path:
    """``logs/engineer_v2`` under the repository root. Not a strategy output."""
    return Path(__file__).resolve().parents[2] / "logs" / "engineer_v2"


def _safe_uid(session_uid: str) -> str:
    text = str(session_uid or "").strip() or "none"
    if re.fullmatch(r"[A-Za-z0-9._-]{1,80}", text):
        return text
    import hashlib

    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:24]


class ConversationMemory:
    """Dialogue plus the turn log for one session.

    ``root`` defaults to ``logs/engineer_v2``. The first save writes a
    directory ``.gitignore`` so session files stay untracked. Passing a new
    session id clears the in-memory log and loads that session's file when
    one already exists.
    """

    def __init__(
        self,
        session_uid: str,
        *,
        root: Optional[Path] = None,
        dialogue: Optional[Dialogue] = None,
        llm: Optional[LlmProvider] = None,
        turn_classifier: Optional[Callable[..., Any]] = None,
        load: bool = True,
    ) -> None:
        self.session_uid = _safe_uid(session_uid)
        self.root = Path(root) if root is not None else default_log_root()
        self.dialogue = dialogue if dialogue is not None else Dialogue()
        self.llm: LlmProvider = llm if llm is not None else FakeLlm()
        self.turn_classifier = turn_classifier
        self.turns: list[TurnRecord] = []
        self.feed: list[FeedRow] = []
        self.confirmed: list[ConfirmedProposal] = []
        self.pending: Optional[dict[str, Any]] = None
        self.last_proposal: Optional[dict[str, Any]] = None
        self.load_error: Optional[str] = None
        self.discarded = False
        if load and dialogue is None:
            self._read_if_present()

    def fork(self) -> "ConversationMemory":
        """A private copy a worker can mutate without touching this session."""
        clone = ConversationMemory(
            self.session_uid,
            root=self.root,
            dialogue=copy.deepcopy(self.dialogue),
            llm=self.llm,
            turn_classifier=self.turn_classifier,
            load=False,
        )
        clone.turns = list(self.turns)
        clone.feed = list(self.feed)
        clone.confirmed = list(self.confirmed)
        clone.pending = copy.deepcopy(self.pending)
        clone.last_proposal = copy.deepcopy(self.last_proposal)
        clone.discarded = False
        return clone

    def bind_session(self, session_uid: str) -> None:
        """Save the current session, then switch. A new id starts empty."""
        uid = _safe_uid(session_uid)
        if uid == self.session_uid:
            return
        self.save()
        self.session_uid = uid
        self._clear()
        self._read_if_present()

    def note_feed(self, rows: Sequence[Any]) -> None:
        """Remember the latest feed rows. Playback is stored as given."""
        for item in rows:
            row = _feed_row(item)
            if row is None:
                continue
            self.feed = [kept for kept in self.feed if kept.event_id != row.event_id]
            self.feed.append(row)
        del self.feed[:-FEED_LIMIT]

    def respond(
        self,
        text: str,
        facts: RaceFacts,
        *,
        ctx: Any = None,
        feed: Optional[Sequence[Any]] = None,
        conversation: Optional[ConversationLayer] = None,
        telemetry: Optional[Mapping[str, Any]] = None,
    ) -> TurnRecord:
        """Classify, resolve, route, store, and persist one driver line.

        A concern never calls the proposal evaluator. Confirmation is stored
        only by the proposal flow, and only after an explicit yes.
        """
        if facts.session_uid:
            self.bind_session(str(facts.session_uid))
        if feed:
            self.note_feed(feed)
        turn_class = classify_turn(text, self, self.turn_classifier)
        resolution = resolve_reference(text, self.dialogue, self.last_proposal)
        if resolution.referent in REFERENTS:
            self.dialogue.last_referent = resolution.referent
        intent = self.llm.classify_intent(resolution.intent_text or text, self.dialogue)
        from telemetry.engineer_v2.proposals import ProposalSpeech, confirm_pending, parse_proposal, respond_proposal
        from telemetry.voice_talkback.proposal_pending import (
            is_proposal_confirmation,
            is_proposal_rejection,
        )

        speech = None
        route = ""
        if is_proposal_rejection(text, self.pending):
            speech = ProposalSpeech(
                text="Copy, staying on the current plan.",
                confirmed=False,
                clear_pending=True,
            )
            route = "reject"
            self.pending = None
        elif is_confirmation(text) or is_proposal_confirmation(text, self.pending):
            speech = confirm_pending(self.pending, confirmation_text=text, session_uid=self.session_uid)
            route = "confirm"
        elif turn_class == CLASS_CONCERN:
            spoken, quoted = acknowledge_concern(facts)
            route = "concern"
            self.pending = None
            self._note(text, "tyres", quoted, spoken, resolution.referent)
        elif resolution.binds_proposal and self.last_proposal is not None:
            speech = respond_proposal(self.last_proposal, text, facts, ctx)
            route = "proposal_followup"
        elif turn_class in (CLASS_SUGGESTION, CLASS_INSTRUCTION):
            request = parse_proposal(text)
            if request is not None:
                speech = respond_proposal(request, text, facts, ctx)
                route = "proposal"
            else:
                spoken = _HELD
                quoted = ()
                route = "held"
                self.pending = None
                self._note(text, "pit", quoted, spoken, REFERENT_PIT)
        else:
            layer = conversation if conversation is not None else ConversationLayer(llm=self.llm)
            spoken = None
            quoted: tuple[tuple[str, Any], ...] = ()
            route = "conversation"
            from telemetry.engineer_v2.v1_bridge import bridge_question, should_bridge

            if should_bridge(turn_class=turn_class, intent=intent) and ctx is not None:
                bridged = bridge_question(resolution.intent_text or text, ctx, facts)
                if bridged:
                    spoken = bridged
                    route = "v1_bridge"
                    referent = resolution.referent if resolution.referent in REFERENTS else None
                    self._note(text, "v1_bridge", quoted, spoken, referent)
            if spoken is None:
                utterance = layer.reply(
                    resolution.intent_text or text,
                    facts,
                    self.dialogue,
                    telemetry,
                    intent=intent,
                )
                spoken = utterance.text
                quoted = self._quoted_from_dialogue(utterance.facts_used)
            self.pending = None
            record = self._store(
                text,
                turn_class,
                intent,
                quoted,
                spoken,
                resolution,
                route,
                delta_s=None,
                evaluation=None,
                asked_confirmation=False,
                confirmed=False,
            )
            self.save()
            return record

        if speech is not None:
            if speech.store_confirmed is not None:
                self.confirmed.append(_confirmed_from_public(speech.store_confirmed))
                self.pending = None
            elif speech.pending is not None:
                self.pending = dict(speech.pending)
            elif speech.clear_pending:
                self.pending = None
            if speech.request is not None:
                self.last_proposal = dict(speech.request)
            spoken = speech.text
            quoted = tuple(speech.facts_quoted)
            topic = "pit"
            self._note(text, topic, quoted, spoken, REFERENT_PIT)
            record = self._store(
                text,
                turn_class,
                intent,
                quoted,
                spoken,
                resolution,
                route,
                delta_s=speech.delta_s,
                evaluation=speech.evaluation,
                asked_confirmation=speech.asked_confirmation,
                confirmed=speech.confirmed,
            )
            self.save()
            return record

        record = self._store(
            text,
            turn_class,
            intent,
            quoted,
            spoken,
            resolution,
            route,
            delta_s=None,
            evaluation=None,
            asked_confirmation=False,
            confirmed=False,
        )
        self.save()
        return record

    def _quoted_from_dialogue(self, names: tuple[str, ...]) -> tuple[tuple[str, Any], ...]:
        if not self.dialogue.recent_spoken:
            return tuple((name, None) for name in names)
        latest = self.dialogue.recent_spoken[-1]
        values = {item.name: item.value for item in latest.facts}
        if names:
            return tuple((name, values.get(name)) for name in names)
        return tuple((item.name, item.value) for item in latest.facts)

    def _note(
        self,
        text: str,
        topic: str,
        quoted: tuple[tuple[str, Any], ...],
        spoken: str,
        referent: Optional[str],
    ) -> None:
        self.dialogue.note_spoken(
            topic,
            tuple(SpokenFact(name, value) for name, value in quoted),
            spoken,
        )
        self.dialogue.note_question(text, referent if referent in REFERENTS else None)

    def _store(
        self,
        text: str,
        turn_class: str,
        intent: str,
        quoted: tuple[tuple[str, Any], ...],
        spoken: str,
        resolution: Resolution,
        route: str,
        *,
        delta_s: Optional[float],
        evaluation: Optional[dict[str, Any]],
        asked_confirmation: bool,
        confirmed: bool,
    ) -> TurnRecord:
        record = TurnRecord(
            driver_text=text,
            turn_class=turn_class,
            intent=intent,
            last_referent=self.dialogue.last_referent,
            facts_quoted=quoted,
            feed=tuple(self.feed),
            spoken=spoken,
            resolution=resolution,
            route=route,
            delta_s=delta_s,
            evaluation=evaluation,
            asked_confirmation=asked_confirmation,
            confirmed=confirmed,
        )
        self.turns.append(record)
        return record

    def _clear(self) -> None:
        self.dialogue = Dialogue()
        self.turns = []
        self.feed = []
        self.confirmed = []
        self.pending = None
        self.last_proposal = None
        self.load_error = None

    def path(self) -> Path:
        return self.root / "memory" / f"{self.session_uid}.json"

    def save(self) -> Path:
        """Write this session. Also drops a local gitignore under ``root``."""
        if self.discarded:
            return self.path()
        path = self.path()
        path.parent.mkdir(parents=True, exist_ok=True)
        ignore = self.root / ".gitignore"
        if not ignore.exists():
            self.root.mkdir(parents=True, exist_ok=True)
            ignore.write_text("*\n!.gitignore\n", encoding="utf-8")
        body = {
            "session_uid": self.session_uid,
            "dialogue": _dialogue_public(self.dialogue),
            "turns": [turn.public() for turn in self.turns],
            "feed": [row.public() for row in self.feed],
            "confirmed": [item.public() for item in self.confirmed],
            "pending": self.pending,
            "last_proposal": self.last_proposal,
        }
        blob = json.dumps(body, indent=2, sort_keys=True, default=str)
        temporary = path.with_suffix(".json.tmp")
        temporary.write_text(blob, encoding="utf-8")
        temporary.replace(path)
        return path

    def _read_if_present(self) -> None:
        path = self.path()
        if not path.exists():
            return
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            self.load_error = type(exc).__name__
            return
        if not isinstance(data, dict):
            self.load_error = "not_object"
            return
        self.dialogue = _dialogue_from_public(data.get("dialogue") or {})
        self.feed = []
        self.note_feed(data.get("feed") or [])
        self.confirmed = [
            _confirmed_from_public(item)
            for item in (data.get("confirmed") or [])
            if isinstance(item, dict)
        ]
        pending = data.get("pending")
        self.pending = dict(pending) if isinstance(pending, dict) else None
        last = data.get("last_proposal")
        self.last_proposal = dict(last) if isinstance(last, dict) else None
        self.turns = [_turn_from_public(item) for item in (data.get("turns") or []) if isinstance(item, dict)]


def _turn_from_public(item: Mapping[str, Any]) -> TurnRecord:
    resolution = None
    raw = item.get("resolution")
    if isinstance(raw, dict):
        resolution = Resolution(
            referent=raw.get("referent"),
            source=str(raw.get("source") or "none"),
            token=raw.get("token"),
            intent_text=str(raw.get("intent_text") or ""),
            binds_proposal=bool(raw.get("binds_proposal")),
        )
    quoted = tuple((str(pair[0]), pair[1]) for pair in (item.get("facts_quoted") or []) if isinstance(pair, (list, tuple)) and pair)
    feed = tuple(row for row in (_feed_row(entry) for entry in (item.get("feed") or [])) if row is not None)
    evaluation = item.get("evaluation") if isinstance(item.get("evaluation"), dict) else None
    return TurnRecord(
        driver_text=str(item.get("driver_text") or ""),
        turn_class=str(item.get("turn_class") or CLASS_QUESTION),
        intent=str(item.get("intent") or ""),
        last_referent=item.get("last_referent"),
        facts_quoted=quoted,
        feed=feed,
        spoken=str(item.get("spoken") or ""),
        resolution=resolution,
        route=str(item.get("route") or ""),
        delta_s=item.get("delta_s"),
        evaluation=evaluation,
        asked_confirmation=bool(item.get("asked_confirmation")),
        confirmed=bool(item.get("confirmed")),
    )


__all__ = [
    "CLASS_CONCERN",
    "CLASS_INSTRUCTION",
    "CLASS_QUESTION",
    "CLASS_SUGGESTION",
    "FEED_LIMIT",
    "TURN_CLASSES",
    "ConfirmedProposal",
    "ConversationMemory",
    "FeedRow",
    "Resolution",
    "TurnRecord",
    "acknowledge_concern",
    "classify_turn",
    "default_log_root",
    "fold_text",
    "is_confirmation",
    "resolve_reference",
    "rules_classify",
]
