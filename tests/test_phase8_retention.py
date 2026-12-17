"""Phase 8.7 retention/privacy hardening: real SQLite, manual clock."""

import hashlib
import sqlite3
import tempfile
import unittest
from dataclasses import asdict
from pathlib import Path
from unittest.mock import patch

from forgemind.memory import Layer
from forgemind.memory_retention import (
    DAY, BackupInventory, DeletionReceiptRecord, MemoryRetentionManager,
    OperationalReceipt, RetentionPolicy,
)
from forgemind.memory_service import (
    ManualClock, MemoryAuthorizationError, MemoryDeletionCore, MemoryInputError,
    MemoryStateConflict,
)
from forgemind.retrieval import MemoryRetriever
from forgemind.storage.sqlite import SqliteTaskRepository
from forgemind.vector import VECTOR_SCHEMA

SENTINEL = "sentinelzqxwvunique"
SECRET = "sk-" + "A" * 32


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


class RetentionFixture(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.dir = Path(directory.name)
        self.path = self.dir / "phase8.sqlite"
        self.clock = ManualClock(1000)
        patched = patch("forgemind.memory.time.time", side_effect=self.clock.wall)
        patched.start()
        self.addCleanup(patched.stop)
        self.repo = self.open(self.path)
        self.repo.migrate(3)
        self.core = MemoryDeletionCore(self.repo, clock=self.clock)
        self.policy = RetentionPolicy(
            source_caps=(("short/source", 60.0), ("long/source", 999 * DAY)),
            exempt_source_classes=("host/exempt",),
        )
        self.manager = MemoryRetentionManager(
            self.repo, policy=self.policy, clock=self.clock)

    def open(self, path, **kwargs):
        repo = SqliteTaskRepository(path, **kwargs)
        self.addCleanup(repo.close)
        return repo

    def stage(self, key="cache", content="ordinary content", ttl=1000000):
        return self.repo.memory.remember(
            key, content, author="author", source="fixture", ttl=ttl)

    def reviewed(self, key="parent", content="ordinary content", evidence="proof"):
        item = self.stage(key, content)
        return self.repo.memory.verify(
            item.id, verifier="reviewer", evidence=evidence, confidence=0.9)

    def family(self, content="ordinary content", evidence="proof"):
        parent = self.reviewed(content=content, evidence=evidence)
        child = self.repo.memory.promote(parent.id, Layer.SEMANTIC)
        return parent, child

    def bulk_expired(self, count):
        ids = tuple(f"due-{i:04d}" for i in range(count))
        with self.repo._conn:
            self.repo._conn.executemany(
                "INSERT INTO memories VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                ((i, "working", i, "bulk", "author", "fixture", 0, 500,
                  None, None, None, 0, None) for i in ids))
            self.repo._conn.executemany(
                "INSERT INTO memory_meta VALUES (?,?,0,'active',"
                "'legacy/unbound','legacy-v1',500,NULL,NULL,0)",
                ((i, digest("bulk")) for i in ids))
        return ids


