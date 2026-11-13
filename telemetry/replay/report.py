"""Diff two replay reports and print the classification.

``compare`` omits equal fields. Each remaining difference is classified with
``contract.classify_change``. An expectations allowlist is a list of exact
dotted paths. The returned dict is ``contract.compare_result``.
"""
from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any, Sequence

from telemetry.replay.contract import (
    CLASS_REGRESSION,
    ReplayContractError,
    ReplayReport,
    classify_change,
    compare_result,
)

_CRITICAL_RADIO = frozenset(
    {"box", "track:red_flag", "track:sc_deployed", "track:vsc_deployed"}
)


def load_expectations(path: str | Path) -> list[str]:
    """Read an allowlist. A JSON list, or an object with a ``paths`` list."""
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(payload, list):
        paths = payload
    elif isinstance(payload, dict) and isinstance(payload.get("paths"), list):
        paths = payload["paths"]
    else:
        raise ReplayContractError("expectations file needs a list or an object with paths")
    return [str(item) for item in paths]


def comparable(report: ReplayReport) -> dict[str, Any]:
    """Report JSON with timestamps, duration, code sha and latency removed.

    Those fields change between runs. The remaining document is what a
    determinism check and a versioned baseline compare.
    """
    data = report.to_dict()
    data["started_unix_ns"] = 0
    data["duration_s"] = 0.0
    data["code_sha"] = None
    data["latency_ms"] = {
        "count": 0,
        "min": None,
        "max": None,
        "mean": None,
        "p50": None,
        "p95": None,
    }
    return data


def _actions(report: ReplayReport) -> dict[int, str | None]:
    return {lap.lap: lap.action for lap in report.laps_processed}


def _frequency(report: ReplayReport) -> Counter[str]:
    counts: Counter[str] = Counter()
    for event in report.radio_events:
        if event.outcome == "duplicate":
            continue
        counts[event.code or "none"] += 1
    return counts


def _timing(report: ReplayReport) -> dict[str, list[dict[str, Any]]]:
    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in report.session_transitions:
        if row.get("kind") != "radio_timing":
            continue
        code = str(row.get("code") or "none")
        grouped.setdefault(code, []).append(
            {"lap": row.get("lap"), "t_session": row.get("t_session")}
        )
    return grouped


def _lifecycle(report: ReplayReport) -> list[dict[str, Any]]:
    rows = []
    for row in report.session_transitions:
        if row.get("kind") != "lifecycle":
            continue
        rows.append(
            {
                "from": row.get("from"),
                "to": row.get("to"),
                "created": row.get("created"),
                "session_uid": row.get("session_uid"),
                "session_count": row.get("session_count"),
                "reason": row.get("reason"),
            }
        )
    return rows


def _exception_summary(report: ReplayReport) -> list[dict[str, Any]]:
    return [
        {"type": row.get("type"), "message": row.get("message")}
        for row in report.exceptions
        if row.get("kind", "exception") == "exception"
    ]


def _assertion_flags(report: ReplayReport) -> dict[str, bool]:
    return {item.name: item.passed for item in report.assertions}


def _change(
    path: str,
    baseline: Any,
    new: Any,
    *,
    worse: bool,
    expectations: Sequence[str] | None,
) -> dict[str, Any]:
    return {
        "path": path,
        "classification": classify_change(path, worse=worse, expectations=expectations),
        "baseline": baseline,
        "new": new,
    }


