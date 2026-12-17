"""Phase 23.1-23.3: ledger cost/state, breadth, lease state/token."""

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
    coordination_lease_state_token,
    coordination_ledger_cost_state,
    coordination_subscription_delivery_breadth)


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


class TestLedgerCostState(Case):
    def seed(self):
        led = ToolLedger(self.path)
        led.reserve("k1", "tool-a", 0, 100)      # zero reserved
        led.reserve("k2", "tool-a", 5, 100)
        led.settle("k2")                          # positive settled
        led.reserve("k3", "tool-a", 7, 100)
        led.release("k3")                         # positive released
        led.reserve("k4", "tool-a", 0, 100)
        led.settle("k4")                          # zero settled
        led.close()
        self.raw(
            ("INSERT INTO tool_ledger VALUES(?,?,?,?,?,?,?)",
             ("k5", "tool-a", 3, "unknown", "d" * 64,
              None, None)),
            # precedence: bad tool beats bad state/cost
            ("INSERT INTO tool_ledger VALUES(?,?,?,?,?,?,?)",
             ("k6", "bad tool!", -1, "bogus", "d" * 64,
              None, None)),
            # unknown state beats invalid cost
            ("INSERT INTO tool_ledger VALUES(?,?,?,?,?,?,?)",
             ("k7", "tool-a", -1, "bogus", "d" * 64,
              None, None)),
            # invalid costs: negative, text, over range
            ("INSERT INTO tool_ledger VALUES(?,?,?,?,?,?,?)",
             ("k8", "tool-a", -1, "reserved", "d" * 64,
              None, None)),
            ("INSERT INTO tool_ledger VALUES(?,?,?,?,?,?,?)",
             ("k9", "tool-a", "x", "settled", "d" * 64,
              None, None)),
            ("INSERT INTO tool_ledger VALUES(?,?,?,?,?,?,?)",
             ("k10", "tool-a", 10 ** 12 + 1, "settled",
              "d" * 64, None, None)))

    def test_cells_and_reconciliation(self):
        self.seed()
        r = coordination_ledger_cost_state(self.path)
        self.assertEqual(r.ledger_rows, 10)
        self.assertEqual(
            (r.zero_reserved, r.zero_settled,
             r.zero_released, r.zero_unknown), (1, 1, 0, 0))
        self.assertEqual(
            (r.positive_reserved, r.positive_settled,
             r.positive_released, r.positive_unknown),
            (0, 1, 1, 1))
        self.assertEqual(
            (r.cost_reserved, r.cost_settled,
             r.cost_released, r.cost_unknown), (0, 5, 7, 3))
        self.assertEqual(r.max_cost_reserved, 0)
        self.assertEqual(r.max_cost_settled, 5)
        self.assertEqual(r.max_cost_released, 7)
        self.assertEqual(r.max_cost_unknown, 3)
        self.assertEqual(r.skipped_ledger_rows, 1)
        self.assertEqual(r.unknown_state_rows, 1)
        self.assertEqual(r.invalid_cost_rows, 3)
        cells = (r.zero_reserved + r.zero_settled
                 + r.zero_released + r.zero_unknown
                 + r.positive_reserved + r.positive_settled
                 + r.positive_released + r.positive_unknown)
        self.assertEqual(
            cells + r.invalid_cost_rows + r.unknown_state_rows
            + r.skipped_ledger_rows, r.ledger_rows)

    def test_empty_and_cli_no_keys(self):
        sqlite3.connect(self.path).close()
        r = coordination_ledger_cost_state(self.path)
        self.assertEqual(r.ledger_rows, 0)
        self.assertIsNone(r.max_cost_settled)
        self.seed()
        code, payload = run_cli(
            "coordination", "--db", self.path,
            "ledger-cost-state-report")
        self.assertEqual(code, 0)
        self.assertEqual(payload["positive_settled"], 1)
        dumped = json.dumps(payload)
        self.assertNotIn("tool-a", dumped)
        self.assertNotIn("k2", dumped)

    def test_missing_and_malformed(self):
        self.check_missing_and_malformed(
            coordination_ledger_cost_state,
            "ledger-cost-state-report")


