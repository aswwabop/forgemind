"""Phase 30.1-30.3: owner/tool/sub-length breadth."""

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
    coordination_delivery_sub_length_breadth,
    coordination_lease_owner_length_breadth,
    coordination_ledger_tool_length_breadth)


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


class OwnerLengthBreadth(Case):
    def test_breadth_released_invalid_and_reconciliation(self):
        self.raw(
            ("CREATE TABLE leases(resource, owner)", ()),
            ("INSERT INTO leases VALUES"
             "('res-a','alice'),('bad res!','bob12'),"
             "(NULL,'carol'),('longer-resource','dave'),"
             "('x','erin'),('res-b',NULL),('res-c',NULL),"
             "('res-d','bad owner!'),('res-e',42),"
             "('res-f',X'616c696365'),('res-g',''),"
             "('res-h','éé')", ()))
        r = coordination_lease_owner_length_breadth(self.path)
        self.assertEqual(
            (r.leases, r.joined_leases, r.released_leases,
             r.invalid_owner_leases), (12, 5, 2, 5))
        self.assertEqual(
            r.joined_leases + r.released_leases
            + r.invalid_owner_leases, r.leases)
        # owner lengths: 5 x3, 4 x2
        self.assertEqual(
            (r.distinct_lengths, r.singleton_lengths,
             r.multi_lease_lengths,
             r.leases_in_multi_lease_lengths,
             r.max_leases_per_length), (2, 0, 2, 5, 3))
        self.assertEqual(
            (r.lengths_with_valid_resource,
             r.lengths_with_invalid_resource,
             r.lengths_with_multiple_resource_states),
            (2, 1, 1))
        code, payload, text = run_cli(
            "coordination", "--db", self.path,
            "lease-owner-length-breadth-report")
        self.assertEqual(code, 0)
        self.assertEqual(payload["distinct_lengths"], 2)
        self.assertNotIn("alice", text)
        self.assertNotIn("longer-resource", text)

    def test_duplicate_owners_each_join(self):
        self.raw(
            ("CREATE TABLE leases(resource, owner)", ()),
            ("INSERT INTO leases VALUES"
             "('res-a','dup'),('bad res!','dup')", ()))
        r = coordination_lease_owner_length_breadth(self.path)
        self.assertEqual(
            (r.leases, r.joined_leases, r.distinct_lengths,
             r.multi_lease_lengths, r.max_leases_per_length,
             r.lengths_with_multiple_resource_states),
            (2, 2, 1, 1, 2, 1))

    def test_empty_missing_malformed_partial(self):
        self.check_empty(
            coordination_lease_owner_length_breadth)
        self.check_missing_and_malformed(
            coordination_lease_owner_length_breadth,
            "lease-owner-length-breadth-report",
            "CREATE TABLE leases(owner)")


