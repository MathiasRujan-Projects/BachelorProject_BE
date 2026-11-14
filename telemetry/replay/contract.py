"""Frozen contract for UDP replay and automated race-engineer tests.

Recorders, assertion plugins, the harness and the CLI import this module.
They do not change it. The module is stdlib only: it does not open a socket,
a database, or the parser.

Capture point the recorder will use, not implemented here. ``UdpTelemetryListener``
reads one datagram with ``sock.recvfrom`` in ``telemetry/udp_listener.py`` and
then parses it. A raw capture stores those bytes and the source address from
that call. The packet id is the uint8 at byte 6. ``m_packetFormat`` is the
uint16 little-endian at bytes 0-1. The engineer consumes completed laps
through ``MemoryLapSource`` or ``DbLapSource``.

File ``capture.f1udp`` (little-endian)::

    b"F1UDP\\n"
    <one JSON metadata object>\\n
    record*
    record:
        recv_unix_ns       int64
        recv_monotonic_ns  int64
        source_host_len    uint16
        source_host        utf-8 bytes, the recvfrom host
        source_port        uint16
        payload_len        uint32
        payload            raw datagram bytes

``write_header`` / ``read_header`` own the magic and the metadata line.
``write_record`` / ``iter_records`` own the records at the current file
position. Call ``read_header`` before ``iter_records``.

Directory layout (``RECORDING_LAYOUT``)::

    recordings/<YYYYMMDD_HHMMSS>_<session_uid|unknown>/capture.f1udp
    recordings/<YYYYMMDD_HHMMSS>_<session_uid|unknown>/meta.json

``recordings/`` is gitignored. The stamp is UTC. The directory key is one
session uid in decimal, or ``unknown`` when the capture has not seen one yet.

Fidelity:

- ``raw_udp``: bytes as received. Played back through the socket and parser.
- ``reconstructed_udp``: synthetic datagrams built from stored rows. JSON
  must set ``synthetic`` to true. Still played through the socket and parser.
- ``processed``: lap and telemetry dicts. Bypasses the socket and the parser
  (``PROCESSED_BYPASS``) and feeds a lap source.

The CLI loads ``telemetry.replay.harness`` lazily and calls ``run_scenario``,
``run_all`` and ``compare``. Those names are the ``Harness`` protocol.
``compare`` classifies each difference with ``classify_change`` and returns
the dict built by ``compare_result``.
"""
from __future__ import annotations

import ipaddress
import json
import math
import os
import struct
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, BinaryIO, Callable, Iterator, Mapping, Protocol, Sequence

REPLAY_FORMAT_VERSION = 1

RECORDINGS_ROOT = "recordings"
CAPTURE_FILENAME = "capture.f1udp"
METADATA_FILENAME = "meta.json"
REPORT_FILENAME = "report.json"
RECORDING_LAYOUT = (
    "recordings/<YYYYMMDD_HHMMSS>_<session_uid|unknown>/"
    "{capture.f1udp,meta.json}"
)
HARNESS_MODULE = "telemetry.replay.harness"

LIVE_UDP_PORT = 20777
LIVE_DATABASE_NAME = "telemetry"
_PG_ENABLED = "F1_PG_ENABLED"
_PG_DATABASE = "F1_PG_DATABASE"
_ENABLED_VALUES = frozenset({"1", "true", "yes", "on"})

# F1 25/26 header. Same layout as telemetry.parser.HEADER_FORMAT "<HBBBBBQfIIBB".
PACKET_FORMAT_OFFSET = 0
GAME_YEAR_OFFSET = 2
PACKET_ID_OFFSET = 6
HEADER_SIZE = 29

MAX_HOST_BYTES = 255
MAX_PAYLOAD_BYTES = 65535
MAX_METADATA_BYTES = 1_048_576
_INT64_MIN = -1 << 63
_INT64_MAX = (1 << 63) - 1
_UINT64_MAX = (1 << 64) - 1

_MAGIC_LINE = b"F1UDP\n"
_RECORD_HEAD = struct.Struct("<qqH")
_RECORD_TAIL = struct.Struct("<HI")

PACE_SESSION_TIME = "session_time"
PACE_AS_RECEIVED = "as_received"
PACE_FLAT = "flat"
PACES = (PACE_SESSION_TIME, PACE_AS_RECEIVED, PACE_FLAT)

SEVERITY_FAIL = "fail"
SEVERITY_WARN = "warn"
SEVERITY_INFO = "info"
SEVERITIES = (SEVERITY_FAIL, SEVERITY_WARN, SEVERITY_INFO)

CLASS_EXPECTED_IMPROVEMENT = "expected_improvement"
CLASS_UNEXPECTED_DIFFERENCE = "unexpected_difference"
CLASS_REGRESSION = "regression"
COMPARE_CLASSIFICATIONS = (
    CLASS_EXPECTED_IMPROVEMENT,
    CLASS_UNEXPECTED_DIFFERENCE,
    CLASS_REGRESSION,
)

TAG_RED_FLAG = "red_flag"
TAG_PIT = "pit"
TAG_BATTLE = "battle"
TAG_MULTI_CIRCUIT = "multi_circuit"

COMPONENT_SOCKET = "socket"
COMPONENT_PARSER = "parser"
PROCESSED_BYPASS = (COMPONENT_SOCKET, COMPONENT_PARSER)

_LATENCY_KEYS = ("count", "min", "max", "mean", "p50", "p95")


class ReplayContractError(ValueError):
    """Invalid capture, scenario, report, or classification."""


class ReplaySafetyError(ReplayContractError):
    """Replay target or database would touch the live system.

    Raised before any socket send or database connection. This module never
    opens either one.
    """


class Fidelity(Enum):
    """How close a capture or scenario is to the live UDP socket.

    ``RECONSTRUCTED_UDP`` is synthetic. Its JSON document must set
    ``synthetic`` to true. ``PROCESSED`` skips ``PROCESSED_BYPASS``.
    """

    RAW_UDP = "raw_udp"
    RECONSTRUCTED_UDP = "reconstructed_udp"
    PROCESSED = "processed"


def read_packet_format(payload: bytes) -> int | None:
    """``m_packetFormat`` uint16 little-endian at bytes 0-1, or None if short."""
    if len(payload) < PACKET_FORMAT_OFFSET + 2:
        return None
    return struct.unpack_from("<H", payload, PACKET_FORMAT_OFFSET)[0]


def read_packet_id(payload: bytes) -> int | None:
    """Packet id uint8 at byte 6, or None if the datagram is shorter than 7 bytes."""
    if len(payload) <= PACKET_ID_OFFSET:
        return None
    return payload[PACKET_ID_OFFSET]


def _as_bool(name: str, value: object) -> bool:
    if not isinstance(value, bool):
        raise ReplayContractError(f"{name} must be a bool")
    return value


