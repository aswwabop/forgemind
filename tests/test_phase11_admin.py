"""Phase 11.10: unknown-ledger listing and explicit reconcile admin."""

import io
import json
import os
import sqlite3
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout

from forgemind.cli import main
from forgemind.coordination import CoordinationError, ToolLedger


class LedgerCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "coord.db")
        self.ledger = ToolLedger(self.path)

    def tearDown(self):
        self.ledger.close()
        self.tmp.cleanup()

    def seed_unknown(self, key, tool="tool", cost=3, **kwargs):
        self.ledger.reserve(key, tool, cost, 1000, **kwargs)
        self.ledger.mark_unknown(key)


class TestListUnknown(LedgerCase):
    def test_only_unknown_rows_ordered_by_key(self):
        self.seed_unknown("k-b", cost=2)
        self.seed_unknown("k-a", tool="other", cost=5)
        self.ledger.reserve("k-reserved", "tool", 1, 1000)
        self.ledger.reserve("k-settled", "tool", 1, 1000)
        self.ledger.settle("k-settled")
        self.ledger.reserve("k-released", "tool", 1, 1000)
        self.ledger.release("k-released")
        rows = self.ledger.list_unknown()
        self.assertEqual([r.key for r in rows], ["k-a", "k-b"])
        self.assertEqual(
            [(r.tool, r.cost, r.state, r.window_start) for r in rows],
            [("other", 5, "unknown", None), ("tool", 2, "unknown", None)])
        self.assertEqual([r.key for r in self.ledger.list_unknown(limit=1)],
                         ["k-a"])

    def test_window_start_reported_and_listing_mutates_nothing(self):
        self.seed_unknown("k-win", window_seconds=60, now=125.0)
        usage_before = self.ledger.usage("tool")
        first = self.ledger.list_unknown()
        self.assertEqual(first[0].window_start, 120.0)
        # Listing is read-only: still unknown, still charged.
        self.assertEqual(self.ledger.list_unknown(), first)
        self.assertEqual(self.ledger.usage("tool"), usage_before)
        replay = self.ledger.reserve("k-win", "tool", 3, 1000,
                                      window_seconds=60, now=125.0)
        self.assertEqual(replay.state, "unknown")
        self.assertFalse(replay.fresh)

    def test_empty_and_limit_validation(self):
        self.assertEqual(self.ledger.list_unknown(), [])
        for bad in (0, -1, 1001, True, 1.5, "10", None):
            with self.assertRaises(CoordinationError) as ctx:
                self.ledger.list_unknown(limit=bad)
            self.assertEqual(ctx.exception.code, "invalid_limit")


class TestReconcileSemantics(LedgerCase):
    def test_settled_repeat_idempotent_opposite_refused(self):
        self.seed_unknown("k", cost=4)
        row = self.ledger.reconcile("k", "settled")
        self.assertEqual(row.state, "settled")
        self.assertEqual(self.ledger.reconcile("k", "settled"), row)
        with self.assertRaises(CoordinationError) as ctx:
            self.ledger.reconcile("k", "released")
        self.assertEqual(ctx.exception.code, "invalid_transition")
        # Refusal changed nothing: charge stands, no longer unknown.
        self.assertEqual(self.ledger.usage("tool"), 4)
        self.assertEqual(self.ledger.list_unknown(), [])

    def test_released_repeat_idempotent_opposite_refused(self):
        self.seed_unknown("k", cost=4)
        row = self.ledger.reconcile("k", "released")
        self.assertEqual(self.ledger.reconcile("k", "released"), row)
        with self.assertRaises(CoordinationError) as ctx:
            self.ledger.reconcile("k", "settled")
        self.assertEqual(ctx.exception.code, "invalid_transition")
        self.assertEqual(self.ledger.usage("tool"), 0)

    def test_reserved_unknown_key_and_bad_inputs(self):
        self.ledger.reserve("k-reserved", "tool", 1, 1000)
        cases = [
            (("k-reserved", "settled"), "invalid_transition"),
            (("k-reserved", "released"), "invalid_transition"),
            (("nope", "settled"), "unknown_key"),
            (("k-reserved", "unknown"), "invalid_outcome"),
            (("k-reserved", None), "invalid_outcome"),
            (("bad key!", "settled"), "invalid_id"),
            # Outcome is validated before the key (pinned precedence).
            (("bad key!", "bogus"), "invalid_outcome"),
        ]
        for (key, outcome), code in cases:
            with self.assertRaises(CoordinationError) as ctx:
                self.ledger.reconcile(key, outcome)
            self.assertEqual(ctx.exception.code, code, (key, outcome))
        # The reserved row was never touched by refused reconciles.
        self.assertEqual(
            self.ledger.reserve("k-reserved", "tool", 1, 1000).state,
            "reserved")

    def test_concurrent_opposite_reconcile_exactly_one_wins(self):
        self.seed_unknown("k")
        outcomes, errors = [], []

        def attempt(outcome):
            ledger = ToolLedger(self.path)
            try:
                outcomes.append(ledger.reconcile("k", outcome).state)
            except CoordinationError as exc:
                errors.append(exc.code)
            finally:
                ledger.close()

        threads = [threading.Thread(target=attempt, args=(o,))
                   for o in ("settled", "released")]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(len(outcomes), 1)
        self.assertEqual(errors, ["invalid_transition"])
        # Final state is the winner's, and repeating it is idempotent.
        self.assertEqual(
            self.ledger.reconcile("k", outcomes[0]).state, outcomes[0])