class ToolLengthBreadth(Case):
    def test_breadth_state_precedence_and_reconciliation(self):
        self.raw(
            ("CREATE TABLE tool_ledger(tool, state)", ()),
            ("INSERT INTO tool_ledger VALUES"
             "('tool-a','reserved'),('tool-b','settled'),"
             "('tool-c','unknown'),('longer-tool','released'),"
             "('t','mystery'),('tt',NULL),"
             "('ttt',X'7265736572766564'),('tttt',42),"
             "('bad tool!','reserved'),(NULL,'settled'),"
             "(42,'unknown'),(X'746f6f6c','reserved'),"
             "('','reserved')", ()))
        r = coordination_ledger_tool_length_breadth(self.path)
        self.assertEqual(
            (r.ledger_rows, r.joined_rows,
             r.invalid_tool_rows), (13, 8, 5))
        self.assertEqual(r.joined_rows + r.invalid_tool_rows,
                         r.ledger_rows)
        # lengths: 6 x3, 11, 1, 2, 3, 4
        self.assertEqual(
            (r.distinct_lengths, r.singleton_lengths,
             r.multi_row_lengths, r.rows_in_multi_row_lengths,
             r.max_rows_per_length), (6, 5, 1, 3, 3))
        self.assertEqual(
            (r.lengths_with_reserved, r.lengths_with_settled,
             r.lengths_with_released, r.lengths_with_unknown,
             r.lengths_with_unknown_state,
             r.lengths_with_multiple_states),
            (1, 1, 1, 1, 4, 1))
        code, payload, text = run_cli(
            "coordination", "--db", self.path,
            "ledger-tool-length-breadth-report")
        self.assertEqual(code, 0)
        self.assertEqual(payload["distinct_lengths"], 6)
        self.assertNotIn("tool-a", text)
        self.assertNotIn("mystery", text)

    def test_duplicate_tools_each_join(self):
        self.raw(
            ("CREATE TABLE tool_ledger(tool, state)", ()),
            ("INSERT INTO tool_ledger VALUES"
             "('dup','reserved'),('dup','mystery')", ()))
        r = coordination_ledger_tool_length_breadth(self.path)
        self.assertEqual(
            (r.ledger_rows, r.joined_rows, r.distinct_lengths,
             r.multi_row_lengths, r.max_rows_per_length,
             r.lengths_with_multiple_states),
            (2, 2, 1, 1, 2, 1))

    def test_empty_missing_malformed_partial(self):
        self.check_empty(
            coordination_ledger_tool_length_breadth)
        self.check_missing_and_malformed(
            coordination_ledger_tool_length_breadth,
            "ledger-tool-length-breadth-report",
            "CREATE TABLE tool_ledger(tool)")


class SubLengthBreadth(Case):
    def test_breadth_attempts_overlap_and_reconciliation(self):
        self.raw(
            ("CREATE TABLE deliveries(sub, attempts)", ()),
            ("INSERT INTO deliveries VALUES"
             "('sub-a',0),('sub-b',3),('sub-c',-1),"
             "('longer-sub',2),('s',0),('ss',1.0),"
             "('sss','0'),('ssss',NULL),"
             "('bad sub!',0),(NULL,5),(42,0),"
             "(X'737562',0),('',0)", ()))
        r = coordination_delivery_sub_length_breadth(self.path)
        self.assertEqual(
            (r.deliveries, r.joined_deliveries,
             r.invalid_sub_deliveries), (13, 8, 5))
        self.assertEqual(
            r.joined_deliveries + r.invalid_sub_deliveries,
            r.deliveries)
        # lengths: 5 x3, 10, 1, 2, 3, 4
        self.assertEqual(
            (r.distinct_lengths, r.singleton_lengths,
             r.multi_delivery_lengths,
             r.deliveries_in_multi_delivery_lengths,
             r.max_deliveries_per_length), (6, 5, 1, 3, 3))
        self.assertEqual(
            (r.lengths_with_zero_attempts,
             r.lengths_with_positive_attempts,
             r.lengths_with_invalid_attempts,
             r.lengths_with_multiple_attempt_states),
            (2, 2, 4, 1))
        code, payload, text = run_cli(
            "coordination", "--db", self.path,
            "delivery-sub-length-breadth-report")
        self.assertEqual(code, 0)
        self.assertEqual(payload["distinct_lengths"], 6)
        self.assertNotIn("sub-a", text)
        self.assertNotIn("longer-sub", text)

    def test_duplicate_subs_each_join(self):
        self.raw(
            ("CREATE TABLE deliveries(sub, attempts)", ()),
            ("INSERT INTO deliveries VALUES"
             "('dup',0),('dup',0)", ()))
        r = coordination_delivery_sub_length_breadth(self.path)
        self.assertEqual(
            (r.deliveries, r.joined_deliveries,
             r.distinct_lengths, r.multi_delivery_lengths,
             r.max_deliveries_per_length,
             r.lengths_with_zero_attempts,
             r.lengths_with_multiple_attempt_states),
            (2, 2, 1, 1, 2, 1, 0))

    def test_empty_missing_malformed_partial(self):
        self.check_empty(
            coordination_delivery_sub_length_breadth)
        self.check_missing_and_malformed(
            coordination_delivery_sub_length_breadth,
            "delivery-sub-length-breadth-report",
            "CREATE TABLE deliveries(sub)")


if __name__ == "__main__":
    unittest.main()
