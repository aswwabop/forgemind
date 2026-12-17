"""Phase 8.2 schema/lifecycle: real SQLite transactions, no clocks that sleep."""

import hashlib
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import closing
from dataclasses import FrozenInstanceError, asdict, replace
from pathlib import Path
from unittest.mock import patch

from forgemind.memory import MEMORY_COLUMNS, Layer, MemoryConflict
from forgemind.memory_service import (
    DeletionPlan, DeletionReceipt, ManualClock, MemoryAuthorizationError,
    MemoryDeletionCore, MemoryInputError, MemoryStateConflict, SweepReceipt,
    UnsupportedMemorySchema,
)
from forgemind.storage.sqlite import SqliteTaskRepository


BASE_TABLES = (
    'tasks', 'graphs', 'graph_nodes', 'task_events', 'agent_runs', 'reviews', 'memories',
)
SIDECARS = (
    'memory_collection', 'memory_meta', 'memory_assessments',
    'memory_relations', 'memory_deletions',
)
INDEXES = {
    'memory_lookup', 'memory_expiry', 'memory_meta_visibility', 'memory_meta_purge',
    'memory_verified_time', 'memory_source_time', 'memory_relation_right',
}


def digest(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def layout(conn):
    return tuple(tuple(row) for row in conn.execute(
        'SELECT type,name,tbl_name,sql FROM sqlite_master ORDER BY type,name'
    ))


def snapshot(conn):
    """All stored values and DDL; ignores total_changes (includes rollbacks)."""
    tables = [row[0] for row in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
    )]
    return (conn.execute('PRAGMA user_version').fetchone()[0], layout(conn), {
        table: tuple(tuple(row) for row in conn.execute(
            f'SELECT * FROM "{table}" ORDER BY rowid'
        )) for table in tables
    })


