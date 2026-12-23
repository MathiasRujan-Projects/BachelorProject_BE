"""OpenAI tool parameter schemas for race-field tools (merged into orchestrator definitions)."""
from __future__ import annotations

from typing import Any

RACE_TOOL_PARAMETERS: dict[str, dict[str, Any]] = {
    "get_gap": {
        "type": "object",
        "properties": {
            "to": {
                "type": "string",
                "enum": ["leader", "ahead", "behind", "driver"],
            },
            "query": {"type": "string"},
        },
        "required": ["to"],
        "additionalProperties": False,
    },
    "get_driver": {
        "type": "object",
        "properties": {"query": {"type": "string"}},
        "required": ["query"],
        "additionalProperties": False,
    },
    "get_gap_trend": {
        "type": "object",
        "properties": {
            "target": {"type": "string", "enum": ["ahead", "behind"]},
            "laps": {"type": "integer"},
        },
        "required": ["target"],
        "additionalProperties": False,
    },
    "get_target_lap_time": {
        "type": "object",
        "properties": {
            "query": {"type": "string"},
            "target": {"type": "string"},
            "laps_remaining": {"type": "integer"},
        },
        "required": ["query"],
        "additionalProperties": False,
    },
    "get_player_lap_history": {
        "type": "object",
        "properties": {
            "mode": {"type": "string", "enum": ["last", "compare_last_three", "best"]},
            "count": {"type": "integer"},
        },
        "required": [],
        "additionalProperties": False,
    },
    "compare_lap_times": {
        "type": "object",
        "properties": {
            "query": {"type": "string"},
            "mode": {"type": "string", "enum": ["last", "best"]},
        },
        "required": [],
        "additionalProperties": False,
    },
    "evaluate_rejoin": {
        "type": "object",
        "properties": {
            "pit_lap_mode": {"type": "string", "enum": ["now", "next"]},
            "pit_lap": {"type": "integer"},
        },
        "required": [],
        "additionalProperties": False,
    },
}