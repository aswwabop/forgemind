"""Phase 25.1-25.3: topic/cursor/tombstone breadth reports."""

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
    coordination_outbox_topic_breadth,
    coordination_subscription_cursor_breadth,
    coordination_tombstone_breadth)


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

    def check_missing_and_malformed(self, fn, command,
                                    partial_sql):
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
        # partial schema: table present, column read missing
        partial = os.path.join(self.tmp.name, "partial.db")
        self.raw((partial_sql, ()), path=partial)
        with self.assertRaises(CoordinationError) as ctx:
            fn(partial)
        self.assertEqual(ctx.exception.code,
                         "coordination_db_unavailable")
        code, _ = run_cli(
            "coordination", "--db", partial, command)
        self.assertEqual(code, 2)


class TestOutboxTopicBreadth(Case):
    def seed(self):
        box = Outbox(self.path)
        box.append("evt-1", "topic-a", {"n": 1})
        box.append("evt-2", "topic-a", {"n": 2})
        box.append("evt-3", "topic-b", {"n": 3})
        box.append("evt-4", "topic-c", {"n": 4})
        box.close()
        self.raw(
            # valid topic, garbage payload/digest: joins --
            # payload validity is 19.2, never read here
            ("INSERT INTO outbox(event_id,topic,payload,digest)"
             " VALUES(?,?,?,?)",
             ("evt-5", "topic-a", b"not json", "x")),
            ("INSERT INTO outbox(event_id,topic,payload,digest)"
             " VALUES(?,?,?,?)",
             ("evt-6", "bad topic!", b"{}", "d" * 64)),
            # blob topic (numeric would coerce to text)
            ("INSERT INTO outbox(event_id,topic,payload,digest)"
             " VALUES(?,?,?,?)",
             ("evt-7", b"\x00\x01", b"{}", "d" * 64)))

    def test_breadth_and_reconciliation(self):
        self.seed()
        r = coordination_outbox_topic_breadth(self.path)
        self.assertEqual(r.events, 7)
        self.assertEqual(r.joined_events, 5)
        self.assertEqual(r.invalid_topic_events, 2)
        self.assertEqual(
            r.joined_events + r.invalid_topic_events,
            r.events)
        # topic-a x3, topic-b/topic-c singletons
        self.assertEqual(r.distinct_topics, 3)
        self.assertEqual(r.singleton_topics, 2)
        self.assertEqual(r.multi_event_topics, 1)
        self.assertEqual(
            r.singleton_topics + r.multi_event_topics,
            r.distinct_topics)
        self.assertEqual(r.events_in_multi_event_topics, 3)
        self.assertEqual(r.max_events_per_topic, 3)

    def test_empty_and_cli_no_names(self):
        sqlite3.connect(self.path).close()
        r = coordination_outbox_topic_breadth(self.path)
        self.assertEqual(r.events, 0)
        self.assertEqual(r.max_events_per_topic, 0)
        self.seed()
        code, payload = run_cli(
            "coordination", "--db", self.path,
            "outbox-topic-breadth-report")
        self.assertEqual(code, 0)
        self.assertEqual(payload["distinct_topics"], 3)
        dumped = json.dumps(payload)
        self.assertNotIn("topic-a", dumped)
        self.assertNotIn("evt-1", dumped)

    def test_missing_and_malformed(self):
        self.check_missing_and_malformed(
            coordination_outbox_topic_breadth,
            "outbox-topic-breadth-report",
            "CREATE TABLE outbox(seq INTEGER)")


