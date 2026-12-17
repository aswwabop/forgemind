"""Phase 21.1-21.3: event/delivery, topic, lease/ledger consistency."""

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
    coordination_event_delivery_consistency,
    coordination_lease_ledger_consistency,
    coordination_topic_coverage_consistency)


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


class TestEventDeliveryConsistency(Case):
    def seed(self):
        box = Outbox(self.path)
        box.subscribe("sub-a")
        box.append("evt-1", "topic-a", {"n": 1})
        box.append("evt-2", "topic-b", {"n": 2})
        box.close()
        digest = "a" * 64
        self.raw(
            # Valid event at seq 10 widens the span; seq 7's
            # event is invalid (bad topic) so it is skipped
            # and its delivery counts as missing.
            ("INSERT INTO outbox VALUES(?,?,?,?,?)",
             (10, "evt-10", "topic-a", b"{}", digest)),
            ("INSERT INTO outbox VALUES(?,?,?,?,?)",
             (7, "evt-7", "bad topic!", b"{}", digest)),
            ("INSERT INTO deliveries VALUES(?,?,?,?,?,?)",
             ("sub-a", 1, 0, 0, 0, 0)),          # present
            ("INSERT INTO deliveries VALUES(?,?,?,?,?,?)",
             ("sub-a", 2, 1, 0, 1, 0)),          # present
            ("INSERT INTO deliveries VALUES(?,?,?,?,?,?)",
             ("sub-a", 3, 0, 0, 0, 0)),          # miss pending
            ("INSERT INTO deliveries VALUES(?,?,?,?,?,?)",
             ("sub-a", 4, 1, 0, 1, 0)),          # miss acked
            ("INSERT INTO deliveries VALUES(?,?,?,?,?,?)",
             ("sub-a", 5, 3, 1, 0, 0)),          # miss dead
            ("INSERT INTO deliveries VALUES(?,?,?,?,?,?)",
             ("sub-a", 6, 0, 0, 0, 1)),          # miss requeued
            ("INSERT INTO deliveries VALUES(?,?,?,?,?,?)",
             ("sub-a", 7, 0, 0, 0, 0)),          # miss pending
            ("INSERT INTO deliveries VALUES(?,?,?,?,?,?)",
             ("sub-a", 11, 0, 0, 0, 0)),         # miss, beyond
            ("INSERT INTO deliveries VALUES(?,?,?,?,?,?)",
             ("sub-a", 8, 0, 7, 0, 0)),          # skipped flag
            ("INSERT INTO deliveries VALUES(?,?,?,?,?,?)",
             ("sub-a", "soon", 0, 0, 0, 0)),     # skipped seq
        )

    def test_consistency(self):
        self.seed()
        r = coordination_event_delivery_consistency(self.path)
        self.assertEqual((r.deliveries, r.events), (10, 4))
        self.assertEqual(r.present, 2)
        self.assertEqual(r.missing_event_pending, 3)
        self.assertEqual(r.missing_event_acked, 1)
        self.assertEqual(r.missing_event_dead, 1)
        self.assertEqual(r.missing_event_requeued, 1)
        self.assertEqual(r.seq_beyond_max_event, 1)
        self.assertEqual(r.skipped_deliveries, 2)
        self.assertEqual(r.skipped_events, 1)

    def test_no_valid_events_and_legacy(self):
        # Legacy deliveries without requeued, no outbox table:
        # every valid delivery is missing and beyond max.
        self.raw(
            ("CREATE TABLE deliveries(sub TEXT, seq INTEGER,"
             " attempts INTEGER, dead INTEGER, acked INTEGER)",
             ()),
            ("INSERT INTO deliveries VALUES(?,?,?,?,?)",
             ("sub-a", 1, 0, 0, 0)),
            ("INSERT INTO deliveries VALUES(?,?,?,?,?)",
             ("sub-a", 2, 1, 0, 1)),
        )
        r = coordination_event_delivery_consistency(self.path)
        self.assertEqual((r.deliveries, r.events, r.present),
                         (2, 0, 0))
        self.assertEqual(
            (r.missing_event_pending, r.missing_event_acked,
             r.missing_event_requeued), (1, 1, 0))
        self.assertEqual(r.seq_beyond_max_event, 2)

    def test_empty_missing_cli_no_names(self):
        box = Outbox(self.path)
        box.subscribe("sub-a")
        box.close()
        r = coordination_event_delivery_consistency(self.path)
        self.assertEqual((r.deliveries, r.events), (0, 0))
        self.seed()
        code, payload = run_cli(
            "coordination", "--db", self.path,
            "event-delivery-consistency-report")
        self.assertEqual(code, 0)
        self.assertEqual(payload["missing_event_pending"], 3)
        text = json.dumps(payload)
        for name in ("sub-a", "evt-1", "topic-a"):
            self.assertNotIn(name, text)
        self.check_missing_and_malformed(
            coordination_event_delivery_consistency,
            "event-delivery-consistency-report")


