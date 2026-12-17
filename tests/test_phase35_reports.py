"""Phase 35.1-35.3: live cursor/seq/cost digit length."""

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
    coordination_ledger_cost_digit_length_breadth,
    coordination_outbox_seq_digit_length_breadth,
    coordination_subscription_cursor_digit_length_breadth)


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




class SubscriptionCursorDigitLengthBreadth(Case):
    def test_breadth_overlap_and_reconciliation(self):
        fn = coordination_subscription_cursor_digit_length_breadth
        self.raw(
            ("CREATE TABLE subscriptions(name, cursor)", ()),
            ("INSERT INTO subscriptions VALUES('sub-a',0),('sub-b',9),('bad x!',5),(NULL,42),('sub-c',99),('bad x!',100),('sub-d',1000),('sub-e',-1),('sub-f',1.0),('sub-g','7'),('sub-h',NULL),('sub-i',X'37')", ()))
        r = fn(self.path)
        self.assertEqual(
            (r.subscriptions, r.joined_subscriptions, r.invalid_cursor_subscriptions),
            (12, 7, 5))
        self.assertEqual(r.joined_subscriptions + r.invalid_cursor_subscriptions, r.subscriptions)
        # digit lengths: 1 x3, 2 x2, 3, 4
        self.assertEqual(
            (r.distinct_digit_lengths,
             r.singleton_digit_lengths,
             r.multi_subscription_digit_lengths,
             r.subscriptions_in_multi_subscription_digit_lengths,
             r.max_subscriptions_per_digit_length), (4, 2, 2, 5, 3))
        self.assertEqual(
            (r.digit_lengths_with_valid_name,
             r.digit_lengths_with_invalid_name,
             r.digit_lengths_with_multiple_name_states),
            (3, 3, 2))
        code, payload, text = run_cli(
            "coordination", "--db", self.path, "subscription-cursor-digit-length-breadth-report")
        self.assertEqual(code, 0)
        self.assertEqual(payload["distinct_digit_lengths"], 4)
        self.assertNotIn("sub-a", text)

    def test_duplicate_values_each_join(self):
        fn = coordination_subscription_cursor_digit_length_breadth
        self.raw(
            ("CREATE TABLE subscriptions(name, cursor)", ()),
            ("INSERT INTO subscriptions VALUES"
             "('sub-a',42),('bad x!',42)", ()))
        r = fn(self.path)
        self.assertEqual(
            (r.subscriptions, r.joined_subscriptions,
             r.distinct_digit_lengths,
             r.multi_subscription_digit_lengths,
             r.max_subscriptions_per_digit_length,
             r.digit_lengths_with_multiple_name_states),
            (2, 2, 1, 1, 2, 1))

    def test_empty_missing_malformed_partial(self):
        fn = coordination_subscription_cursor_digit_length_breadth
        self.check_empty(fn)
        self.check_missing_and_malformed(
            fn, "subscription-cursor-digit-length-breadth-report", "CREATE TABLE subscriptions(cursor)")


