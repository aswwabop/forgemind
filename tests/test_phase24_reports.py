"""Phase 24.1-24.3: tool/seq/owner breadth reports."""

import io
import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

from forgemind.cli import main
from forgemind.coordination import (
    CoordinationError, LeaseStore, Outbox, ToolLedger,
    coordination_delivery_seq_breadth,
    coordination_lease_owner_breadth,
    coordination_ledger_tool_breadth)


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

    def raw(self, *statements, path=None):
        conn = sqlite3.connect(path or self.path)
        for sql, params in statements:
            conn.execute(sql, params)
        conn.commit()
        conn.close()

    def check_missing_and_malformed(self, fn, command):
        missing = os.path.join(self.tmp.name, "nope.db")
        with self.assertRaises(CoordinationError) as ctx:
            fn(missing)
        self.assertEqual(ctx.exception.code,
                         "coordination_db_missing")
        self.assertFalse(os.path.exists(missing))
        code, _ = run_cli(
            "coordination", "--db", missing, command)
        self.assertEqual(code, 2)
        self.assertFalse(os.path.exists(missing))
        garbage = os.path.join(self.tmp.name, "garbage.db")
        with open(garbage, "wb") as fh:
            fh.write(b"not a sqlite database" * 8)
        with self.assertRaises(CoordinationError) as ctx:
            fn(garbage)
        self.assertEqual(ctx.exception.code,
                         "coordination_db_unavailable")
        code, _ = run_cli(
            "coordination", "--db", garbage, command)
        self.assertEqual(code, 2)


class TestLedgerToolBreadth(Case):
    def seed(self):
        led = ToolLedger(self.path)
        led.reserve("k1", "tool-a", 1, 100)      # reserved
        led.reserve("k2", "tool-a", 1, 100)
        led.settle("k2")                          # settled
        led.reserve("k3", "tool-b", 1, 100)
        led.release("k3")                         # released
        led.close()
        self.raw(
            ("INSERT INTO tool_ledger VALUES(?,?,?,?,?,?,?)",
             ("k4", "tool-b", 1, "unknown", "d" * 64,
              None, None)),
            ("INSERT INTO tool_ledger VALUES(?,?,?,?,?,?,?)",
             ("k5", "tool-c", 1, "reserved", "d" * 64,
              None, None)),
            # precedence: bad tool beats bad state
            ("INSERT INTO tool_ledger VALUES(?,?,?,?,?,?,?)",
             ("k6", "bad tool!", 1, "bogus", "d" * 64,
              None, None)),
            ("INSERT INTO tool_ledger VALUES(?,?,?,?,?,?,?)",
             ("k7", "tool-a", 1, "bogus", "d" * 64,
              None, None)))

    def test_breadth_and_reconciliation(self):
        self.seed()
        r = coordination_ledger_tool_breadth(self.path)
        self.assertEqual(r.ledger_rows, 7)
        self.assertEqual(r.joined_rows, 5)
        self.assertEqual(r.skipped_ledger_rows, 1)
        self.assertEqual(r.unknown_state_rows, 1)
        self.assertEqual(
            r.joined_rows + r.unknown_state_rows
            + r.skipped_ledger_rows, r.ledger_rows)
        self.assertEqual(r.distinct_tools, 3)
        self.assertEqual(r.singleton_tools, 1)
        self.assertEqual(r.multi_row_tools, 2)
        self.assertEqual(
            r.singleton_tools + r.multi_row_tools,
            r.distinct_tools)
        self.assertEqual(r.rows_in_multi_row_tools, 4)
        self.assertEqual(r.max_rows_per_tool, 2)
        self.assertEqual(r.tools_with_reserved, 2)
        self.assertEqual(r.tools_with_settled, 1)
        self.assertEqual(r.tools_with_released, 1)
        self.assertEqual(r.tools_with_unknown, 1)
        self.assertEqual(r.tools_with_multiple_states, 2)

    def test_empty_and_cli_no_names(self):
        sqlite3.connect(self.path).close()
        r = coordination_ledger_tool_breadth(self.path)
        self.assertEqual(r.ledger_rows, 0)
        self.assertEqual(r.max_rows_per_tool, 0)
        self.seed()
        code, payload = run_cli(
            "coordination", "--db", self.path,
            "ledger-tool-breadth-report")
        self.assertEqual(code, 0)
        self.assertEqual(payload["distinct_tools"], 3)
        dumped = json.dumps(payload)
        self.assertNotIn("tool-a", dumped)
        self.assertNotIn("k2", dumped)

    def test_missing_and_malformed(self):
        self.check_missing_and_malformed(
            coordination_ledger_tool_breadth,
            "ledger-tool-breadth-report")