def _as_int(name: str, value: object, *, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ReplayContractError(f"{name} must be an int")
    if value < minimum or value > maximum:
        raise ReplayContractError(f"{name} is out of range")
    return value


def _as_optional_int(name: str, value: object, *, minimum: int, maximum: int) -> int | None:
    if value is None:
        return None
    return _as_int(name, value, minimum=minimum, maximum=maximum)


def _as_uint64(name: str, value: object) -> int:
    return _as_int(name, value, minimum=0, maximum=_UINT64_MAX)


def _as_number(name: str, value: object, *, minimum: float | None = None) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ReplayContractError(f"{name} must be a number")
    number = float(value)
    if not math.isfinite(number):
        raise ReplayContractError(f"{name} must be finite")
    if minimum is not None and number < minimum:
        raise ReplayContractError(f"{name} is out of range")
    return number


def _as_optional_number(name: str, value: object) -> float | None:
    if value is None:
        return None
    return _as_number(name, value)


def _as_text(name: str, value: object, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        raise ReplayContractError(f"{name} must be a string")
    if value.strip() != value:
        raise ReplayContractError(f"{name} must not have surrounding whitespace")
    if not allow_empty and value == "":
        raise ReplayContractError(f"{name} must not be empty")
    if any(char.isspace() for char in value) and not allow_empty:
        raise ReplayContractError(f"{name} must not contain whitespace")
    return value


def _as_note(name: str, value: object) -> str:
    if not isinstance(value, str):
        raise ReplayContractError(f"{name} must be a string")
    if "\n" in value or "\r" in value:
        raise ReplayContractError(f"{name} must be a single line")
    return value


def _optional_phrase(name: str, value: object) -> str | None:
    """A string that may contain spaces, or None. No surrounding whitespace."""
    if value is None:
        return None
    if not isinstance(value, str) or value.strip() != value:
        raise ReplayContractError(f"{name} must be a string")
    if "\n" in value or "\r" in value:
        raise ReplayContractError(f"{name} must be a single line")
    return value


def _coerce_fidelity(value: object) -> Fidelity:
    if isinstance(value, Fidelity):
        return value
    if isinstance(value, str):
        for item in Fidelity:
            if value == item.value:
                return item
    raise ReplayContractError(
        "fidelity must be raw_udp, reconstructed_udp, or processed"
    )


def _json_copy(value: object, name: str) -> Any:
    try:
        copied = json.loads(json.dumps(value))
    except (TypeError, ValueError) as exc:
        raise ReplayContractError(f"{name} must be JSON data") from exc
    return copied


def _string_key_object(value: object, name: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ReplayContractError(f"{name} must be an object")
    if any(not isinstance(key, str) for key in value):
        raise ReplayContractError(f"{name} keys must be strings")
    return _json_copy(value, name)


def _load_json_object(data: str | Mapping[str, Any]) -> dict[str, Any]:
    if isinstance(data, str):
        try:
            payload = json.loads(data)
        except json.JSONDecodeError as exc:
            raise ReplayContractError("document is not JSON") from exc
    elif isinstance(data, Mapping):
        payload = dict(data)
    else:
        raise ReplayContractError("document must be a JSON object or text")
    if not isinstance(payload, dict):
        raise ReplayContractError("document must be a JSON object")
    return payload


def _require_keys(payload: Mapping[str, Any], keys: Sequence[str], name: str) -> None:
    missing = [key for key in keys if key not in payload]
    unknown = [key for key in payload if key not in keys]
    if missing or unknown:
        raise ReplayContractError(
            f"{name} keys mismatch; missing {missing}, unknown {unknown}"
        )


def _require_format_version(payload: Mapping[str, Any]) -> None:
    version = payload.get("replay_format_version")
    if version != REPLAY_FORMAT_VERSION:
        raise ReplayContractError(
            f"replay_format_version must be {REPLAY_FORMAT_VERSION}"
        )


def _synthetic_matches(payload: Mapping[str, Any], fidelity: Fidelity) -> None:
    if not isinstance(payload.get("synthetic"), bool):
        raise ReplayContractError("synthetic must be a bool")
    labelled = fidelity is Fidelity.RECONSTRUCTED_UDP
    if payload["synthetic"] is not labelled:
        if labelled:
            raise ReplayContractError("RECONSTRUCTED_UDP must be labelled synthetic")
        raise ReplayContractError("synthetic is true only for RECONSTRUCTED_UDP")


def _synthetic_data_ok(payload: Mapping[str, Any], fidelity: Fidelity) -> bool:
    """Scenario and report label check.

    ``synthetic`` is true for any synthetic data: reconstructed bytes, or a
    processed source whose data is generated (``data_origin`` synthetic).
    RECONSTRUCTED_UDP must still be labelled synthetic. Capture metadata keeps
    the stricter ``_synthetic_matches``. Returns the file's flag.
    """
    if not isinstance(payload.get("synthetic"), bool):
        raise ReplayContractError("synthetic must be a bool")
    if fidelity is Fidelity.RECONSTRUCTED_UDP and payload["synthetic"] is not True:
        raise ReplayContractError("RECONSTRUCTED_UDP must be labelled synthetic")
    return bool(payload["synthetic"])


COVERAGE_REAL = "real"
COVERAGE_PARTIAL = "partial"
COVERAGE_SYNTHETIC = "synthetic"
COVERAGE_NONE = "none"
COVERAGES = (COVERAGE_REAL, COVERAGE_PARTIAL, COVERAGE_SYNTHETIC, COVERAGE_NONE)
RESULT_PASS = "pass"
RESULT_FAIL = "fail"
RESULT_SKIP = "skip"
RESULTS = (RESULT_PASS, RESULT_FAIL, RESULT_SKIP)


def _parse_utc(value: object) -> str:
    if not isinstance(value, str) or value.strip() != value or value == "":
        raise ReplayContractError("created_utc must be an ISO-8601 UTC timestamp")
    text = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise ReplayContractError("created_utc must be an ISO-8601 UTC timestamp") from exc
    if parsed.tzinfo is None:
        raise ReplayContractError("created_utc must be timezone-aware")
    utc = parsed.astimezone(timezone.utc).replace(tzinfo=timezone.utc)
    rendered = utc.isoformat().replace("+00:00", "Z")
    return rendered


def _document(payload: dict[str, Any]) -> str:
    try:
        return json.dumps(payload, indent=2, sort_keys=True) + "\n"
    except TypeError as exc:
        raise ReplayContractError("document is not JSON serializable") from exc


def _read_exact(fp: BinaryIO, size: int) -> bytes:
    if size == 0:
        return b""
    chunks: list[bytes] = []
    remaining = size
    while remaining:
        block = fp.read(remaining)
        if not block:
            raise ReplayContractError("unexpected end of capture")
        if not isinstance(block, (bytes, bytearray)):
            raise ReplayContractError("capture file must be binary")
        chunks.append(bytes(block))
        remaining -= len(block)
    return b"".join(chunks)


def _read_some(fp: BinaryIO, size: int) -> bytes | None:
    """Read ``size`` bytes. None means clean EOF before the first byte."""
    block = fp.read(size)
    if block is None:
        raise ReplayContractError("capture file must be binary")
    if block == b"":
        return None
    if not isinstance(block, (bytes, bytearray)):
        raise ReplayContractError("capture file must be binary")
    data = bytearray(block)
    while len(data) < size:
        extra = fp.read(size - len(data))
        if not extra:
            raise ReplayContractError("truncated capture record")
        data.extend(extra)
    return bytes(data)


def _read_line(fp: BinaryIO) -> bytes:
    data = bytearray()
    while len(data) <= MAX_METADATA_BYTES:
        char = fp.read(1)
        if not char:
            raise ReplayContractError("capture metadata line has no newline")
        if not isinstance(char, (bytes, bytearray)):
            raise ReplayContractError("capture file must be binary")
        if char == b"\n":
            if data.endswith(b"\r"):
                data.pop()
            return bytes(data)
        data.extend(char)
    raise ReplayContractError("capture metadata line is too long")


@dataclass(frozen=True)
class CaptureRecord:
    """One datagram as returned by ``recvfrom``, plus both receive clocks.

    ``recv_unix_ns`` is wall time. ``recv_monotonic_ns`` is the monotonic
    clock used to reproduce ``as_received`` gaps. ``source_host`` and
    ``source_port`` are the recvfrom address, not the listener bind address.
    """

    recv_unix_ns: int
    recv_monotonic_ns: int
    source_host: str
    source_port: int
    payload: bytes

    def __post_init__(self) -> None:
        unix_ns = _as_int(
            "recv_unix_ns", self.recv_unix_ns, minimum=_INT64_MIN, maximum=_INT64_MAX
        )
        mono_ns = _as_int(
            "recv_monotonic_ns",
            self.recv_monotonic_ns,
            minimum=_INT64_MIN,
            maximum=_INT64_MAX,
        )
        host = _as_text("source_host", self.source_host)
        if len(host.encode("utf-8")) > MAX_HOST_BYTES:
            raise ReplayContractError("source_host is too long")
        port = _as_int("source_port", self.source_port, minimum=0, maximum=65535)
        if not isinstance(self.payload, bytes):
            raise ReplayContractError("payload must be bytes")
        if len(self.payload) > MAX_PAYLOAD_BYTES:
            raise ReplayContractError("payload is larger than a UDP datagram")
        object.__setattr__(self, "recv_unix_ns", unix_ns)
        object.__setattr__(self, "recv_monotonic_ns", mono_ns)
        object.__setattr__(self, "source_host", host)
        object.__setattr__(self, "source_port", port)

    @property
    def source_address(self) -> tuple[str, int]:
        return (self.source_host, self.source_port)

    @property
    def payload_len(self) -> int:
        return len(self.payload)


def write_header(fp: BinaryIO, metadata: CaptureMetadata) -> None:
    """Write the magic line and one compact JSON metadata line."""
    if not isinstance(metadata, CaptureMetadata):
        raise ReplayContractError("metadata must be a CaptureMetadata")
    encoded = json.dumps(
        metadata.to_dict(), separators=(",", ":"), sort_keys=True
    ).encode("utf-8")
    if b"\n" in encoded or b"\r" in encoded:
        raise ReplayContractError("metadata JSON must be a single line")
    fp.write(_MAGIC_LINE)
    fp.write(encoded)
    fp.write(b"\n")


def read_header(fp: BinaryIO) -> CaptureMetadata:
    """Read the magic and metadata line. The file is left on the first record."""
    magic = _read_exact(fp, len(_MAGIC_LINE))
    if magic != _MAGIC_LINE:
        raise ReplayContractError("capture magic is not F1UDP")
    line = _read_line(fp)
    try:
        payload = json.loads(line.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ReplayContractError("capture metadata line is not JSON") from exc
    if not isinstance(payload, dict):
        raise ReplayContractError("capture metadata must be a JSON object")
    return CaptureMetadata.from_dict(payload)


def write_record(fp: BinaryIO, record: CaptureRecord) -> None:
    """Append one little-endian length-prefixed datagram record."""
    if not isinstance(record, CaptureRecord):
        raise ReplayContractError("record must be a CaptureRecord")
    host = record.source_host.encode("utf-8")
    fp.write(_RECORD_HEAD.pack(record.recv_unix_ns, record.recv_monotonic_ns, len(host)))
    fp.write(host)
    fp.write(_RECORD_TAIL.pack(record.source_port, len(record.payload)))
    fp.write(record.payload)


def iter_records(fp: BinaryIO) -> Iterator[CaptureRecord]:
    """Yield records from the current position until clean EOF.

    The caller has already consumed the header with ``read_header``. A partial
    record raises ``ReplayContractError``.
    """
    while True:
        head = _read_some(fp, _RECORD_HEAD.size)
        if head is None:
            return
        recv_unix_ns, recv_monotonic_ns, host_len = _RECORD_HEAD.unpack(head)
        if host_len == 0 or host_len > MAX_HOST_BYTES:
            raise ReplayContractError("capture record has an invalid source host length")
        try:
            source_host = _read_exact(fp, host_len).decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ReplayContractError("capture record source host is not utf-8") from exc
        source_port, payload_len = _RECORD_TAIL.unpack(_read_exact(fp, _RECORD_TAIL.size))
        if payload_len > MAX_PAYLOAD_BYTES:
            raise ReplayContractError("capture record payload is larger than a UDP datagram")
        payload = _read_exact(fp, payload_len)
        yield CaptureRecord(
            recv_unix_ns=recv_unix_ns,
            recv_monotonic_ns=recv_monotonic_ns,
            source_host=source_host,
            source_port=source_port,
            payload=payload,
        )


_METADATA_KEYS = (
    "replay_format_version",
    "capture_version",
    "created_utc",
    "host",
    "port",
    "packet_format",
    "game_year",
    "session_uids",
    "packet_id_counts",
    "record_count",
    "dropped_count",
    "notes",
    "fidelity",
    "synthetic",
)


@dataclass(frozen=True)
class CaptureMetadata:
    """Sidecar and ``.f1udp`` header describing one capture directory.

    ``host`` and ``port`` are the listener bind address. Per-datagram sources
    live on ``CaptureRecord``. ``packet_format`` and ``game_year`` are the
    first header values seen. ``session_uids`` are the unsigned wire values
    (0 .. 2**64-1), not the signed BIGINT stored in Postgres.
    ``packet_id_counts`` keys are the uint8 at byte 6. ``record_count`` and
    ``dropped_count`` are the writer's totals; the reader does not recompute them.
    """

    created_utc: str
    host: str
    port: int
    fidelity: Fidelity
    capture_version: int = REPLAY_FORMAT_VERSION
    packet_format: int | None = None
    game_year: int | None = None
    session_uids: tuple[int, ...] = ()
    packet_id_counts: dict[int, int] = field(default_factory=dict)
    record_count: int = 0
    dropped_count: int = 0
    notes: str = ""

    def __post_init__(self) -> None:
        created = _parse_utc(self.created_utc)
        host = _as_text("host", self.host)
        port = _as_int("port", self.port, minimum=0, maximum=65535)
        fidelity = _coerce_fidelity(self.fidelity)
        version = _as_int(
            "capture_version",
            self.capture_version,
            minimum=REPLAY_FORMAT_VERSION,
            maximum=REPLAY_FORMAT_VERSION,
        )
        packet_format = _as_optional_int(
            "packet_format", self.packet_format, minimum=0, maximum=65535
        )
        game_year = _as_optional_int("game_year", self.game_year, minimum=0, maximum=255)
        if isinstance(self.session_uids, (str, bytes)) or not isinstance(
            self.session_uids, Sequence
        ):
            raise ReplayContractError("session_uids must be a list of ints")
        session_uids = tuple(_as_uint64("session_uid", item) for item in self.session_uids)
        counts = _packet_id_counts(self.packet_id_counts)
        record_count = _as_int("record_count", self.record_count, minimum=0, maximum=_INT64_MAX)
        dropped_count = _as_int(
            "dropped_count", self.dropped_count, minimum=0, maximum=_INT64_MAX
        )
        notes = _as_note("notes", self.notes)
        object.__setattr__(self, "created_utc", created)
        object.__setattr__(self, "host", host)
        object.__setattr__(self, "port", port)
        object.__setattr__(self, "fidelity", fidelity)
        object.__setattr__(self, "capture_version", version)
        object.__setattr__(self, "packet_format", packet_format)
        object.__setattr__(self, "game_year", game_year)
        object.__setattr__(self, "session_uids", session_uids)
        object.__setattr__(self, "packet_id_counts", counts)
        object.__setattr__(self, "record_count", record_count)
        object.__setattr__(self, "dropped_count", dropped_count)
        object.__setattr__(self, "notes", notes)

    @property
    def synthetic(self) -> bool:
        return self.fidelity is Fidelity.RECONSTRUCTED_UDP

    def to_dict(self) -> dict[str, Any]:
        return {
            "replay_format_version": REPLAY_FORMAT_VERSION,
            "capture_version": self.capture_version,
            "created_utc": self.created_utc,
            "host": self.host,
            "port": self.port,
            "packet_format": self.packet_format,
            "game_year": self.game_year,
            "session_uids": list(self.session_uids),
            "packet_id_counts": {str(key): value for key, value in sorted(self.packet_id_counts.items())},
            "record_count": self.record_count,
            "dropped_count": self.dropped_count,
            "notes": self.notes,
            "fidelity": self.fidelity.value,
            "synthetic": self.synthetic,
        }

    def to_json(self) -> str:
        """Pretty JSON for ``meta.json``, including the synthetic label."""
        return _document(self.to_dict())

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> CaptureMetadata:
        _require_keys(payload, _METADATA_KEYS, "capture metadata")
        _require_format_version(payload)
        fidelity = _coerce_fidelity(payload["fidelity"])
        _synthetic_matches(payload, fidelity)
        counts = _packet_id_counts(payload["packet_id_counts"])
        uids = payload["session_uids"]
        if not isinstance(uids, list):
            raise ReplayContractError("session_uids must be a list of ints")
        return cls(
            created_utc=payload["created_utc"],
            host=payload["host"],
            port=payload["port"],
            fidelity=fidelity,
            capture_version=payload["capture_version"],
            packet_format=payload["packet_format"],
            game_year=payload["game_year"],
            session_uids=tuple(uids),
            packet_id_counts=counts,
            record_count=payload["record_count"],
            dropped_count=payload["dropped_count"],
            notes=payload["notes"],
        )

    @classmethod
    def from_json(cls, data: str | Mapping[str, Any]) -> CaptureMetadata:
        return cls.from_dict(_load_json_object(data))


def _packet_id_counts(value: object) -> dict[int, int]:
    if not isinstance(value, dict):
        raise ReplayContractError("packet_id_counts must be an object")
    counts: dict[int, int] = {}
    for key, count in value.items():
        if isinstance(key, str):
            if not key.isdigit() or str(int(key)) != key:
                raise ReplayContractError("packet_id_counts keys must be decimal packet ids")
            packet_id = int(key)
        else:
            packet_id = key
        packet_id = _as_int("packet_id", packet_id, minimum=0, maximum=255)
        counts[packet_id] = _as_int("packet_id count", count, minimum=0, maximum=_INT64_MAX)
    return counts


def recording_directory(created_utc: str, session_uid: int | None) -> str:
    """Relative directory matching ``RECORDING_LAYOUT``.

    ``created_utc`` is normalized to UTC. ``session_uid`` is the decimal
    directory key, or ``unknown`` when it is None. This does not create the
    directory.
    """
    created = _parse_utc(created_utc)
    stamp = datetime.fromisoformat(created.replace("Z", "+00:00")).strftime("%Y%m%d_%H%M%S")
    if session_uid is None:
        label = "unknown"
    else:
        label = str(_as_uint64("session_uid", session_uid))
    return f"{RECORDINGS_ROOT}/{stamp}_{label}"


@dataclass(frozen=True)
class ScenarioAssertion:
    """One named check the harness runs after a scenario, with its params."""

    name: str
    params: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        name = _as_text("assertion name", self.name)
        params = _string_key_object(self.params, "assertion params")
        object.__setattr__(self, "name", name)
        object.__setattr__(self, "params", params)

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "params": self.params}


_ASSERTION_KEYS = ("name", "params")
_SCENARIO_KEYS = (
    "replay_format_version",
    "id",
    "description",
    "synthetic",
    "source_path",
    "session_uid",
    "track",
    "pace",
    "speed",
    "expected",
    "assertions",
    "tags",
)


def _scenario_assertions(value: object) -> tuple[ScenarioAssertion, ...]:
    if not isinstance(value, list):
        raise ReplayContractError("assertions must be a list")
    items: list[ScenarioAssertion] = []
    for item in value:
        if not isinstance(item, dict):
            raise ReplayContractError("assertion must be an object with name and params")
        _require_keys(item, _ASSERTION_KEYS, "assertion")
        items.append(ScenarioAssertion(name=item["name"], params=item["params"]))
    return tuple(items)


def _tags(value: object) -> tuple[str, ...]:
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        raise ReplayContractError("tags must be a list of strings")
    tags = tuple(_as_text("tag", item) for item in value)
    if len(set(tags)) != len(tags):
        raise ReplayContractError("tags must be unique")
    return tags


@dataclass(frozen=True)
class Scenario:
    """One replay case.

    JSON accepts ``fidelity`` or ``mode`` for the same value. When both are
    present they must agree. ``pace`` is ``session_time`` (follow
    ``m_sessionTime``), ``as_received`` (follow capture receive gaps) or
    ``flat`` (ignore original gaps). ``speed`` is a multiplier for the first
    two and packets per second for ``flat``. It is always a finite number
    greater than zero.

    ``tags`` select suites. A scenario matches ``run_all(..., tags=wanted)``
    when ``wanted`` is None, or when any of its tags is in ``wanted``.
    An empty ``wanted`` selects nothing. Recommended tags are
    ``red_flag``, ``pit``, ``battle`` and ``multi_circuit``; other tags are
    allowed so a suite can select on them without a contract change.

    ``source_path`` is a path string. This loader does not open it and does
    not require the file to exist. ``session_uid`` is the unsigned wire value,
    or None.
    """

    id: str
    description: str
    fidelity: Fidelity
    source_path: str
    pace: str
    speed: float
    session_uid: int | None = None
    track: str | None = None
    expected: dict[str, Any] = field(default_factory=dict)
    assertions: tuple[ScenarioAssertion, ...] = ()
    tags: tuple[str, ...] = ()
    # True when the file labels the data synthetic (generated laps), apart from fidelity.
    data_synthetic: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.data_synthetic, bool):
            raise ReplayContractError("data_synthetic must be a bool")
        scenario_id = _as_text("id", self.id)
        if "/" in scenario_id or "\\" in scenario_id:
            raise ReplayContractError("id must not be a path")
        if not isinstance(self.description, str) or "\n" in self.description or "\r" in self.description:
            raise ReplayContractError("description must be a single-line string")
        description = self.description
        fidelity = _coerce_fidelity(self.fidelity)
        source_path = self.source_path
        if (
            not isinstance(source_path, str)
            or source_path == ""
            or source_path.strip() != source_path
            or "\x00" in source_path
        ):
            raise ReplayContractError("source_path must be a non-empty path string")
        session_uid = (
            None if self.session_uid is None else _as_uint64("session_uid", self.session_uid)
        )
        # Track names such as "Saudi Arabia" contain spaces.
        if self.track is None:
            track = None
        elif not isinstance(self.track, str) or self.track.strip() != self.track or self.track == "":
            raise ReplayContractError("track must be a non-empty string")
        else:
            track = self.track
        if self.pace not in PACES:
            raise ReplayContractError("pace must be session_time, as_received, or flat")
        speed = _as_number("speed", self.speed, minimum=0.0)
        if speed <= 0:
            raise ReplayContractError("speed must be greater than 0")
        expected = _string_key_object(self.expected, "expected")
        if isinstance(self.assertions, (str, bytes)) or not isinstance(self.assertions, Sequence):
            raise ReplayContractError("assertions must be a list")
        assertions = tuple(
            item if isinstance(item, ScenarioAssertion) else _assertion_from_value(item)
            for item in self.assertions
        )
        tags = _tags(self.tags)
        object.__setattr__(self, "id", scenario_id)
        object.__setattr__(self, "description", description)
        object.__setattr__(self, "fidelity", fidelity)
        object.__setattr__(self, "source_path", source_path)
        object.__setattr__(self, "session_uid", session_uid)
        object.__setattr__(self, "track", track)
        object.__setattr__(self, "speed", speed)
        object.__setattr__(self, "expected", expected)
        object.__setattr__(self, "assertions", assertions)
        object.__setattr__(self, "tags", tags)

    @property
    def mode(self) -> str:
        """Same value as ``fidelity``. Scenario files may use either name."""
        return self.fidelity.value

    @property
    def synthetic(self) -> bool:
        """Synthetic bytes (RECONSTRUCTED_UDP) or synthetic data (file flag or ``data_origin``)."""
        return (
            self.fidelity is Fidelity.RECONSTRUCTED_UDP
            or self.data_synthetic
            or self.expected.get("data_origin") == "synthetic"
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "replay_format_version": REPLAY_FORMAT_VERSION,
            "id": self.id,
            "description": self.description,
            "fidelity": self.fidelity.value,
            "mode": self.mode,
            "synthetic": self.synthetic,
            "source_path": self.source_path,
            "session_uid": self.session_uid,
            "track": self.track,
            "pace": self.pace,
            "speed": self.speed,
            "expected": self.expected,
            "assertions": [item.to_dict() for item in self.assertions],
            "tags": list(self.tags),
        }

    def to_json(self) -> str:
        return _document(self.to_dict())

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> Scenario:
        if not isinstance(payload, Mapping):
            raise ReplayContractError("scenario must be an object")
        data = dict(payload)
        if "fidelity" in data and "mode" in data and data["fidelity"] != data["mode"]:
            raise ReplayContractError("fidelity and mode disagree")
        if "fidelity" not in data and "mode" in data:
            data["fidelity"] = data["mode"]
        data.pop("mode", None)
        _require_keys(data, _SCENARIO_KEYS + ("fidelity",), "scenario")
        _require_format_version(data)
        fidelity = _coerce_fidelity(data["fidelity"])
        flagged = _synthetic_data_ok(data, fidelity)
        return cls(
            id=data["id"],
            description=data["description"],
            fidelity=fidelity,
            source_path=data["source_path"],
            pace=data["pace"],
            speed=data["speed"],
            session_uid=data["session_uid"],
            track=data["track"],
            expected=data["expected"],
            assertions=_scenario_assertions(data["assertions"]),
            tags=data["tags"],
            data_synthetic=flagged and fidelity is not Fidelity.RECONSTRUCTED_UDP,
        )

    @classmethod
    def from_json(cls, data: str | Mapping[str, Any]) -> Scenario:
        return cls.from_dict(_load_json_object(data))

    @classmethod
    def load(cls, path: str | os.PathLike[str]) -> Scenario:
        """Read a scenario JSON file and validate it. Does not open ``source_path``."""
        text = os.fspath(path)
        with open(text, encoding="utf-8") as handle:
            return cls.from_json(handle.read())


def _assertion_from_value(value: object) -> ScenarioAssertion:
    if not isinstance(value, Mapping):
        raise ReplayContractError("assertion must be an object with name and params")
    _require_keys(value, _ASSERTION_KEYS, "assertion")
    return ScenarioAssertion(name=value["name"], params=value["params"])


@dataclass(frozen=True)
class ReplayEvent:
    """One observation a harness may log while a scenario runs.

    ``t_session`` is game session time in seconds. ``t_replay`` is seconds
    since replay start. ``data`` is a JSON object. Events are not a field of
    ``ReplayReport``; a harness stores them beside the report when it needs a
    timeline.
    """

    kind: str
    t_session: float | None
    t_replay: float | None
    lap: int | None
    data: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        kind = _as_text("kind", self.kind)
        t_session = _as_optional_number("t_session", self.t_session)
        t_replay = _as_optional_number("t_replay", self.t_replay)
        lap = _as_optional_int("lap", self.lap, minimum=0, maximum=10_000)
        data = _string_key_object(self.data, "data")
        object.__setattr__(self, "kind", kind)
        object.__setattr__(self, "t_session", t_session)
        object.__setattr__(self, "t_replay", t_replay)
        object.__setattr__(self, "lap", lap)
        object.__setattr__(self, "data", data)

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "t_session": self.t_session,
            "t_replay": self.t_replay,
            "lap": self.lap,
            "data": self.data,
        }


@dataclass(frozen=True)
class AssertionResult:
    """Outcome of one registered assertion. ``severity`` is fail, warn, or info."""

    name: str
    passed: bool
    detail: str
    severity: str

    def __post_init__(self) -> None:
        name = _as_text("name", self.name)
        passed = _as_bool("passed", self.passed)
        if not isinstance(self.detail, str):
            raise ReplayContractError("detail must be a string")
        if self.severity not in SEVERITIES:
            raise ReplayContractError("severity must be fail, warn, or info")
        object.__setattr__(self, "name", name)
        object.__setattr__(self, "passed", passed)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "passed": self.passed,
            "detail": self.detail,
            "severity": self.severity,
        }


