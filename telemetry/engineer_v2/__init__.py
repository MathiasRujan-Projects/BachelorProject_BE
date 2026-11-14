"""Race Engineer V2 conversation layer.

A driver question is answered from a read-only snapshot. Phase 5 remains the
only BOX / STAY_OUT authority. This package does not simulate a stint, write
the race brief, or play audio.

Radio arbitration lives in a separate module. This layer only submits a line
through ``submit_utterance(priority, topic, text)``.
"""

from telemetry.engineer_v2.conversation import ask
from telemetry.engineer_v2.snapshot import build_from_fixture_lap, build_from_live

__all__ = ["ask", "build_from_fixture_lap", "build_from_live"]
