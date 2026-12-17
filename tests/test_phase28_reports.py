"""Phase 28.1-28.3: expiry/window-start/topic-length breadth."""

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
    coordination_lease_expiry_breadth,
    coordination_ledger_window_start_breadth,
    coordination_outbox_topic_length_breadth)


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


class ExpiryBreadth(Case):
    def test_breadth_numeric_equality_and_reconciliation(self):
        self.raw(
            ("CREATE TABLE leases(owner, expires_at)", ()),
            ("INSERT INTO leases VALUES"
             "('alice', 1000),('bob', 1000.0),(NULL, 1000.0),"
             "('bad owner!', 2000.5),('carol', 3000),"
             "('dave', '1000'),('erin', NULL),"
             "('frank', 9e999),('gina', X'01')", ()))
        r = coordination_lease_expiry_breadth(self.path)
        self.assertEqual(
            (r.leases, r.joined_leases,
             r.invalid_expiry_leases), (9, 5, 4))
        self.assertEqual(r.joined_leases
                         + r.invalid_expiry_leases, r.leases)
        # 1000 and 1000.0 are one instant
        self.assertEqual(r.distinct_expiries, 3)
        self.assertEqual(r.singleton_expiries, 2)
        self.assertEqual(r.multi_lease_expiries, 1)
        self.assertEqual(r.leases_in_multi_lease_expiries, 3)
        self.assertEqual(r.max_leases_per_expiry, 3)
        self.assertEqual(
            (r.expiries_with_owned, r.expiries_with_released,
             r.expiries_with_invalid_owner,
             r.expiries_with_multiple_owner_states),
            (2, 1, 1, 1))
        code, payload, text = run_cli(
            "coordination", "--db", self.path,
            "lease-expiry-breadth-report")
        self.assertEqual(code, 0)
        self.assertEqual(payload["distinct_expiries"], 3)
        self.assertNotIn("alice", text)
        self.assertNotIn("1000", text)

    def test_empty_missing_malformed_partial(self):
        self.check_empty(coordination_lease_expiry_breadth)
        self.check_missing_and_malformed(
            coordination_lease_expiry_breadth,
            "lease-expiry-breadth-report",
            "CREATE TABLE leases(owner)")


class WindowStartBreadth(Case):
    def test_breadth_precedence_and_numeric_equality(self):
        self.raw(
            ("CREATE TABLE tool_ledger(tool, state,"
             " window_start, window_seconds)", ()),
            ("INSERT INTO tool_ledger VALUES"
             "('t1','reserved',NULL,NULL),"
             "('t1','settled',1000,60),"
             "('t2','reserved',1000.0,3600),"
             "('t2','released',2000.0,60),"
             "('bad tool!','reserved',1000,60),"
             "('t3','mystery',1000,60),"
             "('t3','reserved',NULL,60),"
             "('t3','reserved',1000,NULL),"
             "('t3','reserved',1000,0),"
             "('t3','reserved','1000',60)", ()))
        r = coordination_ledger_window_start_breadth(self.path)
        self.assertEqual(
            (r.ledger_rows, r.lifetime_rows, r.windowed_rows,
             r.skipped_ledger_rows, r.unknown_state_rows,
             r.invalid_window_rows), (10, 1, 3, 1, 1, 4))
        self.assertEqual(
            r.lifetime_rows + r.windowed_rows
            + r.skipped_ledger_rows + r.unknown_state_rows
            + r.invalid_window_rows, r.ledger_rows)
        # 1000 and 1000.0 are one start
        self.assertEqual(r.distinct_starts, 2)
        self.assertEqual(r.singleton_starts, 1)
        self.assertEqual(r.multi_row_starts, 1)
        self.assertEqual(r.rows_in_multi_row_starts, 2)
        self.assertEqual(r.max_rows_per_start, 2)
        self.assertEqual(
            (r.starts_with_reserved, r.starts_with_settled,
             r.starts_with_released, r.starts_with_unknown,
             r.starts_with_multiple_states),
            (1, 1, 1, 0, 1))
        self.assertFalse(r.legacy)
        code, payload, text = run_cli(
            "coordination", "--db", self.path,
            "ledger-window-start-breadth-report")
        self.assertEqual(code, 0)
        self.assertEqual(payload["distinct_starts"], 2)
        self.assertNotIn("1000", text)
        self.assertNotIn("t1", text)

    def test_legacy_all_lifetime(self):
        self.raw(
            ("CREATE TABLE tool_ledger(tool, state)", ()),
            ("INSERT INTO tool_ledger VALUES"
             "('t1','reserved'),('t2','settled')", ()))
        r = coordination_ledger_window_start_breadth(self.path)
        self.assertTrue(r.legacy)
        self.assertEqual(
            (r.lifetime_rows, r.windowed_rows,
             r.distinct_starts), (2, 0, 0))

    def test_empty_missing_malformed_partial(self):
        self.check_empty(
            coordination_ledger_window_start_breadth)
        self.check_missing_and_malformed(
            coordination_ledger_window_start_breadth,
            "ledger-window-start-breadth-report",
            "CREATE TABLE tool_ledger(tool)")


class TopicLengthBreadth(Case):
    def test_breadth_and_reconciliation(self):
        self.raw(
            ("CREATE TABLE outbox(topic, payload)", ()),
            ("INSERT INTO outbox VALUES"
             "('news', X'01'),('mail', X'02'),"
             "('chat', 'text'),('alerts', X'03'),"
             "('a', NULL),"
             "('bad topic!', X'04'),(NULL, X'05'),"
             "(42, X'06')", ()))
        r = coordination_outbox_topic_length_breadth(self.path)
        self.assertEqual(
            (r.events, r.joined_events,
             r.invalid_topic_events), (8, 5, 3))
        self.assertEqual(r.joined_events
                         + r.invalid_topic_events, r.events)
        # lengths: 4 x3 events, 6, 1
        self.assertEqual(r.distinct_lengths, 3)
        self.assertEqual(r.singleton_lengths, 2)
        self.assertEqual(r.multi_event_lengths, 1)
        self.assertEqual(r.events_in_multi_event_lengths, 3)
        self.assertEqual(r.max_events_per_length, 3)
        self.assertEqual(
            (r.lengths_with_blob_payload,
             r.lengths_with_invalid_payload,
             r.lengths_with_multiple_payload_states),
            (2, 2, 1))
        code, payload, text = run_cli(
            "coordination", "--db", self.path,
            "outbox-topic-length-breadth-report")
        self.assertEqual(code, 0)
        self.assertEqual(payload["distinct_lengths"], 3)
        self.assertNotIn("news", text)
        self.assertNotIn("alerts", text)

    def test_empty_missing_malformed_partial(self):
        self.check_empty(
            coordination_outbox_topic_length_breadth)
        self.check_missing_and_malformed(
            coordination_outbox_topic_length_breadth,
            "outbox-topic-length-breadth-report",
            "CREATE TABLE outbox(topic)")


if __name__ == "__main__":
    unittest.main()