_RESULT_KEYS = ("name", "passed", "detail", "severity")


@dataclass(frozen=True)
class LapProcessed:
    """One lap the engineer finished. ``action`` and ``radio_code`` may be null."""

    lap: int
    action: str | None = None
    radio_code: str | None = None

    def __post_init__(self) -> None:
        lap = _as_int("lap", self.lap, minimum=0, maximum=10_000)
        action = None if self.action is None else _as_text("action", self.action)
        radio_code = None if self.radio_code is None else _as_text("radio_code", self.radio_code)
        object.__setattr__(self, "lap", lap)
        object.__setattr__(self, "action", action)
        object.__setattr__(self, "radio_code", radio_code)

    def to_dict(self) -> dict[str, Any]:
        return {"lap": self.lap, "action": self.action, "radio_code": self.radio_code}


_LAP_KEYS = ("lap", "action", "radio_code")
_RADIO_KEYS = ("event_id", "code", "priority", "outcome")


@dataclass(frozen=True)
class RadioEvent:
    """One engineer radio row. ``priority`` is the playback priority."""

    event_id: str
    code: str | None = None
    priority: int | None = None
    outcome: str | None = None

    def __post_init__(self) -> None:
        event_id = _as_text("event_id", self.event_id)
        code = _optional_phrase("code", self.code)
        priority = _as_optional_int("priority", self.priority, minimum=0, maximum=1000)
        outcome = _optional_phrase("outcome", self.outcome)
        object.__setattr__(self, "event_id", event_id)
        object.__setattr__(self, "code", code)
        object.__setattr__(self, "priority", priority)
        object.__setattr__(self, "outcome", outcome)

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_id": self.event_id,
            "code": self.code,
            "priority": self.priority,
            "outcome": self.outcome,
        }


