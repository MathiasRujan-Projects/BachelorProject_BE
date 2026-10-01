"""Live view of the bytes the UDP parser reads for the player car.

Offsets come from the same layout objects ``parse_f1_packet`` uses.
"""

from __future__ import annotations

import struct
import time
from typing import Any, Optional

from telemetry.parser import (
    PACKET_FORMAT_2026,
    PACKET_HEADER_SIZE,
    PACKET_ID_CAR_STATUS,
    PACKET_ID_CAR_TELEMETRY,
    PACKET_ID_CAR_TELEMETRY_2,
    PACKET_ID_LAP_DATA,
    PACKET_ID_SESSION,
    UdpLayout,
    _delta_total_ms,
    _layout_for_packet,
)

MAX_ERS_J = 4_000_000.0

PACKET_NAMES = {
    PACKET_ID_SESSION: "Session",
    PACKET_ID_LAP_DATA: "Lap Data",
    PACKET_ID_CAR_TELEMETRY: "Car Telemetry",
    PACKET_ID_CAR_STATUS: "Car Status",
    PACKET_ID_CAR_TELEMETRY_2: "Car Telemetry 2",
}

# Shown first. Other packet ids are ignored.
WATCHED_IDS = (
    PACKET_ID_CAR_STATUS,
    PACKET_ID_LAP_DATA,
    PACKET_ID_CAR_TELEMETRY,
    PACKET_ID_CAR_TELEMETRY_2,
    PACKET_ID_SESSION,
)


def _hex_at(packet: bytes, offset: int, size: int) -> Optional[str]:
    end = offset + size
    if offset < 0 or end > len(packet):
        return None
    return packet[offset:end].hex()


def _num(packet: bytes, offset: int, kind: str) -> Optional[float | int]:
    try:
        if kind == "u8":
            if offset >= len(packet):
                return None
            return int(packet[offset])
        if kind == "i8":
            if offset >= len(packet):
                return None
            return int(struct.unpack_from("<b", packet, offset)[0])
        if kind == "u16":
            return int(struct.unpack_from("<H", packet, offset)[0])
        if kind == "u32":
            return int(struct.unpack_from("<I", packet, offset)[0])
        if kind == "f":
            return round(float(struct.unpack_from("<f", packet, offset)[0]), 3)
    except struct.error:
        return None
    return None


def _field(
    packet: bytes,
    base: int,
    name: str,
    rel: int,
    kind: str,
    *,
    status: str = "",
    note: str = "",
) -> dict[str, Any]:
    sizes = {"u8": 1, "i8": 1, "u16": 2, "u32": 4, "f": 4}
    size = sizes[kind]
    offset = base + rel
    value = _num(packet, offset, kind)
    return {
        "name": name,
        "offset": offset,
        "rel": rel,
        "type": kind,
        "raw": _hex_at(packet, offset, size),
        "value": value,
        "status": status if value is not None else "missing",
        "note": note if value is not None else "byte outside this packet",
    }


def _header_fields(packet: bytes) -> list[dict[str, Any]]:
    return [
        _field(packet, 0, "Packet format", 0, "u16"),
        _field(packet, 0, "Game year", 2, "u8"),
        _field(packet, 0, "Packet id", 6, "u8"),
        _field(packet, 0, "Session time (s)", 15, "f"),
        _field(packet, 0, "Player car index", 27, "u8"),
    ]


def _range_status(value: Optional[float | int], lo: float, hi: float, note: str) -> tuple[str, str]:
    if value is None:
        return "missing", "byte outside this packet"
    if lo <= float(value) <= hi:
        return "ok", ""
    return "check", note


