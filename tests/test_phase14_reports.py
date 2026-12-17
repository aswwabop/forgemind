"""Phase 14.1-14.3: diff / lag breakdown / threshold alerts."""

import io
import json
import os
import shutil
import sqlite3
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

from forgemind.cli import main
from forgemind.coordination import (
    CoordinationError, LeaseStore, Outbox, ToolLedger,
    coordination_alerts, coordination_diff, coordination_lag)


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
        self.other = os.path.join(self.tmp.name, "other.db")

    def tearDown(self):
        self.tmp.cleanup()

    def seed(self, path=None):
        path = path or self.path
        box = Outbox(path, max_attempts=1)
        box.subscribe("sub-a")
        box.subscribe("sub-b")
        s1 = box.append("ev-1", "alpha", {"p": 1})
        s2 = box.append("ev-2", "alpha", {"p": 2})
        s3 = box.append("ev-3", "beta", {"p": 3})
        box.poll("sub-a")
        box.ack("sub-a", s2)   # acked ahead, retained
        box.nack("sub-a", s3)  # dead (max_attempts=1)
        box.close()
        return s1, s2, s3


class TestDiff(Case):
    def test_identical_copy(self):
        self.seed()
        shutil.copyfile(self.path, self.other)
        d = coordination_diff(self.path, self.other)
        self.assertTrue(d.identical)
        self.assertEqual(d.changed_tables, ())
        self.assertEqual(d.digest_before, d.digest_after)
        for t in d.tables:
            self.assertEqual(t.status, "unchanged")
            self.assertEqual(t.row_delta, 0)

    def test_changed_table_and_delta(self):
        self.seed()
        shutil.copyfile(self.path, self.other)
        box = Outbox(self.other)
        box.append("ev-4", "alpha", None)
        box.close()
        d = coordination_diff(self.path, self.other)
        self.assertFalse(d.identical)
        self.assertIn("outbox", d.changed_tables)
        outbox = {t.table: t for t in d.tables}["outbox"]
        self.assertEqual(outbox.status, "changed")
        self.assertEqual(
            (outbox.rows_before, outbox.rows_after,
             outbox.row_delta), (3, 4, 1))

    def test_same_count_change_still_changed(self):
        self.seed()
        shutil.copyfile(self.path, self.other)
        conn = sqlite3.connect(self.other)
        conn.execute(
            "UPDATE outbox SET topic='gamma' WHERE seq=1")
        conn.commit()
        conn.close()
        d = coordination_diff(self.path, self.other)
        outbox = {t.table: t for t in d.tables}["outbox"]
        self.assertEqual(outbox.status, "changed")
        self.assertEqual(outbox.row_delta, 0)

    def test_added_and_removed_tables(self):
        store = LeaseStore(self.path)
        store.acquire("res", "owner", 600, now=1000.0)
        store.close()
        ledger = ToolLedger(self.other)
        ledger.reserve("k", "tool", 1, 10)
        ledger.close()
        d = coordination_diff(self.path, self.other)
        tables = {t.table: t for t in d.tables}
        self.assertEqual(tables["leases"].status, "removed")
        self.assertIsNone(tables["leases"].rows_after)
        self.assertEqual(tables["leases"].row_delta, -1)
        self.assertEqual(tables["tool_ledger"].status, "added")
        self.assertIsNone(tables["tool_ledger"].rows_before)
        self.assertFalse(d.identical)

    def test_missing_side_fails_whole_diff(self):
        self.seed()
        with self.assertRaises(CoordinationError) as ctx:
            coordination_diff(self.path, self.other)
        self.assertEqual(ctx.exception.code,
                         "coordination_db_missing")
        self.assertFalse(os.path.exists(self.other))

    def test_diff_redacted(self):
        self.seed()
        shutil.copyfile(self.path, self.other)
        d = coordination_diff(self.path, self.other)
        for secret in ("alpha", "sub-a", "ev-1"):
            self.assertNotIn(secret, repr(d))

    def test_cli_diff_exit_codes(self):
        self.seed()
        shutil.copyfile(self.path, self.other)
        code, payload = run_cli(
            "coordination", "--db", self.path, "diff",
            "--other", self.other)
        self.assertEqual(code, 0)
        self.assertTrue(payload["identical"])
        box = Outbox(self.other)
        box.append("ev-4", "alpha", None)
        box.close()
        code, payload = run_cli(
            "coordination", "--db", self.path, "diff",
            "--other", self.other)
        self.assertEqual(code, 1)
        self.assertIn("outbox", payload["changed_tables"])
        code, payload = run_cli(
            "coordination", "--db", self.path, "diff",
            "--other", os.path.join(self.tmp.name, "nope.db"))
        self.assertEqual(code, 2)
        self.assertEqual(payload["error"],
                         "coordination_db_missing")