@dataclass(frozen=True)
class LatencyStats:
    """Milliseconds. ``count`` 0 means the other fields are null."""

    count: int = 0
    min: float | None = None
    max: float | None = None
    mean: float | None = None
    p50: float | None = None
    p95: float | None = None

    def __post_init__(self) -> None:
        count = _as_int("latency count", self.count, minimum=0, maximum=_INT64_MAX)
        values = {
            "min": _as_optional_number("latency min", self.min),
            "max": _as_optional_number("latency max", self.max),
            "mean": _as_optional_number("latency mean", self.mean),
            "p50": _as_optional_number("latency p50", self.p50),
            "p95": _as_optional_number("latency p95", self.p95),
        }
        if count == 0 and any(item is not None for item in values.values()):
            raise ReplayContractError("latency stats are null when count is 0")
        object.__setattr__(self, "count", count)
        for key, item in values.items():
            object.__setattr__(self, key, item)

    def to_dict(self) -> dict[str, Any]:
        return {
            "count": self.count,
            "min": self.min,
            "max": self.max,
            "mean": self.mean,
            "p50": self.p50,
            "p95": self.p95,
        }


def _components(value: object, name: str) -> tuple[str, ...]:
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        raise ReplayContractError(f"{name} must be a list of strings")
    items = tuple(_as_text(name, item) for item in value)
    if len(set(items)) != len(items):
        raise ReplayContractError(f"{name} must be unique")
    return items


