"""Phase 44.1-44.3: resource+expiry / key+state / tombstone name+cursor."""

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
    coordination_lease_resource_expiry_combined_length_breadth,
    coordination_ledger_key_state_combined_length_breadth,
    coordination_subscription_tombstone_name_cursor_combined_length_breadth
    as tombstone_name_cursor)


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

    def check_missing_and_malformed(self, fn, command, partial_sql):
        missing = os.path.join(self.tmp.name, "nope.db")
        with self.assertRaises(CoordinationError) as ctx:
            fn(missing)
        self.assertEqual(ctx.exception.code, "coordination_db_missing")
        self.assertFalse(os.path.exists(missing))
        code, _, _ = run_cli("coordination", "--db", missing, command)
        self.assertEqual(code, 2)
        self.assertFalse(os.path.exists(missing))
        garbage = os.path.join(self.tmp.name, "garbage.db")
        with open(garbage, "wb") as fh:
            fh.write(b"not a sqlite database" * 8)
        with self.assertRaises(CoordinationError) as ctx:
            fn(garbage)
        self.assertEqual(ctx.exception.code,
                         "coordination_db_unavailable")
        code, _, _ = run_cli("coordination", "--db", garbage, command)
        self.assertEqual(code, 2)
        partial = os.path.join(self.tmp.name, "partial.db")
        self.raw((partial_sql, ()), path=partial)
        with self.assertRaises(CoordinationError) as ctx:
            fn(partial)
        self.assertEqual(ctx.exception.code,
                         "coordination_db_unavailable")
        code, _, _ = run_cli("coordination", "--db", partial, command)
        self.assertEqual(code, 2)

    def check_empty(self, fn):
        self.raw(("CREATE TABLE unrelated(x)", ()))
        r = fn(self.path)
        self.assertTrue(all(v in (0, False) for v in vars(r).values()))


class LeaseResourceExpiry(Case):
    def test_breadth(self):
        fn = coordination_lease_resource_expiry_combined_length_breadth
        self.raw(("CREATE TABLE leases(resource, expires_at, owner)", ()),
          ("""INSERT INTO leases VALUES
              ('zz-a',0.5,'own-a'),('zz-bb',9.9,NULL),
              ('s',100.0,42),('zz-d',99,'own-d'),
              ('bad x!',1,'own-e'),('zz-f',-1,'own-f'),
              (NULL,5,'own-g'),(42,5,'own-h'),
              ('zz-i',NULL,'own-i'),('zz-j','9','own-j')""", ()))
        r = fn(self.path)
        # joined sums 5+1=6, 6+1=7, 1+3=4, 5+2=7 (collision at 7);
        # owner classified only for joined (valid/released/invalid)
        self.assertEqual(
            (r.leases, r.joined_leases, r.invalid_leases), (10, 4, 6))
        self.assertEqual(r.joined_leases + r.invalid_leases, r.leases)
        self.assertEqual(
            (r.distinct_lengths, r.singleton_lengths,
             r.multi_lease_lengths, r.leases_in_multi_lease_lengths,
             r.max_leases_per_length), (3, 2, 1, 2, 2))
        self.assertEqual(
            (r.lengths_with_valid_owner,
             r.lengths_with_released_owner,
             r.lengths_with_invalid_owner,
             r.lengths_with_multiple_owner_states), (2, 1, 1, 1))
        code, _, text = run_cli(
            "coordination", "--db", self.path,
            "lease-resource-expiry-combined-length-breadth-report")
        self.assertEqual(code, 0)
        self.assertNotIn("zz-a", text)
        self.assertNotIn("own-a", text)

    def test_empty_missing(self):
        fn = coordination_lease_resource_expiry_combined_length_breadth
        self.check_empty(fn)
        self.check_missing_and_malformed(
            fn, "lease-resource-expiry-combined-length-breadth-report",
            "CREATE TABLE leases(resource, expires_at)")


class LedgerKeyState(Case):
    def test_breadth(self):
        fn = coordination_ledger_key_state_combined_length_breadth
        self.raw(("CREATE TABLE tool_ledger(key, state, tool)", ()),
          ("""INSERT INTO tool_ledger VALUES
              ('zz-a','s','tool-a'),('zz-bb','s','bad x!'),
              ('k','',42),('zz-d','ab','tool-d'),
              ('bad x!','s','tool-e'),('zz-f',42,'tool-f'),
              (42,'s','tool-g'),(NULL,'s','tool-h'),
              ('zz-i',NULL,'tool-i'),('zz-j',1.0,'tool-j')""", ()))
        r = fn(self.path)
        # joined sums 5+1=6, 6+1=7, 1+0=1, 5+2=7; empty state joins;
        # tool classified only for joined
        self.assertEqual(
            (r.entries, r.joined_entries, r.invalid_entries), (10, 4, 6))
        self.assertEqual(r.joined_entries + r.invalid_entries, r.entries)
        self.assertEqual(
            (r.distinct_lengths, r.singleton_lengths,
             r.multi_entry_lengths, r.entries_in_multi_entry_lengths,
             r.max_entries_per_length), (3, 2, 1, 2, 2))
        self.assertEqual(
            (r.lengths_with_valid_tool, r.lengths_with_invalid_tool,
             r.lengths_with_multiple_tool_states), (2, 2, 1))
        code, _, text = run_cli(
            "coordination", "--db", self.path,
            "ledger-key-state-combined-length-breadth-report")
        self.assertEqual(code, 0)
        self.assertNotIn("zz-a", text)
        self.assertNotIn("tool-a", text)

    def test_empty_missing(self):
        fn = coordination_ledger_key_state_combined_length_breadth
        self.check_empty(fn)
        self.check_missing_and_malformed(
            fn, "ledger-key-state-combined-length-breadth-report",
            "CREATE TABLE tool_ledger(key, state)")


class SubscriptionTombstoneNameCursor(Case):
    def test_breadth(self):
        fn = tombstone_name_cursor
        self.raw(
            ("CREATE TABLE subscription_tombstones(name, cursor)", ()),
            ("""INSERT INTO subscription_tombstones VALUES
                ('zz-a',0),('zz-bb',9),('s',100),('zz-d',99),
                ('bad x!',1),('zz-f',-1),('zz-g',1.0),(42,9),
                ('zz-i',NULL),('zz-j','9')""", ()))
        r = fn(self.path)
        # joined sums 5+1=6, 6+1=7, 1+3=4, 5+2=7
        self.assertEqual(
            (r.tombstones, r.joined_tombstones, r.invalid_tombstones),
            (10, 4, 6))
        self.assertEqual(
            r.joined_tombstones + r.invalid_tombstones, r.tombstones)
        self.assertEqual(
            (r.distinct_lengths, r.singleton_lengths,
             r.multi_tombstone_lengths,
             r.tombstones_in_multi_tombstone_lengths,
             r.max_tombstones_per_length), (3, 2, 1, 2, 2))
        code, _, text = run_cli(
            "coordination", "--db", self.path,
            "subscription-tombstone-name-cursor-"
            "combined-length-breadth-report")
        self.assertEqual(code, 0)
        self.assertNotIn("zz-a", text)

    def test_empty_missing(self):
        fn = tombstone_name_cursor
        self.check_empty(fn)
        self.check_missing_and_malformed(
            fn,
            "subscription-tombstone-name-cursor-"
            "combined-length-breadth-report",
            "CREATE TABLE subscription_tombstones(name)")