class PolicyTests(RetentionFixture):
    def test_layer_defaults_and_review_dues(self):
        policy = RetentionPolicy()
        self.assertEqual(policy.deadline(Layer.WORKING, "a/b", 0), (3600.0, None))
        self.assertEqual(policy.deadline(Layer.EPISODIC, "a/b", 0), (90 * DAY, None))
        self.assertEqual(policy.deadline(Layer.SEMANTIC, "a/b", 0),
                         (365 * DAY, 180 * DAY))
        self.assertEqual(policy.deadline(Layer.PROCEDURAL, "a/b", 0),
                         (180 * DAY, 90 * DAY))
        self.assertEqual((policy.feedback_ttl, policy.receipt_retention,
                          policy.backup_retention), (30 * DAY, 30 * DAY, 7 * DAY))

    def test_source_cap_shortens_never_extends(self):
        self.assertEqual(self.policy.deadline(Layer.SEMANTIC, "short/source", 0),
                         (60.0, 60.0))
        self.assertEqual(self.policy.deadline(Layer.EPISODIC, "long/source", 0),
                         (90 * DAY, None))

    def test_exemption_longterm_only_working_keeps_ttl(self):
        self.assertEqual(self.policy.deadline(Layer.EPISODIC, "host/exempt", 0),
                         (None, None))
        self.assertEqual(self.policy.deadline(Layer.WORKING, "host/exempt", 0),
                         (3600.0, None))

    def test_invalid_policy_rejected(self):
        with self.assertRaises(MemoryInputError):
            RetentionPolicy(semantic_review=400 * DAY)
        with self.assertRaises(MemoryInputError):
            RetentionPolicy(source_caps=(("a/b", 1.0),),
                            exempt_source_classes=("a/b",))
        with self.assertRaises(MemoryInputError):
            RetentionPolicy(working_ttl=0)

    def test_stamp_applies_policy_and_never_extends_earlier_expiry(self):
        parent, child = self.family()
        stamp = self.manager.stamp_retention(child.id, "host/source")
        self.assertEqual(stamp.expires_at, 1000 + 365 * DAY)
        self.assertEqual(stamp.review_due_at, 1000 + 180 * DAY)
        self.assertFalse(stamp.indefinite)
        short = self.stage("short", ttl=10)
        stamp = self.manager.stamp_retention(short.id, "host/source")
        self.assertEqual(stamp.expires_at, 1010)  # earlier expiry kept

    def test_stamp_exempt_and_tombstone_conflict(self):
        _, child = self.family()
        stamp = self.manager.stamp_retention(child.id, "host/exempt")
        self.assertTrue(stamp.indefinite)
        self.assertEqual(self.manager.overdue_report().indefinite, 1)
        plan = self.core.deletion_plan([child.id], descendants=False)
        self.core.delete(plan, request_id="t1", mode="tombstone")
        with self.assertRaises(MemoryStateConflict):
            self.manager.stamp_retention(child.id, "host/source")


class OverdueCatchUpTests(RetentionFixture):
    def test_overdue_counts_without_text(self):
        self.bulk_expired(5)
        parent, _ = self.family()
        plan = self.core.deletion_plan([parent.id])
        self.core.delete(plan, request_id="t1", mode="tombstone")
        self.clock.advance(DAY + 1)
        report = self.manager.overdue_report()
        self.assertEqual(report.expired_not_purged, 5)
        self.assertEqual(report.tombstone_purge_due, 2)
        self.assertEqual(report.overdue_total, 7)
        self.assertNotIn("bulk", repr(report))

    def test_catch_up_bounded_batches_then_complete(self):
        self.bulk_expired(250)
        partial = self.manager.catch_up(max_batches=1)
        self.assertEqual(partial.status, "pending")
        self.assertEqual(dict(partial.counts)["remaining_due"], 150)
        done = self.manager.catch_up(max_batches=10)
        self.assertEqual(done.status, "complete")
        self.assertEqual(dict(done.counts)["purged"], 150)
        self.assertEqual(self.manager.overdue_report().overdue_total, 0)

    def test_review_due_and_receipt_age_reported(self):
        _, child = self.family()
        self.manager.stamp_retention(child.id, "host/source")
        self.clock.advance(181 * DAY)
        report = self.manager.overdue_report()
        self.assertEqual(report.review_due, 1)