def _object_list(value: object, name: str) -> tuple[dict[str, Any], ...]:
    if not isinstance(value, list):
        raise ReplayContractError(f"{name} must be a list")
    items: list[dict[str, Any]] = []
    for item in value:
        items.append(_string_key_object(item, name))
    return tuple(items)


_REPORT_KEYS = (
    "replay_format_version",
    "scenario_id",
    "fidelity",
    "synthetic",
    "code_sha",
    "started_unix_ns",
    "duration_s",
    "packets_sent",
    "packets_parsed",
    "unknown_packet_ids",
    "laps_processed",
    "session_transitions",
    "radio_events",
    "talkback",
    "exceptions",
    "latency_ms",
    "queue_backlog_max",
    "assertions",
    "components_exercised",
    "components_bypassed",
)
# Optional so reports written before these keys existed still load.
_REPORT_OPTIONAL_KEYS = ("result", "coverage", "coverage_gaps")


@dataclass(frozen=True)
class ReplayReport:
    """Result of one scenario run.

    ``laps_processed`` items are ``{lap, action, radio_code}``.
    ``radio_events`` items are ``{event_id, code, priority, outcome}``.
    ``session_transitions``, ``talkback`` and ``exceptions`` are lists of
    JSON objects; their keys are owned by the harness. ``latency_ms`` uses
    ``count``, ``min``, ``max``, ``mean``, ``p50`` and ``p95``, in milliseconds.
    ``components_exercised`` and ``components_bypassed`` are string names.
    Processed runs list ``socket`` and ``parser`` in ``components_bypassed``.
    """

    scenario_id: str
    fidelity: Fidelity
    started_unix_ns: int
    duration_s: float
    packets_sent: int
    packets_parsed: int
    unknown_packet_ids: tuple[int, ...] = ()
    laps_processed: tuple[LapProcessed, ...] = ()
    session_transitions: tuple[dict[str, Any], ...] = ()
    radio_events: tuple[RadioEvent, ...] = ()
    talkback: tuple[dict[str, Any], ...] = ()
    exceptions: tuple[dict[str, Any], ...] = ()
    latency_ms: LatencyStats = field(default_factory=LatencyStats)
    queue_backlog_max: int = 0
    assertions: tuple[AssertionResult, ...] = ()
    components_exercised: tuple[str, ...] = ()
    components_bypassed: tuple[str, ...] = ()
    code_sha: str | None = None
    # Synthetic data on a non-reconstructed fidelity (for example the Phase 6 races).
    data_synthetic: bool = False
    # pass, fail or skip. None on reports written before this key existed.
    result: str | None = None
    # real, partial, synthetic, or none for a skip. coverage_gaps says what is missing.
    coverage: str | None = None
    coverage_gaps: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        scenario_id = _as_text("scenario_id", self.scenario_id)
        if "/" in scenario_id or "\\" in scenario_id:
            raise ReplayContractError("scenario_id must not be a path")
        fidelity = _coerce_fidelity(self.fidelity)
        started = _as_int(
            "started_unix_ns", self.started_unix_ns, minimum=0, maximum=_INT64_MAX
        )
        duration = _as_number("duration_s", self.duration_s, minimum=0.0)
        packets_sent = _as_int("packets_sent", self.packets_sent, minimum=0, maximum=_INT64_MAX)
        packets_parsed = _as_int(
            "packets_parsed", self.packets_parsed, minimum=0, maximum=_INT64_MAX
        )
        unknown = _unknown_packet_ids(self.unknown_packet_ids)
        laps = _laps(self.laps_processed)
        transitions = _object_list(list(self.session_transitions), "session_transitions")
        radios = _radios(self.radio_events)
        talkback = _object_list(list(self.talkback), "talkback")
        exceptions = _object_list(list(self.exceptions), "exceptions")
        latency = self.latency_ms if isinstance(self.latency_ms, LatencyStats) else _latency(self.latency_ms)
        backlog = _as_int(
            "queue_backlog_max", self.queue_backlog_max, minimum=0, maximum=_INT64_MAX
        )
        assertions = _results(self.assertions)
        exercised = _components(self.components_exercised, "components_exercised")
        bypassed = _components(self.components_bypassed, "components_bypassed")
        code_sha = _code_sha(self.code_sha)
        object.__setattr__(self, "scenario_id", scenario_id)
        object.__setattr__(self, "fidelity", fidelity)
        object.__setattr__(self, "started_unix_ns", started)
        object.__setattr__(self, "duration_s", duration)
        object.__setattr__(self, "packets_sent", packets_sent)
        object.__setattr__(self, "packets_parsed", packets_parsed)
        object.__setattr__(self, "unknown_packet_ids", unknown)
        object.__setattr__(self, "laps_processed", laps)
        object.__setattr__(self, "session_transitions", transitions)
        object.__setattr__(self, "radio_events", radios)
        object.__setattr__(self, "talkback", talkback)
        object.__setattr__(self, "exceptions", exceptions)
        object.__setattr__(self, "latency_ms", latency)
        object.__setattr__(self, "queue_backlog_max", backlog)
        object.__setattr__(self, "assertions", assertions)
        object.__setattr__(self, "components_exercised", exercised)
        object.__setattr__(self, "components_bypassed", bypassed)
        object.__setattr__(self, "code_sha", code_sha)
        if not isinstance(self.data_synthetic, bool):
            raise ReplayContractError("data_synthetic must be a bool")
        if self.result is not None and self.result not in RESULTS:
            raise ReplayContractError("result must be pass, fail or skip")
        if self.coverage is not None and self.coverage not in COVERAGES:
            raise ReplayContractError("coverage must be real, partial, synthetic or none")
        if isinstance(self.coverage_gaps, (str, bytes)) or not isinstance(self.coverage_gaps, Sequence):
            raise ReplayContractError("coverage_gaps must be a list of strings")
        gaps = tuple(self.coverage_gaps)
        if any(not isinstance(item, str) for item in gaps):
            raise ReplayContractError("coverage_gaps must be a list of strings")
        object.__setattr__(self, "coverage_gaps", gaps)

    @property
    def synthetic(self) -> bool:
        return self.fidelity is Fidelity.RECONSTRUCTED_UDP or self.data_synthetic

    def to_dict(self) -> dict[str, Any]:
        return {
            "replay_format_version": REPLAY_FORMAT_VERSION,
            "scenario_id": self.scenario_id,
            "fidelity": self.fidelity.value,
            "synthetic": self.synthetic,
            "code_sha": self.code_sha,
            "started_unix_ns": self.started_unix_ns,
            "duration_s": self.duration_s,
            "packets_sent": self.packets_sent,
            "packets_parsed": self.packets_parsed,
            "unknown_packet_ids": list(self.unknown_packet_ids),
            "laps_processed": [item.to_dict() for item in self.laps_processed],
            "session_transitions": [dict(item) for item in self.session_transitions],
            "radio_events": [item.to_dict() for item in self.radio_events],
            "talkback": [dict(item) for item in self.talkback],
            "exceptions": [dict(item) for item in self.exceptions],
            "latency_ms": self.latency_ms.to_dict(),
            "queue_backlog_max": self.queue_backlog_max,
            "assertions": [item.to_dict() for item in self.assertions],
            "components_exercised": list(self.components_exercised),
            "components_bypassed": list(self.components_bypassed),
            "result": self.result,
            "coverage": self.coverage,
            "coverage_gaps": list(self.coverage_gaps),
        }

    def to_json(self) -> str:
        return _document(self.to_dict())

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> ReplayReport:
        present = tuple(key for key in _REPORT_OPTIONAL_KEYS if key in payload)
        _require_keys(payload, _REPORT_KEYS + present, "report")
        _require_format_version(payload)
        fidelity = _coerce_fidelity(payload["fidelity"])
        flagged = _synthetic_data_ok(payload, fidelity)
        return cls(
            scenario_id=payload["scenario_id"],
            fidelity=fidelity,
            code_sha=payload["code_sha"],
            started_unix_ns=payload["started_unix_ns"],
            duration_s=payload["duration_s"],
            packets_sent=payload["packets_sent"],
            packets_parsed=payload["packets_parsed"],
            unknown_packet_ids=payload["unknown_packet_ids"],
            laps_processed=tuple(_lap_from_dict(item) for item in _as_list(payload["laps_processed"], "laps_processed")),
            session_transitions=_object_list(payload["session_transitions"], "session_transitions"),
            radio_events=tuple(
                _radio_from_dict(item) for item in _as_list(payload["radio_events"], "radio_events")
            ),
            talkback=_object_list(payload["talkback"], "talkback"),
            exceptions=_object_list(payload["exceptions"], "exceptions"),
            latency_ms=_latency(payload["latency_ms"]),
            queue_backlog_max=payload["queue_backlog_max"],
            assertions=tuple(
                _result_from_dict(item) for item in _as_list(payload["assertions"], "assertions")
            ),
            components_exercised=payload["components_exercised"],
            components_bypassed=payload["components_bypassed"],
            data_synthetic=flagged and fidelity is not Fidelity.RECONSTRUCTED_UDP,
            result=payload.get("result"),
            coverage=payload.get("coverage"),
            coverage_gaps=tuple(payload.get("coverage_gaps") or ()),
        )

    @classmethod
    def from_json(cls, data: str | Mapping[str, Any]) -> ReplayReport:
        return cls.from_dict(_load_json_object(data))