class TestSubscriptionBreadth(Case):
    def seed(self):
        box = Outbox(self.path, max_attempts=2)
        box.subscribe("sub-a")
        box.subscribe("sub-b")
        box.subscribe("sub-c")       # no deliveries
        for i in (1, 2, 3):
            box.append(f"evt-{i}", "topic-a", {"n": i})
        box.poll("sub-a")
        box.nack("sub-a", 1)         # pending
        box.ack("sub-a", 2)          # acked
        box.nack("sub-a", 3)
        box.nack("sub-a", 3)         # dead
        box.poll("sub-b")
        box.ack("sub-b", 1)
        box.close()
        self.raw(
            # acked_and_dead + requeued on sub-b
            ("INSERT INTO deliveries VALUES(?,?,?,?,?,?)",
             ("sub-b", 10, 1, 1, 1, 1)),
            # unknown subscription (well-typed)
            ("INSERT INTO deliveries VALUES(?,?,?,?,?,?)",
             ("sub-z", 1, 0, 0, 0, 0)),
            # skipped delivery (bad flag)
            ("INSERT INTO deliveries VALUES(?,?,?,?,?,?)",
             ("sub-a", 11, 0, 2, 0, 0)),
            # skipped subscription (bad cursor)
            ("INSERT INTO subscriptions VALUES(?,?)",
             ("sub-d", -1)))

    def test_breadth_and_reconciliation(self):
        self.seed()
        r = coordination_subscription_delivery_breadth(self.path)
        self.assertEqual(r.subscriptions, 4)
        self.assertEqual(r.valid_subscriptions, 3)
        self.assertEqual(r.skipped_subscriptions, 1)
        self.assertEqual(r.duplicate_subscription_rows, 0)
        self.assertEqual(
            r.valid_subscriptions + r.skipped_subscriptions
            + r.duplicate_subscription_rows, r.subscriptions)
        # sub-a 3 rows; sub-b poll rows seq 2,3 retained
        # (acking seq 1 advanced its cursor and deleted that
        # row), plus the raw acked-and-dead row.
        self.assertEqual(r.joined_deliveries, 6)
        self.assertEqual(r.unknown_subscription_deliveries, 1)
        self.assertEqual(r.skipped_deliveries, 1)
        self.assertEqual(r.deliveries, 8)
        self.assertEqual(
            r.joined_deliveries
            + r.unknown_subscription_deliveries
            + r.skipped_deliveries, r.deliveries)
        self.assertEqual(r.subscriptions_with_deliveries, 2)
        self.assertEqual(r.subscriptions_without_deliveries, 1)
        self.assertEqual(r.subscriptions_with_pending, 2)
        self.assertEqual(r.subscriptions_with_acked, 1)
        self.assertEqual(r.subscriptions_with_dead, 1)
        self.assertEqual(
            r.subscriptions_with_acked_and_dead, 1)
        self.assertEqual(r.subscriptions_with_requeued, 1)
        self.assertEqual(r.max_deliveries_per_subscription, 3)
        self.assertEqual(r.max_pending_per_subscription, 2)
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
            # invalid row repeating a valid name: skipped,
            # not duplicate (validity precedes duplication)
            ("INSERT INTO subscriptions VALUES(?,?)",
             ("sub-a", -1)),
            ("INSERT INTO deliveries VALUES(?,?,?,?,?)",
             ("sub-a", 1, 0, 0, 0)))
        r = coordination_subscription_delivery_breadth(self.path)
        self.assertTrue(r.legacy)
        self.assertEqual(r.valid_subscriptions, 1)
        self.assertEqual(r.duplicate_subscription_rows, 1)
        self.assertEqual(r.skipped_subscriptions, 1)
        self.assertEqual(r.subscriptions, 3)
        self.assertEqual(r.subscriptions_with_pending, 1)
        self.assertEqual(r.subscriptions_with_requeued, 0)

    def test_empty_and_cli_no_names(self):
        sqlite3.connect(self.path).close()
        r = coordination_subscription_delivery_breadth(self.path)
        self.assertEqual(r.subscriptions, 0)
        self.assertEqual(r.max_pending_per_subscription, 0)
        self.seed()
        code, payload = run_cli(
            "coordination", "--db", self.path,
            "subscription-breadth-report")
        self.assertEqual(code, 0)
        self.assertEqual(
            payload["subscriptions_with_dead"], 1)
        self.assertNotIn("sub-a", json.dumps(payload))

    def test_missing_and_malformed(self):
        self.check_missing_and_malformed(
            coordination_subscription_delivery_breadth,
            "subscription-breadth-report")