class TestSubscriptionCursorBreadth(Case):
    def seed(self):
        box = Outbox(self.path)
        for name in ("sub-a", "sub-b", "sub-c", "sub-d"):
            box.subscribe(name)
        box.close()
        self.raw(
            ("UPDATE subscriptions SET cursor=0"
             " WHERE name IN ('sub-a','sub-b')", ()),
            ("UPDATE subscriptions SET cursor=987654"
             " WHERE name='sub-c'", ()),
            ("UPDATE subscriptions SET cursor=5"
             " WHERE name='sub-d'", ()),
            ("INSERT INTO subscriptions VALUES(?,?)",
             ("sub-e", 5)),
            # precedence: bad name beats bad cursor
            ("INSERT INTO subscriptions VALUES(?,?)",
             ("bad name!", -1)),
            ("INSERT INTO subscriptions VALUES(?,?)",
             ("sub-f", -1)),
            ("INSERT INTO subscriptions VALUES(?,?)",
             ("sub-g", "soon")))

    def test_breadth_and_reconciliation(self):
        self.seed()
        r = coordination_subscription_cursor_breadth(self.path)
        self.assertEqual(r.subscriptions, 8)
        self.assertEqual(r.valid_subscriptions, 5)
        self.assertEqual(r.invalid_name_subscriptions, 1)
        self.assertEqual(r.invalid_cursor_subscriptions, 2)
        self.assertEqual(r.duplicate_subscription_rows, 0)
        self.assertEqual(
            r.valid_subscriptions
            + r.invalid_name_subscriptions
            + r.invalid_cursor_subscriptions
            + r.duplicate_subscription_rows,
            r.subscriptions)
        # cursor values 0 (x2), 5 (x2), 987654 (x1)
        self.assertEqual(r.distinct_cursors, 3)
        self.assertEqual(r.singleton_cursors, 1)
        self.assertEqual(r.multi_subscription_cursors, 2)
        self.assertEqual(
            r.singleton_cursors
            + r.multi_subscription_cursors,
            r.distinct_cursors)
        self.assertEqual(
            r.subscriptions_in_multi_subscription_cursors, 4)
        self.assertEqual(r.max_subscriptions_per_cursor, 2)
        # overlapping subset of the valid subscriptions
        self.assertEqual(r.zero_cursor_subscriptions, 2)

    def test_duplicate_and_precedence_rows(self):
        self.raw(
            ("CREATE TABLE subscriptions(name TEXT, cursor"
             " INTEGER)", ()),
            ("INSERT INTO subscriptions VALUES(?,?)",
             ("dup-a", 3)),
            ("INSERT INTO subscriptions VALUES(?,?)",
             ("dup-a", 3)),       # duplicate
            ("INSERT INTO subscriptions VALUES(?,?)",
             ("dup-a", -1)),      # invalid cursor first
            ("INSERT INTO subscriptions VALUES(?,?)",
             ("bad name!", 3)),   # invalid name
            ("INSERT INTO subscriptions VALUES(?,?)",
             ("dup-b", 3)),
            # first row invalid: name has not joined, so the
            # first valid row for it still joins
            ("INSERT INTO subscriptions VALUES(?,?)",
             ("dup-c", -1)),
            ("INSERT INTO subscriptions VALUES(?,?)",
             ("dup-c", 7)))
        r = coordination_subscription_cursor_breadth(self.path)
        self.assertEqual(r.subscriptions, 7)
        self.assertEqual(r.valid_subscriptions, 3)
        self.assertEqual(r.invalid_name_subscriptions, 1)
        self.assertEqual(r.invalid_cursor_subscriptions, 2)
        self.assertEqual(r.duplicate_subscription_rows, 1)
        self.assertEqual(r.distinct_cursors, 2)
        self.assertEqual(r.singleton_cursors, 1)
        self.assertEqual(r.multi_subscription_cursors, 1)
        self.assertEqual(r.max_subscriptions_per_cursor, 2)
        self.assertEqual(r.zero_cursor_subscriptions, 0)

    def test_empty_and_cli_no_names(self):
        sqlite3.connect(self.path).close()
        r = coordination_subscription_cursor_breadth(self.path)
        self.assertEqual(r.subscriptions, 0)
        self.assertEqual(r.max_subscriptions_per_cursor, 0)
        self.seed()
        code, payload = run_cli(
            "coordination", "--db", self.path,
            "subscription-cursor-breadth-report")
        self.assertEqual(code, 0)
        self.assertEqual(payload["distinct_cursors"], 3)
        dumped = json.dumps(payload)
        self.assertNotIn("sub-a", dumped)
        self.assertNotIn("987654", dumped)

    def test_missing_and_malformed(self):
        self.check_missing_and_malformed(
            coordination_subscription_cursor_breadth,
            "subscription-cursor-breadth-report",
            "CREATE TABLE subscriptions(name TEXT)")


