"""Local-only gate for radio control requests.

The browser on this PC calls the API through localhost. A page from another
origin, or a client that is not on this machine, is refused.
"""
from __future__ import annotations

from urllib.parse import urlparse

LOCAL_HOSTS = {"127.0.0.1", "::1"}
LOCAL_ORIGINS = {"127.0.0.1", "localhost"}


class LocalOnly(PermissionError):
    pass


def assert_local(host: str | None, origin: str | None) -> None:
    if (host or "") not in LOCAL_HOSTS:
        raise LocalOnly("radio controls accept local clients only")
    if not origin:
        return
    hostname = urlparse(origin).hostname
    if hostname not in LOCAL_ORIGINS:
        raise LocalOnly("radio controls accept the local app only")