class OutboxSeqDigitLengthBreadth(Case):
    def test_breadth_overlap_and_reconciliation(self):
        fn = coordination_outbox_seq_digit_length_breadth
        self.raw(
            ("CREATE TABLE outbox(topic, seq)", ()),
            ("INSERT INTO outbox VALUES('topic-a',1),('topic-b',9),('bad x!',5),(NULL,42),('topic-c',99),('bad x!',100),('topic-d',1000),('topic-z',0),('topic-e',-1),('topic-f',1.0),('topic-g','7'),('topic-h',NULL),('topic-i',X'37')", ()))
        r = fn(self.path)
        self.assertEqual(
            (r.events, r.joined_events, r.invalid_seq_events),
            (13, 7, 6))
        self.assertEqual(r.joined_events + r.invalid_seq_events, r.events)
        # digit lengths: 1 x3, 2 x2, 3, 4
        self.assertEqual(
            (r.distinct_digit_lengths,
             r.singleton_digit_lengths,
             r.multi_event_digit_lengths,
             r.events_in_multi_event_digit_lengths,
             r.max_events_per_digit_length), (4, 2, 2, 5, 3))
        self.assertEqual(
            (r.digit_lengths_with_valid_topic,
             r.digit_lengths_with_invalid_topic,
             r.digit_lengths_with_multiple_topic_states),
            (3, 3, 2))
        code, payload, text = run_cli(
            "coordination", "--db", self.path, "outbox-seq-digit-length-breadth-report")
        self.assertEqual(code, 0)
        self.assertEqual(payload["distinct_digit_lengths"], 4)
        self.assertNotIn("topic-a", text)

    def test_duplicate_values_each_join(self):
        fn = coordination_outbox_seq_digit_length_breadth
        self.raw(
            ("CREATE TABLE outbox(topic, seq)", ()),
            ("INSERT INTO outbox VALUES"
             "('topic-a',42),('bad x!',42)", ()))
        r = fn(self.path)
        self.assertEqual(
            (r.events, r.joined_events,
             r.distinct_digit_lengths,
             r.multi_event_digit_lengths,
             r.max_events_per_digit_length,
             r.digit_lengths_with_multiple_topic_states),
            (2, 2, 1, 1, 2, 1))

    def test_empty_missing_malformed_partial(self):
        fn = coordination_outbox_seq_digit_length_breadth
        self.check_empty(fn)
        self.check_missing_and_malformed(
            fn, "outbox-seq-digit-length-breadth-report", "CREATE TABLE outbox(seq)")


class LedgerCostDigitLengthBreadth(Case):
    def test_breadth_overlap_and_reconciliation(self):
        fn = coordination_ledger_cost_digit_length_breadth
        self.raw(
            ("CREATE TABLE tool_ledger(tool, cost)", ()),
            ("INSERT INTO tool_ledger VALUES('tool-a',0),('tool-b',9),('bad x!',5),(NULL,42),('tool-c',99),('bad x!',100),('tool-d',1000),('tool-e',-1),('tool-f',1.0),('tool-g','7'),('tool-h',NULL),('tool-i',X'37')", ()))
        r = fn(self.path)
        self.assertEqual(
            (r.entries, r.joined_entries, r.invalid_cost_entries),
            (12, 7, 5))
        self.assertEqual(r.joined_entries + r.invalid_cost_entries, r.entries)
        # digit lengths: 1 x3, 2 x2, 3, 4
        self.assertEqual(
            (r.distinct_digit_lengths,
             r.singleton_digit_lengths,
             r.multi_entry_digit_lengths,
             r.entries_in_multi_entry_digit_lengths,
             r.max_entries_per_digit_length), (4, 2, 2, 5, 3))
        self.assertEqual(
            (r.digit_lengths_with_valid_tool,
             r.digit_lengths_with_invalid_tool,
             r.digit_lengths_with_multiple_tool_states),
            (3, 3, 2))
        code, payload, text = run_cli(
            "coordination", "--db", self.path, "ledger-cost-digit-length-breadth-report")
        self.assertEqual(code, 0)
        self.assertEqual(payload["distinct_digit_lengths"], 4)
        self.assertNotIn("tool-a", text)

    def test_duplicate_values_each_join(self):
        fn = coordination_ledger_cost_digit_length_breadth
        self.raw(
            ("CREATE TABLE tool_ledger(tool, cost)", ()),
            ("INSERT INTO tool_ledger VALUES"
             "('tool-a',42),('bad x!',42)", ()))
        r = fn(self.path)
        self.assertEqual(
            (r.entries, r.joined_entries,
             r.distinct_digit_lengths,
             r.multi_entry_digit_lengths,
             r.max_entries_per_digit_length,
             r.digit_lengths_with_multiple_tool_states),
            (2, 2, 1, 1, 2, 1))

    def test_empty_missing_malformed_partial(self):
        fn = coordination_ledger_cost_digit_length_breadth
        self.check_empty(fn)
        self.check_missing_and_malformed(
            fn, "ledger-cost-digit-length-breadth-report", "CREATE TABLE tool_ledger(cost)")


if __name__ == "__main__":
    unittest.main()
