"""Phase 12.4-12.6: verify, subscription admin, ledger listing."""

import io
import json
import os
import sqlite3
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout

from forgemind.cli import main
from forgemind.coordination import (
    CoordinationError, LeaseStore, Outbox, ToolLedger,
    backup_coordination, coordination_verify, restore_coordination)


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

    def raw(self, sql, params=()):
        conn = sqlite3.connect(self.path)
        conn.execute(sql, params)
        conn.commit()
        conn.close()


class TestVerify(Case):
    def test_clean_full_db_ok(self):
        store = LeaseStore(self.path)
        store.acquire("res", "owner-1", 600, now=1000.0)
        store.close()
        box = Outbox(self.path)
        box.subscribe("sub-a")
        seq = box.append("ev-1", "topic", {"x": 1})
        box.poll("sub-a")
        box.ack("sub-a", seq)
        box.close()
        ledger = ToolLedger(self.path)
        ledger.reserve("k1", "tool", 5, 100)
        ledger.settle("k1")
        ledger.close()
        v = coordination_verify(self.path)
        self.assertTrue(v.ok)
        self.assertEqual(v.problems, ())
        self.assertIn("leases", v.tables)
        self.assertIn("subscription_tombstones", v.tables)

    def test_missing_file_creates_nothing(self):
        with self.assertRaises(CoordinationError) as cm:
            coordination_verify(self.path)
        self.assertEqual(cm.exception.code, "coordination_db_missing")
        self.assertFalse(os.path.exists(self.path))
        code, payload = run_cli(
            "coordination", "--db", self.path, "verify")
        self.assertEqual(code, 2)
        self.assertEqual(payload["error"], "coordination_db_missing")
        self.assertFalse(os.path.exists(self.path))

    def test_subset_db_ok(self):
        store = LeaseStore(self.path)
        lease = store.acquire("res", "owner-1", 600, now=1000.0)
        store.release(lease)
        store.close()
        v = coordination_verify(self.path)
        self.assertTrue(v.ok)
        self.assertEqual(v.tables, ("leases",))

    def test_problems_reported_with_counts_no_ids(self):
        store = LeaseStore(self.path)
        store.acquire("res-secret", "owner-1", 600, now=1000.0)
        store.close()
        box = Outbox(self.path)
        box.subscribe("sub-a")
        box.append("ev-1", "topic", None)
        box.close()
        ledger = ToolLedger(self.path)
        ledger.reserve("k-secret", "tool", 5, 100)
        ledger.close()
        self.raw("UPDATE leases SET token=0")
        self.raw("UPDATE subscriptions SET cursor=99")
        self.raw("INSERT INTO deliveries(sub,seq,dead,acked)"
                 " VALUES('ghost',777,1,1)")
        self.raw("UPDATE tool_ledger SET state='bogus', cost=-1")
        v = coordination_verify(self.path)
        self.assertFalse(v.ok)
        codes = dict(v.problems)
        self.assertEqual(codes["lease_invalid_token"], 1)
        self.assertEqual(codes["subscription_cursor_beyond_tail"], 1)
        self.assertEqual(codes["delivery_orphan_event"], 1)
        self.assertEqual(codes["delivery_orphan_subscription"], 1)
        self.assertEqual(codes["delivery_dead_and_acked"], 1)
        self.assertEqual(codes["ledger_invalid_state"], 1)
        self.assertEqual(codes["ledger_negative_cost"], 1)
        blob = repr(v.problems)
        self.assertNotIn("res-secret", blob)
        self.assertNotIn("k-secret", blob)
        code, payload = run_cli(
            "coordination", "--db", self.path, "verify")
        self.assertEqual(code, 1)
        self.assertFalse(payload["ok"])
        self.assertTrue(payload["snapshot"])

    def test_tombstone_overlap_and_window_mismatch(self):
        box = Outbox(self.path)
        box.subscribe("sub-a")
        seq = box.append("ev-1", "topic", None)
        box.ack("sub-a", seq)
        self.assertEqual(box.prune(), 1)
        box.append("ev-2", "topic", None)
        box.close()
        ledger = ToolLedger(self.path)
        ledger.reserve("k1", "tool", 5, 100, window_seconds=60,
                       now=1000.0)
        ledger.settle("k1")
        self.assertEqual(ledger.prune(before=2000.0), 1)
        ledger.reserve("k2", "tool", 5, 100)
        ledger.close()
        self.raw("INSERT INTO outbox(event_id,topic,payload,digest)"
                 " SELECT event_id,topic,x'6e756c6c',digest"
                 " FROM outbox_tombstones")
        self.raw("INSERT INTO tool_ledger(key,tool,cost,state,digest)"
                 " SELECT key,'tool',1,'settled',digest"
                 " FROM tool_ledger_tombstones")
        self.raw("UPDATE tool_ledger SET window_start=5"
                 " WHERE key='k2'")
        codes = dict(coordination_verify(self.path).problems)
        self.assertEqual(codes["event_also_tombstoned"], 1)
        self.assertEqual(codes["ledger_key_also_tombstoned"], 1)
        self.assertEqual(codes["ledger_window_mismatch"], 1)

    def test_malformed_table_unavailable_not_ok(self):
        conn = sqlite3.connect(self.path)
        conn.execute("CREATE TABLE leases(x TEXT)")
        conn.commit()
        conn.close()
        with self.assertRaises(CoordinationError) as cm:
            coordination_verify(self.path)
        self.assertEqual(cm.exception.code,
                         "coordination_db_unavailable")


