"""Schema-driven export, redaction, read-only SQL, sanitizer and mismatch report."""
from __future__ import annotations

import importlib.util
import io
import json
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from decimal import Decimal
from pathlib import Path
from unittest import mock

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


docker_commands = _load("replay_db_docker_commands", BACKEND / "scripts" / "replay_db" / "docker_commands.py")
sanitize_schema = _load("replay_db_sanitize_schema", BACKEND / "scripts" / "replay_db" / "sanitize_schema.py")
ISOLATED_DATABASE = docker_commands.ISOLATED_DATABASE
create_isolated_commands = docker_commands.create_isolated_commands
schema_dump_commands = docker_commands.schema_dump_commands
throwaway_container_command = docker_commands.throwaway_container_command
SanitizerError = sanitize_schema.SanitizerError
sanitize_file = sanitize_schema.sanitize_file
sanitize_sql = sanitize_schema.sanitize_sql

from telemetry.replay.contract import ReplaySafetyError, require_isolated_db  # noqa: E402
from telemetry.replay.export_db import (  # noqa: E402
    ExportError,
    _execute,
    connection_summary,
    analyse_sql,
    export_session,
    format_session_report,
    list_sessions,
    main,
    read_export_records,
    redact_dsn,
    require_columns,
)

SECRET = "super-secret-value"


def _column(table: str, name: str, position: int, data_type: str = "bigint", udt: str = "int8") -> dict:
    return {
        "table_schema": "public",
        "table_name": table,
        "column_name": name,
        "data_type": data_type,
        "udt_schema": "public" if udt == "weather_kind" else "pg_catalog",
        "udt_name": udt,
        "is_nullable": "YES",
        "ordinal_position": position,
    }


COLUMNS = [
    _column("session", "session_uid", 1),
    _column("session", "track_id", 2, "integer", "int4"),
    _column("session", "session_type", 3, "integer", "int4"),
    _column("session", "weather", 4, "USER-DEFINED", "weather_kind"),
    _column("session", "id", 5),
    _column("track", "track_id", 1, "integer", "int4"),
    _column("track", "name", 2, "text", "text"),
    _column("lap", "lap_id", 1),
    _column("lap", "session_uid", 2),
    _column("lap", "lap_number", 3, "integer", "int4"),
    _column("lap", "lap_time_ms", 4, "integer", "int4"),
    _column("lap_feature", "lap_id", 1),
    _column("lap_feature", "feature_version", 2, "integer", "int4"),
    _column("race_state", "session_uid", 1),
    _column("race_state", "session_time", 2, "double precision", "float8"),
    _column("race_state", "frame_id", 3, "integer", "int4"),
    _column("race_state", "not_in_code", 4, "text", "text"),
    _column("car_motion", "session_uid", 1),
    _column("car_motion", "id", 2),
]
COLUMNS.append(
    {
        "table_schema": "flashback_backup",
        "table_name": "race_state",
        "column_name": "session_uid",
        "data_type": "bigint",
        "udt_schema": "pg_catalog",
        "udt_name": "int8",
        "is_nullable": "YES",
        "ordinal_position": 1,
    }
)
ENUMS = [
    {"schema_name": "public", "type_name": "weather_kind", "label": "dry", "sort_order": 1},
    {"schema_name": "public", "type_name": "weather_kind", "label": "wet", "sort_order": 2},
]
FKS = [
    {
        "table_schema": "public",
        "table_name": "lap_feature",
        "column_name": "lap_id",
        "foreign_schema": "public",
        "foreign_table": "lap",
        "foreign_column": "lap_id",
    }
]
RACE_ROWS = [
    {"session_uid": 7, "session_time": Decimal("1.5"), "frame_id": 10, "not_in_code": "a"},
    {"session_uid": 7, "session_time": Decimal("1.5"), "frame_id": 10, "not_in_code": "b"},
    {"session_uid": 7, "session_time": Decimal("2.0"), "frame_id": 11, "not_in_code": "c"},
]


