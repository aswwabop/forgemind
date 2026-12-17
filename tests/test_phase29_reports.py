"""Phase 29.1-29.3: resource/key/name-length breadth."""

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
    coordination_lease_resource_length_breadth,
    coordination_ledger_key_length_breadth,
    coordination_subscription_name_length_breadth)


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


class ResourceLengthBreadth(Case):
    def test_breadth_owner_overlap_and_reconciliation(self):
        self.raw(
            ("CREATE TABLE leases(resource, owner)", ()),
            ("INSERT INTO leases VALUES"
             "('res-a','alice'),('res-b',NULL),"
             "('res-c','bad owner!'),"
             "('longer-resource','bob'),('x','carol'),"
             "('bad resource!','dave'),(NULL,'erin'),"
             "(42,'frank'),(X'726573','gina'),"
             "('','hank'),('éé','ivan')", ()))
        r = coordination_lease_resource_length_breadth(
            self.path)
        self.assertEqual(
            (r.leases, r.joined_leases,
             r.invalid_resource_leases), (11, 5, 6))
        self.assertEqual(r.joined_leases
                         + r.invalid_resource_leases, r.leases)
        # lengths: 5 x3 leases, 15, 1
        self.assertEqual(r.distinct_lengths, 3)
        self.assertEqual(r.singleton_lengths, 2)
        self.assertEqual(r.multi_lease_lengths, 1)
        self.assertEqual(r.leases_in_multi_lease_lengths, 3)
        self.assertEqual(r.max_leases_per_length, 3)
        self.assertEqual(
            r.singleton_lengths + r.multi_lease_lengths,
            r.distinct_lengths)
        self.assertEqual(
            (r.lengths_with_owned, r.lengths_with_released,
             r.lengths_with_invalid_owner,
             r.lengths_with_multiple_owner_states),
            (3, 1, 1, 1))
        code, payload, text = run_cli(
            "coordination", "--db", self.path,
            "lease-resource-length-breadth-report")
        self.assertEqual(code, 0)
        self.assertEqual(payload["distinct_lengths"], 3)
        self.assertNotIn("alice", text)
        self.assertNotIn("res-a", text)
        self.assertNotIn("longer-resource", text)

    def test_duplicate_resources_each_join(self):
        self.raw(
            ("CREATE TABLE leases(resource, owner)", ()),
            ("INSERT INTO leases VALUES"
             "('dup','alice'),('dup',NULL)", ()))
        r = coordination_lease_resource_length_breadth(
            self.path)
        self.assertEqual(
            (r.leases, r.joined_leases, r.distinct_lengths,
             r.multi_lease_lengths, r.max_leases_per_length,
             r.lengths_with_multiple_owner_states),
            (2, 2, 1, 1, 2, 1))

    def test_empty_missing_malformed_partial(self):
        self.check_empty(
            coordination_lease_resource_length_breadth)
        self.check_missing_and_malformed(
            coordination_lease_resource_length_breadth,
            "lease-resource-length-breadth-report",
            "CREATE TABLE leases(resource)")


class KeyLengthBreadth(Case):
    def test_breadth_state_precedence_and_reconciliation(self):
        self.raw(
            ("CREATE TABLE tool_ledger(key, state)", ()),
            ("INSERT INTO tool_ledger VALUES"
             "('key-a','reserved'),('key-b','settled'),"
             "('key-c','unknown'),"
             "('longer-key','released'),"
             "('k','mystery'),('kk',NULL),"
             "('kkk',X'7265736572766564'),('kkkk',42),"
             "('bad key!','reserved'),(NULL,'settled'),"
             "(42,'unknown'),(X'6b6579','reserved'),"
             "('','reserved')", ()))
        r = coordination_ledger_key_length_breadth(self.path)
        self.assertEqual(
            (r.ledger_rows, r.joined_rows,
             r.invalid_key_rows), (13, 8, 5))
        self.assertEqual(r.joined_rows + r.invalid_key_rows,
                         r.ledger_rows)
        # lengths: 5 x3 rows, 10, 1, 2, 3, 4
        self.assertEqual(r.distinct_lengths, 6)
        self.assertEqual(r.singleton_lengths, 5)
        self.assertEqual(r.multi_row_lengths, 1)
        self.assertEqual(r.rows_in_multi_row_lengths, 3)
        self.assertEqual(r.max_rows_per_length, 3)
        self.assertEqual(
            r.singleton_lengths + r.multi_row_lengths,
            r.distinct_lengths)
        # writer 'unknown' (length 5) is not unknown_state;
        # invalid-key rows never classify a state
        self.assertEqual(
            (r.lengths_with_reserved, r.lengths_with_settled,
             r.lengths_with_released, r.lengths_with_unknown,
             r.lengths_with_unknown_state,
             r.lengths_with_multiple_states),
            (1, 1, 1, 1, 4, 1))
        code, payload, text = run_cli(
            "coordination", "--db", self.path,
            "ledger-key-length-breadth-report")
        self.assertEqual(code, 0)
        self.assertEqual(payload["distinct_lengths"], 6)
        self.assertNotIn("key-a", text)
        self.assertNotIn("longer-key", text)
        self.assertNotIn("mystery", text)

    def test_duplicate_keys_each_join(self):
        self.raw(
            ("CREATE TABLE tool_ledger(key, state)", ()),
            ("INSERT INTO tool_ledger VALUES"
             "('dup','reserved'),('dup','mystery')", ()))
        r = coordination_ledger_key_length_breadth(self.path)
        self.assertEqual(
            (r.ledger_rows, r.joined_rows,
             r.distinct_lengths, r.multi_row_lengths,
             r.max_rows_per_length,
             r.lengths_with_unknown_state,
             r.lengths_with_multiple_states),
            (2, 2, 1, 1, 2, 1, 1))

    def test_empty_missing_malformed_partial(self):
        self.check_empty(
            coordination_ledger_key_length_breadth)
        self.check_missing_and_malformed(
            coordination_ledger_key_length_breadth,
            "ledger-key-length-breadth-report",
            "CREATE TABLE tool_ledger(key)")