class TestTombstoneBreadth(Case):
    def seed(self):
        Outbox(self.path).close()
        ToolLedger(self.path).close()
        self.raw(
            ("INSERT INTO outbox_tombstones VALUES(?,?,?,?)",
             ("id-shared-all", "topic-a", "d" * 64, 1)),
            ("INSERT INTO outbox_tombstones VALUES(?,?,?,?)",
             ("id-two", "topic-a", "d" * 64, 2)),
            # valid identity, garbage metadata: joins --
            # metadata validity is 18.2/20.3, never read here
            ("INSERT INTO outbox_tombstones VALUES(?,?,?,?)",
             ("id-one-out", "bad topic!", "x", -5)),
            ("INSERT INTO outbox_tombstones VALUES(?,?,?,?)",
             ("bad id!", "topic-a", "d" * 64, 3)),
            ("INSERT INTO subscription_tombstones"
             " VALUES(?,?)", ("id-shared-all", 10)),
            ("INSERT INTO subscription_tombstones"
             " VALUES(?,?)", ("id-two", -9)),
            ("INSERT INTO subscription_tombstones"
             " VALUES(?,?)", ("id-one-sub", 0)),
            ("INSERT INTO tool_ledger_tombstones VALUES(?,?)",
             ("id-shared-all", "d" * 64)),
            ("INSERT INTO tool_ledger_tombstones VALUES(?,?)",
             ("id-one-led", "d" * 64)),
            ("INSERT INTO tool_ledger_tombstones VALUES(?,?)",
             (b"\x00\x01", "d" * 64)))

    def test_breadth_and_reconciliation(self):
        self.seed()
        r = coordination_tombstone_breadth(self.path)
        self.assertEqual(r.outbox_tombstones, 4)
        self.assertEqual(r.invalid_outbox_identities, 1)
        self.assertEqual(r.distinct_outbox_identities, 3)
        self.assertEqual(r.subscription_tombstones, 3)
        self.assertEqual(
            r.invalid_subscription_identities, 0)
        self.assertEqual(
            r.distinct_subscription_identities, 3)
        self.assertEqual(r.ledger_tombstones, 3)
        self.assertEqual(r.invalid_ledger_identities, 1)
        self.assertEqual(r.distinct_ledger_identities, 2)
        self.assertEqual(r.tombstones, 10)
        self.assertEqual(r.valid_identity_rows, 8)
        self.assertEqual(r.invalid_identity_rows, 2)
        self.assertEqual(
            r.valid_identity_rows + r.invalid_identity_rows,
            r.tombstones)
        self.assertEqual(r.duplicate_identity_rows, 0)
        # id-shared-all in 3, id-two in 2, three singletons
        self.assertEqual(r.distinct_identities, 5)
        self.assertEqual(r.identities_in_one_table, 3)
        self.assertEqual(r.identities_in_two_tables, 1)
        self.assertEqual(r.identities_in_three_tables, 1)
        self.assertEqual(
            r.identities_in_one_table
            + r.identities_in_two_tables
            + r.identities_in_three_tables,
            r.distinct_identities)
        self.assertEqual(r.identity_table_memberships, 8)
        self.assertEqual(
            r.identity_table_memberships,
            r.distinct_outbox_identities
            + r.distinct_subscription_identities
            + r.distinct_ledger_identities)
        self.assertEqual(
            r.valid_identity_rows,
            r.identity_table_memberships
            + r.duplicate_identity_rows)

    def test_duplicate_identity_rows(self):
        # non-PK schema: identity repeats within one table
        self.raw(
            ("CREATE TABLE outbox_tombstones(event_id TEXT)",
             ()),
            ("CREATE TABLE subscription_tombstones(name TEXT)",
             ()),
            ("CREATE TABLE tool_ledger_tombstones(key TEXT)",
             ()),
            ("INSERT INTO outbox_tombstones VALUES(?)",
             ("dup-id",)),
            ("INSERT INTO outbox_tombstones VALUES(?)",
             ("dup-id",)),
            ("INSERT INTO outbox_tombstones VALUES(?)",
             ("bad id!",)),
            ("INSERT INTO subscription_tombstones VALUES(?)",
             ("dup-id",)))
        r = coordination_tombstone_breadth(self.path)
        self.assertEqual(r.outbox_tombstones, 3)
        self.assertEqual(r.invalid_outbox_identities, 1)
        self.assertEqual(r.distinct_outbox_identities, 1)
        self.assertEqual(r.tombstones, 4)
        self.assertEqual(r.valid_identity_rows, 3)
        self.assertEqual(r.invalid_identity_rows, 1)
        self.assertEqual(r.duplicate_identity_rows, 1)
        self.assertEqual(r.distinct_identities, 1)
        self.assertEqual(r.identities_in_one_table, 0)
        self.assertEqual(r.identities_in_two_tables, 1)
        self.assertEqual(r.identities_in_three_tables, 0)
        self.assertEqual(r.identity_table_memberships, 2)

    def test_empty_and_cli_no_names(self):
        sqlite3.connect(self.path).close()
        r = coordination_tombstone_breadth(self.path)
        self.assertEqual(r.tombstones, 0)
        self.assertEqual(r.distinct_identities, 0)
        self.seed()
        code, payload = run_cli(
            "coordination", "--db", self.path,
            "tombstone-breadth-report")
        self.assertEqual(code, 0)
        self.assertEqual(payload["distinct_identities"], 5)
        dumped = json.dumps(payload)
        self.assertNotIn("id-shared-all", dumped)
        self.assertNotIn("id-one-led", dumped)

    def test_missing_and_malformed(self):
        self.check_missing_and_malformed(
            coordination_tombstone_breadth,
            "tombstone-breadth-report",
            "CREATE TABLE outbox_tombstones(topic TEXT)")


if __name__ == "__main__":
    unittest.main()