class FakeCursor:
    def __init__(self, conn: "FakeConn", name: str | None = None) -> None:
        self.conn = conn
        self.name = name
        self.itersize = 0
        self.description = None
        self._rows: list = []
        self._pos = 0

    def __enter__(self) -> "FakeCursor":
        return self

    def __exit__(self, *args: object) -> bool:
        return False

    def execute(self, sql: str, params=None) -> None:
        self.conn.statements.append(" ".join(sql.split()))
        self.conn.names.append(self.name)
        self.conn.itersizes.append(self.itersize)
        self._rows, self.description = self.conn.dispatch(sql, params)
        self._pos = 0

    def fetchall(self) -> list:
        return list(self._rows)

    def fetchmany(self, size: int) -> list:
        chunk = self._rows[self._pos : self._pos + size]
        self._pos += len(chunk)
        return chunk


class FakeConn:
    def __init__(self, dispatch) -> None:
        self.dispatch = dispatch
        self.statements: list[str] = []
        self.names: list[str | None] = []
        self.itersizes: list[int] = []

    def __enter__(self) -> "FakeConn":
        return self

    def __exit__(self, *args: object) -> bool:
        return False

    def transaction(self) -> "FakeConn":
        return self

    def cursor(self, name: str | None = None) -> FakeCursor:
        return FakeCursor(self, name)


def _dispatch(sql: str, _params):
    text = " ".join(sql.split())
    if text == "SET TRANSACTION READ ONLY":
        return [], None
    if "information_schema.columns" in text:
        return COLUMNS, None
    if "pg_catalog.pg_enum" in text:
        return ENUMS, None
    if "pg_catalog.pg_constraint" in text:
        return FKS, None
    if "COUNT(*)" in text:
        return [
            {
                "session_uid": 7,
                "track": "Austria",
                "session_type": 15,
                "lap_count": 2,
                "race_state_rows": 50220,
                "session_event_rows": 3,
                "car_motion_rows": 50218,
                "opponent_lap_rows": 20,
            },
            {
                "session_uid": 8,
                "track": "Austria",
                "session_type": 15,
                "lap_count": 1,
                "race_state_rows": 10,
                "session_event_rows": 0,
                "car_motion_rows": 10,
                "opponent_lap_rows": 0,
            },
        ], None
    if "lap_feature" in text:
        return [{"lap_id": 1, "feature_version": 3}], None
    if "race_state" in text:
        return list(RACE_ROWS), None
    if '"lap"' in text:
        return [{"lap_id": 1, "session_uid": 7, "lap_number": 1, "lap_time_ms": 90000}], None
    if '"session"' in text:
        return [{"session_uid": 7, "track_id": 4, "session_type": 15, "weather": "dry"}], None
    if "car_motion" in text:
        return [{"session_uid": 7, "id": 1}], None
    raise AssertionError(text)


class RedactionTests(unittest.TestCase):
    def test_uri_and_keyword_passwords_are_redacted(self) -> None:
        uri = redact_dsn(f"postgresql://owner:{SECRET}@127.0.0.1:5433/telemetry")
        keyword = redact_dsn(f"host=127.0.0.1 password={SECRET} dbname=telemetry")
        quoted = redact_dsn(f"password='{SECRET}' dbname=telemetry")
        self.assertNotIn(SECRET, uri)
        self.assertNotIn(SECRET, keyword)
        self.assertNotIn(SECRET, quoted)
        self.assertIn("***", uri)
        self.assertIn("owner:", uri)
        summary = connection_summary(f"postgresql://owner:{SECRET}@127.0.0.1/telemetry")
        self.assertNotIn(SECRET, json.dumps(summary))
        with mock.patch.dict("os.environ", {"F1_PG_PASSWORD": SECRET, "F1_PG_DSN": ""}, clear=False):
            env_summary = connection_summary(None)
        self.assertNotIn(SECRET, json.dumps(env_summary))
        self.assertEqual(env_summary["password"], "***")

    def test_insert_is_refused_before_execute(self) -> None:
        called = []

        class Cursor:
            def execute(self, sql, params=None) -> None:
                called.append(sql)

        with self.assertRaises(ExportError):
            _execute(Cursor(), "INSERT INTO session (session_uid) VALUES (1)")
        self.assertEqual(called, [])