class TestLeaseStateToken(Case):
    def seed(self):
        store = LeaseStore(self.path)
        store.acquire("res-a", "owner-a", 3600, now=1000.0)
        store.acquire("res-b", "owner-b", 10, now=1000.0)
        lease = store.acquire("res-c", "owner-c", 3600,
                              now=1000.0)
        store.release(lease)
        store.close()
        self.raw(
            # active, invalid token (zero)
            ("INSERT INTO leases VALUES(?,?,?,?)",
             ("res-d", "owner-d", 0, 9999.0)),
            # expired, invalid token (text)
            ("INSERT INTO leases VALUES(?,?,?,?)",
             ("res-e", "owner-e", "x", 500.0)),
            # released floor, invalid token (negative)
            ("INSERT INTO leases VALUES(?,?,?,?)",
             ("res-f", None, -2, 0.0)),
            # invalid expiry, valid token
            ("INSERT INTO leases VALUES(?,?,?,?)",
             ("res-g", "owner-g", 3, "soon")),
            # invalid expiry beats released; invalid token
            ("INSERT INTO leases VALUES(?,?,?,?)",
             ("res-h", None, 0, "never")))

    def test_cells_and_reconciliation(self):
        self.seed()
        r = coordination_lease_state_token(self.path, now=2000.0)
        self.assertEqual(r.now, 2000.0)
        self.assertEqual(r.leases, 8)
        self.assertEqual(
            (r.active_valid_token, r.active_invalid_token),
            (1, 1))
        self.assertEqual(
            (r.expired_valid_token, r.expired_invalid_token),
            (1, 1))
        self.assertEqual(
            (r.released_valid_token,
             r.released_invalid_token), (1, 1))
        self.assertEqual(
            (r.invalid_expiry_valid_token,
             r.invalid_expiry_invalid_token), (1, 1))
        cells = sum(
            getattr(r, f) for f in (
                "active_valid_token", "active_invalid_token",
                "expired_valid_token", "expired_invalid_token",
                "released_valid_token",
                "released_invalid_token",
                "invalid_expiry_valid_token",
                "invalid_expiry_invalid_token"))
        self.assertEqual(cells, r.leases)

    def test_empty_and_cli_no_names(self):
        sqlite3.connect(self.path).close()
        r = coordination_lease_state_token(self.path, now=1.0)
        self.assertEqual(r.leases, 0)
        self.seed()
        code, payload = run_cli(
            "coordination", "--db", self.path,
            "lease-state-token-report")
        self.assertEqual(code, 0)
        self.assertEqual(payload["leases"], 8)
        dumped = json.dumps(payload)
        self.assertNotIn("res-a", dumped)
        self.assertNotIn("owner-a", dumped)

    def test_missing_and_malformed(self):
        self.check_missing_and_malformed(
            coordination_lease_state_token,
            "lease-state-token-report")


if __name__ == "__main__":
    unittest.main()
