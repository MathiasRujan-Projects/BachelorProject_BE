"""SYNTHETIC ADAPTER — RECONSTRUCTED UDP.

This module does not replay captured game traffic. It builds header-valid
F1 2025 and F1 2026 datagrams for the player car from stored processed rows
(session / session_condition, race_state / lap, and RDFL or SCAR events) and
writes a ``.f1udp`` file.

The metadata ``fidelity`` is ``reconstructed_udp`` and ``synthetic`` is true.
The notes name this label, list the packet families that are not built, and
state that missing numeric fields are stored as zero. Nothing here is a live
capture. Replaying the file is not evidence of live gameplay.

Packets are packed with ``telemetry.parser`` header, layout, and session
offsets so ``parse_f1_packet`` reads the same values back. Fields that are
absent from the input are left zero. This module does not invent weather,
laps, positions, or events.

An ``export_db`` directory, or its ``processed.jsonl``, is accepted together
with ``schema.json``. Those per-table rows are mapped onto the same input
shape. ``require_columns`` fails if a column this adapter reads is absent
from the schema. The written capture stays ``RECONSTRUCTED_UDP``.
"""
from __future__ import annotations

import json
import math
import struct
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

from telemetry.parser import (
    HEADER_FORMAT,
    LAYOUT_2025,
    LAYOUT_2026,
    MARSHAL_ZONE_SIZE,
    MARSHAL_ZONES_MAX,
    PACKET_FORMAT_2026,
    PACKET_HEADER_SIZE,
    PACKET_ID_EVENT,
    PACKET_ID_LAP_DATA,
    PACKET_ID_SESSION,
    SESSION_2026_FORECAST_ACCURACY,
    SESSION_2026_FORECAST_SAMPLES,
    SESSION_2026_NUM_FORECAST,
    SESSION_2026_NUM_RED_FLAG_PERIODS,
    SESSION_2026_NUM_SC_PERIODS,
    SESSION_2026_NUM_VSC_PERIODS,
    SESSION_2026_PIT_REJOIN_POSITION,
    SESSION_2026_PIT_SPEED_LIMIT,
    SESSION_2026_PIT_WINDOW_IDEAL,
    SESSION_2026_PIT_WINDOW_LATEST,
    SESSION_2026_SECTOR2_START,
    SESSION_2026_SIZE,
    TRACK_ID_TO_NAME,
    UdpLayout,
    WEATHER_FORECAST_MAX,
    WEATHER_FORECAST_SAMPLE_SIZE,
)
from telemetry.replay.contract import (
    Fidelity,
    CaptureMetadata,
    CaptureRecord,
    read_packet_id,
    write_header,
    write_record,
)
from telemetry.replay.export_db import (
    PROCESSED_FILENAME,
    SCHEMA_FILENAME,
    TABLES_DIRNAME,
    read_export_records,
    ExportError,
    require_columns,
)

# F1 25 PacketSessionData size used by the production parser tests. Sector
# starts are the last 8 bytes. The 2026 size and the field offsets below come
# from telemetry.parser.
_SESSION_2025_SIZE = 753

# PacketSessionData zone block, the same literals ``_parse_session`` uses.
_NUM_MARSHAL_ZONES_OFFSET = 18
_MARSHAL_ZONES_OFFSET = 19

# LapData offsets inside one car, the same literals ``_parse_lap_data`` uses.
_LAP_LAST_MS = 0
_LAP_CURRENT_MS = 4
_LAP_SECTOR1_MS = 8
_LAP_SECTOR1_MIN = 10
_LAP_SECTOR2_MS = 11
_LAP_SECTOR2_MIN = 13
_LAP_DELTA_FRONT_MS = 14
_LAP_DELTA_FRONT_MIN = 16
_LAP_DELTA_LEADER_MS = 17
_LAP_DELTA_LEADER_MIN = 19
_LAP_DISTANCE = 20
_LAP_TOTAL_DISTANCE = 24
_LAP_SAFETY_CAR_DELTA = 28
_LAP_POSITION = 32
_LAP_CURRENT_LAP = 33
_LAP_PIT_STATUS = 34
_LAP_NUM_PIT_STOPS = 35
_LAP_SECTOR = 36
_LAP_INVALID = 37
_LAP_PENALTIES = 38
_LAP_WARNINGS = 39
_LAP_DRIVE_THROUGH = 41
_LAP_STOP_GO = 42
_LAP_GRID = 43
_LAP_DRIVER_STATUS = 44
_LAP_RESULT_STATUS = 45
_LAP_PIT_LANE_ACTIVE = 46
_LAP_PIT_LANE_MS = 47
_LAP_PIT_STOP_MS = 49
_LAP_PIT_SERVE_PEN = 51
_LAP_SPEED_TRAP = 52

_EVENT_CODE_SIZE = 4
_EVENT_DETAIL_SIZE = 12
_SUPPORTED_EVENTS = frozenset({"RDFL", "SCAR", "LGOT", "SEND", "CHQF"})
_WIRE_UID_MOD = 1 << 64

# Columns this adapter reads. Names come from schema.json; a missing name fails.
_EXPORT_REQUIRED: dict[str, tuple[str, ...]] = {
    "session": ("session_uid", "track_id", "session_type", "total_laps_configured"),
    "race_state": ("session_uid", "session_time", "frame_id", "vehicle_idx", "lap_number"),
    "session_event": ("session_uid", "session_time", "frame_id", "event_type"),
}
_EXPORT_KIND = {
    "session": "session",
    "race_state": "race_state",
    "session_event": "event",
}

OMITTED_PACKET_FAMILIES: tuple[str, ...] = (
    "motion(0)",
    "participants(4)",
    "car setups(5)",
    "car telemetry(6)",
    "car status(7)",
    "final classification(8)",
    "car damage(10)",
    "session history(11)",
    "tyre sets(12)",
    "motion ex(13)",
    "lap positions(15)",
    "car telemetry 2(16)",
)

_SESSION_KINDS = frozenset({"session", "session_data", "session_condition"})
_LAP_KINDS = frozenset({"race_state", "lap", "lap_data"})
_EVENT_KINDS = frozenset({"event", "session_event"})

