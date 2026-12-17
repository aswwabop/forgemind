"""Phase 16.1-16.3: capacity / sizes / attempts reports."""

import hashlib
import io
import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

from forgemind.cli import main
from forgemind.coordination import (
    CoordinationError, Outbox, coordination_attempts,
    coordination_capacity, coordination_sizes)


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
        box = Outbox(self.path, max_attempts=2)
        box.subscribe("sub-a")
        box.append("ev-1", "alpha", {"p": 1})
        box.append("ev-2", "beta", {"p": "x" * 500})
        box.poll("sub-a")
        box.close()

    def raw(self, *statements):
        conn = sqlite3.connect(self.path)
        for sql, params in statements:
            conn.execute(sql, params)
        conn.commit()
        conn.close()


class TestCapacity(Case):
    def test_basic_and_tables(self):
        self.seed()
        r = coordination_capacity(self.path)
        self.assertTrue(r.ok)
        self.assertEqual(r.allocated_bytes,
                         r.page_size * r.page_count)
        self.assertEqual(r.free_bytes,
                         r.page_size * r.freelist_pages)
        self.assertEqual(r.used_bytes,
                         r.allocated_bytes - r.free_bytes)
        self.assertGreaterEqual(r.free_ratio, 0.0)
        self.assertLessEqual(r.free_ratio, 1.0)
        self.assertEqual(r.file_bytes, os.path.getsize(self.path))
        by = {t.table: t for t in r.tables}
        self.assertEqual(by["outbox"].rows, 2)
        self.assertNotIn("leases", by)
        if r.dbstat_available:
            self.assertIsNotNone(by["outbox"].allocated_bytes)
            self.assertEqual(
                by["outbox"].allocated_bytes % r.page_size, 0)
            self.assertIsNotNone(r.other_allocated_bytes)

    def test_freelist_and_threshold(self):
        self.seed()
        self.raw(
            ("CREATE TABLE filler(x BLOB)", ()),
            ("INSERT INTO filler SELECT zeroblob(4000)"
             " FROM (WITH RECURSIVE c(n) AS (SELECT 1 UNION ALL"
             " SELECT n+1 FROM c WHERE n<200) SELECT n FROM c)",
             ()),
            ("DROP TABLE filler", ()))
        r = coordination_capacity(self.path)
        self.assertGreater(r.freelist_pages, 0)
        self.assertTrue(r.ok)  # no threshold invented
        over = coordination_capacity(
            self.path, max_free_ratio=r.free_ratio / 2)
        self.assertFalse(over.ok)
        at = coordination_capacity(
            self.path, max_free_ratio=r.free_ratio)
        self.assertTrue(at.ok)  # equal is not over

    def test_invalid_threshold_before_file(self):
        for bad in (-0.1, 1.1, float("nan"), float("inf"),
                    True, "0.5"):
            with self.assertRaises(CoordinationError) as cm:
                coordination_capacity(
                    self.path, max_free_ratio=bad)
            self.assertEqual(cm.exception.code,
                             "invalid_threshold")
        self.assertFalse(os.path.exists(self.path))

    def test_missing_and_malformed(self):
        with self.assertRaises(CoordinationError) as cm:
            coordination_capacity(self.path)
        self.assertEqual(cm.exception.code,
                         "coordination_db_missing")
        self.assertFalse(os.path.exists(self.path))
        with open(self.path, "wb") as fh:
            fh.write(b"not a database at all" * 10)
        with self.assertRaises(CoordinationError) as cm:
            coordination_capacity(self.path)
        self.assertEqual(cm.exception.code,
                         "coordination_db_unavailable")

    def test_cli_exit_codes(self):
        self.seed()
        code, payload = run_cli(
            "coordination", "--db", self.path, "capacity-report")
        self.assertEqual(code, 0)
        self.assertTrue(payload["ok"])
        self.assertIn("tables", payload)
        code, payload = run_cli(
            "coordination", "--db", self.path, "capacity-report",
            "--max-free-ratio", "-1")
        self.assertEqual(code, 2)
        self.assertEqual(payload["error"], "invalid_threshold")
        code, _ = run_cli(
            "coordination", "--db", self.path + ".nope",
            "capacity-report")
        self.assertEqual(code, 2)