class ExportImportTests(RetentionFixture):
    def test_export_active_only_safe_evidence_and_manifest(self):
        parent, child = self.family(evidence="raw evidence body")
        gone = self.stage("gone")
        plan = self.core.deletion_plan([gone.id])
        self.core.delete(plan, request_id="t1", mode="tombstone")
        self.stage("stale", ttl=10)
        self.clock.advance(20)
        bundle = self.manager.export_memories()
        ids = {r.memory_id for r in bundle.records}
        self.assertEqual(ids, {parent.id, child.id})
        self.assertTrue(all(r.evidence is None for r in bundle.records))
        self.assertTrue(all(r.evidence_ref == digest("raw evidence body")
                            for r in bundle.records))
        self.assertEqual(bundle.manifest["excluded_nonactive"], 1)
        self.assertEqual(bundle.manifest["excluded_expired"], 1)
        self.assertEqual(bundle.manifest["deletion_receipts_by_mode"],
                         {"tombstone": 1})
        self.assertTrue(bundle.external_copies_possible)
        self.assertFalse(bundle.forensic_erasure_claimed)
        raw = self.manager.export_memories(include_raw_evidence=True)
        self.assertTrue(all(r.evidence == "raw evidence body" for r in raw.records))

    def test_export_skips_secret_rows_without_echo(self):
        self.stage("ok")
        with self.repo._conn:
            self.repo._conn.execute(
                "INSERT INTO memories VALUES ('raw1','working','rawkey',?,"
                "'author','fixture',1000,9999999,NULL,NULL,NULL,0,NULL)", (SECRET,))
            self.repo._conn.execute(
                "INSERT INTO memory_meta VALUES ('raw1',?,0,'active',"
                "'legacy/unbound','legacy-v1',9999999,NULL,NULL,0)", (digest(SECRET),))
        bundle = self.manager.export_memories()
        self.assertEqual(bundle.manifest["skipped_sensitive"], 1)
        self.assertNotIn(SECRET, repr(bundle))

    def test_import_stages_untrusted_working_only(self):
        receipt = self.manager.stage_import(
            [{"key": "imported", "content": "claimed fact", "layer": "semantic",
              "verified": True, "verifier": "someone", "confidence": 1.0}],
            author="importer", source_label="partner/feed")
        self.assertEqual((receipt.staged, receipt.trusted), (1, False))
        item = self.repo.memory.get(receipt.outcomes[0].memory_id)
        self.assertEqual(item.layer, Layer.WORKING)
        self.assertIsNone(item.verifier)
        self.assertEqual(item.confidence, 0.0)
        self.assertEqual(item.source, "import:partner/feed")
        self.assertEqual(item.expires_at, 1000 + 3600)

    def test_import_rejects_secret_conflict_and_duplicate(self):
        receipt = self.manager.stage_import(
            [{"key": "a", "content": "first"},
             {"key": "a", "content": "first"},
             {"key": "a", "content": "different"},
             {"key": "b", "content": SECRET},
             {"key": "c"}],
            author="importer", source_label="partner/feed")
        self.assertEqual([o.status for o in receipt.outcomes],
                         ["staged", "existing", "conflict", "rejected", "rejected"])
        self.assertNotIn(SECRET, repr(receipt))


class BackupInventoryTests(RetentionFixture):
    def test_inventory_overdue_categories_and_validation(self):
        inventory = BackupInventory(self.policy)
        inventory.declare("nightly", "managed_backup", 0, managed=True)
        inventory.declare("report", "exported_report", 0, retain_until=10)
        report = inventory.report(8 * DAY)
        self.assertEqual(report.total, 2)
        self.assertEqual({row[0] for row in report.overdue}, {"nightly", "report"})
        self.assertEqual(report.oldest_created_at, 0)
        self.assertTrue(report.external_copies_possible)
        with self.assertRaises(MemoryInputError):
            inventory.declare("nightly", "managed_backup", 0)
        with self.assertRaises(MemoryInputError):
            inventory.declare("x", "unknown_category", 0)

    def test_prune_receipts_blocked_by_old_declared_backup(self):
        with self.repo._conn:
            self.repo._conn.execute(
                "INSERT INTO memory_deletions VALUES ('old','gone-id',0,"
                "'erase','host_request:generation:1',0)")
        self.clock.set_wall(40 * DAY)
        self.manager.inventory.declare("ancient", "managed_backup", 0)
        with self.assertRaises(MemoryStateConflict):
            self.manager.prune_receipts()
        self.manager.inventory.remove("ancient")
        receipt = self.manager.prune_receipts()
        self.assertEqual(dict(receipt.counts)["pruned_receipts"], 1)
        self.assertEqual(self.manager.export_deletion_receipts(), ())


