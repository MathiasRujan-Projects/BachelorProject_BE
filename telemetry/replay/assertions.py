"""Assertion plugins for a replay report.

Importing this module registers the checks with ``contract.register_assertion``.
Each check reads the report and the scenario. It does not open a socket or a
database. Severities are ``fail``, ``warn`` and ``info``.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from telemetry.decision_replay import assert_unique_lap_decisions
from telemetry.live_race_engineer import LAP_RECORD_WAIT_POLLS
from telemetry.radio_delivery import library_voice_id, system_tts_allowed
from telemetry.replay.contract import (
    SEVERITY_FAIL,
    SEVERITY_INFO,
    SEVERITY_WARN,
    AssertionResult,
    ReplayContractError,
    ReplayReport,
    Scenario,
    register_assertion,
)

_DELIVERED = frozenset({"queued", "played", "completed", "started"})
_PLAYBACK = _DELIVERED
_PIT_ACTIONS = frozenset({"BOX", "STAY_OUT"})


def _result(name: str, passed: bool, detail: str, severity: str) -> AssertionResult:
    return AssertionResult(name=name, passed=passed, detail=detail, severity=severity)


def _param(params: dict[str, Any], scenario: Scenario, key: str, default: Any = None) -> Any:
    if key in params:
        return params[key]
    return scenario.expected.get(key, default)


def _rows(report: ReplayReport, kind: str) -> list[dict[str, Any]]:
    return [row for row in report.session_transitions if row.get("kind") == kind]


@register_assertion("no_duplicate_lap_processing")
def no_duplicate_lap_processing(
    report: ReplayReport, scenario: Scenario, **params: Any
) -> AssertionResult:
    """``(session_uid, lap)`` is decided once. Reuses ``assert_unique_lap_decisions``."""
    del params
    uid = 0 if scenario.session_uid is None else int(scenario.session_uid)
    keys = [(uid, lap.lap) for lap in report.laps_processed]
    laps = [lap.lap for lap in report.laps_processed]
    try:
        assert_unique_lap_decisions(keys)
    except AssertionError as exc:
        return _result("no_duplicate_lap_processing", False, str(exc), SEVERITY_FAIL)
    if len(laps) != len(set(laps)):
        return _result(
            "no_duplicate_lap_processing",
            False,
            f"duplicate lap numbers {laps}",
            SEVERITY_FAIL,
        )
    return _result(
        "no_duplicate_lap_processing",
        True,
        f"{len(laps)} lap decisions are unique",
        SEVERITY_INFO,
    )


@register_assertion("no_duplicate_radio_playback")
def no_duplicate_radio_playback(
    report: ReplayReport, scenario: Scenario, **params: Any
) -> AssertionResult:
    """The same event id is not played twice. A ``duplicate`` outcome was suppressed."""
    del scenario, params
    played = [event.event_id for event in report.radio_events if (event.outcome or "") in _PLAYBACK]
    seen: set[str] = set()
    repeated: list[str] = []
    for event_id in played:
        if event_id in seen and event_id not in repeated:
            repeated.append(event_id)
        seen.add(event_id)
    if repeated:
        return _result(
            "no_duplicate_radio_playback",
            False,
            f"played more than once: {repeated}",
            SEVERITY_FAIL,
        )
    logical: list[tuple[Any, Any]] = []
    logic_repeated: list[str] = []
    for row in report.session_transitions:
        if row.get("kind") != "radio_timing":
            continue
        outcome = str(row.get("outcome") or "").strip() or None
        if outcome not in _PLAYBACK:
            continue
        code = row.get("code")
        lap = row.get("lap")
        key = (code, lap)
        label = f"{code}@lap{lap}"
        if key in logical and label not in logic_repeated:
            logic_repeated.append(label)
        logical.append(key)
    if logic_repeated:
        return _result(
            "no_duplicate_radio_playback",
            False,
            f"same radio content played more than once: {logic_repeated}",
            SEVERITY_FAIL,
        )
    suppressed = sum(1 for event in report.radio_events if event.outcome == "duplicate")
    return _result(
        "no_duplicate_radio_playback",
        True,
        f"{len(played)} playbacks, {suppressed} suppressed repeats",
        SEVERITY_INFO,
    )


@register_assertion("voice_consistency")
def voice_consistency(report: ReplayReport, scenario: Scenario, **params: Any) -> AssertionResult:
    """No dynamic TTS outside the library voice, and no operating-system voice."""
    del scenario
    allowed = {library_voice_id()}
    extra = params.get("allowed_voice_ids")
    if isinstance(extra, list):
        allowed.update(str(item) for item in extra if isinstance(item, str) and item)
    if system_tts_allowed():
        return _result(
            "voice_consistency",
            False,
            "system TTS fallback is enabled",
            SEVERITY_FAIL,
        )
    bad: list[str] = []
    for event in report.radio_events:
        outcome = event.outcome or ""
        if outcome in {"system_tts", "pyttsx3", "sapi"} or outcome.startswith("system_tts"):
            bad.append(f"radio {event.event_id} outcome {outcome}")
    for row in list(report.talkback) + list(report.session_transitions):
        if row.get("system_tts") is True:
            bad.append("system_tts recorded on a replay row")
        if row.get("dynamic_tts") is True and str(row.get("voice_id") or "") not in allowed:
            bad.append(f"dynamic TTS voice {row.get('voice_id')!r} is not the library voice")
    if bad:
        return _result("voice_consistency", False, "; ".join(bad), SEVERITY_FAIL)
    return _result(
        "voice_consistency",
        True,
        "no system TTS and no dynamic TTS outside the library voice",
        SEVERITY_INFO,
    )


@register_assertion("no_blocked_orchestration")
def no_blocked_orchestration(
    report: ReplayReport, scenario: Scenario, **params: Any
) -> AssertionResult:
    """Every recorded tick stays inside the bound, and no lap waits past the poll budget."""
    del scenario
    bound = params.get("max_tick_ms", 5000)
    try:
        limit = float(bound)
    except (TypeError, ValueError):
        limit = 5000.0
    peak = report.latency_ms.max
    if peak is not None and peak > limit:
        return _result(
            "no_blocked_orchestration",
            False,
            f"tick latency {peak} ms exceeds {limit} ms",
            SEVERITY_FAIL,
        )
    for row in _rows(report, "lap_decision") + _rows(report, "lap_skipped"):
        waited = row.get("waited_polls") or 0
        try:
            polls = int(waited)
        except (TypeError, ValueError):
            polls = 0
        if polls > LAP_RECORD_WAIT_POLLS:
            return _result(
                "no_blocked_orchestration",
                False,
                f"lap {row.get('lap')} waited {polls} polls; budget is {LAP_RECORD_WAIT_POLLS}",
                SEVERITY_FAIL,
            )
    if peak is not None and peak > limit * 0.8:
        return _result(
            "no_blocked_orchestration",
            True,
            f"slowest tick {peak} ms is inside {limit} ms but above 80 percent",
            SEVERITY_WARN,
        )
    return _result(
        "no_blocked_orchestration",
        True,
        f"ticks inside {limit} ms and waits inside {LAP_RECORD_WAIT_POLLS} polls",
        SEVERITY_INFO,
    )


@register_assertion("no_unauthorized_promotion")
def no_unauthorized_promotion(
    report: ReplayReport, scenario: Scenario, **params: Any
) -> AssertionResult:
    """Phase 10 stays off, Phase 8 does not source an action, and BOX/STAY_OUT come from Phase 5."""
    del scenario, params
    for row in list(report.session_transitions) + list(report.talkback):
        if row.get("operational_promoted") is True:
            return _result(
                "no_unauthorized_promotion",
                False,
                "operational_promoted is true",
                SEVERITY_FAIL,
            )
        if row.get("phase8_action_source") is True:
            return _result(
                "no_unauthorized_promotion",
                False,
                f"phase 8 sourced an action on lap {row.get('lap')}",
                SEVERITY_FAIL,
            )
    for row in _rows(report, "lap_decision"):
        action = row.get("action")
        if action not in _PIT_ACTIONS:
            continue
        if row.get("source") != "phase5":
            return _result(
                "no_unauthorized_promotion",
                False,
                f"lap {row.get('lap')} action {action} source is {row.get('source')!r}, not phase5",
                SEVERITY_FAIL,
            )
        if action == "BOX" and row.get("phase5_call") != "BOX":
            return _result(
                "no_unauthorized_promotion",
                False,
                f"lap {row.get('lap')} BOX is not a Phase 5 BOX call",
                SEVERITY_FAIL,
            )
    return _result(
        "no_unauthorized_promotion",
        True,
        "Phase 10 is not promoted, Phase 8 sourced no action, BOX traces to Phase 5",
        SEVERITY_INFO,
    )


@register_assertion("no_duplicate_session_creation")
def no_duplicate_session_creation(
    report: ReplayReport, scenario: Scenario, **params: Any
) -> AssertionResult:
    """One session uid is created once. A repeated session packet does not add another."""
    del scenario, params
    created: list[str] = []
    counts: list[int] = []
    for row in _rows(report, "lifecycle"):
        if row.get("created") is True:
            created.append(str(row.get("session_uid")))
        count = row.get("session_count")
        if isinstance(count, int):
            counts.append(count)
    if len(created) != len(set(created)):
        return _result(
            "no_duplicate_session_creation",
            False,
            f"session created more than once: {created}",
            SEVERITY_FAIL,
        )
    distinct = len(set(created))
    if counts and max(counts) > distinct:
        return _result(
            "no_duplicate_session_creation",
            False,
            f"session_count {max(counts)} exceeds created sessions {distinct}",
            SEVERITY_FAIL,
        )
    return _result(
        "no_duplicate_session_creation",
        True,
        f"{distinct} session creation(s)",
        SEVERITY_INFO,
    )


@register_assertion("no_unexpected_exceptions")
def no_unexpected_exceptions(
    report: ReplayReport, scenario: Scenario, **params: Any
) -> AssertionResult:
    """Recorded failures fail the check. A skip note is not an exception."""
    del scenario, params
    failures = [
        row
        for row in report.exceptions
        if row.get("kind", "exception") == "exception"
    ]
    if failures:
        detail = "; ".join(
            f"{row.get('type')}: {row.get('message')}" for row in failures[:5]
        )
        return _result("no_unexpected_exceptions", False, detail, SEVERITY_FAIL)
    return _result("no_unexpected_exceptions", True, "no exceptions", SEVERITY_INFO)


@register_assertion("critical_messages_delivered")
def critical_messages_delivered(
    report: ReplayReport, scenario: Scenario, **params: Any
) -> AssertionResult:
    """BOX, safety car and red flag each reach the feed once when the scenario requires them."""
    required = _param(params, scenario, "critical_codes")
    if not isinstance(required, list) or not required:
        return _result(
            "critical_messages_delivered",
            True,
            "no critical conditions in this scenario",
            SEVERITY_INFO,
        )
    problems: list[str] = []
    for code in required:
        label = str(code)
        count = sum(
            1
            for event in report.radio_events
            if event.code == label and (event.outcome or "") in _DELIVERED
        )
        if count != 1:
            problems.append(f"{label} delivered {count} times")
    if problems:
        return _result(
            "critical_messages_delivered",
            False,
            "; ".join(problems),
            SEVERITY_FAIL,
        )
    return _result(
        "critical_messages_delivered",
        True,
        "critical codes reached the feed once: " + ", ".join(str(c) for c in required),
        SEVERITY_INFO,
    )


@register_assertion("expected_laps")
def expected_laps(report: ReplayReport, scenario: Scenario, **params: Any) -> AssertionResult:
    """Decided laps and skipped laps match the scenario lists."""
    decided = _param(params, scenario, "decided_laps")
    skipped = _param(params, scenario, "skipped_laps")
    if decided is None and skipped is None:
        return _result("expected_laps", True, "no lap list on this scenario", SEVERITY_INFO)
    got = [lap.lap for lap in report.laps_processed]
    got_skipped = [int(row["lap"]) for row in _rows(report, "lap_skipped") if "lap" in row]
    problems: list[str] = []
    if isinstance(decided, list) and [int(n) for n in decided] != got:
        problems.append(f"decided {got} != {list(decided)}")
    if isinstance(skipped, list) and [int(n) for n in skipped] != got_skipped:
        problems.append(f"skipped {got_skipped} != {list(skipped)}")
    if problems:
        return _result("expected_laps", False, "; ".join(problems), SEVERITY_FAIL)
    return _result("expected_laps", True, f"decided {got}", SEVERITY_INFO)


@register_assertion("expected_actions")
def expected_actions(report: ReplayReport, scenario: Scenario, **params: Any) -> AssertionResult:
    """BOX laps match the scenario. Other laps are not BOX."""
    box = _param(params, scenario, "box_laps")
    if not isinstance(box, list):
        return _result("expected_actions", True, "no BOX list on this scenario", SEVERITY_INFO)
    got = [lap.lap for lap in report.laps_processed if lap.action == "BOX"]
    wanted = [int(n) for n in box]
    if got != wanted:
        return _result(
            "expected_actions",
            False,
            f"BOX laps {got} != {wanted}",
            SEVERITY_FAIL,
        )
    return _result("expected_actions", True, f"BOX laps {got}", SEVERITY_INFO)


@register_assertion("red_flag_recovery")
def red_flag_recovery(report: ReplayReport, scenario: Scenario, **params: Any) -> AssertionResult:
    """The interrupted lap is not decided, racing resumes, and the flag does not repeat a BOX."""
    spec = params.get("red_flag")
    if not isinstance(spec, dict):
        spec = scenario.expected.get("red_flag")
    if not isinstance(spec, dict):
        return _result(
            "red_flag_recovery",
            True,
            "this scenario has no red-flag recovery contract",
            SEVERITY_INFO,
        )
    try:
        interrupted = int(spec["interrupted_lap"])
        resume = int(spec["resume_lap"])
    except (KeyError, TypeError, ValueError):
        return _result(
            "red_flag_recovery",
            False,
            "red_flag spec needs interrupted_lap and resume_lap",
            SEVERITY_FAIL,
        )
    decided = {lap.lap for lap in report.laps_processed}
    hole = [lap for lap in range(interrupted, resume) if lap in decided]
    if hole:
        return _result(
            "red_flag_recovery",
            False,
            f"decided laps inside the red-flag hole: {hole}",
            SEVERITY_FAIL,
        )
    if resume not in decided:
        return _result(
            "red_flag_recovery",
            False,
            f"resume lap {resume} was not decided",
            SEVERITY_FAIL,
        )
    allowed = spec.get("box_after") if isinstance(spec.get("box_after"), list) else []
    boxes = [lap.lap for lap in report.laps_processed if lap.action == "BOX" and lap.lap >= resume]
    if boxes != [int(n) for n in allowed]:
        return _result(
            "red_flag_recovery",
            False,
            f"BOX after resume {boxes} != {list(allowed)}",
            SEVERITY_FAIL,
        )
    return _result(
        "red_flag_recovery",
        True,
        f"hole {interrupted}-{resume - 1} was not decided; racing resumed at {resume}",
        SEVERITY_INFO,
    )


@register_assertion("repeated_box_without_pit")
def repeated_box_without_pit(
    report: ReplayReport, scenario: Scenario, **params: Any
) -> AssertionResult:
    """Warn when BOX is held on more than N consecutive laps and none of them is a pit.

    A pit lap ends the streak. One decision per lap is not a duplicate. The
    warning is the long hold itself. Feed rows with code ``box`` are counted
    in the detail so a repeated decision can be told apart from repeated radio.
    """
    raw_limit = _param(params, scenario, "max_consecutive_box", 3)
    try:
        limit = int(raw_limit)
    except (TypeError, ValueError):
        limit = 3
    rows = sorted(_rows(report, "lap_decision"), key=lambda row: int(row.get("lap") or 0))
    streaks: list[list[int]] = []
    current: list[int] = []
    previous: int | None = None
    for row in rows:
        try:
            lap = int(row["lap"])
        except (KeyError, TypeError, ValueError):
            continue
        is_box = row.get("action") == "BOX" and row.get("pit_this_lap") is not True
        follows = previous is not None and lap == previous + 1
        if is_box and (not current or follows):
            current.append(lap)
        else:
            if current:
                streaks.append(current)
            current = [lap] if is_box else []
        previous = lap
    if current:
        streaks.append(current)
    long = [streak for streak in streaks if len(streak) > limit]
    delivered = sum(
        1
        for event in report.radio_events
        if event.code == "box" and (event.outcome or "") in _DELIVERED
    )
    if long:
        spans = ", ".join(f"{streak[0]}-{streak[-1]} ({len(streak)} laps)" for streak in long)
        return _result(
            "repeated_box_without_pit",
            True,
            (
                f"BOX held for more than {limit} consecutive laps without a pit: {spans}. "
                f"Feed messages with code box: {delivered}."
            ),
            SEVERITY_WARN,
        )
    return _result(
        "repeated_box_without_pit",
        True,
        f"no BOX streak longer than {limit} without a pit. Feed messages with code box: {delivered}.",
        SEVERITY_INFO,
    )


@register_assertion("talkback_isolation")
def talkback_isolation(report: ReplayReport, scenario: Scenario, **params: Any) -> AssertionResult:
    """Talkback stays at priority 20 and never becomes a pit action."""
    del scenario, params
    rows = [
        row
        for row in report.talkback
        if row.get("kind") == "talkback" or row.get("label") == "simulated interaction"
    ]
    if not rows:
        return _result("talkback_isolation", True, "no talkback in this scenario", SEVERITY_INFO)
    for row in rows:
        try:
            priority = int(row.get("priority"))
        except (TypeError, ValueError):
            priority = -1
        if priority != 20:
            return _result(
                "talkback_isolation",
                False,
                f"talkback priority {row.get('priority')!r} is not 20",
                SEVERITY_FAIL,
            )
        if row.get("pit_action") is True or str(row.get("action") or "") in _PIT_ACTIONS:
            return _result(
                "talkback_isolation",
                False,
                "talkback issued a pit action",
                SEVERITY_FAIL,
            )
    return _result(
        "talkback_isolation",
        True,
        f"{len(rows)} talkback turn(s) at priority 20",
        SEVERITY_INFO,
    )


_SPEED_IGNORE_KINDS = frozenset({"speed", "radio_timing"})
_SPEED_IGNORE_KEYS = frozenset({"latency_ms", "t_session", "t_replay", "duration_s", "started_unix_ns"})


def invariant_snapshot(report: ReplayReport) -> dict[str, Any]:
    """Decisions, radio, talkback and transitions, without latency or timing."""
    transitions = []
    for row in report.session_transitions:
        if row.get("kind") in _SPEED_IGNORE_KINDS:
            continue
        transitions.append({key: value for key, value in row.items() if key not in _SPEED_IGNORE_KEYS})
    return {
        "decisions": [lap.to_dict() for lap in report.laps_processed],
        "radio": [event.to_dict() for event in report.radio_events],
        "talkback": [dict(row) for row in report.talkback],
        "transitions": transitions,
        "packets_parsed": report.packets_parsed,
        "unknown_packet_ids": list(report.unknown_packet_ids),
    }


@register_assertion("speed_invariance")
def speed_invariance(report: ReplayReport, scenario: Scenario, **params: Any) -> AssertionResult:
    """Fail when two runs disagree on decisions, radio, talkback or transitions.

    Latency and timing rows are ignored. The other report is a JSON path in
    ``other_report``.
    """
    del scenario
    path = params.get("other_report")
    if not isinstance(path, str) or path == "":
        return _result(
            "speed_invariance",
            False,
            "other_report path is required",
            SEVERITY_FAIL,
        )
    try:
        other = ReplayReport.from_json(Path(path).read_text(encoding="utf-8"))
    except (OSError, ReplayContractError) as exc:
        return _result("speed_invariance", False, f"could not read other report: {exc}", SEVERITY_FAIL)
    left = invariant_snapshot(report)
    right = invariant_snapshot(other)
    if left != right:
        return _result(
            "speed_invariance",
            False,
            "decision, radio, talkback, or transition output differs across speeds",
            SEVERITY_FAIL,
        )
    return _result(
        "speed_invariance",
        True,
        "decisions, radio, talkback and transitions match; latency and timing ignored",
        SEVERITY_INFO,
    )
