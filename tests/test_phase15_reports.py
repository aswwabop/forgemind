"""Phase 15.1-15.3: schema / retention dry-run / coverage."""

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
    coordination_coverage, coordination_retention,
    coordination_schema)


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

    def seed(self):
        box = Outbox(self.path, max_attempts=1)
        box.subscribe("sub-a")
        box.subscribe("sub-b")
        s1 = box.append("ev-1", "alpha", {"p": 1})
        s2 = box.append("ev-2", "beta", {"p": 2})
        box.poll("sub-a")
        box.ack("sub-a", s1)
        box.poll("sub-b")
        box.ack("sub-b", s1)
        box.close()
        return s1, s2


class TestSchema(Case):
    def test_compatible_full_and_subset(self):
        self.seed()
        r = coordination_schema(self.path)
        self.assertEqual(r.status, "compatible")
        self.assertTrue(r.ok)
        by = {t.table: t for t in r.tables}
        self.assertEqual(by["outbox"].status, "present")
        self.assertEqual(by["leases"].status, "missing")
        self.assertEqual(r.unknown_tables, ())

    def test_unknown_when_no_known_table(self):
        conn = sqlite3.connect(self.path)
        conn.execute("CREATE TABLE other(x INTEGER)")
        conn.commit(); conn.close()
        r = coordination_schema(self.path)
        self.assertEqual(r.status, "unknown")
        self.assertFalse(r.ok)
        self.assertEqual(r.unknown_tables, ("other",))

    def test_mismatch_and_extra_column(self):
        conn = sqlite3.connect(self.path)
        conn.execute(
            "CREATE TABLE subscriptions(name TEXT PRIMARY KEY,"
            " cursor TEXT NOT NULL DEFAULT 0, note TEXT)")
        conn.commit(); conn.close()
        r = coordination_schema(self.path)
        self.assertEqual(r.status, "incompatible")
        t = {x.table: x for x in r.tables}["subscriptions"]
        self.assertIn("cursor", t.mismatched_columns)
        self.assertEqual(t.extra_columns, ("note",))

    def test_missing_column_and_legacy_absent(self):
        conn = sqlite3.connect(self.path)
        conn.execute(
            "CREATE TABLE deliveries(sub TEXT NOT NULL,"
            " seq INTEGER NOT NULL,"
            " attempts INTEGER NOT NULL DEFAULT 0,"
            " dead INTEGER NOT NULL DEFAULT 0,"
            " PRIMARY KEY(sub,seq))")
        conn.commit(); conn.close()
        r = coordination_schema(self.path)
        t = {x.table: x for x in r.tables}["deliveries"]
        self.assertEqual(t.missing_columns, ("acked",))
        self.assertEqual(t.legacy_absent, ("requeued",))
        self.assertFalse(t.compatible)

    def test_missing_db_and_cli(self):
        with self.assertRaises(CoordinationError) as cm:
            coordination_schema(self.path)
        self.assertEqual(cm.exception.code,
                         "coordination_db_missing")
        self.assertFalse(os.path.exists(self.path))
        self.seed()
        code, payload = run_cli(
            "coordination", "--db", self.path, "schema-report")
        self.assertEqual(code, 0)
        self.assertEqual(payload["status"], "compatible")


