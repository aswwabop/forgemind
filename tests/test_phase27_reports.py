"""Phase 27.1-27.3: flag/window/payload breadth reports."""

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
    coordination_delivery_flag_breadth,
    coordination_ledger_window_breadth,
    coordination_outbox_payload_breadth)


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


class FlagBreadth(Case):
    def test_breadth_and_reconciliation(self):
        self.raw(
            ("CREATE TABLE deliveries(sub, seq, attempts,"
             " dead, acked, requeued)", ()),
            ("INSERT INTO deliveries VALUES"
             "('s1',1,0,0,0,0),('s1',2,1,0,0,0),"
             "('s2',1,0,0,1,0),('s2',2,3,1,0,0),"
             "('s3',1,2,1,1,0),('s3',2,1,0,0,1),"
             "('s4',1,1,1,1,1),"
             "('bad sub!',1,0,0,0,0),('s5','x',0,0,0,0),"
             "('s5',1,-1,0,0,0),('s5',2,0,2,0,0),"
             "('s5',3,0,0,0,'yes')", ()))
        r = coordination_delivery_flag_breadth(self.path)
        self.assertEqual(
            (r.deliveries, r.joined_deliveries,
             r.skipped_deliveries), (12, 7, 5))
        self.assertEqual(r.joined_deliveries
                         + r.skipped_deliveries, r.deliveries)
        # combos: pending x2 rows, acked, dead, acked+dead,
        # requeued (0,0,1) and (1,1,1)
        self.assertEqual(r.distinct_flag_combinations, 6)
        self.assertEqual(r.singleton_flag_combinations, 5)
        self.assertEqual(
            r.multi_delivery_flag_combinations, 1)
        self.assertEqual(
            r.deliveries_in_multi_delivery_flag_combinations,
            2)
        self.assertEqual(
            r.max_deliveries_per_flag_combination, 2)
        self.assertEqual(
            (r.pending_combinations, r.acked_combinations,
             r.dead_combinations,
             r.acked_and_dead_combinations,
             r.requeued_combinations), (1, 1, 1, 1, 2))
        self.assertEqual(
            r.pending_combinations + r.acked_combinations
            + r.dead_combinations
            + r.acked_and_dead_combinations
            + r.requeued_combinations,
            r.distinct_flag_combinations)
        self.assertEqual(
            (r.deliveries_in_pending_combinations,
             r.deliveries_in_acked_combinations,
             r.deliveries_in_dead_combinations,
             r.deliveries_in_acked_and_dead_combinations,
             r.deliveries_in_requeued_combinations),
            (2, 1, 1, 1, 2))
        self.assertFalse(r.legacy)
        code, payload, text = run_cli(
            "coordination", "--db", self.path,
            "delivery-flag-breadth-report")
        self.assertEqual(code, 0)
        self.assertEqual(payload["distinct_flag_combinations"],
                         6)
        self.assertNotIn("s1", text)

    def test_legacy(self):
        self.raw(
            ("CREATE TABLE deliveries(sub, seq, attempts,"
             " dead, acked)", ()),
            ("INSERT INTO deliveries VALUES"
             "('s1',1,0,0,0),('s1',2,0,0,1)", ()))
        r = coordination_delivery_flag_breadth(self.path)
        self.assertTrue(r.legacy)
        self.assertEqual(r.requeued_combinations, 0)
        self.assertEqual(r.distinct_flag_combinations, 2)

    def test_empty_missing_malformed_partial(self):
        self.check_empty(coordination_delivery_flag_breadth)
        self.check_missing_and_malformed(
            coordination_delivery_flag_breadth,
            "delivery-flag-breadth-report",
            "CREATE TABLE deliveries(sub, seq)")