_SESSION_KEYS = frozenset(
    {
        "weather",
        "track_temperature",
        "air_temperature",
        "total_laps",
        "total_laps_configured",
        "track_length",
        "track_length_m",
        "session_type",
        "track_id",
        "session_time_left",
        "session_duration",
        "safety_car_status",
        "marshal_zones",
        "sector2_start_m",
        "sector3_start_m",
        "pit_speed_limit_kph",
        "pit_window_ideal_lap",
        "pit_window_latest_lap",
        "pit_rejoin_position",
        "weather_forecast",
        "forecast_accuracy",
        "num_safety_car_periods",
        "num_virtual_safety_car_periods",
        "num_red_flag_periods",
    }
)
_LAP_KEYS = frozenset(
    {
        "lap_number",
        "current_lap_num",
        "lap_distance",
        "lap_distance_m",
        "total_distance",
        "total_distance_m",
        "current_lap_time",
        "last_lap_time",
        "current_ms",
        "last_ms",
        "sector",
        "position",
        "car_position",
        "delta_to_car_in_front",
        "delta_to_leader",
        "pit_status",
        "num_pit_stops",
        "penalties",
        "warnings",
        "result_status",
        "driver_status",
        "current_lap_invalid",
        "sector1_time_ms",
        "sector2_time_ms",
        "pit_lane_timer_active",
        "pit_lane_time_ms",
        "pit_stop_timer_ms",
        "pit_stop_should_serve_pen",
        "unserved_drive_through_pens",
        "unserved_stop_go_pens",
        "grid_position",
        "speed_trap_fastest_kph",
        "speed_trap_fastest_speed",
    }
)
_ALIASES = {
    "track_length_m": "track_length",
    "total_laps_configured": "total_laps",
    "lap_distance_m": "lap_distance",
    "total_distance_m": "total_distance",
    "current_lap_num": "lap_number",
    "current_ms": "current_lap_time",
    "last_ms": "last_lap_time",
    "car_position": "position",
    "speed_trap_fastest_speed": "speed_trap_fastest_kph",
    "frame": "frame_id",
    "frame_identifier": "frame_id",
}


class ReconstructError(ValueError):
    """Processed rows cannot be packed without inventing a value."""


