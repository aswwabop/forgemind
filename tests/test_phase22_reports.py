"""Phase 22.1-22.3: attempts/state, ledger window/state, digest groups."""

import io
import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

from forgemind.cli import main
from forgemind.coordination import (
    CoordinationError, Outbox, ToolLedger,
    coordination_attempts_state,
    coordination_event_digest_groups,
    coordination_ledger_window_state)


def run_cli(*argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = main(list(argv))
    text = out.getvalue() or err.getvalue()
    return code, json.loads(text) if text.strip() else {}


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

    def check_missing_and_malformed(self, fn, command):
        missing = os.path.join(self.tmp.name, "nope.db")
        with self.assertRaises(CoordinationError) as ctx:
            fn(missing)
        self.assertEqual(ctx.exception.code,
                         "coordination_db_missing")
        self.assertFalse(os.path.exists(missing))
        code, _ = run_cli(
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
        code, _ = run_cli(
            "coordination", "--db", garbage, command)
        self.assertEqual(code, 2)


class TestAttemptsState(Case):
    def seed(self):
        box = Outbox(self.path, max_attempts=2)
        box.subscribe("sub-a")
        for i in (1, 2, 3):
            box.append(f"evt-{i}", "topic-a", {"n": i})
        box.poll("sub-a")
        box.nack("sub-a", 1)          # pending, attempts 1
        box.ack("sub-a", 2)           # acked, attempts 0
        box.nack("sub-a", 3)
        box.nack("sub-a", 3)          # dead, attempts 2
        box.close()
        self.raw(
            # dead with zero attempts: invariant violation
            ("INSERT INTO deliveries VALUES(?,?,?,?,?,?)",
             ("sub-a", 10, 0, 1, 0, 0)),
            # acked_and_dead, positive attempts
            ("INSERT INTO deliveries VALUES(?,?,?,?,?,?)",
             ("sub-a", 11, 3, 1, 1, 0)),
            # requeued pending, zero then positive attempts
            ("INSERT INTO deliveries VALUES(?,?,?,?,?,?)",
             ("sub-a", 12, 0, 0, 0, 1)),
            ("INSERT INTO deliveries VALUES(?,?,?,?,?,?)",
             ("sub-a", 13, 1, 0, 0, 1)),
            # skipped: negative attempts, bad flag, bad sub
            ("INSERT INTO deliveries VALUES(?,?,?,?,?,?)",
             ("sub-a", 14, -1, 0, 0, 0)),
            ("INSERT INTO deliveries VALUES(?,?,?,?,?,?)",
             ("sub-a", 15, 0, 2, 0, 0)),
            ("INSERT INTO deliveries VALUES(?,?,?,?,?,?)",
             ("bad sub!", 16, 0, 0, 0, 0)))

    def test_counts_reconcile(self):
        self.seed()
        r = coordination_attempts_state(self.path)
        self.assertEqual(r.deliveries, 10)
        self.assertEqual(r.pending_zero_attempts, 1)
        self.assertEqual(r.pending_positive_attempts, 2)
        self.assertEqual(r.acked_zero_attempts, 1)
        self.assertEqual(r.acked_positive_attempts, 0)
        self.assertEqual(r.dead_zero_attempts, 1)
        self.assertEqual(r.dead_positive_attempts, 1)
        self.assertEqual(r.acked_and_dead_zero_attempts, 0)
        self.assertEqual(r.acked_and_dead_positive_attempts, 1)
        self.assertEqual(r.requeued_zero_attempts, 1)
        self.assertEqual(r.requeued_positive_attempts, 1)
        self.assertEqual(r.max_attempts_pending, 1)
        self.assertEqual(r.max_attempts_acked, 0)
        self.assertEqual(r.max_attempts_dead, 2)
        self.assertEqual(r.skipped_deliveries, 3)
        self.assertFalse(r.legacy)
        total = (r.pending_zero_attempts
                 + r.pending_positive_attempts
                 + r.acked_zero_attempts
                 + r.acked_positive_attempts
                 + r.dead_zero_attempts
                 + r.dead_positive_attempts
                 + r.acked_and_dead_zero_attempts
                 + r.acked_and_dead_positive_attempts
                 + r.skipped_deliveries)
        self.assertEqual(total, r.deliveries)

    def test_empty_legacy_and_cli(self):
        # Empty DB file with no deliveries table: zeros.
        sqlite3.connect(self.path).close()
        r = coordination_attempts_state(self.path)
        self.assertEqual(r.deliveries, 0)
        self.assertIsNone(r.max_attempts_pending)
        self.assertFalse(r.legacy)
        # Legacy deliveries without requeued column.
        legacy = os.path.join(self.tmp.name, "legacy.db")
        self.raw(
            ("CREATE TABLE deliveries(sub TEXT, seq INTEGER,"
             " attempts INTEGER, dead INTEGER, acked INTEGER)",
             ()),
            ("INSERT INTO deliveries VALUES(?,?,?,?,?)",
             ("sub-a", 1, 0, 0, 0)),
            path=legacy)
        r = coordination_attempts_state(legacy)
        self.assertTrue(r.legacy)
        self.assertEqual(r.pending_zero_attempts, 1)
        self.assertEqual(r.requeued_zero_attempts, 0)
        # CLI, no names leak.
        self.seed()
        code, payload = run_cli(
            "coordination", "--db", self.path,
            "attempts-state-report")
        self.assertEqual(code, 0)
        self.assertEqual(payload["dead_zero_attempts"], 1)
        self.assertNotIn("sub-a", json.dumps(payload))

    def test_missing_and_malformed(self):
        self.check_missing_and_malformed(
            coordination_attempts_state, "attempts-state-report")


class TestLedgerWindowState(Case):
    def seed(self):
        ledger = ToolLedger(self.path)
        ledger.reserve("k-life", "tool-a", 1, 100)
        ledger.reserve("k-win", "tool-a", 1, 100,
                       window_seconds=3600)
        ledger.settle("k-win")
        ledger.close()
        digest = "b" * 64
        self.raw(
            ("INSERT INTO tool_ledger VALUES(?,?,?,?,?,?,?)",
             ("k2", "tool-b", 1, "released", digest, None, None)),
            ("INSERT INTO tool_ledger VALUES(?,?,?,?,?,?,?)",
             ("k3", "tool-b", 1, "unknown", digest,
              1000.0, 60.0)),
            # invalid window: start without seconds
            ("INSERT INTO tool_ledger VALUES(?,?,?,?,?,?,?)",
             ("k4", "tool-b", 1, "reserved", digest,
              1000.0, None)),
            # invalid window: seconds out of range
            ("INSERT INTO tool_ledger VALUES(?,?,?,?,?,?,?)",
             ("k5", "tool-b", 1, "settled", digest,
              1000.0, -5.0)),
            # unknown state (precedence over its bad window)
            ("INSERT INTO tool_ledger VALUES(?,?,?,?,?,?,?)",
             ("k6", "tool-b", 1, "bogus", digest, 1000.0, None)),
            # invalid window: infinite seconds
            ("INSERT INTO tool_ledger VALUES(?,?,?,?,?,?,?)",
             ("k8", "tool-b", 1, "reserved", digest,
              1000.0, float("inf"))),
            # boundary: exactly 366 days is windowed
            ("INSERT INTO tool_ledger VALUES(?,?,?,?,?,?,?)",
             ("k9", "tool-b", 1, "released", digest,
              1000.0, 366 * 86400.0)),
            # skipped: invalid tool id
            ("INSERT INTO tool_ledger VALUES(?,?,?,?,?,?,?)",
             ("k7", "bad tool!", 1, "reserved", digest,
              None, None)))

    def test_counts_reconcile(self):
        self.seed()
        r = coordination_ledger_window_state(self.path)
        self.assertEqual(r.ledger_rows, 10)
        self.assertEqual(r.lifetime_reserved, 1)
        self.assertEqual(r.lifetime_released, 1)
        self.assertEqual(r.lifetime_settled, 0)
        self.assertEqual(r.lifetime_unknown, 0)
        self.assertEqual(r.windowed_settled, 1)
        self.assertEqual(r.windowed_unknown, 1)
        self.assertEqual(r.windowed_reserved, 0)
        self.assertEqual(r.windowed_released, 1)
        self.assertEqual(r.invalid_window_rows, 3)
        self.assertEqual(r.unknown_state_rows, 1)
        self.assertEqual(r.skipped_ledger_rows, 1)
        self.assertFalse(r.legacy)
        cells = (r.lifetime_reserved + r.lifetime_settled
                 + r.lifetime_released + r.lifetime_unknown
                 + r.windowed_reserved + r.windowed_settled
                 + r.windowed_released + r.windowed_unknown)
        self.assertEqual(
            cells + r.invalid_window_rows
            + r.unknown_state_rows + r.skipped_ledger_rows,
            r.ledger_rows)

    def test_empty_legacy_and_cli(self):
        sqlite3.connect(self.path).close()
        r = coordination_ledger_window_state(self.path)
        self.assertEqual(r.ledger_rows, 0)
        legacy = os.path.join(self.tmp.name, "legacy.db")
        self.raw(
            ("CREATE TABLE tool_ledger(key TEXT, tool TEXT,"
             " cost INTEGER, state TEXT, digest TEXT)", ()),
            ("INSERT INTO tool_ledger VALUES(?,?,?,?,?)",
             ("k1", "tool-a", 1, "settled", "b" * 64)),
            path=legacy)
        r = coordination_ledger_window_state(legacy)
        self.assertTrue(r.legacy)
        self.assertEqual(r.lifetime_settled, 1)
        self.seed()
        code, payload = run_cli(
            "coordination", "--db", self.path,
            "ledger-window-state-report")
        self.assertEqual(code, 0)
        self.assertEqual(payload["windowed_settled"], 1)
        dumped = json.dumps(payload)
        self.assertNotIn("tool-a", dumped)
        self.assertNotIn("k-life", dumped)

    def test_missing_and_malformed(self):
        self.check_missing_and_malformed(
            coordination_ledger_window_state,
            "ledger-window-state-report")


class TestEventDigestGroups(Case):
    def seed(self):
        box = Outbox(self.path)
        box.append("evt-1", "topic-a", {"n": 1})
        box.append("evt-2", "topic-a", {"n": 1})   # same payload
        box.append("evt-3", "topic-b", {"n": 1})   # cross-topic
        box.append("evt-4", "topic-a", {"n": 2})
        box.append("evt-5", "topic-a", {"n": 2})
        box.append("evt-6", "topic-a", {"n": 3})   # singleton
        box.close()
        self.raw(
            # skipped: malformed digest, bad topic
            ("INSERT INTO outbox VALUES(?,?,?,?,?)",
             (20, "evt-20", "topic-a", b"{}", "not-hex")),
            ("INSERT INTO outbox VALUES(?,?,?,?,?)",
             (21, "evt-21", "bad topic!", b"{}", "c" * 64)))

    def test_groups(self):
        self.seed()
        r = coordination_event_digest_groups(self.path)
        self.assertEqual(r.events, 8)
        self.assertEqual(r.distinct_digests, 3)
        self.assertEqual(r.singleton_groups, 1)
        self.assertEqual(r.duplicate_groups, 2)
        self.assertEqual(r.events_in_duplicate_groups, 5)
        self.assertEqual(r.excess_duplicate_events, 3)
        self.assertEqual(r.duplicate_groups_single_topic, 1)
        self.assertEqual(r.duplicate_groups_multi_topic, 1)
        self.assertEqual(r.max_group_size, 3)
        self.assertEqual(r.skipped_events, 2)
        grouped = (r.singleton_groups
                   + r.events_in_duplicate_groups)
        self.assertEqual(grouped + r.skipped_events, r.events)

    def test_empty_and_cli_no_digests(self):
        sqlite3.connect(self.path).close()
        r = coordination_event_digest_groups(self.path)
        self.assertEqual(r.events, 0)
        self.assertEqual(r.max_group_size, 0)
        self.seed()
        code, payload = run_cli(
            "coordination", "--db", self.path,
            "event-digest-groups-report")
        self.assertEqual(code, 0)
        self.assertEqual(payload["duplicate_groups"], 2)
        dumped = json.dumps(payload)
        self.assertNotIn("topic-a", dumped)
        self.assertNotIn("evt-1", dumped)
        conn = sqlite3.connect(self.path)
        digest = conn.execute(
            "SELECT digest FROM outbox LIMIT 1").fetchone()[0]
        conn.close()
        self.assertNotIn(digest, dumped)

    def test_missing_and_malformed(self):
        self.check_missing_and_malformed(
            coordination_event_digest_groups,
            "event-digest-groups-report")


if __name__ == "__main__":
    unittest.main()
