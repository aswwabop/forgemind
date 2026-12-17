"""Phase 42.1-42.3: name+cursor / sub+attempts / id+seq combined lengths."""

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
    coordination_delivery_sub_attempts_combined_length_breadth,
    coordination_outbox_id_seq_combined_length_breadth,
    coordination_subscription_name_cursor_combined_length_breadth)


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



class SubscriptionNameCursor(Case):
    def test_breadth(self):
        fn = coordination_subscription_name_cursor_combined_length_breadth
        self.raw(("CREATE TABLE subscriptions(name, cursor)", ()),
          ("""INSERT INTO subscriptions VALUES
              ('zz-a',0),('zz-bb',9),('s',100),('zz-d',99),
              ('bad x!',1),('zz-f',-1),('zz-g',1.0),(42,5),
              ('zz-i',NULL),('zz-j','9')""", ()))
        r = fn(self.path)
        # joined sums 5+1=6, 6+1=7, 1+3=4, 5+2=7 (collision at 7)
        self.assertEqual(
            (r.subscriptions, r.joined_subscriptions,
             r.invalid_subscriptions), (10, 4, 6))
        self.assertEqual(
            r.joined_subscriptions + r.invalid_subscriptions,
            r.subscriptions)
        self.assertEqual(
            (r.distinct_lengths, r.singleton_lengths,
             r.multi_subscription_lengths,
             r.subscriptions_in_multi_subscription_lengths,
             r.max_subscriptions_per_length), (3, 2, 1, 2, 2))
        code, _, text = run_cli(
            "coordination", "--db", self.path,
            "subscription-name-cursor-combined-length-breadth-report")
        self.assertEqual(code, 0)
        self.assertNotIn("zz-a", text)

    def test_empty_missing(self):
        fn = coordination_subscription_name_cursor_combined_length_breadth
        self.check_empty(fn)
        self.check_missing_and_malformed(
            fn, "subscription-name-cursor-combined-length-breadth-report",
            "CREATE TABLE subscriptions(name)")


class DeliverySubAttempts(Case):
    def test_breadth(self):
        fn = coordination_delivery_sub_attempts_combined_length_breadth
        self.raw(("CREATE TABLE deliveries(sub, attempts, seq)", ()),
          ("""INSERT INTO deliveries VALUES
              ('zz-a',0,0),('zz-bb',9,5),('s',100,-1),
              ('zz-d',99,'x'),('bad x!',1,0),('zz-f',-1,0),
              ('zz-g',1.0,0),(42,5,0),('zz-i',NULL,0),
              ('zz-j','9',0)""", ()))
        r = fn(self.path)
        # joined sums 5+1=6, 6+1=7, 1+3=4, 5+2=7; seq classified
        # only for joined (invalid rows' seq 0 never counted)
        self.assertEqual(
            (r.deliveries, r.joined_deliveries, r.invalid_deliveries),
            (10, 4, 6))
        self.assertEqual(r.joined_deliveries + r.invalid_deliveries,
                         r.deliveries)
        self.assertEqual(
            (r.distinct_lengths, r.singleton_lengths,
             r.multi_delivery_lengths,
             r.deliveries_in_multi_delivery_lengths,
             r.max_deliveries_per_length), (3, 2, 1, 2, 2))
        self.assertEqual(
            (r.lengths_with_zero_seq, r.lengths_with_positive_seq,
             r.lengths_with_invalid_seq,
             r.lengths_with_multiple_seq_states), (1, 1, 2, 1))
        code, _, text = run_cli(
            "coordination", "--db", self.path,
            "delivery-sub-attempts-combined-length-breadth-report")
        self.assertEqual(code, 0)
        self.assertNotIn("zz-a", text)

    def test_empty_missing(self):
        fn = coordination_delivery_sub_attempts_combined_length_breadth
        self.check_empty(fn)
        self.check_missing_and_malformed(
            fn, "delivery-sub-attempts-combined-length-breadth-report",
            "CREATE TABLE deliveries(sub, attempts)")


class OutboxIdSeq(Case):
    def test_breadth(self):
        fn = coordination_outbox_id_seq_combined_length_breadth
        good = "a" * 64
        self.raw(
            ("CREATE TABLE outbox(event_id, seq, digest)", ()),
            ("""INSERT INTO outbox VALUES
                ('evt-a',0,?),('evt-bb',9,'short'),('e',100,42),
                ('evt-d',99,NULL),('bad x!',1,?),('evt-f',-1,?),
                ('evt-g',1.0,?),(42,9,?),('evt-i',NULL,?),
                ('evt-j','9',?)""",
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
            "outbox-id-seq-combined-length-breadth-report")
        self.assertEqual(code, 0)
        self.assertNotIn("evt-a", text)
        self.assertNotIn(good, text)

    def test_empty_missing(self):
        fn = coordination_outbox_id_seq_combined_length_breadth
        self.check_empty(fn)
        self.check_missing_and_malformed(
            fn, "outbox-id-seq-combined-length-breadth-report",
            "CREATE TABLE outbox(event_id, seq)")
