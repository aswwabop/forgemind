"""Phase 33.1-33.3: tombstone secondary lengths / token digits."""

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
    coordination_lease_token_digit_length_breadth,
    coordination_ledger_tombstone_digest_length_breadth,
    coordination_outbox_tombstone_topic_length_breadth)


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


class OutboxTombstoneTopicLengthBreadth(Case):
    def test_breadth_event_id_overlap_and_reconciliation(self):
        fn = coordination_outbox_tombstone_topic_length_breadth
        self.raw(
            ("CREATE TABLE outbox_tombstones(event_id, topic)",
             ()),
            ("INSERT INTO outbox_tombstones VALUES"
             "('evt-a','topic-a'),('bad id!','topic-b'),"
             "(NULL,'topic-c'),('evt-d','longer-topic'),"
             "('e','t'),('evt-f','bad topic!'),"
             "('evt-g',NULL),('evt-h',42),"
             "('evt-i',X'746f706963'),('evt-j',''),"
             "('evt-k','éé')", ()))
        r = fn(self.path)
        self.assertEqual(
            (r.tombstones, r.joined_tombstones,
             r.invalid_topic_tombstones), (11, 5, 6))
        self.assertEqual(r.joined_tombstones
                         + r.invalid_topic_tombstones,
                         r.tombstones)
        # lengths: 7 x3, 12, 1
        self.assertEqual(
            (r.distinct_lengths, r.singleton_lengths,
             r.multi_tombstone_lengths,
             r.tombstones_in_multi_tombstone_lengths,
             r.max_tombstones_per_length), (3, 2, 1, 3, 3))
        self.assertEqual(
            (r.lengths_with_valid_event_id,
             r.lengths_with_invalid_event_id,
             r.lengths_with_multiple_event_id_states),
            (3, 1, 1))
        code, payload, text = run_cli(
            "coordination", "--db", self.path,
            "outbox-tombstone-topic-length-breadth-report")
        self.assertEqual(code, 0)
        self.assertEqual(payload["distinct_lengths"], 3)
        self.assertNotIn("evt-a", text)
        self.assertNotIn("topic-a", text)

    def test_duplicate_topics_each_join(self):
        fn = coordination_outbox_tombstone_topic_length_breadth
        self.raw(
            ("CREATE TABLE outbox_tombstones(event_id, topic)",
             ()),
            ("INSERT INTO outbox_tombstones VALUES"
             "('evt-a','dup'),('bad id!','dup')", ()))
        r = fn(self.path)
        self.assertEqual(
            (r.tombstones, r.joined_tombstones,
             r.distinct_lengths, r.multi_tombstone_lengths,
             r.max_tombstones_per_length,
             r.lengths_with_multiple_event_id_states),
            (2, 2, 1, 1, 2, 1))

    def test_empty_missing_malformed_partial(self):
        fn = coordination_outbox_tombstone_topic_length_breadth
        self.check_empty(fn)
        self.check_missing_and_malformed(
            fn,
            "outbox-tombstone-topic-length-breadth-report",
            "CREATE TABLE outbox_tombstones(topic)")


