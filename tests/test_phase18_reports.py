"""Phase 18.1-18.3: delivery states / tombstones / ledger audit."""

import io
import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

from forgemind.cli import main
from forgemind.coordination import (
    CoordinationError, Outbox, ToolLedger,
    coordination_delivery_states, coordination_ledger_audit,
    coordination_tombstones)

DIGEST = "a" * 64
OTHER = "b" * 64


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


class TestDeliveryStates(Case):
    def seed(self):
        box = Outbox(self.path)
        box.close()
        rows = [
            # sub, seq, attempts, dead, acked, requeued
            ("s1", 1, 0, 0, 0, 0),   # pending
            ("s1", 2, 1, 0, 0, 1),   # pending requeued
            ("s1", 3, 2, 0, 1, 0),   # acked
            ("s1", 4, 5, 1, 0, 1),   # dead requeued
            ("s1", 5, 5, 1, 1, 0),   # acked_and_dead
            ("s1", 6, -1, 0, 0, 0),  # invalid attempts
            ("s1", 7, 1, 2, 0, 0),   # invalid flag
            ("s1", 8, 1, 0, 0, "x"),  # invalid requeued type
        ]
        self.raw(*[("INSERT INTO deliveries VALUES(?,?,?,?,?,?)", r)
                   for r in rows])

    def test_matrix(self):
        self.seed()
        r = coordination_delivery_states(self.path)
        self.assertEqual(
            (r.deliveries, r.pending, r.acked, r.dead,
             r.acked_and_dead, r.invalid),
            (8, 2, 1, 1, 1, 3))
        self.assertEqual(
            (r.requeued, r.requeued_pending, r.requeued_acked,
             r.requeued_dead, r.legacy),
            (2, 1, 0, 1, False))

    def test_legacy_and_missing(self):
        self.raw(("CREATE TABLE deliveries(sub TEXT, seq INTEGER,"
                  " attempts INTEGER, dead INTEGER,"
                  " acked INTEGER)", ()),
                 ("INSERT INTO deliveries VALUES('s',1,0,0,0)", ()))
        r = coordination_delivery_states(self.path)
        self.assertTrue(r.legacy)
        self.assertEqual((r.pending, r.requeued), (1, 0))
        missing = os.path.join(self.tmp.name, "nope.db")
        with self.assertRaises(CoordinationError):
            coordination_delivery_states(missing)
        self.assertFalse(os.path.exists(missing))

    def test_cli_no_names(self):
        self.seed()
        code, payload = run_cli(
            "coordination", "--db", self.path, "delivery-states-report")
        self.assertEqual(code, 0)
        self.assertEqual(payload["acked_and_dead"], 1)
        self.assertNotIn("s1", json.dumps(payload))


class TestTombstones(Case):
    def seed(self):
        box = Outbox(self.path)
        box.append("ev-live", "topic-a", {"n": 1})
        box.subscribe("sub-live")
        box.close()
        ledger = ToolLedger(self.path)
        ledger.reserve("key-live", "tool-a", 3, 100)
        ledger.close()
        self.raw(
            # tombstone-only event, well-formed
            ("INSERT INTO outbox_tombstones VALUES(?,?,?,?)",
             ("ev-gone", "topic-a", DIGEST, 99)),
            # overlap with live event, all metadata mismatched
            ("INSERT INTO outbox_tombstones VALUES(?,?,?,?)",
             ("ev-live", "topic-b", OTHER, 42)),
            # invalid digest + invalid seq type
            ("INSERT INTO outbox_tombstones VALUES(?,?,?,?)",
             ("ev-bad", "topic-a", "XYZ", "NaN")),
            ("INSERT INTO subscription_tombstones VALUES(?,?)",
             ("sub-gone", 7)),
            ("INSERT INTO subscription_tombstones VALUES(?,?)",
             ("sub-live", 123)),
            ("INSERT INTO tool_ledger_tombstones VALUES(?,?)",
             ("key-gone", DIGEST)),
            ("INSERT INTO tool_ledger_tombstones VALUES(?,?)",
             ("key-live", OTHER)),
        )

    def test_reconciliation(self):
        self.seed()
        r = coordination_tombstones(self.path)
        self.assertEqual(
            (r.outbox_tombstones, r.subscription_tombstones,
             r.ledger_tombstones), (3, 2, 2))
        self.assertEqual(
            (r.event_overlaps, r.event_topic_mismatches,
             r.event_digest_mismatches, r.event_seq_mismatches),
            (1, 1, 1, 1))
        self.assertEqual(
            (r.subscription_overlaps,
             r.subscription_cursor_mismatches), (1, 1))
        self.assertEqual(
            (r.ledger_overlaps, r.ledger_digest_mismatches),
            (1, 1))
        self.assertEqual(
            (r.invalid_digests, r.invalid_values), (1, 1))

    def test_empty_and_cli_no_identities(self):
        box = Outbox(self.path)
        box.close()
        r = coordination_tombstones(self.path)
        self.assertEqual(
            (r.outbox_tombstones, r.event_overlaps,
             r.invalid_digests), (0, 0, 0))
        self.seed()
        code, payload = run_cli(
            "coordination", "--db", self.path, "tombstones-report")
        self.assertEqual(code, 0)
        blob = json.dumps(payload)
        for secret in ("ev-live", "sub-live", "key-live", DIGEST):
            self.assertNotIn(secret, blob)


