"""Phase 31.1-31.3: event-id/digest/tombstone-name length."""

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
    coordination_ledger_digest_length_breadth,
    coordination_outbox_event_id_length_breadth,
    coordination_subscription_tombstone_name_length_breadth)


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


class EventIdLengthBreadth(Case):
    def test_breadth_topic_overlap_and_reconciliation(self):
        self.raw(
            ("CREATE TABLE outbox(event_id, topic)", ()),
            ("INSERT INTO outbox VALUES"
             "('evt-a','topic-a'),('evt-b','bad topic!'),"
             "('evt-c',NULL),('longer-event','topic-b'),"
             "('e','t'),('bad id!','topic-c'),(NULL,'topic-d'),"
             "(42,'topic-e'),(X'657674','topic-f'),"
             "('','topic-g'),('éé','topic-h')", ()))
        r = coordination_outbox_event_id_length_breadth(self.path)
        self.assertEqual(
            (r.events, r.joined_events,
             r.invalid_event_id_events), (11, 5, 6))
        self.assertEqual(r.joined_events
                         + r.invalid_event_id_events, r.events)
        # lengths: 5 x3, 12, 1
        self.assertEqual(
            (r.distinct_lengths, r.singleton_lengths,
             r.multi_event_lengths,
             r.events_in_multi_event_lengths,
             r.max_events_per_length), (3, 2, 1, 3, 3))
        self.assertEqual(
            (r.lengths_with_valid_topic,
             r.lengths_with_invalid_topic,
             r.lengths_with_multiple_topic_states), (3, 1, 1))
        code, payload, text = run_cli(
            "coordination", "--db", self.path,
            "outbox-event-id-length-breadth-report")
        self.assertEqual(code, 0)
        self.assertEqual(payload["distinct_lengths"], 3)
        self.assertNotIn("evt-a", text)
        self.assertNotIn("topic-a", text)

    def test_duplicate_ids_each_join(self):
        self.raw(
            ("CREATE TABLE outbox(event_id, topic)", ()),
            ("INSERT INTO outbox VALUES"
             "('dup','topic-a'),('dup','bad topic!')", ()))
        r = coordination_outbox_event_id_length_breadth(self.path)
        self.assertEqual(
            (r.events, r.joined_events, r.distinct_lengths,
             r.multi_event_lengths, r.max_events_per_length,
             r.lengths_with_multiple_topic_states),
            (2, 2, 1, 1, 2, 1))

    def test_empty_missing_malformed_partial(self):
        self.check_empty(
            coordination_outbox_event_id_length_breadth)
        self.check_missing_and_malformed(
            coordination_outbox_event_id_length_breadth,
            "outbox-event-id-length-breadth-report",
            "CREATE TABLE outbox(event_id)")


class DigestLengthBreadth(Case):
    def test_breadth_state_precedence_and_reconciliation(self):
        d64 = "a" * 64
        self.raw(
            ("CREATE TABLE tool_ledger(digest, state)", ()),
            ("INSERT INTO tool_ledger VALUES(?, 'reserved')",
             (d64,)),
            ("INSERT INTO tool_ledger VALUES(?, 'settled')",
             ("b" * 64,)),
            ("INSERT INTO tool_ledger VALUES(?, 'unknown')",
             ("c" * 64,)),
            ("INSERT INTO tool_ledger VALUES"
             "('short','released'),('','mystery'),"
             "('x',NULL),('yy',X'7265736572766564'),"
             "('zzz',42),(NULL,'reserved'),(42,'settled'),"
             "(1.5,'unknown'),(X'616263','reserved')", ()))
        r = coordination_ledger_digest_length_breadth(self.path)
        self.assertEqual(
            (r.ledger_rows, r.joined_rows,
             r.invalid_digest_rows), (12, 8, 4))
        self.assertEqual(r.joined_rows + r.invalid_digest_rows,
                         r.ledger_rows)
        # lengths: 64 x3, 5, 0, 1, 2, 3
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
            "ledger-digest-length-breadth-report")
        self.assertEqual(code, 0)
        self.assertEqual(payload["distinct_lengths"], 6)
        self.assertNotIn(d64, text)
        self.assertNotIn("mystery", text)

    def test_duplicate_digests_each_join(self):
        self.raw(
            ("CREATE TABLE tool_ledger(digest, state)", ()),
            ("INSERT INTO tool_ledger VALUES"
             "('dup','reserved'),('dup','mystery')", ()))
        r = coordination_ledger_digest_length_breadth(self.path)
        self.assertEqual(
            (r.ledger_rows, r.joined_rows, r.distinct_lengths,
             r.multi_row_lengths, r.max_rows_per_length,
             r.lengths_with_multiple_states),
            (2, 2, 1, 1, 2, 1))

    def test_empty_missing_malformed_partial(self):
        self.check_empty(
            coordination_ledger_digest_length_breadth)
        self.check_missing_and_malformed(
            coordination_ledger_digest_length_breadth,
            "ledger-digest-length-breadth-report",
            "CREATE TABLE tool_ledger(digest)")


