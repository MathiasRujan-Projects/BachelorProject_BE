"""Read-only, schema-driven export of one Postgres session.

The owner runs this locally against Docker Postgres (database ``telemetry``
is allowed here, and only as a read). Agents do not run it. Every statement
this module sends is a ``SELECT`` or ``SET TRANSACTION READ ONLY``.

Tables and columns come from ``information_schema.columns``, ``pg_catalog``
and ``pg_enum``. Nothing in this file is a hardcoded column list. A table is
session-scoped when it has a ``session_uid`` / ``session_id`` column, or one
foreign key to a table that has one (so ``lap_feature`` follows ``lap``).

``schema.json`` is the map downstream tools must use. ``require_columns``
fails if a column is not in that document. ``schema_mismatch.json`` compares
the live columns with the INSERT/SELECT text in the pg sink and the
DbLapSource queries.
"""
from __future__ import annotations

import argparse
import ast
import gzip
import json
import math
import os
import re
import shutil
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from telemetry.replay.contract import Fidelity, REPLAY_FORMAT_VERSION

PROCESSED_FILENAME = "processed.jsonl"
RECONSTRUCT_FILENAME = "reconstruct_frames.jsonl"
META_FILENAME = "meta.json"
SCHEMA_FILENAME = "schema.json"
MISMATCH_FILENAME = "schema_mismatch.json"
TABLES_DIRNAME = "tables"
DEFAULT_SCHEMAS = ("public",)
# Tables the completed-lap engineer, lap builder, pit context and opponent
# path actually read. car_motion, driver_input and car_damage are high-rate
# and stay out of this profile unless the export is full.
REPLAY_MIN_TABLES = frozenset(
    {
        "session",
        "session_participant",
        "lap",
        "lap_feature",
        "race_state",
        "session_event",
        "session_condition",
        "strategy_state",
        "tyre_set",
        "tyre_state",
        "opponent_participant",
        "opponent_lap",
        "opponent_stint",
        "opponent_result",
    }
)
# What list-sessions counts, one column per table. Not a "frames" total.
LIST_COUNT_TABLES = ("race_state", "lap", "session_event", "car_motion", "opponent_lap")
_BOOKKEEPING = frozenset({"id", "created_at", "updated_at", "last_updated_at", "last_seen_at"})
_CATALOG_SCHEMAS = frozenset({"information_schema", "pg_catalog", "pg_toast"})
_FUNCTIONS = frozenset(
    {
        "array_agg",
        "avg",
        "bool_and",
        "bool_or",
        "coalesce",
        "count",
        "date_trunc",
        "extract",
        "greatest",
        "lag",
        "lead",
        "least",
        "max",
        "min",
        "mode",
        "nullif",
        "power",
        "round",
        "row_number",
        "sqrt",
        "string_agg",
        "sum",
        "unnest",
    }
)

_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_URI_PASSWORD = re.compile(r"((?:postgres(?:ql)?|cockroach)://[^/\s:]+:)([^@/\s]+)(@)", re.I)
_KEYWORD_PASSWORD = re.compile(
    r"(?i)((?:password|pgpassword)\s*=\s*)('[^']*'|\"[^\"]*\"|\S+)"
)
_DBNAME = re.compile(r"(?i)(?:dbname|database)\s*=\s*('[^']*'|\"[^\"]*\"|\S+)")
_URI_DB = re.compile(r"(?i)postgres(?:ql)?://[^/\s]*/([^?\s]+)")

_SKIP_SCHEMAS = {"pg_catalog", "information_schema", "pg_toast"}
_WRITER_FILES = (
    "pg_sink.py",
    "opponent_telemetry.py",
    "lap_builder.py",
    "feature_builder.py",
    "strategy_snapshot.py",
    "live_race_engineer.py",
)
_SQL_KEYWORDS = frozenset(
    """
    select from where and or not as on join left right inner outer full cross
    group by order limit offset insert into values update set delete returning
    on conflict do nothing excluded coalesce max min count sum avg distinct case
    when then else end null true false now desc asc having union all exists
    cast using lateral is nulls last first with recursive filter over partition
    integer text bigint boolean smallint real float double numeric timestamp
    interval primary key references default constraint index unique check
    """.split()
)

_COLUMNS_SQL = """
SELECT
  c.table_schema AS table_schema,
  c.table_name AS table_name,
  c.column_name AS column_name,
  c.data_type AS data_type,
  c.udt_schema AS udt_schema,
  c.udt_name AS udt_name,
  c.is_nullable AS is_nullable,
  c.ordinal_position AS ordinal_position
FROM information_schema.columns c
JOIN information_schema.tables t
  ON t.table_schema = c.table_schema
 AND t.table_name = c.table_name
WHERE t.table_type = 'BASE TABLE'
  AND c.table_schema <> 'pg_catalog'
  AND c.table_schema <> 'information_schema'
ORDER BY c.table_schema, c.table_name, c.ordinal_position
"""

_ENUM_SQL = """
SELECT
  n.nspname AS schema_name,
  t.typname AS type_name,
  e.enumlabel AS label,
  e.enumsortorder AS sort_order
FROM pg_catalog.pg_type t
JOIN pg_catalog.pg_enum e ON e.enumtypid = t.oid
JOIN pg_catalog.pg_namespace n ON n.oid = t.typnamespace
WHERE n.nspname <> 'pg_catalog'
  AND n.nspname <> 'information_schema'
ORDER BY n.nspname, t.typname, e.enumsortorder
"""

_FK_SQL = """
SELECT
  src_ns.nspname AS table_schema,
  src.relname AS table_name,
  src_att.attname AS column_name,
  dst_ns.nspname AS foreign_schema,
  dst.relname AS foreign_table,
  dst_att.attname AS foreign_column
FROM pg_catalog.pg_constraint con
JOIN pg_catalog.pg_class src ON src.oid = con.conrelid
JOIN pg_catalog.pg_namespace src_ns ON src_ns.oid = src.relnamespace
JOIN pg_catalog.pg_class dst ON dst.oid = con.confrelid
JOIN pg_catalog.pg_namespace dst_ns ON dst_ns.oid = dst.relnamespace
JOIN LATERAL unnest(con.conkey, con.confkey) AS cols(src_attnum, dst_attnum) ON true
JOIN pg_catalog.pg_attribute src_att
  ON src_att.attrelid = src.oid AND src_att.attnum = cols.src_attnum
JOIN pg_catalog.pg_attribute dst_att
  ON dst_att.attrelid = dst.oid AND dst_att.attnum = cols.dst_attnum
WHERE con.contype = 'f'
  AND src_ns.nspname <> 'pg_catalog'
  AND src_ns.nspname <> 'information_schema'
"""

_NOTES = (
    "Decoded rows from Postgres. There is no raw UDP in this file. "
    "fidelity is processed, so a replay bypasses the socket and the parser. "
    "Map columns from schema.json and fail if a required column is absent. "
    "This export does not prove live gameplay."
)


class ExportError(RuntimeError):
    """The export could not be read, or a statement was not a read."""


@dataclass(frozen=True)
class ColumnInfo:
    schema: str
    table: str
    name: str
    data_type: str
    udt_schema: str
    udt_name: str
    nullable: bool
    position: int
    enum_labels: tuple[str, ...] = ()


@dataclass(frozen=True)
class ForeignKey:
    schema: str
    table: str
    column: str
    foreign_schema: str
    foreign_table: str
    foreign_column: str


@dataclass
class DatabaseSchema:
    columns: list[ColumnInfo] = field(default_factory=list)
    foreign_keys: list[ForeignKey] = field(default_factory=list)
    enums: dict[tuple[str, str], tuple[str, ...]] = field(default_factory=dict)

    def column_map(self) -> dict[tuple[str, str], list[ColumnInfo]]:
        grouped: dict[tuple[str, str], list[ColumnInfo]] = {}
        for column in self.columns:
            grouped.setdefault((column.schema, column.table), []).append(column)
        for items in grouped.values():
            items.sort(key=lambda item: item.position)
        return grouped