class WindowBreadth(Case):
    def test_breadth_precedence_and_numeric_equality(self):
        self.raw(
            ("CREATE TABLE tool_ledger(tool, state,"
             " window_start, window_seconds)", ()),
            ("INSERT INTO tool_ledger VALUES"
             "('t1','reserved',NULL,NULL),"
             "('t1','settled',100.0,60),"
             "('t2','reserved',200.0,60.0),"
             "('t2','released',300.0,3600),"
             "('bad tool!','reserved',NULL,NULL),"
             "('t3','mystery',NULL,NULL),"
             "('t3','reserved',NULL,60),"
             "('t3','reserved',100.0,0),"
             "('t3','reserved',100.0,'60'),"
             "('t3','reserved','x',60)", ()))
        r = coordination_ledger_window_breadth(self.path)
        self.assertEqual(
            (r.ledger_rows, r.lifetime_rows, r.duration_rows,
             r.skipped_ledger_rows, r.unknown_state_rows,
             r.invalid_window_rows), (10, 1, 3, 1, 1, 4))
        self.assertEqual(
            r.lifetime_rows + r.duration_rows
            + r.skipped_ledger_rows + r.unknown_state_rows
            + r.invalid_window_rows, r.ledger_rows)
        # 60 and 60.0 are one duration
        self.assertEqual(r.distinct_durations, 2)
        self.assertEqual(r.singleton_durations, 1)
        self.assertEqual(r.multi_row_durations, 1)
        self.assertEqual(r.rows_in_multi_row_durations, 2)
        self.assertEqual(r.max_rows_per_duration, 2)
        self.assertEqual(
            (r.durations_with_reserved,
             r.durations_with_settled,
             r.durations_with_released,
             r.durations_with_unknown,
             r.durations_with_multiple_states),
            (1, 1, 1, 0, 1))
        self.assertFalse(r.legacy)
        code, payload, text = run_cli(
            "coordination", "--db", self.path,
            "ledger-window-breadth-report")
        self.assertEqual(code, 0)
        self.assertEqual(payload["distinct_durations"], 2)
        self.assertNotIn("3600", text)
        self.assertNotIn("t1", text)

    def test_legacy_all_lifetime(self):
        self.raw(
            ("CREATE TABLE tool_ledger(tool, state)", ()),
            ("INSERT INTO tool_ledger VALUES"
             "('t1','reserved'),('t2','settled')", ()))
        r = coordination_ledger_window_breadth(self.path)
        self.assertTrue(r.legacy)
        self.assertEqual(
            (r.lifetime_rows, r.duration_rows,
             r.distinct_durations), (2, 0, 0))

    def test_empty_missing_malformed_partial(self):
        self.check_empty(coordination_ledger_window_breadth)
        self.check_missing_and_malformed(
            coordination_ledger_window_breadth,
            "ledger-window-breadth-report",
            "CREATE TABLE tool_ledger(tool)")


class PayloadBreadth(Case):
    def test_breadth_and_reconciliation(self):
        self.raw(
            ("CREATE TABLE outbox(topic, payload)", ()),
            ("INSERT INTO outbox VALUES"
             "('news', X'0102'),('news', X'0304'),"
             "('bad topic!', X'0506'),('news', X''),"
             "('news', X'01020304'),"
             "('news', 'text'),('news', NULL),"
             "('news', 42)", ()))
        r = coordination_outbox_payload_breadth(self.path)
        self.assertEqual(
            (r.events, r.joined_events,
             r.invalid_payload_events), (8, 5, 3))
        self.assertEqual(r.joined_events
                         + r.invalid_payload_events, r.events)
        self.assertEqual(r.distinct_lengths, 3)
        self.assertEqual(r.singleton_lengths, 2)
        self.assertEqual(r.multi_event_lengths, 1)
        self.assertEqual(r.events_in_multi_event_lengths, 3)
        self.assertEqual(r.max_events_per_length, 3)
        self.assertEqual(r.zero_length_events, 1)
        self.assertEqual(r.lengths_with_valid_topic, 3)
        self.assertEqual(r.lengths_with_invalid_topic, 1)
        self.assertEqual(
            r.lengths_with_multiple_topic_states, 1)
        code, payload, text = run_cli(
            "coordination", "--db", self.path,
            "outbox-payload-breadth-report")
        self.assertEqual(code, 0)
        self.assertEqual(payload["distinct_lengths"], 3)
        self.assertNotIn("news", text)

    def test_empty_missing_malformed_partial(self):
        self.check_empty(coordination_outbox_payload_breadth)
        self.check_missing_and_malformed(
            coordination_outbox_payload_breadth,
            "outbox-payload-breadth-report",
            "CREATE TABLE outbox(topic)")


if __name__ == "__main__":
    unittest.main()
