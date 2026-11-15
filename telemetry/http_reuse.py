"""Shared HTTPS opener with keep-alive; yields to ``urllib.request.urlopen`` patches in tests."""
from __future__ import annotations

import urllib.request
from typing import Optional

_stdlib_urlopen = urllib.request.urlopen
_opener: Optional[urllib.request.OpenerDirector] = None
_opener_context_id: Optional[int] = None


def urlopen(req: urllib.request.Request, timeout: float, *, context) -> object:
    if urllib.request.urlopen is not _stdlib_urlopen:
        return urllib.request.urlopen(req, timeout=timeout, context=context)
    global _opener, _opener_context_id
    ctx_id = id(context)
    if _opener is None or _opener_context_id != ctx_id:
        handler = urllib.request.HTTPSHandler(context=context)
        _opener = urllib.request.build_opener(handler)
        _opener_context_id = ctx_id
    return _opener.open(req, timeout=timeout)


def reset_http_opener() -> None:
    global _opener, _opener_context_id
    _opener = None
    _opener_context_id = None