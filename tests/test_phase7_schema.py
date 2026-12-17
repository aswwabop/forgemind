import re
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from forgemind.bootstrap import build_controller
from forgemind.core.models import ExecutionPolicy, TaskEvent, TaskStatus
from forgemind.readmodel import ReadService
from forgemind.scheduler import Scheduler
from forgemind.storage import SqliteTaskRepository
from forgemind.memory import SCHEMA as MEMORY_SCHEMA
from forgemind.storage.sqlite import SCHEMA, V2_SCHEMA


BASE_TABLES = (
    "graphs", "tasks", "graph_nodes", "task_events",
    "agent_runs", "reviews", "memories",
)


def layout(conn):
    return [tuple(row) for row in conn.execute(
        "SELECT type,name,tbl_name,sql FROM sqlite_master ORDER BY type,name"
    )]


def old_rows(conn):
    return {table: [tuple(row) for row in conn.execute(
        f"SELECT rowid,* FROM {table} ORDER BY rowid"
    )] for table in BASE_TABLES}


class Phase7SchemaTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "phase7.sqlite"

    def open(self, **kwargs):
        repo = SqliteTaskRepository(self.path, **kwargs)
        self.addCleanup(repo.close)
        return repo

    def test_empty_database_still_initializes_as_v1(self):
        repo = self.open()
        self.assertEqual(repo._conn.execute("PRAGMA user_version").fetchone()[0], 1)
        self.assertIsNone(repo._conn.execute(
            "SELECT 1 FROM sqlite_master WHERE name='graph_execution'"
        ).fetchone())

    def test_migration_preserves_all_rows_column_order_and_event_order(self):
        muse = build_controller(self.path)
        self.addCleanup(muse.repo.close)
        scheduler = Scheduler(muse, max_workers=1)
        tasks = scheduler.submit("old", {"a": "code", "b": "test"}, {"b": ["a"]})
        scheduler.run("old")
        for when in (20, 20, 3, 1):
            muse.repo.record_event(TaskEvent(tasks["a"].id, "probe", created_at=when))
        # Include a real memory row, alongside all six workflow tables.
        muse.repo.memory.remember("key", "private memory", author="host", source="test")
        before = old_rows(muse.repo._conn)
        columns = {table: list(muse.repo._conn.execute(f"PRAGMA table_info({table})"))
                   for table in BASE_TABLES}
        history = muse.repo.events(tasks["a"].id)
        statements = []
        muse.repo._conn.set_trace_callback(statements.append)
        muse.repo.migrate()
        muse.repo._conn.set_trace_callback(None)
        self.assertEqual(old_rows(muse.repo._conn), before)
        self.assertEqual(muse.repo.events(tasks["a"].id), history)
        for table in BASE_TABLES:
            self.assertEqual(list(muse.repo._conn.execute(f"PRAGMA table_info({table})")), columns[table])
        self.assertEqual([s for s in statements if s.startswith("BEGIN")], ["BEGIN IMMEDIATE"])
        self.assertEqual([s for s in statements if s == "COMMIT"], ["COMMIT"])
        self.assertFalse(any(s == "ROLLBACK" for s in statements))
        self.assertEqual(muse.repo._conn.execute("PRAGMA user_version").fetchone()[0], 2)

    def test_all_v2_tables_and_indexes_exist_and_migrate_is_idempotent(self):
        repo = self.open()
        repo.migrate(2)
        expected = set(re.findall(r"CREATE (?:UNIQUE )?(?:TABLE|INDEX) (\w+)", V2_SCHEMA))
        self.assertEqual(len(expected), 16)
        actual = {r[0] for r in repo._conn.execute("SELECT name FROM sqlite_master")}
        self.assertTrue(expected <= actual)
        before = layout(repo._conn), repo._conn.total_changes
        repo.migrate(2)
        self.assertEqual((layout(repo._conn), repo._conn.total_changes), before)
        repo.close()
        reopened = self.open()
        self.assertEqual(reopened._conn.execute("PRAGMA user_version").fetchone()[0], 2)

    def test_each_ddl_conflict_rolls_back_layout_and_version(self):
        names = re.findall(r"CREATE (?:UNIQUE )?(?:TABLE|INDEX) (\w+)", V2_SCHEMA)
        for index, name in enumerate(names):
            with self.subTest(statement=index, object=name):
                path = self.path.with_name(f"conflict-{index}.db")
                repo = SqliteTaskRepository(path)
                try:
                    # Table/index names share SQLite's schema namespace. This
                    # injects failure at each DDL, including every late index.
                    with repo._conn:
                        repo._conn.execute(f"CREATE TABLE {name}(conflict TEXT)")
                        repo._conn.execute(f"INSERT INTO {name} VALUES ('untouched')")
                    before = layout(repo._conn), old_rows(repo._conn)
                    with self.assertRaisesRegex(ValueError, "layout"):
                        repo.migrate()
                    self.assertEqual(repo._conn.execute("PRAGMA user_version").fetchone()[0], 1)
                    self.assertEqual((layout(repo._conn), old_rows(repo._conn)), before)
                    self.assertEqual(repo._conn.execute(f"SELECT * FROM {name}").fetchone()[0], "untouched")
                    with repo._conn:
                        repo._conn.execute(f"DROP TABLE {name}")
                    # Deny this DDL after the valid-layout check, so every
                    # intermediate migration layout still exercises rollback.
                    before = layout(repo._conn), old_rows(repo._conn)
                    def deny_ddl(action, first, second, database, source):
                        if action in (sqlite3.SQLITE_CREATE_TABLE, sqlite3.SQLITE_CREATE_INDEX) and first == name:
                            return sqlite3.SQLITE_DENY
                        return sqlite3.SQLITE_OK
                    repo._conn.set_authorizer(deny_ddl)
                    try:
                        with self.assertRaises(sqlite3.DatabaseError):
                            repo.migrate()
                    finally:
                        repo._conn.set_authorizer(None)
                    self.assertEqual((layout(repo._conn), old_rows(repo._conn)), before)
                    self.assertEqual(repo._conn.execute("PRAGMA user_version").fetchone()[0], 1)
                    repo.migrate()
                    self.assertEqual(repo._conn.execute("PRAGMA user_version").fetchone()[0], 2)
                finally:
                    repo.close()

    def test_unknown_versions_reject_before_any_file_write(self):
        for version in (-1, 3, 7, 2147483647):
            for read_only in (False, True):
                with self.subTest(version=version, read_only=read_only):
                    path = self.path.with_name(f"unknown-{version}-{read_only}.db")
                    with closing(sqlite3.connect(path)) as conn:
                        conn.execute("CREATE TABLE unrelated(value TEXT)")
                        conn.execute("INSERT INTO unrelated VALUES ('keep')")
                        conn.execute(f"PRAGMA user_version={version}")
                        conn.commit()
                    before = path.read_bytes()
                    with self.assertRaisesRegex(ValueError, "version"):
                        SqliteTaskRepository(path, read_only=read_only)
                    self.assertEqual(path.read_bytes(), before)
                    self.assertFalse(Path(str(path) + "-wal").exists())
                    self.assertFalse(Path(str(path) + "-journal").exists())
                    self.assertFalse(Path(str(path) + "-shm").exists())

    def test_checkpointed_wal_rejection_precedes_private_database_creation(self):
        for version in (-1, 0, 3):
            path = self.path.with_name(f"checkpointed-{version}.db")
            with closing(sqlite3.connect(path)) as conn:
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("CREATE TABLE keep(value TEXT)")
                conn.execute(f"PRAGMA user_version={version}")
            before = {p.name: p.read_bytes() for p in path.parent.glob(path.name + "*")}
            for read_only in (False, True):
                with patch("forgemind.storage.sqlite._create_private_database") as create:
                    with self.assertRaisesRegex(ValueError, "version"):
                        SqliteTaskRepository(path, read_only=read_only)
                    create.assert_not_called()
                self.assertEqual({p.name: p.read_bytes() for p in path.parent.glob(path.name + "*")}, before)

    def test_pending_unknown_wal_is_never_checkpointed_on_rejected_open(self):
        source = self.open()
        source._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        for version in (-1, 0, 3):
            source._conn.execute(f"PRAGMA user_version={version}")
            for read_only in (False, True):
                with self.subTest(version=version, read_only=read_only):
                    target = self.path.with_name(f"pending-{version}-{read_only}.db")
                    wal = Path(str(target) + "-wal")
                    target.write_bytes(self.path.read_bytes())
                    wal.write_bytes(Path(str(self.path) + "-wal").read_bytes())
                    before = target.read_bytes(), wal.read_bytes()
                    with patch("forgemind.storage.sqlite._create_private_database") as create:
                        with self.assertRaisesRegex(ValueError, "version"):
                            SqliteTaskRepository(target, read_only=read_only)
                        create.assert_not_called()
                    self.assertEqual((target.read_bytes(), wal.read_bytes()), before)
                    self.assertFalse(Path(str(target) + "-journal").exists())
                    # SQLite may create SHM while reading an uncheckpointed WAL.
                    # This test intentionally does not call that zero file I/O.

    def test_migrate_v0_or_unknown_is_zero_write(self):
        repo = self.open()
        for version in (-1, 0, 3, 99):
            with self.subTest(version=version):
                repo._conn.execute(f"PRAGMA user_version={version}")
                before = layout(repo._conn), old_rows(repo._conn), repo._conn.total_changes
                files_before = {p.name: p.read_bytes() for p in self.path.parent.glob(self.path.name + "*")}
                statements = []
                repo._conn.set_trace_callback(statements.append)
                with self.assertRaisesRegex(ValueError, "version"):
                    repo.migrate()
                repo._conn.set_trace_callback(None)
                self.assertEqual({p.name: p.read_bytes() for p in self.path.parent.glob(self.path.name + "*")}, files_before)
                self.assertFalse(any(s.startswith(("BEGIN", "CREATE", "UPDATE", "INSERT", "COMMIT")) for s in statements))
                self.assertEqual(repo._conn.execute("PRAGMA user_version").fetchone()[0], version)
                self.assertEqual((layout(repo._conn), old_rows(repo._conn), repo._conn.total_changes), before)

    def test_unknown_versions_with_hot_rollback_journal_are_rejected_untouched(self):
        # Force dirty pages onto disk, then exit without closing the transaction.
        # A normal writable SQLite open would recover this hot journal.
        script = """
import os
import sqlite3
import sys
conn = sqlite3.connect(sys.argv[1])
conn.execute('PRAGMA cache_size=1')
conn.execute('BEGIN IMMEDIATE')
conn.executemany('INSERT INTO keep VALUES (?)', [('x' * 4096,)] * 20)
os._exit(0)
"""
        for version in (-1, 0, 3):
            with self.subTest(version=version):
                path = self.path.with_name(f"hot-{version}.db")
                with closing(sqlite3.connect(path)) as conn:
                    conn.execute("PRAGMA journal_mode=DELETE")
                    conn.execute("CREATE TABLE keep(value TEXT)")
                    conn.execute(f"PRAGMA user_version={version}")
                child = subprocess.run([sys.executable, "-c", script, str(path)],
                                       capture_output=True, text=True, timeout=10)
                self.assertEqual(child.returncode, 0, child.stderr)
                journal = Path(str(path) + "-journal")
                self.assertTrue(journal.exists())
                self.assertEqual(journal.read_bytes()[:8], bytes.fromhex("d9d505f920a163d7"))
                before = {p.name: p.read_bytes() for p in path.parent.glob(path.name + "*")}
                for read_only in (False, True):
                    with patch("forgemind.storage.sqlite._create_private_database") as create:
                        with self.assertRaisesRegex(ValueError, "version"):
                            SqliteTaskRepository(path, read_only=read_only)
                        create.assert_not_called()
                    self.assertEqual({p.name: p.read_bytes() for p in path.parent.glob(path.name + "*")}, before)

    def test_malformed_claimed_layouts_and_nonempty_v0_are_untouched(self):
        for version in (0, 1, 2):
            with self.subTest(version=version):
                path = self.path.with_name(f"invalid-{version}.db")
                with closing(sqlite3.connect(path)) as conn:
                    conn.execute("CREATE TABLE tasks(id TEXT PRIMARY KEY)")
                    conn.execute(f"PRAGMA user_version={version}")
                    conn.commit()
                before = path.read_bytes()
                for read_only in (False, True):
                    with self.assertRaises(ValueError):
                        SqliteTaskRepository(path, read_only=read_only)
                    self.assertEqual(path.read_bytes(), before)

    def test_complete_nonempty_v0_is_rejected_without_initialization(self):
        repo = self.open()
        repo._conn.execute("PRAGMA user_version=0")
        before = layout(repo._conn)
        repo.close()
        contents = self.path.read_bytes()
        for read_only in (False, True):
            with self.assertRaisesRegex(ValueError, "version|v1/v2"):
                SqliteTaskRepository(self.path, read_only=read_only)
            self.assertEqual(self.path.read_bytes(), contents)
        with closing(sqlite3.connect(self.path)) as conn:
            self.assertEqual(layout(conn), before)
            self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 0)

    def test_layout_verification_preserves_literals_and_token_boundaries(self):
        variants = (
            (SCHEMA, MEMORY_SCHEMA.replace("'working'", "'work ing'")),
            (SCHEMA.replace("prompt TEXT", "prompt T EXT"), MEMORY_SCHEMA),
        )
        for version in (1, 2):
            for index, (workflow, memory) in enumerate(variants):
                with self.subTest(version=version, variant=index):
                    path = self.path.with_name(f"literal-{version}-{index}.db")
                    with closing(sqlite3.connect(path)) as conn:
                        conn.executescript(workflow + memory + (V2_SCHEMA if version == 2 else ""))
                        conn.execute(f"PRAGMA user_version={version}")
                    before = path.read_bytes()
                    for read_only in (False, True):
                        with self.assertRaisesRegex(ValueError, "layout"):
                            SqliteTaskRepository(path, read_only=read_only)
                        self.assertEqual(path.read_bytes(), before)

    def test_layout_verification_still_accepts_formatting_whitespace(self):
        for version in (1, 2):
            with self.subTest(version=version):
                path = self.path.with_name(f"formatted-{version}.db")
                with closing(sqlite3.connect(path)) as conn:
                    conn.executescript(
                        SCHEMA.replace("prompt TEXT", "prompt \n\t TEXT")
                        + MEMORY_SCHEMA + (V2_SCHEMA if version == 2 else "")
                    )
                    conn.execute(f"PRAGMA user_version={version}")
                for read_only in (False, True):
                    repo = SqliteTaskRepository(path, read_only=read_only)
                    self.addCleanup(repo.close)
                    self.assertEqual(repo._conn.execute("PRAGMA user_version").fetchone()[0], version)

    def test_readonly_v1_v2_keep_readservice_contract_and_private_tables_unread(self):
        muse = build_controller(self.path)
        self.addCleanup(muse.repo.close)
        scheduler = Scheduler(muse, max_workers=1)
        task = scheduler.submit("old", {"a": "PRIVATE prompt"})["a"]
        scheduler.run("old")
        service = ReadService(muse.repo)
        expected = service.get_task(task.id), service.get_graph("old"), service.get_events(task.id)
        for version in (1, 2):
            with self.subTest(version=version):
                if version == 2:
                    muse.repo.migrate()
                    managed = Scheduler(muse, execution=ExecutionPolicy())
                    managed_task = managed.submit("managed", {"m": "PRIVATE managed"})["m"]
                    managed.run("managed")
                    managed_expected = (service.get_task(managed_task.id), service.get_graph("managed"),
                                        service.get_events(managed_task.id))
                readonly = self.open(read_only=True)
                queries = []
                readonly._conn.set_trace_callback(queries.append)
                reads = ReadService(readonly)
                self.assertEqual((reads.get_task(task.id), reads.get_graph("old"), reads.get_events(task.id)), expected)
                if version == 2:
                    self.assertEqual((reads.get_task(managed_task.id), reads.get_graph("managed"),
                                      reads.get_events(managed_task.id)), managed_expected)
                    self.assertEqual(reads.get_graph("managed").nodes[0].task.status, "completed")
                    self.assertNotIn("PRIVATE", repr(managed_expected))
                self.assertNotIn("PRIVATE", repr(expected))
                self.assertFalse(any(table in sql.lower() for sql in queries
                                     for table in ("graph_execution", "task_contexts", "node_schedule")))
                self.assertEqual(readonly._conn.execute("PRAGMA user_version").fetchone()[0], version)
                readonly.close()

    def test_v2_default_submit_run_and_old_graph_resume(self):
        muse = build_controller(self.path)
        self.addCleanup(muse.repo.close)
        scheduler = Scheduler(muse, max_workers=1)
        scheduler.submit("old", {"a": "code"})
        muse.repo.migrate()
        scheduler.submit("new-default", {"b": "test"})
        for graph in ("old", "new-default"):
            self.assertTrue(all(t.status is TaskStatus.COMPLETED for t in scheduler.run(graph).values()))
            self.assertFalse(muse.repo.is_managed_graph(graph))
        self.assertEqual(muse.repo._conn.execute("SELECT count(*) FROM graph_execution").fetchone()[0], 0)

    def test_migration_target_and_readonly_write_rejected(self):
        repo = self.open()
        before = layout(repo._conn)
        for target in (True, 0, 1, 4, 2.0, "2"):
            with self.subTest(target=target), self.assertRaises(ValueError):
                repo.migrate(target)
        readonly = self.open(read_only=True)
        with self.assertRaisesRegex(ValueError, "writable"):
            readonly.migrate()
        self.assertEqual(layout(repo._conn), before)

    def test_missing_extra_and_reordered_tables_rejected_on_open_and_migrate(self):
        for version in (1, 2):
            for variant in ("missing_tasks", "missing_memory", "extra_table", "column_order"):
                with self.subTest(version=version, variant=variant):
                    path = self.path.with_name(f"layout-{version}-{variant}.db")
                    repo = SqliteTaskRepository(path)
                    try:
                        if version == 2:
                            repo.migrate()
                        with repo._conn:
                            if variant == "extra_table":
                                repo._conn.execute("CREATE TABLE extra(value TEXT)")
                            elif variant == "column_order":
                                repo._conn.execute("DROP TABLE tasks")
                                repo._conn.execute(SCHEMA.split(";")[0].replace("prompt TEXT, status TEXT", "status TEXT, prompt TEXT"))
                            else:
                                repo._conn.execute("DROP TABLE " + ("memories" if variant == "missing_memory" else "tasks"))
                        before = layout(repo._conn), repo._conn.total_changes
                        with self.assertRaisesRegex(ValueError, "layout"):
                            repo.migrate()
                        self.assertEqual((layout(repo._conn), repo._conn.total_changes), before)
                    finally:
                        repo.close()
                    contents = path.read_bytes()
                    for read_only in (False, True):
                        with self.assertRaisesRegex(ValueError, "layout"):
                            SqliteTaskRepository(path, read_only=read_only)
                        self.assertEqual(path.read_bytes(), contents)

    def test_readonly_v2_migrate_is_a_verified_noop(self):
        repo = self.open()
        repo.migrate()
        readonly = self.open(read_only=True)
        before = layout(readonly._conn), readonly._conn.total_changes
        statements = []
        readonly._conn.set_trace_callback(statements.append)
        readonly.migrate()
        self.assertEqual((layout(readonly._conn), readonly._conn.total_changes), before)
        self.assertFalse(any(s.startswith(("BEGIN", "CREATE", "UPDATE")) for s in statements))

    def test_legacy_duplicate_membership_is_rejected_and_index_failure_rolls_back(self):
        repo = self.open()
        with repo._conn:
            repo._conn.execute("DROP TABLE graph_nodes")
            repo._conn.execute(SCHEMA.split(";")[2].replace("task_id TEXT NOT NULL UNIQUE", "task_id TEXT NOT NULL"))
            repo._conn.execute("INSERT INTO graphs VALUES ('g')")
            repo._conn.execute("INSERT INTO tasks(id) VALUES ('t')")
            repo._conn.executemany("INSERT INTO graph_nodes(graph_id,name,task_id,parents) VALUES ('g',?,'t','[]')", [("a",), ("b",)])
        before = layout(repo._conn), old_rows(repo._conn)
        # This is already an invalid v1: its task_id UNIQUE invariant is gone.
        with self.assertRaisesRegex(ValueError, "layout"):
            repo.migrate()
        self.assertEqual((layout(repo._conn), old_rows(repo._conn)), before)
        # Bypass only the layout guard to independently verify the v2 index
        # cannot leave preceding tables behind when legacy data conflicts.
        with patch.object(repo, "_verify_schema"), self.assertRaises(sqlite3.IntegrityError):
            repo.migrate()
        self.assertEqual((layout(repo._conn), old_rows(repo._conn)), before)
        self.assertEqual(repo._conn.execute("PRAGMA user_version").fetchone()[0], 1)