class SentinelEraseTests(RetentionFixture):
    def test_sentinels_absent_from_every_live_derivative_after_erase(self):
        parent, child = self.family(
            content=f"fact {SENTINEL} here", evidence=f"proof {SENTINEL}")
        other = self.stage("other", "unrelated keeper")
        reader = MemoryRetriever(
            self.repo, authorized_source_classes={"legacy/unbound"},
            allow_legacy_unbound=True, clock=self.clock)
        reader.enable_fts()
        with self.repo._conn:
            for statement in VECTOR_SCHEMA:
                self.repo._conn.execute(statement)
            self.repo._conn.execute(
                "INSERT INTO memory_relations VALUES ('rel1',?,?,'duplicates',"
                "'reviewer',?,1000)", (parent.id, child.id, SENTINEL))
            self.repo._conn.execute(
                "INSERT INTO memory_vector_docs VALUES (?,1,?,0,1)",
                (child.id, digest(SENTINEL)))
            self.repo._conn.execute(
                "INSERT INTO memory_vector_chunks VALUES (?,1,0,0,10,?,?)",
                (child.id, digest(SENTINEL), SENTINEL.encode()))
            self.repo._conn.execute(
                "INSERT INTO memory_vector_jobs VALUES (?, ?,0,1,'pending',0,?,1000)",
                (child.id, digest(SENTINEL), SENTINEL))
        self.assertTrue(self.manager.sentinel_scan([SENTINEL]))
        plan = self.core.deletion_plan([parent.id])
        self.core.delete(plan, request_id="erase-1", mode="erase")
        # Logically gone everywhere at once; FTS shadow segments keep
        # tombstoned terms until compaction merges them away.
        self.assertEqual(list(self.repo._conn.execute(
            "SELECT rowid FROM memory_fts WHERE memory_fts MATCH ?",
            (f'"{SENTINEL}"',))), [])
        remaining = self.manager.sentinel_scan([SENTINEL])
        self.assertLessEqual(set(remaining), {"memory_fts_data"})
        self.assertEqual(self.manager.compact().status, "complete")
        self.assertEqual(self.manager.sentinel_scan([SENTINEL]), {})
        self.assertEqual(self.repo.memory.get(other.id).content, "unrelated keeper")


class CompactionTests(RetentionFixture):
    def test_compaction_complete_no_forensic_claim(self):
        self.bulk_expired(50)
        self.manager.catch_up()
        receipt = self.manager.compact()
        self.assertEqual(receipt.status, "complete")
        self.assertTrue(receipt.vacuumed)
        self.assertTrue(receipt.integrity_ok)
        self.assertTrue(receipt.secure_delete_enabled)
        self.assertEqual(receipt.checkpoint_busy, 0)
        self.assertTrue(receipt.external_copies_possible)
        self.assertFalse(receipt.forensic_erasure_claimed)

    def test_reader_blocked_wal_reports_pending_not_complete(self):
        self.stage("seed")
        self.assertEqual(self.manager.compact().status, "complete")
        reader = sqlite3.connect(self.path)
        self.addCleanup(reader.close)
        reader.execute("BEGIN")
        reader.execute("SELECT count(*) FROM memories").fetchone()
        self.stage("after-reader")
        receipt = self.manager.compact()
        self.assertEqual(receipt.status, "pending_reader_blocked")
        self.assertEqual(receipt.checkpoint_busy, 1)
        self.assertFalse(receipt.vacuumed)
        self.assertEqual(receipt.error_code, "wal_reader_blocked")
        reader.execute("ROLLBACK")
        reader.close()
        self.assertEqual(self.manager.compact().status, "complete")

    def test_compaction_rejects_readonly_and_active_transaction(self):
        self.stage("seed")
        readonly = self.open(self.path, read_only=True)
        manager = MemoryRetentionManager(readonly, clock=self.clock)
        with self.assertRaises(MemoryAuthorizationError):
            manager.compact()
        self.repo._conn.execute("BEGIN")
        try:
            with self.assertRaises(MemoryStateConflict):
                self.manager.compact()
        finally:
            self.repo._conn.execute("ROLLBACK")