class ExportTests(unittest.TestCase):
    def test_export_is_read_only_and_schema_driven(self) -> None:
        conn = FakeConn(_dispatch)
        out = Path(self.id().replace(".", "_"))
        root = BACKEND / "replay_exports" / "test_export"
        # Keep the test directory out of the repo tree the suite might commit.
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            destination = Path(tmp) / "session"
            meta = export_session(
                7,
                destination,
                batch_size=2,
                reconstruct=True,
                connect=lambda: conn,
                dsn=f"postgresql://owner:{SECRET}@127.0.0.1:5433/telemetry",
            )
            self.assertEqual(meta["fidelity"], "processed")
            self.assertFalse(meta["synthetic"])
            text = _export_text(destination)
            self.assertNotIn(SECRET, text)
            self.assertFalse((destination / "tables" / "flashback_backup.race_state.jsonl.gz").exists())
            self.assertIn("***", (destination / "meta.json").read_text(encoding="utf-8"))
            schema = json.loads((destination / "schema.json").read_text(encoding="utf-8"))
            self.assertIn("flashback_backup", schema["schemas_omitted"])
            self.assertNotIn("flashback_backup", schema["schemas_included"])
            weather = next(
                column
                for table in schema["tables"]
                if table["name"] == "session"
                for column in table["columns"]
                if column["name"] == "weather"
            )
            self.assertEqual(weather["enum_labels"], ["dry", "wet"])
            require_columns(schema, "race_state", ["session_uid", "session_time", "frame_id"])
            with self.assertRaises(ExportError):
                require_columns(schema, "race_state", ["no_such_column"])
            mismatch = json.loads((destination / "schema_mismatch.json").read_text(encoding="utf-8"))
            missing = {(item["table"], item["column"]) for item in mismatch["real_missing"]}
            self.assertIn(("race_state", "pit_lane_timer_active"), missing)
            extra = {
                (item["table"], item["column"], item["classification"]) for item in mismatch["db_only"]
            }
            self.assertIn(("race_state", "not_in_code", "genuinely_unused_column"), extra)
            self.assertIn(("session", "id", "bookkeeping"), extra)
            self.assertIn("real_missing=", mismatch["summary"])
            lines = read_export_records(destination)
            tables = {line["qualified"] for line in lines}
            self.assertIn("public.lap_feature", tables)
            self.assertIn("public.race_state", tables)
            self.assertTrue(all(line["schema"] == "public" for line in lines))
            frames = [
                json.loads(line)
                for line in (destination / "reconstruct_frames.jsonl").read_text(encoding="utf-8").splitlines()
            ]
            self.assertEqual(frames[0]["session_time"], 1.5)
            self.assertEqual(frames[0]["frame_id"], 10)
            self.assertEqual(len(frames[0]["rows"]["race_state"]), 2)
        self.assertEqual(conn.statements[0], "SET TRANSACTION READ ONLY")
        for statement in conn.statements:
            lowered = statement.lower()
            self.assertTrue(
                lowered == "set transaction read only" or lowered.startswith("select "),
                statement,
            )
        self.assertIn("replay_export_1", conn.names)
        self.assertIn(2, conn.itersizes)
        joined = [statement for statement in conn.statements if "lap_feature" in statement]
        self.assertTrue(any("join" in statement.lower() for statement in joined))
        del out

    def test_max_rows_truncates_a_streamed_table(self) -> None:
        conn = FakeConn(_dispatch)
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            meta = export_session(7, Path(tmp), max_rows=1, batch_size=2, connect=lambda: conn)
        race = next(table for table in meta["tables"] if table["name"] == "race_state")
        self.assertEqual(race["row_count"], 1)
        self.assertTrue(race["truncated"])
        self.assertIn("not_in_code", race["columns_present"])
        self.assertIn("pit_lane_timer_active", race["columns_missing"])

    def test_list_sessions_and_schema_command(self) -> None:
        conn = FakeConn(_dispatch)
        rows = list_sessions(connect=lambda: conn)
        report = format_session_report(rows)
        self.assertIn("7\tAustria\t15\t2\t50220\t3\t50218\t20", report)
        self.assertIn("sessions=2 circuits=1 laps=3", report)
        self.assertNotIn("frames=", report)
        self.assertIn("race_state_rows=", report)
        self.assertEqual(conn.statements[0], "SET TRANSACTION READ ONLY")
        stdout = io.StringIO()
        stderr = io.StringIO()
        with tempfile_dir() as tmp:
            with redirect_stdout(stdout), redirect_stderr(stderr):
                code = main(
                    ["schema", "--out", tmp, "--dsn", f"postgresql://owner:{SECRET}@127.0.0.1/telemetry"],
                    connect=lambda: FakeConn(_dispatch),
                )
            self.assertEqual(code, 0)
            self.assertNotIn(SECRET, stdout.getvalue())
            self.assertNotIn(SECRET, Path(tmp, "schema.json").read_text(encoding="utf-8"))
            self.assertIn("read-only export of database telemetry", stderr.getvalue())
            self.assertIn("public", stdout.getvalue())

    def test_a_failed_export_can_be_retried_and_a_finished_one_is_kept(self) -> None:
        import tempfile

        calls = {"n": 0}

        def flaky_dispatch(sql, params):
            text = " ".join(sql.split())
            if text.startswith("SELECT * FROM") and '"public"."session"' not in text:
                calls["n"] += 1
                if calls["n"] == 1:
                    raise RuntimeError("disk full")
            return _dispatch(sql, params)

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "session"
            parent = out.parent
            with self.assertRaises(RuntimeError):
                export_session(7, out, connect=lambda: FakeConn(flaky_dispatch))
            self.assertFalse(out.exists())
            leftovers = list(parent.glob("session.partial-*"))
            self.assertEqual(leftovers, [])
            export_session(7, out, connect=lambda: FakeConn(_dispatch))
            self.assertTrue((out / "meta.json").is_file())
            with self.assertRaises(ExportError):
                export_session(7, out, connect=lambda: FakeConn(_dispatch))
            self.assertTrue((out / "meta.json").is_file())
            again = export_session(7, out, overwrite=True, connect=lambda: FakeConn(_dispatch))
            self.assertEqual(again["fidelity"], "processed")
            self.assertFalse(list(parent.glob("session.partial-*")))
            self.assertFalse(list(parent.glob("session.replacing-*")))
            stderr = io.StringIO()
            with redirect_stdout(io.StringIO()), redirect_stderr(stderr):
                refused = main(
                    ["export", "--session-uid", "7", "--out", str(out)],
                    connect=lambda: FakeConn(_dispatch),
                )
            self.assertEqual(refused, 1)
            self.assertIn("--overwrite", stderr.getvalue())
            self.assertTrue((out / "meta.json").is_file())
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                replaced = main(
                    ["export", "--session-uid", "7", "--out", str(out), "--overwrite"],
                    connect=lambda: FakeConn(_dispatch),
                )
            self.assertEqual(replaced, 0)
            self.assertFalse(list(parent.glob("session.partial-*")))
            self.assertFalse(list(parent.glob("session.replacing-*")))

    def test_connect_and_commit_failures_delete_the_staging_directory(self) -> None:
        import tempfile

        class CommitFails(FakeConn):
            def __exit__(self, exc_type, exc, tb) -> bool:
                if exc_type is None:
                    raise RuntimeError("commit failed")
                return False

        def down():
            raise RuntimeError("cannot connect")

        with tempfile.TemporaryDirectory() as tmp:
            parent = Path(tmp)
            out = parent / "session"
            with self.assertRaises(RuntimeError):
                export_session(7, out, connect=down)
            self.assertFalse(out.exists())
            self.assertEqual(list(parent.glob("session.partial-*")), [])
            with self.assertRaises(RuntimeError):
                export_session(7, out, connect=lambda: CommitFails(_dispatch))
            self.assertFalse(out.exists())
            self.assertEqual(list(parent.glob("session.partial-*")), [])
            self.assertEqual(list(parent.glob("session.replacing-*")), [])

    def test_replay_min_skips_high_rate_tables_and_keeps_public(self) -> None:
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            meta = export_session(
                7,
                Path(tmp),
                profile="replay-min",
                connect=lambda: FakeConn(_dispatch),
            )
        names = {table["qualified"] for table in meta["tables"] if table["present"]}
        self.assertIn("public.race_state", names)
        self.assertIn("public.lap", names)
        self.assertNotIn("public.car_motion", names)
        self.assertNotIn("flashback_backup.race_state", names)
        self.assertEqual(meta["profile"], "replay-min")

    def test_allowlist_marks_a_missing_table(self) -> None:
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            meta = export_session(
                7,
                Path(tmp),
                tables=["race_state", "not_a_table"],
                connect=lambda: FakeConn(_dispatch),
            )
        names = {table["name"]: table["present"] for table in meta["tables"]}
        self.assertTrue(names["race_state"])
        self.assertFalse(names["not_a_table"])

    def test_sql_snippets_from_the_writers_are_not_false_missing_columns(self) -> None:
        # Copied from telemetry/lap_builder.py WINDOWS_SQL and the feature
        # builder's lateral driver_input aggregate. Aliases and AS names must
        # not be reported as columns the database lacks.
        lap_window = """
        WITH lap_win AS (
          SELECT
            vehicle_idx,
            lap_number,
            MIN(session_time) AS t_start,
            MAX(session_time) AS t_end,
            BOOL_OR(pit_status <> 0) AS in_pit
          FROM race_state
          WHERE session_uid = %s AND lap_number >= 1
          GROUP BY vehicle_idx, lap_number
        )
        SELECT lw.t_start, lw.vehicle_idx
        FROM lap_win lw
        """
        feature = """
        SELECT
          AVG(x.speed)::double precision AS avg_speed_kmh
        FROM lap l
        LEFT JOIN LATERAL (
          SELECT d.speed
          FROM driver_input d
          WHERE d.session_uid = l.session_uid
        ) di ON TRUE
        """
        catalog = "SELECT column_name FROM information_schema.columns WHERE table_name = %s"
        db = {
            "race_state": {"session_uid", "session_time", "lap_number", "vehicle_idx", "pit_status"},
            "lap": {"session_uid", "vehicle_idx"},
            "lap_feature": {"avg_speed_kmh"},
            "driver_input": {"session_uid", "speed"},
        }
        window_findings, _tables, _named = analyse_sql(lap_window, db, filename="lap_builder.py", line=70)
        feature_findings, _tables, _named = analyse_sql(feature, db, filename="feature_builder.py", line=401)
        catalog_findings, _tables, _named = analyse_sql(catalog, db, filename="pg_sink.py", line=626)
        classified = {(item["classification"], item["column"]) for item in window_findings + feature_findings}
        self.assertIn(("derived_alias", "t_start"), classified)
        self.assertIn(("derived_alias", "in_pit"), classified)
        self.assertIn(("keyword", "bool_or"), classified)
        self.assertIn(("wrong_attribution_resolved", "avg_speed_kmh"), classified)
        self.assertFalse(any(item["classification"] == "real_missing" for item in catalog_findings))
        self.assertFalse(any(item.get("table") == "information_schema" for item in catalog_findings))