@dataclass(frozen=True)
class ScopedTable:
    schema: str
    table: str
    session_key: str | None
    via: str | None = None
    via_schema: str | None = None
    via_column: str | None = None
    child_column: str | None = None

    @property
    def direct(self) -> bool:
        return self.session_key is not None and self.via is None


def _safe_ident(name: str) -> str:
    if not isinstance(name, str) or _IDENT.fullmatch(name) is None:
        raise ExportError(f"refusing unsafe identifier {name!r}")
    return '"' + name + '"'


def _skip_schema(name: str) -> bool:
    folded = name.lower()
    if folded in _SKIP_SCHEMAS or folded.startswith("pg_"):
        return True
    return folded.startswith("_timescaledb") or folded.startswith("timescaledb")


def _session_key(names: Sequence[str]) -> str | None:
    matches = []
    for name in names:
        folded = name.lower().replace("_", "")
        if folded in {"sessionuid", "sessionid"} or folded.endswith("sessionuid"):
            matches.append(name)
    if not matches:
        return None

    def rank(name: str) -> tuple[int, str]:
        folded = name.lower().replace("_", "")
        if folded == "sessionuid":
            return (0, name)
        if folded == "sessionid":
            return (1, name)
        return (2, name)

    return sorted(matches, key=rank)[0]


def redact_dsn(dsn: str) -> str:
    """Hide passwords in a libpq URI or keyword DSN. The secret is not returned."""
    redacted = _URI_PASSWORD.sub(r"\1***\3", dsn)
    return _KEYWORD_PASSWORD.sub(r"\1***", redacted)


def database_name(dsn: str) -> str | None:
    match = _DBNAME.search(dsn)
    if match:
        return match.group(1).strip("'\"")
    uri = _URI_DB.search(dsn)
    if uri:
        name = uri.group(1)
        return name or None
    return None


def connection_summary(dsn: str | None) -> dict[str, Any]:
    """Connection fields safe to write. Never reads ``F1_PG_PASSWORD``."""
    if dsn:
        return {"database": database_name(dsn), "dsn_redacted": redact_dsn(dsn)}
    env_dsn = os.environ.get("F1_PG_DSN")
    if env_dsn:
        return {"database": database_name(env_dsn), "dsn_redacted": redact_dsn(env_dsn)}
    return {
        "host": os.environ.get("F1_PG_HOST", "127.0.0.1"),
        "port": os.environ.get("F1_PG_PORT", "5433"),
        "user": os.environ.get("F1_PG_USER", "postgres"),
        "database": os.environ.get("F1_PG_DATABASE", "telemetry"),
        "password": "***",
    }