class TestDeliverySeqBreadth(Case):
    def seed(self):
        box = Outbox(self.path, max_attempts=2)
        box.subscribe("sub-a")
        box.subscribe("sub-b")
        for i in (1, 2, 3):
            box.append(f"evt-{i}", "topic-a", {"n": i})
        box.poll("sub-a")
        box.nack("sub-a", 1)         # seq1 pending (a)
        box.ack("sub-a", 2)          # seq2 acked (a)
        box.nack("sub-a", 3)
        box.nack("sub-a", 3)         # seq3 dead (a)
        box.poll("sub-b")            # seq1-3 pending (b)
        box.close()
        self.raw(
            # acked_and_dead + requeued, new seq
            ("INSERT INTO deliveries VALUES(?,?,?,?,?,?)",
             ("sub-b", 10, 1, 1, 1, 1)),
            ("INSERT INTO deliveries VALUES(?,?,?,?,?,?)",
             ("sub-z", 1, 0, 0, 0, 0)),   # unknown sub
            ("INSERT INTO deliveries VALUES(?,?,?,?,?,?)",
             ("sub-a", 11, 0, 2, 0, 0)),  # skipped flag
            ("INSERT INTO subscriptions VALUES(?,?)",
             ("sub-d", -1)))              # skipped sub

    def test_breadth_and_reconciliation(self):
        self.seed()
        r = coordination_delivery_seq_breadth(self.path)
        self.assertEqual(r.subscriptions, 3)
        self.assertEqual(r.valid_subscriptions, 2)
        self.assertEqual(r.skipped_subscriptions, 1)
        self.assertEqual(r.duplicate_subscription_rows, 0)
        self.assertEqual(r.deliveries, 9)
        self.assertEqual(r.joined_deliveries, 7)
        self.assertEqual(r.unknown_subscription_deliveries, 1)
        self.assertEqual(r.skipped_deliveries, 1)
        self.assertEqual(
            r.joined_deliveries
            + r.unknown_subscription_deliveries
            + r.skipped_deliveries, r.deliveries)
        # seqs 1,2,3 have two deliveries each; seq10 one
        self.assertEqual(r.distinct_seqs, 4)
        self.assertEqual(r.singleton_seqs, 1)
        self.assertEqual(r.multi_delivery_seqs, 3)
        self.assertEqual(
            r.singleton_seqs + r.multi_delivery_seqs,
            r.distinct_seqs)
        self.assertEqual(r.deliveries_in_multi_delivery_seqs, 6)
        self.assertEqual(r.max_deliveries_per_seq, 2)
        self.assertEqual(r.max_pending_per_seq, 2)
        self.assertEqual(r.seqs_with_pending, 3)
        self.assertEqual(r.seqs_with_acked, 1)
        self.assertEqual(r.seqs_with_dead, 1)
        self.assertEqual(r.seqs_with_acked_and_dead, 1)
        self.assertEqual(r.seqs_with_requeued, 1)
        self.assertFalse(r.legacy)

    def test_legacy_and_duplicate_rows(self):
        self.raw(
            ("CREATE TABLE subscriptions(name TEXT, cursor"
             " INTEGER)", ()),
            ("CREATE TABLE deliveries(sub TEXT, seq INTEGER,"
             " attempts INTEGER, dead INTEGER, acked INTEGER)",
             ()),
            ("INSERT INTO subscriptions VALUES(?,?)",
             ("sub-a", 0)),
            ("INSERT INTO subscriptions VALUES(?,?)",
             ("sub-a", 5)),
            ("INSERT INTO deliveries VALUES(?,?,?,?,?)",
             ("sub-a", 1, 0, 0, 0)))
        r = coordination_delivery_seq_breadth(self.path)
        self.assertTrue(r.legacy)
        self.assertEqual(r.valid_subscriptions, 1)
        self.assertEqual(r.duplicate_subscription_rows, 1)
        self.assertEqual(r.distinct_seqs, 1)
        self.assertEqual(r.seqs_with_pending, 1)
        self.assertEqual(r.seqs_with_requeued, 0)

    def test_empty_and_cli_no_names(self):
        sqlite3.connect(self.path).close()
        r = coordination_delivery_seq_breadth(self.path)
        self.assertEqual(r.deliveries, 0)
        self.assertEqual(r.max_pending_per_seq, 0)
        self.seed()
        code, payload = run_cli(
            "coordination", "--db", self.path,
            "delivery-seq-breadth-report")
        self.assertEqual(code, 0)
        self.assertEqual(payload["distinct_seqs"], 4)
        self.assertNotIn("sub-a", json.dumps(payload))

    def test_missing_and_malformed(self):
        self.check_missing_and_malformed(
            coordination_delivery_seq_breadth,
            "delivery-seq-breadth-report")


