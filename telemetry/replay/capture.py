"""Raw UDP recording for later faithful replay.

``UdpTelemetryListener`` calls ``CaptureRecorder.offer`` immediately after
``recvfrom``. ``offer`` stamps ``time.time_ns()`` and ``time.monotonic_ns()``
and enqueues the datagram. It does not parse and it does not touch the disk.
A background thread writes the datagrams. ``start`` creates the directory
and the capture header before it returns, so a status call already has a
path. That setup is on the caller, not on the UDP thread. A failure in
``offer`` is swallowed so the listener keeps ingesting.

Enable recording
----------------

Recording is off by default. Turn it on in either of these ways:

* Start the app with ``F1_UDP_RECORD=1``. ``true``, ``yes`` and ``on`` also
  enable it, the same set the Postgres sink uses. Any other value leaves
  recording off.
* While the app is running, ``POST /api/recording/start``.
  ``POST /api/recording/stop`` closes the file.
  ``GET /api/recording/status`` returns ``path``, ``record_count``,
  ``dropped_count``, ``bytes_written`` and ``state``
  (``idle``, ``recording``, ``stopped`` or ``error``).

::

    F1_UDP_RECORD=1 python main.py

    curl -X POST http://127.0.0.1:8000/api/recording/start
    curl http://127.0.0.1:8000/api/recording/status
    curl -X POST http://127.0.0.1:8000/api/recording/stop

The process also stops the recorder on shutdown. Stopping and starting again
opens a new directory. The previous directory is left as it was.

Files
-----

Directories follow ``contract.recording_directory``:

``recordings/<YYYYMMDD_HHMMSS>_<session_uid|unknown>/capture.f1udp``
``recordings/<YYYYMMDD_HHMMSS>_<session_uid|unknown>/meta.json``

``F1_RECORDINGS_DIR``, when set, replaces the ``recordings`` root. The stamp
and the session-uid leaf stay the same. An existing directory is never
overwritten. If that exact stamp is already taken, the stamp moves forward
one second at a time until a free name is found, and ``created_utc`` matches
the stamp that was used.

The directory is created as ``unknown``. It is renamed to the first non-zero
session uid once one is known. A uid of 0 is the game's unset value: it is
not stored in ``session_uids`` and it does not name the directory. Windows
cannot rename a directory that holds an open file, so a failed rename is
retried on a clean stop after the capture file is closed. If the target
already exists, or the retry also fails, the original directory is kept and
the uid is still listed in ``meta.json``. An existing recording is never
overwritten.

A later session-uid change stays in the same file. Every new non-zero uid is
appended to ``session_uids`` and logged. Replay must accept one capture that
contains more than one session uid. Splitting files on a uid change would
drop the packets that straddle the boundary; keeping one file is the robust
option.

``meta.json`` holds ``packet_id_counts``, ``session_uids``, ``packet_format``,
``game_year``, ``record_count``, ``dropped_count`` and ``created_utc``. It is
rewritten about once a second and again on stop. The header inside
``capture.f1udp`` is a start-of-recording snapshot until a clean stop, when
it is rewritten to match ``meta.json``. Header fields are taken from the
first datagram that is at least 29 bytes. Shorter datagrams are stored
byte for byte and do not set ``packet_format``, ``game_year`` or the session
uid. The packet id at byte 6 is counted whenever that byte exists, including
ids 9 and 14, which the production parser drops. This module never calls
the production parser.

Limits
------

The recorder stops. It does not rotate, because the contract layout is one
``capture.f1udp`` per directory. ``max_file_bytes`` and
``max_recording_bytes`` both apply to that file, and the file limit is
checked first. The default for each is 8 GiB. ``0`` means unlimited.
``max_duration_s`` (or ``F1_UDP_RECORD_MAX_DURATION_S``) stops the recording
after that many seconds of receive time; unset or ``0`` means no time limit.
The opening header is always written. A cap smaller than the header stops
the recording before any datagram is stored. Datagrams that were already
queued and that would pass the cap are counted in ``dropped_count``.
Finalizing the header can grow the file by a few kilobytes past the cap,
because the metadata line gets longer once counts are filled in.

A full queue drops the oldest datagram and counts it in ``dropped_count``.
``offer`` uses ``put_nowait`` and does not block. A disk error disables
recording, logs once, keeps the counters, and leaves the UDP listener
running. Unflushed capture data is bounded by the 1 MiB write buffer and the
flush interval (default one second).

Environment
-----------

* ``F1_UDP_RECORD`` — ``1`` enables recording at startup. Default off.
* ``F1_RECORDINGS_DIR`` — directory root. Default ``recordings``.
* ``F1_UDP_RECORD_QUEUE_MAX`` — default 8192.
* ``F1_UDP_RECORD_MAX_FILE_BYTES`` — default 8589934592. ``0`` is unlimited.
* ``F1_UDP_RECORD_MAX_RECORDING_BYTES`` — same default. ``0`` is unlimited.
* ``F1_UDP_RECORD_MAX_DURATION_S`` — default unlimited.
* ``F1_UDP_RECORD_FLUSH_S`` — flush interval. Default 1 second.
"""
from __future__ import annotations

