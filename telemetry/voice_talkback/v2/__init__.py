"""V2 conversational scaffold.

The spoken answer still comes from the grounded V1 query. This package adds
the request contract and read-only tool reports around that answer.
"""

from telemetry.voice_talkback.v2.orchestrator import ENTRY_POINT, answer_v2

__all__ = ["ENTRY_POINT", "answer_v2"]
