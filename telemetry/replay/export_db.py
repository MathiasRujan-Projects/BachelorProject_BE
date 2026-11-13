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
import json
import math
import os
import re
import sys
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


def schema_document(schema: DatabaseSchema, *, connection: Mapping[str, Any]) -> dict[str, Any]:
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
        "tables": tables,
        "enums": enums,
    }


def require_columns(schema_doc: Mapping[str, Any], table: str, columns: Sequence[str]) -> None:
    """Fail if ``schema.json`` does not list every named column of ``table``."""
    tables = schema_doc.get("tables")
    if not isinstance(tables, list):
        raise ExportError("schema.json has no tables list")
    match = [item for item in tables if isinstance(item, Mapping) and item.get("name") == table]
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


def _sql_columns_from_text(sql: str, found: dict[str, set[str]]) -> None:
    for match in re.finditer(
        r"INSERT\s+INTO\s+([A-Za-z_][A-Za-z0-9_]*)\s*\(([^)]*)\)",
        sql,
        flags=re.I | re.S,
    ):
        table = match.group(1)
        for column in re.findall(r"[A-Za-z_][A-Za-z0-9_]*", match.group(2)):
            if column.lower() not in _SQL_KEYWORDS:
                found.setdefault(table, set()).add(column)
    for match in re.finditer(
        r"SELECT\s+(.*?)\s+FROM\s+([A-Za-z_][A-Za-z0-9_]*)\b([^;]*)",
        sql,
        flags=re.I | re.S,
    ):
        select_list, table, tail = match.group(1), match.group(2), match.group(3)
        if re.search(r"\bselect\b", select_list, flags=re.I):
            continue
        if re.search(r"\bjoin\b", tail, flags=re.I):
            body = select_list
        else:
            body = select_list + " " + tail
        if "*" in select_list:
            continue
        for column in re.findall(r"[A-Za-z_][A-Za-z0-9_]*", body):
            if column.lower() not in _SQL_KEYWORDS:
                found.setdefault(table, set()).add(column)
    known = set(found)
    for match in re.finditer(
        r"\b([A-Za-z_][A-Za-z0-9_]*)\.([A-Za-z_][A-Za-z0-9_]*)\b",
        sql,
    ):
        table, column = match.group(1), match.group(2)
        if table in known and column.lower() not in _SQL_KEYWORDS and table.lower() != "excluded":
            found[table].add(column)


def columns_from_source(source: str) -> dict[str, set[str]]:
    """Columns named by INSERT/SELECT text and by writer column tuples."""
    found: dict[str, set[str]] = {}
    try:
        tree = ast.parse(source)
    except SyntaxError:
        _sql_columns_from_text(source, found)
        return found
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if re.search(r"\b(insert\s+into|select)\b", node.value, flags=re.I):
                _sql_columns_from_text(node.value, found)
    env: dict[str, tuple[str, ...]] = {}

    def visit(node: ast.AST) -> None:
        if isinstance(node, ast.Assign):
            resolved = _resolve_tuple(node.value, env)
            if resolved is not None:
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        env[target.id] = resolved
        if isinstance(node, ast.Call):
            func = node.func
            name = func.id if isinstance(func, ast.Name) else None
            if name == "_insert_sql" and len(node.args) >= 2:
                table_node, cols_node = node.args[0], node.args[1]
                columns = _resolve_tuple(cols_node, env)
                if isinstance(table_node, ast.Constant) and isinstance(table_node.value, str) and columns:
                    found.setdefault(table_node.value, set()).update(columns)
            if name == "OpponentTable" and len(node.args) >= 3:
                table_node = node.args[0]
                keys = _resolve_tuple(node.args[1], env)
                cols = _resolve_tuple(node.args[2], env)
                if isinstance(table_node, ast.Constant) and isinstance(table_node.value, str):
                    bucket = found.setdefault(table_node.value, set())
                    if keys:
                        bucket.update(keys)
                    if cols:
                        bucket.update(cols)
                    bucket.add("updated_at")
        for child in ast.iter_child_nodes(node):
            visit(child)

    visit(tree)
    return found


def scan_writer_columns(root: Path | None = None) -> dict[str, dict[str, set[str]]]:
    """Map table -> column -> source files for the pg sink and DbLapSource SQL."""
    package = Path(__file__).resolve().parents[1]
    base = package if root is None else root
    found: dict[str, dict[str, set[str]]] = {}
    for name in _WRITER_FILES:
        path = base / name
        if not path.is_file():
            continue
        for table, columns in columns_from_source(path.read_text(encoding="utf-8")).items():
            bucket = found.setdefault(table, {})
            for column in columns:
                bucket.setdefault(column, set()).add(name)
    return found


