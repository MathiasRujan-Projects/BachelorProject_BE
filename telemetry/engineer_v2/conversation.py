"""One driver question in, one radio line out.

The rules line is always available. An optional model reply replaces it only
when the grounding check accepts every number and claim. A rejected model
reply falls back to the rules line. Nothing in this module writes BOX or
STAY_OUT.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from telemetry.engineer_v2.grounding import validate
from telemetry.engineer_v2.intent import classify
from telemetry.engineer_v2.providers import NO_DATA, OptionalLlmProvider, render_rules
from telemetry.engineer_v2.radio_port import TALKBACK_PRIORITY, MemoryRadioPort, RadioPort
from telemetry.engineer_v2.snapshot import RaceSnapshot


@dataclass(frozen=True)
class Reply:
    text: str
    intent: str
    topic: str
    provider: str
    grounding: str
    grounding_reason: Optional[str]
    pit_call_issued: bool
    phase5_action: Optional[str]
    synthetic: bool
    utterance_priority: int

    def public(self) -> dict[str, object]:
        return {
            "text": self.text,
            "engineer": self.text,
            "intent": self.intent,
            "topic": self.topic,
            "provider": self.provider,
            "grounding": self.grounding,
            "grounding_reason": self.grounding_reason,
            "pit_call_issued": False,
            "phase5_action": self.phase5_action,
            "synthetic": self.synthetic,
            "utterance_priority": self.utterance_priority,
        }


def ask(
    question: str,
    snapshot: RaceSnapshot,
    *,
    llm: Optional[OptionalLlmProvider] = None,
    radio: Optional[RadioPort] = None,
) -> Reply:
    intent, topic = classify(question)
    rules_text = render_rules(snapshot, intent, topic)
    rules_ok, rules_reason = validate(rules_text, snapshot)
    if not rules_ok:
        rules_text = NO_DATA
        rules_reason = rules_reason or "rules_rejected"
    text = rules_text
    provider = "rules"
    grounding = "rules"
    reason = None if rules_ok else rules_reason
    model = llm if llm is not None else OptionalLlmProvider()
    if model.enabled():
        raw = ""
        try:
            raw = " ".join(model.complete(question, snapshot, intent, topic).split())
        except Exception:
            raw = ""
        passed, why = validate(raw, snapshot)
        if raw and passed:
            text = raw
            provider = "llm"
            grounding = "accepted"
            reason = None
        else:
            grounding = "fallback"
            reason = why or "llm_failed"
            text = rules_text
    port = radio if radio is not None else MemoryRadioPort()
    uttered = port.submit_utterance(TALKBACK_PRIORITY, topic, text)
    action = snapshot.phase5_decision.value if snapshot.phase5_decision.fresh else None
    if action not in ("BOX", "STAY_OUT"):
        action = None
    return Reply(
        text=uttered.text,
        intent=intent,
        topic=topic,
        provider=provider,
        grounding=grounding,
        grounding_reason=reason,
        pit_call_issued=False,
        phase5_action=action if isinstance(action, str) else None,
        synthetic=snapshot.synthetic,
        utterance_priority=uttered.priority,
    )