class TestLedgerAudit(Case):
    def seed(self):
        ledger = ToolLedger(self.path)
        ledger.reserve("k-reserved", "tool-a", 3, 100)
        ledger.reserve("k-windowed", "tool-a", 2, 100,
                       window_seconds=3600, now=1_000_000.0)
        ledger.close()
        rows = [
            ("k-settled", "tool-a", 1, "settled", DIGEST,
             None, None),
            ("k-weird-state", "tool-a", 1, "exploded", DIGEST,
             None, None),
            ("k-bad-cost", "tool-a", -5, "reserved", DIGEST,
             None, None),
            ("k-text-cost", "tool-a", "lots", "reserved", DIGEST,
             None, None),
            ("k-bad-digest", "tool-a", 1, "unknown", "nope",
             None, None),
            ("k-bad-window", "tool-a", 1, "reserved", DIGEST,
             100.0, -60.0),
            ("k-half-window", "tool-a", 1, "released", DIGEST,
             100.0, None),
        ]
        self.raw(*[("INSERT INTO tool_ledger VALUES(?,?,?,?,?,?,?)",
                    r) for r in rows])

    def test_audit(self):
        self.seed()
        r = coordination_ledger_audit(self.path)
        self.assertEqual(r.rows, 9)
        self.assertEqual(
            (r.reserved, r.settled, r.released, r.unknown,
             r.unknown_states), (5, 1, 1, 1, 1))
        self.assertEqual(
            (r.invalid_costs, r.invalid_digests,
             r.invalid_windows, r.legacy), (2, 1, 2, False))

    def test_legacy_and_cli_no_keys(self):
        self.raw(
            ("CREATE TABLE tool_ledger(key TEXT PRIMARY KEY,"
             " tool TEXT, cost INTEGER, state TEXT, digest TEXT)",
             ()),
            ("INSERT INTO tool_ledger VALUES(?,?,?,?,?)",
             ("k1", "tool-a", 1, "settled", DIGEST)))
        r = coordination_ledger_audit(self.path)
        self.assertTrue(r.legacy)
        self.assertEqual((r.rows, r.invalid_windows), (1, 0))
        code, payload = run_cli(
            "coordination", "--db", self.path, "ledger-audit-report")
        self.assertEqual(code, 0)
        self.assertNotIn("k1", json.dumps(payload))
        self.assertNotIn(DIGEST, json.dumps(payload))

    def test_partial_window_schema(self):
        # Only one window column migrated: still a report,
        # classified legacy, no crash (GPT self-check catch).
        self.raw(
            ("CREATE TABLE tool_ledger(key TEXT PRIMARY KEY,"
             " tool TEXT, cost INTEGER, state TEXT, digest TEXT,"
             " window_seconds REAL)", ()),
            ("INSERT INTO tool_ledger VALUES(?,?,?,?,?,?)",
             ("k1", "tool-a", 1, "reserved", DIGEST, 3600.0)))
        r = coordination_ledger_audit(self.path)
        self.assertTrue(r.legacy)
        self.assertEqual((r.rows, r.reserved,
                          r.invalid_windows), (1, 1, 0))

    def test_missing_db(self):
        missing = os.path.join(self.tmp.name, "nope.db")
        for fn in (coordination_tombstones,
                   coordination_ledger_audit):
            with self.assertRaises(CoordinationError):
                fn(missing)
        self.assertFalse(os.path.exists(missing))
        code, payload = run_cli(
            "coordination", "--db", missing, "ledger-audit-report")
        self.assertEqual(code, 2)
        self.assertEqual(payload["error"],
                         "coordination_db_missing")


if __name__ == "__main__":
    unittest.main()