def build_mismatch(
    schema: DatabaseSchema,
    code: Mapping[str, Mapping[str, set[str]]],
) -> dict[str, Any]:
    live: dict[str, set[str]] = {}
    for column in schema.columns:
        live.setdefault(column.table, set()).add(column.name)
    missing_tables = []
    missing_columns = []
    for table in sorted(code):
        expected = code[table]
        if table not in live:
            missing_tables.append(
                {
                    "table": table,
                    "columns": sorted(expected),
                    "sources": sorted({name for names in expected.values() for name in names}),
                }
            )
            continue
        for column in sorted(expected):
            if column not in live[table]:
                missing_columns.append(
                    {
                        "table": table,
                        "column": column,
                        "sources": sorted(expected[column]),
                    }
                )
    scoped = {item.table for item in session_tables(schema)}
    unreferenced = []
    for table in sorted(scoped):
        named = set(code.get(table, {}))
        for column in sorted(live.get(table, ())):
            if column not in named:
                unreferenced.append({"table": table, "column": column})
    return {
        "sources": [f"telemetry/{name}" for name in _WRITER_FILES],
        "missing_tables": missing_tables,
        "code_expects_missing_in_db": missing_columns,
        "db_columns_not_named_by_code": unreferenced,
    }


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


def _list_sql(schema: DatabaseSchema) -> str:
    scoped = session_tables(schema)
    session = next((item for item in scoped if item.table == "session" and item.direct), None)
    if session is None:
        raise ExportError("no session table with a session key is in this database")
    columns = {column.name for column in schema.column_map()[(session.schema, session.table)]}
    track = next((item for item in schema.column_map() if item[1] == "track"), None)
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
    lap = next((item for item in scoped if item.table == "lap" and item.direct), None)
    race = next((item for item in scoped if item.table == "race_state" and item.direct), None)
    if lap is not None and lap.session_key:
        laps = (
            f"(SELECT COUNT(*) FROM {_safe_ident(lap.schema)}.{_safe_ident(lap.table)} l"
            f" WHERE l.{_safe_ident(lap.session_key)} = s.{key})"
        )
    else:
        laps = "NULL"
    if race is not None and race.session_key:
        frames = (
            f"(SELECT COUNT(*) FROM {_safe_ident(race.schema)}.{_safe_ident(race.table)} r"
            f" WHERE r.{_safe_ident(race.session_key)} = s.{key})"
        )
    else:
        frames = "NULL"
    return (
        f"SELECT s.{key} AS session_uid, {track_sql} AS track, {session_type} AS session_type, "
        f"{laps} AS lap_count, {frames} AS frame_rows "
        f"FROM {_safe_ident(session.schema)}.{_safe_ident(session.table)} AS s{join} "
        f"ORDER BY s.{key}"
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
        listed.append(
            {
                "session_uid": uid,
                "track": None if track is None or str(track) == "" else str(track),
                "session_type": json_ready(row.get("session_type")),
                "laps": _optional_int(row.get("lap_count")),
                "frames": _optional_int(row.get("frame_rows")),
            }
        )
    return listed


def format_session_report(rows: Sequence[Mapping[str, Any]]) -> str:
    lines = ["session_uid\ttrack\tsession_type\tlaps\tframes"]
    tracks: set[str] = set()
    laps_known = True
    frames_known = True
    lap_total = 0
    frame_total = 0
    for row in rows:
        track = row.get("track")
        if track is not None and str(track) != "":
            tracks.add(str(track))
        laps = row.get("laps")
        frames = row.get("frames")
        if laps is None:
            laps_known = False
        else:
            lap_total += int(laps)
        if frames is None:
            frames_known = False
        else:
            frame_total += int(frames)
        lines.append(
            "\t".join(
                (
                    str(row.get("session_uid")),
                    "-" if track is None or str(track) == "" else str(track),
                    "-" if row.get("session_type") is None else str(row.get("session_type")),
                    "-" if laps is None else str(laps),
                    "-" if frames is None else str(frames),
                )
            )
        )
    lap_text = str(lap_total) if laps_known else "unknown"
    frame_text = str(frame_total) if frames_known else "unknown"
    lines.append(
        f"sessions={len(list(rows))} circuits={len(tracks)} laps={lap_text} frames={frame_text}"
    )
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
) -> list[dict[str, Any]]:
    with _connect(connect, dsn) as conn:
        def work(schema: DatabaseSchema) -> list[dict[str, Any]]:
            with conn.cursor() as cur:
                return _list_rows(cur, schema)

        if hasattr(conn, "transaction"):
            with conn.transaction():
                with conn.cursor() as cur:
                    _execute(cur, "SET TRANSACTION READ ONLY")
                    schema = _load_schema(cur)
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
    return {
        "name": name,
        "schema": None if item is None else item.schema,
        "present": present,
        "session_key": None if item is None else item.session_key,
        "session_via": None if item is None or item.via is None else item.via,
        "row_count": row_count,
        "truncated": truncated,
        "columns_present": [column.name for column in columns],
        "columns_missing": list(missing_columns),
    }