class RestoreReplayTests(RetentionFixture):
    def backup(self, name="backup.sqlite"):
        path = self.dir / name
        dest = sqlite3.connect(path)
        try:
            self.repo._conn.backup(dest)
        finally:
            dest.close()
        return path

    def test_restore_replay_erases_resurrected_rows_idempotently(self):
        parent, child = self.family(content=f"fact {SENTINEL}")
        backup_path = self.backup()
        plan = self.core.deletion_plan([parent.id])
        self.core.delete(plan, request_id="erase-1", mode="erase")
        records = self.manager.export_deletion_receipts()
        self.assertEqual(len(records), 1)
        self.assertNotIn(SENTINEL, repr(records))

        restored = self.open(backup_path)
        manager = MemoryRetentionManager(restored, clock=self.clock)
        self.assertTrue(manager.sentinel_scan([SENTINEL]))
        replay = manager.replay_deletion_receipts(records)
        self.assertEqual(replay.resurrected_erased, 2)
        self.assertEqual(manager.sentinel_scan([SENTINEL]), {})
        again = manager.replay_deletion_receipts(records)
        self.assertEqual((again.resurrected_erased, again.already_absent), (0, 2))
        self.assertFalse(replay.forensic_erasure_claimed)

    def test_replay_retombstones_live_and_erases_expired_tombstone(self):
        parent, child = self.family()
        backup_path = self.backup()
        plan = self.core.deletion_plan([parent.id])
        self.core.delete(plan, request_id="t1", mode="tombstone")
        records = self.manager.export_deletion_receipts()

        restored = self.open(backup_path)
        manager = MemoryRetentionManager(restored, clock=self.clock)
        replay = manager.replay_deletion_receipts(records)
        self.assertEqual(replay.retombstoned, 2)
        states = [r[0] for r in restored._conn.execute(
            "SELECT state FROM memory_meta ORDER BY memory_id")]
        self.assertEqual(states, ["tombstoned", "tombstoned"])

        self.clock.advance(DAY + 1)
        replay = manager.replay_deletion_receipts(records)
        self.assertEqual(replay.resurrected_erased, 2)
        self.assertEqual(restored._conn.execute(
            "SELECT count(*) FROM memories").fetchone()[0], 0)

    def test_receipt_record_validation(self):
        with self.assertRaises(MemoryInputError):
            DeletionReceiptRecord("r", (), "erase", 0, 0, 1)
        with self.assertRaises(MemoryInputError):
            DeletionReceiptRecord("r", ("a", "a"), "erase", 0, 0, 1)


class OperationalReceiptTests(RetentionFixture):
    def test_operational_receipt_allowlist_only(self):
        parent, _ = self.family(content=f"fact {SENTINEL}")
        plan = self.core.deletion_plan([parent.id])
        receipt = self.core.delete(plan, request_id="erase-1", mode="erase")
        operational = self.manager.deletion_operational_receipt(receipt)
        payload = operational.to_dict()
        self.assertEqual(dict(operational.counts), {"erased": 2})
        self.assertNotIn(SENTINEL, repr(payload))
        self.assertNotIn(parent.id, repr(payload))
        self.assertFalse(payload["forensic_erasure_claimed"])
        with self.assertRaises(MemoryInputError):
            OperationalReceipt("delete", "complete", 0, 0, 1,
                               (("content", 1),))
        with self.assertRaises(MemoryInputError):
            OperationalReceipt("delete", "forensically_erased", 0, 0, 1)


if __name__ == "__main__":
    unittest.main()