class SanitizerTests(unittest.TestCase):
    def test_owner_grant_and_role_statements_are_removed(self) -> None:
        raw = """
        CREATE EXTENSION IF NOT EXISTS timescaledb;
        CREATE TABLE session (session_uid bigint);
        ALTER TABLE session OWNER TO postgres;
        GRANT ALL ON TABLE session TO app;
        CREATE ROLE app LOGIN PASSWORD 'super-secret-value';
        CREATE INDEX session_uid_idx ON session (session_uid);
        """
        cleaned = sanitize_sql(raw)
        self.assertIn("CREATE EXTENSION", cleaned)
        self.assertIn("CREATE TABLE", cleaned)
        self.assertIn("CREATE INDEX", cleaned)
        self.assertNotIn("OWNER TO", cleaned)
        self.assertNotIn("GRANT ALL", cleaned)
        self.assertNotIn("CREATE ROLE", cleaned)
        self.assertNotIn(SECRET, cleaned)

    def test_a_remaining_password_is_not_written(self) -> None:
        raw = "CREATE TABLE session (session_uid bigint);\n-- password=super-secret-value\n"
        with self.assertRaises(SanitizerError):
            sanitize_sql(raw)
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "in.sql"
            dest = Path(tmp) / "out.sql"
            source.write_text(raw, encoding="utf-8")
            with self.assertRaises(SanitizerError):
                sanitize_file(source, dest)
            self.assertFalse(dest.exists())