class TombstoneNameLengthBreadth(Case):
    def test_breadth_cursor_overlap_and_reconciliation(self):
        fn = coordination_subscription_tombstone_name_length_breadth
        self.raw(
            ("CREATE TABLE subscription_tombstones"
             "(name, cursor)", ()),
            ("INSERT INTO subscription_tombstones VALUES"
             "('sub-a',0),('sub-b',7),('sub-c',-1),"
             "('longer-sub',2),('s',0),('ss',1.0),"
             "('sss','0'),('ssss',NULL),"
             "('bad name!',0),(NULL,5),(42,0),"
             "(X'737562',0),('',0)", ()))
        r = fn(self.path)
        self.assertEqual(
            (r.tombstones, r.joined_tombstones,
             r.invalid_name_tombstones), (13, 8, 5))
        self.assertEqual(r.joined_tombstones
                         + r.invalid_name_tombstones,
                         r.tombstones)
        # lengths: 5 x3, 10, 1, 2, 3, 4
        self.assertEqual(
            (r.distinct_lengths, r.singleton_lengths,
             r.multi_tombstone_lengths,
             r.tombstones_in_multi_tombstone_lengths,
             r.max_tombstones_per_length), (6, 5, 1, 3, 3))
        self.assertEqual(
            (r.lengths_with_zero_cursor,
             r.lengths_with_positive_cursor,
             r.lengths_with_invalid_cursor,
             r.lengths_with_multiple_cursor_states),
            (2, 2, 4, 1))
        code, payload, text = run_cli(
            "coordination", "--db", self.path,
            "subscription-tombstone-name-length-breadth-report")
        self.assertEqual(code, 0)
        self.assertEqual(payload["distinct_lengths"], 6)
        self.assertNotIn("sub-a", text)
        self.assertNotIn("longer-sub", text)

    def test_duplicate_names_each_join(self):
        fn = coordination_subscription_tombstone_name_length_breadth
        self.raw(
            ("CREATE TABLE subscription_tombstones"
             "(name, cursor)", ()),
            ("INSERT INTO subscription_tombstones VALUES"
             "('dup',0),('dup',0)", ()))
        r = fn(self.path)
        self.assertEqual(
            (r.tombstones, r.joined_tombstones,
             r.distinct_lengths, r.multi_tombstone_lengths,
             r.max_tombstones_per_length,
             r.lengths_with_zero_cursor,
             r.lengths_with_multiple_cursor_states),
            (2, 2, 1, 1, 2, 1, 0))

    def test_empty_missing_malformed_partial(self):
        fn = coordination_subscription_tombstone_name_length_breadth
        self.check_empty(fn)
        self.check_missing_and_malformed(
            fn,
            "subscription-tombstone-name-length-breadth-report",
            "CREATE TABLE subscription_tombstones(name)")


if __name__ == "__main__":
    unittest.main()
