"""Phase 36.1-36.3: attempts digit / digest / state length."""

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
    coordination_delivery_attempts_digit_length_breadth,
    coordination_ledger_state_length_breadth,
    coordination_outbox_digest_length_breadth)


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





class DeliveryAttemptsDigitLengthBreadth(Case):
    def test_breadth_overlap_and_reconciliation(self):
        fn = coordination_delivery_attempts_digit_length_breadth
        self.raw(
            ("CREATE TABLE deliveries(sub, attempts)", ()),
            ("INSERT INTO deliveries VALUES('sub-a',0),('sub-b',9),('bad x!',5),(NULL,42),('sub-c',99),('bad x!',100),('sub-d',1000),('sub-e',-1),('sub-f',1.0),('sub-g','7'),('sub-h',NULL),('sub-i',X'37')", ()))
        r = fn(self.path)
        self.assertEqual(
            (r.deliveries, r.joined_deliveries,
             r.invalid_attempts_deliveries), (12, 7, 5))
        self.assertEqual(r.joined_deliveries
                         + r.invalid_attempts_deliveries,
                         r.deliveries)
        self.assertEqual(
            (r.distinct_digit_lengths,
             r.singleton_digit_lengths,
             r.multi_delivery_digit_lengths,
             r.deliveries_in_multi_delivery_digit_lengths,
             r.max_deliveries_per_digit_length), (4, 2, 2, 5, 3))
        self.assertEqual(
            (r.digit_lengths_with_valid_sub,
             r.digit_lengths_with_invalid_sub,
             r.digit_lengths_with_multiple_sub_states), (3, 3, 2))
        code, payload, text = run_cli(
            "coordination", "--db", self.path,
            "delivery-attempts-digit-length-breadth-report")
        self.assertEqual(code, 0)
        self.assertEqual(payload["distinct_digit_lengths"], 4)
        self.assertNotIn("sub-a", text)

    def test_duplicate_values_each_join(self):
        fn = coordination_delivery_attempts_digit_length_breadth
        self.raw(
            ("CREATE TABLE deliveries(sub, attempts)", ()),
            ("INSERT INTO deliveries VALUES"
             "('sub-a',42),('bad x!',42)", ()))
        r = fn(self.path)
        self.assertEqual(
            (r.deliveries, r.joined_deliveries,
             r.distinct_digit_lengths,
             r.multi_delivery_digit_lengths,
             r.max_deliveries_per_digit_length,
             r.digit_lengths_with_multiple_sub_states),
            (2, 2, 1, 1, 2, 1))

    def test_empty_missing_malformed_partial(self):
        fn = coordination_delivery_attempts_digit_length_breadth
        self.check_empty(fn)
        self.check_missing_and_malformed(
            fn, "delivery-attempts-digit-length-breadth-report",
            "CREATE TABLE deliveries(attempts)")


class OutboxDigestLengthBreadth(Case):
    def test_breadth_overlap_and_reconciliation(self):
        fn = coordination_outbox_digest_length_breadth
        self.raw(
            ("CREATE TABLE outbox(topic, digest)", ()),
            ("INSERT INTO outbox VALUES('topic-a',''),('topic-b','a'),('bad x!','b'),(NULL,'cc'),('topic-c','dd'),('bad x!','eee'),('topic-d','ffff'),('topic-e',NULL),('topic-f',7),('topic-g',1.0),('topic-h',X'61')", ()))
        r = fn(self.path)
        self.assertEqual(
            (r.events, r.joined_events, r.invalid_digest_events),
            (11, 7, 4))
        self.assertEqual(r.joined_events + r.invalid_digest_events,
                         r.events)
        # lengths: 0, 1x2, 2x2, 3, 4 (empty/non-hex text joins)
        self.assertEqual(
            (r.distinct_lengths, r.singleton_lengths,
             r.multi_event_lengths,
             r.events_in_multi_event_lengths,
             r.max_events_per_length), (5, 3, 2, 4, 2))
        self.assertEqual(
            (r.lengths_with_valid_topic,
             r.lengths_with_invalid_topic,
             r.lengths_with_multiple_topic_states), (4, 3, 2))
        code, payload, text = run_cli(
            "coordination", "--db", self.path,
            "outbox-digest-length-breadth-report")
        self.assertEqual(code, 0)
        self.assertEqual(payload["distinct_lengths"], 5)
        self.assertNotIn("topic-a", text)
        self.assertNotIn("ffff", text)

    def test_duplicate_values_each_join(self):
        fn = coordination_outbox_digest_length_breadth
        self.raw(
            ("CREATE TABLE outbox(topic, digest)", ()),
            ("INSERT INTO outbox VALUES"
             "('topic-a','aa'),('bad x!','aa')", ()))
        r = fn(self.path)
        self.assertEqual(
            (r.events, r.joined_events, r.distinct_lengths,
             r.multi_event_lengths, r.max_events_per_length,
             r.lengths_with_multiple_topic_states),
            (2, 2, 1, 1, 2, 1))

    def test_empty_missing_malformed_partial(self):
        fn = coordination_outbox_digest_length_breadth
        self.check_empty(fn)
        self.check_missing_and_malformed(
            fn, "outbox-digest-length-breadth-report",
            "CREATE TABLE outbox(digest)")


class LedgerStateLengthBreadth(Case):
    def test_breadth_overlap_and_reconciliation(self):
        fn = coordination_ledger_state_length_breadth
        self.raw(
            ("CREATE TABLE tool_ledger(tool, state)", ()),
            ("INSERT INTO tool_ledger VALUES('tool-a',''),('tool-b','a'),('bad x!','b'),(NULL,'cc'),('tool-c','dd'),('bad x!','eee'),('tool-d','ffff'),('tool-e',NULL),('tool-f',7),('tool-g',1.0),('tool-h',X'61')", ()))
        r = fn(self.path)
        self.assertEqual(
            (r.entries, r.joined_entries,
             r.invalid_state_entries), (11, 7, 4))
        self.assertEqual(r.joined_entries + r.invalid_state_entries,
                         r.entries)
        self.assertEqual(
            (r.distinct_lengths, r.singleton_lengths,
             r.multi_entry_lengths,
             r.entries_in_multi_entry_lengths,
             r.max_entries_per_length), (5, 3, 2, 4, 2))
        self.assertEqual(
            (r.lengths_with_valid_tool,
             r.lengths_with_invalid_tool,
             r.lengths_with_multiple_tool_states), (4, 3, 2))
        code, payload, text = run_cli(
            "coordination", "--db", self.path,
            "ledger-state-length-breadth-report")
        self.assertEqual(code, 0)
        self.assertEqual(payload["distinct_lengths"], 5)
        self.assertNotIn("tool-a", text)

    def test_duplicate_values_each_join(self):
        fn = coordination_ledger_state_length_breadth
        self.raw(
            ("CREATE TABLE tool_ledger(tool, state)", ()),
            ("INSERT INTO tool_ledger VALUES"
             "('tool-a','aa'),('bad x!','aa')", ()))
        r = fn(self.path)
        self.assertEqual(
            (r.entries, r.joined_entries, r.distinct_lengths,
             r.multi_entry_lengths, r.max_entries_per_length,
             r.lengths_with_multiple_tool_states),
            (2, 2, 1, 1, 2, 1))

    def test_empty_missing_malformed_partial(self):
        fn = coordination_ledger_state_length_breadth
        self.check_empty(fn)
        self.check_missing_and_malformed(
            fn, "ledger-state-length-breadth-report",
            "CREATE TABLE tool_ledger(state)")


if __name__ == "__main__":
    unittest.main()
