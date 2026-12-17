"""Phase 41.1-41.3: owner+token / tool+cost / topic+seq combined lengths."""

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
    coordination_lease_owner_token_combined_length_breadth,
    coordination_ledger_tool_cost_combined_length_breadth,
    coordination_outbox_topic_seq_combined_length_breadth)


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


class LeaseOwnerToken(Case):
    def test_breadth(self):
        fn = coordination_lease_owner_token_combined_length_breadth
        self.raw(("CREATE TABLE leases(resource, owner, token)", ()),
          ("""INSERT INTO leases VALUES
              ('res-a','own-a',1),('res-bb',NULL,9),('bad x!','o',100),
              ('res-d','own-d',99),('res-e','bad x!',1),('res-f','own-f',0),
              ('res-g','own-g',1.0),(42,'own-h',5),('res-i','own-i',NULL),
              ('res-j','own-j','9'),('res-k',NULL,'x')""", ()))
        r = fn(self.path)
        # joined sums 5+1=6, 1+3=4 (invalid resource), 5+1=6, 5+2=7;
        # NULL owners released first even with invalid token
        self.assertEqual(
            (r.leases, r.joined_leases, r.released_leases,
             r.invalid_leases), (11, 4, 2, 5))
        self.assertEqual(
            r.joined_leases + r.released_leases + r.invalid_leases,
            r.leases)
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
            "lease-owner-token-combined-length-breadth-report")
        self.assertEqual(code, 0)
        self.assertNotIn("res-a", text)
        self.assertNotIn("own-a", text)

    def test_empty_missing(self):
        fn = coordination_lease_owner_token_combined_length_breadth
        self.check_empty(fn)
        self.check_missing_and_malformed(
            fn, "lease-owner-token-combined-length-breadth-report",
            "CREATE TABLE leases(resource, owner)")


class LedgerToolCost(Case):
    def test_breadth(self):
        fn = coordination_ledger_tool_cost_combined_length_breadth
        self.raw(("CREATE TABLE tool_ledger(tool, cost, state)", ()),
          ("""INSERT INTO tool_ledger VALUES
              ('tool-a',0,'reserved'),('tool-bb',9,'weird'),('t',100,42),
              ('tool-d',99,'settled'),('bad x!',1,'reserved'),
              ('tool-f',-1,'reserved'),('tool-g',1.0,'reserved'),
              (42,5,'reserved'),('tool-i',NULL,'reserved'),
              ('tool-j','9','reserved')""", ()))
        r = fn(self.path)
        # joined sums 6+1=7, 7+1=8, 1+3=4, 6+2=8
        self.assertEqual((r.entries, r.joined_entries, r.invalid_entries),
                         (10, 4, 6))
        self.assertEqual(r.joined_entries + r.invalid_entries, r.entries)
        self.assertEqual(
            (r.distinct_lengths, r.singleton_lengths,
             r.multi_entry_lengths, r.entries_in_multi_entry_lengths,
             r.max_entries_per_length), (3, 2, 1, 2, 2))
        self.assertEqual(
            (r.lengths_with_known_state,
             r.lengths_with_other_text_state,
             r.lengths_with_non_text_state,
             r.lengths_with_multiple_state_states), (2, 1, 1, 1))
        code, _, text = run_cli(
            "coordination", "--db", self.path,
            "ledger-tool-cost-combined-length-breadth-report")
        self.assertEqual(code, 0)
        self.assertNotIn("tool-a", text)

    def test_empty_missing(self):
        fn = coordination_ledger_tool_cost_combined_length_breadth
        self.check_empty(fn)
        self.check_missing_and_malformed(
            fn, "ledger-tool-cost-combined-length-breadth-report",
            "CREATE TABLE tool_ledger(tool, cost)")


class OutboxTopicSeq(Case):
    def test_breadth(self):
        fn = coordination_outbox_topic_seq_combined_length_breadth
        good = "a" * 64
        self.raw(
            ("CREATE TABLE outbox(topic, seq, digest)", ()),
            ("""INSERT INTO outbox VALUES
                ('top-a',0,?),('top-bb',9,'short'),('t',100,42),
                ('top-d',99,NULL),('bad x!',1,?),('top-f',-1,?),
                ('top-g',1.0,?),(42,9,?),('top-i',NULL,?),
                ('top-j','9',?)""",
             (good, good, good, good, good, good, good)))
        r = fn(self.path)
        # joined sums 5+1=6, 6+1=7, 1+3=4, 5+2=7
        self.assertEqual(
            (r.events, r.joined_events, r.invalid_events), (10, 4, 6))
        self.assertEqual(r.joined_events + r.invalid_events, r.events)
        self.assertEqual(
            (r.distinct_lengths, r.singleton_lengths,
             r.multi_event_lengths, r.events_in_multi_event_lengths,
             r.max_events_per_length), (3, 2, 1, 2, 2))
        self.assertEqual(
            (r.lengths_with_valid_digest,
             r.lengths_with_other_text_digest,
             r.lengths_with_non_text_digest,
             r.lengths_with_multiple_digest_states), (1, 1, 2, 1))
        code, _, text = run_cli(
            "coordination", "--db", self.path,
            "outbox-topic-seq-combined-length-breadth-report")
        self.assertEqual(code, 0)
        self.assertNotIn("top-a", text)
        self.assertNotIn(good, text)

    def test_empty_missing(self):
        fn = coordination_outbox_topic_seq_combined_length_breadth
        self.check_empty(fn)
        self.check_missing_and_malformed(
            fn, "outbox-topic-seq-combined-length-breadth-report",
            "CREATE TABLE outbox(topic, seq)")
