"""Phase 17.1-17.3: leases / windows / sequence reports."""

import io
import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

from forgemind.cli import main
from forgemind.coordination import (
    CoordinationError, LeaseStore, Outbox, ToolLedger,
    coordination_leases, coordination_sequence,
    coordination_windows)

NOW = 1_000_000.0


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

    def raw(self, *statements):
        conn = sqlite3.connect(self.path)
        for sql, params in statements:
            conn.execute(sql, params)
        conn.commit()
        conn.close()


class TestLeases(Case):
    def seed(self):
        store = LeaseStore(self.path)
        store.acquire("r-active", "owner-a", 30, now=NOW)
        store.acquire("r-soon", "owner-b", 1800, now=NOW)
        store.acquire("r-long", "owner-a", 86400, now=NOW)
        store.acquire("r-expired", "owner-c", 10, now=NOW - 7200)
        lease = store.acquire("r-released", "owner-d", 10, now=NOW)
        store.release(lease)
        store.close()

    def test_distribution_and_buckets(self):
        self.seed()
        r = coordination_leases(self.path, now=NOW)
        self.assertEqual(
            (r.leases, r.active, r.expired, r.released, r.invalid),
            (5, 3, 1, 1, 0))
        self.assertEqual(r.distinct_owners, 3)  # a, b, c; d released
        self.assertEqual(
            {b.label: b.leases for b in r.remaining_buckets},
            {"<=60s": 1, "<=1h": 1, "<=1d": 1, ">1d": 0})
        self.assertEqual(
            {b.label: b.leases for b in r.expired_buckets},
            {"<1h": 0, "<1d": 1, ">=1d": 0})
        self.assertEqual(r.next_expiry_at, NOW + 30)
        self.assertEqual(r.last_expired_at, NOW - 7190)
        self.assertLessEqual(r.min_token, r.max_token)

    def test_boundary_expires_at_now_is_expired(self):
        self.seed()
        self.raw(("UPDATE leases SET expires_at=? "
                  "WHERE resource='r-active'", (NOW,)))
        r = coordination_leases(self.path, now=NOW)
        self.assertEqual((r.active, r.expired), (2, 2))

    def test_bucket_boundaries(self):
        store = LeaseStore(self.path)
        store.acquire("r60", "o", 60, now=NOW)
        store.acquire("r3600", "o", 3600, now=NOW)
        store.acquire("r86400", "o", 86400, now=NOW)
        store.close()
        r = coordination_leases(self.path, now=NOW)
        self.assertEqual([b.leases for b in r.remaining_buckets],
                         [1, 1, 1, 0])

    def test_invalid_rows_counted_not_dropped(self):
        self.seed()
        self.raw(
            ("INSERT INTO leases VALUES('bad-exp','o','x','soon')",
             ()),
            ("INSERT INTO leases VALUES('bad-tok','o',1.5,?)",
             (NOW + 10,)))
        r = coordination_leases(self.path, now=NOW)
        self.assertEqual(r.invalid, 1)
        self.assertEqual(r.invalid_tokens, 2)  # 'x' and 1.5
        self.assertEqual(r.active, 4)

    def test_missing_table_and_file_and_cli(self):
        box = Outbox(self.path)
        box.close()
        r = coordination_leases(self.path, now=NOW)
        self.assertEqual((r.leases, r.active, r.min_token),
                         (0, 0, None))
        with self.assertRaises(CoordinationError) as ctx:
            coordination_leases(self.path + ".nope")
        self.assertEqual(ctx.exception.code,
                         "coordination_db_missing")
        self.assertFalse(os.path.exists(self.path + ".nope"))
        with self.assertRaises(CoordinationError):
            coordination_leases(self.path, now=float("nan"))
        self.seed()
        code, payload = run_cli(
            "coordination", "--db", self.path, "leases-report")
        self.assertEqual(code, 0)
        self.assertEqual(payload["leases"], 5)
        self.assertNotIn("owner-a", json.dumps(payload))


