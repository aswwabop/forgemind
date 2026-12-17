"""Phase 11.12: coordination DB consistent backup / restore."""

import io
import json
import os
import sqlite3
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

from forgemind.cli import main
from forgemind.coordination import (
    CoordinationError, LeaseStore, Outbox, ToolLedger,
    backup_coordination, restore_coordination)

ALL_TABLES = ("deliveries", "leases", "outbox", "outbox_tombstones",
              "subscription_tombstones", "subscriptions",
              "tool_ledger", "tool_ledger_tombstones")


class BackupCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "coord.db")
        self.bak = os.path.join(self.tmp.name, "backup.db")
        self.dst = os.path.join(self.tmp.name, "restored.db")
        self.pre = os.path.join(self.tmp.name, "pre.db")

    def tearDown(self):
        self.tmp.cleanup()

    def seed(self, path=None):
        path = path or self.db
        leases, outbox, ledger = (LeaseStore(path), Outbox(path),
                                  ToolLedger(path))
        try:
            leases.acquire("res", "owner-a", 3600)
            outbox.subscribe("s")
            outbox.append("e1", "top", {"secret": "payload"})
            outbox.append("e2", "top", None)
            outbox.poll("s")
            outbox.ack("s", 1)
            ledger.reserve("k1", "tool", 5, 100)
            ledger.mark_unknown("k1")
            ledger.reserve("k2", "tool", 3, 100)
            ledger.settle("k2")
        finally:
            leases.close(); outbox.close(); ledger.close()

    def code_of(self, fn, *args, **kwargs):
        with self.assertRaises(CoordinationError) as ctx:
            fn(*args, **kwargs)
        return ctx.exception.code

    def leftovers(self):
        return sorted(n for n in os.listdir(self.tmp.name)
                      if n.startswith(".forgemind-"))