class DockerCommandTests(unittest.TestCase):
    def test_dump_and_isolated_database_commands(self) -> None:
        dump, copy = schema_dump_commands("f1-db", "postgres")
        self.assertEqual(
            dump,
            "docker exec f1-db pg_dump -U postgres -d telemetry --schema-only --no-owner --no-privileges -f /tmp/telemetry_schema.sql",
        )
        self.assertEqual(copy, "docker cp f1-db:/tmp/telemetry_schema.sql telemetry_schema.sql")
        with self.assertRaises(Exception):
            create_isolated_commands("f1-db", "postgres", database="telemetry")
        create, upload, restore = create_isolated_commands("f1-db", "postgres")
        self.assertIn(f"CREATE DATABASE {ISOLATED_DATABASE}", create)
        self.assertNotIn("-d telemetry", create)
        self.assertIn(f"-d {ISOLATED_DATABASE}", restore)
        self.assertNotIn("-d telemetry ", restore + " ")
        command = throwaway_container_command("timescale/timescaledb:latest-pg16")
        self.assertIn("-p 127.0.0.1:5434:5432", command)
        self.assertNotIn("0.0.0.0", command)
        self.assertIn(f"POSTGRES_DB={ISOLATED_DATABASE}", command)
        self.assertNotIn("POSTGRES_PASSWORD=", command)

    def test_isolated_database_name_is_accepted_by_the_contract(self) -> None:
        with mock.patch.dict("os.environ", {"F1_PG_ENABLED": "1", "F1_PG_DATABASE": ISOLATED_DATABASE}):
            require_isolated_db()
        with mock.patch.dict("os.environ", {"F1_PG_ENABLED": "1", "F1_PG_DATABASE": "telemetry"}):
            with self.assertRaises(ReplaySafetyError):
                require_isolated_db()


def _export_text(root):
    import gzip

    chunks = []
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        if path.name.endswith(".gz"):
            chunks.append(gzip.open(path, "rt", encoding="utf-8").read())
        else:
            chunks.append(path.read_text(encoding="utf-8"))
    return "\n".join(chunks)


def tempfile_dir():
    import tempfile

    return tempfile.TemporaryDirectory()


if __name__ == "__main__":
    unittest.main()