def export_session(
    session_uid: int,
    out: Path | str,
    *,
    tables: Sequence[str] | None = None,
    max_rows: int | None = None,
    batch_size: int = 1000,
    reconstruct: bool = False,
    connect: Callable[[], Any] | None = None,
    dsn: str | None = None,
) -> dict[str, Any]:
    """Write schema.json, the mismatch report, meta.json and processed JSONL."""
    if isinstance(session_uid, bool) or not isinstance(session_uid, int):
        raise ExportError("session_uid must be an int")
    if max_rows is not None and (isinstance(max_rows, bool) or not isinstance(max_rows, int) or max_rows < 0):
        raise ExportError("max_rows must be a non-negative int")
    if isinstance(batch_size, bool) or not isinstance(batch_size, int) or batch_size < 1:
        raise ExportError("batch_size must be a positive int")
    destination = Path(out)
    names = [SCHEMA_FILENAME, MISMATCH_FILENAME, META_FILENAME, PROCESSED_FILENAME]
    if reconstruct:
        names.append(RECONSTRUCT_FILENAME)
    _prepare_dir(destination, names)
    summary = connection_summary(dsn)
    code = scan_writer_columns()
    packed: list[tuple[str, dict[str, Any]]] = []
    reports: list[dict[str, Any]] = []
    with _connect(connect, dsn) as conn:
        ctx = conn.transaction() if hasattr(conn, "transaction") else None
        if ctx is not None:
            ctx.__enter__()
        try:
            with conn.cursor() as cur:
                _execute(cur, "SET TRANSACTION READ ONLY")
                schema = _load_schema(cur)
            mismatch = build_mismatch(schema, code)
            scoped = session_tables(schema)
            chosen, absent = _choose_tables(scoped, tables)
            missing_by_table: dict[str, list[str]] = {}
            for item in mismatch["code_expects_missing_in_db"]:
                missing_by_table.setdefault(item["table"], []).append(item["column"])
            grouped = schema.column_map()
            cursor_index = 0
            partial_path = destination / (PROCESSED_FILENAME + ".partial")
            with partial_path.open("w", encoding="utf-8") as handle:
                for item in chosen:
                    columns = grouped[(item.schema, item.table)]
                    cursor_index += 1

                    def write_row(row: dict[str, Any], table_name: str = item.table, schema_name: str = item.schema) -> None:
                        ready = json_ready(row)
                        if reconstruct and isinstance(ready, dict):
                            packed.append((table_name, ready))
                        line = _dump_line({"schema": schema_name, "table": table_name, "row": ready})
                        handle.write(line + "\n")

                    count, truncated = _stream_table(
                        conn,
                        schema,
                        item,
                        columns,
                        session_uid,
                        batch_size=batch_size,
                        max_rows=max_rows,
                        cursor_name=f"replay_export_{cursor_index}",
                        write_row=write_row,
                    )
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
            schema_doc = schema_document(schema, connection=summary)
        except Exception:
            if ctx is not None:
                ctx.__exit__(*sys.exc_info())
            (destination / (PROCESSED_FILENAME + ".partial")).unlink(missing_ok=True)
            raise
        else:
            if ctx is not None:
                ctx.__exit__(None, None, None)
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
    return meta


def read_schema(
    *,
    connect: Callable[[], Any] | None = None,
    dsn: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    summary = connection_summary(dsn)
    with _connect(connect, dsn) as conn:
        if hasattr(conn, "transaction"):
            with conn.transaction():
                schema = _introspect(conn)
        else:
            schema = _introspect(conn)
    document = schema_document(schema, connection=summary)
    mismatch = build_mismatch(schema, scan_writer_columns())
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
    missing = mismatch.get("code_expects_missing_in_db") or []
    extra = mismatch.get("db_columns_not_named_by_code") or []
    lines.append(
        f"tables={len(document.get('tables') or [])} "
        f"code_missing_columns={len(missing) if isinstance(missing, list) else 0} "
        f"db_columns_not_named={len(extra) if isinstance(extra, list) else 0}"
    )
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
        help="Comma-separated table allowlist. Default: every table keyed by session.",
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
        if command == "list-sessions":
            sys.stdout.write(format_session_report(list_sessions(connect=connect, dsn=args.dsn)))
            return 0
        if command == "schema":
            document, mismatch = read_schema(connect=connect, dsn=args.dsn)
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