def json_ready(value: Any) -> Any:
    if value is None or isinstance(value, str) or isinstance(value, bool):
        return value
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, Decimal):
        integral = value.to_integral_value()
        if value == integral:
            return int(integral)
        return float(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value).hex()
    if isinstance(value, Mapping):
        return {str(key): json_ready(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_ready(item) for item in value]
    return str(value)


def _is_read_only(sql: str) -> bool:
    text = " ".join(sql.split()).strip().lower().rstrip(";")
    if text == "set transaction read only":
        return True
    if not text.startswith("select ") and text != "select":
        return False
    if " into " in f" {text} ":
        return False
    return True


def _execute(cur: Any, sql: str, params: Sequence[Any] | None = None) -> None:
    if not _is_read_only(sql):
        token = sql.split(None, 1)[0] if sql.split() else "empty"
        raise ExportError(f"refusing statement that is not read-only: {token}")
    if params is None:
        cur.execute(sql)
    else:
        cur.execute(sql, params)


def _as_dicts(raw: Sequence[Any], description: Sequence[Any] | None) -> list[dict[str, Any]]:
    if not raw:
        return []
    if isinstance(raw[0], Mapping):
        return [dict(row) for row in raw]
    if not description:
        raise ExportError("SELECT result has no column names")
    names = [column[0] for column in description]
    return [dict(zip(names, row)) for row in raw]


def _fetchall_dicts(cur: Any) -> list[dict[str, Any]]:
    return _as_dicts(cur.fetchall(), getattr(cur, "description", None))


def _open_read_only(conn: Any) -> Any:
    if not hasattr(conn, "transaction"):
        raise ExportError("connection must provide transaction()")
    ctx = conn.transaction()
    ctx.__enter__()
    try:
        with conn.cursor() as cur:
            _execute(cur, "SET TRANSACTION READ ONLY")
    except Exception:
        ctx.__exit__(*sys.exc_info())
        raise
    return ctx


def _server_cursor(conn: Any, name: str) -> Any:
    try:
        return conn.cursor(name=name)
    except TypeError:
        return conn.cursor()


def _load_schema(cur: Any) -> DatabaseSchema:
    schema = DatabaseSchema()
    _execute(cur, _COLUMNS_SQL)
    for row in _fetchall_dicts(cur):
        table_schema = str(row["table_schema"])
        table_name = str(row["table_name"])
        column_name = str(row["column_name"])
        if _skip_schema(table_schema):
            continue
        if _IDENT.fullmatch(table_name) is None or _IDENT.fullmatch(column_name) is None:
            continue
        nullable = str(row.get("is_nullable") or "").upper() == "YES"
        schema.columns.append(
            ColumnInfo(
                schema=table_schema,
                table=table_name,
                name=column_name,
                data_type=str(row.get("data_type") or ""),
                udt_schema=str(row.get("udt_schema") or ""),
                udt_name=str(row.get("udt_name") or ""),
                nullable=nullable,
                position=int(row.get("ordinal_position") or 0),
            )
        )
    _execute(cur, _ENUM_SQL)
    grouped: dict[tuple[str, str], list[tuple[float, str]]] = {}
    for row in _fetchall_dicts(cur):
        key = (str(row["schema_name"]), str(row["type_name"]))
        if _skip_schema(key[0]):
            continue
        grouped.setdefault(key, []).append((float(row.get("sort_order") or 0), str(row["label"])))
    schema.enums = {key: tuple(label for _order, label in sorted(items)) for key, items in grouped.items()}
    labels_by_name = {name: labels for (_schema, name), labels in schema.enums.items()}
    enriched: list[ColumnInfo] = []
    for column in schema.columns:
        labels = schema.enums.get((column.udt_schema, column.udt_name)) or labels_by_name.get(column.udt_name, ())
        enriched.append(
            ColumnInfo(
                schema=column.schema,
                table=column.table,
                name=column.name,
                data_type=column.data_type,
                udt_schema=column.udt_schema,
                udt_name=column.udt_name,
                nullable=column.nullable,
                position=column.position,
                enum_labels=tuple(labels),
            )
        )
    schema.columns = enriched
    _execute(cur, _FK_SQL)
    for row in _fetchall_dicts(cur):
        table_schema = str(row["table_schema"])
        if _skip_schema(table_schema) or _skip_schema(str(row["foreign_schema"])):
            continue
        names = (
            table_schema,
            str(row["table_name"]),
            str(row["column_name"]),
            str(row["foreign_schema"]),
            str(row["foreign_table"]),
            str(row["foreign_column"]),
        )
        if any(_IDENT.fullmatch(name) is None for name in names):
            continue
        schema.foreign_keys.append(ForeignKey(*names))
    return schema


def session_tables(schema: DatabaseSchema) -> list[ScopedTable]:
    """Tables with a session key, plus one foreign-key hop to those tables."""
    grouped = schema.column_map()
    direct: dict[tuple[str, str], ScopedTable] = {}
    for key, columns in grouped.items():
        session_key = _session_key([column.name for column in columns])
        if session_key is None:
            continue
        direct[key] = ScopedTable(schema=key[0], table=key[1], session_key=session_key)
    children: list[ScopedTable] = []
    for fk in schema.foreign_keys:
        parent = direct.get((fk.foreign_schema, fk.foreign_table))
        child_key = (fk.schema, fk.table)
        if parent is None or child_key in direct:
            continue
        children.append(
            ScopedTable(
                schema=fk.schema,
                table=fk.table,
                session_key=None,
                via=parent.table,
                via_schema=parent.schema,
                via_column=fk.foreign_column,
                child_column=fk.column,
            )
        )
    children.sort(key=lambda item: (item.schema, item.table, item.via or "", item.child_column or ""))
    seen: set[tuple[str, str]] = set()
    chosen: list[ScopedTable] = []
    for child in children:
        identity = (child.schema, child.table)
        if identity in seen:
            continue
        seen.add(identity)
        chosen.append(child)
    ordered = list(direct.values()) + chosen
    ordered.sort(key=lambda item: (item.schema, item.table))
    return ordered


def limit_schemas(schema: DatabaseSchema, schemas: Sequence[str]) -> tuple[DatabaseSchema, list[str]]:
    """Keep ``schemas`` (default public). Return the kept schema and the omitted names."""
    allowed = {item.lower() for item in schemas}
    if not allowed:
        raise ExportError("schemas must name at least one schema")
    present = {column.schema for column in schema.columns}
    omitted = sorted(name for name in present if name.lower() not in allowed)
    kept = DatabaseSchema(
        columns=[column for column in schema.columns if column.schema.lower() in allowed],
        foreign_keys=[
            fk
            for fk in schema.foreign_keys
            if fk.schema.lower() in allowed and fk.foreign_schema.lower() in allowed
        ],
        enums={key: labels for key, labels in schema.enums.items() if key[0].lower() in allowed},
    )
    return kept, omitted


def schema_document(
    schema: DatabaseSchema,
    *,
    connection: Mapping[str, Any],
    omitted: Sequence[str] = (),
) -> dict[str, Any]:
    grouped = schema.column_map()
    scoped = {(item.schema, item.table): item for item in session_tables(schema)}
    tables = []
    for key in sorted(grouped):
        columns = grouped[key]
        scope = scoped.get(key)
        tables.append(
            {
                "schema": key[0],
                "name": key[1],
                "qualified": f"{key[0]}.{key[1]}",
                "session_key": None if scope is None else scope.session_key,
                "session_via": None
                if scope is None or scope.via is None
                else {
                    "schema": scope.via_schema,
                    "table": scope.via,
                    "column": scope.via_column,
                    "child_column": scope.child_column,
                },
                "columns": [
                    {
                        "name": column.name,
                        "data_type": column.data_type,
                        "udt_name": column.udt_name,
                        "nullable": column.nullable,
                        "position": column.position,
                        "enum_labels": list(column.enum_labels) or None,
                    }
                    for column in columns
                ],
            }
        )
    enums = [
        {"schema": item[0], "name": item[1], "labels": list(labels)}
        for item, labels in sorted(schema.enums.items())
    ]
    return {
        "replay_format_version": REPLAY_FORMAT_VERSION,
        "kind": "database_schema",
        "connection": dict(connection),
        "schemas_included": sorted({column.schema for column in schema.columns}),
        "schemas_omitted": list(omitted),
        "tables": tables,
        "enums": enums,
    }


def require_columns(schema_doc: Mapping[str, Any], table: str, columns: Sequence[str]) -> None:
    """Fail if ``schema.json`` does not list every named column of ``table``."""
    tables = schema_doc.get("tables")
    if not isinstance(tables, list):
        raise ExportError("schema.json has no tables list")
    if "." in table:
        schema_name, bare = table.split(".", 1)
        match = [
            item
            for item in tables
            if isinstance(item, Mapping) and item.get("schema") == schema_name and item.get("name") == bare
        ]
    else:
        match = [item for item in tables if isinstance(item, Mapping) and item.get("name") == table]
        if len(match) > 1:
            public = [item for item in match if item.get("schema") in (None, "public")]
            if len(public) == 1:
                match = public
            else:
                raise ExportError(f"schema.json has more than one {table}; use a schema-qualified name")
    if not match:
        raise ExportError(f"schema.json has no table {table}")
    present = {
        str(column.get("name"))
        for item in match
        for column in (item.get("columns") or [])
        if isinstance(column, Mapping)
    }
    missing = [name for name in columns if name not in present]
    if missing:
        raise ExportError(f"{table} is missing columns: {', '.join(missing)}")


def _resolve_tuple(node: ast.AST, env: dict[str, tuple[str, ...]]) -> tuple[str, ...] | None:
    if isinstance(node, (ast.Tuple, ast.List)):
        values: list[str] = []
        for elt in node.elts:
            if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                values.append(elt.value)
            else:
                return None
        return tuple(values)
    if isinstance(node, ast.Name):
        return env.get(node.id)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left = _resolve_tuple(node.left, env)
        right = _resolve_tuple(node.right, env)
        if left is None or right is None:
            return None
        return left + right
    return None


def _looks_like_sql(sql: str) -> bool:
    stripped = _strip_sql_comments(sql).strip().lower()
    return stripped.startswith(("select", "insert", "update", "delete", "with"))


def _strip_sql_comments(sql: str) -> str:
    sql = re.sub(r"/\*.*?\*/", " ", sql, flags=re.S)
    return re.sub(r"--.*?$", " ", sql, flags=re.M)


def _db_index(schema: DatabaseSchema) -> dict[str, set[str]]:
    index: dict[str, set[str]] = {}
    for column in schema.columns:
        index.setdefault(column.table, set()).add(column.name)
    return index


def _owner_of(column: str, db: Mapping[str, set[str]], prefer: Sequence[str] = ()) -> str | None:
    owners = [table for table, columns in db.items() if column in columns]
    if not owners:
        return None
    for table in prefer:
        if table in owners:
            return table
    return sorted(owners)[0]


def analyse_sql(
    sql: str,
    db: Mapping[str, set[str]],
    *,
    filename: str,
    line: int,
) -> tuple[list[dict[str, Any]], set[str], dict[str, set[str]]]:
    """Classify names in one SQL string.

    Returns findings, the real tables the statement touches, and the columns
    attributed to those tables. A name is ``real_missing`` only when the code
    reads or writes it on a resolved table and no table has that column.
    """
    text = _strip_sql_comments(sql)
    findings: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    referenced: set[str] = set()
    named: dict[str, set[str]] = {}

    def add(classification: str, column: str, table: str | None, resolved: str | None = None) -> None:
        key = (classification, column, table or "")
        if key in seen:
            return
        seen.add(key)
        findings.append(
            {
                "classification": classification,
                "table": table,
                "column": column,
                "resolved_table": resolved,
                "file": filename,
                "line": line,
            }
        )

    derived = {
        name
        for name in re.findall(r"\bAS\s+([A-Za-z_][A-Za-z0-9_]*)", text, flags=re.I)
    }
    derived.update(
        name
        for name in re.findall(
            r"(?:WITH|,)\s+([A-Za-z_][A-Za-z0-9_]*)\s+AS\s*\(",
            text,
            flags=re.I,
        )
    )
    alias_to_table: dict[str, str] = {}
    relation = re.compile(
        r"\b(?:FROM|JOIN)\s+(?:([A-Za-z_][A-Za-z0-9_]*)\.)?([A-Za-z_][A-Za-z0-9_]*)"
        r"(?:\s+(?:AS\s+)?([A-Za-z_][A-Za-z0-9_]*))?",
        flags=re.I,
    )
    for match in relation.finditer(text):
        schema_name, table, alias = match.group(1), match.group(2), match.group(3)
        if schema_name and schema_name.lower() in _CATALOG_SCHEMAS:
            continue
        if table.lower() in _SQL_KEYWORDS or table.lower() in _CATALOG_SCHEMAS:
            continue
        if table in derived:
            if alias and alias.lower() not in _SQL_KEYWORDS:
                alias_to_table[alias] = table
            continue
        referenced.add(table)
        alias_to_table[table] = table
        if alias and alias.lower() not in _SQL_KEYWORDS and alias not in derived:
            alias_to_table[alias] = table
            if alias not in db.get(table, set()) and _owner_of(alias, db) is None:
                add("keyword", alias, table)
    for name in sorted(derived):
        owner = _owner_of(name, db)
        if owner is None and name.lower() not in _SQL_KEYWORDS and name.lower() not in _FUNCTIONS:
            add("derived_alias", name, None)
        elif owner is not None and owner not in referenced and name.lower() not in _FUNCTIONS:
            add("wrong_attribution_resolved", name, None, owner)
    for name in sorted(_FUNCTIONS):
        if re.search(rf"\b{name}\s*\(", text, flags=re.I):
            add("keyword", name, None)
    for match in re.finditer(
        r"INSERT\s+INTO\s+(?:([A-Za-z_][A-Za-z0-9_]*)\.)?([A-Za-z_][A-Za-z0-9_]*)\s*\(([^)]*)\)",
        text,
        flags=re.I | re.S,
    ):
        schema_name, table = match.group(1), match.group(2)
        if schema_name and schema_name.lower() in _CATALOG_SCHEMAS:
            continue
        referenced.add(table)
        for column in re.findall(r"[A-Za-z_][A-Za-z0-9_]*", match.group(3)):
            if column.lower() in _SQL_KEYWORDS:
                continue
            _attribute_write(add, named, db, table, column, referenced)
    for match in re.finditer(r"\b([A-Za-z_][A-Za-z0-9_]*)\.([A-Za-z_][A-Za-z0-9_]*)\b", text):
        qualifier, column = match.group(1), match.group(2)
        if qualifier.lower() in _CATALOG_SCHEMAS or qualifier.lower() == "excluded":
            continue
        if qualifier not in alias_to_table:
            continue
        table = alias_to_table[qualifier]
        if table in derived:
            add("derived_alias", column, table)
            continue
        if column.lower() in _SQL_KEYWORDS or column.lower() in _FUNCTIONS:
            add("keyword", column, table)
            continue
        _attribute_read(add, named, db, table, column, referenced)
    return findings, referenced, named


def _attribute_write(
    add: Callable[..., None],
    named: dict[str, set[str]],
    db: Mapping[str, set[str]],
    table: str,
    column: str,
    referenced: set[str],
) -> None:
    if column in db.get(table, set()):
        named.setdefault(table, set()).add(column)
        return
    owner = _owner_of(column, db, prefer=tuple(referenced))
    if owner is not None and owner != table:
        add("wrong_attribution_resolved", column, table, owner)
        named.setdefault(owner, set()).add(column)
        return
    add("real_missing", column, table, None)


def _attribute_read(
    add: Callable[..., None],
    named: dict[str, set[str]],
    db: Mapping[str, set[str]],
    table: str,
    column: str,
    referenced: set[str],
) -> None:
    if column in db.get(table, set()):
        named.setdefault(table, set()).add(column)
        return
    owner = _owner_of(column, db, prefer=tuple(referenced))
    if owner is not None:
        add("wrong_attribution_resolved", column, table, owner)
        named.setdefault(owner, set()).add(column)
        return
    if column.lower() in _FUNCTIONS or column.lower() in _SQL_KEYWORDS:
        add("keyword", column, table)
        return
    add("real_missing", column, table, None)


def analyse_writers(
    db: Mapping[str, set[str]],
    root: Path | None = None,
) -> tuple[list[dict[str, Any]], set[str], dict[str, set[str]]]:
    """Walk the pg sink and DbLapSource sources. Line numbers come from the AST."""
    package = Path(__file__).resolve().parents[1]
    base = package if root is None else root
    findings: list[dict[str, Any]] = []
    referenced: set[str] = set()
    named: dict[str, set[str]] = {}
    for filename in _WRITER_FILES:
        path = base / filename
        if not path.is_file():
            continue
        source = path.read_text(encoding="utf-8")
        try:
            tree = ast.parse(source)
        except SyntaxError:
            continue
        env: dict[str, tuple[str, ...]] = {}

        def visit(node: ast.AST) -> None:
            if isinstance(node, ast.Assign):
                resolved = _resolve_tuple(node.value, env)
                if resolved is not None:
                    for target in node.targets:
                        if isinstance(target, ast.Name):
                            env[target.id] = resolved
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                if _looks_like_sql(node.value):
                    found, tables, columns = analyse_sql(
                        node.value,
                        db,
                        filename=filename,
                        line=getattr(node, "lineno", 1),
                    )
                    findings.extend(found)
                    referenced.update(tables)
                    for table, cols in columns.items():
                        named.setdefault(table, set()).update(cols)
            if isinstance(node, ast.Call):
                func = node.func
                name = func.id if isinstance(func, ast.Name) else None
                line = getattr(node, "lineno", 1)
                if name == "_insert_sql" and len(node.args) >= 2:
                    table_node, cols_node = node.args[0], node.args[1]
                    columns = _resolve_tuple(cols_node, env)
                    if isinstance(table_node, ast.Constant) and isinstance(table_node.value, str) and columns:
                        table = table_node.value
                        referenced.add(table)
                        for column in columns:
                            _attribute_write(
                                lambda classification, column, table, resolved: findings.append(
                                    {
                                        "classification": classification,
                                        "table": table,
                                        "column": column,
                                        "resolved_table": resolved,
                                        "file": filename,
                                        "line": line,
                                    }
                                ),
                                named,
                                db,
                                table,
                                column,
                                referenced,
                            )
                if name == "OpponentTable" and len(node.args) >= 3:
                    table_node = node.args[0]
                    keys = _resolve_tuple(node.args[1], env) or ()
                    cols = _resolve_tuple(node.args[2], env) or ()
                    if isinstance(table_node, ast.Constant) and isinstance(table_node.value, str):
                        table = table_node.value
                        referenced.add(table)
                        for column in tuple(keys) + tuple(cols) + ("updated_at",):
                            _attribute_write(
                                lambda classification, column, table, resolved: findings.append(
                                    {
                                        "classification": classification,
                                        "table": table,
                                        "column": column,
                                        "resolved_table": resolved,
                                        "file": filename,
                                        "line": line,
                                    }
                                ),
                                named,
                                db,
                                table,
                                column,
                                referenced,
                            )
            for child in ast.iter_child_nodes(node):
                visit(child)

        visit(tree)
    return findings, referenced, named


def build_mismatch(schema: DatabaseSchema, root: Path | None = None) -> dict[str, Any]:
    """Compare writer SQL with the selected schemas. Every row is classified."""
    db = _db_index(schema)
    findings, referenced, named = analyse_writers(db, root)
    grouped: dict[str, list[dict[str, Any]]] = {
        "real_missing": [],
        "derived_alias": [],
        "wrong_attribution_resolved": [],
        "keyword": [],
    }
    seen: set[tuple[str, str, str, str, int]] = set()
    for item in findings:
        classification = str(item["classification"])
        if classification not in grouped:
            continue
        key = (
            classification,
            str(item.get("table") or ""),
            str(item.get("column") or ""),
            str(item.get("file") or ""),
            int(item.get("line") or 0),
        )
        if key in seen:
            continue
        seen.add(key)
        grouped[classification].append(item)
    for rows in grouped.values():
        rows.sort(key=lambda item: (str(item.get("file")), int(item.get("line") or 0), str(item.get("column"))))
    live_tables = {column.table for column in schema.columns}
    db_only: list[dict[str, Any]] = []
    scoped = {item.table for item in session_tables(schema)}
    for table in sorted(scoped & live_tables):
        for column in sorted(db.get(table, ())):
            if column in named.get(table, set()):
                continue
            if table not in referenced:
                kind = "unused_table"
            elif column in _BOOKKEEPING:
                kind = "bookkeeping"
            else:
                kind = "genuinely_unused_column"
            db_only.append({"table": table, "column": column, "classification": kind})
    summary = {kind: len(rows) for kind, rows in grouped.items()}
    summary["unused_table"] = sum(1 for item in db_only if item["classification"] == "unused_table")
    summary["bookkeeping"] = sum(1 for item in db_only if item["classification"] == "bookkeeping")
    summary["genuinely_unused_column"] = sum(
        1 for item in db_only if item["classification"] == "genuinely_unused_column"
    )
    return {
        "sources": [f"telemetry/{name}" for name in _WRITER_FILES],
        "summary": _mismatch_summary(summary),
        "counts": summary,
        "real_missing": grouped["real_missing"],
        "derived_alias": grouped["derived_alias"],
        "wrong_attribution_resolved": grouped["wrong_attribution_resolved"],
        "keyword": grouped["keyword"],
        "db_only": db_only,
    }


def _mismatch_summary(counts: Mapping[str, int]) -> str:
    return (
        f"real_missing={counts.get('real_missing', 0)} "
        f"derived_alias={counts.get('derived_alias', 0)} "
        f"wrong_attribution_resolved={counts.get('wrong_attribution_resolved', 0)} "
        f"keyword={counts.get('keyword', 0)} "
        f"unused_table={counts.get('unused_table', 0)} "
        f"bookkeeping={counts.get('bookkeeping', 0)} "
        f"genuinely_unused_column={counts.get('genuinely_unused_column', 0)}"
    )


def _parent_session_key(schema: DatabaseSchema, item: ScopedTable) -> str:
    if item.direct and item.session_key:
        return item.session_key
    for candidate in session_tables(schema):
        if candidate.schema == item.via_schema and candidate.table == item.via and candidate.session_key:
            return candidate.session_key
    raise ExportError(f"{item.table} does not reach a session key")


def _child_sql(schema: DatabaseSchema, item: ScopedTable, max_rows: int | None) -> tuple[str, list[Any]]:
    if not item.via_schema or not item.via or not item.child_column or not item.via_column:
        raise ExportError(f"{item.table} has no session join")
    key = _parent_session_key(schema, item)
    sql = (
        f"SELECT child.* FROM {_safe_ident(item.schema)}.{_safe_ident(item.table)} AS child "
        f"INNER JOIN {_safe_ident(item.via_schema)}.{_safe_ident(item.via)} AS parent "
        f"ON child.{_safe_ident(item.child_column)} = parent.{_safe_ident(item.via_column)} "
        f"WHERE parent.{_safe_ident(key)} = %s"
    )
    params: list[Any] = []
    if max_rows is not None:
        sql += " LIMIT %s"
        params.append(int(max_rows) + 1)
    return sql, params


def _direct_sql(item: ScopedTable, columns: Sequence[ColumnInfo], max_rows: int | None) -> tuple[str, list[Any]]:
    names = {column.name for column in columns}
    sql = (
        f"SELECT * FROM {_safe_ident(item.schema)}.{_safe_ident(item.table)} "
        f"WHERE {_safe_ident(item.session_key or '')} = %s"
    )
    order_cols = [name for name in ("session_time", "frame_id") if name in names]
    if order_cols:
        sql += " ORDER BY " + ", ".join(_safe_ident(name) for name in order_cols)
    params: list[Any] = []
    if max_rows is not None:
        sql += " LIMIT %s"
        params.append(int(max_rows) + 1)
    return sql, params


def _stream_table(
    conn: Any,
    schema: DatabaseSchema,
    item: ScopedTable,
    columns: Sequence[ColumnInfo],
    session_uid: int,
    *,
    batch_size: int,
    max_rows: int | None,
    cursor_name: str,
    write_row: Callable[[dict[str, Any]], None],
) -> tuple[int, bool]:
    if item.direct:
        sql, extra = _direct_sql(item, columns, max_rows)
    else:
        sql, extra = _child_sql(schema, item, max_rows)
    params: tuple[Any, ...] = (session_uid, *extra)
    written = 0
    truncated = False
    with _server_cursor(conn, cursor_name) as cur:
        if hasattr(cur, "itersize"):
            cur.itersize = batch_size
        _execute(cur, sql, params)
        while True:
            raw = cur.fetchmany(batch_size)
            if not raw:
                break
            for row in _as_dicts(raw, getattr(cur, "description", None)):
                if max_rows is not None and written >= max_rows:
                    truncated = True
                    break
                write_row(row)
                written += 1
            if truncated:
                break
    return written, truncated


def _frame_key(row: Mapping[str, Any]) -> tuple[float, int] | None:
    if "session_time" not in row or "frame_id" not in row:
        return None
    session_time = row.get("session_time")
    frame_id = row.get("frame_id")
    if isinstance(session_time, bool) or isinstance(frame_id, bool):
        return None
    if session_time is None or frame_id is None:
        return None
    try:
        seconds = float(session_time)
        frame = int(frame_id)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(seconds):
        return None
    return seconds, frame


def build_reconstruct_frames(packed: Sequence[tuple[str, Mapping[str, Any]]]) -> list[dict[str, Any]]:
    """Group rows that have both ``session_time`` and ``frame_id``.

    This is the input described for ``telemetry.replay.reconstruct``. Rows
    without those columns stay in ``processed.jsonl`` only.
    """
    groups: dict[tuple[float, int], dict[str, Any]] = {}
    for table, row in packed:
        ready = json_ready(dict(row))
        if not isinstance(ready, dict):
            continue
        key = _frame_key(ready)
        if key is None:
            continue
        slot = groups.get(key)
        if slot is None:
            slot = {"session_time": key[0], "frame_id": key[1], "rows": {}}
            groups[key] = slot
        slot["rows"].setdefault(table, []).append(ready)
    return [groups[key] for key in sorted(groups)]


def _dump_line(payload: Mapping[str, Any]) -> str:
    return json.dumps(json_ready(payload), ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _export_blocks(path: Path) -> bool:
    """True when ``path`` already holds an export or any other file."""
    if not path.exists():
        return False
    if not path.is_dir():
        return True
    return any(path.iterdir())


def _discard_staging(staging: Path) -> None:
    """Delete every file this run created.

    ``rmtree`` is retried because Windows can refuse a directory that a
    just-closed gzip handle still has open. A leftover sibling must not
    become the finished ``--out``.
    """
    if not staging.exists():
        return
    for attempt in range(8):
        try:
            shutil.rmtree(staging)
        except OSError:
            if attempt == 7:
                break
            time.sleep(0.05)
            continue
        return
    if not staging.is_dir():
        staging.unlink(missing_ok=True)
        return
    for path in sorted(staging.rglob("*"), reverse=True):
        try:
            if path.is_dir():
                path.rmdir()
            else:
                path.unlink()
        except OSError:
            continue
    try:
        staging.rmdir()
    except OSError:
        return


def _commit_staging(staging: Path, final: Path, overwrite: bool) -> None:
    """Move a finished staging directory onto ``final``. ``final`` stays put on failure."""
    if _export_blocks(final):
        if not overwrite:
            raise ExportError(f"refusing to overwrite {final}; pass --overwrite")
        replaced = final.with_name(f"{final.name}.replacing-{os.getpid()}")
        final.rename(replaced)
        try:
            staging.rename(final)
        except OSError:
            if not final.exists() and replaced.exists():
                replaced.rename(final)
            raise
        _discard_staging(replaced)
        return
    if final.exists() and final.is_dir():
        final.rmdir()
    staging.rename(final)


def _prepare_dir(out: Path, names: Sequence[str]) -> None:
    if any(part.lower() == "recordings" for part in out.parts):
        raise ExportError("refusing to write an export under recordings/")
    out.mkdir(parents=True, exist_ok=True)
    for name in names:
        path = out / name
        partial = path.with_name(path.name + ".partial")
        if path.exists() or partial.exists():
            raise ExportError(f"refusing to overwrite {path}")


def _write_json(path: Path, payload: Mapping[str, Any]) -> None:
    partial = path.with_name(path.name + ".partial")
    partial.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    if path.exists():
        partial.unlink(missing_ok=True)
        raise ExportError(f"refusing to overwrite {path}")
    partial.rename(path)


def _choose_tables(scoped: Sequence[ScopedTable], allow: Sequence[str] | None) -> tuple[list[ScopedTable], list[str]]:
    if allow is None:
        return list(scoped), []
    wanted = [part.strip() for part in allow if part.strip()]
    by_name: dict[str, list[ScopedTable]] = {}
    for item in scoped:
        by_name.setdefault(item.table, []).append(item)
    chosen: list[ScopedTable] = []
    missing: list[str] = []
    for name in wanted:
        hits = by_name.get(name, [])
        if not hits:
            missing.append(name)
            continue
        chosen.extend(hits)
    return chosen, missing


def _same_schema_table(scoped: Sequence[ScopedTable], schema_name: str, table: str) -> ScopedTable | None:
    direct = [
        item
        for item in scoped
        if item.table == table and item.schema == schema_name and item.direct and item.session_key
    ]
    return direct[0] if direct else None


def _count_expr(item: ScopedTable | None, session_key_sql: str) -> str:
    if item is None or not item.session_key:
        return "NULL"
    return (
        f"(SELECT COUNT(*) FROM {_safe_ident(item.schema)}.{_safe_ident(item.table)} counted"
        f" WHERE counted.{_safe_ident(item.session_key)} = {session_key_sql})"
    )


def _list_sql(schema: DatabaseSchema) -> str:
    scoped = session_tables(schema)
    session = next((item for item in scoped if item.table == "session" and item.direct), None)
    if session is None:
        raise ExportError("no session table with a session key is in this database")
    columns = {column.name for column in schema.column_map()[(session.schema, session.table)]}
    track = next((key for key in schema.column_map() if key[1] == "track" and key[0] == session.schema), None)
    if track is None:
        track = next((key for key in schema.column_map() if key[1] == "track"), None)
    track_columns = set() if track is None else {column.name for column in schema.column_map()[track]}
    if track is not None and "track_id" in columns and "name" in track_columns and "track_id" in track_columns:
        track_sql = f"COALESCE(t.{_safe_ident('name')}, CAST(s.{_safe_ident('track_id')} AS text))"
        join = (
            f" LEFT JOIN {_safe_ident(track[0])}.{_safe_ident(track[1])} AS t"
            f" ON t.{_safe_ident('track_id')} = s.{_safe_ident('track_id')}"
        )
    elif "track_id" in columns:
        track_sql = f"CAST(s.{_safe_ident('track_id')} AS text)"
        join = ""
    elif "track" in columns:
        track_sql = f"s.{_safe_ident('track')}"
        join = ""
    else:
        track_sql = "NULL"
        join = ""
    session_type = f"s.{_safe_ident('session_type')}" if "session_type" in columns else "NULL"
    key = _safe_ident(session.session_key or "")
    session_key_sql = f"s.{key}"
    selects = [
        f"s.{key} AS session_uid",
        f"{track_sql} AS track",
        f"{session_type} AS session_type",
    ]
    lap = _same_schema_table(scoped, session.schema, "lap")
    selects.append(f"{_count_expr(lap, session_key_sql)} AS lap_count")
    for table in LIST_COUNT_TABLES:
        if table == "lap":
            continue
        item = _same_schema_table(scoped, session.schema, table)
        selects.append(f"{_count_expr(item, session_key_sql)} AS {table}_rows")
    return (
        "SELECT "
        + ", ".join(selects)
        + f" FROM {_safe_ident(session.schema)}.{_safe_ident(session.table)} AS s{join} "
        + f"ORDER BY s.{key}"
    )


def _optional_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, Decimal) or (isinstance(value, float) and math.isfinite(value)):
        return int(value)
    if isinstance(value, str) and value.strip().lstrip("-").isdigit():
        return int(value)
    return None


def _list_rows(cur: Any, schema: DatabaseSchema) -> list[dict[str, Any]]:
    _execute(cur, _list_sql(schema))
    listed = []
    for row in _fetchall_dicts(cur):
        uid = _optional_int(row.get("session_uid"))
        if uid is None:
            continue
        track = row.get("track")
        item = {
            "session_uid": uid,
            "track": None if track is None or str(track) == "" else str(track),
            "session_type": json_ready(row.get("session_type")),
            "laps": _optional_int(row.get("lap_count")),
        }
        for table in LIST_COUNT_TABLES:
            if table == "lap":
                continue
            item[f"{table}_rows"] = _optional_int(row.get(f"{table}_rows"))
        listed.append(item)
    return listed


def format_session_report(rows: Sequence[Mapping[str, Any]]) -> str:
    """Row counts of named tables in the selected schema. There is no frames column.

    The old ``frames`` value was ``COUNT(*)`` of whichever ``race_state``
    sorted first by schema name. ``flashback_backup`` sorts before ``public``,
    so that column counted the backup copy and not the live telemetry.
    """
    count_fields = [f"{table}_rows" for table in LIST_COUNT_TABLES if table != "lap"]
    lines = ["\t".join(["session_uid", "track", "session_type", "laps", *count_fields])]
    tracks: set[str] = set()
    totals = {field: 0 for field in ["laps", *count_fields]}
    known = {field: True for field in totals}
    for row in rows:
        track = row.get("track")
        if track is not None and str(track) != "":
            tracks.add(str(track))
        cells = [
            str(row.get("session_uid")),
            "-" if track is None or str(track) == "" else str(track),
            "-" if row.get("session_type") is None else str(row.get("session_type")),
        ]
        for field in totals:
            value = row.get(field)
            if value is None:
                known[field] = False
                cells.append("-")
            else:
                totals[field] += int(value)
                cells.append(str(value))
        lines.append("\t".join(cells))
    parts = [f"sessions={len(list(rows))}", f"circuits={len(tracks)}"]
    for field, total in totals.items():
        parts.append(f"{field}={total if known[field] else 'unknown'}")
    lines.append(" ".join(parts))
    return "\n".join(lines) + "\n"


def _connect(connect: Callable[[], Any] | None, dsn: str | None):
    if connect is not None:
        return connect()
    chosen = dsn or os.environ.get("F1_PG_DSN")
    if chosen:
        import psycopg

        return psycopg.connect(chosen)
    from telemetry.pg_pool import get_pool

    return get_pool().connection()


def _introspect(conn: Any) -> DatabaseSchema:
    with conn.cursor() as cur:
        _execute(cur, "SET TRANSACTION READ ONLY")
        return _load_schema(cur)


def list_sessions(
    *,
    connect: Callable[[], Any] | None = None,
    dsn: str | None = None,
    schemas: Sequence[str] = DEFAULT_SCHEMAS,
) -> list[dict[str, Any]]:
    with _connect(connect, dsn) as conn:
        def work(loaded: DatabaseSchema) -> list[dict[str, Any]]:
            schema, _omitted = limit_schemas(loaded, schemas)
            with conn.cursor() as cur:
                return _list_rows(cur, schema)

        if hasattr(conn, "transaction"):
            with conn.transaction():
                with conn.cursor() as cur:
                    _execute(cur, "SET TRANSACTION READ ONLY")
                    loaded = _load_schema(cur)
                    schema, _omitted = limit_schemas(loaded, schemas)
                    return _list_rows(cur, schema)
        return work(_introspect(conn))


def _table_meta(
    item: ScopedTable | None,
    *,
    name: str,
    present: bool,
    columns: Sequence[ColumnInfo],
    row_count: int,
    truncated: bool,
    missing_columns: Sequence[str],
) -> dict[str, Any]:
    qualified = None if item is None else f"{item.schema}.{item.table}"
    return {
        "name": name,
        "schema": None if item is None else item.schema,
        "qualified": qualified if item is not None else name,
        "file": None if item is None else f"{TABLES_DIRNAME}/{item.schema}.{item.table}.jsonl.gz",
        "present": present,
        "session_key": None if item is None else item.session_key,
        "session_via": None if item is None or item.via is None else item.via,
        "row_count": row_count,
        "truncated": truncated,
        "columns_present": [column.name for column in columns],
        "columns_missing": list(missing_columns),
    }


def _normalise_profile(profile: str | None) -> str:
    name = (profile or "full").strip().lower().replace("_", "-")
    if name in {"full", ""}:
        return "full"
    if name in {"replay-min", "exclude-high-rate"}:
        return "replay-min"
    raise ExportError("profile must be full or replay-min")


def _apply_profile(scoped: Sequence[ScopedTable], profile: str) -> list[ScopedTable]:
    if profile == "full":
        return list(scoped)
    return [item for item in scoped if item.table in REPLAY_MIN_TABLES]


def _write_export_line(
    row: Mapping[str, Any],
    *,
    schema_name: str,
    table_name: str,
    gz_out: Any,
    single_handle: Any,
    packed: list[tuple[str, dict[str, Any]]],
    reconstruct: bool,
) -> None:
    ready = json_ready(dict(row))
    qualified = f"{schema_name}.{table_name}"
    if reconstruct and table_name in {"race_state", "session_event"} and isinstance(ready, dict):
        packed.append((table_name, ready))
    line = _dump_line({"schema": schema_name, "table": table_name, "qualified": qualified, "row": ready})
    gz_out.write(line + "\n")
    if single_handle is not None:
        single_handle.write(line + "\n")


def _split_export_filename(name: str) -> tuple[str, str] | None:
    base = name
    for suffix in (".jsonl.gz", ".jsonl"):
        if base.endswith(suffix):
            base = base[: -len(suffix)]
            break
    else:
        return None
    if "." not in base:
        return None
    schema_name, table = base.split(".", 1)
    if not schema_name or not table:
        return None
    return schema_name, table


def read_export_records(path: Path | str, *, tables: Sequence[str] | None = None) -> list[dict[str, Any]]:
    """Read an export directory or one JSONL file.

    A directory uses ``processed.jsonl`` when that file is present, otherwise
    ``tables/<schema>.<table>.jsonl.gz``. ``tables`` keeps only those table
    names so a reconstruct pass does not load the high-rate files.
    """
    target = Path(path)
    if target.is_file():
        return _read_jsonl_any(target)
    processed = target / PROCESSED_FILENAME
    if processed.is_file():
        # Keep every row. reconstruct counts tables it does not map.
        return _read_jsonl_any(processed)
    directory = target / TABLES_DIRNAME
    files = sorted(directory.glob("*.jsonl.gz")) if directory.is_dir() else []
    if not files:
        raise ExportError(f"{target} has no {PROCESSED_FILENAME} or {TABLES_DIRNAME}/*.jsonl.gz")
    wanted = None if tables is None else set(tables)
    records: list[dict[str, Any]] = []
    for file in files:
        identity = _split_export_filename(file.name)
        if wanted is not None and identity is not None and identity[1] not in wanted and file.name not in wanted:
            continue
        records.extend(_read_jsonl_any(file))
    return records


def _read_jsonl_any(path: Path) -> list[dict[str, Any]]:
    opener = gzip.open if path.name.endswith(".gz") else open
    records: list[dict[str, Any]] = []
    with opener(path, "rt", encoding="utf-8") as handle:
        for line_no, line in enumerate(handle, start=1):
            if line.strip() == "":
                continue
            try:
                item = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ExportError(f"{path} line {line_no} is not JSON") from exc
            if not isinstance(item, dict):
                raise ExportError(f"{path} line {line_no} is not an object")
            records.append(item)
    return records


def export_session(
    session_uid: int,
    out: Path | str,
    *,
    tables: Sequence[str] | None = None,
    schemas: Sequence[str] = DEFAULT_SCHEMAS,
    profile: str = "full",
    single_file: bool = False,
    overwrite: bool = False,
    max_rows: int | None = None,
    batch_size: int = 1000,
    reconstruct: bool = False,
    connect: Callable[[], Any] | None = None,
    dsn: str | None = None,
) -> dict[str, Any]:
    """Write schema.json, the mismatch report, meta.json and one gzip file per table."""
    if isinstance(session_uid, bool) or not isinstance(session_uid, int):
        raise ExportError("session_uid must be an int")
    if max_rows is not None and (isinstance(max_rows, bool) or not isinstance(max_rows, int) or max_rows < 0):
        raise ExportError("max_rows must be a non-negative int")
    if isinstance(batch_size, bool) or not isinstance(batch_size, int) or batch_size < 1:
        raise ExportError("batch_size must be a positive int")
    final = Path(out)
    if any(part.lower() == "recordings" for part in final.parts):
        raise ExportError("refusing to write an export under recordings/")
    if _export_blocks(final) and not overwrite:
        raise ExportError(f"refusing to overwrite {final}; pass --overwrite")
    destination = final.with_name(f"{final.name}.partial-{os.getpid()}")
    _discard_staging(destination)
    destination.mkdir(parents=True)
    try:
        names = [SCHEMA_FILENAME, MISMATCH_FILENAME, META_FILENAME]
        if single_file:
            names.append(PROCESSED_FILENAME)
        if reconstruct:
            names.append(RECONSTRUCT_FILENAME)
        _prepare_dir(destination, names)
        summary = connection_summary(dsn)
        packed: list[tuple[str, dict[str, Any]]] = []
        reports: list[dict[str, Any]] = []
        profile_name = _normalise_profile(profile)
        with _connect(connect, dsn) as conn:
            ctx = conn.transaction() if hasattr(conn, "transaction") else None
            if ctx is not None:
                ctx.__enter__()
            try:
                with conn.cursor() as cur:
                    _execute(cur, "SET TRANSACTION READ ONLY")
                    loaded = _load_schema(cur)
                schema, omitted = limit_schemas(loaded, schemas)
                mismatch = build_mismatch(schema)
                scoped = _apply_profile(session_tables(schema), profile_name)
                chosen, absent = _choose_tables(scoped, tables)
                missing_by_table: dict[str, list[str]] = {}
                for item in mismatch["real_missing"]:
                    missing_by_table.setdefault(str(item.get("table")), []).append(str(item.get("column")))
                grouped = schema.column_map()
                cursor_index = 0
                (destination / TABLES_DIRNAME).mkdir(parents=True, exist_ok=True)
                single_handle = None
                if single_file:
                    single_handle = (destination / (PROCESSED_FILENAME + ".partial")).open("w", encoding="utf-8")
                try:
                    for item in chosen:
                        columns = grouped[(item.schema, item.table)]
                        cursor_index += 1
                        gz_path = destination / TABLES_DIRNAME / f"{item.schema}.{item.table}.jsonl.gz"
                        if gz_path.exists():
                            raise ExportError(f"refusing to overwrite {gz_path}")
                        partial_gz = gz_path.with_name(gz_path.name + ".partial")

                        with gzip.open(partial_gz, "wt", encoding="utf-8") as gz_out:
                            count, truncated = _stream_table(
                                conn,
                                schema,
                                item,
                                columns,
                                session_uid,
                                batch_size=batch_size,
                                max_rows=max_rows,
                                cursor_name=f"replay_export_{cursor_index}",
                                write_row=lambda row, _gz=gz_out, _table=item.table, _schema=item.schema: _write_export_line(
                                    row,
                                    schema_name=_schema,
                                    table_name=_table,
                                    gz_out=_gz,
                                    single_handle=single_handle,
                                    packed=packed,
                                    reconstruct=reconstruct,
                                ),
                            )
                        partial_gz.rename(gz_path)
                        reports.append(
                            _table_meta(
                                item,
                                name=item.table,
                                present=True,
                                columns=columns,
                                row_count=count,
                                truncated=truncated,
                                missing_columns=missing_by_table.get(item.table, []),
                            )
                        )
                    for name in absent:
                        reports.append(
                            _table_meta(
                                None,
                                name=name,
                                present=False,
                                columns=(),
                                row_count=0,
                                truncated=False,
                                missing_columns=[],
                            )
                        )
                finally:
                    if single_handle is not None:
                        single_handle.close()
                schema_doc = schema_document(schema, connection=summary, omitted=omitted)
            except Exception:
                pending = sys.exc_info()
                try:
                    if ctx is not None:
                        ctx.__exit__(*pending)
                finally:
                    _discard_staging(destination)
                raise
            else:
                if ctx is not None:
                    ctx.__exit__(None, None, None)
        try:
            if single_file:
                processed_path = destination / PROCESSED_FILENAME
                partial_path = destination / (PROCESSED_FILENAME + ".partial")
                if processed_path.exists():
                    partial_path.unlink(missing_ok=True)
                    raise ExportError(f"refusing to overwrite {processed_path}")
                partial_path.rename(processed_path)
            _write_json(destination / SCHEMA_FILENAME, schema_doc)
            _write_json(destination / MISMATCH_FILENAME, mismatch)
            meta = {
                "replay_format_version": REPLAY_FORMAT_VERSION,
                "kind": "processed_scenario_source",
                "fidelity": Fidelity.PROCESSED.value,
                "synthetic": False,
                "session_uid": session_uid,
                "source": "postgres",
                "schema_file": SCHEMA_FILENAME,
                "mismatch_file": MISMATCH_FILENAME,
                "connection": summary,
                "schemas": list(schemas),
                "profile": profile_name,
                "tables": reports,
                "reconstruct_frames": RECONSTRUCT_FILENAME if reconstruct else None,
                "notes": _NOTES,
            }
            if reconstruct:
                frames = build_reconstruct_frames(packed)
                text = "".join(_dump_line(frame) + "\n" for frame in frames)
                path = destination / RECONSTRUCT_FILENAME
                partial = destination / (RECONSTRUCT_FILENAME + ".partial")
                partial.write_text(text, encoding="utf-8")
                partial.rename(path)
            _write_json(destination / META_FILENAME, meta)
            _commit_staging(destination, final, overwrite)
        except Exception:
            _discard_staging(destination)
            raise
        return meta
    finally:
        # A successful commit renames this directory onto --out. Until that
        # rename, the sibling still holds whatever this run wrote, including
        # after a failed connection or a failed transaction commit.
        if destination.exists():
            _discard_staging(destination)


def read_schema(
    *,
    connect: Callable[[], Any] | None = None,
    dsn: str | None = None,
    schemas: Sequence[str] = DEFAULT_SCHEMAS,
) -> tuple[dict[str, Any], dict[str, Any]]:
    summary = connection_summary(dsn)
    with _connect(connect, dsn) as conn:
        if hasattr(conn, "transaction"):
            with conn.transaction():
                loaded = _introspect(conn)
        else:
            loaded = _introspect(conn)
    schema, omitted = limit_schemas(loaded, schemas)
    document = schema_document(schema, connection=summary, omitted=omitted)
    mismatch = build_mismatch(schema)
    return document, mismatch


def format_schema_report(document: Mapping[str, Any], mismatch: Mapping[str, Any]) -> str:
    lines = ["schema\ttable\tsession_key\tcolumns\tenums"]
    for table in document.get("tables") or []:
        if not isinstance(table, Mapping):
            continue
        columns = table.get("columns") or []
        enum_count = sum(1 for column in columns if isinstance(column, Mapping) and column.get("enum_labels"))
        via = table.get("session_via")
        key = table.get("session_key") or ("" if not isinstance(via, Mapping) else f"via {via.get('table')}")
        lines.append(
            "\t".join(
                (
                    str(table.get("schema") or ""),
                    str(table.get("name") or ""),
                    str(key or "-"),
                    str(len(columns) if isinstance(columns, list) else 0),
                    str(enum_count),
                )
            )
        )
    lines.append(f"tables={len(document.get('tables') or [])} {mismatch.get('summary') or ''}".rstrip())
    return "\n".join(lines) + "\n"


def _parse_tables(value: str | None) -> list[str] | None:
    if value is None:
        return None
    return [part.strip() for part in value.split(",") if part.strip()]


def main(argv: Sequence[str] | None = None, *, connect: Callable[[], Any] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m telemetry.replay.export_db",
        description=(
            "Read-only schema-driven export. Uses F1_PG_* or --dsn / F1_PG_DSN. "
            "Passwords are never written to the output."
        ),
    )
    parser.add_argument("command", nargs="?", choices=("schema", "list-sessions", "export"))
    parser.add_argument("--list-sessions", action="store_true", help="Print sessions and exit.")
    parser.add_argument("--session-uid", type=int, default=None)
    parser.add_argument("--out", type=Path, default=None)
    parser.add_argument(
        "--tables",
        default=None,
        help="Comma-separated table allowlist. Default: every session-keyed table in the selected schemas.",
    )
    parser.add_argument(
        "--schemas",
        default="public",
        help="Comma-separated schemas. Default: public. Other schemas such as flashback_backup stay out.",
    )
    parser.add_argument(
        "--profile",
        default="full",
        choices=("full", "replay-min"),
        help="replay-min keeps the tables the engineer reads and skips car_motion, driver_input and car_damage.",
    )
    parser.add_argument(
        "--exclude-high-rate",
        action="store_true",
        help="Same as --profile replay-min.",
    )
    parser.add_argument(
        "--single-file",
        action="store_true",
        help="Also write processed.jsonl. The default is one gzip file per table.",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="Replace an existing export directory. Without this flag a complete export is left unchanged.",
    )
    parser.add_argument("--max-rows", type=int, default=None, help="Maximum rows per table.")
    parser.add_argument("--batch-size", type=int, default=1000, help="Server-side cursor batch size.")
    parser.add_argument("--reconstruct", action="store_true")
    parser.add_argument("--dsn", default=None, help="Libpq DSN. Prefer F1_PG_DSN so the shell history stays clean.")
    args = parser.parse_args(list(argv) if argv is not None else None)
    command = args.command
    if args.list_sessions or command == "list-sessions":
        command = "list-sessions"
    elif command is None and args.session_uid is not None:
        command = "export"
    elif command is None:
        command = "schema"
    try:
        summary = connection_summary(args.dsn)
        database = summary.get("database")
        if database == "telemetry":
            print(
                "read-only export of database telemetry; this process does not write",
                file=sys.stderr,
            )
        selected = _parse_tables(args.schemas) or list(DEFAULT_SCHEMAS)
        profile = "replay-min" if args.exclude_high_rate else args.profile
        if command == "list-sessions":
            sys.stdout.write(
                format_session_report(list_sessions(connect=connect, dsn=args.dsn, schemas=selected))
            )
            return 0
        if command == "schema":
            document, mismatch = read_schema(connect=connect, dsn=args.dsn, schemas=selected)
            sys.stdout.write(format_schema_report(document, mismatch))
            if args.out is not None:
                _prepare_dir(args.out, [SCHEMA_FILENAME, MISMATCH_FILENAME])
                _write_json(args.out / SCHEMA_FILENAME, document)
                _write_json(args.out / MISMATCH_FILENAME, mismatch)
                print(f"wrote {args.out}")
            return 0
        if args.session_uid is None or args.out is None:
            print("export failed: --session-uid and --out are required", file=sys.stderr)
            return 1
        meta = export_session(
            args.session_uid,
            args.out,
            tables=_parse_tables(args.tables),
            schemas=selected,
            profile=profile,
            single_file=bool(args.single_file),
            overwrite=bool(args.overwrite),
            max_rows=args.max_rows,
            batch_size=args.batch_size,
            reconstruct=bool(args.reconstruct),
            connect=connect,
            dsn=args.dsn,
        )
        print(f"wrote {args.out} fidelity={meta['fidelity']} tables={len(meta['tables'])}")
        return 0
    except ExportError as exc:
        print(f"export failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
