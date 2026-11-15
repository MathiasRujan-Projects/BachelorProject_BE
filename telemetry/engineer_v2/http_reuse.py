"""Process-wide HTTP opener with TLS context reuse (OpenAI + ElevenLabs)."""
from __future__ import annotations

import urllib.request
from typing import Optional

_opener: Optional[urllib.request.OpenerDirector] = None
_opener_context_id: Optional[int] = None


def urlopen(req: urllib.request.Request, timeout: float, *, context) -> object:
    """``urlopen`` that keeps a single HTTPS opener per TLS context."""
    global _opener, _opener_context_id
    ctx_id = id(context)
    if _opener is None or _opener_context_id != ctx_id:
        handler = urllib.request.HTTPSHandler(context=context)
        _opener = urllib.request.build_opener(handler)
        _opener_context_id = ctx_id
    return _opener.open(req, timeout=timeout)


def reset_http_opener() -> None:
    """Testing hook to drop the cached opener."""
    global _opener, _opener_context_id
    _opener = None
    _opener_context_id = None