def _as_list(value: object, name: str) -> list[Any]:
    if not isinstance(value, list):
        raise ReplayContractError(f"{name} must be a list")
    return value


def _unknown_packet_ids(value: object) -> tuple[int, ...]:
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        raise ReplayContractError("unknown_packet_ids must be a list of ints")
    items = tuple(_as_int("unknown_packet_id", item, minimum=0, maximum=255) for item in value)
    if len(set(items)) != len(items):
        raise ReplayContractError("unknown_packet_ids must be unique")
    return items


def _laps(value: object) -> tuple[LapProcessed, ...]:
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        raise ReplayContractError("laps_processed must be a list")
    items: list[LapProcessed] = []
    for item in value:
        if isinstance(item, LapProcessed):
            items.append(item)
        else:
            items.append(_lap_from_dict(item))
    return tuple(items)


def _lap_from_dict(value: object) -> LapProcessed:
    if not isinstance(value, Mapping):
        raise ReplayContractError("laps_processed item must be an object")
    _require_keys(value, _LAP_KEYS, "laps_processed item")
    return LapProcessed(lap=value["lap"], action=value["action"], radio_code=value["radio_code"])


def _radios(value: object) -> tuple[RadioEvent, ...]:
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        raise ReplayContractError("radio_events must be a list")
    items: list[RadioEvent] = []
    for item in value:
        if isinstance(item, RadioEvent):
            items.append(item)
        else:
            items.append(_radio_from_dict(item))
    return tuple(items)