import logging
import os
import queue
import shutil
import struct
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

from telemetry.replay.contract import (
    CAPTURE_FILENAME,
    GAME_YEAR_OFFSET,
    HEADER_SIZE,
    MAX_HOST_BYTES,
    MAX_PAYLOAD_BYTES,
    METADATA_FILENAME,
    RECORDINGS_ROOT,
    CaptureMetadata,
    CaptureRecord,
    Fidelity,
    ReplayContractError,
    read_header,
    read_packet_format,
    read_packet_id,
    recording_directory,
    write_header,
    write_record,
)

logger = logging.getLogger("telemetry.replay.capture")

# uint64 sessionUID sits immediately after "<HBBBBB" in the F1 25/26 header
# ("<HBBBBBQfIIBB", 29 bytes). The bytes are read here so a capture never
# imports or calls the production parser.
SESSION_UID_OFFSET = 7
_SESSION_UID = struct.Struct("<Q")

DEFAULT_QUEUE_MAX = 8192
DEFAULT_MAX_FILE_BYTES = 8 * 1024 ** 3
DEFAULT_MAX_RECORDING_BYTES = 8 * 1024 ** 3
DEFAULT_FLUSH_INTERVAL_S = 1.0
WRITE_BUFFER_BYTES = 1024 * 1024
_DIRECTORY_ATTEMPTS = 120
_ENABLED_VALUES = frozenset({"1", "true", "yes", "on"})
_LIMIT_REASONS = frozenset(
    {"max_file_bytes", "max_recording_bytes", "max_duration", "disk_error"}
)
_RECORD_HEAD_SIZE = 18  # <qqH
_RECORD_TAIL_SIZE = 6  # <HI

_SENTINEL = object()


def idle_status() -> dict[str, Any]:
    """Status payload used when no recorder has been created."""
    return {
        "state": "idle",
        "path": None,
        "record_count": 0,
        "dropped_count": 0,
        "bytes_written": 0,
        "session_uids": [],
        "packet_id_counts": {},
        "packet_format": None,
        "game_year": None,
        "reason": None,
        "host": None,
        "port": None,
    }


def recording_enabled_from_env(environ: Mapping[str, str] | None = None) -> bool:
    """True when ``F1_UDP_RECORD`` is ``1``, ``true``, ``yes`` or ``on``."""
    env = os.environ if environ is None else environ
    return env.get("F1_UDP_RECORD", "").strip().lower() in _ENABLED_VALUES


def recordings_root_from_env(environ: Mapping[str, str] | None = None) -> Path:
    """``F1_RECORDINGS_DIR`` when it is set, otherwise ``recordings``."""
    env = os.environ if environ is None else environ
    override = env.get("F1_RECORDINGS_DIR", "").strip()
    if override:
        return Path(override)
    return Path(RECORDINGS_ROOT)


def recorder_from_env(host: str, port: int) -> CaptureRecorder:
    """Build a recorder from the environment. Does not start it."""
    return CaptureRecorder(
        host,
        port,
        root=recordings_root_from_env(),
        queue_max=_env_int("F1_UDP_RECORD_QUEUE_MAX", DEFAULT_QUEUE_MAX),
        max_file_bytes=_env_limit("F1_UDP_RECORD_MAX_FILE_BYTES", DEFAULT_MAX_FILE_BYTES),
        max_recording_bytes=_env_limit(
            "F1_UDP_RECORD_MAX_RECORDING_BYTES", DEFAULT_MAX_RECORDING_BYTES
        ),
        max_duration_s=_env_duration("F1_UDP_RECORD_MAX_DURATION_S"),
        flush_interval_s=_env_float("F1_UDP_RECORD_FLUSH_S", DEFAULT_FLUSH_INTERVAL_S),
    )


