"""Exact Docker commands for a schema dump and an isolated replay database.

These strings are what the owner runs. This module does not call Docker.
``pg_dump`` of the live ``telemetry`` database is schema-only and does not
write it. Creating or restoring a database named ``telemetry`` is refused.
"""
from __future__ import annotations

import re

LIVE_DATABASE = "telemetry"
ISOLATED_DATABASE = "telemetry_replay_test"
_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*$")
_IMAGE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_./:-]*$")

HYPERTABLE_FOLLOWUP = """
A plain ``pg_dump --schema-only`` includes tables, constraints, indexes,
enums, sequences and ``CREATE EXTENSION`` (including timescaledb). It does
not recreate TimescaleDB hypertable chunks or the catalog that makes a table
a hypertable.

On the live database, read-only, list the real hypertables. Do not invent names:

    SELECT hypertable_schema, hypertable_name
    FROM timescaledb_information.hypertables;

After the sanitized schema is restored into ``telemetry_replay_test`` only:

    SELECT create_hypertable('<table>', '<time_column>', if_not_exists => TRUE);

Never run ``create_hypertable`` against the ``telemetry`` database.
""".strip()


class CommandError(ValueError):
    """A Docker command would be unsafe to print or run."""


def _token(value: str, label: str) -> str:
    if not isinstance(value, str) or _TOKEN.fullmatch(value) is None:
        raise CommandError(f"unsafe {label}")
    return value


def schema_dump_commands(
    container: str,
    user: str,
    *,
    database: str = LIVE_DATABASE,
    host_path: str = "telemetry_schema.sql",
) -> list[str]:
    """``docker exec ... pg_dump`` then ``docker cp`` of that file.

    ``pg_dump --schema-only`` reads the named database. The default name is
    ``telemetry`` because that is the live database. The command does not
    write it.
    """
    container = _token(container, "container")
    user = _token(user, "user")
    database = _token(database, "database")
    if not host_path or host_path.startswith("-") or any(part in host_path for part in ("\n", "\r", '"', "'")):
        raise CommandError("unsafe host path")
    remote = "/tmp/telemetry_schema.sql"
    dump = (
        f"docker exec {container} pg_dump -U {user} -d {database} "
        f"--schema-only --no-owner --no-privileges -f {remote}"
    )
    copy = f"docker cp {container}:{remote} {host_path}"
    return [dump, copy]


def create_isolated_commands(
    container: str,
    user: str,
    *,
    database: str = ISOLATED_DATABASE,
    schema_file: str = "telemetry_schema.sanitized.sql",
) -> list[str]:
    """Create ``telemetry_replay_test`` and load a sanitized schema into it.

    The destination database cannot be ``telemetry``.
    """
    if database == LIVE_DATABASE:
        raise CommandError("refusing to create or modify the telemetry database")
    container = _token(container, "container")
    user = _token(user, "user")
    database = _token(database, "database")
    if not schema_file or schema_file.startswith("-") or any(part in schema_file for part in ("\n", "\r", '"')):
        raise CommandError("unsafe schema path")
    remote = "/tmp/telemetry_schema.sql"
    return [
        f'docker exec {container} psql -U {user} -d postgres -c "CREATE DATABASE {database}"',
        f"docker cp {schema_file} {container}:{remote}",
        f"docker exec {container} psql -U {user} -d {database} -f {remote}",
    ]


def throwaway_container_command(
    image: str,
    *,
    name: str = "telemetry-replay-test",
    port: int = 5434,
) -> str:
    """Run a throwaway Postgres bound to 127.0.0.1 only, never 0.0.0.0.

    ``POSTGRES_PASSWORD`` is taken from the environment of ``docker run``.
    It is not embedded in the command. ``image`` should be the image of the
    live container (``docker inspect -f "{{.Config.Image}}" <container>``).
    """
    name = _token(name, "container")
    if not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535:
        raise CommandError("port is out of range")
    if not isinstance(image, str) or _IMAGE.fullmatch(image) is None:
        raise CommandError("unsafe image")
    command = (
        f"docker run -d --name {name} -p 127.0.0.1:{port}:5432 "
        f"-e POSTGRES_PASSWORD -e POSTGRES_DB={ISOLATED_DATABASE} {image}"
    )
    if "0.0.0.0" in command or "127.0.0.1" not in command:
        raise CommandError("the published port must bind to 127.0.0.1")
    return command
