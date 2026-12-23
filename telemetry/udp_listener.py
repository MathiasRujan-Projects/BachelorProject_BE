from __future__ import annotations

import logging
import os
import socket
import threading
import time
from typing import TYPE_CHECKING, Optional, Tuple

from telemetry.live_diagnostics import JsonlLog, MotionExProbe, default_log_root, diagnostics_enabled
from telemetry.parser import PACKET_ID_MOTION_EX, parse_f1_packet
from telemetry.state import TelemetryState

if TYPE_CHECKING:
    from telemetry.mysql_sink import TelemetryMysqlSink
    from telemetry.pg_sink import TelemetryPgSink
    from telemetry.userdb.recorder import UserdbRecorder


logger = logging.getLogger("telemetry.udp")


class UdpTelemetryListener:
    def __init__(
        self,
        state: TelemetryState,
        host: str = "0.0.0.0",
        port: int = 20777,
        pg_sink: Optional["TelemetryPgSink"] = None,
        mysql_sink: Optional["TelemetryMysqlSink"] = None,
        userdb_recorder: Optional["UserdbRecorder"] = None,
        recorder: object | None = None,
    ) -> None:
        self._state = state
        self._mysql_sink = mysql_sink
        self._pg_sink = pg_sink
        self._userdb_recorder = userdb_recorder
        self._host = host
        self._port = port
        self._recorder = recorder
        self._thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        self._socket: Optional[socket.socket] = None
        self._log_line_counter = 0
        self._packet_counter = 0
        self._parsed_counter = 0
        self._last_source: Optional[Tuple[str, int]] = None
        self._last_packet_bytes = 0
        self._last_received_at: Optional[float] = None
        self._bind_error: Optional[str] = None
        self._packet_lock = threading.Lock()
        self._last_by_id: dict[int, tuple[float, bytes]] = {}
        motion_log = JsonlLog(default_log_root()) if diagnostics_enabled() else None
        self._motion_ex = MotionExProbe(motion_log)

    def _fan_out_telemetry(self, telemetry: dict) -> None:
        """Non-blocking sink offers; user DB failures must never break the UDP thread."""
        if self._mysql_sink is not None:
            self._mysql_sink.offer(telemetry)
        if self._pg_sink is not None:
            self._pg_sink.offer(telemetry)
        if self._userdb_recorder is not None:
            try:
                self._userdb_recorder.offer(telemetry)
            except Exception:
                logger.exception("userdb offer failed")

    def get_status(self) -> dict[str, object]:
        src = self._last_source
        return {
            "listening": self._socket is not None,
            "host": self._host,
            "port": self._port,
            "packet_count": self._packet_counter,
            "parsed_count": self._parsed_counter,
            "last_source": f"{src[0]}:{src[1]}" if src else None,
            "last_packet_bytes": self._last_packet_bytes,
            "last_received_at": self._last_received_at,
            "bind_error": self._bind_error,
        }

    def parser_debug_snapshot(self) -> dict[str, object]:
        from telemetry.parser_debug import build_snapshot

        with self._packet_lock:
            packets = {pid: (ts, bytes(raw)) for pid, (ts, raw) in self._last_by_id.items()}
        status = self.get_status()
        return build_snapshot(
            packets,
            listening=bool(status["listening"]),
            packet_count=int(status["packet_count"]),
        )

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return

        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run, daemon=True, name="udp-telemetry-listener")
        self._thread.start()
        logger.info("UDP telemetry listener started on %s:%s", self._host, self._port)

    def stop(self) -> None:
        self._stop_event.set()
        if self._socket:
            try:
                self._socket.close()
            except OSError:
                pass
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        logger.info("UDP telemetry listener stopped")

    def set_recorder(self, recorder: object | None) -> None:
        """Attach a raw-UDP recorder, or None so the tap stays off the hot path."""
        self._recorder = recorder

    def _clear_console_if_needed(self) -> None:
        if self._log_line_counter < 250:
            return
        os.system("cls" if os.name == "nt" else "clear")
        self._log_line_counter = 0
        logger.info("Console cleared after 250 UDP debug lines")

    def _run(self) -> None:
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind((self._host, self._port))
            sock.settimeout(0.5)
            self._socket = sock
            self._bind_error = None
        except OSError as exc:
            self._bind_error = str(exc)
            logger.exception("Failed to start UDP listener: %s", exc)
            return

        while not self._stop_event.is_set():
            try:
                packet, address = sock.recvfrom(4096)
            except socket.timeout:
                continue
            except OSError:
                break

            # Raw capture tap. offer() only timestamps and enqueues. Disk I/O
            # and parsing stay off this thread. A recorder failure must not
            # stop ingestion. With no recorder, this is one attribute check.
            recorder = self._recorder
            if recorder is not None:
                try:
                    recorder.offer(packet, address)  # type: ignore[attr-defined]
                except Exception:
                    pass

            self._packet_counter += 1
            self._last_source = (str(address[0]), int(address[1]))
            self._last_packet_bytes = len(packet)
            self._last_received_at = time.time()
            if len(packet) > 6:
                with self._packet_lock:
                    self._last_by_id[int(packet[6])] = (self._last_received_at, bytes(packet))

            if len(packet) > 6 and int(packet[6]) == PACKET_ID_MOTION_EX:
                try:
                    self._state.note_motion_ex(self._motion_ex.observe(packet))
                except Exception:
                    logger.exception("motion ex diagnostic failed")

            if self._packet_counter == 1 or self._packet_counter % 50 == 0:
                logger.info(
                    "UDP packets: %s | latest source: %s:%s (%s bytes)",
                    self._packet_counter,
                    address[0],
                    address[1],
                    len(packet),
                )
                self._log_line_counter += 1
                self._clear_console_if_needed()

            telemetry = parse_f1_packet(packet)
            if telemetry is not None:
                self._parsed_counter += 1
                self._state.update(telemetry)
                self._fan_out_telemetry(telemetry)
