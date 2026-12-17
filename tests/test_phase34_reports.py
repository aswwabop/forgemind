"""Phase 34.1-34.3: tombstone cursor/seq digits, digest length."""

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
    coordination_outbox_tombstone_digest_length_breadth,
    coordination_outbox_tombstone_seq_digit_length_breadth,
    coordination_subscription_tombstone_cursor_digit_length_breadth
    as cursor_digit_breadth)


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


class SubscriptionTombstoneCursorDigitLengthBreadth(Case):
    def test_breadth_name_overlap_and_reconciliation(self):
        fn = cursor_digit_breadth
        self.raw(
            ("CREATE TABLE subscription_tombstones"
             "(name, cursor)", ()),
            ("INSERT INTO subscription_tombstones VALUES"
             "('sub-a',0),('sub-b',9),('bad name!',5),"
             "(NULL,42),('sub-c',99),('bad name!',100),"
             "('sub-d',1000),('sub-e',-1),('sub-f',1.0),"
             "('sub-g','7'),('sub-h',NULL),"
             "('sub-i',X'37')", ()))
        r = fn(self.path)
        self.assertEqual(
            (r.tombstones, r.joined_tombstones,
             r.invalid_cursor_tombstones), (12, 7, 5))
        self.assertEqual(r.joined_tombstones
                         + r.invalid_cursor_tombstones,
                         r.tombstones)
        # digit lengths: 1 x3, 2 x2, 3, 4 (0 is one digit)
        self.assertEqual(
            (r.distinct_digit_lengths,
             r.singleton_digit_lengths,
             r.multi_tombstone_digit_lengths,
             r.tombstones_in_multi_tombstone_digit_lengths,
             r.max_tombstones_per_digit_length),
            (4, 2, 2, 5, 3))
        self.assertEqual(
            (r.digit_lengths_with_valid_name,
             r.digit_lengths_with_invalid_name,
             r.digit_lengths_with_multiple_name_states),
            (3, 3, 2))
        code, payload, text = run_cli(
            "coordination", "--db", self.path,
            "subscription-tombstone-cursor-digit-length-"
            "breadth-report")
        self.assertEqual(code, 0)
        self.assertEqual(payload["distinct_digit_lengths"], 4)
        self.assertNotIn("sub-a", text)

    def test_duplicate_cursors_each_join(self):
        fn = cursor_digit_breadth
        self.raw(
            ("CREATE TABLE subscription_tombstones"
             "(name, cursor)", ()),
            ("INSERT INTO subscription_tombstones VALUES"
             "('sub-a',42),('bad name!',42)", ()))
        r = fn(self.path)
        self.assertEqual(
            (r.tombstones, r.joined_tombstones,
             r.distinct_digit_lengths,
             r.multi_tombstone_digit_lengths,
             r.max_tombstones_per_digit_length,
             r.digit_lengths_with_multiple_name_states),
            (2, 2, 1, 1, 2, 1))

    def test_empty_missing_malformed_partial(self):
        fn = cursor_digit_breadth
        self.check_empty(fn)
        self.check_missing_and_malformed(
            fn,
            "subscription-tombstone-cursor-digit-length-"
            "breadth-report",
            "CREATE TABLE subscription_tombstones(cursor)")


