"""Labels already used by the UDP decoder and the weather snapshot.

Spoken names are copied here so this package does not import the pit-window
radio module (that file is owned by another change) or the database analytics
module. Unknown codes stay unnamed.
"""

from __future__ import annotations

from typing import Optional

# telemetry/pit_window_radio.py VISUAL_TYRE — game visual compound codes.
VISUAL_TYRE = {
    16: "softs",
    17: "mediums",
    18: "hards",
    7: "inters",
    8: "wets",
}

# telemetry/feature_validator.py COMPOUND_NAMES — actual compound codes.
ACTUAL_COMPOUND = {
    7: "Intermediate",
    8: "Wet",
    16: "C5",
    17: "C4",
    18: "C3",
    19: "C2",
    20: "C1",
    21: "C0",
    22: "C6",
}

# telemetry/analytics_db.py SESSION_TYPE_NAMES — the race-relevant subset plus
# the full 2026 map, so a practice code is named rather than guessed.
SESSION_TYPE_NAMES = {
    0: "Unknown",
    1: "Practice 1",
    2: "Practice 2",
    3: "Practice 3",
    4: "Short practice",
    5: "Q1",
    6: "Q2",
    7: "Q3",
    8: "Short quali",
    9: "One-shot quali",
    10: "Sprint shootout 1",
    11: "Sprint shootout 2",
    12: "Sprint shootout 3",
    13: "Short sprint shootout",
    14: "One-shot sprint shootout",
    15: "Race",
    16: "Race 2",
    17: "Race 3",
    18: "Time trial",
}

# PacketSessionData m_safetyCarStatus, matching telemetry/track_status.py.
SAFETY_CAR_STATUS = {
    0: "green",
    1: "sc",
    2: "vsc",
    3: "formation",
}

LIFECYCLE_PHASES = frozenset(
    {
        "idle",
        "pre_race_provisional",
        "live_confirmed",
        "mismatch",
        "ended",
        "interrupted",
    }
)

PIT_CALLS = frozenset({"BOX", "STAY_OUT"})


def compound_label(visual: object, actual: object) -> Optional[str]:
    """Visual name when the game sent one, otherwise the actual compound name."""
    visual_name = _mapped(visual, VISUAL_TYRE)
    if visual_name:
        return visual_name
    return _mapped(actual, ACTUAL_COMPOUND)


def _mapped(code: object, table: dict) -> Optional[str]:
    try:
        number = int(code)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    if number == 0:
        return None
    return table.get(number)