class TestTopicCoverageConsistency(Case):
    def seed(self):
        box = Outbox(self.path)
        box.append("evt-1", "topic-a", {"n": 1})
        box.append("evt-2", "topic-b", {"n": 2})
        box.append("evt-3", "topic-a", {"n": 3})
        box.close()
        # topic-a max 3, topic-b max 2. Cursors: 3 (at a,
        # beyond b), 1 (behind both), 5 (beyond both).
        self.raw(
            ("INSERT INTO subscriptions VALUES(?,?)",
             ("sub-a", 3)),
            ("INSERT INTO subscriptions VALUES(?,?)",
             ("sub-b", 1)),
            ("INSERT INTO subscriptions VALUES(?,?)",
             ("sub-c", 5)),
            ("INSERT INTO subscriptions VALUES(?,?)",
             ("bad name!", 3)),
            ("INSERT INTO outbox VALUES(?,?,?,?,?)",
             (99, "evt-99", "bad topic!", b"{}", "a" * 64)),
        )

    def test_coverage(self):
        self.seed()
        r = coordination_topic_coverage_consistency(self.path)
        self.assertEqual(
            (r.subscriptions, r.events, r.topics), (4, 4, 2))
        self.assertEqual(
            (r.topics_with_subscribers,
             r.topics_without_subscribers), (2, 0))
        self.assertEqual(r.subscriptions_with_no_topics, 0)
        self.assertEqual(r.subscription_topic_pairs, 6)
        self.assertEqual(r.cursor_beyond_topic_max, 3)
        self.assertEqual(r.cursor_at_topic_max, 1)
        self.assertEqual(r.cursor_behind_topic_max, 2)
        self.assertEqual(
            r.topics_passed_by_all_subscriptions, 0)
        self.assertEqual(
            (r.skipped_subscriptions, r.skipped_events), (1, 1))

    def test_no_subscriptions_and_no_topics(self):
        box = Outbox(self.path)
        box.append("evt-1", "topic-a", {"n": 1})
        box.close()
        r = coordination_topic_coverage_consistency(self.path)
        self.assertEqual(
            (r.topics_with_subscribers,
             r.topics_without_subscribers), (0, 1))
        self.assertEqual(r.subscription_topic_pairs, 0)
        other = os.path.join(self.tmp.name, "subs.db")
        box = Outbox(other)
        box.subscribe("sub-a")
        box.subscribe("sub-b")
        box.close()
        r = coordination_topic_coverage_consistency(other)
        self.assertEqual(
            (r.topics, r.subscriptions_with_no_topics), (0, 2))

    def test_empty_missing_cli_no_names(self):
        empty = os.path.join(self.tmp.name, "empty.db")
        sqlite3.connect(empty).close()
        r = coordination_topic_coverage_consistency(empty)
        self.assertEqual(
            (r.subscriptions, r.events, r.topics), (0, 0, 0))
        self.seed()
        code, payload = run_cli(
            "coordination", "--db", self.path,
            "topic-coverage-report")
        self.assertEqual(code, 0)
        self.assertEqual(payload["topics"], 2)
        text = json.dumps(payload)
        for name in ("sub-a", "topic-a", "evt-1"):
            self.assertNotIn(name, text)
        self.check_missing_and_malformed(
            coordination_topic_coverage_consistency,
            "topic-coverage-report")