def _radio_from_dict(value: object) -> RadioEvent:
    if not isinstance(value, Mapping):
        raise ReplayContractError("radio_events item must be an object")
    _require_keys(value, _RADIO_KEYS, "radio_events item")
    return RadioEvent(
        event_id=value["event_id"],
        code=value["code"],
        priority=value["priority"],
        outcome=value["outcome"],
    )


def _results(value: object) -> tuple[AssertionResult, ...]:
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        raise ReplayContractError("assertions must be a list")
    items: list[AssertionResult] = []
    for item in value:
        if isinstance(item, AssertionResult):
            items.append(item)
        else:
            items.append(_result_from_dict(item))
    return tuple(items)


def _result_from_dict(value: object) -> AssertionResult:
    if not isinstance(value, Mapping):
        raise ReplayContractError("assertion result must be an object")
    _require_keys(value, _RESULT_KEYS, "assertion result")
    return AssertionResult(
        name=value["name"],
        passed=value["passed"],
        detail=value["detail"],
        severity=value["severity"],
    )


def _latency(value: object) -> LatencyStats:
    if isinstance(value, LatencyStats):
        return value
    if not isinstance(value, Mapping):
        raise ReplayContractError("latency_ms must be an object")
    _require_keys(value, _LATENCY_KEYS, "latency_ms")
    return LatencyStats(
        count=value["count"],
        min=value["min"],
        max=value["max"],
        mean=value["mean"],
        p50=value["p50"],
        p95=value["p95"],
    )


