"""Phase 13.1-13.3: manifest / topic stats / usage report."""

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
    coordination_manifest, coordination_snapshot,
    coordination_topics, coordination_usage)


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
        store = LeaseStore(self.path)
        store.acquire("res-secret", "owner-secret", 600, now=1000.0)
        store.close()
        box = Outbox(self.path, max_attempts=1)
        box.subscribe("sub-a")
        s1 = box.append("ev-secret-1", "alpha", {"p": "payload-secret"})
        s2 = box.append("ev-2", "alpha", {"p": 2})
        s3 = box.append("ev-3", "beta", {"p": 3})
        box.poll("sub-a")
        box.ack("sub-a", s2)  # acked ahead, retained
        box.nack("sub-a", s3)
        box.close()
        ledger = ToolLedger(self.path)
        ledger.reserve("key-secret", "tool-a", 5, 100)
        ledger.settle("key-secret")
        ledger.reserve("k2", "tool-a", 7, 100,
                       window_seconds=3600)
        ledger.reserve("k3", "tool-b", 3, 100)
        ledger.mark_unknown("k3")
        ledger.close()


class TestManifest(Case):
    def test_counts_digest_stable_and_redacted(self):
        self.seed()
        m1 = coordination_manifest(self.path)
        m2 = coordination_manifest(self.path)
        self.assertEqual(m1.digest, m2.digest)
        tables = {t.table: t for t in m1.tables}
        self.assertEqual(tables["outbox"].rows, 3)
        self.assertEqual(tables["tool_ledger"].rows, 3)
        self.assertEqual(tables["leases"].rows, 1)
        blob = repr(m1)
        for secret in ("secret", "alpha", "tool-a"):
            self.assertNotIn(secret, blob)

    def test_change_changes_digest(self):
        self.seed()
        before = coordination_manifest(self.path).digest
        box = Outbox(self.path)
        box.append("ev-4", "alpha", None)
        box.close()
        self.assertNotEqual(
            before, coordination_manifest(self.path).digest)

    def test_missing_creates_nothing(self):
        with self.assertRaises(CoordinationError) as ctx:
            coordination_manifest(self.path)
        self.assertEqual(ctx.exception.code,
                         "coordination_db_missing")
        self.assertFalse(os.path.exists(self.path))

    def test_subset_and_unknown_table_ignored(self):
        conn = sqlite3.connect(self.path)
        conn.execute("CREATE TABLE leases(resource TEXT PRIMARY KEY,"
                     " owner TEXT, token INTEGER NOT NULL,"
                     " expires_at REAL NOT NULL)")
        conn.execute("CREATE TABLE other(x TEXT)")
        conn.execute("INSERT INTO other VALUES ('hidden')")
        conn.commit(); conn.close()
        m = coordination_manifest(self.path)
        self.assertEqual([t.table for t in m.tables], ["leases"])
        self.assertNotIn("hidden", repr(m))

    def test_malformed_unavailable(self):
        with open(self.path, "wb") as fh:
            fh.write(b"not a database at all........")
        with self.assertRaises(CoordinationError) as ctx:
            coordination_manifest(self.path)
        self.assertEqual(ctx.exception.code,
                         "coordination_db_unavailable")

    def test_cli_manifest(self):
        self.seed()
        code, out = run_cli("coordination", "--db", self.path,
                            "manifest")
        self.assertEqual(code, 0)
        self.assertTrue(out["snapshot"])
        self.assertNotIn("secret", json.dumps(out))
        code, out = run_cli(
            "coordination", "--db",
            os.path.join(self.tmp.name, "nope.db"), "manifest")
        self.assertEqual(code, 2)
        self.assertEqual(out["error"], "coordination_db_missing")