class NameLengthBreadth(Case):
    def test_breadth_cursor_overlap_and_reconciliation(self):
        self.raw(
            ("CREATE TABLE subscriptions(name, cursor)", ()),
            ("INSERT INTO subscriptions VALUES"
             "('sub-a',0),('sub-b',7),('sub-c',-1),"
             "('longer-name',3),('s',0),"
             "('ss',1.0),('sss','0'),('ssss',NULL),"
             "('bad name!',0),(NULL,5),(42,0),"
             "(X'737562',0),('',0)", ()))
        r = coordination_subscription_name_length_breadth(
            self.path)
        self.assertEqual(
            (r.subscriptions, r.joined_subscriptions,
             r.invalid_name_subscriptions), (13, 8, 5))
        self.assertEqual(
            r.joined_subscriptions
            + r.invalid_name_subscriptions, r.subscriptions)
        # lengths: 5 x3 subscriptions, 11, 1, 2, 3, 4
        self.assertEqual(r.distinct_lengths, 6)
        self.assertEqual(r.singleton_lengths, 5)
        self.assertEqual(r.multi_subscription_lengths, 1)
        self.assertEqual(
            r.subscriptions_in_multi_subscription_lengths, 3)
        self.assertEqual(r.max_subscriptions_per_length, 3)
        self.assertEqual(
            r.singleton_lengths
            + r.multi_subscription_lengths,
            r.distinct_lengths)
        # strict storage: 1.0, '0', NULL and -1 are invalid
        self.assertEqual(
            (r.lengths_with_zero_cursor,
             r.lengths_with_positive_cursor,
             r.lengths_with_invalid_cursor,
             r.lengths_with_multiple_cursor_states),
            (2, 2, 4, 1))
        code, payload, text = run_cli(
            "coordination", "--db", self.path,
            "subscription-name-length-breadth-report")
        self.assertEqual(code, 0)
        self.assertEqual(payload["distinct_lengths"], 6)
        self.assertNotIn("sub-a", text)
        self.assertNotIn("longer-name", text)

    def test_duplicate_names_each_join(self):
        # Unlike 25.2, grouping is by length, not identity:
        # no duplicate class, both rows join.
        self.raw(
            ("CREATE TABLE subscriptions(name, cursor)", ()),
            ("INSERT INTO subscriptions VALUES"
             "('dup',0),('dup',0)", ()))
        r = coordination_subscription_name_length_breadth(
            self.path)
        self.assertEqual(
            (r.subscriptions, r.joined_subscriptions,
             r.distinct_lengths,
             r.multi_subscription_lengths,
             r.max_subscriptions_per_length,
             r.lengths_with_zero_cursor,
             r.lengths_with_multiple_cursor_states),
            (2, 2, 1, 1, 2, 1, 0))

    def test_empty_missing_malformed_partial(self):
        self.check_empty(
            coordination_subscription_name_length_breadth)
        self.check_missing_and_malformed(
            coordination_subscription_name_length_breadth,
            "subscription-name-length-breadth-report",
            "CREATE TABLE subscriptions(name)")


if __name__ == "__main__":
    unittest.main()