class LedgerTombstoneDigestLengthBreadth(Case):
    def test_breadth_key_overlap_and_reconciliation(self):
        fn = coordination_ledger_tombstone_digest_length_breadth
        d64 = "a" * 64
        self.raw(
            ("CREATE TABLE tool_ledger_tombstones(key, digest)",
             ()),
            ("INSERT INTO tool_ledger_tombstones VALUES(?, ?)",
             ("key-a", d64)),
            ("INSERT INTO tool_ledger_tombstones VALUES(?, ?)",
             ("bad key!", d64)),
            ("INSERT INTO tool_ledger_tombstones VALUES"
             "('key-b','short'),('key-c',''),"
             "('longer-key','xyz'),(NULL,'ab'),('k','cd'),"
             "('kk',NULL),('kkk',42),('kkkk',1.5),"
             "('kkkkk',X'616263')", ()))
        r = fn(self.path)
        self.assertEqual(
            (r.tombstones, r.joined_tombstones,
             r.invalid_digest_tombstones), (11, 7, 4))
        self.assertEqual(r.joined_tombstones
                         + r.invalid_digest_tombstones,
                         r.tombstones)
        # lengths: 64 x2, 5, 0, 3, 2 x2
        self.assertEqual(
            (r.distinct_lengths, r.singleton_lengths,
             r.multi_tombstone_lengths,
             r.tombstones_in_multi_tombstone_lengths,
             r.max_tombstones_per_length), (5, 3, 2, 4, 2))
        self.assertEqual(
            (r.lengths_with_valid_key,
             r.lengths_with_invalid_key,
             r.lengths_with_multiple_key_states), (5, 2, 2))
        code, payload, text = run_cli(
            "coordination", "--db", self.path,
            "ledger-tombstone-digest-length-breadth-report")
        self.assertEqual(code, 0)
        self.assertEqual(payload["distinct_lengths"], 5)
        self.assertNotIn("key-a", text)
        self.assertNotIn(d64, text)

    def test_duplicate_digests_each_join(self):
        fn = coordination_ledger_tombstone_digest_length_breadth
        self.raw(
            ("CREATE TABLE tool_ledger_tombstones(key, digest)",
             ()),
            ("INSERT INTO tool_ledger_tombstones VALUES"
             "('key-a','dup'),('bad key!','dup')", ()))
        r = fn(self.path)
        self.assertEqual(
            (r.tombstones, r.joined_tombstones,
             r.distinct_lengths, r.multi_tombstone_lengths,
             r.max_tombstones_per_length,
             r.lengths_with_multiple_key_states),
            (2, 2, 1, 1, 2, 1))

    def test_empty_missing_malformed_partial(self):
        fn = coordination_ledger_tombstone_digest_length_breadth
        self.check_empty(fn)
        self.check_missing_and_malformed(
            fn, "ledger-tombstone-digest-length-breadth-report",
            "CREATE TABLE tool_ledger_tombstones(digest)")


class LeaseTokenDigitLengthBreadth(Case):
    def test_breadth_owner_overlap_and_reconciliation(self):
        fn = coordination_lease_token_digit_length_breadth
        self.raw(
            ("CREATE TABLE leases(owner, token)", ()),
            ("INSERT INTO leases VALUES"
             "('owner-a',1),('owner-b',9),(NULL,5),"
             "('bad owner!',3),('owner-c',42),(NULL,100),"
             "('bad owner!',999),('owner-e',1000),"
             "('owner-f',0),('owner-g',-1),('owner-h',1.0),"
             "('owner-i','7'),('owner-j',NULL),"
             "('owner-k',X'37')", ()))
        r = fn(self.path)
        self.assertEqual(
            (r.leases, r.joined_leases,
             r.invalid_token_leases), (14, 8, 6))
        self.assertEqual(r.joined_leases
                         + r.invalid_token_leases, r.leases)
        # digit lengths: 1 x4, 2, 3 x2, 4
        self.assertEqual(
            (r.distinct_digit_lengths,
             r.singleton_digit_lengths,
             r.multi_lease_digit_lengths,
             r.leases_in_multi_lease_digit_lengths,
             r.max_leases_per_digit_length), (4, 2, 2, 6, 4))
        self.assertEqual(
            (r.digit_lengths_with_owned,
             r.digit_lengths_with_released,
             r.digit_lengths_with_invalid_owner,
             r.digit_lengths_with_multiple_owner_states),
            (3, 2, 2, 2))
        code, payload, text = run_cli(
            "coordination", "--db", self.path,
            "lease-token-digit-length-breadth-report")
        self.assertEqual(code, 0)
        self.assertEqual(payload["distinct_digit_lengths"], 4)
        self.assertNotIn("owner-a", text)

    def test_duplicate_tokens_each_join(self):
        fn = coordination_lease_token_digit_length_breadth
        self.raw(
            ("CREATE TABLE leases(owner, token)", ()),
            ("INSERT INTO leases VALUES"
             "('owner-a',42),(NULL,42)", ()))
        r = fn(self.path)
        self.assertEqual(
            (r.leases, r.joined_leases,
             r.distinct_digit_lengths,
             r.multi_lease_digit_lengths,
             r.max_leases_per_digit_length,
             r.digit_lengths_with_multiple_owner_states),
            (2, 2, 1, 1, 2, 1))

    def test_empty_missing_malformed_partial(self):
        fn = coordination_lease_token_digit_length_breadth
        self.check_empty(fn)
        self.check_missing_and_malformed(
            fn, "lease-token-digit-length-breadth-report",
            "CREATE TABLE leases(token)")


if __name__ == "__main__":
    unittest.main()