class TestAdminCli(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "coord.db")

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(["coordination", "--db", self.db, *argv])
        return code, out.getvalue(), err.getvalue()

    def seed_unknown(self, *keys):
        ledger = ToolLedger(self.db)
        try:
            for key in keys:
                ledger.reserve(key, "tool", 3, 1000)
                ledger.mark_unknown(key)
        finally:
            ledger.close()

    def test_unknown_missing_db_creates_nothing(self):
        code, _, err = self.run_cli("unknown")
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(err)["error"],
                         "coordination_db_missing")
        self.assertFalse(os.path.exists(self.db))
        # Limit validation precedes the missing-file check.
        code, _, err = self.run_cli("unknown", "--limit", "0")
        self.assertEqual(json.loads(err)["error"], "invalid_limit")
        self.assertFalse(os.path.exists(self.db))

    def test_unknown_without_ledger_table_is_empty_and_read_only(self):
        self.run_cli("subscribe", "--subscription", "sub")
        code, out, _ = self.run_cli("unknown")
        payload = json.loads(out)
        self.assertEqual(code, 0)
        self.assertEqual((payload["count"], payload["truncated"],
                          payload["unknown"]), (0, False, []))
        # Read-only: listing created no ledger table.
        conn = sqlite3.connect(self.db)
        try:
            tables = {r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
        finally:
            conn.close()
        self.assertNotIn("tool_ledger", tables)

    def test_unknown_listing_limit_and_truncated(self):
        self.seed_unknown("k-c", "k-a", "k-b")
        code, out, _ = self.run_cli("unknown", "--limit", "2")
        payload = json.loads(out)
        self.assertEqual(code, 0)
        self.assertEqual((payload["count"], payload["truncated"]), (2, True))
        self.assertEqual([e["key"] for e in payload["unknown"]],
                         ["k-a", "k-b"])
        entry = payload["unknown"][0]
        self.assertEqual(entry, {"key": "k-a", "tool": "tool", "cost": 3,
                                 "state": "unknown", "window_start": None})
        self.assertNotIn("digest", entry)
        code, out, _ = self.run_cli("unknown", "--limit", "3")
        payload = json.loads(out)
        self.assertEqual((payload["count"], payload["truncated"]),
                         (3, False))
        for bad in ("0", "-1", "1001"):
            code, _, err = self.run_cli("unknown", "--limit", bad)
            self.assertEqual((code, json.loads(err)["error"]),
                             (2, "invalid_limit"))

    def test_reconcile_roundtrip_repeat_and_conflict(self):
        self.seed_unknown("k-1", "k-2")
        code, out, _ = self.run_cli("reconcile", "--key", "k-1",
                                    "--outcome", "settled")
        payload = json.loads(out)
        self.assertEqual(code, 0)
        self.assertEqual(payload, {"command": "reconcile", "key": "k-1",
                                   "tool": "tool", "cost": 3,
                                   "state": "settled",
                                   "window_start": None})
        # Same outcome again: idempotent, same output.
        code, out, _ = self.run_cli("reconcile", "--key", "k-1",
                                    "--outcome", "settled")
        self.assertEqual((code, json.loads(out)), (0, payload))
        # Opposite outcome: refused, key not echoed, state unchanged.
        code, _, err = self.run_cli("reconcile", "--key", "k-1",
                                    "--outcome", "released")
        self.assertEqual((code, json.loads(err)["error"]),
                         (2, "invalid_transition"))
        self.assertNotIn("k-1", err)
        code, out, _ = self.run_cli("unknown")
        self.assertEqual([e["key"] for e in json.loads(out)["unknown"]],
                         ["k-2"])
        # Released frees the charge (3 of k-2 remain unknown/charged).
        code, out, _ = self.run_cli("reconcile", "--key", "k-2",
                                    "--outcome", "released")
        self.assertEqual(json.loads(out)["state"], "released")
        ledger = ToolLedger(self.db)
        try:
            self.assertEqual(ledger.usage("tool"), 3)
        finally:
            ledger.close()

    def test_reconcile_errors_create_and_change_nothing(self):
        # Missing DB: refused, nothing created; bad outcome wins first.
        code, _, err = self.run_cli("reconcile", "--key", "k",
                                    "--outcome", "settled")
        self.assertEqual((code, json.loads(err)["error"]),
                         (2, "coordination_db_missing"))
        self.assertFalse(os.path.exists(self.db))
        code, _, err = self.run_cli("reconcile", "--key", "k",
                                    "--outcome", "bogus")
        self.assertEqual(json.loads(err)["error"], "invalid_outcome")
        self.assertFalse(os.path.exists(self.db))

        ledger = ToolLedger(self.db)
        try:
            ledger.reserve("k-reserved", "tool", 1, 1000)
        finally:
            ledger.close()
        cases = [
            (("reconcile", "--key", "nope", "--outcome", "settled"),
             "unknown_key"),
            (("reconcile", "--key", "bad key!", "--outcome", "settled"),
             "invalid_id"),
            (("reconcile", "--key", "k-reserved", "--outcome", "released"),
             "invalid_transition"),
        ]
        for argv, error in cases:
            code, _, err = self.run_cli(*argv)
            self.assertEqual((code, json.loads(err)["error"]), (2, error))
        ledger = ToolLedger(self.db)
        try:
            self.assertEqual(ledger.list_unknown(), [])
            self.assertEqual(ledger.usage("tool"), 1)  # still reserved
        finally:
            ledger.close()


if __name__ == "__main__":
    unittest.main()