def _lap_fields(packet: bytes, base: int) -> list[dict[str, Any]]:
    position = _num(packet, base + 32, "u8")
    pos_status, pos_note = _range_status(position, 1, 24, "0 is an empty slot or a non-classified car")
    front_ms = _num(packet, base + 14, "u16")
    front_min = _num(packet, base + 16, "u8")
    leader_ms = _num(packet, base + 17, "u16")
    leader_min = _num(packet, base + 19, "u8")
    rows = [
        _field(packet, base, "Last lap (ms)", 0, "u32"),
        _field(packet, base, "Current lap (ms)", 4, "u32"),
        _field(packet, base, "Position", 32, "u8", status=pos_status, note=pos_note),
        _field(packet, base, "Lap number", 33, "u8"),
        _field(packet, base, "Sector", 36, "u8"),
        _field(packet, base, "Pit status", 34, "u8"),
        _field(packet, base, "Pit stops", 35, "u8"),
        _field(packet, base, "Lap distance (m)", 20, "f"),
        _field(packet, base, "Delta leader ms part", 17, "u16"),
        _field(packet, base, "Delta leader minutes", 19, "u8"),
    ]
    if front_ms is not None and front_min is not None and leader_ms is not None and leader_min is not None:
        rows.append(
            {
                "name": "Delta to leader (ms)",
                "offset": base + 17,
                "rel": 17,
                "type": "u16+u8",
                "raw": _hex_at(packet, base + 17, 3),
                "value": _delta_total_ms(int(leader_ms), int(leader_min)),
                "status": "ok",
                "note": "same sum the parser stores",
            }
        )
        rows.append(
            {
                "name": "Delta to car in front (ms)",
                "offset": base + 14,
                "rel": 14,
                "type": "u16+u8",
                "raw": _hex_at(packet, base + 14, 3),
                "value": _delta_total_ms(int(front_ms), int(front_min)),
                "status": "ok",
                "note": "same sum the parser stores",
            }
        )
    return rows


def _status_fields(packet: bytes, base: int, layout: UdpLayout) -> list[dict[str, Any]]:
    compound = layout.status_compound_offset
    energy = _num(packet, base + layout.status_ers_store_offset, "f")
    mode = _num(packet, base + layout.status_ers_deploy_offset, "u8")
    fuel = _num(packet, base + 5, "f")
    energy_status, energy_note = _range_status(energy, 0, MAX_ERS_J, "above 4,000,000 J means the float is misaligned")
    mode_status, mode_note = _range_status(mode, 0, 3, "deploy mode is only 0–3")
    fuel_status, fuel_note = _range_status(fuel, 0, 200, "fuel mass outside 0–200 kg")
    rows = [
        _field(packet, base, "Fuel mix", 2, "u8"),
        _field(packet, base, "Fuel in tank (kg)", 5, "f", status=fuel_status, note=fuel_note),
        _field(packet, base, "Fuel capacity (kg)", 9, "f"),
        _field(packet, base, "Fuel remaining laps", 13, "f"),
        _field(packet, base, "Actual compound", compound, "u8"),
        _field(packet, base, "Visual compound", compound + 1, "u8"),
        _field(packet, base, "Tyre age (laps)", compound + 2, "u8"),
        _field(
            packet,
            base,
            "ERS energy (J)",
            layout.status_ers_store_offset,
            "f",
            status=energy_status,
            note=energy_note,
        ),
        _field(
            packet,
            base,
            "ERS deploy mode",
            layout.status_ers_deploy_offset,
            "u8",
            status=mode_status,
            note=mode_note,
        ),
        _field(packet, base, "ERS harvested MGU-K (J)", layout.status_ers_mguk_offset, "f"),
        _field(packet, base, "ERS harvested MGU-H (J)", layout.status_ers_mguh_offset, "f"),
    ]
    if layout.status_ers_harvest_limit_offset >= 0:
        rows.append(
            _field(packet, base, "ERS harvest limit (J)", layout.status_ers_harvest_limit_offset, "f")
        )
    rows.append(_field(packet, base, "ERS deployed this lap (J)", layout.status_ers_deployed_offset, "f"))
    return rows


def _telemetry_fields(packet: bytes, base: int, layout: UdpLayout) -> list[dict[str, Any]]:
    rows = [
        _field(packet, base, "Speed (km/h)", 0, "u16"),
        _field(packet, base, "Throttle", 2, "f"),
        _field(packet, base, "Steer", 6, "f"),
        _field(packet, base, "Brake", 10, "f"),
        _field(packet, base, "Gear", 15, "i8"),
        _field(packet, base, "Engine RPM", 16, "u16"),
        _field(packet, base, "DRS", 18, "u8"),
    ]
    if layout.packet_format >= PACKET_FORMAT_2026:
        rows.append(_field(packet, base, "Engine temp (C)", 38, "u8"))
    else:
        rows.append(_field(packet, base, "Engine temp (C)", 38, "u16"))
    rows.append(_field(packet, base, "Tyre pressure RL (psi)", layout.tyre_pressure_offset, "f"))
    return rows


