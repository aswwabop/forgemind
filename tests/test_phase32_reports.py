"""Phase 32.1-32.3: tombstone lengths / seq digit length."""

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
    coordination_delivery_seq_digit_length_breadth,
    coordination_ledger_tombstone_key_length_breadth,
    coordination_outbox_tombstone_event_id_length_breadth)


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


class OutboxTombstoneEventIdLengthBreadth(Case):
    def test_breadth_topic_overlap_and_reconciliation(self):
        fn = coordination_outbox_tombstone_event_id_length_breadth
        self.raw(
            ("CREATE TABLE outbox_tombstones(event_id, topic)",
             ()),
            ("INSERT INTO outbox_tombstones VALUES"
             "('evt-a','topic-a'),('evt-b','bad topic!'),"
             "('evt-c',NULL),('longer-event','topic-b'),"
             "('e','t'),('bad id!','topic-c'),(NULL,'topic-d'),"
             "(42,'topic-e'),(X'657674','topic-f'),"
             "('','topic-g'),('éé','topic-h')", ()))
        r = fn(self.path)
        self.assertEqual(
            (r.tombstones, r.joined_tombstones,
             r.invalid_event_id_tombstones), (11, 5, 6))
        self.assertEqual(r.joined_tombstones
                         + r.invalid_event_id_tombstones,
                         r.tombstones)
        # lengths: 5 x3, 12, 1
        self.assertEqual(
            (r.distinct_lengths, r.singleton_lengths,
             r.multi_tombstone_lengths,
             r.tombstones_in_multi_tombstone_lengths,
             r.max_tombstones_per_length), (3, 2, 1, 3, 3))
        self.assertEqual(
            (r.lengths_with_valid_topic,
             r.lengths_with_invalid_topic,
             r.lengths_with_multiple_topic_states), (3, 1, 1))
        code, payload, text = run_cli(
            "coordination", "--db", self.path,
            "outbox-tombstone-event-id-length-breadth-report")
        self.assertEqual(code, 0)
        self.assertEqual(payload["distinct_lengths"], 3)
        self.assertNotIn("evt-a", text)
        self.assertNotIn("topic-a", text)

    def test_duplicate_ids_each_join(self):
        fn = coordination_outbox_tombstone_event_id_length_breadth
        self.raw(
            ("CREATE TABLE outbox_tombstones(event_id, topic)",
             ()),
            ("INSERT INTO outbox_tombstones VALUES"
             "('dup','topic-a'),('dup','bad topic!')", ()))
        r = fn(self.path)
        self.assertEqual(
            (r.tombstones, r.joined_tombstones,
             r.distinct_lengths, r.multi_tombstone_lengths,
             r.max_tombstones_per_length,
             r.lengths_with_multiple_topic_states),
            (2, 2, 1, 1, 2, 1))

    def test_empty_missing_malformed_partial(self):
        fn = coordination_outbox_tombstone_event_id_length_breadth
        self.check_empty(fn)
        self.check_missing_and_malformed(
            fn,
            "outbox-tombstone-event-id-length-breadth-report",
            "CREATE TABLE outbox_tombstones(event_id)")