def load_processed_rows(source: str | Path | Mapping[str, Any] | Sequence[Any]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Load a dict, a list, a JSON document, or JSONL of processed rows.

    A JSON object with a ``rows`` list uses the other keys as defaults
    (packet format, session uid, player car). Anything else that is one
    object is a single row.
    """
    if isinstance(source, Mapping):
        return _split_document(dict(source))
    if isinstance(source, Sequence) and not isinstance(source, (str, bytes)):
        rows = [_require_object(item, "row") for item in source]
        return rows, {}
    path = Path(source)
    text = path.read_text(encoding="utf-8")
    stripped = text.strip()
    if stripped == "":
        raise ReconstructError("input is empty")
    try:
        data = json.loads(stripped)
    except json.JSONDecodeError:
        rows = []
        for line_no, line in enumerate(text.splitlines(), start=1):
            if line.strip() == "":
                continue
            try:
                item = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ReconstructError(f"line {line_no} is not JSON") from exc
            rows.append(_require_object(item, f"line {line_no}"))
        if not rows:
            raise ReconstructError("input is empty")
        return rows, {}
    return _split_document(data)


def adapt_export_records(
    records: Sequence[Mapping[str, Any]],
    schema_doc: Mapping[str, Any],
) -> tuple[list[dict[str, Any]], dict[str, Any], str]:
    """Map export_db JSONL objects onto reconstruct input rows.

    ``records`` are ``processed.jsonl`` lines (``table`` plus ``row``) or
    ``reconstruct_frames.jsonl`` lines (``rows`` keyed by table). Column
    names are taken from ``schema_doc``. ``require_columns`` raises
    ``ExportError`` when a column this adapter reads is not listed.
    A signed BIGINT ``session_uid`` is restored to the unsigned wire value.
    """
    flat: list[tuple[str, dict[str, Any]]] = []
    for index, record in enumerate(records):
        flat.extend(_export_pairs(record, index))
    present = {table for table, _row in flat if table in _EXPORT_REQUIRED}
    for table in sorted(present):
        require_columns(schema_doc, table, _EXPORT_REQUIRED[table])
    allowed = {table: _listed_columns(schema_doc, table) for table in present}
    rows: list[dict[str, Any]] = []
    skipped_other = 0
    skipped_events = 0
    for table, raw in flat:
        if table not in _EXPORT_REQUIRED:
            skipped_other += 1
            continue
        mapped = _map_export_row(table, raw, allowed[table])
        if mapped is None:
            skipped_events += 1
            continue
        rows.append(mapped)
    defaults: dict[str, Any] = {}
    versions = [
        row["game_version"]
        for row in rows
        if row.get("kind") == "session" and row.get("game_version") is not None
    ]
    if versions and all(item == versions[0] for item in versions):
        defaults["packet_format"] = versions[0]
    return rows, defaults, _export_note(skipped_other, skipped_events)


def _load_export_source(
    source: str | Path | Mapping[str, Any] | Sequence[Any],
    schema: str | Path | Mapping[str, Any] | None,
) -> tuple[list[dict[str, Any]], dict[str, Any], str] | None:
    if isinstance(source, (str, Path)):
        path = Path(source)
        if path.is_dir():
            return _load_export_directory(path, schema)
        if path.is_file() and _file_is_export(path):
            return adapt_export_records(_read_export_records(path), _schema_for_file(path, schema))
        return None
    if isinstance(source, Mapping) and _is_export_record(source):
        return adapt_export_records([source], _coerce_schema(schema))
    if isinstance(source, Sequence) and not isinstance(source, (str, bytes)):
        records = [item for item in source if isinstance(item, Mapping)]
        if records and all(_is_export_record(item) for item in records):
            return adapt_export_records(records, _coerce_schema(schema))
    return None


def _load_export_directory(
    path: Path,
    schema: str | Path | Mapping[str, Any] | None,
) -> tuple[list[dict[str, Any]], dict[str, Any], str]:
    processed = path / PROCESSED_FILENAME
    tables = path / TABLES_DIRNAME
    schema_path = path / SCHEMA_FILENAME
    if not processed.is_file() and not tables.is_dir():
        raise ReconstructError(f"{path} has no {PROCESSED_FILENAME} or {TABLES_DIRNAME}/")
    if schema is None and not schema_path.is_file():
        raise ReconstructError(f"{path} has no {SCHEMA_FILENAME}")
    schema_doc = _coerce_schema(schema) if schema is not None else _read_schema_file(schema_path)
    # Gzip tables are the default export. Only the three mapped tables are
    # read, so car_motion and the other high-rate files stay on disk.
    # processed.jsonl is still accepted for an older single-file export.
    records = read_export_records(path, tables=tuple(_EXPORT_REQUIRED))
    return adapt_export_records(records, schema_doc)


def _schema_for_file(jsonl: Path, schema: str | Path | Mapping[str, Any] | None) -> dict[str, Any]:
    if schema is not None:
        return _coerce_schema(schema)
    sibling = jsonl.parent / SCHEMA_FILENAME
    if not sibling.is_file():
        raise ReconstructError(f"{jsonl} is an export_db JSONL and needs {SCHEMA_FILENAME} beside it")
    return _read_schema_file(sibling)


def _coerce_schema(schema: str | Path | Mapping[str, Any] | None) -> dict[str, Any]:
    if schema is None:
        raise ReconstructError("schema.json is required to read an export_db JSONL")
    if isinstance(schema, Mapping):
        if not isinstance(schema, dict):
            return dict(schema)
        return schema
    return _read_schema_file(Path(schema))


def _read_schema_file(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ReconstructError(f"cannot read {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ReconstructError(f"{path} must be a JSON object")
    return data


def _file_is_export(path: Path) -> bool:
    text = path.read_text(encoding="utf-8")
    stripped = text.lstrip()
    if stripped == "":
        return False
    if stripped[0] == "[":
        try:
            data = json.loads(stripped)
        except json.JSONDecodeError:
            return False
        return (
            isinstance(data, list)
            and bool(data)
            and all(isinstance(item, dict) and _is_export_record(item) for item in data)
        )
    for line in text.splitlines():
        if line.strip() == "":
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            return False
        return isinstance(item, dict) and _is_export_record(item)
    return False


def _read_export_records(path: Path) -> list[dict[str, Any]]:
    text = path.read_text(encoding="utf-8")
    stripped = text.strip()
    if stripped == "":
        return []
    if stripped[0] == "[":
        try:
            data = json.loads(stripped)
        except json.JSONDecodeError as exc:
            raise ReconstructError(f"{path} is not JSON") from exc
        if not isinstance(data, list):
            raise ReconstructError(f"{path} must be a JSON array or JSONL")
        return [_require_object(item, "export row") for item in data]
    records: list[dict[str, Any]] = []
    for line_no, line in enumerate(text.splitlines(), start=1):
        if line.strip() == "":
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ReconstructError(f"line {line_no} is not JSON") from exc
        records.append(_require_object(item, f"line {line_no}"))
    return records


def _is_export_record(value: Mapping[str, Any]) -> bool:
    if isinstance(value.get("table"), str) and isinstance(value.get("row"), dict):
        return True
    grouped = value.get("rows")
    return isinstance(grouped, dict)


def _export_pairs(record: Mapping[str, Any], index: int) -> list[tuple[str, dict[str, Any]]]:
    table = record.get("table")
    nested = record.get("row")
    if isinstance(table, str) and isinstance(nested, dict):
        return [(table, nested)]
    grouped = record.get("rows")
    if isinstance(grouped, dict):
        pairs: list[tuple[str, dict[str, Any]]] = []
        for name, items in grouped.items():
            if not isinstance(name, str) or not isinstance(items, list):
                raise ReconstructError(f"export record {index} has a rows entry that is not a list")
            for item in items:
                if not isinstance(item, dict):
                    raise ReconstructError(f"export record {index} has a non-object {name} row")
                pairs.append((name, item))
        return pairs
    raise ReconstructError(f"export record {index} is not an export_db JSONL row")


def _listed_columns(schema_doc: Mapping[str, Any], table: str) -> set[str]:
    tables = schema_doc.get("tables")
    if not isinstance(tables, list):
        raise ExportError("schema.json has no tables list")
    names: set[str] = set()
    for item in tables:
        if not isinstance(item, Mapping) or item.get("name") != table:
            continue
        for column in item.get("columns") or []:
            if isinstance(column, Mapping) and column.get("name") is not None:
                names.add(str(column["name"]))
    return names


def _map_export_row(table: str, raw: Mapping[str, Any], allowed: set[str]) -> dict[str, Any] | None:
    if table == "session_event" and raw.get("event_type") not in _SUPPORTED_EVENTS:
        return None
    mapped: dict[str, Any] = {"kind": _EXPORT_KIND[table]}
    for key, value in raw.items():
        if key not in allowed or value is None:
            continue
        mapped[key] = _wire_session_uid(value) if key == "session_uid" else value
    if table == "session":
        player = mapped.get("primary_vehicle_idx")
        if "player_car_index" not in mapped and player is not None:
            mapped["player_car_index"] = player
        if "session_time" not in mapped and mapped.get("first_session_time") is not None:
            mapped["session_time"] = mapped["first_session_time"]
    return mapped


def _wire_session_uid(value: Any) -> Any:
    """Unsigned wire uid. Postgres stores the high bit as a negative BIGINT."""
    if isinstance(value, bool) or not isinstance(value, int):
        return value
    if value < 0:
        return value + _WIRE_UID_MOD
    return value


def _export_note(skipped_other: int, skipped_events: int) -> str:
    parts = [
        "Source rows came from an export_db JSONL.",
        "Column names were checked with schema.json via require_columns.",
    ]
    if skipped_other:
        parts.append(
            f"Skipped {skipped_other} export rows from tables other than "
            "session, race_state, and session_event."
        )
    if skipped_events:
        parts.append(
            f"Skipped {skipped_events} session_event rows outside "
            f"{', '.join(sorted(_SUPPORTED_EVENTS))}."
        )
    return " ".join(parts)


def reconstruct_capture(
    source: str | Path | Mapping[str, Any] | Sequence[Any],
    out_path: str | Path,
    *,
    session_uid: int | None = None,
    track: str | int | None = None,
    created_utc: str | None = None,
    schema: str | Path | Mapping[str, Any] | None = None,
) -> CaptureMetadata:
    """Write a labelled synthetic ``.f1udp`` file. Refuses to overwrite ``out_path``."""
    exported = _load_export_source(source, schema)
    export_note = ""
    if exported is None:
        rows, defaults = load_processed_rows(source)
    else:
        rows, defaults, export_note = exported
    if session_uid is not None and "session_uid" not in defaults:
        defaults["session_uid"] = session_uid
    packets, skipped, track_note, dropped_2026_fields = _build_packets(rows, defaults, track)
    if not packets:
        raise ReconstructError("no session, lap, or RDFL/SCAR rows to reconstruct")
    destination = Path(out_path)
    if destination.exists():
        raise ReconstructError(f"refusing to overwrite existing file {destination}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    metadata = _metadata(
        packets,
        skipped=skipped,
        track_note=track_note,
        dropped_2026_fields=dropped_2026_fields,
        created_utc=created_utc,
        export_note=export_note,
    )
    with destination.open("wb") as handle:
        write_header(handle, metadata)
        for payload, session_time in packets:
            mono = _monotonic_ns(session_time)
            write_record(
                handle,
                CaptureRecord(
                    recv_unix_ns=0,
                    recv_monotonic_ns=mono,
                    source_host="127.0.0.1",
                    source_port=0,
                    payload=payload,
                ),
            )
    return metadata


def _split_document(data: Any) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    if isinstance(data, list):
        return [_require_object(item, "row") for item in data], {}
    if isinstance(data, dict):
        if "rows" in data:
            rows = data["rows"]
            if not isinstance(rows, list):
                raise ReconstructError("rows must be a list")
            defaults = {key: value for key, value in data.items() if key != "rows"}
            return [_require_object(item, "row") for item in rows], defaults
        return [data], {}
    raise ReconstructError("input must be a JSON object, array, or JSONL")


def _require_object(value: Any, name: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ReconstructError(f"{name} must be an object")
    return value


def _build_packets(
    rows: Sequence[Mapping[str, Any]],
    defaults: Mapping[str, Any],
    track: str | int | None,
) -> tuple[list[tuple[bytes, float]], int, str, bool]:
    packets: list[tuple[bytes, float]] = []
    skipped = 0
    track_note = ""
    dropped_2026_fields = False
    for row in rows:
        kind = _kind(row)
        emitted = False
        if _wants_session(row, kind):
            payload, session_time, note, dropped = _session_packet(row, defaults, track)
            packets.append((payload, session_time))
            if note and not track_note:
                track_note = note
            dropped_2026_fields = dropped_2026_fields or dropped
            emitted = True
        if _wants_lap(row, kind):
            packets.append(_lap_packet(row, defaults))
            emitted = True
        if _wants_event(row, kind):
            packets.append(_event_packet(row, defaults))
            emitted = True
        if not emitted:
            skipped += 1
    return packets, skipped, track_note, dropped_2026_fields


def _kind(row: Mapping[str, Any]) -> str | None:
    for key in ("kind", "table", "type"):
        value = row.get(key)
        if isinstance(value, str) and value.strip() != "":
            return value.strip()
    return None


def _wants_session(row: Mapping[str, Any], kind: str | None) -> bool:
    if kind in _SESSION_KINDS:
        return True
    if kind is not None:
        return False
    if isinstance(row.get("session"), dict) or isinstance(row.get("session_data"), dict):
        return True
    return any(key in row for key in _SESSION_KEYS)


def _wants_lap(row: Mapping[str, Any], kind: str | None) -> bool:
    if kind in _LAP_KINDS:
        return True
    if kind is not None:
        return False
    if isinstance(row.get("race_state"), dict) or isinstance(row.get("lap"), dict):
        return True
    return any(key in row for key in _LAP_KEYS)


def _wants_event(row: Mapping[str, Any], kind: str | None) -> bool:
    if kind in _EVENT_KINDS:
        return True
    if kind is not None:
        return False
    if isinstance(row.get("event"), dict) or isinstance(row.get("events"), dict):
        return True
    return "event_type" in row


def _session_packet(
    row: Mapping[str, Any],
    defaults: Mapping[str, Any],
    track: str | int | None,
) -> tuple[bytes, float, str, bool]:
    fields = _section(row, "session", "session_data")
    for key in _SESSION_KEYS:
        if key in row:
            fields[key] = row[key]
    fields = _apply_aliases(fields)
    packet_format, game_year, session_time, frame, player, uid, major, minor, version, overall, secondary = (
        _header_values(row, defaults, fields)
    )
    layout = _layout(packet_format)
    _check_player(player, layout)
    body_len = (
        SESSION_2026_SIZE - PACKET_HEADER_SIZE
        if packet_format >= PACKET_FORMAT_2026
        else _SESSION_2025_SIZE - PACKET_HEADER_SIZE
    )
    body = bytearray(body_len)
    track_note = ""
    if "weather" in fields:
        body[0] = _u8(fields["weather"], "weather")
    if "track_temperature" in fields:
        _pack_i8(body, 1, fields["track_temperature"], "track_temperature")
    if "air_temperature" in fields:
        _pack_i8(body, 2, fields["air_temperature"], "air_temperature")
    if "total_laps" in fields:
        body[3] = _u8(fields["total_laps"], "total_laps")
    if "track_length" in fields:
        _pack_u16(body, 4, fields["track_length"], "track_length")
    if "session_type" in fields:
        body[6] = _u8(fields["session_type"], "session_type")
    track_id, track_note = _track_id(fields, track, row)
    if track_id is not None:
        _pack_i8(body, 7, track_id, "track_id")
    if "session_time_left" in fields:
        _pack_u16(body, 9, fields["session_time_left"], "session_time_left")
    if "session_duration" in fields:
        _pack_u16(body, 11, fields["session_duration"], "session_duration")
    _write_zones(body, fields.get("marshal_zones"))
    if "safety_car_status" in fields:
        safety_at = _MARSHAL_ZONES_OFFSET + MARSHAL_ZONES_MAX * MARSHAL_ZONE_SIZE
        body[safety_at] = _u8(fields["safety_car_status"], "safety_car_status")
    _write_sector_starts(body, fields, packet_format)
    dropped = False
    if packet_format >= PACKET_FORMAT_2026:
        _write_2026_session_tail(body, fields)
    else:
        dropped = any(
            key in fields
            for key in (
                "pit_speed_limit_kph",
                "pit_window_ideal_lap",
                "pit_window_latest_lap",
                "pit_rejoin_position",
                "weather_forecast",
                "forecast_accuracy",
                "num_safety_car_periods",
                "num_virtual_safety_car_periods",
                "num_red_flag_periods",
            )
        )
    header = _pack_header(
        packet_format, game_year, major, minor, version, PACKET_ID_SESSION,
        uid, session_time, frame, overall, player, secondary,
    )
    return header + bytes(body), session_time, track_note, dropped


def _lap_packet(row: Mapping[str, Any], defaults: Mapping[str, Any]) -> tuple[bytes, float]:
    fields = _section(row, "race_state", "lap")
    for key in _LAP_KEYS:
        if key in row:
            fields[key] = row[key]
    fields = _apply_aliases(fields)
    packet_format, game_year, session_time, frame, player, uid, major, minor, version, overall, secondary = (
        _header_values(row, defaults, fields)
    )
    layout = _layout(packet_format)
    _check_player(player, layout)
    body = bytearray(layout.lap_data_size * layout.max_cars + 2)
    base = player * layout.lap_data_size
    if "last_lap_time" in fields:
        _pack_u32(body, base + _LAP_LAST_MS, fields["last_lap_time"], "last_lap_time")
    if "current_lap_time" in fields:
        _pack_u32(body, base + _LAP_CURRENT_MS, fields["current_lap_time"], "current_lap_time")
    if "sector1_time_ms" in fields and fields["sector1_time_ms"] is not None:
        ms, minutes = _split_ms(fields["sector1_time_ms"], "sector1_time_ms")
        _pack_u16(body, base + _LAP_SECTOR1_MS, ms, "sector1_time_ms")
        body[base + _LAP_SECTOR1_MIN] = minutes
    if "sector2_time_ms" in fields and fields["sector2_time_ms"] is not None:
        ms, minutes = _split_ms(fields["sector2_time_ms"], "sector2_time_ms")
        _pack_u16(body, base + _LAP_SECTOR2_MS, ms, "sector2_time_ms")
        body[base + _LAP_SECTOR2_MIN] = minutes
    if "delta_to_car_in_front" in fields and fields["delta_to_car_in_front"] is not None:
        ms, minutes = _split_ms(fields["delta_to_car_in_front"], "delta_to_car_in_front")
        _pack_u16(body, base + _LAP_DELTA_FRONT_MS, ms, "delta_to_car_in_front")
        body[base + _LAP_DELTA_FRONT_MIN] = minutes
    if "delta_to_leader" in fields and fields["delta_to_leader"] is not None:
        ms, minutes = _split_ms(fields["delta_to_leader"], "delta_to_leader")
        _pack_u16(body, base + _LAP_DELTA_LEADER_MS, ms, "delta_to_leader")
        body[base + _LAP_DELTA_LEADER_MIN] = minutes
    if "lap_distance" in fields and fields["lap_distance"] is not None:
        _pack_f32(body, base + _LAP_DISTANCE, fields["lap_distance"], "lap_distance")
    if "total_distance" in fields and fields["total_distance"] is not None:
        _pack_f32(body, base + _LAP_TOTAL_DISTANCE, fields["total_distance"], "total_distance")
    if "safety_car_delta_s" in fields and fields["safety_car_delta_s"] is not None:
        _pack_f32(body, base + _LAP_SAFETY_CAR_DELTA, fields["safety_car_delta_s"], "safety_car_delta_s")
    _put_u8(body, fields, "position", base + _LAP_POSITION)
    _put_u8(body, fields, "lap_number", base + _LAP_CURRENT_LAP)
    _put_u8(body, fields, "pit_status", base + _LAP_PIT_STATUS)
    _put_u8(body, fields, "num_pit_stops", base + _LAP_NUM_PIT_STOPS)
    _put_u8(body, fields, "sector", base + _LAP_SECTOR)
    _put_u8(body, fields, "current_lap_invalid", base + _LAP_INVALID)
    _put_u8(body, fields, "penalties", base + _LAP_PENALTIES)
    _put_u8(body, fields, "warnings", base + _LAP_WARNINGS)
    _put_u8(body, fields, "unserved_drive_through_pens", base + _LAP_DRIVE_THROUGH)
    _put_u8(body, fields, "unserved_stop_go_pens", base + _LAP_STOP_GO)
    _put_u8(body, fields, "grid_position", base + _LAP_GRID)
    _put_u8(body, fields, "driver_status", base + _LAP_DRIVER_STATUS)
    _put_u8(body, fields, "result_status", base + _LAP_RESULT_STATUS)
    _put_u8(body, fields, "pit_lane_timer_active", base + _LAP_PIT_LANE_ACTIVE)
    if "pit_lane_time_ms" in fields and fields["pit_lane_time_ms"] is not None:
        _pack_u16(body, base + _LAP_PIT_LANE_MS, fields["pit_lane_time_ms"], "pit_lane_time_ms")
    if "pit_stop_timer_ms" in fields and fields["pit_stop_timer_ms"] is not None:
        _pack_u16(body, base + _LAP_PIT_STOP_MS, fields["pit_stop_timer_ms"], "pit_stop_timer_ms")
    _put_u8(body, fields, "pit_stop_should_serve_pen", base + _LAP_PIT_SERVE_PEN)
    if "speed_trap_fastest_kph" in fields and fields["speed_trap_fastest_kph"] is not None:
        _pack_f32(body, base + _LAP_SPEED_TRAP, fields["speed_trap_fastest_kph"], "speed_trap_fastest_kph")
    header = _pack_header(
        packet_format, game_year, major, minor, version, PACKET_ID_LAP_DATA,
        uid, session_time, frame, overall, player, secondary,
    )
    return header + bytes(body), session_time


def _event_packet(row: Mapping[str, Any], defaults: Mapping[str, Any]) -> tuple[bytes, float]:
    view = _section(row, "event", "events")
    for key in ("event_type", "event_details", "safety_car_type"):
        if key in row:
            view[key] = row[key]
    event_type = view.get("event_type")
    if not isinstance(event_type, str) or event_type not in _SUPPORTED_EVENTS:
        raise ReconstructError(
            f"event reconstruction only supports {', '.join(sorted(_SUPPORTED_EVENTS))}"
        )
    packet_format, game_year, session_time, frame, player, uid, major, minor, version, overall, secondary = (
        _header_values(row, defaults, view)
    )
    details_field = view.get("event_details")
    if isinstance(details_field, str):
        try:
            details_field = json.loads(details_field)
        except json.JSONDecodeError as exc:
            raise ReconstructError("event_details is not JSON") from exc
    if details_field is None:
        details_field = {}
    if not isinstance(details_field, dict):
        raise ReconstructError("event_details must be an object")
    details = bytearray(_EVENT_DETAIL_SIZE)
    if event_type == "SCAR":
        safety = view.get("safety_car_type", details_field.get("safety_car_type"))
        scar_event = details_field.get("event_type", view.get("safety_car_event"))
        if safety is not None:
            details[0] = _u8(safety, "safety_car_type")
        if scar_event is not None:
            details[1] = _u8(scar_event, "safety_car_event")
    header = _pack_header(
        packet_format, game_year, major, minor, version, PACKET_ID_EVENT,
        uid, session_time, frame, overall, player, secondary,
    )
    return header + event_type.encode("ascii") + bytes(details), session_time


def _write_zones(body: bytearray, zones: Any) -> None:
    if zones is None:
        return
    if not isinstance(zones, list):
        raise ReconstructError("marshal_zones must be a list")
    if len(zones) > MARSHAL_ZONES_MAX:
        raise ReconstructError("marshal_zones exceeds the 21-zone packet array")
    body[_NUM_MARSHAL_ZONES_OFFSET] = len(zones)
    for index, zone in enumerate(zones):
        if isinstance(zone, Mapping):
            start = zone.get("start")
            flag = zone.get("flag")
        elif isinstance(zone, Sequence) and not isinstance(zone, (str, bytes)) and len(zone) == 2:
            start, flag = zone
        else:
            raise ReconstructError("marshal zone must be {start, flag} or a pair")
        if start is None or flag is None:
            raise ReconstructError("marshal zone start and flag are required when a zone is present")
        offset = _MARSHAL_ZONES_OFFSET + index * MARSHAL_ZONE_SIZE
        _pack_f32(body, offset, start, "marshal zone start")
        _pack_i8(body, offset + 4, flag, "marshal zone flag")


def _write_sector_starts(body: bytearray, fields: Mapping[str, Any], packet_format: int) -> None:
    has_s2 = "sector2_start_m" in fields and fields["sector2_start_m"] is not None
    has_s3 = "sector3_start_m" in fields and fields["sector3_start_m"] is not None
    if not has_s2 and not has_s3:
        return
    s2 = _real(fields["sector2_start_m"], "sector2_start_m") if has_s2 else 0.0
    s3 = _real(fields["sector3_start_m"], "sector3_start_m") if has_s3 else 0.0
    if packet_format >= PACKET_FORMAT_2026:
        offset = SESSION_2026_SECTOR2_START
    else:
        offset = len(body) - 8
    _pack_f32(body, offset, s2, "sector2_start_m")
    _pack_f32(body, offset + 4, s3, "sector3_start_m")


def _write_2026_session_tail(body: bytearray, fields: Mapping[str, Any]) -> None:
    if "pit_speed_limit_kph" in fields and fields["pit_speed_limit_kph"] is not None:
        body[SESSION_2026_PIT_SPEED_LIMIT] = _u8(fields["pit_speed_limit_kph"], "pit_speed_limit_kph")
    if "pit_window_ideal_lap" in fields and fields["pit_window_ideal_lap"] is not None:
        body[SESSION_2026_PIT_WINDOW_IDEAL] = _u8(fields["pit_window_ideal_lap"], "pit_window_ideal_lap")
    if "pit_window_latest_lap" in fields and fields["pit_window_latest_lap"] is not None:
        body[SESSION_2026_PIT_WINDOW_LATEST] = _u8(fields["pit_window_latest_lap"], "pit_window_latest_lap")
    if "pit_rejoin_position" in fields and fields["pit_rejoin_position"] is not None:
        body[SESSION_2026_PIT_REJOIN_POSITION] = _u8(fields["pit_rejoin_position"], "pit_rejoin_position")
    if "forecast_accuracy" in fields and fields["forecast_accuracy"] is not None:
        body[SESSION_2026_FORECAST_ACCURACY] = _u8(fields["forecast_accuracy"], "forecast_accuracy")
    if "num_safety_car_periods" in fields and fields["num_safety_car_periods"] is not None:
        body[SESSION_2026_NUM_SC_PERIODS] = _u8(fields["num_safety_car_periods"], "num_safety_car_periods")
    if "num_virtual_safety_car_periods" in fields and fields["num_virtual_safety_car_periods"] is not None:
        body[SESSION_2026_NUM_VSC_PERIODS] = _u8(
            fields["num_virtual_safety_car_periods"], "num_virtual_safety_car_periods"
        )
    if "num_red_flag_periods" in fields and fields["num_red_flag_periods"] is not None:
        body[SESSION_2026_NUM_RED_FLAG_PERIODS] = _u8(
            fields["num_red_flag_periods"], "num_red_flag_periods"
        )
    samples = fields.get("weather_forecast")
    if samples is None:
        return
    if not isinstance(samples, list):
        raise ReconstructError("weather_forecast must be a list")
    if len(samples) > WEATHER_FORECAST_MAX:
        raise ReconstructError("weather_forecast exceeds 64 samples")
    body[SESSION_2026_NUM_FORECAST] = len(samples)
    for index, sample in enumerate(samples):
        values = _forecast_sample(sample)
        offset = SESSION_2026_FORECAST_SAMPLES + index * WEATHER_FORECAST_SAMPLE_SIZE
        struct.pack_into("<BBBbbbbB", body, offset, *values)


def _forecast_sample(sample: Any) -> tuple[int, int, int, int, int, int, int, int]:
    if isinstance(sample, Mapping):
        keys = (
            ("session_type", 0, 255),
            ("time_offset_min", 0, 255),
            ("weather", 0, 255),
            ("track_temperature", -128, 127),
            ("track_temperature_change", -128, 127),
            ("air_temperature", -128, 127),
            ("air_temperature_change", -128, 127),
            ("rain_percentage", 0, 255),
        )
        values = []
        for key, lo, hi in keys:
            if key not in sample or sample[key] is None:
                values.append(0)
            else:
                values.append(_integral(sample[key], key, lo, hi))
        return tuple(values)  # type: ignore[return-value]
    if isinstance(sample, Sequence) and not isinstance(sample, (str, bytes)) and len(sample) == 8:
        return tuple(_integral(item, "forecast sample", -128, 255) for item in sample)  # type: ignore[return-value]
    raise ReconstructError("weather forecast sample must be an object or 8 numbers")


def _track_id(
    fields: Mapping[str, Any],
    track: str | int | None,
    row: Mapping[str, Any],
) -> tuple[int | None, str]:
    if "track_id" in fields and fields["track_id"] is not None:
        return _integral(fields["track_id"], "track_id", -128, 127), ""
    candidate = track
    if candidate is None and "track" in row and row["track"] is not None:
        candidate = row["track"]  # type: ignore[assignment]
    if candidate is None:
        return None, ""
    if isinstance(candidate, bool):
        raise ReconstructError("track must be a name or an id")
    if isinstance(candidate, int) or (isinstance(candidate, str) and candidate.isdigit()):
        value = int(candidate)
        return (
            _integral(value, "track", -128, 127),
            f"track_id {value} came from the track argument.",
        )
    if isinstance(candidate, str):
        matches = [track_id for track_id, name in TRACK_ID_TO_NAME.items() if name == candidate]
        if len(matches) != 1:
            raise ReconstructError(f"unknown track {candidate!r}")
        chosen = matches[0]
        return chosen, f"track_id {chosen} came from track name {candidate!r}."
    raise ReconstructError("track must be a name or an id")


def _header_values(
    row: Mapping[str, Any],
    defaults: Mapping[str, Any],
    fields: Mapping[str, Any],
) -> tuple[int, int, float, int, int, int, int, int, int, int, int]:
    sources = (row, fields, defaults)
    packet_format = _lookup_int(sources, ("packet_format", "game_version"), default=0, upper=65535)
    game_year = _lookup_int(sources, ("game_year",), default=0, upper=255)
    session_time = _pick_float(row, defaults, fields, "session_time", default=0.0)
    frame = _lookup_int(sources, ("frame_id", "frame", "frame_identifier"), default=0, upper=2**32 - 1)
    overall = _lookup_int(sources, ("overall_frame_identifier",), default=0, upper=2**32 - 1)
    player = _player_index(row, defaults)
    uid = _lookup_int(sources, ("session_uid",), default=0, upper=(1 << 64) - 1)
    major = _lookup_int(sources, ("game_major_version",), default=0, upper=255)
    minor = _lookup_int(sources, ("game_minor_version",), default=0, upper=255)
    version = _lookup_int(sources, ("packet_version",), default=0, upper=255)
    secondary = _lookup_int(sources, ("secondary_player_car_index",), default=0, upper=255)
    return packet_format, game_year, session_time, frame, player, uid, major, minor, version, overall, secondary


def _player_index(row: Mapping[str, Any], defaults: Mapping[str, Any]) -> int:
    if "player_car_index" in row and row["player_car_index"] is not None:
        return _integral(row["player_car_index"], "player_car_index", 0, 255)
    kind = _kind(row)
    if kind in _LAP_KINDS or "race_state" in row or "lap" in row:
        if "vehicle_idx" in row and row["vehicle_idx"] is not None:
            return _integral(row["vehicle_idx"], "vehicle_idx", 0, 255)
    if "player_car_index" in defaults and defaults["player_car_index"] is not None:
        return _integral(defaults["player_car_index"], "player_car_index", 0, 255)
    return 0


def _lookup_int(
    sources: Sequence[Mapping[str, Any]],
    keys: Sequence[str],
    *,
    default: int,
    upper: int,
) -> int:
    for source in sources:
        for key in keys:
            if key in source and source[key] is not None:
                return _integral(source[key], key, 0, upper)
    return default


def _pick_float(
    row: Mapping[str, Any],
    defaults: Mapping[str, Any],
    fields: Mapping[str, Any],
    key: str,
    *,
    default: float,
) -> float:
    for source in (row, fields, defaults):
        if key in source and source[key] is not None:
            return _real(source[key], key)
    return default


def _section(row: Mapping[str, Any], *names: str) -> dict[str, Any]:
    merged: dict[str, Any] = {}
    for name in names:
        value = row.get(name)
        if isinstance(value, dict):
            merged.update(value)
    return merged


def _apply_aliases(fields: dict[str, Any]) -> dict[str, Any]:
    out = dict(fields)
    for alias, canonical in _ALIASES.items():
        if alias in out and canonical not in out:
            out[canonical] = out[alias]
    return out


def _layout(packet_format: int) -> UdpLayout:
    if packet_format == PACKET_FORMAT_2026:
        return LAYOUT_2026
    if packet_format in (0, 2025):
        return LAYOUT_2025
    raise ReconstructError("packet_format must be 2025, 2026, or omitted (0)")


def _check_player(player: int, layout: UdpLayout) -> None:
    if player < 0 or player >= layout.max_cars:
        raise ReconstructError(
            f"player_car_index {player} is outside 0..{layout.max_cars - 1} for this packet format"
        )


def _pack_header(
    packet_format: int,
    game_year: int,
    major: int,
    minor: int,
    version: int,
    packet_id: int,
    uid: int,
    session_time: float,
    frame: int,
    overall: int,
    player: int,
    secondary: int,
) -> bytes:
    return struct.pack(
        HEADER_FORMAT,
        packet_format,
        game_year,
        major,
        minor,
        version,
        packet_id,
        uid,
        float(session_time),
        frame,
        overall,
        player,
        secondary,
    )


def _metadata(
    packets: Sequence[tuple[bytes, float]],
    *,
    skipped: int,
    track_note: str,
    dropped_2026_fields: bool,
    created_utc: str | None,
    export_note: str = "",
) -> CaptureMetadata:
    counts: dict[int, int] = {}
    uids: list[int] = []
    packet_format: int | None = None
    game_year: int | None = None
    for payload, _session_time in packets:
        packet_id = read_packet_id(payload)
        if packet_id is not None:
            counts[packet_id] = counts.get(packet_id, 0) + 1
        header = struct.unpack_from(HEADER_FORMAT, payload, 0)
        if packet_format is None:
            packet_format = int(header[0])
            game_year = int(header[1])
        uid = int(header[6])
        if uid not in uids:
            uids.append(uid)
    created = created_utc or datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    notes = _notes(
        skipped=skipped,
        track_note=track_note,
        dropped_2026_fields=dropped_2026_fields,
        export_note=export_note,
    )
    return CaptureMetadata(
        created_utc=created,
        host="127.0.0.1",
        port=0,
        fidelity=Fidelity.RECONSTRUCTED_UDP,
        packet_format=packet_format,
        game_year=game_year,
        session_uids=tuple(uids),
        packet_id_counts=counts,
        record_count=len(packets),
        dropped_count=0,
        notes=notes,
    )


def _notes(*, skipped: int, track_note: str, dropped_2026_fields: bool, export_note: str = "") -> str:
    parts = [
        "SYNTHETIC RECONSTRUCTED_UDP.",
        "fidelity=RECONSTRUCTED_UDP.",
        "This file is not a live capture and replaying it is not evidence of live gameplay.",
        "Built packets: session(1), lap data(2), events RDFL and SCAR(3).",
        "Omitted packet families: " + ", ".join(OMITTED_PACKET_FAMILIES) + ".",
        "Missing numeric fields are stored as zero; they were not in the input.",
        "A zero track_id is the packet's zero byte; the parser names track id 0 Melbourne. That name was not stored.",
        "Other cars are zero because only the player car is reconstructed.",
        "recv_unix_ns is 0.",
        "recv_monotonic_ns is session_time in nanoseconds when the row has session_time, else 0; it is not a measured receive time.",
        "Header game major, game minor, packet version, overall frame, and secondary player index are 0 unless the input has them.",
        "packet_format 0 means the format was not in the input; the 2025 layout is used because that is how the parser treats a format below 2026.",
    ]
    if export_note:
        parts.append(export_note)
    if track_note:
        parts.append(track_note)
    if dropped_2026_fields:
        parts.append("F1 2025 packets leave 2026-only pit, forecast, and safety-car period fields at zero.")
    if skipped:
        parts.append(f"Skipped {skipped} input rows with no session, lap, or RDFL/SCAR event.")
    return " ".join(parts)


def _monotonic_ns(session_time: float) -> int:
    ns = int(round(float(session_time) * 1_000_000_000))
    if ns < -(1 << 63) or ns > (1 << 63) - 1:
        raise ReconstructError("session_time does not fit in recv_monotonic_ns")
    return ns


def _put_u8(body: bytearray, fields: Mapping[str, Any], key: str, offset: int) -> None:
    if key in fields and fields[key] is not None:
        body[offset] = _u8(fields[key], key)


def _u8(value: Any, name: str) -> int:
    return _integral(value, name, 0, 255)


def _split_ms(value: Any, name: str) -> tuple[int, int]:
    total = _integral(value, name, 0, 255 * 60_000 + 59_999)
    minutes = total // 60_000
    millis = total % 60_000
    if minutes > 255:
        raise ReconstructError(f"{name} does not fit in the packet minute byte")
    return millis, minutes


def _integral(value: Any, name: str, lo: int, hi: int) -> int:
    if isinstance(value, bool):
        number = int(value)
    elif isinstance(value, int):
        number = value
    elif isinstance(value, float) and math.isfinite(value) and value.is_integer():
        number = int(value)
    else:
        raise ReconstructError(f"{name} must be an integer")
    if number < lo or number > hi:
        raise ReconstructError(f"{name} is outside {lo}..{hi}")
    return number


def _real(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ReconstructError(f"{name} must be a number")
    number = float(value)
    if not math.isfinite(number):
        raise ReconstructError(f"{name} must be finite")
    return number


def _pack_u16(body: bytearray, offset: int, value: Any, name: str) -> None:
    struct.pack_into("<H", body, offset, _integral(value, name, 0, 65535))


def _pack_u32(body: bytearray, offset: int, value: Any, name: str) -> None:
    struct.pack_into("<I", body, offset, _integral(value, name, 0, 2**32 - 1))


def _pack_i8(body: bytearray, offset: int, value: Any, name: str) -> None:
    struct.pack_into("<b", body, offset, _integral(value, name, -128, 127))


def _pack_f32(body: bytearray, offset: int, value: Any, name: str) -> None:
    struct.pack_into("<f", body, offset, _real(value, name))