def _telemetry2_fields(packet: bytes, base: int) -> list[dict[str, Any]]:
    return [
        _field(packet, base, "Active aero mode", 0, "u8"),
        _field(packet, base, "Overtake available", 4, "u8"),
        _field(packet, base, "Overtake active", 5, "u8"),
        _field(packet, base, "2026 regulations", 8, "u8"),
    ]


def _session_fields(packet: bytes) -> list[dict[str, Any]]:
    base = PACKET_HEADER_SIZE
    return [
        _field(packet, base, "Weather", 0, "u8"),
        _field(packet, base, "Track temp (C)", 1, "i8"),
        _field(packet, base, "Air temp (C)", 2, "i8"),
        _field(packet, base, "Total laps", 3, "u8"),
        _field(packet, base, "Track length (m)", 4, "u16"),
        _field(packet, base, "Session type", 6, "u8"),
        _field(packet, base, "Track id", 7, "i8"),
    ]


def _player_base(packet: bytes, layout: UdpLayout, stride: int) -> Optional[int]:
    if len(packet) < 28:
        return None
    player = int(packet[27])
    base = PACKET_HEADER_SIZE + player * stride
    if base + stride > len(packet):
        return None
    return base


def inspect_packet(packet: bytes, received_at: float, now: float) -> Optional[dict[str, Any]]:
    if len(packet) < PACKET_HEADER_SIZE:
        return None
    layout = _layout_for_packet(packet)
    packet_id = int(packet[6])
    name = PACKET_NAMES.get(packet_id)
    if name is None:
        return None

    player = int(packet[27]) if len(packet) > 27 else None
    stride = {
        PACKET_ID_LAP_DATA: layout.lap_data_size,
        PACKET_ID_CAR_TELEMETRY: layout.car_telemetry_size,
        PACKET_ID_CAR_STATUS: layout.car_status_size,
        PACKET_ID_CAR_TELEMETRY_2: 10,
    }.get(packet_id)
    base = PACKET_HEADER_SIZE if packet_id == PACKET_ID_SESSION else None
    if stride is not None:
        base = _player_base(packet, layout, stride)

    fields: list[dict[str, Any]] = []
    note = ""
    if base is None:
        note = "player slot does not fit in this packet"
    elif packet_id == PACKET_ID_LAP_DATA:
        fields = _lap_fields(packet, base)
    elif packet_id == PACKET_ID_CAR_STATUS:
        fields = _status_fields(packet, base, layout)
    elif packet_id == PACKET_ID_CAR_TELEMETRY:
        fields = _telemetry_fields(packet, base, layout)
    elif packet_id == PACKET_ID_CAR_TELEMETRY_2:
        fields = _telemetry2_fields(packet, base)
    elif packet_id == PACKET_ID_SESSION:
        fields = _session_fields(packet)

    return {
        "packet_id": packet_id,
        "name": name,
        "packet_format": layout.packet_format,
        "max_cars": layout.max_cars,
        "stride": stride,
        "player_car_index": player,
        "car_base": base,
        "packet_bytes": len(packet),
        "age_s": round(max(0.0, now - received_at), 2),
        "note": note,
        "fields": fields,
    }


def build_snapshot(
    packets: dict[int, tuple[float, bytes]],
    *,
    listening: bool,
    packet_count: int,
    now: Optional[float] = None,
) -> dict[str, Any]:
    clock = time.time() if now is None else now
    newest: Optional[tuple[float, bytes]] = None
    sections: list[dict[str, Any]] = []
    for packet_id in WATCHED_IDS:
        item = packets.get(packet_id)
        if item is None:
            continue
        received_at, raw = item
        if newest is None or received_at > newest[0]:
            newest = (received_at, raw)
        inspected = inspect_packet(raw, received_at, clock)
        if inspected is not None:
            sections.append(inspected)

    header = _header_fields(newest[1]) if newest is not None else []
    return {
        "listening": listening,
        "packet_count": packet_count,
        "has_data": bool(sections),
        "header": header,
        "sections": sections,
    }