class TestLeaseOwnerBreadth(Case):
    def seed(self):
        store = LeaseStore(self.path)
        store.acquire("res-a", "owner-a", 3600, now=1000.0)
        store.acquire("res-b", "owner-a", 10, now=1000.0)
        store.acquire("res-c", "owner-b", 3600, now=1000.0)
        lease = store.acquire("res-d", "owner-c", 3600,
                              now=1000.0)
        store.release(lease)         # released floor
        store.close()
        self.raw(
            # invalid expiry, valid owner (owner-b again)
            ("INSERT INTO leases VALUES(?,?,?,?)",
             ("res-e", "owner-b", 1, "soon")),
            # released floor, invalid expiry: still released
            ("INSERT INTO leases VALUES(?,?,?,?)",
             ("res-f", None, 1, "never")),
            # invalid owner
            ("INSERT INTO leases VALUES(?,?,?,?)",
             ("res-g", "bad owner!", 1, 9999.0)),
            # invalid owner type (blob; numeric would be
            # coerced to text by column affinity)
            ("INSERT INTO leases VALUES(?,?,?,?)",
             ("res-h", b"\x00\x01", 1, 9999.0)))

    def test_breadth_and_reconciliation(self):
        self.seed()
        r = coordination_lease_owner_breadth(
            self.path, now=2000.0)
        self.assertEqual(r.now, 2000.0)
        self.assertEqual(r.leases, 8)
        self.assertEqual(r.owned_leases, 4)
        self.assertEqual(r.released_leases, 2)
        self.assertEqual(r.invalid_owner_leases, 2)
        self.assertEqual(
            r.owned_leases + r.released_leases
            + r.invalid_owner_leases, r.leases)
        self.assertEqual(r.distinct_owners, 2)
        self.assertEqual(r.singleton_owners, 0)
        self.assertEqual(r.multi_lease_owners, 2)
        self.assertEqual(
            r.singleton_owners + r.multi_lease_owners,
            r.distinct_owners)
        self.assertEqual(r.leases_in_multi_lease_owners, 4)
        self.assertEqual(r.max_leases_per_owner, 2)
        # owner-a active+expired; owner-b active+invalid
        self.assertEqual(r.owners_with_active, 2)
        self.assertEqual(r.owners_with_expired, 1)
        self.assertEqual(r.owners_with_invalid_expiry, 1)
        self.assertEqual(r.owners_with_multiple_states, 2)

    def test_empty_and_cli_no_names(self):
        sqlite3.connect(self.path).close()
        r = coordination_lease_owner_breadth(
            self.path, now=1.0)
        self.assertEqual(r.leases, 0)
        self.assertEqual(r.max_leases_per_owner, 0)
        self.seed()
        code, payload = run_cli(
            "coordination", "--db", self.path,
            "lease-owner-breadth-report")
        self.assertEqual(code, 0)
        self.assertEqual(payload["leases"], 8)
        dumped = json.dumps(payload)
        self.assertNotIn("owner-a", dumped)
        self.assertNotIn("res-a", dumped)

    def test_missing_and_malformed(self):
        self.check_missing_and_malformed(
            coordination_lease_owner_breadth,
            "lease-owner-breadth-report")


if __name__ == "__main__":
    unittest.main()