class TestSizes(Case):
    def insert_events(self, sizes_topics):
        self.raw((
            "CREATE TABLE outbox(seq INTEGER PRIMARY KEY,"
            " event_id TEXT UNIQUE NOT NULL, topic TEXT NOT NULL,"
            " payload BLOB NOT NULL, digest TEXT NOT NULL)", ()))
        stmts = []
        for i, (size, topic) in enumerate(sizes_topics, 1):
            payload = b"x" * size
            stmts.append((
                "INSERT INTO outbox VALUES(?,?,?,?,?)",
                (i, f"ev-{i}", topic, payload,
                 hashlib.sha256(payload).hexdigest())))
        self.raw(*stmts)

    def test_distribution_and_buckets(self):
        self.insert_events([(0, "a"), (63, "a"), (64, "b"),
                            (255, "b"), (256, "b"),
                            (65536, "c"), (70000, "c")])
        r = coordination_sizes(self.path)
        self.assertEqual(r.events, 7)
        self.assertEqual(r.min_payload_bytes, 0)
        self.assertEqual(r.max_payload_bytes, 70000)
        self.assertEqual(r.payload_bytes,
                         0 + 63 + 64 + 255 + 256 + 65536 + 70000)
        self.assertAlmostEqual(
            r.mean_payload_bytes, r.payload_bytes / 7)
        counts = {(b.lower, b.upper): b.events
                  for b in r.buckets}
        self.assertEqual(counts[(0, 64)], 2)
        self.assertEqual(counts[(64, 256)], 2)
        self.assertEqual(counts[(256, 1024)], 1)
        self.assertEqual(counts[(65536, None)], 2)
        self.assertEqual(sum(counts.values()), 7)
        self.assertEqual(r.topics[0].topic, "c")  # by bytes desc
        self.assertEqual(r.total_topics, 3)
        self.assertFalse(r.truncated)

    def test_empty_subset_and_truncation(self):
        self.raw((
            "CREATE TABLE subscriptions(name TEXT PRIMARY KEY,"
            " cursor INTEGER NOT NULL DEFAULT 0)", ()))
        r = coordination_sizes(self.path)
        self.assertEqual(r.events, 0)
        self.assertIsNone(r.mean_payload_bytes)
        self.assertIsNone(r.min_payload_bytes)
        self.assertTrue(all(b.events == 0 for b in r.buckets))

    def test_truncation_and_invalid_limit(self):
        self.insert_events([(10, "a"), (20, "b"), (30, "c")])
        r = coordination_sizes(self.path, limit=2)
        self.assertEqual(len(r.topics), 2)
        self.assertEqual(r.total_topics, 3)
        self.assertTrue(r.truncated)
        for bad in (0, 1001, True, 1.5):
            with self.assertRaises(CoordinationError):
                coordination_sizes(self.path, limit=bad)

    def test_cli(self):
        self.seed()
        code, payload = run_cli(
            "coordination", "--db", self.path, "sizes-report",
            "--limit", "1")
        self.assertEqual(code, 0)
        self.assertEqual(payload["events"], 2)
        self.assertTrue(payload["truncated"])
        self.assertEqual(
            set(payload["topics"][0]),
            {"topic", "events", "payload_bytes",
             "max_payload_bytes"})
        code, payload = run_cli(
            "coordination", "--db", self.path, "sizes-report",
            "--limit", "0")
        self.assertEqual(code, 2)
        self.assertEqual(payload["error"], "invalid_limit")


