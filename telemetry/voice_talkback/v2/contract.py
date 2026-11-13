"""Request and tool shapes for one V2 turn.

Values are copies of fields already on the race context. Nothing here writes
a pit call or a database row.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional


@dataclass
class DriverRequest:
    text: str
    session_uid: Optional[str]
    source: str
    turn_id: str
    previous_intent: Optional[str] = None

    def public(self) -> dict[str, Any]:
        return {
            "text": self.text,
            "session_uid": self.session_uid,
            "source": self.source,
            "turn_id": self.turn_id,
            "previous_intent": self.previous_intent,
        }


@dataclass
class ToolReport:
    name: str
    available: bool
    source: str
    session_uid: Optional[str]
    basis: dict[str, Any] = field(default_factory=dict)
    result: dict[str, Any] = field(default_factory=dict)
    error: Optional[str] = None

    def public(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "available": self.available,
            "source": self.source,
            "session_uid": self.session_uid,
            "basis": self.basis,
            "result": self.result,
            "error": self.error,
        }