class SchemaFixture(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / 'phase8.sqlite'
        self.clock = ManualClock(100)
        patched = patch('forgemind.memory.time.time', side_effect=self.clock.wall)
        patched.start()
        self.addCleanup(patched.stop)

    def open(self, path=None, **kwargs):
        repo = SqliteTaskRepository(self.path if path is None else path, **kwargs)
        self.addCleanup(repo.close)
        return repo

    def stage(self, repo, key='cache', content='SQLite café exact text', ttl=1000000):
        return repo.memory.remember(key, content, author='author', source='fixture', ttl=ttl)

    def reviewed(self, repo, **kwargs):
        item = self.stage(repo, **kwargs)
        return repo.memory.verify(
            item.id, verifier='reviewer', evidence='synthetic evidence', confidence=0.9,
        )

    def seed(self, repo):
        with repo._conn:
            repo._conn.execute("INSERT INTO tasks(id,prompt,status,version) VALUES ('task','task snapshot','pending',7)")
            repo._conn.execute("INSERT INTO graphs VALUES ('graph')")
            repo._conn.execute("INSERT INTO graph_nodes VALUES ('graph','node','task','[]',NULL,NULL)")
            repo._conn.execute("INSERT INTO task_events VALUES ('event','task','test','fixture','{}',10)")
            repo._conn.execute("INSERT INTO agent_runs VALUES ('run','task','worker','output',1,2,10)")
            repo._conn.execute("INSERT INTO reviews VALUES ('review','task','reviewer','pass','ok','rationale',10)")
        working = self.stage(repo, 'working')
        parent = self.reviewed(repo, key='parent')
        child = repo.memory.promote(parent.id, Layer.SEMANTIC)
        expired = self.stage(repo, 'expired', ttl=1)
        # Raw SQL can pass the original raw-string CHECK while violating NFC
        # or casefold independence; migration must preserve and quarantine it.
        with repo._conn:
            for memory_id, author, verifier in (
                ('nfc-child', 'Équipe', 'E\u0301QUIPE'),
                ('fold-child', 'Straße', 'STRASSE'),
            ):
                repo._conn.execute(
                    'INSERT INTO memories VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)',
                    (memory_id, 'semantic', memory_id, 'cafe\u0301 raw content',
                     author, 'raw fixture', 100, None, verifier, 'raw evidence', 100, 1, parent.id),
                )
        self.clock.advance(2)
        return working, parent, child, expired

    def assert_integrity(self, repo, foreign_keys=1):
        self.assertEqual(list(repo._conn.execute('PRAGMA foreign_key_check')), [])
        self.assertEqual(repo._conn.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
        self.assertEqual(repo._conn.execute('PRAGMA foreign_keys').fetchone()[0], foreign_keys)

    def assert_zero_write(self, repo, action, error):
        before = snapshot(repo._conn), repo._conn.total_changes
        with self.assertRaises(error):
            action()
        self.assertEqual((snapshot(repo._conn), repo._conn.total_changes), before)


class MigrationTests(SchemaFixture):
    def test_mig001_v1_preserves_all_13_columns_and_all_workflow_rows(self):
        for path in (':memory:', self.path):
            with self.subTest(database=str(path)):
                repo = self.open(path)
                self.seed(repo)
                before = {table: tuple(tuple(row) for row in repo._conn.execute(
                    f'SELECT * FROM {table} ORDER BY rowid'
                )) for table in BASE_TABLES}
                columns = tuple(tuple(row) for row in repo._conn.execute('PRAGMA table_info(memories)'))
                trace = []
                repo._conn.set_trace_callback(trace.append)
                repo.migrate(3)
                repo._conn.set_trace_callback(None)
                self.assertEqual(repo._conn.execute('PRAGMA user_version').fetchone()[0], 3)
                self.assertEqual(repo._schema_version, 3)
                for table in BASE_TABLES:
                    self.assertEqual(tuple(tuple(row) for row in repo._conn.execute(
                        f'SELECT * FROM {table} ORDER BY rowid'
                    )), before[table])
                self.assertEqual(tuple(tuple(row) for row in repo._conn.execute(
                    'PRAGMA table_info(memories)'
                )), columns)
                self.assertEqual(len(columns), 13)
                self.assertEqual([row[1] for row in columns], list(MEMORY_COLUMNS))
                self.assertEqual(list(repo._conn.execute('PRAGMA foreign_key_list(memories)')), [])
                objects = {row[0] for row in repo._conn.execute('SELECT name FROM sqlite_master')}
                self.assertTrue(set(SIDECARS) | INDEXES <= objects)
                self.assertEqual(tuple(repo._conn.execute('SELECT * FROM memory_collection').fetchone()),
                                 (1, 0, 'phase8-memory-v1'))
                self.assertEqual([s for s in trace if s.startswith('BEGIN')], ['BEGIN IMMEDIATE'])
                self.assertEqual(trace.count('COMMIT'), 1)
                repo._verify_schema(3)
                self.assert_integrity(repo)

    def test_mig005_backfill_exact_digest_binding_quarantine_and_expiry(self):
        repo = self.open()
        working, parent, child, expired = self.seed(repo)
        old = tuple(tuple(row) for row in repo._conn.execute('SELECT * FROM memories ORDER BY id'))
        repo.migrate(3)
        for raw in repo._conn.execute('SELECT * FROM memories ORDER BY id'):
            row = dict(raw)
            meta = dict(repo._conn.execute(
                'SELECT * FROM memory_meta WHERE memory_id=?', (row['id'],),
            ).fetchone())
            self.assertEqual(meta, dict(
                memory_id=row['id'], content_digest=digest(row['content']), revision=0,
                state='quarantined' if row['id'] in ('nfc-child', 'fold-child') else 'active',
                source_class='legacy/unbound', policy_version='legacy-v1',
                purge_after=row['expires_at'], review_due_at=None, deleted_at=None, conflict_pending=0,
            ))
            assessment = repo._conn.execute(
                'SELECT * FROM memory_assessments WHERE memory_id=?', (row['id'],),
            ).fetchone()
            if row['verifier'] is None:
                self.assertIsNone(assessment)
            else:
                self.assertEqual(dict(assessment), dict(
                    memory_id=row['id'], content_digest=digest(row['content']),
                    principal_id=row['verifier'], author_principal_id=row['author'],
                    evidence_digest=digest(row['evidence']), evidence_kind='legacy',
                    principal_binding='legacy_unbound', verifier_profile=None, assessed_at=row['verified_at'],
                ))
        self.assertEqual(tuple(tuple(row) for row in repo._conn.execute('SELECT * FROM memories ORDER BY id')), old)
        self.assertIsNone(repo.memory.get(child.id).expires_at)
        with self.assertRaises(KeyError):
            repo.memory.get(expired.id)
        self.assertEqual(repo._conn.execute('SELECT count(*) FROM memories').fetchone()[0], 6)

    def test_v3_keeps_every_original_memory_check(self):
        repo = self.open(':memory:')
        _, parent, child, _ = self.seed(repo)
        repo.migrate(3)
        for sql in (
            "UPDATE memories SET layer='invented' WHERE id=?",
            'UPDATE memories SET confidence=2 WHERE id=?',
            'UPDATE memories SET parent_id=NULL WHERE id=?',
            'UPDATE memories SET verifier=author WHERE id=?',
            "UPDATE memories SET evidence='  ' WHERE id=?",
            'UPDATE memories SET verified_at=NULL WHERE id=?',
        ):
            with self.subTest(sql=sql), self.assertRaises(sqlite3.IntegrityError), repo._conn:
                repo._conn.execute(sql, (child.id,))
        for layer, confidence in (('invalid', 0), ('working', -1), ('working', 2)):
            with self.subTest(layer=layer, confidence=confidence):
                with self.assertRaises(sqlite3.IntegrityError), repo._conn:
                    repo._conn.execute(
                        'INSERT INTO memories VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)',
                        ('invalid-row', layer, 'fixture', 'fixture', 'author', 'fixture',
                         100, 200, None, None, None, confidence, None),
                    )
        self.assert_integrity(repo)

    def test_v3_sidecar_constraints_and_foreign_keys(self):
        repo = self.open()
        first = self.reviewed(repo)
        second = self.stage(repo, 'other')
        repo.migrate(3)
        for sql in (
            'UPDATE memory_collection SET id=2',
            'UPDATE memory_collection SET generation=-1',
            'UPDATE memory_meta SET revision=-1',
            "UPDATE memory_meta SET state='unknown'",
            'UPDATE memory_meta SET conflict_pending=2',
            "UPDATE memory_assessments SET principal_binding='unknown'",
            "UPDATE memory_assessments SET principal_binding='host_bound',principal_id=author_principal_id",
            "UPDATE memory_meta SET memory_id='absent'",
        ):
            with self.subTest(sql=sql), self.assertRaises(sqlite3.IntegrityError), repo._conn:
                repo._conn.execute(sql)
        # Legacy binding explicitly permits normalized/non-normalized same identity.
        with repo._conn:
            repo._conn.execute(
                "UPDATE memory_assessments SET principal_id=author_principal_id WHERE memory_id=?", (first.id,),
            )
        for table, owners in (('memory_meta', {'memory_id'}),
                              ('memory_assessments', {'memory_id'}),
                              ('memory_relations', {'left_id', 'right_id'})):
            fks = list(repo._conn.execute(f'PRAGMA foreign_key_list({table})'))
            self.assertEqual({row['from'] for row in fks}, owners)
            self.assertTrue(all(row['table'] == 'memories' and row['on_delete'] == 'CASCADE' for row in fks))
        self.assertEqual(list(repo._conn.execute('PRAGMA foreign_key_list(memory_deletions)')), [])
        relation = ('relation', first.id, second.id, 'duplicates', 'host', 'proof', 100)
        with repo._conn:
            repo._conn.execute('INSERT INTO memory_relations VALUES (?,?,?,?,?,?,?)', relation)
        for values in (
            ('same', first.id, first.id, 'duplicates', 'host', 'proof', 100),
            ('bad-kind', first.id, second.id, 'unknown', 'host', 'proof', 100),
            ('duplicate', first.id, second.id, 'duplicates', 'host', 'proof', 100),
            ('orphan', first.id, 'absent', 'duplicates', 'host', 'proof', 100),
        ):
            with self.subTest(relation=values[0]), self.assertRaises(sqlite3.IntegrityError), repo._conn:
                repo._conn.execute('INSERT INTO memory_relations VALUES (?,?,?,?,?,?,?)', values)
        with self.assertRaises(sqlite3.IntegrityError), repo._conn:
            repo._conn.execute("INSERT INTO memory_deletions VALUES ('r','m',100,'bad','host_request',NULL)")

    def test_mig002_v2_sidecar_rows_preserved_and_v3_is_idempotent(self):
        repo = self.open()
        self.seed(repo)
        repo.migrate()
        self.assertEqual(repo._conn.execute('PRAGMA user_version').fetchone()[0], 2)
        with repo._conn:
            repo._conn.execute("INSERT INTO resource_policies VALUES ('policy','digest','{}')")
            repo._conn.execute("INSERT INTO budget_scopes(id,digest,currency,token_limit,cost_limit) VALUES ('scope','digest','USD',20,30)")
            repo._conn.execute("INSERT INTO scheduling_clock VALUES (1,100)")
            repo._conn.execute("INSERT INTO graph_execution(graph_id,policy_json,policy_digest,profiles_json,private_limit) VALUES ('graph','{}','digest','{}',10000)")
            repo._conn.execute("INSERT INTO scheduling_events(id,graph_id,type,payload_json,created_at) VALUES ('schedule','graph','fixture','{}',100)")
        before = snapshot(repo._conn)[2]
        repo.migrate(3)
        after = snapshot(repo._conn)[2]
        for table in before:
            self.assertEqual(after[table], before[table])
        stable = snapshot(repo._conn), repo._conn.total_changes
        repo.migrate(3)
        self.assertEqual((snapshot(repo._conn), repo._conn.total_changes), stable)
        self.assert_integrity(repo)

    def test_v2_all_phase7_sidecar_rows_survive_v3_migration(self):
        repo = self.open()
        self.seed(repo)
        repo.migrate(2)
        with repo._conn:
            repo._conn.execute("INSERT INTO resource_policies VALUES ('policy','digest',' {\"synthetic\": true} ')")
            repo._conn.execute("INSERT INTO budget_scopes VALUES ('scope','digest','USD',100,100,3,4,5,6,'fixture reason')")
            repo._conn.execute("INSERT INTO graph_execution VALUES ('graph','{}','digest','[]',7,10000,100,200)")
            repo._conn.execute("INSERT INTO task_contexts VALUES ('context','graph','task','café exact context','digest','[]','policy')")
            repo._conn.execute("INSERT INTO node_schedule VALUES ('graph','node',2,3,'fixture wait','context',4,'[]','expert')")
            repo._conn.execute("INSERT INTO graph_leases VALUES ('graph','owner',2,123.5)")
            repo._conn.execute(
                "INSERT INTO model_calls VALUES ('call','task','graph','worker',3,7,'owner',2,"
                "'policy','expert','model','scope','settled','{}','request','{}',0,100,101,102)"
            )
            repo._conn.execute("INSERT INTO call_receipts VALUES ('call',' { } ','digest',102)")
            repo._conn.execute("INSERT INTO scheduling_events VALUES (9,'schedule','graph','task','fixture',' { } ',103)")
            repo._conn.execute("INSERT INTO scheduling_clock VALUES (1,104.25)")
        before = snapshot(repo._conn)[2]
        phase7 = set(before) - set(BASE_TABLES) - {'sqlite_sequence'}
        self.assertEqual(len(phase7), 10)
        self.assertTrue(all(before[table] for table in phase7))
        repo.migrate(3)
        after = snapshot(repo._conn)[2]
        for table, rows in before.items():
            with self.subTest(table=table):
                self.assertEqual(after[table], rows)
        self.assert_integrity(repo)

    def test_v3_noop_after_new_writes_does_not_refill_or_reset_generation(self):
        repo = self.open()
        repo.migrate(3)
        parent = self.reviewed(repo)
        child = repo.memory.promote(parent.id, Layer.SEMANTIC)
        core = MemoryDeletionCore(repo, clock=self.clock)
        core.delete(core.deletion_plan([child.id]), request_id='before-noop', mode='tombstone')
        before = snapshot(repo._conn), repo._conn.total_changes
        repo.migrate(3)
        self.assertEqual((snapshot(repo._conn), repo._conn.total_changes), before)
        self.assertGreater(repo._conn.execute('SELECT generation FROM memory_collection').fetchone()[0], 0)

    def test_noop_refreshes_repository_schema_after_other_connection_migrates(self):
        repo = self.open()
        other = self.open()
        self.assertEqual(repo._schema_version, 1)
        other.migrate(3)
        before = snapshot(repo._conn), repo._conn.total_changes
        repo.migrate(3)
        self.assertEqual((snapshot(repo._conn), repo._conn.total_changes), before)
        self.assertEqual(repo._schema_version, 3)

    def test_new_database_and_default_migration_remain_v1_then_v2(self):
        repo = self.open()
        self.assertEqual(repo._conn.execute('PRAGMA user_version').fetchone()[0], 1)
        repo.migrate()
        self.assertEqual(repo._conn.execute('PRAGMA user_version').fetchone()[0], 2)
        self.assertIsNone(repo._conn.execute("SELECT name FROM sqlite_master WHERE name='memory_meta'").fetchone())

    def test_readonly_old_versions_reject_and_v3_noop_reopens_writable(self):
        repo = self.open()
        item = self.stage(repo)
        for version in (1, 2):
            if version == 2:
                repo.migrate()
            readonly = self.open(read_only=True)
            self.assertEqual(readonly.memory.get(item.id), item)
            self.assert_zero_write(readonly, lambda: readonly.migrate(3), ValueError)
            self.assertEqual(repo._conn.execute('PRAGMA user_version').fetchone()[0], version)
            readonly.close()
        repo.migrate(3)
        readonly = self.open(read_only=True)
        before = snapshot(readonly._conn), readonly._conn.total_changes
        readonly.migrate(3)
        self.assertEqual((snapshot(readonly._conn), readonly._conn.total_changes), before)
        self.assertEqual(readonly.memory.get(item.id), item)
        readonly.close()
        writable = self.open()
        added = self.stage(writable, 'reopened')
        self.assertIsNotNone(writable._conn.execute(
            'SELECT * FROM memory_meta WHERE memory_id=?', (added.id,),
        ).fetchone())

    def test_readonly_migration_errors_keep_writable_contract_and_payload_files(self):
        repo = self.open()
        self.stage(repo)
        for version in (1, 2):
            if version == 2:
                repo.migrate(2)
            readonly = self.open(read_only=True)
            before = snapshot(readonly._conn), readonly._conn.total_changes
            payload = {p.name: p.read_bytes() for p in (self.path, Path(str(self.path) + '-wal'))}
            with self.assertRaisesRegex(ValueError, 'writable'):
                readonly.migrate(3)
            self.assertEqual((snapshot(readonly._conn), readonly._conn.total_changes), before)
            self.assertEqual({p.name: p.read_bytes() for p in (self.path, Path(str(self.path) + '-wal'))}, payload)
            readonly.close()

    def test_readonly_v3_open_noop_and_reads_do_not_change_database_or_wal_payload(self):
        for live_writer in (False, True):
            with self.subTest(live_writer=live_writer):
                path = self.path.with_name(f'readonly-{live_writer}.sqlite')
                repo = self.open(path)
                item = self.reviewed(repo)
                repo.migrate(3)
                if not live_writer:
                    repo.close()
                wal = Path(str(path) + '-wal')
                before = path.read_bytes(), wal.read_bytes() if wal.exists() else b''
                with patch('forgemind.storage.sqlite._create_private_database') as create:
                    readonly = self.open(path, read_only=True)
                    readonly.migrate(3)
                    self.assertEqual(readonly.memory.get(item.id), item)
                    self.assertEqual(readonly._conn.total_changes, 0)
                    create.assert_not_called()
                    self.assertEqual((path.read_bytes(), wal.read_bytes() if wal.exists() else b''), before)
                    readonly.close()
                # WAL mode can create an empty WAL and create/update SHM even
                # with mode=ro; these coordination files are not payload writes.
                self.assertEqual((path.read_bytes(), wal.read_bytes() if wal.exists() else b''), before)

    def test_readonly_v3_observes_deletions_by_writer_opened_after_reader(self):
        repo = self.open()
        parent = self.reviewed(repo)
        child = repo.memory.promote(parent.id, Layer.SEMANTIC)
        repo.migrate(3)
        repo.close()
        readonly = self.open(read_only=True)
        self.assertEqual(readonly.memory.get(child.id), child)
        writer = self.open()
        core = MemoryDeletionCore(writer, clock=self.clock)
        core.delete(core.deletion_plan([parent.id]), request_id='after-reader', mode='tombstone')
        with self.assertRaises(KeyError):
            readonly.memory.get(child.id)
        self.assertEqual(readonly.memory.search('sqlite'), [])
        core.restore([parent.id, child.id])
        self.assertEqual(readonly.memory.get(child.id), child)
        core.delete(core.deletion_plan([parent.id]), request_id='after-reader-erase', mode='erase')
        with self.assertRaises(KeyError):
            readonly.memory.get(child.id)
        self.assertEqual(readonly.memory.search('sqlite'), [])
        self.assertEqual(readonly._conn.total_changes, 0)

    def test_unknown_version_and_nonempty_v0_reject_before_writes(self):
        for version in (0, 9):
            path = self.path.with_name(f'unknown-{version}.db')
            with closing(sqlite3.connect(path)) as conn:
                conn.execute('CREATE TABLE unrelated(value TEXT)')
                conn.execute(f'PRAGMA user_version={version}')
            contents = path.read_bytes()
            for read_only in (False, True):
                with self.subTest(version=version, readonly=read_only), self.assertRaises(ValueError):
                    SqliteTaskRepository(path, read_only=read_only)
                self.assertEqual(path.read_bytes(), contents)
                self.assertFalse(Path(str(path) + '-wal').exists())
        repo = self.open()
        for version in (0, 9):
            repo._conn.execute(f'PRAGMA user_version={version}')
            self.assert_zero_write(repo, lambda: repo.migrate(3), ValueError)

    def test_partial_and_wrong_memory_layout_reject_open_and_migrate(self):
        for version in (1, 2, 3):
            path = self.path.with_name(f'partial-{version}.db')
            repo = self.open(path)
            if version > 1:
                repo.migrate(version)
            with repo._conn:
                repo._conn.execute('DROP TABLE reviews')
            self.assert_zero_write(repo, lambda: repo.migrate(3), ValueError)
            repo.close()
            contents = path.read_bytes()
            for read_only in (False, True):
                with self.assertRaisesRegex(ValueError, 'layout'):
                    SqliteTaskRepository(path, read_only=read_only)
                self.assertEqual(path.read_bytes(), contents)
        # A v1 declaration relabeled v3 must not pass the v3 layout guard.
        repo = self.open(':memory:')
        repo._conn.execute('PRAGMA user_version=3')
        self.assert_zero_write(repo, lambda: repo.migrate(3), ValueError)

    def test_invalid_targets_and_in_place_downgrade_are_rejected(self):
        repo = self.open()
        for target in (True, 0, 1, 4, 3.0, '3', None):
            self.assert_zero_write(repo, lambda: repo.migrate(target), ValueError)
        repo.migrate(3)
        self.assert_zero_write(repo, lambda: repo.migrate(2), ValueError)
        self.assert_zero_write(repo, repo.migrate, ValueError)

    def test_migration_rejects_caller_transaction_including_v3_noop(self):
        for version in (1, 2, 3):
            for foreign_keys in (0, 1):
                with self.subTest(version=version, foreign_keys=foreign_keys):
                    repo = self.open(':memory:')
                    if version > 1:
                        repo.migrate(version)
                    repo._conn.execute(f'PRAGMA foreign_keys={foreign_keys}')
                    repo._conn.execute('BEGIN IMMEDIATE')
                    repo._conn.execute("INSERT INTO tasks(id,prompt) VALUES ('caller','uncommitted caller row')")
                    before = snapshot(repo._conn), repo._conn.total_changes
                    try:
                        with self.assertRaisesRegex(ValueError, 'active transaction'):
                            repo.migrate(3)
                        self.assertTrue(repo._conn.in_transaction)
                        self.assertEqual((snapshot(repo._conn), repo._conn.total_changes), before)
                        self.assertEqual(repo._conn.execute('PRAGMA foreign_keys').fetchone()[0], foreign_keys)
                    finally:
                        repo._conn.rollback()
                    self.assertIsNone(repo._conn.execute("SELECT id FROM tasks WHERE id='caller'").fetchone())
                    self.assertEqual(repo._conn.execute('PRAGMA user_version').fetchone()[0], version)

    def test_mig004_integrity_and_orphan_preflight_are_zero_write(self):
        for broken in ('check', 'foreign_key'):
            repo = self.open(':memory:')
            parent = self.reviewed(repo)
            child = repo.memory.promote(parent.id, Layer.SEMANTIC)
            if broken == 'check':
                repo._conn.execute('PRAGMA ignore_check_constraints=ON')
                with repo._conn:
                    repo._conn.execute('UPDATE memories SET confidence=2 WHERE id=?', (child.id,))
                repo._conn.execute('PRAGMA ignore_check_constraints=OFF')
            else:
                repo._conn.execute('PRAGMA foreign_keys=OFF')
                with repo._conn:
                    repo._conn.execute("UPDATE memories SET parent_id='absent' WHERE id=?", (child.id,))
                repo._conn.execute('PRAGMA foreign_keys=ON')
            before = snapshot(repo._conn), repo._conn.total_changes
            trace = []
            repo._conn.set_trace_callback(trace.append)
            with self.assertRaisesRegex(ValueError, 'integrity'):
                repo.migrate(3)
            repo._conn.set_trace_callback(None)
            self.assertEqual((snapshot(repo._conn), repo._conn.total_changes), before)
            self.assertFalse(any(s.startswith(('BEGIN', 'CREATE', 'INSERT', 'UPDATE')) for s in trace))

    def test_foreign_key_preflight_rejects_bad_workflow_source_with_enforcement_on_or_off(self):
        for version in (1, 2):
            for foreign_keys in (0, 1):
                with self.subTest(version=version, foreign_keys=foreign_keys):
                    repo = self.open(':memory:')
                    self.seed(repo)
                    if version == 2:
                        repo.migrate(2)
                    repo._conn.execute('PRAGMA foreign_keys=OFF')
                    with repo._conn:
                        repo._conn.execute("UPDATE graph_nodes SET task_id='absent-task'")
                    repo._conn.execute(f'PRAGMA foreign_keys={foreign_keys}')
                    self.assert_zero_write(repo, lambda: repo.migrate(3), ValueError)
                    self.assertEqual(repo._conn.execute('PRAGMA foreign_keys').fetchone()[0], foreign_keys)

    def test_mig003_failure_at_each_rebuild_backfill_version_and_commit_rolls_back(self):
        # SQLite authorizer denial is a real execution failure, unlike a trace
        # callback exception (which sqlite3 swallows). Each source is valid.
        points = (
            (sqlite3.SQLITE_CREATE_TABLE, 'memories_v3', None),
            (sqlite3.SQLITE_INSERT, 'memories_v3', None),
            (sqlite3.SQLITE_DROP_TABLE, 'memories', None),
            (sqlite3.SQLITE_ALTER_TABLE, 'main', 'memories_v3'),
            (sqlite3.SQLITE_CREATE_INDEX, 'memory_lookup', None),
            (sqlite3.SQLITE_CREATE_TABLE, 'memory_meta', None),
            (sqlite3.SQLITE_CREATE_TABLE, 'memory_deletions', None),
            (sqlite3.SQLITE_CREATE_INDEX, 'memory_relation_right', None),
            (sqlite3.SQLITE_INSERT, 'memory_collection', None),
            (sqlite3.SQLITE_INSERT, 'memory_meta', None),
            (sqlite3.SQLITE_INSERT, 'memory_assessments', None),
            (sqlite3.SQLITE_PRAGMA, 'user_version', '3'),
            (sqlite3.SQLITE_TRANSACTION, 'COMMIT', None),
        )
        for version, foreign_keys in ((v, fk) for v in (1, 2) for fk in (0, 1)):
            for action, first, second in points:
                with self.subTest(version=version, foreign_keys=foreign_keys, first=first, second=second):
                    repo = self.open(':memory:')
                    self.seed(repo)
                    if version == 2:
                        repo.migrate()
                    repo._conn.execute(f'PRAGMA foreign_keys={foreign_keys}')
                    before = snapshot(repo._conn)
                    def deny(code, arg1, arg2, database, source):
                        if code == action and arg1 == first and (second is None or arg2 == second):
                            return sqlite3.SQLITE_DENY
                        return sqlite3.SQLITE_OK
                    repo._conn.set_authorizer(deny)
                    try:
                        with self.assertRaises(sqlite3.DatabaseError):
                            repo.migrate(3)
                    finally:
                        repo._conn.set_authorizer(None)
                    self.assertEqual(snapshot(repo._conn), before)
                    self.assert_integrity(repo, foreign_keys)
                    repo.migrate(3)
                    self.assert_integrity(repo, foreign_keys)

    def test_mig004_process_exit_leaves_complete_original_database(self):
        script = '''
import os, sys
from forgemind.storage.sqlite import SqliteTaskRepository
r = SqliteTaskRepository(sys.argv[1])
def stop(statement):
    if statement.lstrip().startswith(sys.argv[2]):
        os._exit(74)
r._conn.set_trace_callback(stop)
r.migrate(3)
'''
        for index, marker in enumerate((
            'DROP TABLE memories', 'ALTER TABLE memories_v3', 'CREATE TABLE memory_meta',
            'INSERT INTO memory_assessments', 'PRAGMA user_version=3', 'COMMIT',
        )):
            with self.subTest(marker=marker):
                path = self.path.with_name(f'interrupt-{index}.db')
                repo = self.open(path)
                self.seed(repo)
                before = snapshot(repo._conn)
                repo.close()
                result = subprocess.run([sys.executable, '-c', script, str(path), marker],
                                        capture_output=True, text=True, timeout=10)
                self.assertEqual(result.returncode, 74, result.stderr)
                reopened = self.open(path)
                self.assertEqual(snapshot(reopened._conn), before)
                self.assert_integrity(reopened)
                reopened.migrate(3)
                self.assert_integrity(reopened)

    def test_mig007_consistent_prewrite_backup_restores_original_v1(self):
        repo = self.open()
        self.seed(repo)
        before = snapshot(repo._conn)
        backup_path = self.path.with_name('before.sqlite')
        with closing(sqlite3.connect(backup_path)) as backup:
            repo._conn.backup(backup)
            self.assertEqual(backup.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
        repo.migrate(3)
        self.assertEqual(snapshot(repo._conn)[2]['memories'], before[2]['memories'])
        repo.close()
        # Use the backup API again, with every repository handle closed. No
        # raw main-file copy in WAL mode, and no production rollback API.
        with closing(sqlite3.connect(backup_path)) as backup, closing(sqlite3.connect(self.path)) as target:
            backup.backup(target)
        restored = self.open()
        self.assertEqual(snapshot(restored._conn), before)
        self.assert_integrity(restored)


class V3WritesTests(SchemaFixture):
    def test_remember_verify_promote_have_complete_sidecars_and_generation(self):
        for path in (':memory:', self.path):
            with self.subTest(database=str(path)):
                repo = self.open(path)
                # Keep a store reference across migration: schema detection
                # cannot rely on reconstructing repo.memory.
                store = repo.memory
                repo.migrate(3)
                generation = lambda: repo._conn.execute(
                    'SELECT generation FROM memory_collection'
                ).fetchone()[0]
                self.assertEqual(generation(), 0)
                first = self.stage(repo)
                self.assertEqual(generation(), 1)
                meta = dict(repo._conn.execute('SELECT * FROM memory_meta').fetchone())
                self.assertEqual(meta['content_digest'], digest(first.content))
                self.assertEqual((meta['state'], meta['purge_after'], meta['source_class'], meta['policy_version']),
                                 ('active', first.expires_at, 'legacy/unbound', 'legacy-v1'))
                self.assertEqual(self.stage(repo), first)
                self.assertEqual(generation(), 1)
                self.assertEqual(repo._conn.execute('SELECT count(*) FROM memory_meta').fetchone()[0], 1)
                reviewed = store.verify(first.id, verifier='reviewer', evidence='test evidence', confidence=0.8)
                self.assertEqual(generation(), 2)
                assessment = dict(repo._conn.execute('SELECT * FROM memory_assessments').fetchone())
                self.assertEqual(assessment, dict(
                    memory_id=first.id, content_digest=digest(first.content), principal_id='reviewer',
                    author_principal_id='author', evidence_digest=digest('test evidence'),
                    evidence_kind='legacy', principal_binding='legacy_unbound',
                    verifier_profile=None, assessed_at=self.clock.wall(),
                ))
                self.assert_zero_write(repo, lambda: store.verify(
                    first.id, verifier='reviewer', evidence='test evidence', confidence=0.8,
                ), ValueError)
                child = store.promote(first.id, Layer.SEMANTIC, ttl=100)
                self.assertEqual(generation(), 3)
                copied = dict(repo._conn.execute(
                    'SELECT * FROM memory_assessments WHERE memory_id=?', (child.id,),
                ).fetchone())
                self.assertEqual(copied, dict(assessment, memory_id=child.id))
                child_meta = dict(repo._conn.execute(
                    'SELECT * FROM memory_meta WHERE memory_id=?', (child.id,),
                ).fetchone())
                self.assertEqual(child_meta['purge_after'], child.expires_at)
                self.assertEqual(child_meta['content_digest'], meta['content_digest'])
                self.assertEqual(store.promote(first.id, Layer.SEMANTIC, ttl=200), child)
                self.assertEqual(generation(), 3)
                self.assertEqual(store.get(first.id), reviewed)
                self.assert_integrity(repo)

    def test_v1_and_v2_writes_still_work_without_sidecars(self):
        for version in (1, 2):
            repo = self.open(':memory:')
            if version == 2:
                repo.migrate()
            parent = self.reviewed(repo)
            child = repo.memory.promote(parent.id, Layer.SEMANTIC)
            self.assertEqual(repo.memory.get(child.id), child)
            self.assertEqual(len(repo.memory.search('sqlite')), 1)
            self.assertIsNone(repo._conn.execute(
                "SELECT name FROM sqlite_master WHERE name='memory_meta'",
            ).fetchone())
            self.assertTrue(list(repo._conn.execute('PRAGMA foreign_key_list(memories)')))

    def test_existing_store_observes_another_connections_migration(self):
        first = self.open()
        second = self.open()
        first.migrate(3)
        item = self.stage(second)
        self.assertEqual(first.memory.get(item.id), item)
        self.assertEqual(first._conn.execute('SELECT generation FROM memory_collection').fetchone()[0], 1)
        self.assertEqual(second._conn.execute(
            'SELECT content_digest FROM memory_meta WHERE memory_id=?', (item.id,),
        ).fetchone()[0], digest(item.content))

    def test_sidecar_failure_rolls_back_each_legacy_write(self):
        for operation, denied in (('remember', 'memory_meta'),
                                  ('verify', 'memory_assessments'),
                                  ('promote', 'memory_assessments')):
            with self.subTest(operation=operation):
                repo = self.open(':memory:')
                repo.migrate(3)
                if operation == 'remember':
                    action = lambda: self.stage(repo)
                elif operation == 'verify':
                    item = self.stage(repo)
                    action = lambda: repo.memory.verify(
                        item.id, verifier='reviewer', evidence='proof', confidence=1,
                    )
                else:
                    item = self.reviewed(repo)
                    action = lambda: repo.memory.promote(item.id, Layer.SEMANTIC)
                before = snapshot(repo._conn)
                def deny(code, arg1, arg2, database, source):
                    return (sqlite3.SQLITE_DENY if code == sqlite3.SQLITE_INSERT and arg1 == denied
                            else sqlite3.SQLITE_OK)
                repo._conn.set_authorizer(deny)
                try:
                    with self.assertRaises(sqlite3.DatabaseError):
                        action()
                finally:
                    repo._conn.set_authorizer(None)
                self.assertEqual(snapshot(repo._conn), before)
                self.assert_integrity(repo)

    def test_missing_parent_assessment_rejects_promotion_atomically(self):
        repo = self.open(':memory:')
        repo.migrate(3)
        parent = self.reviewed(repo)
        with repo._conn:
            repo._conn.execute('DELETE FROM memory_assessments WHERE memory_id=?', (parent.id,))
        before = snapshot(repo._conn)
        with self.assertRaisesRegex(ValueError, 'assessment'):
            repo.memory.promote(parent.id, Layer.SEMANTIC)
        self.assertEqual(snapshot(repo._conn), before)


class LifecycleFixture(SchemaFixture):
    def setUp(self):
        super().setUp()
        self.repo = self.open()
        self.repo.migrate(3)
        self.core = MemoryDeletionCore(self.repo, clock=self.clock)

    def generation(self):
        return self.repo._conn.execute('SELECT generation FROM memory_collection').fetchone()[0]

    def bulk_working(self, count, *, prefix='due', expiry=99):
        # Large bounded-operation fixtures use raw executemany deliberately;
        # these are fixture writes, not a supported generation-aware API.
        ids = tuple(f'{prefix}-{i:04d}' for i in range(count))
        rows = ((i, 'working', i, 'bulk SQLite fixture', 'author', 'fixture', 0,
                 expiry, None, None, None, 0, None) for i in ids)
        with self.repo._conn:
            self.repo._conn.executemany('INSERT INTO memories VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)', rows)
            self.repo._conn.executemany(
                "INSERT INTO memory_meta VALUES (?,?,0,'active','legacy/unbound','legacy-v1',?,NULL,NULL,0)",
                ((i, digest('bulk SQLite fixture'), expiry) for i in ids),
            )
        return ids

    def bulk_children(self, parent_id, count):
        ids = tuple(f'child-{i:04d}' for i in range(count))
        with self.repo._conn:
            self.repo._conn.executemany(
                'INSERT INTO memories VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)',
                ((i, 'semantic', i, 'bulk child', 'author', 'fixture', 0, None,
                  'reviewer', 'proof', 0, 1, parent_id) for i in ids),
            )
            self.repo._conn.executemany(
                "INSERT INTO memory_meta VALUES (?,?,0,'active','legacy/unbound','legacy-v1',NULL,NULL,NULL,0)",
                ((i, digest('bulk child')) for i in ids),
            )
            self.repo._conn.executemany(
                "INSERT INTO memory_assessments VALUES (?,?,'reviewer','author',?,'legacy','legacy_unbound',NULL,0)",
                ((i, digest('bulk child'), digest('proof')) for i in ids),
            )
        return ids

    def family(self):
        parent = self.reviewed(self.repo)
        children = tuple(self.repo.memory.promote(parent.id, layer) for layer in (
            Layer.EPISODIC, Layer.SEMANTIC, Layer.PROCEDURAL,
        ))
        return parent, children


class VisibilityTests(LifecycleFixture):
    def test_each_longterm_layer_hides_nonactive_rows_in_all_legacy_entrypoints(self):
        for layer in (Layer.EPISODIC, Layer.SEMANTIC, Layer.PROCEDURAL):
            parent = self.reviewed(self.repo, key=layer.value)
            child = self.repo.memory.promote(parent.id, layer)
            for state in ('quarantined', 'superseded', 'tombstoned'):
                with self.subTest(layer=layer.value, state=state):
                    with self.repo._conn:
                        self.repo._conn.execute(
                            'UPDATE memory_meta SET state=? WHERE memory_id=?', (state, child.id),
                        )
                    for action in (
                        lambda: self.repo.memory.get(child.id),
                        lambda: self.repo.memory.verify(child.id, verifier='other', evidence='proof', confidence=1),
                        lambda: self.repo.memory.promote(child.id, Layer.SEMANTIC),
                    ):
                        self.assert_zero_write(self.repo, action, KeyError)
                    self.assertEqual(self.repo.memory.search('sqlite', layer=layer), [])

    def test_remember_same_key_after_tombstone_inserts_fresh_unverified_row(self):
        for content in ('SQLite café exact text', 'changed synthetic text'):
            with self.subTest(content=content):
                parent = self.reviewed(self.repo, key=content)
                self.core.delete(self.core.deletion_plan([parent.id]),
                                 request_id=parent.id, mode='tombstone')
                old = tuple(self.repo._conn.execute(
                    'SELECT * FROM memory_meta WHERE memory_id=?', (parent.id,),
                ).fetchone())
                generation = self.generation()
                replacement = self.stage(self.repo, key=parent.key, content=content)
                self.assertNotEqual(replacement.id, parent.id)
                self.assertFalse(replacement.verified)
                self.assertEqual(self.generation(), generation + 1)
                self.assertEqual(self.repo.memory.get(replacement.id), replacement)
                with self.assertRaises(KeyError):
                    self.repo.memory.get(parent.id)
                self.assertEqual(tuple(self.repo._conn.execute(
                    'SELECT * FROM memory_meta WHERE memory_id=?', (parent.id,),
                ).fetchone()), old)
                self.assertIsNone(self.repo._conn.execute(
                    'SELECT * FROM memory_assessments WHERE memory_id=?', (replacement.id,),
                ).fetchone())
                self.assertIsNotNone(self.repo._conn.execute(
                    'SELECT * FROM memory_assessments WHERE memory_id=?', (parent.id,),
                ).fetchone())

    def test_expired_quarantined_restore_keeps_quarantine_and_original_expiry(self):
        repo = self.open(':memory:')
        _, _, _, expired = self.seed(repo)
        with repo._conn:
            repo._conn.execute("UPDATE memories SET expires_at=105 WHERE id='nfc-child'")
        repo.migrate(3)
        core = MemoryDeletionCore(repo, clock=self.clock)
        core.delete(core.deletion_plan(['nfc-child']), request_id='expired-quarantine', mode='tombstone')
        self.clock.advance(4)
        self.assertEqual(core.restore(['nfc-child']), 1)
        self.assertEqual(tuple(repo._conn.execute(
            "SELECT state,deleted_at,purge_after FROM memory_meta WHERE memory_id='nfc-child'",
        ).fetchone()), ('quarantined', None, 105))
        with self.assertRaises(KeyError):
            repo.memory.get('nfc-child')
        self.assertEqual(repo.memory.search('raw'), [])
        self.assertEqual(set(core.sweep().purged_ids), {expired.id, 'nfc-child'})
        self.assert_integrity(repo)

    def test_quarantine_superseded_and_missing_meta_are_invisible(self):
        for state in ('quarantined', 'superseded', 'missing'):
            with self.subTest(state=state):
                item = self.stage(self.repo, state)
                with self.repo._conn:
                    if state == 'missing':
                        self.repo._conn.execute('DELETE FROM memory_meta WHERE memory_id=?', (item.id,))
                    else:
                        self.repo._conn.execute('UPDATE memory_meta SET state=? WHERE memory_id=?', (state, item.id))
                for action in (
                    lambda: self.repo.memory.get(item.id),
                    lambda: self.repo.memory.verify(item.id, verifier='reviewer', evidence='proof', confidence=1),
                    lambda: self.repo.memory.promote(item.id, Layer.SEMANTIC),
                ):
                    self.assert_zero_write(self.repo, action, KeyError)
                self.assertNotIn(item.id, [m.memory.id for m in self.repo.memory.search('sqlite', layer=Layer.WORKING)])

    def test_migrated_quarantined_longterm_get_and_search_hide(self):
        repo = self.open(':memory:')
        self.seed(repo)
        repo.migrate(3)
        for memory_id in ('nfc-child', 'fold-child'):
            with self.assertRaises(KeyError):
                repo.memory.get(memory_id)
        self.assertEqual(repo.memory.search('raw'), [])
        self.assertEqual(len(repo.memory.search('sqlite')), 1)

    def test_restore_rechecks_migrated_longterm_identity_independence(self):
        for version in (1, 2):
            with self.subTest(source_version=version):
                repo = self.open(':memory:')
                self.seed(repo)
                if version == 2:
                    repo.migrate(2)
                repo.migrate(3)
                core = MemoryDeletionCore(repo, clock=self.clock)
                ids = ('nfc-child', 'fold-child')
                canonical = tuple(tuple(row) for row in repo._conn.execute(
                    'SELECT * FROM memories ORDER BY id'
                ))
                assessments = tuple(tuple(row) for row in repo._conn.execute(
                    'SELECT * FROM memory_assessments ORDER BY memory_id'
                ))
                plan = core.deletion_plan(ids)
                core.delete(plan, request_id='quarantine-restore', mode='tombstone')
                self.assertEqual(core.restore(ids), 2)
                for memory_id in ids:
                    with self.assertRaises(KeyError):
                        repo.memory.get(memory_id)
                    for action in (
                        lambda: repo.memory.verify(memory_id, verifier='other', evidence='proof', confidence=1),
                        lambda: repo.memory.promote(memory_id, Layer.PROCEDURAL),
                    ):
                        self.assert_zero_write(repo, action, KeyError)
                    meta = repo._conn.execute(
                        'SELECT state,deleted_at,purge_after FROM memory_meta WHERE memory_id=?',
                        (memory_id,),
                    ).fetchone()
                    self.assertEqual(tuple(meta), ('quarantined', None, None))
                self.assertEqual(repo.memory.search('raw'), [])
                self.assertEqual(tuple(tuple(row) for row in repo._conn.execute(
                    'SELECT * FROM memories ORDER BY id'
                )), canonical)
                self.assertEqual(tuple(tuple(row) for row in repo._conn.execute(
                    'SELECT * FROM memory_assessments ORDER BY memory_id'
                )), assessments)

    def test_tombstone_immediately_hides_all_legacy_methods_and_restore_recovers(self):
        parent, children = self.family()
        plan = self.core.deletion_plan([parent.id])
        before = {row['id']: tuple(row) for row in self.repo._conn.execute('SELECT * FROM memories')}
        generation = self.generation()
        receipt = self.core.delete(plan, request_id='tombstone', mode='tombstone')
        self.assertEqual((receipt.deleted_at, receipt.purge_after, receipt.purge_completed_at),
                         (100, 86500, None))
        self.assertTrue(receipt.external_copies_possible)
        self.assertEqual(receipt.generation, generation + 1)
        for memory_id in plan.memory_ids:
            meta = dict(self.repo._conn.execute(
                'SELECT * FROM memory_meta WHERE memory_id=?', (memory_id,),
            ).fetchone())
            self.assertEqual((meta['state'], meta['deleted_at'], meta['purge_after']),
                             ('tombstoned', 100, 86500))
            self.assertEqual(tuple(self.repo._conn.execute(
                'SELECT * FROM memories WHERE id=?', (memory_id,),
            ).fetchone()), before[memory_id])
            for action in (
                lambda: self.repo.memory.get(memory_id),
                lambda: self.repo.memory.verify(memory_id, verifier='other', evidence='proof', confidence=1),
                lambda: self.repo.memory.promote(memory_id, Layer.SEMANTIC),
            ):
                self.assert_zero_write(self.repo, action, KeyError)
        self.assertEqual(self.repo.memory.search('sqlite'), [])
        self.assertEqual(self.repo.memory.search('sqlite', layer=Layer.WORKING), [])
        self.assertEqual(self.core.restore(plan.memory_ids), 4)
        self.assertEqual(self.generation(), generation + 2)
        self.assertEqual(len(self.repo.memory.search('sqlite')), 3)
        self.assertEqual(self.repo.memory.get(parent.id), parent)
        for memory_id in plan.memory_ids:
            meta = self.repo._conn.execute(
                'SELECT state,deleted_at,purge_after FROM memory_meta WHERE memory_id=?', (memory_id,),
            ).fetchone()
            self.assertEqual(tuple(meta), ('active', None, before[memory_id][7]))
        self.assertEqual(self.core.delete(plan, request_id='tombstone', mode='tombstone'), receipt)
        self.assertEqual(len(self.repo.memory.search('sqlite')), 3)

    def test_expiry_remains_exclusive_before_physical_sweep(self):
        item = self.stage(self.repo, ttl=1)
        self.clock.advance(1)
        with self.assertRaises(KeyError):
            self.repo.memory.get(item.id)
        self.assertEqual(self.repo.memory.search('sqlite', layer=Layer.WORKING), [])
        self.assertIsNotNone(self.repo._conn.execute('SELECT id FROM memories WHERE id=?', (item.id,)).fetchone())
        self.assertEqual(self.core.sweep().purged_ids, (item.id,))

    def test_search_scoring_sorting_and_replay_semantics_are_preserved(self):
        parents = []
        for key, confidence in (('a', 0.5), ('b', 1), ('Straße', 0.2)):
            parent = self.stage(self.repo, key, 'Straße, Straße!')
            self.repo.memory.verify(parent.id, verifier='reviewer', evidence='proof', confidence=confidence)
            parents.append(parent)
            self.repo.memory.promote(parent.id, Layer.SEMANTIC)
        self.assertEqual([(m.memory.key, m.score) for m in self.repo.memory.search('STRASSE strasse', limit=2)],
                         [('strasse', 3.1), ('b', 1.5)])
        with self.assertRaises(MemoryConflict):
            self.stage(self.repo, 'a', 'changed')
        plan = self.core.deletion_plan([parents[0].id])
        self.core.delete(plan, request_id='old-a', mode='tombstone')
        replacement = self.stage(self.repo, 'a', 'changed')
        self.assertNotEqual(replacement.id, parents[0].id)

    def test_sec007_bound_repository_and_already_returned_object_limit(self):
        other = self.open(':memory:')
        other.migrate(3)
        sentinel = self.reviewed(other, key='boundary-only', content='boundary sentinel')
        child = other.memory.promote(sentinel.id, Layer.SEMANTIC)
        self.assertEqual(self.repo.memory.search('sentinel'), [])
        with self.assertRaises(KeyError):
            self.core.deletion_plan([child.id])
        core = MemoryDeletionCore(other, clock=self.clock)
        old_object = other.memory.get(child.id)
        core.delete(core.deletion_plan([sentinel.id]), request_id='erase-boundary', mode='erase')
        self.assertEqual(other.memory.search('sentinel'), [])
        with self.assertRaises(KeyError):
            other.memory.get(child.id)
        self.assertEqual(old_object.content, 'boundary sentinel')
        self.assertEqual(self.repo._conn.execute('SELECT count(*) FROM memory_deletions').fetchone()[0], 0)


class DeletionTests(LifecycleFixture):
    def test_receipt_reason_is_bounded_at_largest_sqlite_integer_generation(self):
        item = self.reviewed(self.repo, key='synthetic-private-key')
        with self.repo._conn:
            self.repo._conn.execute('UPDATE memory_collection SET generation=?', (2**63 - 2,))
        plan = self.core.deletion_plan([item.id])
        receipt = self.core.delete(plan, request_id='opaque-request', mode='erase')
        row = dict(self.repo._conn.execute('SELECT * FROM memory_deletions').fetchone())
        self.assertEqual(set(row), {
            'request_id', 'memory_id', 'deleted_at', 'mode', 'reason_code', 'purge_completed_at',
        })
        self.assertEqual(row['reason_code'], 'host_request:generation:9223372036854775807')
        self.assertLessEqual(len(row['reason_code'].encode('utf-8')), 43)
        for value in (item.key, item.content, digest(item.content), item.author,
                      item.verifier, item.evidence, digest(item.evidence)):
            self.assertNotIn(value, repr(row))
        before = snapshot(self.repo._conn), self.repo._conn.total_changes
        self.assertEqual(self.core.delete(plan, request_id='opaque-request', mode='erase'), receipt)
        self.assertEqual((snapshot(self.repo._conn), self.repo._conn.total_changes), before)

    def test_restore_after_physical_purge_is_zero_write_and_preserves_original_receipt(self):
        item = self.stage(self.repo)
        plan = self.core.deletion_plan([item.id])
        receipt = self.core.delete(plan, request_id='purged-restore', mode='tombstone')
        self.clock.advance(86400)
        self.assertEqual(self.core.sweep().purged_ids, (item.id,))
        self.assert_zero_write(self.repo, lambda: self.core.restore([item.id]), MemoryStateConflict)
        before = snapshot(self.repo._conn), self.repo._conn.total_changes
        self.assertEqual(self.core.delete(plan, request_id='purged-restore', mode='tombstone'), receipt)
        self.assertEqual((snapshot(self.repo._conn), self.repo._conn.total_changes), before)

    def test_new_tombstone_request_cannot_extend_existing_retention(self):
        item = self.stage(self.repo)
        first = self.core.delete(self.core.deletion_plan([item.id]),
                                 request_id='first-tombstone', mode='tombstone')
        self.clock.advance(600)
        plan = self.core.deletion_plan([item.id])
        self.assert_zero_write(self.repo, lambda: self.core.delete(
            plan, request_id='retention-extension', mode='tombstone',
        ), MemoryStateConflict)
        self.assertEqual(self.repo._conn.execute(
            'SELECT purge_after FROM memory_meta WHERE memory_id=?', (item.id,),
        ).fetchone()[0], first.purge_after)

    def test_tombstoned_descendant_rejects_whole_new_tombstone_before_writes(self):
        parent, children = self.family()
        self.core.delete(self.core.deletion_plan([children[0].id]),
                         request_id='child-first', mode='tombstone')
        self.clock.advance(600)
        plan = self.core.deletion_plan([parent.id])
        self.assertEqual(len(plan.memory_ids), 4)
        self.assert_zero_write(self.repo, lambda: self.core.delete(
            plan, request_id='family-again', mode='tombstone',
        ), MemoryStateConflict)
        self.assertEqual(self.repo.memory.get(parent.id), parent)

    def test_tombstone_replay_is_unchanged_and_erase_upgrade_is_allowed(self):
        parent, children = self.family()
        plan = self.core.deletion_plan([parent.id])
        receipt = self.core.delete(plan, request_id='original-tombstone', mode='tombstone')
        self.clock.advance(600)
        self.stage(self.repo, 'unrelated-write')
        before = snapshot(self.repo._conn), self.repo._conn.total_changes
        self.assertEqual(self.core.delete(plan, request_id='original-tombstone', mode='tombstone'), receipt)
        self.assertEqual((snapshot(self.repo._conn), self.repo._conn.total_changes), before)
        upgraded = self.core.delete(self.core.deletion_plan([parent.id]),
                                    request_id='erase-upgrade', mode='erase')
        self.assertEqual(upgraded.memory_ids, receipt.memory_ids)
        self.assertEqual(upgraded.mode, 'erase')
        for memory_id in upgraded.memory_ids:
            self.assertIsNone(self.repo._conn.execute(
                'SELECT * FROM memories WHERE id=?', (memory_id,),
            ).fetchone())
        before = snapshot(self.repo._conn), self.repo._conn.total_changes
        self.assertEqual(self.core.delete(plan, request_id='original-tombstone', mode='tombstone'), receipt)
        self.assertEqual((snapshot(self.repo._conn), self.repo._conn.total_changes), before)
        self.assert_integrity(self.repo)

    def test_mem007_erase_descendants_cascades_and_leaves_unrelated_equal_text(self):
        parent, children = self.family()
        unrelated = self.reviewed(self.repo, key='unrelated', content=parent.content)
        with self.repo._conn:
            for index, child in enumerate(children):
                self.repo._conn.execute('INSERT INTO memory_relations VALUES (?,?,?,?,?,?,?)',
                                        (f'left-{index}', child.id, unrelated.id, 'duplicates', 'host', 'proof', 100))
                self.repo._conn.execute('INSERT INTO memory_relations VALUES (?,?,?,?,?,?,?)',
                                        (f'right-{index}', unrelated.id, child.id, 'contradicts', 'host', 'proof', 100))
        generation = self.generation()
        plan = self.core.deletion_plan([parent.id, parent.id])
        self.assertEqual(plan.root_ids, (parent.id,))
        self.assertEqual(plan.memory_ids, tuple(sorted((parent.id,) + tuple(c.id for c in children))))
        self.assertEqual(self.generation(), generation)
        receipt = self.core.delete(plan, request_id='erase-family', mode='erase')
        self.assertEqual(receipt.generation, generation + 1)
        self.assertEqual((receipt.deleted_at, receipt.purge_after, receipt.purge_completed_at), (100, None, 100))
        for table, column in (('memories', 'id'), ('memory_meta', 'memory_id'),
                              ('memory_assessments', 'memory_id')):
            self.assertEqual([row[0] for row in self.repo._conn.execute(f'SELECT {column} FROM {table}')],
                             [unrelated.id])
        self.assertEqual(self.repo._conn.execute('SELECT count(*) FROM memory_relations').fetchone()[0], 0)
        self.assertEqual(self.repo.memory.get(unrelated.id), unrelated)
        rows = self.repo._conn.execute('SELECT * FROM memory_deletions').fetchall()
        self.assertEqual(len(rows), 4)
        self.assertEqual(set(rows[0].keys()), {
            'request_id', 'memory_id', 'deleted_at', 'mode', 'reason_code', 'purge_completed_at',
        })
        for row in rows:
            self.assertEqual(row['reason_code'], f'host_request:generation:{generation + 1}')
            self.assertNotIn(parent.content, repr(tuple(row)))
            self.assertNotIn(digest(parent.content), repr(tuple(row)))
            self.assertNotIn('synthetic evidence', repr(tuple(row)))
            self.assertNotIn('reviewer', repr(tuple(row)))
        self.assert_integrity(self.repo)

    def test_descendants_false_keeps_children_and_historical_parent_id(self):
        parent, children = self.family()
        plan = self.core.deletion_plan([parent.id], descendants=False)
        self.assertEqual(plan.memory_ids, (parent.id,))
        self.core.delete(plan, request_id='root-only', mode='erase')
        for child in children:
            self.assertEqual(self.repo.memory.get(child.id), child)
            self.assertEqual(child.parent_id, parent.id)
        self.assertEqual(len(self.repo.memory.search('sqlite')), 3)
        self.assert_integrity(self.repo)

    def test_plan_preserves_root_order_and_sorts_transitive_closure(self):
        parent, children = self.family()
        grandchild = self.bulk_children(children[0].id, 1)[0]
        roots = [children[1].id, parent.id, children[1].id]
        generation = self.generation()
        plan = self.core.deletion_plan(roots)
        roots.clear()
        self.assertEqual(plan.root_ids, (children[1].id, parent.id))
        self.assertEqual(plan.memory_ids, tuple(sorted(
            (parent.id, grandchild) + tuple(c.id for c in children)
        )))
        self.assertEqual(self.generation(), generation)
        self.assertEqual(self.core.deletion_plan(plan.root_ids), plan)

    def test_closure_includes_expired_tombstoned_quarantined_and_superseded_rows(self):
        parent, children = self.family()
        for child, state in zip(children, ('quarantined', 'superseded', 'tombstoned')):
            with self.repo._conn:
                self.repo._conn.execute(
                    'UPDATE memory_meta SET state=? WHERE memory_id=?', (state, child.id),
                )
        self.clock.advance(1000000)
        plan = self.core.deletion_plan([parent.id])
        self.assertEqual(len(plan.memory_ids), 4)
        self.core.delete(plan, request_id='all-states', mode='erase')
        self.assertEqual(self.repo._conn.execute('SELECT count(*) FROM memories').fetchone()[0], 0)

    def test_mem007_new_descendant_and_any_unrelated_write_stale_the_plan(self):
        parent = self.reviewed(self.repo)
        first_plan = self.core.deletion_plan([parent.id])
        self.repo.memory.promote(parent.id, Layer.SEMANTIC)
        self.assert_zero_write(self.repo, lambda: self.core.delete(
            first_plan, request_id='stale-child', mode='erase',
        ), MemoryStateConflict)
        second_plan = self.core.deletion_plan([parent.id])
        self.stage(self.repo, 'unrelated')
        self.assert_zero_write(self.repo, lambda: self.core.delete(
            second_plan, request_id='stale-other', mode='erase',
        ), MemoryStateConflict)
        third_plan = self.core.deletion_plan([parent.id])
        self.repo.memory.verify(self.repo._conn.execute(
            "SELECT id FROM memories WHERE key='unrelated'"
        ).fetchone()[0], verifier='reviewer', evidence='proof', confidence=1)
        self.assert_zero_write(self.repo, lambda: self.core.delete(
            third_plan, request_id='stale-verification', mode='erase',
        ), MemoryStateConflict)

    def test_closure_is_recomputed_even_when_fixture_bypasses_generation(self):
        parent = self.reviewed(self.repo)
        plan = self.core.deletion_plan([parent.id])
        self.bulk_children(parent.id, 1)
        self.assertEqual(plan.generation, self.generation())
        self.assert_zero_write(self.repo, lambda: self.core.delete(
            plan, request_id='changed-closure', mode='erase',
        ), MemoryStateConflict)
        plan = self.core.deletion_plan([parent.id])
        forged = replace(plan, memory_ids=(parent.id,))
        self.assert_zero_write(self.repo, lambda: self.core.delete(
            forged, request_id='forged-subset', mode='erase',
        ), MemoryStateConflict)

    def test_same_generation_missing_root_is_state_conflict_at_execution(self):
        item = self.stage(self.repo)
        plan = self.core.deletion_plan([item.id])
        with self.repo._conn:
            self.repo._conn.execute('DELETE FROM memories WHERE id=?', (item.id,))
        self.assert_zero_write(self.repo, lambda: self.core.delete(
            plan, request_id='missing-root', mode='erase',
        ), MemoryStateConflict)

    def test_plan_and_restore_reject_unknown_ids_without_echoing_contents(self):
        item = self.stage(self.repo)
        self.assert_zero_write(self.repo, lambda: self.core.deletion_plan([item.id, 'unknown']), KeyError)
        with self.assertRaises(KeyError) as raised:
            self.core.deletion_plan(['unknown private text'])
        self.assertNotIn('unknown private text', str(raised.exception))
        self.assert_zero_write(self.repo, lambda: self.core.restore(['unknown']), MemoryStateConflict)
        plan = self.core.deletion_plan([item.id])
        self.core.delete(plan, request_id='erased', mode='erase')
        self.assert_zero_write(self.repo, lambda: self.core.deletion_plan([item.id]), KeyError)
        self.assert_zero_write(self.repo, lambda: self.core.restore([item.id]), MemoryStateConflict)

    def test_mem007_online_limit_accepts_1000_and_rejects_1001(self):
        parent = self.reviewed(self.repo)
        children = self.bulk_children(parent.id, 1000)
        self.assert_zero_write(self.repo, lambda: self.core.deletion_plan([parent.id]), MemoryInputError)
        with self.repo._conn:
            self.repo._conn.execute('DELETE FROM memories WHERE id=?', (children[-1],))
        plan = self.core.deletion_plan([parent.id])
        self.assertEqual(len(plan.memory_ids), 1000)
        self.core.delete(plan, request_id='limit-1000', mode='erase')
        self.assertEqual(self.repo._conn.execute('SELECT count(*) FROM memories').fetchone()[0], 0)
        self.assert_integrity(self.repo)

    def test_recursive_closure_terminates_for_cyclic_historical_lineage(self):
        parent = self.reviewed(self.repo)
        child = self.repo.memory.promote(parent.id, Layer.SEMANTIC)
        other = self.repo.memory.promote(parent.id, Layer.PROCEDURAL)
        with self.repo._conn:
            self.repo._conn.execute('UPDATE memories SET parent_id=? WHERE id=?', (other.id, child.id))
            self.repo._conn.execute('UPDATE memories SET parent_id=? WHERE id=?', (child.id, other.id))
        self.assertEqual(self.core.deletion_plan([child.id]).memory_ids, tuple(sorted((child.id, other.id))))

    def test_replay_precedes_stale_plan_checks_and_survives_restart(self):
        parent, children = self.family()
        plan = self.core.deletion_plan([parent.id])
        receipt = self.core.delete(plan, request_id='stable-replay', mode='erase')
        self.stage(self.repo, 'later-write')
        self.assertGreater(self.generation(), receipt.generation)
        before = snapshot(self.repo._conn), self.repo._conn.total_changes
        self.assertEqual(self.core.delete(plan, request_id='stable-replay', mode='erase'), receipt)
        self.assertEqual((snapshot(self.repo._conn), self.repo._conn.total_changes), before)
        self.repo.close()
        reopened = self.open()
        core = MemoryDeletionCore(reopened, clock=self.clock)
        self.assertEqual(core.delete(plan, request_id='stable-replay', mode='erase'), receipt)
        self.assertEqual(core.sweep().generation, receipt.generation + 1)

    def test_replay_conflicting_mode_or_ids_is_zero_write(self):
        first = self.stage(self.repo)
        second = self.stage(self.repo, 'other')
        plan = self.core.deletion_plan([first.id])
        self.core.delete(plan, request_id='request', mode='erase')
        self.assert_zero_write(self.repo, lambda: self.core.delete(
            plan, request_id='request', mode='tombstone',
        ), MemoryStateConflict)
        different = self.core.deletion_plan([second.id])
        self.assert_zero_write(self.repo, lambda: self.core.delete(
            different, request_id='request', mode='erase',
        ), MemoryStateConflict)

    def test_replay_compares_id_set_independently_of_root_order(self):
        first = self.stage(self.repo)
        second = self.stage(self.repo, 'other')
        plan = self.core.deletion_plan([first.id, second.id], descendants=False)
        reversed_plan = self.core.deletion_plan([second.id, first.id], descendants=True)
        receipt = self.core.delete(plan, request_id='same-set', mode='erase')
        self.assertEqual(self.core.delete(reversed_plan, request_id='same-set', mode='erase'), receipt)

    def test_tombstone_replay_after_ttl_sweep_is_original_receipt(self):
        item = self.stage(self.repo)
        plan = self.core.deletion_plan([item.id])
        receipt = self.core.delete(plan, request_id='tombstone-replay', mode='tombstone')
        self.clock.advance(86400)
        self.assertEqual(self.core.sweep().purged_ids, (item.id,))
        self.assertEqual(self.core.delete(plan, request_id='tombstone-replay', mode='tombstone'), receipt)
        self.assertIsNone(receipt.purge_completed_at)

    def test_delete_write_failure_rolls_back_payload_sidecars_generation_and_receipt(self):
        parent, children = self.family()
        plan = self.core.deletion_plan([parent.id])
        for mode in ('tombstone', 'erase'):
            with self.subTest(mode=mode):
                before = snapshot(self.repo._conn)
                def deny(code, arg1, arg2, database, source):
                    return (sqlite3.SQLITE_DENY if code == sqlite3.SQLITE_INSERT and arg1 == 'memory_deletions'
                            else sqlite3.SQLITE_OK)
                self.repo._conn.set_authorizer(deny)
                try:
                    with self.assertRaises(sqlite3.DatabaseError):
                        self.core.delete(plan, request_id='failed', mode=mode)
                finally:
                    self.repo._conn.set_authorizer(None)
                self.assertEqual(snapshot(self.repo._conn), before)
                self.assert_integrity(self.repo)

    def test_tombstone_missing_metadata_rolls_back_all_other_rows(self):
        parent, children = self.family()
        with self.repo._conn:
            self.repo._conn.execute('DELETE FROM memory_meta WHERE memory_id=?', (children[0].id,))
        plan = self.core.deletion_plan([parent.id])
        before = snapshot(self.repo._conn)
        with self.assertRaises(MemoryStateConflict):
            self.core.delete(plan, request_id='missing-meta', mode='tombstone')
        self.assertEqual(snapshot(self.repo._conn), before)

    def test_another_connections_write_invalidates_plan(self):
        item = self.stage(self.repo)
        plan = self.core.deletion_plan([item.id])
        other = self.open()
        self.stage(other, 'concurrent')
        self.assert_zero_write(self.repo, lambda: self.core.delete(
            plan, request_id='cross-connection', mode='erase',
        ), MemoryStateConflict)

    def test_two_connection_replay_does_not_duplicate_or_advance_generation(self):
        item = self.stage(self.repo)
        plan = self.core.deletion_plan([item.id])
        other = self.open()
        receipt = self.core.delete(plan, request_id='shared-request', mode='erase')
        other_core = MemoryDeletionCore(other, clock=self.clock)
        self.assertEqual(other_core.delete(plan, request_id='shared-request', mode='erase'), receipt)
        self.assertEqual(self.generation(), receipt.generation)
        self.assertEqual(self.repo._conn.execute('SELECT count(*) FROM memory_deletions').fetchone()[0], 1)

    def test_restore_is_atomic_strict_and_keeps_deletion_history(self):
        first, second = self.stage(self.repo), self.stage(self.repo, 'other')
        plan = self.core.deletion_plan([first.id])
        self.core.delete(plan, request_id='restore', mode='tombstone')
        generation = self.generation()
        for invalid in (second.id, 'unknown'):
            self.assert_zero_write(self.repo, lambda: self.core.restore([first.id, invalid]), MemoryStateConflict)
        self.assertEqual(self.core.restore([first.id, first.id]), 1)
        self.assertEqual(self.generation(), generation + 1)
        self.assertEqual(self.repo.memory.get(first.id), first)
        self.assertEqual(self.repo._conn.execute('SELECT count(*) FROM memory_deletions').fetchone()[0], 1)
        self.assert_zero_write(self.repo, lambda: self.core.restore([first.id]), MemoryStateConflict)

    def test_restore_boundary_and_expiry_are_independent(self):
        first = self.stage(self.repo, ttl=10)
        self.core.delete(self.core.deletion_plan([first.id]), request_id='short-ttl', mode='tombstone')
        self.clock.advance(20)
        self.assertEqual(self.core.restore([first.id]), 1)
        with self.assertRaises(KeyError):
            self.repo.memory.get(first.id)
        self.assertEqual(self.core.sweep().purged_ids, (first.id,))
        second = self.stage(self.repo, 'late')
        self.core.delete(self.core.deletion_plan([second.id]), request_id='late', mode='tombstone')
        self.clock.advance(86400)
        self.assert_zero_write(self.repo, lambda: self.core.restore([second.id]), MemoryStateConflict)

    def test_restore_and_sweep_both_invalidate_existing_plans(self):
        first = self.stage(self.repo)
        second = self.stage(self.repo, 'other')
        self.core.delete(self.core.deletion_plan([first.id]), request_id='restore-stale', mode='tombstone')
        plan = self.core.deletion_plan([second.id])
        self.core.restore([first.id])
        self.assert_zero_write(self.repo, lambda: self.core.delete(
            plan, request_id='stale-restored', mode='erase',
        ), MemoryStateConflict)
        self.bulk_working(1)
        plan = self.core.deletion_plan([second.id])
        self.core.sweep()
        self.assert_zero_write(self.repo, lambda: self.core.delete(
            plan, request_id='stale-sweep', mode='erase',
        ), MemoryStateConflict)


class SweepTests(LifecycleFixture):
    def test_mem006_tombstone_is_retained_for_exactly_24_hours_then_purged(self):
        parent, children = self.family()
        receipt = self.core.delete(self.core.deletion_plan([parent.id]), request_id='ttl', mode='tombstone')
        generation = self.generation()
        self.clock.advance(86399)
        self.assertEqual(self.core.sweep(), SweepReceipt((), 0, generation))
        self.assertEqual(self.repo._conn.execute('SELECT count(*) FROM memories').fetchone()[0], 4)
        self.clock.advance(1)
        swept = self.core.sweep()
        self.assertEqual(swept, SweepReceipt(receipt.memory_ids, 0, generation + 1))
        self.assertEqual(self.repo._conn.execute('SELECT count(*) FROM memories').fetchone()[0], 0)
        self.assertEqual(self.repo._conn.execute('SELECT count(*) FROM memory_assessments').fetchone()[0], 0)
        self.assertEqual(self.repo._conn.execute('SELECT count(*) FROM memory_deletions').fetchone()[0], 4)
        self.assert_integrity(self.repo)

    def test_mem008_expired_parent_purge_keeps_live_child_and_copied_assessment(self):
        parent = self.reviewed(self.repo, ttl=10)
        child = self.repo.memory.promote(parent.id, Layer.SEMANTIC)
        meta = tuple(self.repo._conn.execute('SELECT * FROM memory_meta WHERE memory_id=?', (child.id,)).fetchone())
        assessment = tuple(self.repo._conn.execute(
            'SELECT * FROM memory_assessments WHERE memory_id=?', (child.id,),
        ).fetchone())
        with self.repo._conn:
            self.repo._conn.execute("INSERT INTO tasks(id,prompt) VALUES ('task','unchanged workflow')")
        task = tuple(self.repo._conn.execute('SELECT * FROM tasks').fetchone())
        self.clock.advance(10)
        before = self.generation()
        receipt = self.core.sweep()
        self.assertEqual(receipt, SweepReceipt((parent.id,), 0, before + 1))
        self.assertEqual(self.repo.memory.get(child.id), child)
        self.assertEqual(self.repo.memory.search('sqlite')[0].memory, child)
        self.assertEqual(child.parent_id, parent.id)
        self.assertEqual(tuple(self.repo._conn.execute(
            'SELECT * FROM memory_meta WHERE memory_id=?', (child.id,),
        ).fetchone()), meta)
        self.assertEqual(tuple(self.repo._conn.execute(
            'SELECT * FROM memory_assessments WHERE memory_id=?', (child.id,),
        ).fetchone()), assessment)
        self.assertEqual(tuple(self.repo._conn.execute('SELECT * FROM tasks').fetchone()), task)
        with self.assertRaises(KeyError):
            self.repo.memory.promote(parent.id, Layer.PROCEDURAL)
        self.assertEqual(self.repo._conn.execute('SELECT count(*) FROM memory_deletions').fetchone()[0], 0)
        self.assert_integrity(self.repo)

    def test_201_due_rows_need_three_batches_and_remaining_counts_are_exact(self):
        # 201 with a limit of 100 necessarily needs 100 + 100 + 1, rather
        # than two batches; the prose requirement's arithmetic is corrected.
        ids = self.bulk_working(201)
        first = self.core.sweep(max_rows=100)
        second = self.core.sweep(max_rows=100)
        third = self.core.sweep(max_rows=100)
        self.assertEqual(first, SweepReceipt(ids[:100], 101, 1))
        self.assertEqual(second, SweepReceipt(ids[100:200], 1, 2))
        self.assertEqual(third, SweepReceipt(ids[200:], 0, 3))
        self.assertEqual(self.core.sweep(), SweepReceipt((), 0, 3))
        self.assertEqual(self.repo._conn.execute('SELECT count(*) FROM memory_deletions').fetchone()[0], 0)

    def test_sweep_orders_by_due_time_then_id_and_preserves_future_and_indefinite(self):
        self.bulk_working(2, prefix='later', expiry=100)
        self.bulk_working(2, prefix='earlier', expiry=90)
        future = self.bulk_working(1, prefix='future', expiry=101)[0]
        parent = self.reviewed(self.repo)
        indefinite = self.repo.memory.promote(parent.id, Layer.SEMANTIC)
        receipt = self.core.sweep(max_rows=3)
        self.assertEqual(receipt.purged_ids, ('earlier-0000', 'earlier-0001', 'later-0000'))
        self.assertEqual(receipt.remaining_due, 1)
        self.assertEqual(self.core.sweep().purged_ids, ('later-0001',))
        self.assertEqual(self.repo.memory.get(future).id, future)
        self.assertEqual(self.repo.memory.get(indefinite.id), indefinite)
        self.assertIsNone(self.repo._conn.execute(
            'SELECT purge_after FROM memory_meta WHERE memory_id=?', (indefinite.id,),
        ).fetchone()[0])

    def test_sweep_row_limit_accepts_both_endpoints(self):
        self.bulk_working(1001)
        self.assertEqual(len(self.core.sweep(max_rows=1).purged_ids), 1)
        receipt = self.core.sweep(max_rows=1000, max_ms=1000000)
        self.assertEqual(len(receipt.purged_ids), 1000)
        self.assertEqual(receipt.remaining_due, 0)

    def test_sweep_monotonic_budget_checked_between_rows_makes_progress(self):
        ids = self.bulk_working(3)
        class AdvancingClock(ManualClock):
            def monotonic(self):
                value = super().monotonic()
                self.advance(0.051)
                return value
        clock = AdvancingClock(100)
        core = MemoryDeletionCore(self.repo, clock=clock)
        result = core.sweep(max_rows=100, max_ms=50)
        self.assertEqual(result, SweepReceipt((ids[0],), 2, 1))
        self.assertEqual(core.sweep(max_ms=0.000001).purged_ids, (ids[1],))
        self.assertEqual(core.sweep(max_ms=0.000001).purged_ids, (ids[2],))
        ids = self.bulk_working(2, prefix='exact-budget')
        class ExactBudgetClock(ManualClock):
            def monotonic(self):
                value = super().monotonic()
                self.advance(0.05)
                return value
        core = MemoryDeletionCore(self.repo, clock=ExactBudgetClock(100))
        generation = self.generation()
        self.assertEqual(core.sweep(max_ms=50), SweepReceipt((ids[0],), 1, generation + 1))

    def test_wall_time_jump_does_not_replace_monotonic_deadline(self):
        ids = self.bulk_working(3)
        class JumpingClock(ManualClock):
            def monotonic(self):
                self.set_wall(self.wall() + 1000000)
                return super().monotonic()
        core = MemoryDeletionCore(self.repo, clock=JumpingClock(100))
        self.assertEqual(core.sweep(max_ms=1).purged_ids, ids)

    def test_sweep_releases_transaction_and_empty_sweep_does_not_advance_generation(self):
        self.bulk_working(2)
        trace = []
        self.repo._conn.set_trace_callback(trace.append)
        self.core.sweep(max_rows=1)
        self.repo._conn.set_trace_callback(None)
        self.assertEqual([sql for sql in trace if sql.startswith('BEGIN')], ['BEGIN IMMEDIATE'])
        self.assertEqual(trace.count('COMMIT'), 1)
        self.assertFalse(self.repo._conn.in_transaction)
        other = self.open()
        other_core = MemoryDeletionCore(other, clock=self.clock)
        self.assertEqual(other_core.sweep().remaining_due, 0)
        self.assertEqual(self.core.sweep().generation, 2)

    def test_restore_and_sweep_generation_failure_roll_back(self):
        item = self.stage(self.repo)
        self.core.delete(self.core.deletion_plan([item.id]), request_id='restore-rollback', mode='tombstone')
        self.bulk_working(1)
        for action in (lambda: self.core.restore([item.id]), self.core.sweep):
            before = snapshot(self.repo._conn)
            def deny(code, arg1, arg2, database, source):
                return (sqlite3.SQLITE_DENY if code == sqlite3.SQLITE_UPDATE and arg1 == 'memory_collection'
                        else sqlite3.SQLITE_OK)
            self.repo._conn.set_authorizer(deny)
            try:
                with self.assertRaises(sqlite3.DatabaseError):
                    action()
            finally:
                self.repo._conn.set_authorizer(None)
            self.assertEqual(snapshot(self.repo._conn), before)
            self.assert_integrity(self.repo)

    def test_invalid_sweep_bounds_are_zero_write(self):
        for max_rows in (True, False, 0, -1, 1001, 1.5, '100', None):
            with self.subTest(max_rows=max_rows):
                self.assert_zero_write(self.repo, lambda: self.core.sweep(max_rows=max_rows), MemoryInputError)
        for max_ms in (True, False, 0, -1, float('nan'), float('inf'), -float('inf'), '50', None, 10**500):
            with self.subTest(max_ms=repr(max_ms)):
                self.assert_zero_write(self.repo, lambda: self.core.sweep(max_ms=max_ms), MemoryInputError)


class LifecycleContractTests(LifecycleFixture):
    def test_legacy_write_and_deletion_plan_serialize_on_repository_connection_and_lock(self):
        store = self.repo.memory
        self.assertIs(self.core._conn, self.repo._conn)
        self.assertIs(store._conn, self.repo._conn)
        self.assertIs(self.core._lock, self.repo._lock)
        self.assertIs(store._lock, self.repo._lock)
        original_advance = store._advance_generation
        ready, release, attempting, completed = (threading.Event() for _ in range(4))
        written, plans, errors, pending_ids = [], [], [], []
        class ObservedLock:
            def __enter__(inner):
                attempting.set()
                self.repo._lock.acquire()
            def __exit__(inner, *args):
                self.repo._lock.release()
        self.core._lock = ObservedLock()
        def pause_before_generation():
            pending_ids.append(self.repo._conn.execute('SELECT id FROM memories').fetchone()[0])
            ready.set()
            if not release.wait(5):
                raise AssertionError('review synchronization timed out')
            original_advance()
        def write():
            try:
                written.append(self.stage(self.repo))
            except BaseException as exc:
                errors.append(exc)
        def plan():
            try:
                plans.append(self.core.deletion_plan(pending_ids))
            except BaseException as exc:
                errors.append(exc)
            finally:
                completed.set()
        writer = threading.Thread(target=write, daemon=True)
        reader = threading.Thread(target=plan, daemon=True)
        with patch.object(store, '_advance_generation', side_effect=pause_before_generation):
            writer.start()
            try:
                self.assertTrue(ready.wait(5))
                reader.start()
                self.assertTrue(attempting.wait(5))
                self.assertFalse(completed.is_set())
            finally:
                release.set()
                writer.join(5)
                if reader.ident is not None:
                    reader.join(5)
        self.assertFalse(writer.is_alive())
        self.assertFalse(reader.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(len(written), 1)
        self.assertEqual(len(plans), 1)
        self.assertEqual(plans[0].memory_ids, (written[0].id,))
        self.assertEqual(plans[0].generation, 1)
        self.assertEqual(self.generation(), 1)
        self.assert_integrity(self.repo)

    def test_fk_disabled_rejects_delete_restore_and_due_sweep_with_all_sidecars_intact(self):
        parent, children = self.family()
        child_plan = self.core.deletion_plan([children[0].id])
        self.core.delete(child_plan, request_id='before-fk-off', mode='tombstone')
        self.bulk_working(2)
        with self.repo._conn:
            self.repo._conn.execute('INSERT INTO memory_relations VALUES (?,?,?,?,?,?,?)',
                                    ('relation', parent.id, children[1].id, 'duplicates', 'host', 'proof', 100))
        plan = self.core.deletion_plan([parent.id])
        self.repo._conn.execute('PRAGMA foreign_keys=OFF')
        try:
            for action in (
                lambda: self.core.delete(plan, request_id='fk-off-tombstone', mode='tombstone'),
                lambda: self.core.delete(plan, request_id='fk-off-erase', mode='erase'),
                lambda: self.core.delete(child_plan, request_id='before-fk-off', mode='tombstone'),
                lambda: self.core.restore([children[0].id]), self.core.sweep,
            ):
                self.assert_zero_write(self.repo, action, MemoryStateConflict)
                self.assertFalse(self.repo._conn.in_transaction)
                self.assertEqual(self.repo._conn.execute('PRAGMA foreign_keys').fetchone()[0], 0)
        finally:
            self.repo._conn.execute('PRAGMA foreign_keys=ON')
        self.assertEqual(self.core.sweep().remaining_due, 0)
        self.assertEqual(self.core.restore([children[0].id]), 1)
        self.assert_integrity(self.repo)

    def test_all_lifecycle_operations_preserve_caller_transaction_and_pending_row(self):
        item = self.stage(self.repo)
        plan = self.core.deletion_plan([item.id])
        self.repo._conn.execute('BEGIN IMMEDIATE')
        self.repo._conn.execute("INSERT INTO tasks(id,prompt) VALUES ('caller','pending caller row')")
        try:
            for action in (
                lambda: self.core.deletion_plan([item.id]),
                lambda: self.core.delete(plan, request_id='nested-erase', mode='erase'),
                lambda: self.core.delete(plan, request_id='nested-tombstone', mode='tombstone'),
                lambda: self.core.restore([item.id]), self.core.sweep,
            ):
                self.assert_zero_write(self.repo, action, MemoryStateConflict)
                self.assertTrue(self.repo._conn.in_transaction)
        finally:
            self.repo._conn.rollback()
        self.assertIsNone(self.repo._conn.execute("SELECT id FROM tasks WHERE id='caller'").fetchone())
        self.assertEqual(self.repo.memory.get(item.id), item)

    def test_new_dtos_are_frozen_and_detach_mutable_inputs(self):
        item = self.stage(self.repo)
        roots = [item.id]
        plan = DeletionPlan(roots, roots, self.generation(), True)
        roots.clear()
        self.assertEqual(plan.root_ids, (item.id,))
        self.assertEqual(plan.memory_ids, (item.id,))
        receipt = self.core.delete(plan, request_id='frozen', mode='erase')
        sweep = self.core.sweep()
        for dto, field in ((plan, 'generation'), (receipt, 'mode'), (sweep, 'remaining_due')):
            with self.subTest(dto=type(dto).__name__), self.assertRaises(FrozenInstanceError):
                setattr(dto, field, getattr(dto, field))
        self.assertEqual(DeletionReceipt(**{k: v for k, v in asdict(receipt).items()
                                          if k != 'external_copies_possible'}), receipt)

    def test_id_sequences_and_descendant_flag_are_validated_without_echo(self):
        for ids in ('one', b'one', None, True, [], (), [''], [' '], ['bad\0id'],
                    ['a' * 513], [1], ['\ud800'], (str(i) for i in range(2))):
            with self.subTest(ids=repr(ids)):
                self.assert_zero_write(self.repo, lambda: self.core.deletion_plan(ids), MemoryInputError)
                self.assert_zero_write(self.repo, lambda: self.core.restore(ids), MemoryInputError)
        item = self.stage(self.repo)
        for flag in (1, 0, 'yes', None):
            self.assert_zero_write(self.repo, lambda: self.core.deletion_plan([item.id], descendants=flag), MemoryInputError)
        self.assert_zero_write(self.repo, lambda: self.core.deletion_plan(
            [f'id-{i}' for i in range(1001)],
        ), MemoryInputError)

    def test_delete_request_id_mode_and_plan_are_validated(self):
        item = self.stage(self.repo)
        plan = self.core.deletion_plan([item.id])
        for request_id in ('', ' ', 'bad\0request', 'é' * 257, None, 1, '\ud800'):
            with self.subTest(request_id=repr(request_id)):
                self.assert_zero_write(self.repo, lambda: self.core.delete(
                    plan, request_id=request_id, mode='erase',
                ), MemoryInputError)
        for mode in ('', 'delete', 'ERASE', None, True, []):
            with self.subTest(mode=repr(mode)):
                self.assert_zero_write(self.repo, lambda: self.core.delete(
                    plan, request_id='valid', mode=mode,
                ), MemoryInputError)
        self.assert_zero_write(self.repo, lambda: self.core.delete(
            object(), request_id='valid', mode='erase',
        ), MemoryInputError)

    def test_unmigrated_v1_and_v2_reject_every_lifecycle_operation(self):
        for version in (1, 2):
            repo = self.open(':memory:')
            if version == 2:
                repo.migrate()
            item = self.stage(repo)
            core = MemoryDeletionCore(repo, clock=self.clock)
            fake_plan = DeletionPlan((item.id,), (item.id,), 0, True)
            for action in (
                lambda: core.deletion_plan([item.id]),
                lambda: core.delete(fake_plan, request_id='legacy', mode='erase'),
                lambda: core.restore([item.id]), core.sweep,
            ):
                self.assert_zero_write(repo, action, UnsupportedMemorySchema)

    def test_readonly_v3_plans_work_all_mutations_and_replays_reject(self):
        item = self.stage(self.repo)
        reviewed = self.reviewed(self.repo, key='readonly-parent')
        unverified = self.stage(self.repo, key='readonly-unverified')
        plan = self.core.deletion_plan([item.id])
        readonly = self.open(read_only=True)
        core = MemoryDeletionCore(readonly, clock=self.clock)
        self.assertEqual(core.deletion_plan([item.id]), plan)
        for action in (
            lambda: core.delete(plan, request_id='readonly', mode='erase'),
            lambda: core.restore([item.id]), core.sweep,
        ):
            self.assert_zero_write(readonly, action, MemoryAuthorizationError)
        self.core.delete(plan, request_id='already-done', mode='erase')
        self.assert_zero_write(readonly, lambda: core.delete(
            plan, request_id='already-done', mode='erase',
        ), MemoryAuthorizationError)
        for action in (
            lambda: self.stage(readonly, 'readonly-write'),
            lambda: readonly.memory.verify(unverified.id, verifier='other', evidence='proof', confidence=1),
            lambda: readonly.memory.promote(reviewed.id, Layer.SEMANTIC),
        ):
            self.assert_zero_write(readonly, action, sqlite3.OperationalError)

    def test_in_memory_scope_reuses_owned_connection_and_has_full_lifecycle(self):
        repo = self.open(':memory:')
        repo.migrate(3)
        item = self.stage(repo)
        core = MemoryDeletionCore(repo, clock=self.clock)
        plan = core.deletion_plan([item.id])
        receipt = core.delete(plan, request_id='in-memory', mode='tombstone')
        self.assertEqual(core.restore([item.id]), 1)
        self.assertEqual(repo.memory.get(item.id), item)
        plan = core.deletion_plan([item.id])
        core.delete(plan, request_id='in-memory-erase', mode='erase')
        self.assertEqual(core.sweep().purged_ids, ())
        self.assertTrue(receipt.external_copies_possible)

    def test_foreign_keys_disabled_rejects_mutation_before_any_changes(self):
        item = self.stage(self.repo)
        plan = self.core.deletion_plan([item.id])
        self.repo._conn.execute('PRAGMA foreign_keys=OFF')
        for action in (lambda: self.core.delete(plan, request_id='no-fk', mode='erase'),
                       lambda: self.core.restore([item.id]), self.core.sweep):
            self.assert_zero_write(self.repo, action, MemoryStateConflict)
        self.repo._conn.execute('PRAGMA foreign_keys=ON')

    def test_existing_caller_transaction_is_not_committed_or_rolled_back(self):
        item = self.stage(self.repo)
        self.repo._conn.execute('BEGIN')
        try:
            self.assert_zero_write(self.repo, lambda: self.core.deletion_plan([item.id]), MemoryStateConflict)
            self.assertTrue(self.repo._conn.in_transaction)
        finally:
            self.repo._conn.rollback()


if __name__ == '__main__':
    unittest.main()
