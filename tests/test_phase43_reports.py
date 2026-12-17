"""Phase 43.1-43.3: owner+expiry / state+cost / tombstone id+seq combined lengths."""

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
    coordination_lease_owner_expiry_combined_length_breadth,
    coordination_ledger_state_cost_combined_length_breadth,
    coordination_outbox_tombstone_id_seq_combined_length_breadth)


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


class LeaseOwnerExpiry(Case):
    def test_breadth(self):
        fn = coordination_lease_owner_expiry_combined_length_breadth
        self.raw(("CREATE TABLE leases(owner, expires_at, resource)", ()),
          ("""INSERT INTO leases VALUES
              ('zz-a',0.5,'res-a'),('zz-bb',9.9,'bad x!'),
              ('s',100.0,42),('zz-d',99,'res-d'),
              ('bad x!',1,'res-e'),('zz-f',-1,'res-f'),
              (NULL,5,'res-g'),(42,5,'res-h'),
              ('zz-i',NULL,'res-i'),('zz-j','9','res-j')""", ()))
        r = fn(self.path)
        # joined sums 5+1=6, 6+1=7, 1+3=4, 5+2=7 (collision at 7);
        # resource classified only for joined
        self.assertEqual(
            (r.leases, r.joined_leases, r.invalid_leases), (10, 4, 6))
        self.assertEqual(r.joined_leases + r.invalid_leases, r.leases)
        self.assertEqual(
            (r.distinct_lengths, r.singleton_lengths,
             r.multi_lease_lengths, r.leases_in_multi_lease_lengths,
             r.max_leases_per_length), (3, 2, 1, 2, 2))
        self.assertEqual(
            (r.lengths_with_valid_resource,
             r.lengths_with_invalid_resource,
             r.lengths_with_multiple_resource_states), (2, 2, 1))
        code, _, text = run_cli(
            "coordination", "--db", self.path,
            "lease-owner-expiry-combined-length-breadth-report")
        self.assertEqual(code, 0)
        self.assertNotIn("zz-a", text)
        self.assertNotIn("res-a", text)

    def test_empty_missing(self):
        fn = coordination_lease_owner_expiry_combined_length_breadth
        self.check_empty(fn)
        self.check_missing_and_malformed(
            fn, "lease-owner-expiry-combined-length-breadth-report",
            "CREATE TABLE leases(owner, expires_at)")


class LedgerStateCost(Case):
    def test_breadth(self):
        fn = coordination_ledger_state_cost_combined_length_breadth
        self.raw(("CREATE TABLE tool_ledger(state, cost, tool)", ()),
          ("""INSERT INTO tool_ledger VALUES
              ('zz-a',0,'tool-a'),('zz-bb',9,'bad x!'),
              ('',100,42),('zz-d',99,'tool-d'),
              (42,1,'tool-e'),('zz-f',-1,'tool-f'),
              ('zz-g',1.0,'tool-g'),(NULL,5,'tool-h'),
              ('zz-i',NULL,'tool-i'),('zz-j','9','tool-j')""", ()))
        r = fn(self.path)
        # joined sums 5+1=6, 6+1=7, 0+3=3, 5+2=7; empty state joins;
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
            "ledger-state-cost-combined-length-breadth-report")
        self.assertEqual(code, 0)
        self.assertNotIn("zz-a", text)
        self.assertNotIn("tool-a", text)

    def test_empty_missing(self):
        fn = coordination_ledger_state_cost_combined_length_breadth
        self.check_empty(fn)
        self.check_missing_and_malformed(
            fn, "ledger-state-cost-combined-length-breadth-report",
            "CREATE TABLE tool_ledger(state, cost)")


class OutboxTombstoneIdSeq(Case):
    def test_breadth(self):
        fn = coordination_outbox_tombstone_id_seq_combined_length_breadth
        good = "a" * 64
        self.raw(
            ("CREATE TABLE outbox_tombstones(event_id, seq, digest)", ()),
            ("""INSERT INTO outbox_tombstones VALUES
                ('evt-a',0,?),('evt-bb',9,'short'),('e',100,42),
                ('evt-d',99,NULL),('bad x!',1,?),('evt-f',-1,?),
                ('evt-g',1.0,?),(42,9,?),('evt-i',NULL,?),
                ('evt-j','9',?)""",
             (good, good, good, good, good, good, good)))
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
        self.assertEqual(
            (r.lengths_with_valid_digest,
             r.lengths_with_other_text_digest,
             r.lengths_with_non_text_digest,
             r.lengths_with_multiple_digest_states), (1, 1, 2, 1))
        code, _, text = run_cli(
            "coordination", "--db", self.path,
            "outbox-tombstone-id-seq-combined-length-breadth-report")
        self.assertEqual(code, 0)
        self.assertNotIn("evt-a", text)
        self.assertNotIn(good, text)

    def test_empty_missing(self):
        fn = coordination_outbox_tombstone_id_seq_combined_length_breadth
        self.check_empty(fn)
        self.check_missing_and_malformed(
            fn, "outbox-tombstone-id-seq-combined-length-breadth-report",
            "CREATE TABLE outbox_tombstones(event_id, seq)")