class TestRetention(Case):
    def test_outbox_eligible_matches_prune_dry_run(self):
        self.seed()
        r = coordination_retention(self.path)
        box = Outbox(self.path)
        self.assertEqual(r.outbox_eligible,
                         box.prune(dry_run=True))
        box.close()
        self.assertEqual(r.ledger_eligible, None)
        self.assertIsNone(r.ledger_before)

    def test_blocked_by_dead_letter(self):
        box = Outbox(self.path, max_attempts=1)
        box.subscribe("sub-a")
        s1 = box.append("ev-1", "alpha", None)
        box.poll("sub-a")
        box.nack("sub-a", s1)  # dead, cursor passes it
        box.close()
        r = coordination_retention(self.path)
        self.assertEqual(r.outbox_eligible, 0)
        self.assertEqual(r.outbox_blocked, 1)

    def test_ledger_cutoff_and_never_reserved(self):
        led = ToolLedger(self.path)
        led.reserve("k1", "tool", 1, 100,
                    window_seconds=3600, now=1000.0)
        led.settle("k1")
        led.reserve("k2", "tool", 1, 100,
                    window_seconds=3600, now=1000.0)
        led.reserve("k3", "tool", 1, 100)  # lifetime
        led.settle("k3")
        led.close()
        r = coordination_retention(self.path,
                                   ledger_before=3600.0)
        self.assertEqual(r.ledger_eligible, 1)
        r2 = coordination_retention(self.path,
                                    ledger_before=0.0)
        self.assertEqual(r2.ledger_eligible, 0)

    def test_leases_and_invalid_before_file(self):
        store = LeaseStore(self.path)
        lease = store.acquire("res", "owner", 10, now=1000.0)
        store.release(lease)
        store.acquire("res2", "owner", 10, now=1000.0)
        store.close()
        r = coordination_retention(self.path, now=2000.0)
        self.assertEqual(r.expired_leases, 1)
        self.assertEqual(r.inactive_leases, 1)
        with self.assertRaises(CoordinationError):
            coordination_retention(
                self.path + ".missing",
                ledger_before=float("nan"))

    def test_cli(self):
        self.seed()
        code, payload = run_cli(
            "coordination", "--db", self.path,
            "retention-report")
        self.assertEqual(code, 0)
        self.assertTrue(payload["dry_run"])
        self.assertIsNone(payload["ledger_eligible"])


class TestCoverage(Case):
    def test_covered_and_idle(self):
        self.seed()
        box = Outbox(self.path)
        box.subscribe("sub-idle", from_beginning=False)
        box.close()
        r = coordination_coverage(self.path)
        self.assertTrue(r.ok)
        self.assertEqual(r.uncovered_topics, 0)
        self.assertEqual(r.total_topics, 2)
        self.assertIn("sub-idle", r.idle_subscriptions)

    def test_uncovered_without_subscriptions(self):
        conn = sqlite3.connect(self.path)
        conn.execute(
            "CREATE TABLE outbox(seq INTEGER PRIMARY KEY"
            " AUTOINCREMENT, event_id TEXT UNIQUE NOT NULL,"
            " topic TEXT NOT NULL, payload BLOB NOT NULL,"
            " digest TEXT NOT NULL)")
        conn.execute(
            "INSERT INTO outbox(event_id,topic,payload,digest)"
            " VALUES('e1','alpha',x'00',?)", ("0" * 64,))
        conn.commit(); conn.close()
        r = coordination_coverage(self.path)
        self.assertFalse(r.ok)
        self.assertEqual(r.uncovered_topics, 1)
        self.assertFalse(r.topics[0].covered)

    def test_orphan_deliveries(self):
        self.seed()
        conn = sqlite3.connect(self.path)
        conn.execute(
            "INSERT INTO deliveries(sub,seq) VALUES('ghost',1)")
        conn.execute(
            "INSERT INTO deliveries(sub,seq)"
            " VALUES('sub-a',999)")
        conn.commit(); conn.close()
        r = coordination_coverage(self.path)
        self.assertFalse(r.ok)
        self.assertEqual(r.orphan_deliveries, 2)
        self.assertEqual(r.orphan_subscriptions, 2)
        self.assertEqual(r.orphan_seqs, 2)

    def test_truncation_and_cli(self):
        box = Outbox(self.path)
        box.subscribe("sub-a")
        for i in range(5):
            box.append(f"ev-{i}", f"topic-{i}", None)
        box.close()
        r = coordination_coverage(self.path, limit=2)
        self.assertTrue(r.truncated)
        self.assertEqual(r.total_topics, 5)
        self.assertEqual(len(r.topics), 2)
        code, payload = run_cli(
            "coordination", "--db", self.path,
            "coverage-report", "--limit", "2")
        self.assertEqual(code, 0)
        self.assertTrue(payload["truncated"])
        code, payload = run_cli(
            "coordination", "--db", self.path,
            "coverage-report", "--limit", "0")
        self.assertEqual(code, 2)
        self.assertEqual(payload["error"], "invalid_limit")


if __name__ == "__main__":
    unittest.main()