class TestLag(Case):
    def test_breakdown(self):
        self.seed()
        report = coordination_lag(self.path)
        self.assertEqual(report.total_subscriptions, 2)
        self.assertFalse(report.truncated)
        a, b = report.subscriptions
        self.assertEqual(a.name, "sub-a")
        # cursor 0, tail 3; s2 acked-ahead, s3 dead.
        self.assertEqual(
            (a.cursor, a.tail, a.behind, a.past_cursor,
             a.acked_ahead, a.dead_letters), (0, 3, 3, 3, 1, 1))
        self.assertEqual(a.lag, 3)       # legacy definition
        self.assertEqual(a.unacked, 1)   # only s1 truly owed
        self.assertEqual((b.lag, b.unacked, b.dead_letters),
                         (3, 3, 0))
        self.assertEqual(report.total_lag, 6)
        self.assertEqual(report.total_unacked, 4)

    def test_requeued_counts_as_owed(self):
        _, _, s3 = self.seed()
        box = Outbox(self.path)
        box.requeue("sub-a", s3)
        box.close()
        a = coordination_lag(self.path).subscriptions[0]
        self.assertEqual((a.requeued, a.dead_letters), (1, 0))
        self.assertEqual(a.unacked, 2)  # s1 + requeued s3

    def test_truncation_totals_cover_all(self):
        self.seed()
        report = coordination_lag(self.path, limit=1)
        self.assertTrue(report.truncated)
        self.assertEqual(len(report.subscriptions), 1)
        self.assertEqual(report.total_subscriptions, 2)
        self.assertEqual(report.total_lag, 6)

    def test_cursor_beyond_tail_behind_zero(self):
        self.seed()
        conn = sqlite3.connect(self.path)
        conn.execute("UPDATE subscriptions SET cursor=99"
                     " WHERE name='sub-b'")
        conn.commit()
        conn.close()
        b = coordination_lag(self.path).subscriptions[1]
        self.assertEqual(b.behind, 0)
        self.assertEqual(b.past_cursor, 0)

    def test_subset_and_missing(self):
        store = LeaseStore(self.path)
        store.close()
        report = coordination_lag(self.path)
        self.assertEqual(report.total_subscriptions, 0)
        with self.assertRaises(CoordinationError) as ctx:
            coordination_lag(self.other)
        self.assertEqual(ctx.exception.code,
                         "coordination_db_missing")
        self.assertFalse(os.path.exists(self.other))

    def test_invalid_limit(self):
        self.seed()
        for bad in (0, 1001, True, "1"):
            with self.assertRaises(CoordinationError):
                coordination_lag(self.path, limit=bad)

    def test_cli_lag_report(self):
        self.seed()
        code, payload = run_cli(
            "coordination", "--db", self.path, "lag-report",
            "--limit", "1")
        self.assertEqual(code, 0)
        self.assertTrue(payload["truncated"])
        self.assertEqual(payload["total_unacked"], 4)
        code, payload = run_cli(
            "coordination", "--db", self.path, "lag-report",
            "--limit", "0")
        self.assertEqual(code, 2)
        self.assertEqual(payload["error"], "invalid_limit")

    def test_requeued_below_cursor_counts_once(self):
        _, _, s3 = self.seed()
        conn = sqlite3.connect(self.path)
        conn.execute("UPDATE subscriptions SET cursor=3"
                     " WHERE name='sub-a'")
        conn.commit()
        conn.close()
        box = Outbox(self.path)
        box.requeue("sub-a", s3)
        box.close()
        a = coordination_lag(self.path).subscriptions[0]
        self.assertEqual((a.past_cursor, a.requeued), (0, 1))
        self.assertEqual((a.lag, a.unacked), (1, 1))

    def test_malformed_acked_and_dead_not_negative(self):
        self.seed()
        conn = sqlite3.connect(self.path)
        conn.execute("UPDATE deliveries SET acked=1, dead=1"
                     " WHERE sub='sub-a'")
        conn.commit()
        conn.close()
        a = coordination_lag(self.path).subscriptions[0]
        self.assertGreaterEqual(a.unacked, 0)

    def test_limit_equal_count_not_truncated(self):
        self.seed()
        report = coordination_lag(self.path, limit=2)
        self.assertFalse(report.truncated)
        self.assertEqual(len(report.subscriptions), 2)

    def test_reports_do_not_modify_file(self):
        import hashlib
        self.seed_alerts() if hasattr(self, "seed_alerts") \
            else self.seed()
        before = hashlib.sha256(
            open(self.path, "rb").read()).hexdigest()
        coordination_lag(self.path)
        coordination_alerts(self.path)
        coordination_diff(self.path, self.path)
        after = hashlib.sha256(
            open(self.path, "rb").read()).hexdigest()
        self.assertEqual(before, after)