class TestWindows(Case):
    def seed(self):
        led = ToolLedger(self.path)
        led.reserve("k1", "tool", 5, 100, now=NOW - 100,
                    window_seconds=3600)
        led.settle("k1")
        led.reserve("k2", "tool", 7, 100, now=NOW - 90000,
                    window_seconds=3600)
        led.reserve("k3", "tool", 11, 100)  # lifetime
        led.close()

    def test_distribution(self):
        self.seed()
        r = coordination_windows(self.path, now=NOW)
        self.assertEqual(
            (r.rows, r.windowed_rows, r.lifetime_rows,
             r.invalid_rows, r.legacy), (3, 2, 1, 0, False))
        self.assertEqual(r.total_cost, 23)
        buckets = {b.label: (b.rows, b.cost)
                   for b in r.age_buckets}
        self.assertEqual(buckets["<1h"], (1, 5))
        self.assertEqual(buckets["<7d"], (1, 7))
        states = {s.state: s for s in r.states}
        self.assertEqual(states["settled"].windowed_rows, 1)
        self.assertEqual(states["reserved"].lifetime_rows, 1)
        self.assertEqual(r.distinct_window_seconds, 1)

    def test_future_invalid_and_other_state(self):
        self.seed()
        self.raw(
            ("INSERT INTO tool_ledger VALUES"
             "('k4','tool',3,'weird','d',?,60)", (NOW + 500,)),
            ("INSERT INTO tool_ledger VALUES"
             "('k5','tool','x','reserved','d','soon',60)", ()))
        r = coordination_windows(self.path, now=NOW)
        self.assertEqual((r.invalid_rows, r.invalid_costs), (1, 1))
        buckets = {b.label: b.rows for b in r.age_buckets}
        self.assertEqual(buckets["future"], 1)
        self.assertIn("other", {s.state for s in r.states})

    def test_legacy_table(self):
        self.raw(
            ("CREATE TABLE tool_ledger(key TEXT PRIMARY KEY,"
             " tool TEXT, cost INTEGER, state TEXT, digest TEXT)",
             ()),
            ("INSERT INTO tool_ledger VALUES"
             "('k','t',4,'settled','d')", ()))
        r = coordination_windows(self.path, now=NOW)
        self.assertTrue(r.legacy)
        self.assertEqual((r.lifetime_rows, r.windowed_rows), (1, 0))

    def test_missing_and_cli(self):
        box = Outbox(self.path)
        box.close()
        r = coordination_windows(self.path, now=NOW)
        self.assertEqual((r.rows, r.min_window_start), (0, None))
        self.seed()
        code, payload = run_cli(
            "coordination", "--db", self.path, "windows-report")
        self.assertEqual(code, 0)
        self.assertEqual(payload["rows"], 3)
        code, payload = run_cli(
            "coordination", "--db", self.path + ".nope",
            "windows-report")
        self.assertEqual(code, 2)
        self.assertEqual(payload["error"],
                         "coordination_db_missing")


class TestSequence(Case):
    def seed(self):
        box = Outbox(self.path)
        box.subscribe("sub-a")
        for i in range(5):
            box.append(f"ev-{i}", "t", {"i": i})
        box.poll("sub-a")
        for seq in range(1, 6):
            box.ack("sub-a", seq)
        box.prune()
        box.append("ev-5", "t", {"i": 5})
        box.append("ev-6", "t", {"i": 6})
        box.close()

    def test_span_density_tombstones_cursors(self):
        self.seed()
        r = coordination_sequence(self.path)
        self.assertEqual((r.events, r.min_seq, r.max_seq), (2, 6, 7))
        self.assertEqual((r.span, r.missing_in_span), (2, 0))
        self.assertEqual(r.density, 1.0)
        self.assertEqual(r.tombstones, 5)
        self.assertEqual(
            (r.tombstone_min_seq, r.tombstone_max_seq), (1, 5))
        self.assertEqual(r.tombstones_in_span, 0)
        self.assertEqual(r.cursors_at_or_after_max, 0)
        self.assertEqual(r.cursors_before_min, 1)  # cursor 5 < 6

    def test_gap_in_span(self):
        self.seed()
        self.raw(("DELETE FROM outbox WHERE seq=6", ()))
        r = coordination_sequence(self.path)
        self.assertEqual((r.events, r.span, r.missing_in_span),
                         (1, 1, 0))
        self.raw(
            ("INSERT INTO outbox(seq,event_id,topic,payload,digest)"
             " VALUES(10,'ev-x','t',x'7b7d','d')", ()))
        r = coordination_sequence(self.path)
        self.assertEqual((r.events, r.span, r.missing_in_span),
                         (2, 4, 2))
        self.assertEqual(r.density, 0.5)

    def test_empty_and_cli(self):
        box = Outbox(self.path)
        box.close()
        r = coordination_sequence(self.path)
        self.assertEqual(
            (r.events, r.min_seq, r.density, r.span),
            (0, None, None, 0))
        self.seed()
        code, payload = run_cli(
            "coordination", "--db", self.path, "sequence-report")
        self.assertEqual(code, 0)
        self.assertEqual(payload["events"], 2)
        code, payload = run_cli(
            "coordination", "--db", self.path + ".nope",
            "sequence-report")
        self.assertEqual(code, 2)

    def test_read_only(self):
        self.seed()
        before = os.path.getmtime(self.path)
        coordination_sequence(self.path)
        coordination_leases(self.path, now=NOW)
        coordination_windows(self.path, now=NOW)
        self.assertEqual(os.path.getmtime(self.path), before)


if __name__ == "__main__":
    unittest.main()
