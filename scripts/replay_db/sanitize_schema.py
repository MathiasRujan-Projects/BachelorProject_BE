"""Strip OWNER, GRANT and role statements from a pg_dump schema file.

Stdlib only. Refuses to write the output if a password is still present.
The dump is produced inside the database container; this script runs on the
host copy and does not connect to Postgres.

    python scripts/replay_db/sanitize_schema.py telemetry_schema.sql -o telemetry_schema.sanitized.sql
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

_SECRET = re.compile(
    r"(?i)(password\s*=|password\s+'|password\s+\"|pgpassword\s*=|://[^/\s:]+:[^@\s/]+@)"
)
_DROP_PREFIXES = (
    "grant ",
    "revoke ",
    "create role ",
    "alter role ",
    "drop role ",
    "create user ",
    "alter user ",
    "drop user ",
    "set role ",
    "set session authorization ",
)
_HEADER = (
    "-- Sanitized schema dump. OWNER, GRANT and role statements removed.\n"
    "-- TimescaleDB hypertable chunks are not recreated by this file.\n"
)


class SanitizerError(ValueError):
    """The schema file still contains a password or could not be read."""


def _statements(sql: str) -> list[str]:
    """Split on semicolons that are outside quotes, comments and dollar quotes."""
    parts: list[str] = []
    buf: list[str] = []
    i = 0
    dollar: str | None = None
    in_single = False
    length = len(sql)
    while i < length:
        if dollar is not None:
            if sql.startswith(dollar, i):
                buf.append(dollar)
                i += len(dollar)
                dollar = None
                continue
            buf.append(sql[i])
            i += 1
            continue
        if in_single:
            buf.append(sql[i])
            if sql[i] == "'":
                if i + 1 < length and sql[i + 1] == "'":
                    buf.append(sql[i + 1])
                    i += 2
                    continue
                in_single = False
            i += 1
            continue
        if sql.startswith("--", i):
            end = sql.find("\n", i)
            if end < 0:
                buf.append(sql[i:])
                break
            buf.append(sql[i : end + 1])
            i = end + 1
            continue
        if sql.startswith("/*", i):
            end = sql.find("*/", i + 2)
            if end < 0:
                buf.append(sql[i:])
                break
            buf.append(sql[i : end + 2])
            i = end + 2
            continue
        if sql[i] == "'":
            in_single = True
            buf.append(sql[i])
            i += 1
            continue
        if sql[i] == "$":
            match = re.match(r"\$[A-Za-z0-9_]*\$", sql[i:])
            if match:
                dollar = match.group(0)
                buf.append(dollar)
                i += len(dollar)
                continue
        if sql[i] == ";":
            buf.append(";")
            parts.append("".join(buf))
            buf = []
            i += 1
            continue
        buf.append(sql[i])
        i += 1
    tail = "".join(buf)
    if tail.strip():
        parts.append(tail)
    return parts


def _visible(statement: str) -> str:
    text = re.sub(r"/\*.*?\*/", " ", statement, flags=re.S)
    text = re.sub(r"--.*?$", " ", text, flags=re.M)
    return " ".join(text.split()).lower()


def _dropped(statement: str) -> bool:
    words = _visible(statement)
    if not words:
        return False
    if words.startswith(_DROP_PREFIXES):
        return True
    return re.search(r"\bowner\s+to\b", words) is not None


def find_passwords(sql: str) -> list[str]:
    """Return the secret-shaped fragments still in ``sql``."""
    return [match.group(0) for match in _SECRET.finditer(sql)]


def sanitize_sql(sql: str) -> str:
    """Remove owner, grant and role statements. Raise if a password remains."""
    kept = [statement.strip() for statement in _statements(sql) if statement.strip() and not _dropped(statement)]
    body = "\n\n".join(kept)
    if body and not body.endswith("\n"):
        body += "\n"
    cleaned = _HEADER + body
    secrets = find_passwords(cleaned)
    if secrets:
        raise SanitizerError("refusing to write a schema file that still contains a password")
    return cleaned


def sanitize_file(source: Path, dest: Path) -> str:
    if source.resolve() == dest.resolve():
        raise SanitizerError("refusing to overwrite the input schema file")
    text = source.read_text(encoding="utf-8")
    cleaned = sanitize_sql(text)
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        raise SanitizerError(f"refusing to overwrite {dest}")
    dest.write_text(cleaned, encoding="utf-8")
    return cleaned


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Strip OWNER, GRANT and role statements from a schema dump.")
    parser.add_argument("source", type=Path)
    parser.add_argument("-o", "--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        sanitize_file(args.source, args.output)
    except (OSError, SanitizerError) as exc:
        print(f"sanitize failed: {exc}", file=sys.stderr)
        return 1
    print(f"wrote {args.output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
