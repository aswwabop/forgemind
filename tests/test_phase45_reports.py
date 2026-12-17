"""Phase 45.1-45.3: token+expiry / tool+state / seq+attempts."""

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
    coordination_delivery_seq_attempts_combined_length_breadth,
    coordination_lease_token_expiry_combined_length_breadth,
    coordination_ledger_tool_state_combined_length_breadth)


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


class LeaseTokenExpiry(Case):
    def test_breadth(self):
        fn = coordination_lease_token_expiry_combined_length_breadth
        self.raw(("CREATE TABLE leases(token, expires_at, owner)", ()),
          ("""INSERT INTO leases VALUES
              (12345,0.5,'own-a'),(123456,9.9,NULL),
              (7,100.0,42),(12345,99,'own-d'),
              (0,1,'own-e'),(5,-1,'own-f'),
              (1.0,5,'own-g'),('9',5,'own-h'),
              (9,NULL,'own-i'),(9,'9','own-j')""", ()))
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
            "lease-token-expiry-combined-length-breadth-report")
        self.assertEqual(code, 0)
        self.assertNotIn("own-a", text)
        self.assertNotIn("12345", text)

    def test_empty_missing(self):
        fn = coordination_lease_token_expiry_combined_length_breadth
        self.check_empty(fn)
        self.check_missing_and_malformed(
            fn, "lease-token-expiry-combined-length-breadth-report",
            "CREATE TABLE leases(token, expires_at)")


class LedgerToolState(Case):
    def test_breadth(self):
        fn = coordination_ledger_tool_state_combined_length_breadth
        self.raw(("CREATE TABLE tool_ledger(tool, state, key)", ()),
          ("""INSERT INTO tool_ledger VALUES
              ('zz-a','s','key-a'),('zz-bb','s','bad x!'),
              ('t','',42),('zz-d','ab','key-d'),
              ('bad x!','s','key-e'),('zz-f',42,'key-f'),
              (42,'s','key-g'),(NULL,'s','key-h'),
              ('zz-i',NULL,'key-i'),('zz-j',1.0,'key-j')""", ()))
        r = fn(self.path)
        # joined sums 5+1=6, 6+1=7, 1+0=1, 5+2=7; empty state joins;
        # key classified only for joined
        self.assertEqual(
            (r.entries, r.joined_entries, r.invalid_entries), (10, 4, 6))
        self.assertEqual(r.joined_entries + r.invalid_entries, r.entries)
        self.assertEqual(
            (r.distinct_lengths, r.singleton_lengths,
             r.multi_entry_lengths, r.entries_in_multi_entry_lengths,
             r.max_entries_per_length), (3, 2, 1, 2, 2))
        self.assertEqual(
            (r.lengths_with_valid_key, r.lengths_with_invalid_key,
             r.lengths_with_multiple_key_states), (2, 2, 1))
        code, _, text = run_cli(
            "coordination", "--db", self.path,
            "ledger-tool-state-combined-length-breadth-report")
        self.assertEqual(code, 0)
        self.assertNotIn("zz-a", text)
        self.assertNotIn("key-a", text)

    def test_empty_missing(self):
        fn = coordination_ledger_tool_state_combined_length_breadth
        self.check_empty(fn)
        self.check_missing_and_malformed(
            fn, "ledger-tool-state-combined-length-breadth-report",
            "CREATE TABLE tool_ledger(tool, state)")


class DeliverySeqAttempts(Case):
    def test_breadth(self):
        fn = coordination_delivery_seq_attempts_combined_length_breadth
        self.raw(("CREATE TABLE deliveries(seq, attempts, sub)", ()),
          ("""INSERT INTO deliveries VALUES
              (12345,0,'sub-a'),(123456,9,'bad x!'),
              (0,100,42),(12345,99,'sub-d'),
              (-1,1,'sub-e'),(5,-1,'sub-f'),
              (1.0,5,'sub-g'),('9',5,'sub-h'),
              (9,NULL,'sub-i'),(9,'9','sub-j')""", ()))
        r = fn(self.path)
        # joined sums 5+1=6, 6+1=7, 1+3=4, 5+2=7; zero is one digit;
        # sub classified only for joined
        self.assertEqual(
            (r.deliveries, r.joined_deliveries, r.invalid_deliveries),
            (10, 4, 6))
        self.assertEqual(
            r.joined_deliveries + r.invalid_deliveries, r.deliveries)
        self.assertEqual(
            (r.distinct_lengths, r.singleton_lengths,
             r.multi_delivery_lengths,
             r.deliveries_in_multi_delivery_lengths,
             r.max_deliveries_per_length), (3, 2, 1, 2, 2))
        self.assertEqual(
            (r.lengths_with_valid_sub, r.lengths_with_invalid_sub,
             r.lengths_with_multiple_sub_states), (2, 2, 1))
        code, _, text = run_cli(
            "coordination", "--db", self.path,
            "delivery-seq-attempts-combined-length-breadth-report")
        self.assertEqual(code, 0)
        self.assertNotIn("sub-a", text)
        self.assertNotIn("12345", text)

    def test_empty_missing(self):
        fn = coordination_delivery_seq_attempts_combined_length_breadth
        self.check_empty(fn)
        self.check_missing_and_malformed(
            fn, "delivery-seq-attempts-combined-length-breadth-report",
            "CREATE TABLE deliveries(seq, attempts)")
