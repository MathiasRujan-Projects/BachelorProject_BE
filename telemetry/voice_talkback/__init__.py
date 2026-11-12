"""Push-to-talk race engineer.

This package is a separate process from UDP ingestion and from the completed-lap
strategy loop. It reads the race brief, live telemetry, and shadow files. It
does not choose BOX or STAY_OUT.
"""

from telemetry.voice_talkback.query import answer_text

__all__ = ["answer_text"]