class TestAlerts(Case):
    def seed_alerts(self):
        self.seed()  # 1 dead letter, total_lag 6
        ledger = ToolLedger(self.path)
        ledger.reserve("k1", "tool", 1, 10)
        ledger.reserve("k2", "tool", 1, 10)
        ledger.mark_unknown("k2")
        ledger.close()

    def test_defaults_mirror_attention(self):
        self.seed_alerts()
        alerts = coordination_alerts(self.path)
        self.assertFalse(alerts.ok)
        metrics = {v.metric: v for v in alerts.violations}
        self.assertEqual(set(metrics),
                         {"dead_letters", "ledger_unknown"})
        self.assertEqual(metrics["dead_letters"].value, 1)
        self.assertEqual(metrics["dead_letters"].threshold, 0)

    def test_strictly_greater_semantics(self):
        self.seed_alerts()
        alerts = coordination_alerts(
            self.path, max_dead_letters=1, max_unknown=1,
            max_total_lag=6, max_reserved=1)
        self.assertTrue(alerts.ok)
        alerts = coordination_alerts(
            self.path, max_dead_letters=1, max_unknown=1,
            max_total_lag=5)
        self.assertEqual(
            [(v.metric, v.value, v.threshold)
             for v in alerts.violations],
            [("total_lag", 6, 5)])

    def test_none_disables_check(self):
        self.seed_alerts()
        alerts = coordination_alerts(
            self.path, max_dead_letters=None, max_unknown=None)
        self.assertTrue(alerts.ok)

    def test_clean_db_ok(self):
        box = Outbox(self.path)
        box.subscribe("sub-a")
        box.close()
        self.assertTrue(coordination_alerts(self.path).ok)

    def test_invalid_threshold_before_file_access(self):
        for bad in (-1, True, 1.5, "0"):
            with self.assertRaises(CoordinationError) as ctx:
                coordination_alerts(
                    self.other, max_dead_letters=bad)
            self.assertEqual(ctx.exception.code,
                             "invalid_threshold")
        self.assertFalse(os.path.exists(self.other))

    def test_missing_db(self):
        with self.assertRaises(CoordinationError) as ctx:
            coordination_alerts(self.other)
        self.assertEqual(ctx.exception.code,
                         "coordination_db_missing")

    def test_cli_alerts_exit_codes(self):
        self.seed_alerts()
        code, payload = run_cli(
            "coordination", "--db", self.path, "alerts")
        self.assertEqual(code, 1)
        self.assertFalse(payload["ok"])
        code, payload = run_cli(
            "coordination", "--db", self.path, "alerts",
            "--max-dead", "1", "--max-unknown", "1",
            "--max-lag", "10")
        self.assertEqual(code, 0)
        self.assertTrue(payload["ok"])
        code, payload = run_cli(
            "coordination", "--db", self.path, "alerts",
            "--max-dead", "-1")
        self.assertEqual(code, 2)
        self.assertEqual(payload["error"], "invalid_threshold")
        code, payload = run_cli(
            "coordination", "--db", self.other, "alerts")
        self.assertEqual(code, 2)
        self.assertEqual(payload["error"],
                         "coordination_db_missing")


if __name__ == "__main__":
    unittest.main()
