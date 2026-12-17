"""Phase 20.1-20.3: cursor consistency / delivery & tombstone audits."""

import io
import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

from forgemind.cli import main
from forgemind.coordination import (
    CoordinationError, Outbox, coordination_cursor_consistency,
    coordination_delivery_audit, coordination_tombstone_audit)


def run_cli(*argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = main(list(argv))
    text = out.getvalue() or err.getvalue()
    return code, json.loads(text) if text.strip() else {}


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "coord.db")

    def tearDown(self):
        self.tmp.cleanup()

    def raw(self, *statements):
        conn = sqlite3.connect(self.path)
        for sql, params in statements:
            conn.execute(sql, params)
        conn.commit()
        conn.close()

    def seed_box(self):
        box = Outbox(self.path)
        box.subscribe("sub-a")
        box.close()


class TestCursorConsistency(Case):
    def seed(self):
        self.seed_box()
        # cursor 5; deliveries: acked@3 (stale), pending@4
        # (stale), requeued@2 (normal), dead@1 (retained),
        # acked@9 (normal non-contiguous), pending@9 (normal),
        # unknown sub, invalid flag, invalid seq.
        self.raw(
            ("UPDATE subscriptions SET cursor=5"
             " WHERE name='sub-a'", ()),
            ("INSERT INTO subscriptions VALUES(?,?)",
             ("bad name!", 3)),
            ("INSERT INTO deliveries VALUES(?,?,?,?,?,?)",
             ("sub-a", 3, 1, 0, 1, 0)),
            ("INSERT INTO deliveries VALUES(?,?,?,?,?,?)",
             ("sub-a", 4, 0, 0, 0, 0)),
            ("INSERT INTO deliveries VALUES(?,?,?,?,?,?)",
             ("sub-a", 2, 2, 0, 0, 1)),
            ("INSERT INTO deliveries VALUES(?,?,?,?,?,?)",
             ("sub-a", 1, 3, 1, 0, 0)),
            ("INSERT INTO deliveries VALUES(?,?,?,?,?,?)",
             ("sub-a", 9, 1, 0, 1, 0)),
            ("INSERT INTO deliveries VALUES(?,?,?,?,?,?)",
             ("sub-a", 10, 0, 0, 0, 0)),
            ("INSERT INTO deliveries VALUES(?,?,?,?,?,?)",
             ("ghost-sub", 1, 0, 0, 0, 0)),
            ("INSERT INTO deliveries VALUES(?,?,?,?,?,?)",
             ("sub-a", 11, 0, 7, 0, 0)),
            ("INSERT INTO deliveries VALUES(?,?,?,?,?,?)",
             ("sub-a", "soon", 0, 0, 0, 0)),
        )

    def test_consistency(self):
        self.seed()
        r = coordination_cursor_consistency(self.path)
        self.assertEqual((r.subscriptions, r.deliveries), (2, 9))
        self.assertEqual(r.acked_at_or_below_cursor, 1)
        self.assertEqual(r.pending_at_or_below_cursor, 1)
        self.assertEqual(r.requeued_at_or_below_cursor, 1)
        self.assertEqual(r.dead_at_or_below_cursor, 1)
        self.assertEqual(r.acked_beyond_cursor, 1)
        self.assertEqual(r.unknown_subscription, 1)
        self.assertEqual(r.skipped_subscriptions, 1)
        self.assertEqual(r.skipped_deliveries, 2)

    def test_empty_missing_cli_no_names(self):
        self.seed_box()
        r = coordination_cursor_consistency(self.path)
        self.assertEqual((r.subscriptions, r.deliveries), (1, 0))
        code, payload = run_cli(
            "coordination", "--db", self.path, "cursor-consistency-report")
        self.assertEqual(code, 0)
        self.assertNotIn("sub-a", json.dumps(payload))
        missing = os.path.join(self.tmp.name, "nope.db")
        with self.assertRaises(CoordinationError):
            coordination_cursor_consistency(missing)
        self.assertFalse(os.path.exists(missing))
        code, payload = run_cli(
            "coordination", "--db", missing, "cursor-consistency-report")
        self.assertEqual(code, 2)