class TestSubscriptions(Case):
    def _box_with_events(self):
        box = Outbox(self.path, max_attempts=1)
        box.subscribe("sub-a")
        box.subscribe("sub-b")
        for i in (1, 2, 3):
            box.append(f"ev-{i}", "topic", {"i": i})
        return box

    def test_list_lag_and_dead(self):
        box = self._box_with_events()
        events = box.poll("sub-a", limit=2)
        box.ack("sub-a", events[0].seq)
        box.nack("sub-a", events[1].seq)  # dead at max_attempts=1
        rows = box.list_subscriptions()
        self.assertEqual([r.name for r in rows], ["sub-a", "sub-b"])
        self.assertEqual(rows[0].cursor, events[1].seq)
        self.assertEqual(rows[0].lag, 1)
        self.assertEqual(rows[0].dead_letters, 1)
        self.assertEqual(rows[1].lag, 3)
        self.assertEqual(
            [r.name for r in box.list_subscriptions(limit=1)],
            ["sub-a"])
        for bad in (0, 1001, True):
            with self.assertRaises(CoordinationError) as cm:
                box.list_subscriptions(limit=bad)
            self.assertEqual(cm.exception.code, "invalid_limit")
        box.close()

    def test_drop_retires_name_and_discards_lag(self):
        box = self._box_with_events()
        info = box.drop_subscription("sub-b", expected_cursor=0)
        self.assertEqual(info.lag, 3)
        self.assertEqual([r.name for r in box.list_subscriptions()],
                         ["sub-a"])
        with self.assertRaises(CoordinationError) as cm:
            box.subscribe("sub-b")
        self.assertEqual(cm.exception.code, "subscription_retired")
        with self.assertRaises(CoordinationError) as cm:
            box.poll("sub-b")
        self.assertEqual(cm.exception.code, "unknown_subscription")
        # Remaining subscription still blocks prune of owed events;
        # acking all makes them prune-eligible (explicit decision).
        for ev in box.poll("sub-a"):
            box.ack("sub-a", ev.seq)
        self.assertEqual(box.prune(), 3)
        box.close()
        self.assertTrue(coordination_verify(self.path).ok)

    def test_drop_refusals_change_nothing(self):
        box = self._box_with_events()
        events = box.poll("sub-a", limit=1)
        box.ack("sub-a", events[0].seq)
        with self.assertRaises(CoordinationError) as cm:
            box.drop_subscription("sub-a", expected_cursor=0)
        self.assertEqual(cm.exception.code, "subscription_changed")
        with self.assertRaises(CoordinationError) as cm:
            box.drop_subscription("nope", expected_cursor=0)
        self.assertEqual(cm.exception.code, "unknown_subscription")
        for bad in (-1, True, "0"):
            with self.assertRaises(CoordinationError) as cm:
                box.drop_subscription("sub-a", expected_cursor=bad)
            self.assertEqual(cm.exception.code, "invalid_cursor")
        self.assertEqual(len(box.list_subscriptions()), 2)
        box.close()

    def test_drop_blocked_by_dead_letters(self):
        box = self._box_with_events()
        events = box.poll("sub-a", limit=1)
        box.nack("sub-a", events[0].seq)
        cursor = box.list_subscriptions()[0].cursor
        with self.assertRaises(CoordinationError) as cm:
            box.drop_subscription("sub-a", expected_cursor=cursor)
        self.assertEqual(cm.exception.code,
                         "subscription_has_dead_letters")
        # Acking the dead letter resolves it; drop then succeeds.
        box.ack("sub-a", events[0].seq)
        cursor = box.list_subscriptions()[0].cursor
        info = box.drop_subscription("sub-a",
                                     expected_cursor=cursor)
        self.assertEqual(info.dead_letters, 0)
        box.close()

    def test_drop_last_subscription_prunes_nothing(self):
        box = Outbox(self.path)
        box.subscribe("only")
        box.append("ev-1", "topic", None)
        box.drop_subscription("only", expected_cursor=0)
        self.assertEqual(box.prune(dry_run=True), 0)
        self.assertEqual(box.prune(), 0)
        box.close()

    def test_cli_subscriptions_and_drop(self):
        box = self._box_with_events()
        box.close()
        code, payload = run_cli(
            "coordination", "--db", self.path, "subscriptions")
        self.assertEqual(code, 0)
        self.assertEqual(payload["count"], 2)
        self.assertEqual(payload["retired_names"], 0)
        self.assertEqual(payload["subscriptions"][1]["lag"], 3)
        code, payload = run_cli(
            "coordination", "--db", self.path, "drop-subscription",
            "--subscription", "sub-b", "--expected-cursor", "0")
        self.assertEqual(code, 2)
        self.assertEqual(payload["error"],
                         "drop_subscription_not_confirmed")
        code, payload = run_cli(
            "coordination", "--db", self.path, "drop-subscription",
            "--subscription", "sub-b", "--expected-cursor", "0",
            "--confirm")
        self.assertEqual(code, 0)
        self.assertEqual(payload["lag_discarded"], 3)
        self.assertTrue(payload["name_retired"])
        code, payload = run_cli(
            "coordination", "--db", self.path, "subscriptions")
        self.assertEqual(payload["count"], 1)
        self.assertEqual(payload["retired_names"], 1)

    def test_cli_missing_db(self):
        code, payload = run_cli(
            "coordination", "--db", self.path, "subscriptions")
        self.assertEqual(code, 2)
        self.assertEqual(payload["error"], "coordination_db_missing")
        self.assertFalse(os.path.exists(self.path))
        code, payload = run_cli(
            "coordination", "--db", self.path, "drop-subscription",
            "--subscription", "x", "--expected-cursor", "0",
            "--confirm")
        self.assertEqual(code, 2)
        self.assertEqual(payload["error"], "coordination_db_missing")
        self.assertFalse(os.path.exists(self.path))

    def test_concurrent_drops_single_winner(self):
        box = self._box_with_events()
        box.close()
        results = []
        def drop():
            b = Outbox(self.path)
            try:
                b.drop_subscription("sub-b", expected_cursor=0)
                results.append("ok")
            except CoordinationError as exc:
                results.append(exc.code)
            finally:
                b.close()
        threads = [threading.Thread(target=drop) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(sorted(results),
                         ["ok", "unknown_subscription"])

    def test_dead_and_acked_still_blocks_drop(self):
        box = self._box_with_events()
        events = box.poll("sub-a", limit=1)
        box.close()
        self.raw("UPDATE deliveries SET dead=1, acked=1"
                 " WHERE sub='sub-a' AND seq=?", (events[0].seq,))
        box = Outbox(self.path)
        with self.assertRaises(CoordinationError) as cm:
            box.drop_subscription("sub-a", expected_cursor=0)
        self.assertEqual(cm.exception.code,
                         "subscription_has_dead_letters")
        box.close()

    def test_backup_restore_keeps_retired_names(self):
        box = self._box_with_events()
        box.drop_subscription("sub-b", expected_cursor=0)
        box.close()
        backup = os.path.join(self.tmp.name, "backup.db")
        result = backup_coordination(self.path, backup)
        self.assertIn("subscription_tombstones", result.tables)
        restored = os.path.join(self.tmp.name, "restored.db")
        restore_coordination(backup, restored, confirm=True,
                             quiesced=True)
        box = Outbox(restored)
        with self.assertRaises(CoordinationError) as cm:
            box.subscribe("sub-b")
        self.assertEqual(cm.exception.code, "subscription_retired")
        box.close()


class TestLedgerList(Case):
    def _ledger(self):
        ledger = ToolLedger(self.path)
        ledger.reserve("k-res", "tool-a", 5, 1000)
        ledger.reserve("k-set", "tool-a", 7, 1000)
        ledger.settle("k-set")
        ledger.reserve("k-rel", "tool-b", 3, 1000)
        ledger.release("k-rel")
        ledger.reserve("k-unk", "tool-b", 9, 1000)
        ledger.mark_unknown("k-unk")
        return ledger

    def test_list_filters_ordered(self):
        ledger = self._ledger()
        rows = ledger.list_ledger()
        self.assertEqual([r.key for r in rows],
                         ["k-rel", "k-res", "k-set", "k-unk"])
        self.assertEqual(
            [r.key for r in ledger.list_ledger(state="unknown")],
            ["k-unk"])
        self.assertEqual(
            [r.key for r in ledger.list_ledger(tool="tool-a")],
            ["k-res", "k-set"])
        self.assertEqual(
            [r.key for r in ledger.list_ledger(
                state="settled", tool="tool-b")], [])
        self.assertEqual(len(ledger.list_ledger(limit=2)), 2)
        ledger.close()

    def test_list_refusals_and_no_mutation(self):
        ledger = self._ledger()
        with self.assertRaises(CoordinationError) as cm:
            ledger.list_ledger(state="bogus")
        self.assertEqual(cm.exception.code, "invalid_state")
        with self.assertRaises(CoordinationError) as cm:
            ledger.list_ledger(limit=0)
        self.assertEqual(cm.exception.code, "invalid_limit")
        before = [(r.key, r.state) for r in ledger.list_ledger()]
        ledger.list_ledger(state="reserved")
        after = [(r.key, r.state) for r in ledger.list_ledger()]
        self.assertEqual(before, after)
        ledger.close()

    def test_cli_ledger(self):
        ledger = self._ledger()
        ledger.close()
        code, payload = run_cli(
            "coordination", "--db", self.path, "ledger",
            "--state", "unknown")
        self.assertEqual(code, 0)
        self.assertEqual(payload["count"], 1)
        self.assertEqual(payload["ledger"][0]["key"], "k-unk")
        self.assertNotIn("digest", payload["ledger"][0])
        code, payload = run_cli(
            "coordination", "--db", self.path, "ledger",
            "--limit", "2")
        self.assertEqual(payload["count"], 2)
        self.assertTrue(payload["truncated"])
        code, payload = run_cli(
            "coordination", "--db", self.path, "ledger",
            "--state", "bogus")
        self.assertEqual(code, 2)
        self.assertEqual(payload["error"], "invalid_state")

    def test_cli_ledger_missing_and_subset(self):
        code, payload = run_cli(
            "coordination", "--db", self.path, "ledger")
        self.assertEqual(code, 2)
        self.assertEqual(payload["error"], "coordination_db_missing")
        self.assertFalse(os.path.exists(self.path))
        store = LeaseStore(self.path)
        store.close()
        code, payload = run_cli(
            "coordination", "--db", self.path, "ledger")
        self.assertEqual(code, 0)
        self.assertEqual(payload["count"], 0)
        code, payload = run_cli(
            "coordination", "--db", self.path, "subscriptions")
        self.assertEqual(code, 0)
        self.assertEqual(payload["count"], 0)
        code, payload = run_cli(
            "coordination", "--db", self.path, "verify")
        self.assertEqual(code, 0)
        self.assertTrue(payload["ok"])


if __name__ == "__main__":
    unittest.main()