class TestBackup(BackupCase):
    def test_backup_snapshot_contents_tables_and_mode(self):
        self.seed()
        result = backup_coordination(self.db, self.bak)
        self.assertEqual(result.tables, ALL_TABLES)
        self.assertEqual(result.size_bytes, os.path.getsize(self.bak))
        self.assertEqual(os.stat(self.bak).st_mode & 0o777, 0o600)
        self.assertEqual(self.leftovers(), [])
        # Later source writes are not in the snapshot.
        outbox = Outbox(self.db)
        outbox.append("e3", "top", None)
        outbox.close()
        leases, outbox, ledger = (LeaseStore(self.bak), Outbox(self.bak),
                                  ToolLedger(self.bak))
        try:
            self.assertEqual(leases.current("res").owner, "owner-a")
            self.assertEqual([e.event_id for e in outbox.poll("s")],
                             ["e2"])
            self.assertEqual([r.key for r in ledger.list_unknown()],
                             ["k1"])
            self.assertEqual(ledger.usage("tool"), 8)
        finally:
            leases.close(); outbox.close(); ledger.close()

    def test_backup_of_live_wal_db_with_open_stores(self):
        leases, outbox = LeaseStore(self.db), Outbox(self.db)
        try:
            outbox.subscribe("s")
            outbox.append("e1", "top", None)  # committed, WAL-resident
            result = backup_coordination(self.db, self.bak)
            self.assertIn("outbox", result.tables)
        finally:
            leases.close(); outbox.close()
        check = Outbox(self.bak)
        try:
            self.assertEqual([e.event_id for e in check.poll("s")],
                             ["e1"])
        finally:
            check.close()

    def test_backup_subset_schemas(self):
        leases = LeaseStore(self.db)
        leases.acquire("res", "owner-a", 60)
        leases.close()
        self.assertEqual(backup_coordination(self.db, self.bak).tables,
                         ("leases",))

    def test_backup_refuses_existing_and_colliding_destinations(self):
        self.seed()
        with open(self.bak, "w") as fh:
            fh.write("keep me")
        self.assertEqual(
            self.code_of(backup_coordination, self.db, self.bak),
            "backup_destination_exists")
        with open(self.bak) as fh:
            self.assertEqual(fh.read(), "keep me")
        self.assertEqual(
            self.code_of(backup_coordination, self.db, self.db),
            "backup_destination_exists")
        # Destination naming a live sidecar is refused even when the
        # sidecar does not currently exist.
        for suffix in ("-wal", "-shm", "-journal"):
            target = self.db + suffix
            if os.path.exists(target):
                os.unlink(target)
            self.assertEqual(
                self.code_of(backup_coordination, self.db, target),
                "invalid_destination")
            self.assertFalse(os.path.exists(target))
        missing_parent = os.path.join(self.tmp.name, "nope", "b.db")
        self.assertEqual(
            self.code_of(backup_coordination, self.db, missing_parent),
            "backup_destination_unavailable")
        # Orphan sidecars beside a fresh destination refuse the backup.
        with open(self.bak + "-wal", "w"):
            pass
        os.unlink(self.bak)
        self.assertEqual(
            self.code_of(backup_coordination, self.db, self.bak),
            "destination_sidecars_present")
        self.assertFalse(os.path.exists(self.bak))

    def test_backup_missing_or_invalid_source_creates_nothing(self):
        self.assertEqual(
            self.code_of(backup_coordination,
                         os.path.join(self.tmp.name, "missing.db"),
                         self.bak),
            "coordination_db_missing")
        self.assertFalse(os.path.exists(self.bak))
        for name, content, code in (
                ("empty.db", b"", "incompatible_schema"),
                ("text.db", b"not a database at all",
                 "integrity_check_failed")):
            path = os.path.join(self.tmp.name, name)
            with open(path, "wb") as fh:
                fh.write(content)
            self.assertEqual(
                self.code_of(backup_coordination, path, self.bak), code)
            self.assertFalse(os.path.exists(self.bak))
        other = os.path.join(self.tmp.name, "other.db")
        conn = sqlite3.connect(other)
        conn.execute("CREATE TABLE tasks(id INTEGER PRIMARY KEY)")
        conn.commit(); conn.close()
        self.assertEqual(
            self.code_of(backup_coordination, other, self.bak),
            "incompatible_schema")
        self.assertFalse(os.path.exists(self.bak))
        self.assertEqual(self.leftovers(), [])

    def test_backup_incompatible_schema_variants(self):
        variants = {
            "extra_table": "CREATE TABLE extra(x INTEGER)",
            "extra_column": "ALTER TABLE leases ADD COLUMN note TEXT",
            "view": "CREATE VIEW v AS SELECT * FROM leases",
            "trigger": ("CREATE TRIGGER t AFTER INSERT ON leases "
                        "BEGIN SELECT 1; END"),
            "extra_index": "CREATE INDEX i ON leases(owner)",
            "partial_group": "DROP TABLE deliveries",
        }
        for name, ddl in variants.items():
            with self.subTest(name=name):
                path = os.path.join(self.tmp.name, f"{name}.db")
                self.seed(path)
                conn = sqlite3.connect(path)
                conn.execute(ddl)
                conn.commit(); conn.close()
                self.assertEqual(
                    self.code_of(backup_coordination, path, self.bak),
                    "incompatible_schema")
                self.assertFalse(os.path.exists(self.bak))
        # Wrong column type / missing column, hand-built.
        path = os.path.join(self.tmp.name, "wrongtype.db")
        conn = sqlite3.connect(path)
        conn.execute("CREATE TABLE leases(resource TEXT PRIMARY KEY,"
                     " owner TEXT, token TEXT NOT NULL,"
                     " expires_at REAL NOT NULL)")
        conn.commit(); conn.close()
        self.assertEqual(
            self.code_of(backup_coordination, path, self.bak),
            "incompatible_schema")

    def test_backup_corrupt_source_integrity_failure(self):
        self.seed()
        with open(self.db, "r+b") as fh:
            data = fh.read()
            fh.seek(0)
            fh.write(data[:len(data) // 3])  # truncated database
            fh.truncate()
        self.assertEqual(
            self.code_of(backup_coordination, self.db, self.bak),
            "integrity_check_failed")
        self.assertFalse(os.path.exists(self.bak))
        self.assertEqual(self.leftovers(), [])

    def test_backup_data_invariant_violations_refused(self):
        for name, sql in (
                ("token0", "UPDATE leases SET token=0"),
                ("badstate", "UPDATE tool_ledger SET state='bogus'"),
                ("textpayload",
                 "UPDATE outbox SET payload='not-a-blob'"),
                ("badflag", "UPDATE deliveries SET dead=7")):
            with self.subTest(name=name):
                path = os.path.join(self.tmp.name, f"{name}.db")
                self.seed(path)
                conn = sqlite3.connect(path)
                conn.execute(sql)
                conn.commit(); conn.close()
                self.assertEqual(
                    self.code_of(backup_coordination, path, self.bak),
                    "integrity_check_failed")
                self.assertFalse(os.path.exists(self.bak))

    def test_backup_hot_journal_reads_rolled_back_state(self):
        import shutil
        leases = LeaseStore(self.db)
        leases.acquire("res", "owner-a", 3600)
        leases.close()
        conn = sqlite3.connect(self.db, isolation_level=None)
        conn.execute("PRAGMA journal_mode=DELETE")
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("UPDATE leases SET owner='owner-b'")
        crash = os.path.join(self.tmp.name, "crash.db")
        shutil.copy(self.db, crash)
        shutil.copy(self.db + "-journal", crash + "-journal")
        conn.execute("ROLLBACK"); conn.close()
        backup_coordination(crash, self.bak)
        check = LeaseStore(self.bak)
        try:
            # The uncommitted owner-b write is not in the backup.
            self.assertEqual(check.current("res").owner, "owner-a")
        finally:
            check.close()

    def test_backup_legacy_schema_is_compatible(self):
        # Pre-11.11 deliveries (no requeued, no outbox tombstones)
        # and pre-11.4 ledger (no windows, no ledger tombstones).
        conn = sqlite3.connect(self.db)
        conn.executescript(
            "CREATE TABLE outbox(seq INTEGER PRIMARY KEY AUTOINCREMENT,"
            " event_id TEXT UNIQUE NOT NULL, topic TEXT NOT NULL,"
            " payload BLOB NOT NULL, digest TEXT NOT NULL);"
            "CREATE TABLE subscriptions(name TEXT PRIMARY KEY,"
            " cursor INTEGER NOT NULL DEFAULT 0);"
            "CREATE TABLE deliveries(sub TEXT NOT NULL,"
            " seq INTEGER NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,"
            " dead INTEGER NOT NULL DEFAULT 0,"
            " acked INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(sub,seq));"
            "CREATE TABLE tool_ledger(key TEXT PRIMARY KEY,"
            " tool TEXT NOT NULL, cost INTEGER NOT NULL,"
            " state TEXT NOT NULL, digest TEXT NOT NULL);")
        conn.commit(); conn.close()
        result = backup_coordination(self.db, self.bak)
        self.assertEqual(result.tables, ("deliveries", "outbox",
                                         "subscriptions", "tool_ledger"))
        restored = restore_coordination(
            self.bak, self.dst, confirm=True, quiesced=True)
        self.assertEqual(restored.tables, result.tables)
        outbox = Outbox(self.dst)  # migrates in place on open
        outbox.subscribe("s")
        outbox.append("e1", "top", None)
        self.assertEqual([e.seq for e in outbox.poll("s")], [1])
        outbox.close()

    def test_backup_publish_failure_cleans_temp_and_destination(self):
        self.seed()
        with mock.patch("forgemind.coordination.os.link",
                        side_effect=OSError("boom")):
            self.assertEqual(
                self.code_of(backup_coordination, self.db, self.bak),
                "backup_failed")
        self.assertFalse(os.path.exists(self.bak))
        self.assertEqual(self.leftovers(), [])

    def test_concurrent_backup_same_destination_single_winner(self):
        self.seed()
        outcomes = []

        def run():
            try:
                backup_coordination(self.db, self.bak)
                outcomes.append("ok")
            except CoordinationError as exc:
                outcomes.append(exc.code)

        threads = [threading.Thread(target=run) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(sorted(outcomes),
                         ["backup_destination_exists"] * 3 + ["ok"])
        self.assertEqual(self.leftovers(), [])


class TestRestore(BackupCase):
    def setUp(self):
        super().setUp()
        self.seed()
        backup_coordination(self.db, self.bak)

    def test_restore_fresh_destination_invalidates_leases(self):
        result = restore_coordination(
            self.bak, self.dst, confirm=True, quiesced=True)
        self.assertEqual(result.tables, ALL_TABLES)
        self.assertEqual(result.leases_invalidated, 1)
        self.assertIsNone(result.pre_restore_backup)
        self.assertEqual(os.stat(self.dst).st_mode & 0o777, 0o600)
        leases, outbox, ledger = (LeaseStore(self.dst), Outbox(self.dst),
                                  ToolLedger(self.dst))
        try:
            # Restored holder can never guard-pass; token floor kept.
            self.assertIsNone(leases.current("res"))
            self.assertFalse(leases.check_fencing("res", 1))
            self.assertEqual(
                leases.acquire("res", "owner-b", 60).fencing_token, 2)
            self.assertEqual([e.event_id for e in outbox.poll("s")],
                             ["e2"])  # cursor/ack state as of backup
            self.assertEqual([r.key for r in ledger.list_unknown()],
                             ["k1"])
        finally:
            leases.close(); outbox.close(); ledger.close()
        # The backup file itself is unchanged (lease still recorded).
        check = LeaseStore(self.bak)
        try:
            self.assertEqual(check.current("res").owner, "owner-a")
        finally:
            check.close()

    def test_restore_requires_confirm_and_quiesce(self):
        for kwargs, code in (
                ({}, "restore_not_confirmed"),
                ({"confirm": True}, "restore_not_quiesced"),
                ({"quiesced": True}, "restore_not_confirmed"),
                ({"confirm": 1, "quiesced": True},
                 "restore_not_confirmed"),
                ({"confirm": True, "quiesced": "yes"},
                 "restore_not_quiesced")):
            self.assertEqual(
                self.code_of(restore_coordination, self.bak, self.dst,
                             **kwargs), code)
            self.assertFalse(os.path.exists(self.dst))

    def test_restore_missing_or_bad_source_touches_nothing(self):
        missing = os.path.join(self.tmp.name, "missing.db")
        self.assertEqual(
            self.code_of(restore_coordination, missing, self.dst,
                         confirm=True, quiesced=True),
            "coordination_db_missing")
        self.assertFalse(os.path.exists(self.dst))
        other = os.path.join(self.tmp.name, "other.db")
        conn = sqlite3.connect(other)
        conn.execute("CREATE TABLE tasks(id INTEGER PRIMARY KEY)")
        conn.commit(); conn.close()
        # Existing destination: bad source refuses before any
        # pre-restore backup is created or destination touched.
        self.assertEqual(
            self.code_of(restore_coordination, other, self.db,
                         confirm=True, quiesced=True,
                         pre_restore_backup=self.pre),
            "incompatible_schema")
        self.assertFalse(os.path.exists(self.pre))
        outbox = Outbox(self.db)
        try:
            self.assertEqual(outbox.lag("s"), 1)
        finally:
            outbox.close()

    def test_restore_over_existing_requires_and_uses_pre_backup(self):
        outbox = Outbox(self.db)
        outbox.append("e3", "top", None)  # after the backup
        outbox.close()
        self.assertEqual(
            self.code_of(restore_coordination, self.bak, self.db,
                         confirm=True, quiesced=True),
            "pre_restore_backup_required")
        result = restore_coordination(
            self.bak, self.db, confirm=True, quiesced=True,
            pre_restore_backup=self.pre)
        self.assertEqual(result.pre_restore_backup, self.pre)
        # Destination is back to backup state (e3 gone)...
        outbox = Outbox(self.db)
        try:
            self.assertEqual([e.event_id for e in outbox.poll("s")],
                             ["e2"])
        finally:
            outbox.close()
        # ...and the pre-restore backup holds the overwritten state.
        outbox = Outbox(self.pre)
        try:
            self.assertEqual([e.event_id for e in outbox.poll("s")],
                             ["e2", "e3"])
        finally:
            outbox.close()

    def test_restore_pre_backup_misuse_refused(self):
        # Pre-backup for a fresh destination is operator confusion.
        self.assertEqual(
            self.code_of(restore_coordination, self.bak, self.dst,
                         confirm=True, quiesced=True,
                         pre_restore_backup=self.pre),
            "pre_restore_backup_not_applicable")
        self.assertFalse(os.path.exists(self.dst))
        self.assertFalse(os.path.exists(self.pre))
        # Existing pre-backup path is never overwritten.
        with open(self.pre, "w") as fh:
            fh.write("keep me")
        self.assertEqual(
            self.code_of(restore_coordination, self.bak, self.db,
                         confirm=True, quiesced=True,
                         pre_restore_backup=self.pre),
            "backup_destination_exists")
        with open(self.pre) as fh:
            self.assertEqual(fh.read(), "keep me")
        # Collisions with source/destination.
        os.unlink(self.pre)
        for pre in (self.bak, self.db, self.db + "-wal"):
            self.assertEqual(
                self.code_of(restore_coordination, self.bak, self.db,
                             confirm=True, quiesced=True,
                             pre_restore_backup=pre),
                "invalid_destination", pre)
        self.assertEqual(
            self.code_of(restore_coordination, self.bak, self.bak,
                         confirm=True, quiesced=True,
                         pre_restore_backup=self.pre),
            "invalid_destination")

    def test_restore_removes_stale_sidecars(self):
        for suffix in ("-wal", "-shm", "-journal"):
            with open(self.db + suffix, "w"):
                pass  # empty leftovers beside the closed destination
        restore_coordination(self.bak, self.db, confirm=True,
                             quiesced=True, pre_restore_backup=self.pre)
        for suffix in ("-wal", "-shm", "-journal"):
            self.assertFalse(os.path.exists(self.db + suffix), suffix)
        outbox = Outbox(self.db)
        try:
            self.assertEqual(outbox.lag("s"), 1)
        finally:
            outbox.close()
        # Fresh destination with orphan sidecars is refused outright.
        with open(self.dst + "-wal", "w"):
            pass
        self.assertEqual(
            self.code_of(restore_coordination, self.bak, self.dst,
                         confirm=True, quiesced=True),
            "destination_sidecars_present")
        self.assertFalse(os.path.exists(self.dst))

    def test_restore_symlink_destination_refused(self):
        os.symlink(self.db, self.dst)
        self.assertEqual(
            self.code_of(restore_coordination, self.bak, self.dst,
                         confirm=True, quiesced=True,
                         pre_restore_backup=self.pre),
            "invalid_destination")
        self.assertTrue(os.path.islink(self.dst))
        self.assertFalse(os.path.exists(self.pre))

    def test_restore_destination_in_use_refused_before_pre_backup(self):
        holder = sqlite3.connect(self.db, isolation_level=None)
        try:
            holder.execute("BEGIN IMMEDIATE")
            holder.execute("UPDATE leases SET expires_at=expires_at")
            self.assertEqual(
                self.code_of(restore_coordination, self.bak, self.db,
                             confirm=True, quiesced=True,
                             pre_restore_backup=self.pre),
                "destination_in_use")
            holder.execute("ROLLBACK")
        finally:
            holder.close()
        self.assertFalse(os.path.exists(self.pre))
        outbox = Outbox(self.db)
        try:
            self.assertEqual(outbox.lag("s"), 1)  # untouched
        finally:
            outbox.close()

    def test_restore_replace_failure_cleans_temp_keeps_destination(self):
        with mock.patch("forgemind.coordination.os.replace",
                        side_effect=OSError("boom")):
            self.assertEqual(
                self.code_of(restore_coordination, self.bak, self.db,
                             confirm=True, quiesced=True,
                             pre_restore_backup=self.pre),
                "restore_failed")
        self.assertEqual(self.leftovers(), [])
        # Destination untouched; pre-restore backup remains as evidence.
        self.assertTrue(os.path.exists(self.pre))
        outbox = Outbox(self.db)
        try:
            self.assertEqual([e.event_id for e in outbox.poll("s")],
                             ["e2"])
        finally:
            outbox.close()

    def test_fencing_token_regression_is_a_documented_risk(self):
        # Characterization of the rollback hazard the quiesce
        # attestation exists for: token 2 was issued after the
        # backup, restore regresses the floor, and the next acquire
        # reissues token 2 -- a downstream that recorded "max token
        # 2" cannot distinguish the new owner by token alone.
        leases = LeaseStore(self.db)
        try:
            leases.acquire("res", "owner-a", 0.01, now=1000.0)
            takeover = leases.acquire("res", "owner-b", 60, now=2000.0)
            self.assertEqual(takeover.fencing_token, 2)
        finally:
            leases.close()
        restore_coordination(self.bak, self.db, confirm=True,
                             quiesced=True, pre_restore_backup=self.pre)
        leases = LeaseStore(self.db)
        try:
            self.assertIsNone(leases.current("res"))  # invalidated
            reissued = leases.acquire("res", "owner-c", 60)
            self.assertEqual(reissued.fencing_token, 2)  # reused!
        finally:
            leases.close()


class TestBackupRestoreCli(BackupCase):
    def run_cli(self, db, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(["coordination", "--db", db, *argv])
        return code, out.getvalue(), err.getvalue()

    def test_cli_backup_restore_roundtrip(self):
        self.seed()
        code, out, _ = self.run_cli(self.db, "backup", "--to", self.bak)
        payload = json.loads(out)
        self.assertEqual(code, 0)
        self.assertEqual(payload["command"], "backup")
        self.assertEqual(payload["backup"], self.bak)
        self.assertEqual(payload["tables"], list(ALL_TABLES))
        self.assertNotIn("secret", out)
        # Second backup to the same path refuses, never overwrites.
        code, _, err = self.run_cli(self.db, "backup", "--to", self.bak)
        self.assertEqual((code, json.loads(err)["error"]),
                         (2, "backup_destination_exists"))
        self.assertNotIn("secret", err)
        # Restore onto a fresh --db target.
        code, out, _ = self.run_cli(
            self.dst, "restore", "--from", self.bak,
            "--confirm", "--quiesced")
        payload = json.loads(out)
        self.assertEqual(code, 0)
        self.assertEqual(payload["restored_from"], self.bak)
        self.assertEqual(payload["leases_invalidated"], 1)
        self.assertIsNone(payload["pre_restore_backup"])
        code, out, _ = self.run_cli(self.dst, "status")
        self.assertEqual(json.loads(out)["events"], 2)
        # Restore over the now-existing target needs a pre-backup.
        code, _, err = self.run_cli(
            self.dst, "restore", "--from", self.bak,
            "--confirm", "--quiesced")
        self.assertEqual(json.loads(err)["error"],
                         "pre_restore_backup_required")
        code, out, _ = self.run_cli(
            self.dst, "restore", "--from", self.bak, "--confirm",
            "--quiesced", "--pre-restore-backup", self.pre)
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["pre_restore_backup"], self.pre)
        self.assertTrue(os.path.exists(self.pre))

    def test_cli_missing_files_and_flags_create_nothing(self):
        code, _, err = self.run_cli(self.db, "backup", "--to", self.bak)
        self.assertEqual((code, json.loads(err)["error"]),
                         (2, "coordination_db_missing"))
        self.assertFalse(os.path.exists(self.db))
        self.assertFalse(os.path.exists(self.bak))
        self.seed()
        backup_coordination(self.db, self.bak)
        for argv, error in (
                (("restore", "--from", self.bak),
                 "restore_not_confirmed"),
                (("restore", "--from", self.bak, "--confirm"),
                 "restore_not_quiesced"),
                (("restore", "--from",
                  os.path.join(self.tmp.name, "missing.db"),
                  "--confirm", "--quiesced"),
                 "coordination_db_missing")):
            code, _, err = self.run_cli(self.dst, *argv)
            self.assertEqual((code, json.loads(err)["error"]),
                             (2, error), argv)
            self.assertFalse(os.path.exists(self.dst), argv)
        self.assertEqual(self.leftovers(), [])


if __name__ == "__main__":
    unittest.main()