class TestTopics(Case):
    def test_aggregates(self):
        self.seed()
        r = coordination_topics(self.path)
        self.assertEqual((r.total_topics, r.total_events), (2, 3))
        self.assertFalse(r.truncated)
        by = {t.topic: t for t in r.topics}
        self.assertEqual(by["alpha"].events, 2)
        self.assertEqual(by["alpha"].acked_deliveries, 1)
        self.assertEqual(by["beta"].dead_letters, 1)

    def test_truncation_explicit_totals_full(self):
        self.seed()
        r = coordination_topics(self.path, limit=1)
        self.assertTrue(r.truncated)
        self.assertEqual(len(r.topics), 1)
        self.assertEqual(r.total_events, 3)

    def test_invalid_limit_and_missing(self):
        for bad in (0, 1001, True, "x"):
            with self.assertRaises(CoordinationError):
                coordination_topics(self.path, limit=bad)
        with self.assertRaises(CoordinationError) as ctx:
            coordination_topics(self.path)
        self.assertEqual(ctx.exception.code,
                         "coordination_db_missing")
        self.assertFalse(os.path.exists(self.path))

    def test_subset_empty(self):
        LeaseStore(self.path).close()
        r = coordination_topics(self.path)
        self.assertEqual((r.topics, r.total_events), ((), 0))

    def test_cli_topics(self):
        self.seed()
        code, out = run_cli("coordination", "--db", self.path,
                            "topics", "--limit", "1")
        self.assertEqual(code, 0)
        self.assertTrue(out["truncated"])
        code, out = run_cli("coordination", "--db", self.path,
                            "topics", "--limit", "0")
        self.assertEqual((code, out["error"]), (2, "invalid_limit"))


class TestUsage(Case):
    def test_groups_and_totals(self):
        self.seed()
        r = coordination_usage(self.path)
        self.assertEqual((r.total_rows, r.total_cost), (3, 15))
        self.assertFalse(r.truncated)
        by = {(g.tool, g.state): g for g in r.groups}
        self.assertEqual(by[("tool-a", "settled")].total_cost, 5)
        self.assertIsNone(by[("tool-a", "settled")].window_seconds)
        self.assertEqual(by[("tool-a", "settled")].buckets, 0)
        windowed = by[("tool-a", "reserved")]
        self.assertEqual(windowed.window_seconds, 3600)
        self.assertEqual(windowed.buckets, 1)
        self.assertEqual(by[("tool-b", "unknown")].rows, 1)
        self.assertNotIn("secret", repr(r))

    def test_truncation_explicit(self):
        self.seed()
        r = coordination_usage(self.path, limit=2)
        self.assertTrue(r.truncated)
        self.assertEqual(len(r.groups), 2)
        self.assertEqual(r.total_cost, 15)

    def test_pre_window_ledger(self):
        conn = sqlite3.connect(self.path)
        conn.execute("CREATE TABLE tool_ledger(key TEXT PRIMARY KEY,"
                     " tool TEXT NOT NULL, cost INTEGER NOT NULL,"
                     " state TEXT NOT NULL, digest TEXT NOT NULL)")
        conn.execute("INSERT INTO tool_ledger VALUES"
                     " ('k','t',4,'settled','d')")
        conn.commit(); conn.close()
        r = coordination_usage(self.path)
        self.assertEqual(r.groups[0].window_seconds, None)
        self.assertEqual(r.total_cost, 4)

    def test_invalid_limit_missing_subset(self):
        with self.assertRaises(CoordinationError):
            coordination_usage(self.path, limit=0)
        with self.assertRaises(CoordinationError):
            coordination_usage(self.path)
        self.assertFalse(os.path.exists(self.path))
        LeaseStore(self.path).close()
        self.assertEqual(coordination_usage(self.path).total_rows, 0)

    def test_cli_usage(self):
        self.seed()
        code, out = run_cli("coordination", "--db", self.path,
                            "usage")
        self.assertEqual(code, 0)
        self.assertEqual(out["total_cost"], 15)
        self.assertNotIn("key-secret", json.dumps(out))


class TestSnapshot(Case):
    def test_bundle_consistent(self):
        self.seed()
        snap = coordination_snapshot(self.path)
        tables = {t.table: t.rows for t in snap.manifest.tables}
        self.assertEqual(tables["outbox"],
                         snap.topics.total_events)
        self.assertEqual(tables["tool_ledger"],
                         snap.usage.total_rows)
        self.assertNotIn("secret", repr(snap.manifest))

    def test_missing_and_limit(self):
        with self.assertRaises(CoordinationError):
            coordination_snapshot(self.path, limit=0)
        with self.assertRaises(CoordinationError) as ctx:
            coordination_snapshot(self.path)
        self.assertEqual(ctx.exception.code,
                         "coordination_db_missing")
        self.assertFalse(os.path.exists(self.path))

    def test_cli_snapshot(self):
        self.seed()
        code, out = run_cli("coordination", "--db", self.path,
                            "snapshot")
        self.assertEqual(code, 0)
        self.assertEqual(out["topics"]["total_events"], 3)
        self.assertEqual(out["usage"]["total_cost"], 15)
        self.assertNotIn("key-secret", json.dumps(out))


if __name__ == "__main__":
    unittest.main()