def compare(
    baseline: ReplayReport,
    new: ReplayReport,
    expectations: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Diff strategy, radio, timing, sessions, failures and performance.

    Prints a text summary, a markdown summary and the JSON document.
    """
    if not isinstance(baseline, ReplayReport) or not isinstance(new, ReplayReport):
        raise ReplayContractError("compare requires two ReplayReport values")
    if baseline.scenario_id != new.scenario_id:
        raise ReplayContractError("compare requires the same scenario_id")
    changes: list[dict[str, Any]] = []

    before_actions = _actions(baseline)
    after_actions = _actions(new)
    for lap in sorted(set(before_actions) | set(after_actions)):
        old = before_actions.get(lap)
        current = after_actions.get(lap)
        if old == current:
            continue
        worse = old == "BOX" or current == "BOX"
        changes.append(
            _change(
                f"laps.{lap}.action",
                old,
                current,
                worse=worse,
                expectations=expectations,
            )
        )

    before_freq = _frequency(baseline)
    after_freq = _frequency(new)
    for code in sorted(set(before_freq) | set(after_freq)):
        old = int(before_freq.get(code, 0))
        current = int(after_freq.get(code, 0))
        if old == current:
            continue
        changes.append(
            _change(
                f"radio_frequency.{code}",
                old,
                current,
                worse=current > old,
                expectations=expectations,
            )
        )

    before_timing = _timing(baseline)
    after_timing = _timing(new)
    for code in sorted(set(before_timing) | set(after_timing)):
        old = before_timing.get(code, [])
        current = after_timing.get(code, [])
        if old == current:
            continue
        changes.append(
            _change(
                f"radio_timing.{code}",
                old,
                current,
                worse=code in _CRITICAL_RADIO,
                expectations=expectations,
            )
        )

    old_life = _lifecycle(baseline)
    new_life = _lifecycle(new)
    if old_life != new_life:
        old_created = [row for row in old_life if row.get("created") is True]
        new_created = [row for row in new_life if row.get("created") is True]
        changes.append(
            _change(
                "session_transitions",
                old_life,
                new_life,
                worse=len(new_created) > len(old_created),
                expectations=expectations,
            )
        )

    old_errors = _exception_summary(baseline)
    new_errors = _exception_summary(new)
    if old_errors != new_errors:
        changes.append(
            _change(
                "exceptions",
                old_errors,
                new_errors,
                worse=len(new_errors) > len(old_errors),
                expectations=expectations,
            )
        )

    old_flags = _assertion_flags(baseline)
    new_flags = _assertion_flags(new)
    for name in sorted(set(old_flags) | set(new_flags)):
        old = old_flags.get(name)
        current = new_flags.get(name)
        if old == current:
            continue
        changes.append(
            _change(
                f"assertions.{name}.passed",
                old,
                current,
                worse=old is True and current is not True,
                expectations=expectations,
            )
        )

    for key in ("p50", "p95"):
        old = getattr(baseline.latency_ms, key)
        current = getattr(new.latency_ms, key)
        if old == current:
            continue
        worse = (
            isinstance(old, (int, float))
            and isinstance(current, (int, float))
            and current > old
        )
        changes.append(
            _change(
                f"latency_ms.{key}",
                old,
                current,
                worse=worse,
                expectations=expectations,
            )
        )

    if baseline.queue_backlog_max != new.queue_backlog_max:
        changes.append(
            _change(
                "queue_backlog_max",
                baseline.queue_backlog_max,
                new.queue_backlog_max,
                worse=new.queue_backlog_max > baseline.queue_backlog_max,
                expectations=expectations,
            )
        )

    result = compare_result(baseline.scenario_id, changes)
    text = format_text(result)
    markdown = format_markdown(result)
    print(text)
    print(markdown)
    print(json.dumps(result, indent=2, sort_keys=True))
    return result


def format_text(result: dict[str, Any]) -> str:
    """One plain-text summary."""
    lines = [
        f"scenario {result['scenario_id']}",
        f"changes {len(result['changes'])}",
    ]
    for kind in ("regression", "unexpected_difference", "expected_improvement"):
        paths = result.get(kind) or []
        if paths:
            lines.append(f"{kind}: {', '.join(paths)}")
    if not result["changes"]:
        lines.append("no differences")
    for change in result["changes"]:
        lines.append(
            f"- {change['classification']} {change['path']}: {change['baseline']!r} -> {change['new']!r}"
        )
    return "\n".join(lines)


def format_markdown(result: dict[str, Any]) -> str:
    """One markdown summary."""
    lines = [
        f"# Replay compare {result['scenario_id']}",
        "",
        f"- regressions: {len(result['regression'])}",
        f"- unexpected: {len(result['unexpected_difference'])}",
        f"- expected improvements: {len(result['expected_improvement'])}",
        "",
        "| class | path | baseline | new |",
        "| --- | --- | --- | --- |",
    ]
    if not result["changes"]:
        lines.append("| | | no differences | |")
    for change in result["changes"]:
        lines.append(
            "| {classification} | `{path}` | `{baseline}` | `{new}` |".format(
                classification=change["classification"],
                path=change["path"],
                baseline=json.dumps(change["baseline"], sort_keys=True),
                new=json.dumps(change["new"], sort_keys=True),
            )
        )
    return "\n".join(lines)


def regression_count(result: dict[str, Any]) -> int:
    """How many changes were classified as regressions."""
    return len(result.get(CLASS_REGRESSION) or [])