def _code_sha(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or value.strip() != value or value == "":
        raise ReplayContractError("code_sha must be a non-empty string or null")
    if any(char.isspace() for char in value):
        raise ReplayContractError("code_sha must not contain whitespace")
    return value


class AssertionFn(Protocol):
    """``fn(report, scenario, **params) -> AssertionResult``."""

    def __call__(
        self,
        report: ReplayReport,
        scenario: Scenario,
        **params: Any,
    ) -> AssertionResult: ...


_ASSERTIONS: dict[str, AssertionFn] = {}


def register_assertion(name: str) -> Callable[[AssertionFn], AssertionFn]:
    """Register ``fn(report, scenario, **params) -> AssertionResult`` under ``name``.

    Registering the same function again is a no-op. A second function under
    the same name raises ``ReplayContractError``. Names are unique in the
    process. Importing this module does not register built-in assertions;
    plugins register at their own import.
    """

    label = _as_text("assertion name", name)

    def decorate(fn: AssertionFn) -> AssertionFn:
        if not callable(fn):
            raise ReplayContractError("assertion must be callable")
        current = _ASSERTIONS.get(label)
        if current is not None and current is not fn:
            raise ReplayContractError(f"assertion {label!r} is already registered")
        _ASSERTIONS[label] = fn
        return fn

    return decorate


def get_assertion(name: str) -> AssertionFn:
    """Return the function registered as ``name``. Missing names raise KeyError."""
    try:
        return _ASSERTIONS[name]
    except KeyError:
        raise KeyError(name) from None


def assertion_names() -> tuple[str, ...]:
    """Registered assertion names, sorted."""
    return tuple(sorted(_ASSERTIONS))


class Harness(Protocol):
    """Entry points the CLI imports lazily from ``telemetry.replay.harness``.

    ``run_scenario`` runs one scenario and writes ``out_dir / report.json``.
    ``run_all`` loads every ``*.json`` file directly inside ``scenario_dir``
    (not nested). An invalid file raises. When ``tags`` is None every scenario
    runs. Otherwise a scenario runs when any of its tags is in ``tags``. An
    empty tag list runs nothing. Reports are written to
    ``out_dir / <scenario id> / report.json`` and returned in scenario id order.

    ``compare`` diffs two reports for the same scenario. It omits equal fields.
    Each remaining difference is classified with ``classify_change`` and the
    return value is the dict from ``compare_result``. ``expectations`` is an
    optional allowlist of exact dotted paths.
    """

    def run_scenario(self, scenario: Scenario, out_dir: str | os.PathLike[str]) -> ReplayReport:
        ...

    def run_all(
        self,
        scenario_dir: str | os.PathLike[str],
        out_dir: str | os.PathLike[str],
        tags: Sequence[str] | None = None,
    ) -> list[ReplayReport]:
        ...

    def compare(
        self,
        baseline_report: ReplayReport,
        new_report: ReplayReport,
        expectations: Sequence[str] | None = None,
    ) -> dict[str, Any]:
        ...


def classify_change(
    path: str,
    *,
    worse: bool = False,
    expectations: Sequence[str] | None = None,
) -> str:
    """Classify one difference. Equal values are not passed in.

    A path on the ``expectations`` allowlist is ``expected_improvement``,
    including when ``worse`` is true. The caller only lists a path there when
    that change is an accepted improvement. Every other ``worse`` change is
    ``regression``. Every remaining difference is ``unexpected_difference``.

    Matching is exact. ``latency_ms`` does not allow ``latency_ms.p95``.
    There are no globs.
    """
    label = _as_text("path", path)
    if not isinstance(worse, bool):
        raise ReplayContractError("worse must be a bool")
    allowed = () if expectations is None else expectations
    if isinstance(allowed, (str, bytes)) or not isinstance(allowed, Sequence):
        raise ReplayContractError("expectations must be a list of paths")
    allowlist = tuple(_as_text("expectation", item) for item in allowed)
    if label in allowlist:
        return CLASS_EXPECTED_IMPROVEMENT
    if worse:
        return CLASS_REGRESSION
    return CLASS_UNEXPECTED_DIFFERENCE


def compare_result(scenario_id: str, changes: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Build the dict ``harness.compare`` returns.

    Each change has ``path``, ``classification``, ``baseline`` and ``new``.
    A path appears in exactly one of the three classification lists, in the
    same order as ``changes``.
    """
    label = _as_text("scenario_id", scenario_id)
    if isinstance(changes, (str, bytes)) or not isinstance(changes, Sequence):
        raise ReplayContractError("changes must be a list")
    grouped = {kind: [] for kind in COMPARE_CLASSIFICATIONS}
    normalized: list[dict[str, Any]] = []
    for change in changes:
        if not isinstance(change, Mapping):
            raise ReplayContractError("change must be an object")
        path = _as_text("path", change.get("path"))
        kind = change.get("classification")
        if kind not in COMPARE_CLASSIFICATIONS:
            raise ReplayContractError("classification is not a known diff class")
        baseline = _json_copy(change.get("baseline"), "baseline")
        new = _json_copy(change.get("new"), "new")
        grouped[str(kind)].append(path)
        normalized.append(
            {
                "path": path,
                "classification": kind,
                "baseline": baseline,
                "new": new,
            }
        )
    return {
        "replay_format_version": REPLAY_FORMAT_VERSION,
        "scenario_id": label,
        "changes": normalized,
        "expected_improvement": grouped[CLASS_EXPECTED_IMPROVEMENT],
        "unexpected_difference": grouped[CLASS_UNEXPECTED_DIFFERENCE],
        "regression": grouped[CLASS_REGRESSION],
    }


def _is_loopback(host: str) -> bool:
    text = host.strip()
    if text.lower() == "localhost":
        return True
    if text.startswith("[") and text.endswith("]") and len(text) > 2:
        text = text[1:-1]
    try:
        address = ipaddress.ip_address(text)
    except ValueError:
        return False
    if address.is_loopback:
        return True
    mapped = getattr(address, "ipv4_mapped", None)
    return mapped is not None and mapped.is_loopback


def assert_safe_target(
    host: str,
    port: int,
    allow_live_port: bool,
    *,
    allow_remote: bool = False,
) -> None:
    """Refuse a replay send target that could hit the live game.

    A host outside the loopback range is refused unless ``allow_remote`` is
    true. ``127.0.0.0/8``, ``::1``, IPv4-mapped loopback and ``localhost`` are
    loopback. ``0.0.0.0`` is not. Port ``20777`` is refused unless
    ``allow_live_port`` is true. Host is checked first.
    """
    if not isinstance(host, str) or host.strip() == "":
        raise ReplayContractError("host must be a non-empty string")
    checked_port = _as_int("port", port, minimum=0, maximum=65535)
    if not isinstance(allow_live_port, bool):
        raise ReplayContractError("allow_live_port must be a bool")
    if not isinstance(allow_remote, bool):
        raise ReplayContractError("allow_remote must be a bool")
    if not _is_loopback(host) and not allow_remote:
        raise ReplaySafetyError(
            f"refusing non-loopback replay target {host!r}; pass allow_remote to override"
        )
    if checked_port == LIVE_UDP_PORT and not allow_live_port:
        raise ReplaySafetyError(
            f"refusing live UDP port {LIVE_UDP_PORT}; pass allow_live_port to override"
        )


def require_isolated_db() -> None:
    """Refuse the live telemetry database. Does not connect.

    ``F1_PG_ENABLED`` is on when its stripped value is ``1``, ``true``,
    ``yes`` or ``on``, the same set the Postgres sink uses. When that is on
    and ``F1_PG_DATABASE`` is unset, blank, or ``telemetry``, raise
    ``ReplaySafetyError``. Any other database name is accepted.
    """
    enabled = os.environ.get(_PG_ENABLED)
    if enabled is None or enabled.strip().lower() not in _ENABLED_VALUES:
        return
    database = os.environ.get(_PG_DATABASE)
    if database is None or database.strip() == "" or database.strip() == LIVE_DATABASE_NAME:
        raise ReplaySafetyError(
            "F1_PG_ENABLED is set but F1_PG_DATABASE is unset or 'telemetry'; "
            "replay requires an isolated database"
        )


__all__ = [
    "COVERAGES",
    "COVERAGE_NONE",
    "COVERAGE_PARTIAL",
    "COVERAGE_REAL",
    "COVERAGE_SYNTHETIC",
    "RESULTS",
    "RESULT_FAIL",
    "RESULT_PASS",
    "RESULT_SKIP",
    "CAPTURE_FILENAME",
    "CLASS_EXPECTED_IMPROVEMENT",
    "CLASS_REGRESSION",
    "CLASS_UNEXPECTED_DIFFERENCE",
    "COMPARE_CLASSIFICATIONS",
    "COMPONENT_PARSER",
    "COMPONENT_SOCKET",
    "GAME_YEAR_OFFSET",
    "HARNESS_MODULE",
    "HEADER_SIZE",
    "LIVE_DATABASE_NAME",
    "LIVE_UDP_PORT",
    "MAX_HOST_BYTES",
    "MAX_METADATA_BYTES",
    "MAX_PAYLOAD_BYTES",
    "METADATA_FILENAME",
    "PACES",
    "PACE_AS_RECEIVED",
    "PACE_FLAT",
    "PACE_SESSION_TIME",
    "PACKET_FORMAT_OFFSET",
    "PACKET_ID_OFFSET",
    "PROCESSED_BYPASS",
    "RECORDING_LAYOUT",
    "RECORDINGS_ROOT",
    "REPLAY_FORMAT_VERSION",
    "REPORT_FILENAME",
    "SEVERITIES",
    "SEVERITY_FAIL",
    "SEVERITY_INFO",
    "SEVERITY_WARN",
    "TAG_BATTLE",
    "TAG_MULTI_CIRCUIT",
    "TAG_PIT",
    "TAG_RED_FLAG",
    "AssertionFn",
    "AssertionResult",
    "CaptureMetadata",
    "CaptureRecord",
    "Fidelity",
    "Harness",
    "LapProcessed",
    "LatencyStats",
    "RadioEvent",
    "ReplayContractError",
    "ReplayEvent",
    "ReplayReport",
    "ReplaySafetyError",
    "Scenario",
    "ScenarioAssertion",
    "assert_safe_target",
    "assertion_names",
    "classify_change",
    "compare_result",
    "get_assertion",
    "iter_records",
    "read_header",
    "read_packet_format",
    "read_packet_id",
    "recording_directory",
    "register_assertion",
    "require_isolated_db",
    "write_header",
    "write_record",
]
