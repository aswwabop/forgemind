"""Phase 26.1-26.3: attempts/cost/token breadth reports."""

import io
import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

from forgemind.cli import main
from forgemind.coordination import (
    CoordinationError,
    coordination_delivery_attempts_breadth,
    coordination_ledger_cost_breadth,
    coordination_lease_token_breadth)


def run_cli(*argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = main(list(argv))
    text = out.getvalue() or err.getvalue()
    return code, json.loads(text) if text.strip() else {}, text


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

    def check_missing_and_malformed(self, fn, command,
                                    partial_sql):
        missing = os.path.join(self.tmp.name, "nope.db")
        with self.assertRaises(CoordinationError) as ctx:
            fn(missing)
        self.assertEqual(ctx.exception.code,
                         "coordination_db_missing")
        self.assertFalse(os.path.exists(missing))
        code, _, _ = run_cli(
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
        code, _, _ = run_cli(
            "coordination", "--db", garbage, command)
        self.assertEqual(code, 2)
        partial = os.path.join(self.tmp.name, "partial.db")
        self.raw((partial_sql, ()), path=partial)
        with self.assertRaises(CoordinationError) as ctx:
            fn(partial)
        self.assertEqual(ctx.exception.code,
                         "coordination_db_unavailable")
        code, _, _ = run_cli(
            "coordination", "--db", partial, command)
        self.assertEqual(code, 2)

    def check_empty(self, fn):
        self.raw(("CREATE TABLE unrelated(x)", ()))
        r = fn(self.path)
        self.assertTrue(all(
            v in (0, False) for v in vars(r).values()))


class TestDeliveryAttemptsBreadth(Case):
    def seed(self):
        rows = [
            ("sub-alpha", 1, 0, 0, 0, 0),
            ("sub-alpha", 2, 0, 0, 1, 0),
            ("sub-beta", 1, 3, 0, 0, 1),
            ("sub-beta", 2, 3, 1, 0, 0),
            ("sub-gamma", 1, 3, 1, 1, 0),
            ("sub-gamma", 2, 987654, 0, 1, 0),
            ("", 1, 0, 0, 0, 0),
            ("sub-alpha", 0, 0, 0, 0, 0),
            ("sub-alpha", 3, -1, 0, 0, 0),
            ("sub-alpha", 4, "x", 0, 0, 0),
            ("sub-alpha", 5, 1, 2, 0, 0),
        ]
        self.raw(
            ("CREATE TABLE deliveries(sub, seq, attempts,"
             " dead, acked, requeued)", ()),
            *[("INSERT INTO deliveries VALUES(?,?,?,?,?,?)",
               r) for r in rows])

    def test_breadth_and_reconciliation(self):
        self.seed()
        r = coordination_delivery_attempts_breadth(self.path)
        self.assertEqual(
            (r.deliveries, r.joined_deliveries,
             r.skipped_deliveries), (11, 6, 5))
        self.assertEqual(
            r.joined_deliveries + r.skipped_deliveries,
            r.deliveries)
        self.assertEqual(
            (r.distinct_attempt_values,
             r.singleton_attempt_values,
             r.multi_delivery_attempt_values,
             r.deliveries_in_multi_delivery_attempt_values,
             r.max_deliveries_per_attempt_value),
            (3, 1, 2, 5, 3))
        self.assertEqual(
            r.singleton_attempt_values
            + r.multi_delivery_attempt_values,
            r.distinct_attempt_values)
        self.assertEqual(r.zero_attempt_deliveries, 2)
        self.assertEqual(
            (r.values_with_pending, r.values_with_acked,
             r.values_with_dead,
             r.values_with_acked_and_dead,
             r.values_with_requeued,
             r.values_with_multiple_states),
            (2, 2, 1, 1, 1, 2))
        self.assertFalse(r.legacy)

    def test_cli_no_names_or_values(self):
        self.seed()
        code, payload, text = run_cli(
            "coordination", "--db", self.path,
            "delivery-attempts-breadth-report")
        self.assertEqual(code, 0)
        self.assertEqual(payload["distinct_attempt_values"], 3)
        self.assertTrue(payload["snapshot"])
        for secret in ("sub-alpha", "sub-beta", "987654"):
            self.assertNotIn(secret, text)

    def test_legacy_without_requeued(self):
        self.raw(
            ("CREATE TABLE deliveries(sub, seq, attempts,"
             " dead, acked)", ()),
            ("INSERT INTO deliveries VALUES(?,?,?,?,?)",
             ("sub-alpha", 1, 2, 0, 0)))
        r = coordination_delivery_attempts_breadth(self.path)
        self.assertTrue(r.legacy)
        self.assertEqual(
            (r.joined_deliveries, r.values_with_requeued),
            (1, 0))

    def test_empty(self):
        self.check_empty(
            coordination_delivery_attempts_breadth)

    def test_missing_and_malformed(self):
        self.check_missing_and_malformed(
            coordination_delivery_attempts_breadth,
            "delivery-attempts-breadth-report",
            "CREATE TABLE deliveries(sub, seq)")


class TestLedgerCostBreadth(Case):
    def seed(self):
        rows = [
            ("key-1", "tool-alpha", 0, "reserved"),
            ("key-2", "tool-alpha", 0, "settled"),
            ("key-3", "tool-beta", 50, "reserved"),
            ("key-4", "tool-beta", 50, "released"),
            ("key-5", "tool-gamma", 50, "unknown"),
            ("key-6", "tool-gamma", 987654, "settled"),
            ("key-7", "", 0, "reserved"),
            ("key-8", "", -5, "bogus"),
            ("key-9", "tool-alpha", -5, "bogus"),
            ("key-10", "tool-alpha", -1, "reserved"),
            ("key-11", "tool-alpha", 10 ** 12 + 1,
             "reserved"),
            ("key-12", "tool-alpha", "x", "reserved"),
        ]
        self.raw(
            ("CREATE TABLE tool_ledger(key, tool, cost,"
             " state)", ()),
            *[("INSERT INTO tool_ledger VALUES(?,?,?,?)", r)
              for r in rows])

    def test_breadth_precedence_and_reconciliation(self):
        self.seed()
        r = coordination_ledger_cost_breadth(self.path)
        self.assertEqual(
            (r.ledger_rows, r.joined_rows,
             r.skipped_ledger_rows, r.unknown_state_rows,
             r.invalid_cost_rows), (12, 6, 2, 1, 3))
        self.assertEqual(
            r.joined_rows + r.skipped_ledger_rows
            + r.unknown_state_rows + r.invalid_cost_rows,
            r.ledger_rows)
        self.assertEqual(
            (r.distinct_costs, r.singleton_costs,
             r.multi_row_costs, r.rows_in_multi_row_costs,
             r.max_rows_per_cost), (3, 1, 2, 5, 3))
        self.assertEqual(
            r.singleton_costs + r.multi_row_costs,
            r.distinct_costs)
        self.assertEqual(r.zero_cost_rows, 2)
        self.assertEqual(
            (r.costs_with_reserved, r.costs_with_settled,
             r.costs_with_released, r.costs_with_unknown,
             r.costs_with_multiple_states),
            (2, 2, 1, 1, 2))

    def test_cli_no_names_or_values(self):
        self.seed()
        code, payload, text = run_cli(
            "coordination", "--db", self.path,
            "ledger-cost-breadth-report")
        self.assertEqual(code, 0)
        self.assertEqual(payload["distinct_costs"], 3)
        self.assertTrue(payload["snapshot"])
        for secret in ("tool-alpha", "key-1", "987654"):
            self.assertNotIn(secret, text)

    def test_empty(self):
        self.check_empty(coordination_ledger_cost_breadth)

    def test_missing_and_malformed(self):
        self.check_missing_and_malformed(
            coordination_ledger_cost_breadth,
            "ledger-cost-breadth-report",
            "CREATE TABLE tool_ledger(tool, state)")


class TestLeaseTokenBreadth(Case):
    def seed(self):
        rows = [
            ("res-1", "owner-alpha", 5, 9999999999.0),
            ("res-2", None, 5, 0.0),
            ("res-3", "", 5, "bogus"),
            ("res-4", "owner-beta", 9, 9999999999.0),
            ("res-5", "owner-gamma", 9, 0.0),
            ("res-6", None, 987654, 0.0),
            ("res-7", "owner-alpha", 0, 0.0),
            ("res-8", "owner-alpha", -3, 0.0),
            ("res-9", "owner-alpha", "x", 0.0),
            ("res-10", "owner-alpha", 1.5, 0.0),
            ("res-11", "owner-alpha", None, 0.0),
        ]
        self.raw(
            ("CREATE TABLE leases(resource, owner, token,"
             " expires_at)", ()),
            *[("INSERT INTO leases VALUES(?,?,?,?)", r)
              for r in rows])

    def test_breadth_and_reconciliation(self):
        self.seed()
        r = coordination_lease_token_breadth(self.path)
        self.assertEqual(
            (r.leases, r.joined_leases,
             r.invalid_token_leases), (11, 6, 5))
        self.assertEqual(
            r.joined_leases + r.invalid_token_leases,
            r.leases)
        self.assertEqual(
            (r.distinct_tokens, r.singleton_tokens,
             r.multi_lease_tokens,
             r.leases_in_multi_lease_tokens,
             r.max_leases_per_token), (3, 1, 2, 5, 3))
        self.assertEqual(
            r.singleton_tokens + r.multi_lease_tokens,
            r.distinct_tokens)
        self.assertEqual(
            (r.tokens_with_owned, r.tokens_with_released,
             r.tokens_with_invalid_owner,
             r.tokens_with_multiple_owner_states),
            (2, 2, 1, 1))

    def test_cli_no_names_or_values(self):
        self.seed()
        code, payload, text = run_cli(
            "coordination", "--db", self.path,
            "lease-token-breadth-report")
        self.assertEqual(code, 0)
        self.assertEqual(payload["distinct_tokens"], 3)
        self.assertTrue(payload["snapshot"])
        for secret in ("owner-alpha", "res-1", "987654"):
            self.assertNotIn(secret, text)

    def test_empty(self):
        self.check_empty(coordination_lease_token_breadth)

    def test_missing_and_malformed(self):
        self.check_missing_and_malformed(
            coordination_lease_token_breadth,
            "lease-token-breadth-report",
            "CREATE TABLE leases(owner)")


class TestExactTypeZero(Case):
    """Only integer zero joins the zero subsets (typeof rule)."""

    def test_attempts_and_cost_zero_types(self):
        self.raw(
            ("CREATE TABLE deliveries(sub, seq, attempts,"
             " dead, acked, requeued)", ()),
            *[("INSERT INTO deliveries VALUES(?,?,?,?,?,?)",
               ("sub-alpha", i, v, 0, 0, 0))
              for i, v in enumerate(
                  (0, 0.0, "0", None), start=1)],
            ("CREATE TABLE tool_ledger(key, tool, cost,"
             " state)", ()),
            *[("INSERT INTO tool_ledger VALUES(?,?,?,?)",
               (f"key-{i}", "tool-alpha", v, "reserved"))
              for i, v in enumerate(
                  (0, 0.0, "0", None), start=1)],
            ("CREATE TABLE leases(resource, owner, token,"
             " expires_at)", ()),
            *[("INSERT INTO leases VALUES(?,?,?,?)",
               (f"res-{i}", "owner-alpha", v, 0.0))
              for i, v in enumerate(
                  (1, 1.0, "1", None), start=1)])
        r = coordination_delivery_attempts_breadth(self.path)
        self.assertEqual(
            (r.joined_deliveries, r.skipped_deliveries,
             r.zero_attempt_deliveries), (1, 3, 1))
        r = coordination_ledger_cost_breadth(self.path)
        self.assertEqual(
            (r.joined_rows, r.invalid_cost_rows,
             r.zero_cost_rows), (1, 3, 1))
        r = coordination_lease_token_breadth(self.path)
        self.assertEqual(
            (r.joined_leases, r.invalid_token_leases),
            (1, 3))


if __name__ == "__main__":
    unittest.main()
