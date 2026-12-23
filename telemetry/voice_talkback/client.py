"""Proxy from the API process to the local talkback control port."""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from typing import Any, Optional


def control_port() -> int:
    try:
        return int(os.getenv("TALKBACK_CONTROL_PORT", "8765"))
    except ValueError:
        return 8765


def talkback_request(method: str, path: str, body: Optional[dict[str, Any]] = None, timeout: float = 0.6) -> tuple[int, dict[str, Any]]:
    url = f"http://127.0.0.1:{control_port()}{path}"
    data = None if body is None else json.dumps(body).encode("utf-8")
    request = urllib.request.Request(url, data=data, method=method, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
            return int(response.status), payload if isinstance(payload, dict) else {}
    except urllib.error.HTTPError as exc:
        try:
            payload = json.loads(exc.read().decode("utf-8"))
        except (OSError, json.JSONDecodeError, UnicodeError):
            payload = {"error": "talkback_error"}
        return int(exc.code), payload if isinstance(payload, dict) else {"error": "talkback_error"}
    except Exception:
        return 0, {"service": "offline", "error": "service_offline"}