class _Queued(tuple):
    """One received datagram waiting for the writer thread."""

    __slots__ = ()

    def __new__(
        cls,
        recv_unix_ns: int,
        recv_monotonic_ns: int,
        source_host: str,
        source_port: int,
        payload: bytes,
    ) -> _Queued:
        return tuple.__new__(
            cls, (recv_unix_ns, recv_monotonic_ns, source_host, source_port, payload)
        )

    @property
    def recv_unix_ns(self) -> int:
        return self[0]

    @property
    def recv_monotonic_ns(self) -> int:
        return self[1]

    @property
    def source_host(self) -> str:
        return self[2]

    @property
    def source_port(self) -> int:
        return self[3]

    @property
    def payload(self) -> bytes:
        return self[4]


class CaptureRecorder:
    """Write raw UDP datagrams to one ``capture.f1udp`` directory.

    ``offer`` is safe to call from the UDP thread. The writer thread owns
    the file. See the module docstring for directory naming, uid changes,
    and the reason recording stops instead of rotating.
    """

    def __init__(
        self,
        host: str,
        port: int,
        *,
        root: str | os.PathLike[str] | None = None,
        queue_max: int = DEFAULT_QUEUE_MAX,
        max_file_bytes: int | None = DEFAULT_MAX_FILE_BYTES,
        max_recording_bytes: int | None = DEFAULT_MAX_RECORDING_BYTES,
        max_duration_s: float | None = None,
        flush_interval_s: float = DEFAULT_FLUSH_INTERVAL_S,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._host = host
        self._port = int(port)
        self._root_override = None if root is None else Path(root)
        self._queue_max = max(1, int(queue_max))
        self._max_file_bytes = _normalize_limit(max_file_bytes)
        self._max_recording_bytes = _normalize_limit(max_recording_bytes)
        self._max_duration_ns = _normalize_duration_ns(max_duration_s)
        self._flush_interval_s = max(0.01, float(flush_interval_s))
        self._clock = clock or _utc_now

        self._offer_lock = threading.Lock()
        self._stat_lock = threading.Lock()
        self._life_lock = threading.Lock()
        # Tests clear this before start() so offer() can fill the queue
        # without the writer consuming. Production leaves it set.
        self._release_writer = threading.Event()
        self._release_writer.set()

        self._worker: threading.Thread | None = None
        self._queue: queue.Queue[object] | None = None
        self._fp: Any = None
        self._root: Path | None = None
        self._directory: Path | None = None
        self._capture_path: Path | None = None
        self._meta_path: Path | None = None
        self._accepting = False
        self._state = "idle"
        self._stop_reason: str | None = None
        self._created_utc = ""
        self._started_mono_ns = 0
        self._last_flush = 0.0
        self._record_count = 0
        self._dropped = 0
        self._bytes_written = 0
        self._packet_id_counts: dict[int, int] = {}
        self._session_uids: list[int] = []
        self._packet_format: int | None = None
        self._game_year: int | None = None
        self._notes = ""
        self._rename_uid: int | None = None
        self._rename_done = False
        self._rename_blocked = False
        self._logged_disk_error = False
        self._meta_after_error = False

    def start(self) -> None:
        """Begin a new recording. A recording that is already running is left alone."""
        with self._life_lock:
            worker = self._worker
            # is_alive() stays true through the writer's finally block, so a new
            # recording cannot replace the queue or the file while that thread runs.
            if worker is not None and worker.is_alive():
                return
            self._prepare()
            try:
                self._open()
            except Exception as exc:
                self._fail(exc)
                return
            self._worker = threading.Thread(
                target=self._run, name="udp-capture-writer", daemon=True
            )
            self._worker.start()

    def stop(self, timeout: float = 5.0) -> None:
        """Stop accepting datagrams, flush the queue, and close the file."""
        with self._offer_lock:
            self._accepting = False
            if self._state == "recording" and self._stop_reason is None:
                self._stop_reason = "user"
        self._release_writer.set()
        worker = self._worker
        if worker is not None and worker.is_alive():
            self._put_sentinel()
            worker.join(timeout)
            if worker.is_alive():
                logger.error("UDP recording writer did not stop within %.1fs", timeout)

    def offer(self, payload: object, src_addr: object) -> None:
        """Timestamp ``payload`` and enqueue it. Never raises and never blocks.

        ``src_addr`` is the ``recvfrom`` address, normally ``(host, port)``.
        Bytes are retained by reference. A ``bytearray`` or ``memoryview`` is
        copied so the caller can reuse its buffer.
        """
        try:
            if not self._accepting:
                return
            recv_unix_ns = time.time_ns()
            recv_monotonic_ns = time.monotonic_ns()
            if isinstance(payload, bytes):
                data = payload
            elif isinstance(payload, (bytearray, memoryview)):
                data = bytes(payload)
            else:
                self._note_dropped(1)
                return
            if len(data) > MAX_PAYLOAD_BYTES:
                self._note_dropped(1)
                return
            host, port = _coerce_source(src_addr)
            item = _Queued(recv_unix_ns, recv_monotonic_ns, host, port, data)
            with self._offer_lock:
                if not self._accepting:
                    return
                self._enqueue(item)
        except Exception:
            return

    def status(self) -> dict[str, Any]:
        """Snapshot of path, counts, dropped datagrams, bytes and state."""
        with self._stat_lock:
            directory = self._directory
            counts = {
                str(key): self._packet_id_counts[key]
                for key in sorted(self._packet_id_counts)
            }
            return {
                "state": self._state,
                "path": None if directory is None else str(directory),
                "record_count": self._record_count,
                "dropped_count": self._dropped,
                "bytes_written": self._bytes_written,
                "session_uids": list(self._session_uids),
                "packet_id_counts": counts,
                "packet_format": self._packet_format,
                "game_year": self._game_year,
                "reason": self._stop_reason,
                "host": self._host,
                "port": self._port,
            }

    def _prepare(self) -> None:
        # One spare slot so stop() can enqueue its sentinel without evicting a
        # datagram that already fit in the configured queue.
        self._queue = queue.Queue(maxsize=self._queue_max + 1)
        self._fp = None
        self._root = None
        self._directory = None
        self._capture_path = None
        self._meta_path = None
        self._stop_reason = None
        self._created_utc = _format_utc(self._clock())
        self._started_mono_ns = time.monotonic_ns()
        self._last_flush = 0.0
        self._record_count = 0
        self._dropped = 0
        self._bytes_written = 0
        self._packet_id_counts = {}
        self._session_uids = []
        self._packet_format = None
        self._game_year = None
        self._notes = ""
        self._rename_uid = None
        self._rename_done = False
        self._rename_blocked = False
        self._logged_disk_error = False
        self._meta_after_error = False
        self._state = "recording"
        self._accepting = True

    def _run(self) -> None:
        self._release_writer.wait()
        queue_ = self._queue
        try:
            if queue_ is None:
                raise RuntimeError("recording queue was not created")
            self._loop(queue_)
            if self._state == "error":
                self._close_fp()
                try:
                    self._write_meta()
                except Exception:
                    pass
            else:
                self._finalize()
                with self._stat_lock:
                    if self._state != "error":
                        self._state = "stopped"
        except Exception as exc:
            self._fail(exc)
        finally:
            with self._offer_lock:
                self._accepting = False
            self._close_fp()
            self._log_finished()

    def _loop(self, queue_: queue.Queue[object]) -> None:
        while True:
            if self._stop_reason in _LIMIT_REASONS or self._state == "error":
                self._drop_pending(queue_)
                return
            try:
                item = queue_.get(timeout=self._flush_interval_s)
            except queue.Empty:
                self._periodic()
                continue
            if item is _SENTINEL:
                return
            if not self._write_one(item):
                self._drop_pending(queue_)
                return
            self._periodic()

    def _open(self) -> None:
        root = self._root_override if self._root_override is not None else recordings_root_from_env()
        self._root = root
        root.mkdir(parents=True, exist_ok=True)
        created = self._created_utc
        directory: Path | None = None
        for step in range(_DIRECTORY_ATTEMPTS):
            stamp = _shift_utc(created, step)
            candidate = root / _directory_leaf(stamp, None)
            try:
                candidate.mkdir(parents=False, exist_ok=False)
            except FileExistsError:
                continue
            directory = candidate
            created = stamp
            break
        if directory is None:
            raise OSError("no free recording directory within %s seconds" % _DIRECTORY_ATTEMPTS)
        self._created_utc = created
        self._directory = directory
        self._capture_path = directory / CAPTURE_FILENAME
        self._meta_path = directory / METADATA_FILENAME
        try:
            self._fp = open(self._capture_path, "wb", buffering=WRITE_BUFFER_BYTES)
            write_header(self._fp, self._metadata())
            self._fp.flush()
            self._bytes_written = self._fp.tell()
            self._last_flush = time.monotonic()
            self._write_meta()
            limit = self._over_limit(0)
            if limit is not None:
                self._stop_accepting(limit)
            logger.info("UDP recording writing to %s", directory)
        except Exception:
            self._close_fp()
            if self._capture_path is None:
                try:
                    directory.rmdir()
                except OSError:
                    pass
            raise

    def _write_one(self, item: object) -> bool:
        """Write one queued datagram. False means the writer must stop."""
        if not isinstance(item, _Queued):
            return True
        if self._state == "error":
            self._note_dropped(1)
            return False
        if self._past_duration(item):
            self._stop_accepting("max_duration")
            self._note_dropped(1)
            return False
        try:
            record = CaptureRecord(
                recv_unix_ns=item.recv_unix_ns,
                recv_monotonic_ns=item.recv_monotonic_ns,
                source_host=item.source_host,
                source_port=item.source_port,
                payload=item.payload,
            )
        except ReplayContractError:
            self._note_dropped(1)
            return True
        size = _wire_size(record)
        limit = self._over_limit(size)
        if limit is not None:
            self._stop_accepting(limit)
            self._note_dropped(1)
            return False
        try:
            write_record(self._fp, record)
        except OSError as exc:
            self._note_dropped(1)
            self._fail(exc)
            return False
        with self._stat_lock:
            self._bytes_written += size
            self._record_count += 1
        self._observe(record.payload)
        return True

    def _observe(self, payload: bytes) -> None:
        packet_format, game_year, packet_id, session_uid = _header_fields(payload)
        rename_to: int | None = None
        with self._stat_lock:
            if packet_id is not None:
                self._packet_id_counts[packet_id] = self._packet_id_counts.get(packet_id, 0) + 1
            if packet_format is not None and self._packet_format is None:
                self._packet_format = packet_format
            if game_year is not None and self._game_year is None:
                self._game_year = game_year
            if session_uid:
                if session_uid not in self._session_uids:
                    if self._session_uids:
                        logger.info(
                            "session uid changed from %s to %s; recording continues in the same file",
                            self._session_uids[-1],
                            session_uid,
                        )
                        self._notes = "session uid changed; same capture file kept"
                    self._session_uids.append(session_uid)
            if (
                session_uid
                and self._rename_uid is None
                and not self._rename_done
                and not self._rename_blocked
            ):
                self._rename_uid = session_uid
                rename_to = session_uid
        if rename_to is not None:
            self._try_rename(rename_to, final=False)

    def _try_rename(self, session_uid: int, *, final: bool) -> bool:
        """Rename the directory to ``session_uid``. Never overwrites a target.

        Windows refuses to rename a directory that contains the open capture
        file. ``final`` is the retry after that file has been closed.
        """
        current = self._directory
        root = self._root
        if current is None or root is None or self._rename_done or self._rename_blocked:
            return self._rename_done
        target = root / _directory_leaf(self._created_utc, session_uid)
        if target == current:
            self._rename_done = True
            return True
        if target.exists():
            self._rename_blocked = True
            logger.warning(
                "UDP recording left at %s because %s already exists",
                current,
                target.name,
            )
            return False
        try:
            current.rename(target)
        except OSError as exc:
            if final:
                logger.warning(
                    "UDP recording could not rename directory to session uid %s after close: %s",
                    session_uid,
                    exc,
                )
            else:
                logger.warning(
                    "UDP recording could not rename directory to session uid %s "
                    "while the capture file is open (%s); will retry after it is closed",
                    session_uid,
                    exc,
                )
            return False
        self._directory = target
        self._capture_path = target / CAPTURE_FILENAME
        self._meta_path = target / METADATA_FILENAME
        self._rename_done = True
        logger.info("UDP recording directory renamed to %s", target)
        return True

    def _periodic(self) -> None:
        now = time.monotonic()
        if now - self._last_flush < self._flush_interval_s:
            return
        self._last_flush = now
        try:
            if self._fp is not None:
                self._fp.flush()
            self._write_meta()
        except OSError as exc:
            self._fail(exc)

    def _finalize(self) -> None:
        self._close_fp()
        if self._rename_uid is not None and not self._rename_done and not self._rename_blocked:
            self._try_rename(self._rename_uid, final=True)
        metadata = self._metadata()
        self._write_meta(metadata)
        self._rewrite_header(metadata)
        path = self._capture_path
        if path is not None and path.exists():
            size = path.stat().st_size
            with self._stat_lock:
                self._bytes_written = size

    def _rewrite_header(self, metadata: CaptureMetadata) -> None:
        path = self._capture_path
        if path is None or not path.is_file():
            return
        temporary = path.with_name(path.name + ".tmp")
        try:
            with open(path, "rb") as src, open(temporary, "wb") as dst:
                write_header(dst, metadata)
                read_header(src)
                shutil.copyfileobj(src, dst, length=WRITE_BUFFER_BYTES)
            os.replace(temporary, path)
        except Exception:
            try:
                temporary.unlink()
            except OSError:
                pass
            raise

    def _write_meta(self, metadata: CaptureMetadata | None = None) -> None:
        path = self._meta_path
        if path is None:
            return
        if metadata is None:
            metadata = self._metadata()
        temporary = path.with_suffix(".json.tmp")
        temporary.write_text(metadata.to_json(), encoding="utf-8")
        os.replace(temporary, path)

    def _metadata(self) -> CaptureMetadata:
        with self._stat_lock:
            return CaptureMetadata(
                created_utc=self._created_utc,
                host=self._host,
                port=self._port,
                fidelity=Fidelity.RAW_UDP,
                packet_format=self._packet_format,
                game_year=self._game_year,
                session_uids=tuple(self._session_uids),
                packet_id_counts=dict(self._packet_id_counts),
                record_count=self._record_count,
                dropped_count=self._dropped,
                notes=self._notes,
            )

    def _enqueue(self, item: _Queued) -> None:
        queue_ = self._queue
        if queue_ is None:
            return
        if queue_.qsize() >= self._queue_max:
            try:
                old = queue_.get_nowait()
            except queue.Empty:
                old = None
            if old is _SENTINEL:
                try:
                    queue_.put_nowait(_SENTINEL)
                except queue.Full:
                    pass
                self._note_dropped(1)
                return
            if old is not None:
                self._note_dropped(1)
        try:
            queue_.put_nowait(item)
        except queue.Full:
            try:
                old = queue_.get_nowait()
            except queue.Empty:
                old = None
            if old is not None and old is not _SENTINEL:
                self._note_dropped(1)
            elif old is _SENTINEL:
                try:
                    queue_.put_nowait(_SENTINEL)
                except queue.Full:
                    pass
                self._note_dropped(1)
                return
            try:
                queue_.put_nowait(item)
            except queue.Full:
                self._note_dropped(1)

    def _put_sentinel(self) -> None:
        queue_ = self._queue
        if queue_ is None:
            return
        while True:
            try:
                queue_.put_nowait(_SENTINEL)
                return
            except queue.Full:
                try:
                    old = queue_.get_nowait()
                except queue.Empty:
                    continue
                if old is _SENTINEL:
                    try:
                        queue_.put_nowait(_SENTINEL)
                    except queue.Full:
                        pass
                    return
                self._note_dropped(1)

    def _drop_pending(self, queue_: queue.Queue[object] | None = None) -> None:
        if queue_ is None:
            queue_ = self._queue
        if queue_ is None:
            return
        dropped = 0
        while True:
            try:
                item = queue_.get_nowait()
            except queue.Empty:
                break
            if item is not _SENTINEL:
                dropped += 1
        if dropped:
            self._note_dropped(dropped)

    def _stop_accepting(self, reason: str) -> None:
        with self._offer_lock:
            self._accepting = False
            if self._stop_reason is None:
                self._stop_reason = reason

    def _past_duration(self, item: _Queued) -> bool:
        if self._max_duration_ns is None:
            return False
        return item.recv_monotonic_ns - self._started_mono_ns >= self._max_duration_ns

    def _over_limit(self, additional: int) -> str | None:
        projected = self._bytes_written + additional
        if self._max_file_bytes is not None and projected > self._max_file_bytes:
            return "max_file_bytes"
        if self._max_recording_bytes is not None and projected > self._max_recording_bytes:
            return "max_recording_bytes"
        return None

    def _note_dropped(self, count: int) -> None:
        if count <= 0:
            return
        with self._stat_lock:
            self._dropped += count

    def _fail(self, exc: BaseException) -> None:
        self._stop_accepting("disk_error")
        with self._stat_lock:
            self._state = "error"
        if not self._logged_disk_error:
            self._logged_disk_error = True
            logger.error("UDP recording disabled after a disk error: %s", exc, exc_info=exc)
        if self._meta_after_error:
            return
        self._meta_after_error = True
        try:
            self._write_meta()
        except Exception:
            pass

    def _close_fp(self) -> None:
        handle = self._fp
        self._fp = None
        if handle is None:
            return
        try:
            handle.flush()
        except Exception:
            pass
        try:
            handle.close()
        except Exception:
            pass

    def _log_finished(self) -> None:
        if self._state == "idle":
            return
        snapshot = self.status()
        logger.info(
            "UDP recording %s path=%s records=%s dropped=%s bytes=%s reason=%s",
            snapshot["state"],
            snapshot["path"],
            snapshot["record_count"],
            snapshot["dropped_count"],
            snapshot["bytes_written"],
            snapshot["reason"],
        )


def _header_fields(payload: bytes) -> tuple[int | None, int | None, int | None, int | None]:
    """Return packet format, game year, packet id and session uid.

    Format, year and session uid are read only from a full 29-byte header.
    The packet id is the uint8 at byte 6 whenever that byte is present.
    """
    packet_id = read_packet_id(payload)
    if len(payload) < HEADER_SIZE:
        return None, None, packet_id, None
    session_uid = _SESSION_UID.unpack_from(payload, SESSION_UID_OFFSET)[0]
    return read_packet_format(payload), payload[GAME_YEAR_OFFSET], packet_id, session_uid


def _wire_size(record: CaptureRecord) -> int:
    host_len = len(record.source_host.encode("utf-8"))
    return _RECORD_HEAD_SIZE + host_len + _RECORD_TAIL_SIZE + len(record.payload)


def _directory_leaf(created_utc: str, session_uid: int | None) -> str:
    relative = recording_directory(created_utc, session_uid)
    prefix = RECORDINGS_ROOT + "/"
    if not relative.startswith(prefix):
        raise RuntimeError("recording_directory returned an unexpected path")
    return relative[len(prefix) :]


def _coerce_source(src_addr: object) -> tuple[str, int]:
    if isinstance(src_addr, tuple) and len(src_addr) >= 2:
        host = str(src_addr[0]).strip()
        try:
            port = int(src_addr[1])
        except (TypeError, ValueError):
            port = 0
    else:
        return "unknown", 0
    if host == "" or any(char.isspace() for char in host) or "\x00" in host:
        host = "unknown"
    if len(host.encode("utf-8")) > MAX_HOST_BYTES:
        host = "unknown"
    if port < 0 or port > 65535:
        port = 0
    return host, port


def _normalize_limit(value: int | None) -> int | None:
    if value is None:
        return None
    number = int(value)
    if number <= 0:
        return None
    return number


def _normalize_duration_ns(value: float | None) -> int | None:
    if value is None:
        return None
    seconds = float(value)
    if seconds <= 0:
        return None
    return int(seconds * 1_000_000_000)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _format_utc(moment: datetime) -> str:
    utc = moment.astimezone(timezone.utc).replace(microsecond=0)
    return utc.strftime("%Y-%m-%dT%H:%M:%SZ")


def _shift_utc(created_utc: str, seconds: int) -> str:
    if seconds == 0:
        return created_utc
    parsed = datetime.fromisoformat(created_utc.replace("Z", "+00:00"))
    shifted = parsed + timedelta(seconds=seconds)
    return shifted.strftime("%Y-%m-%dT%H:%M:%SZ")


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return max(1, int(raw.strip()))
    except ValueError:
        logger.warning("ignoring %s=%r", name, raw)
        return default


def _env_limit(name: str, default: int | None) -> int | None:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return _normalize_limit(int(raw.strip()))
    except ValueError:
        logger.warning("ignoring %s=%r", name, raw)
        return default


def _env_duration(name: str) -> float | None:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return None
    try:
        value = float(raw.strip())
    except ValueError:
        logger.warning("ignoring %s=%r", name, raw)
        return None
    if value <= 0:
        return None
    return value


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return float(raw.strip())
    except ValueError:
        logger.warning("ignoring %s=%r", name, raw)
        return default