class TestLeaseLedgerConsistency(Case):
    def seed(self):
        store = LeaseStore(self.path)
        store.acquire("tool-a", "owner-1", 60)
        store.acquire("tool-b", "owner-1", 60)
        store.release(store.current("tool-b"))
        store.acquire("lease-only", "owner-2", 60)
        store.close()
        ledger = ToolLedger(self.path)
        ledger.close()
        digest = "b" * 64
        self.raw(
            ("INSERT INTO leases VALUES(?,?,?,?)",
             ("bad resource!", "owner-1", 1, 100.0)),
            ("INSERT INTO leases VALUES(?,?,?,?)",
             ("tool-c", "bad owner!", 1, 100.0)),
            ("INSERT INTO tool_ledger(key,tool,cost,state,"
             "digest) VALUES(?,?,?,?,?)",
             ("key-1", "tool-a", 1, "reserved", digest)),
            ("INSERT INTO tool_ledger(key,tool,cost,state,"
             "digest) VALUES(?,?,?,?,?)",
             ("key-2", "tool-a", 1, "settled", digest)),
            ("INSERT INTO tool_ledger(key,tool,cost,state,"
             "digest) VALUES(?,?,?,?,?)",
             ("key-3", "tool-b", 1, "unknown", digest)),
            ("INSERT INTO tool_ledger(key,tool,cost,state,"
             "digest) VALUES(?,?,?,?,?)",
             ("key-4", "ledger-only", 1, "released", digest)),
            ("INSERT INTO tool_ledger(key,tool,cost,state,"
             "digest) VALUES(?,?,?,?,?)",
             ("key-5", "ledger-only", 1, "reserved", digest)),
            ("INSERT INTO tool_ledger(key,tool,cost,state,"
             "digest) VALUES(?,?,?,?,?)",
             ("key-6", "bad tool!", 1, "reserved", digest)),
            ("INSERT INTO tool_ledger(key,tool,cost,state,"
             "digest) VALUES(?,?,?,?,?)",
             ("key-7", "tool-a", 1, "mystery", digest)),
        )

    def test_overlap(self):
        self.seed()
        r = coordination_lease_ledger_consistency(self.path)
        self.assertEqual((r.leases, r.ledger_rows), (5, 7))
        self.assertEqual(
            (r.distinct_lease_resources,
             r.distinct_ledger_tools), (3, 3))
        self.assertEqual(
            (r.shared_names, r.lease_only_names,
             r.ledger_only_names), (2, 1, 1))
        self.assertEqual(
            (r.owned_leases, r.ownerless_leases), (2, 1))
        self.assertEqual(
            (r.owned_leases_with_shared_name,
             r.owned_leases_with_lease_only_name), (1, 1))
        self.assertEqual(
            (r.ledger_rows_on_shared_tools,
             r.ledger_rows_on_ledger_only_tools), (3, 2))
        self.assertEqual(
            (r.shared_tool_reserved, r.shared_tool_settled,
             r.shared_tool_released, r.shared_tool_unknown),
            (1, 1, 0, 1))
        self.assertEqual(
            (r.ledger_only_tool_reserved,
             r.ledger_only_tool_settled,
             r.ledger_only_tool_released,
             r.ledger_only_tool_unknown), (1, 0, 1, 0))
        self.assertEqual(
            (r.skipped_leases, r.skipped_ledger_rows), (2, 2))

    def test_empty_missing_cli_no_names(self):
        empty = os.path.join(self.tmp.name, "empty.db")
        sqlite3.connect(empty).close()
        r = coordination_lease_ledger_consistency(empty)
        self.assertEqual(
            (r.leases, r.ledger_rows, r.shared_names),
            (0, 0, 0))
        self.seed()
        code, payload = run_cli(
            "coordination", "--db", self.path,
            "lease-ledger-consistency-report")
        self.assertEqual(code, 0)
        self.assertEqual(payload["shared_names"], 2)
        text = json.dumps(payload)
        for name in ("tool-a", "lease-only", "key-1",
                     "owner-1"):
            self.assertNotIn(name, text)
        self.check_missing_and_malformed(
            coordination_lease_ledger_consistency,
            "lease-ledger-consistency-report")


if __name__ == "__main__":
    unittest.main()
