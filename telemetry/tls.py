"""TLS for the calls this backend makes to OpenAI.

On some Windows machines the system store still holds expired root certificates (Baltimore,
DST Root X3, AddTrust). Python's OpenSSL then builds the chain through one of them and refuses
the connection ("certificate has expired"), although the browser and PowerShell connect fine.
The Mozilla bundle from ``certifi`` has no expired roots, so it is used when it is installed.
"""
from __future__ import annotations

import ssl


def context() -> ssl.SSLContext:
    try:
        import certifi

        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        return ssl.create_default_context()