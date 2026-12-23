"""V2 conversational scaffold.

The spoken answer still comes from the grounded V1 query. This package adds
the request contract and read-only tool reports around that answer. Tool
reports do not write a pit call. See ``contract.PIPELINE`` for the path from
push-to-talk to the speakers.

The orchestrator is loaded on first use so importing the contract does not
pull the dispatcher back in while that module is still starting.
"""

from telemetry.voice_talkback.v2.contract import PIPELINE, TALKBACK_KIND, TALKBACK_PRIORITY

__all__ = ["ENTRY_POINT", "PIPELINE", "TALKBACK_KIND", "TALKBACK_PRIORITY", "answer_v2"]


def __getattr__(name: str):
    if name in ("ENTRY_POINT", "answer_v2"):
        from telemetry.voice_talkback.v2.orchestrator import ENTRY_POINT, answer_v2

        return {"ENTRY_POINT": ENTRY_POINT, "answer_v2": answer_v2}[name]
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