class TestDeliveryAudit(Case):
    def test_audit_and_duplicates(self):
        # Hand-built table without the writer PK: duplicates.
        self.raw(
            ("CREATE TABLE deliveries(sub TEXT, seq INTEGER,"
             " attempts INTEGER, dead INTEGER, acked INTEGER,"
             " requeued INTEGER)", ()),
            ("INSERT INTO deliveries VALUES(?,?,?,?,?,?)",
             ("sub-a", 1, 0, 0, 0, 0)),
            ("INSERT INTO deliveries VALUES(?,?,?,?,?,?)",
             ("sub-a", 1, 1, 0, 0, 0)),
            ("INSERT INTO deliveries VALUES(?,?,?,?,?,?)",
             ("sub-b", 1, 0, 0, 0, 0)),
            ("INSERT INTO deliveries VALUES(?,?,?,?,?,?)",
             ("bad name!", 2, 0, 0, 0, 0)),
            ("INSERT INTO deliveries VALUES(?,?,?,?,?,?)",
             ("sub-c", 0, 0, 0, 0, 0)),
            ("INSERT INTO deliveries VALUES(?,?,?,?,?,?)",
             ("sub-c", "soon", 0, 0, 0, 0)),
        )
        r = coordination_delivery_audit(self.path)
        self.assertEqual(
            (r.deliveries, r.invalid_subs, r.invalid_seqs),
            (6, 1, 2))
        self.assertEqual(
            (r.distinct_subs, r.distinct_seqs), (3, 2))
        self.assertEqual(
            (r.shared_seq_groups, r.deliveries_sharing_seq),
            (1, 3))
        self.assertEqual(
            (r.duplicate_pair_groups, r.duplicate_pair_rows),
            (1, 2))

    def test_empty_cli_no_names(self):
        self.seed_box()
        r = coordination_delivery_audit(self.path)
        self.assertEqual(r.deliveries, 0)
        code, payload = run_cli(
            "coordination", "--db", self.path, "deliveries-audit-report")
        self.assertEqual(code, 0)
        self.assertEqual(payload["deliveries"], 0)


class TestTombstoneAudit(Case):
    def seed(self):
        self.seed_box()
        digest = "a" * 64
        self.raw(
            ("INSERT INTO outbox_tombstones VALUES(?,?,?,?)",
             ("evt-1", "topic-a", digest, 1)),
            ("INSERT INTO outbox_tombstones VALUES(?,?,?,?)",
             ("bad id!", "bad topic!", digest, 0)),
            ("INSERT INTO subscription_tombstones VALUES(?,?)",
             ("sub-old", 4)),
            ("INSERT INTO subscription_tombstones VALUES(?,?)",
             ("bad name!", -1)),
            ("CREATE TABLE tool_ledger_tombstones"
             "(key TEXT PRIMARY KEY, digest TEXT)", ()),
            ("INSERT INTO tool_ledger_tombstones VALUES(?,?)",
             ("key-1", digest)),
            ("INSERT INTO tool_ledger_tombstones VALUES(?,?)",
             ("bad key!", digest)),
        )

    def test_audit(self):
        self.seed()
        r = coordination_tombstone_audit(self.path)
        self.assertEqual(
            (r.outbox_tombstones, r.invalid_event_ids,
             r.invalid_topics, r.invalid_seqs,
             r.distinct_event_ids), (2, 1, 1, 1, 1))
        self.assertEqual(
            (r.subscription_tombstones, r.invalid_names,
             r.invalid_cursors, r.distinct_names), (2, 1, 1, 1))
        self.assertEqual(
            (r.ledger_tombstones, r.invalid_keys,
             r.distinct_keys), (2, 1, 1))

    def test_empty_cli_no_names(self):
        self.seed()
        code, payload = run_cli(
            "coordination", "--db", self.path, "tombstones-audit-report")
        self.assertEqual(code, 0)
        text = json.dumps(payload)
        for name in ("evt-1", "sub-old", "key-1"):
            self.assertNotIn(name, text)
        empty = os.path.join(self.tmp.name, "empty.db")
        sqlite3.connect(empty).close()
        r = coordination_tombstone_audit(empty)
        self.assertEqual(
            (r.outbox_tombstones, r.subscription_tombstones,
             r.ledger_tombstones), (0, 0, 0))


if __name__ == "__main__":
    unittest.main()