class LedgerTombstoneKeyLengthBreadth(Case):
    def test_breadth_digest_overlap_and_reconciliation(self):
        fn = coordination_ledger_tombstone_key_length_breadth
        d64 = "a" * 64
        self.raw(
            ("CREATE TABLE tool_ledger_tombstones(key, digest)",
             ()),
            ("INSERT INTO tool_ledger_tombstones VALUES(?, ?)",
             ("key-a", d64)),
            ("INSERT INTO tool_ledger_tombstones VALUES"
             "('key-b','short'),('key-c',NULL),"
             "('longer-key',''),('k',?),"
             "('bad key!',?), (NULL,?), (42,?),"
             "(X'6b6579',?), ('',?)",
             ("B" * 64, d64, d64, d64, d64, d64)))
        # fix non-text digest rows: integer/real/blob
        self.raw(
            ("INSERT INTO tool_ledger_tombstones VALUES"
             "('kk',42),('kkk',1.5),('kkkk',X'616263')", ()))
        r = fn(self.path)
        self.assertEqual(
            (r.tombstones, r.joined_tombstones,
             r.invalid_key_tombstones), (13, 8, 5))
        self.assertEqual(r.joined_tombstones
                         + r.invalid_key_tombstones,
                         r.tombstones)
        # lengths: 5 x3, 10, 1, 2, 3, 4
        self.assertEqual(
            (r.distinct_lengths, r.singleton_lengths,
             r.multi_tombstone_lengths,
             r.tombstones_in_multi_tombstone_lengths,
             r.max_tombstones_per_length), (6, 5, 1, 3, 3))
        self.assertEqual(
            (r.lengths_with_valid_digest,
             r.lengths_with_other_text_digest,
             r.lengths_with_non_text_digest,
             r.lengths_with_multiple_digest_states),
            (1, 3, 4, 1))
        code, payload, text = run_cli(
            "coordination", "--db", self.path,
            "ledger-tombstone-key-length-breadth-report")
        self.assertEqual(code, 0)
        self.assertEqual(payload["distinct_lengths"], 6)
        self.assertNotIn("key-a", text)
        self.assertNotIn(d64, text)

    def test_duplicate_keys_each_join(self):
        fn = coordination_ledger_tombstone_key_length_breadth
        self.raw(
            ("CREATE TABLE tool_ledger_tombstones(key, digest)",
             ()),
            ("INSERT INTO tool_ledger_tombstones VALUES"
             "('dup',?),('dup','short')", ("a" * 64,)))
        r = fn(self.path)
        self.assertEqual(
            (r.tombstones, r.joined_tombstones,
             r.distinct_lengths, r.multi_tombstone_lengths,
             r.max_tombstones_per_length,
             r.lengths_with_multiple_digest_states),
            (2, 2, 1, 1, 2, 1))

    def test_empty_missing_malformed_partial(self):
        fn = coordination_ledger_tombstone_key_length_breadth
        self.check_empty(fn)
        self.check_missing_and_malformed(
            fn, "ledger-tombstone-key-length-breadth-report",
            "CREATE TABLE tool_ledger_tombstones(key)")


class DeliverySeqDigitLengthBreadth(Case):
    def test_breadth_attempts_overlap_and_reconciliation(self):
        fn = coordination_delivery_seq_digit_length_breadth
        self.raw(
            ("CREATE TABLE deliveries(seq, attempts)", ()),
            ("INSERT INTO deliveries VALUES"
             "(0,0),(7,3),(9,-1),(42,0),(100,2),(999,1.0),"
             "(1000,'0'),(5,NULL),"
             "(-1,0),(1.0,0),('7',0),(NULL,0),(X'37',0)",
             ()))
        r = fn(self.path)
        self.assertEqual(
            (r.deliveries, r.joined_deliveries,
             r.invalid_seq_deliveries), (13, 8, 5))
        self.assertEqual(r.joined_deliveries
                         + r.invalid_seq_deliveries,
                         r.deliveries)
        # digit lengths: 1 x4, 2, 3 x2, 4
        self.assertEqual(
            (r.distinct_digit_lengths,
             r.singleton_digit_lengths,
             r.multi_delivery_digit_lengths,
             r.deliveries_in_multi_delivery_digit_lengths,
             r.max_deliveries_per_digit_length),
            (4, 2, 2, 6, 4))
        self.assertEqual(
            (r.digit_lengths_with_zero_attempts,
             r.digit_lengths_with_positive_attempts,
             r.digit_lengths_with_invalid_attempts,
             r.digit_lengths_with_multiple_attempt_states),
            (2, 2, 3, 2))
        code, payload, text = run_cli(
            "coordination", "--db", self.path,
            "delivery-seq-digit-length-breadth-report")
        self.assertEqual(code, 0)
        self.assertEqual(payload["distinct_digit_lengths"], 4)

    def test_duplicate_seqs_each_join(self):
        fn = coordination_delivery_seq_digit_length_breadth
        self.raw(
            ("CREATE TABLE deliveries(seq, attempts)", ()),
            ("INSERT INTO deliveries VALUES(42,0),(42,1)", ()))
        r = fn(self.path)
        self.assertEqual(
            (r.deliveries, r.joined_deliveries,
             r.distinct_digit_lengths,
             r.multi_delivery_digit_lengths,
             r.max_deliveries_per_digit_length,
             r.digit_lengths_with_multiple_attempt_states),
            (2, 2, 1, 1, 2, 1))

    def test_empty_missing_malformed_partial(self):
        fn = coordination_delivery_seq_digit_length_breadth
        self.check_empty(fn)
        self.check_missing_and_malformed(
            fn, "delivery-seq-digit-length-breadth-report",
            "CREATE TABLE deliveries(seq)")


if __name__ == "__main__":
    unittest.main()
