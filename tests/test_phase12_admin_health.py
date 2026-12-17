"""Phase 12.1-12.3: lease admin, health snapshot, ledger prune CLI."""

import io
import json
import os
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout

from forgemind.cli import main
from forgemind.coordination import (
    CoordinationError, LeaseStore, Outbox, ToolLedger,
    coordination_health)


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


class TestLeaseAdmin(Case):
    def test_list_includes_inactive_ordered(self):
        store = LeaseStore(self.path)
        a = store.acquire("res-b", "owner-1", 60, now=1000.0)
        store.acquire("res-a", "owner-2", 60, now=1000.0)
        store.release(a)
        rows = store.list_leases(now=1001.0)
        self.assertEqual([r.resource for r in rows], ["res-a", "res-b"])
        self.assertTrue(rows[0].active)
        self.assertFalse(rows[1].active)
        self.assertIsNone(rows[1].owner)
        self.assertEqual([r.resource for r in store.list_leases(limit=1)],
                         ["res-a"])
        for bad in (0, 1001, True, "x"):
            with self.assertRaises(CoordinationError) as cm:
                store.list_leases(limit=bad)
            self.assertEqual(cm.exception.code, "invalid_limit")
        store.close()

    def test_force_expire_fences_old_holder_and_bumps_token(self):
        store = LeaseStore(self.path)
        lease = store.acquire("res", "owner-1", 600, now=1000.0)
        info = store.force_expire("res", expected_token=lease.fencing_token,
                                  now=1001.0)
        self.assertFalse(info.active)
        self.assertEqual(info.fencing_token, lease.fencing_token + 1)
        self.assertFalse(store.check_fencing(
            "res", lease.fencing_token, now=1001.0))
        # Idempotent repeat with the new token: no second bump.
        again = store.force_expire("res", expected_token=info.fencing_token,
                                   now=1002.0)
        self.assertEqual(again.fencing_token, info.fencing_token)
        # Next acquire never reissues the fenced token.
        nxt = store.acquire("res", "owner-2", 60, now=1003.0)
        self.assertGreater(nxt.fencing_token, info.fencing_token)
        store.close()

    def test_force_expire_refusals_change_nothing(self):
        store = LeaseStore(self.path)
        lease = store.acquire("res", "owner-1", 600, now=1000.0)
        with self.assertRaises(CoordinationError) as cm:
            store.force_expire("res", expected_token=lease.fencing_token + 9,
                               now=1001.0)
        self.assertEqual(cm.exception.code, "lease_changed")
        with self.assertRaises(CoordinationError) as cm:
            store.force_expire("nope", expected_token=1, now=1001.0)
        self.assertEqual(cm.exception.code, "unknown_lease")
        for bad in (0, -1, True, "1"):
            with self.assertRaises(CoordinationError) as cm:
                store.force_expire("res", expected_token=bad, now=1001.0)
            self.assertEqual(cm.exception.code, "invalid_token")
        self.assertTrue(store.check_fencing(
            "res", lease.fencing_token, now=1001.0))
        store.close()

    def test_concurrent_force_expire_single_winner(self):
        store = LeaseStore(self.path)
        lease = store.acquire("res", "owner-1", 600, now=1000.0)
        results = []

        def attempt():
            other = LeaseStore(self.path)
            try:
                results.append(("ok", other.force_expire(
                    "res", expected_token=lease.fencing_token, now=1001.0)))
            except CoordinationError as exc:
                results.append(("err", exc.code))
            finally:
                other.close()

        threads = [threading.Thread(target=attempt) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        oks = [r for kind, r in results if kind == "ok"]
        self.assertEqual(len(oks), 1)
        self.assertEqual({r for kind, r in results if kind == "err"},
                         {"lease_changed"})
        store.close()

    def test_cli_leases_and_force_expire_hygiene(self):
        store = LeaseStore(self.path)
        lease = store.acquire("res", "owner-1", 600)
        store.close()
        code, payload = run_cli("coordination", "--db", self.path, "leases")
        self.assertEqual(code, 0)
        self.assertEqual(payload["leases"][0]["fencing_token"],
                         lease.fencing_token)
        self.assertTrue(payload["leases"][0]["active"])
        # No confirm: refused, lease untouched.
        code, payload = run_cli(
            "coordination", "--db", self.path, "force-expire",
            "--resource", "res", "--expected-token",
            str(lease.fencing_token))
        self.assertEqual((code, payload["error"]),
                         (2, "force_expire_not_confirmed"))
        code, payload = run_cli(
            "coordination", "--db", self.path, "force-expire",
            "--resource", "res", "--expected-token",
            str(lease.fencing_token), "--confirm")
        self.assertEqual(code, 0)
        self.assertFalse(payload["active"])
        self.assertEqual(payload["fencing_token"],
                         lease.fencing_token + 1)
        missing = os.path.join(self.tmp.name, "missing.db")
        for argv in (("leases",), ("health",),
                     ("force-expire", "--resource", "r",
                      "--expected-token", "1", "--confirm"),
                     ("ledger-prune", "--before", "100"),
                     ("ledger-prune", "--before", "100", "--dry-run")):
            code, payload = run_cli(
                "coordination", "--db", missing, *argv)
            self.assertEqual((code, payload["error"]),
                             (2, "coordination_db_missing"), argv)
            self.assertFalse(os.path.exists(missing))


class TestHealth(Case):
    def test_snapshot_counts_and_attention(self):
        store = LeaseStore(self.path)
        store.acquire("res", "owner-1", 600, now=1000.0)
        old = store.acquire("old", "owner-2", 10, now=1000.0)
        store.release(old)
        store.close()
        outbox = Outbox(self.path, max_attempts=1)
        outbox.subscribe("sub-a")
        outbox.subscribe("sub-b")
        outbox.append("e1", "topic", {"x": 1})
        outbox.poll("sub-a")
        outbox.nack("sub-a", 1)  # dead-letters at max_attempts=1
        outbox.close()
        ledger = ToolLedger(self.path)
        ledger.reserve("k-unknown", "tool", 1, 100)
        ledger.mark_unknown("k-unknown")
        ledger.reserve("k-reserved", "tool", 1, 100)
        ledger.close()
        h = coordination_health(self.path, now=1001.0)
        self.assertEqual((h.leases_active, h.leases_inactive), (1, 1))
        self.assertEqual((h.events, h.dead_letters, h.subscriptions),
                         (1, 1, 2))
        # sub-a cursor passed the dead letter; sub-b still owes it.
        self.assertEqual(h.total_lag, 1)
        self.assertEqual((h.ledger_reserved, h.ledger_unknown), (1, 1))
        self.assertTrue(h.attention)
        code, payload = run_cli("coordination", "--db", self.path, "health")
        self.assertEqual(code, 1)
        self.assertTrue(payload["attention"])
        self.assertTrue(payload["snapshot"])

    def test_clean_health_exit_zero_and_subset_db(self):
        ledger = ToolLedger(self.path)
        ledger.reserve("k", "tool", 1, 100)
        ledger.settle("k")
        ledger.close()
        h = coordination_health(self.path)
        self.assertFalse(h.attention)
        self.assertEqual(h.events, 0)
        code, payload = run_cli("coordination", "--db", self.path, "health")
        self.assertEqual(code, 0)
        self.assertFalse(payload["attention"])

    def test_health_malformed_table_unavailable(self):
        import sqlite3
        conn = sqlite3.connect(self.path)
        conn.execute("CREATE TABLE leases(x TEXT)")
        conn.commit()
        conn.close()
        with self.assertRaises(CoordinationError) as cm:
            coordination_health(self.path)
        self.assertEqual(cm.exception.code, "coordination_db_unavailable")
        code, payload = run_cli("coordination", "--db", self.path, "health")
        self.assertEqual((code, payload["error"]),
                         (2, "coordination_db_unavailable"))


class TestLedgerPrune(Case):
    def seed(self):
        ledger = ToolLedger(self.path)
        for key, state in (("k-old-settled", "settled"),
                           ("k-old-released", "released"),
                           ("k-old-unknown", "unknown"),
                           ("k-old-reserved", None)):
            ledger.reserve(key, "tool", 1, 1000,
                           window_seconds=60, now=125.0)
            if state == "settled":
                ledger.settle(key)
            elif state == "released":
                ledger.release(key)
            elif state == "unknown":
                ledger.mark_unknown(key)
        ledger.reserve("k-lifetime", "tool", 1, 1000)
        ledger.settle("k-lifetime")
        ledger.reserve("k-new", "tool", 1, 1000,
                       window_seconds=60, now=10000.0)
        ledger.settle("k-new")
        return ledger

    def test_prune_limit_dry_run_and_tombstones(self):
        ledger = self.seed()
        self.assertEqual(ledger.prune(before=1000, dry_run=True), 2)
        self.assertEqual(ledger.tombstone_count(), 0)
        self.assertEqual(ledger.prune(before=1000, limit=1), 1)
        self.assertEqual(ledger.tombstone_count(), 1)
        self.assertEqual(ledger.prune(before=1000, limit=10), 1)
        self.assertEqual(ledger.prune(before=1000), 0)
        # Pruned key can never re-execute.
        with self.assertRaises(CoordinationError) as cm:
            ledger.reserve("k-old-settled", "tool", 1, 1000,
                           window_seconds=60, now=125.0)
        self.assertEqual(cm.exception.code, "key_retired")
        # Unknown/reserved/lifetime/new rows survive.
        self.assertEqual([r.key for r in ledger.list_unknown()],
                         ["k-old-unknown"])
        for bad in (0, 100001, True):
            with self.assertRaises(CoordinationError) as cm:
                ledger.prune(before=1000, limit=bad)
            self.assertEqual(cm.exception.code, "invalid_limit")
        ledger.close()

    def test_cli_ledger_prune_roundtrip(self):
        ledger = self.seed()
        ledger.close()
        code, payload = run_cli(
            "coordination", "--db", self.path, "ledger-prune",
            "--before", "1000", "--dry-run")
        self.assertEqual((code, payload["count"], payload["tombstones"]),
                         (0, 2, 0))
        code, payload = run_cli(
            "coordination", "--db", self.path, "ledger-prune",
            "--before", "1000", "--limit", "1")
        self.assertEqual((code, payload["count"], payload["tombstones"]),
                         (0, 1, 1))
        code, payload = run_cli(
            "coordination", "--db", self.path, "ledger-prune",
            "--before", "1000", "--limit", "0")
        self.assertEqual((code, payload["error"]), (2, "invalid_limit"))


if __name__ == "__main__":
    unittest.main()