class OutboxTombstoneSeqDigitLengthBreadth(Case):
    def test_breadth_event_id_overlap_and_reconciliation(self):
        fn = coordination_outbox_tombstone_seq_digit_length_breadth
        self.raw(
            ("CREATE TABLE outbox_tombstones(event_id, seq)",
             ()),
            ("INSERT INTO outbox_tombstones VALUES"
             "('evt-a',1),('evt-b',9),('bad id!',5),"
             "(NULL,42),('evt-c',99),('bad id!',100),"
             "('evt-d',1000),('evt-e',0),('evt-f',-1),"
             "('evt-g',1.0),('evt-h','7'),('evt-i',NULL),"
             "('evt-j',X'37')", ()))
        r = fn(self.path)
        self.assertEqual(
            (r.tombstones, r.joined_tombstones,
             r.invalid_seq_tombstones), (13, 7, 6))
        self.assertEqual(r.joined_tombstones
                         + r.invalid_seq_tombstones,
                         r.tombstones)
        # digit lengths: 1 x3, 2 x2, 3, 4 (0 never joins)
        self.assertEqual(
            (r.distinct_digit_lengths,
             r.singleton_digit_lengths,
             r.multi_tombstone_digit_lengths,
             r.tombstones_in_multi_tombstone_digit_lengths,
             r.max_tombstones_per_digit_length),
            (4, 2, 2, 5, 3))
        self.assertEqual(
            (r.digit_lengths_with_valid_event_id,
             r.digit_lengths_with_invalid_event_id,
             r.digit_lengths_with_multiple_event_id_states),
            (3, 3, 2))
        code, payload, text = run_cli(
            "coordination", "--db", self.path,
            "outbox-tombstone-seq-digit-length-breadth-report")
        self.assertEqual(code, 0)
        self.assertEqual(payload["distinct_digit_lengths"], 4)
        self.assertNotIn("evt-a", text)

    def test_duplicate_seqs_each_join(self):
        fn = coordination_outbox_tombstone_seq_digit_length_breadth
        self.raw(
            ("CREATE TABLE outbox_tombstones(event_id, seq)",
             ()),
            ("INSERT INTO outbox_tombstones VALUES"
             "('evt-a',42),('bad id!',42)", ()))
        r = fn(self.path)
        self.assertEqual(
            (r.tombstones, r.joined_tombstones,
             r.distinct_digit_lengths,
             r.multi_tombstone_digit_lengths,
             r.max_tombstones_per_digit_length,
             r.digit_lengths_with_multiple_event_id_states),
            (2, 2, 1, 1, 2, 1))

    def test_empty_missing_malformed_partial(self):
        fn = coordination_outbox_tombstone_seq_digit_length_breadth
        self.check_empty(fn)
        self.check_missing_and_malformed(
            fn,
            "outbox-tombstone-seq-digit-length-breadth-report",
            "CREATE TABLE outbox_tombstones(seq)")


class OutboxTombstoneDigestLengthBreadth(Case):
    def test_breadth_topic_overlap_and_reconciliation(self):
        fn = coordination_outbox_tombstone_digest_length_breadth
        d64 = "a" * 64
        self.raw(
            ("CREATE TABLE outbox_tombstones(topic, digest)",
             ()),
            ("INSERT INTO outbox_tombstones VALUES(?, ?)",
             ("topic-a", d64)),
            ("INSERT INTO outbox_tombstones VALUES(?, ?)",
             ("bad topic!", d64)),
            ("INSERT INTO outbox_tombstones VALUES(?, ?)",
             ("longer-topic", "x\x00z")),
            ("INSERT INTO outbox_tombstones VALUES"
             "('topic-b','short'),('topic-c',''),"
             "(NULL,'ab'),('t','cd'),('topic-d',NULL),"
             "('topic-e',42),('topic-f',1.5),"
             "('topic-g',X'616263')", ()))
        r = fn(self.path)
        self.assertEqual(
            (r.tombstones, r.joined_tombstones,
             r.invalid_digest_tombstones), (11, 7, 4))
        self.assertEqual(r.joined_tombstones
                         + r.invalid_digest_tombstones,
                         r.tombstones)
        # lengths: 64 x2, 5, 0, 3 (embedded NUL counted), 2 x2
        self.assertEqual(
            (r.distinct_lengths, r.singleton_lengths,
             r.multi_tombstone_lengths,
             r.tombstones_in_multi_tombstone_lengths,
             r.max_tombstones_per_length), (5, 3, 2, 4, 2))
        self.assertEqual(
            (r.lengths_with_valid_topic,
             r.lengths_with_invalid_topic,
             r.lengths_with_multiple_topic_states), (5, 2, 2))
        code, payload, text = run_cli(
            "coordination", "--db", self.path,
            "outbox-tombstone-digest-length-breadth-report")
        self.assertEqual(code, 0)
        self.assertEqual(payload["distinct_lengths"], 5)
        self.assertNotIn("topic-a", text)
        self.assertNotIn(d64, text)

    def test_duplicate_digests_each_join(self):
        fn = coordination_outbox_tombstone_digest_length_breadth
        self.raw(
            ("CREATE TABLE outbox_tombstones(topic, digest)",
             ()),
            ("INSERT INTO outbox_tombstones VALUES"
             "('topic-a','dup'),('bad topic!','dup')", ()))
        r = fn(self.path)
        self.assertEqual(
            (r.tombstones, r.joined_tombstones,
             r.distinct_lengths, r.multi_tombstone_lengths,
             r.max_tombstones_per_length,
             r.lengths_with_multiple_topic_states),
            (2, 2, 1, 1, 2, 1))

    def test_empty_missing_malformed_partial(self):
        fn = coordination_outbox_tombstone_digest_length_breadth
        self.check_empty(fn)
        self.check_missing_and_malformed(
            fn, "outbox-tombstone-digest-length-breadth-report",
            "CREATE TABLE outbox_tombstones(digest)")


if __name__ == "__main__":
    unittest.main()
