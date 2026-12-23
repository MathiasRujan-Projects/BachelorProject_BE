"""Local control server for the process that owns the wheel and the microphone.

It binds to 127.0.0.1 only. The FastAPI process proxies the Profile page to it.
"""
from __future__ import annotations

import json
import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Optional
from urllib.parse import urlparse

logger = logging.getLogger("telemetry.voice_talkback.control")


class ControlServer:
    def __init__(self, service: Any, port: int = 8765) -> None:
        self.service = service
        self.port = int(port)
        self.httpd: Optional[ThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None

    def start(self) -> bool:
        handler = _handler(self.service)
        try:
            self.httpd = ThreadingHTTPServer(("127.0.0.1", self.port), handler)
            self.port = int(self.httpd.server_address[1])
        except OSError:
            logger.exception("talkback control port %s is unavailable", self.port)
            self.httpd = None
            return False
        self._thread = threading.Thread(target=self.httpd.serve_forever, name="talkback-control", daemon=True)
        self._thread.start()
        logger.info("talkback control listening on 127.0.0.1:%s", self.port)
        return True

    def stop(self) -> None:
        if self.httpd is not None:
            self.httpd.shutdown()
            self.httpd.server_close()
            self.httpd = None


def _handler(service: Any):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt: str, *args: Any) -> None:
            return

        def do_GET(self) -> None:  # noqa: N802
            path = urlparse(self.path).path
            if self.client_address[0] not in {"127.0.0.1", "::1"}:
                self._send(403, {"error": "local only"})
                return
            if path == "/status":
                self._send(200, service.status())
            elif path == "/devices":
                self._send(200, {"service": "online", "devices": service.devices()})
            elif path == "/register":
                self._send(200, service.registration_status())
            else:
                self._send(404, {"error": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            path = urlparse(self.path).path
            if self.client_address[0] not in {"127.0.0.1", "::1"}:
                self._send(403, {"error": "local only"})
                return
            body = self._body()
            if path == "/register/start":
                timeout = body.get("timeout_s", 15)
                try:
                    timeout_s = float(timeout)
                except (TypeError, ValueError):
                    self._send(400, {"ok": False, "error": "invalid_timeout"})
                    return
                self._send(200, service.begin_registration(timeout_s))
            elif path == "/register/cancel":
                self._send(200, service.cancel_registration())
            elif path == "/register/finish":
                self._send(200, service.finish_registration())
            elif path == "/reload":
                self._send(200, service.reload_profile())
            elif path == "/preview":
                kind = str(body.get("which") or "")
                if kind not in ("open", "close"):
                    self._send(400, {"ok": False, "error": "invalid_preview"})
                    return
                self._send(200, service.preview(kind))
            elif path == "/ask":
                text = " ".join(str(body.get("text") or "").split())
                if not text:
                    self._send(400, {"ok": False, "error": "text required"})
                    return
                self._send(200, service.ask_text(text))
            else:
                self._send(404, {"error": "not found"})

        def _body(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0:
                return {}
            raw = self.rfile.read(min(length, 65536))
            try:
                payload = json.loads(raw.decode("utf-8"))
            except (UnicodeError, json.JSONDecodeError):
                return {}
            return payload if isinstance(payload, dict) else {}

        def _send(self, status: int, payload: dict[str, Any]) -> None:
            data = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    return Handler