class TestAttempts(Case):
    def insert_deliveries(self, rows, legacy=False):
        cols = ("sub TEXT NOT NULL, seq INTEGER NOT NULL,"
                " attempts INTEGER NOT NULL DEFAULT 0,"
                " dead INTEGER NOT NULL DEFAULT 0,"
                " acked INTEGER NOT NULL DEFAULT 0")
        if not legacy:
            cols += ", requeued INTEGER NOT NULL DEFAULT 0"
        self.raw((f"CREATE TABLE deliveries({cols},"
                  " PRIMARY KEY(sub,seq))", ()))
        stmts = []
        for i, (attempts, dead, acked, requeued) in enumerate(
                rows, 1):
            if legacy:
                stmts.append((
                    "INSERT INTO deliveries VALUES(?,?,?,?,?)",
                    ("s", i, attempts, dead, acked)))
            else:
                stmts.append((
                    "INSERT INTO deliveries VALUES(?,?,?,?,?,?)",
                    ("s", i, attempts, dead, acked, requeued)))
        self.raw(*stmts)

    def test_distribution(self):
        self.insert_deliveries([
            (0, 0, 0, 0), (1, 0, 0, 0), (1, 0, 1, 0),
            (2, 1, 0, 0), (2, 0, 0, 1), (5, 1, 1, 0)])
        r = coordination_attempts(self.path)
        self.assertEqual(r.deliveries, 6)
        self.assertEqual(r.dead, 2)
        self.assertEqual(r.acked, 2)
        self.assertEqual(r.requeued, 1)
        # dead+acked corrupt row is neither pending nor double
        # counted: pending = dead=0 AND acked=0.
        self.assertEqual(r.pending, 3)
        self.assertEqual(r.max_attempts, 5)
        by = {b.attempts: b for b in r.buckets}
        self.assertEqual(by[1].deliveries, 2)
        self.assertEqual(by[2].dead, 1)
        self.assertEqual(by[2].requeued, 1)
        self.assertEqual(r.total_buckets, 4)
        self.assertFalse(r.truncated)

    def test_legacy_without_requeued(self):
        self.insert_deliveries([(3, 1, 0, 0)], legacy=True)
        r = coordination_attempts(self.path)
        self.assertEqual(r.requeued, 0)
        self.assertEqual(r.buckets[0].requeued, 0)
        self.assertEqual(r.dead, 1)

    def test_empty_subset_truncation_invalid(self):
        r0 = None
        self.raw((
            "CREATE TABLE subscriptions(name TEXT PRIMARY KEY,"
            " cursor INTEGER NOT NULL DEFAULT 0)", ()))
        r0 = coordination_attempts(self.path)
        self.assertEqual(r0.deliveries, 0)
        self.assertIsNone(r0.max_attempts)
        self.assertEqual(r0.buckets, ())

        os.remove(self.path)
        self.insert_deliveries(
            [(i, 0, 0, 0) for i in range(5)])
        r = coordination_attempts(self.path, limit=2)
        self.assertEqual([b.attempts for b in r.buckets], [0, 1])
        self.assertEqual(r.total_buckets, 5)
        self.assertTrue(r.truncated)
        with self.assertRaises(CoordinationError):
            coordination_attempts(self.path, limit=0)

    def test_null_payload_and_flags_do_not_crash(self):
        # Schema-incompatible NULLs (verify flags them) must
        # not crash the reports with TypeError.
        self.raw(
            ("CREATE TABLE outbox(seq INTEGER PRIMARY KEY,"
             " event_id TEXT, topic TEXT, payload BLOB,"
             " digest TEXT)", ()),
            ("INSERT INTO outbox VALUES(1,'e','t',NULL,'d')", ()),
            ("CREATE TABLE deliveries(sub TEXT, seq INTEGER,"
             " attempts INTEGER, dead INTEGER, acked INTEGER,"
             " requeued INTEGER)", ()),
            ("INSERT INTO deliveries VALUES('s',1,1,NULL,NULL,"
             "NULL)", ()))
        r = coordination_sizes(self.path)
        self.assertEqual((r.events, r.payload_bytes), (1, 0))
        a = coordination_attempts(self.path)
        self.assertEqual((a.dead, a.acked, a.requeued), (0, 0, 0))

    def test_cli_and_read_only(self):
        self.seed()
        before = open(self.path, "rb").read()
        code, payload = run_cli(
            "coordination", "--db", self.path, "attempts-report")
        self.assertEqual(code, 0)
        self.assertEqual(payload["deliveries"], 2)
        self.assertEqual(open(self.path, "rb").read(), before)
        code, _ = run_cli(
            "coordination", "--db", self.path + ".nope",
            "attempts-report")
        self.assertEqual(code, 2)
        self.assertFalse(os.path.exists(self.path + ".nope"))


if __name__ == "__main__":
    unittest.main()
