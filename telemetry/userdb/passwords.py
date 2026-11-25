from __future__ import annotations

import hashlib
import secrets


def hash_password(plain: str, *, iterations: int = 310_000) -> str:
    """PBKDF2-SHA256 for phase-1 seeding (stdlib only; never store plaintext)."""
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", plain.encode("utf-8"), salt, iterations)
    return f"pbkdf2_sha256${iterations}${salt.hex()}${digest.hex()}"


def verify_password(plain: str, stored: str) -> bool:
    try:
        scheme, iter_s, salt_hex, digest_hex = stored.split("$", 3)
    except ValueError:
        return False
    if scheme != "pbkdf2_sha256":
        return False
    iterations = int(iter_s)
    salt = bytes.fromhex(salt_hex)
    expected = bytes.fromhex(digest_hex)
    trial = hashlib.pbkdf2_hmac("sha256", plain.encode("utf-8"), salt, iterations)
    return secrets.compare_digest(trial, expected)