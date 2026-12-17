"""Phase 11.11: dead-letter listing/requeue and outbox retention prune."""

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
    CoordinationError, Outbox, OutboxConsumer, ToolLedger)


class OutboxCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "coord.db")
        self.outbox = Outbox(self.path, max_attempts=2)

    def tearDown(self):
        self.outbox.close()
        self.tmp.cleanup()

    def dead_letter(self, sub="s", seq=1):
        self.outbox.poll(sub)
        self.assertFalse(self.outbox.nack(sub, seq))
        self.assertTrue(self.outbox.nack(sub, seq))

    def code_of(self, fn, *args, **kwargs):
        with self.assertRaises(CoordinationError) as ctx:
            fn(*args, **kwargs)
        return ctx.exception.code


class TestDeadLetterListing(OutboxCase):
    def test_listed_after_cursor_passes_ordered_and_read_only(self):
        self.outbox.subscribe("s")
        self.outbox.subscribe("a")
        for i in (1, 2, 3):
            self.outbox.append(f"e{i}", "top", {"i": i})
        self.dead_letter("s", 1)
        self.outbox.ack("s", 2)
        self.outbox.ack("s", 3)  # cursor passes the dead letter
        self.dead_letter("a", 1)
        rows = self.outbox.list_dead_letters()
        self.assertEqual([(r.subscription, r.seq) for r in rows],
                         [("a", 1), ("s", 1)])
        self.assertEqual(
            (rows[1].event_id, rows[1].topic, rows[1].payload,
             rows[1].attempts),
            ("e1", "top", {"i": 1}, 2))
        self.assertEqual(
            [r.subscription
             for r in self.outbox.list_dead_letters("s")], ["s"])
        self.assertEqual(len(self.outbox.list_dead_letters(limit=1)), 1)
        # Read-only: still dead, still not polled, listing repeats.
        self.assertEqual(self.outbox.list_dead_letters(), rows)
        self.assertEqual(self.outbox.poll("s"), [])
        self.assertEqual(self.outbox.lag("s"), 0)

    def test_empty_unknown_subscription_and_limit_validation(self):
        self.outbox.subscribe("s")
        self.assertEqual(self.outbox.list_dead_letters(), [])
        self.assertEqual(self.outbox.list_dead_letters("s"), [])
        self.assertEqual(
            self.code_of(self.outbox.list_dead_letters, "nope"),
            "unknown_subscription")
        self.assertEqual(
            self.code_of(self.outbox.list_dead_letters, "bad sub!"),
            "invalid_id")
        for bad in (0, -1, 1001, True, 1.5, "10", None):
            self.assertEqual(
                self.code_of(self.outbox.list_dead_letters, limit=bad),
                "invalid_limit")

    def test_ack_dismisses_dead_letter(self):
        self.outbox.subscribe("s")
        self.outbox.append("e1", "top", None)
        self.dead_letter("s", 1)
        self.outbox.ack("s", 1)  # explicit dismissal
        self.assertEqual(self.outbox.list_dead_letters(), [])
        self.assertEqual(self.outbox.prune(dry_run=True), 1)


class TestRequeue(OutboxCase):
    def setUp(self):
        super().setUp()
        self.outbox.subscribe("s")
        self.outbox.append("e1", "top", {"i": 1})
        self.outbox.append("e2", "top", {"i": 2})
        self.dead_letter("s", 1)
        self.outbox.ack("s", 2)  # cursor = 2, past the dead letter

    def test_requeue_redelivers_past_cursor_preserving_event(self):
        event = self.outbox.requeue("s", 1)
        self.assertEqual(
            (event.seq, event.event_id, event.topic, event.payload,
             event.attempts),
            (1, "e1", "top", {"i": 1}, 0))
        self.assertEqual(self.outbox.list_dead_letters(), [])
        self.assertEqual(self.outbox.lag("s"), 1)
        polled = self.outbox.poll("s")
        self.assertEqual([(e.seq, e.attempts) for e in polled], [(1, 0)])
        # Ack resolves it; cursor does not move backwards.
        self.assertEqual(self.outbox.ack("s", 1), 2)
        self.assertEqual(self.outbox.poll("s"), [])
        self.assertEqual(self.outbox.lag("s"), 0)

    def test_requeue_can_dead_letter_again(self):
        self.outbox.requeue("s", 1)
        self.outbox.poll("s")
        self.assertFalse(self.outbox.nack("s", 1))
        # Still deliverable after one failure (attempts were reset).
        self.assertEqual([e.attempts for e in self.outbox.poll("s")], [1])
        self.assertTrue(self.outbox.nack("s", 1))
        self.assertEqual(
            [(r.seq, r.attempts)
             for r in self.outbox.list_dead_letters()],
            [(1, 2)])
        self.assertEqual(self.outbox.poll("s"), [])

    def test_requeue_before_cursor_passes(self):
        # Dead letter behind an unacked gap: cursor has not passed it.
        self.outbox.subscribe("g")
        self.outbox.poll("g")
        self.assertFalse(self.outbox.nack("g", 2))
        self.assertTrue(self.outbox.nack("g", 2))
        self.outbox.requeue("g", 2)
        self.assertEqual([e.seq for e in self.outbox.poll("g")], [1, 2])
        self.outbox.ack("g", 1)
        self.assertEqual(self.outbox.ack("g", 2), 2)

    def test_non_dead_and_bad_inputs_refused_unchanged(self):
        cases = [
            (("s", 2), "not_dead_letter"),       # acked, row cleaned up
            (("s", 99), "unknown_event"),
            (("nope", 1), "unknown_subscription"),
            (("bad sub!", 1), "invalid_id"),
            (("s", 0), "invalid_seq"),
            (("s", -1), "invalid_seq"),
            (("s", True), "invalid_seq"),
            (("s", "1"), "invalid_seq"),
        ]
        for (sub, seq), code in cases:
            self.assertEqual(self.code_of(self.outbox.requeue, sub, seq),
                             code, (sub, seq))
        # A live (polled, unacked) delivery is not dead either.
        self.outbox.append("e3", "top", None)
        self.outbox.poll("s")
        self.assertEqual(self.code_of(self.outbox.requeue, "s", 3),
                         "not_dead_letter")
        # Refusals changed nothing; the dead letter is intact, and a
        # second requeue after a successful one is refused.
        self.assertEqual(len(self.outbox.list_dead_letters()), 1)
        self.outbox.requeue("s", 1)
        self.assertEqual(self.code_of(self.outbox.requeue, "s", 1),
                         "not_dead_letter")

    def test_concurrent_requeue_exactly_one_wins(self):
        outcomes, errors = [], []

        def attempt():
            outbox = Outbox(self.path, max_attempts=2)
            try:
                outcomes.append(outbox.requeue("s", 1).seq)
            except CoordinationError as exc:
                errors.append(exc.code)
            finally:
                outbox.close()

        threads = [threading.Thread(target=attempt) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(outcomes, [1])
        self.assertEqual(errors, ["not_dead_letter"])

    def test_ack_elsewhere_does_not_delete_requeued_row(self):
        # Regression: cursor cleanup must not eat a pending requeue
        # sitting below the cursor when a later event is acked.
        self.outbox.requeue("s", 1)
        self.outbox.append("e3", "top", None)
        self.assertEqual([e.seq for e in self.outbox.poll("s")], [1, 3])
        self.assertEqual(self.outbox.ack("s", 3), 3)
        self.assertEqual([e.seq for e in self.outbox.poll("s")], [1])
        self.assertEqual(self.outbox.lag("s"), 1)
        self.outbox.ack("s", 1)
        self.assertEqual(self.outbox.poll("s"), [])

    def test_consumer_redelivers_requeued_event(self):
        seen = []
        consumer = OutboxConsumer(
            self.outbox, "s", {"top": lambda e: seen.append(e.event_id)})
        self.assertEqual(consumer.run_once().polled, 0)
        self.outbox.requeue("s", 1)
        stats = consumer.run_once()
        self.assertEqual((stats.polled, stats.acked), (1, 1))
        self.assertEqual(seen, ["e1"])  # duplicate effect is caller's risk
        self.assertEqual(self.outbox.lag("s"), 0)


class TestPrune(OutboxCase):
    def test_no_subscriptions_deletes_nothing(self):
        self.outbox.append("e1", "top", None)
        self.assertEqual(self.outbox.prune(dry_run=True), 0)
        self.assertEqual(self.outbox.prune(), 0)
        self.outbox.subscribe("s")  # cursor 0 has not passed it
        self.assertEqual(self.outbox.prune(), 0)
        self.assertEqual(len(self.outbox.poll("s")), 1)

    def test_only_events_every_cursor_passed(self):
        self.outbox.subscribe("s")
        self.outbox.subscribe("t")
        for i in (1, 2, 3):
            self.outbox.append(f"e{i}", "top", i)
        self.outbox.poll("s")
        for i in (1, 2, 3):
            self.outbox.ack("s", i)
        self.outbox.poll("t")
        self.outbox.ack("t", 1)  # t cursor = 1 blocks e2/e3
        self.assertEqual(self.outbox.prune(dry_run=True), 1)
        self.assertEqual(self.outbox.prune(dry_run=True), 1)  # no delete
        self.assertEqual(self.outbox.prune(), 1)
        self.assertEqual(self.outbox.prune(), 0)
        self.assertEqual([e.seq for e in self.outbox.poll("t")], [2, 3])

    def test_dead_and_requeued_block_prune_until_resolved(self):
        self.outbox.subscribe("s")
        self.outbox.append("e1", "top", None)
        self.outbox.append("e2", "top", None)
        self.dead_letter("s", 1)
        self.outbox.ack("s", 2)
        self.assertEqual(self.outbox.prune(dry_run=True), 1)  # only e2
        self.outbox.requeue("s", 1)  # pending redelivery also blocks
        self.assertEqual(self.outbox.prune(dry_run=True), 1)
        self.outbox.poll("s")
        self.outbox.ack("s", 1)
        self.assertEqual(self.outbox.prune(), 2)

    def test_from_now_subscription_does_not_block(self):
        self.outbox.append("e1", "top", None)
        self.outbox.subscribe("s")
        self.outbox.poll("s")
        self.outbox.ack("s", 1)
        self.outbox.subscribe("late", from_beginning=False)  # skipped e1
        self.assertEqual(self.outbox.prune(), 1)

    def test_limit_batches_oldest_first(self):
        self.outbox.subscribe("s")
        for i in (1, 2, 3):
            self.outbox.append(f"e{i}", "top", None)
        self.outbox.poll("s")
        for i in (1, 2, 3):
            self.outbox.ack("s", i)
        self.assertEqual(self.outbox.prune(dry_run=True, limit=2), 2)
        self.assertEqual(self.outbox.prune(limit=2), 2)
        self.assertEqual(self.outbox.prune(limit=2), 1)
        for bad in (0, -1, 100001, True, "10"):
            self.assertEqual(
                self.code_of(self.outbox.prune, limit=bad), "invalid_limit")
        self.assertEqual(
            self.code_of(self.outbox.prune, dry_run="yes"),
            "invalid_dry_run")

    def test_pruned_id_tombstone_never_resurrects(self):
        self.outbox.subscribe("s")
        seq = self.outbox.append("e1", "top", {"i": 1})
        self.outbox.poll("s")
        self.outbox.ack("s", seq)
        self.assertEqual(self.outbox.prune(), 1)
        # Identical replay: refused, not a new seq / redelivery.
        self.assertEqual(
            self.code_of(self.outbox.append, "e1", "top", {"i": 1}),
            "event_retired")
        # Different payload or topic under the pruned id: conflict.
        self.assertEqual(
            self.code_of(self.outbox.append, "e1", "top", {"i": 2}),
            "event_id_conflict")
        self.assertEqual(
            self.code_of(self.outbox.append, "e1", "other", {"i": 1}),
            "event_id_conflict")
        self.assertEqual(self.outbox.poll("s"), [])
        # A fresh id appends normally with a higher seq.
        self.assertGreater(self.outbox.append("e2", "top", {"i": 1}), seq)

    def test_new_subscription_after_prune_crosses_gap(self):
        self.outbox.subscribe("s")
        for i in (1, 2):
            self.outbox.append(f"e{i}", "top", None)
        self.outbox.poll("s")
        self.outbox.ack("s", 1)
        self.outbox.ack("s", 2)
        self.assertEqual(self.outbox.prune(), 2)
        self.outbox.append("e3", "top", None)
        self.outbox.subscribe("late")  # from beginning, sees only e3
        self.assertEqual([e.seq for e in self.outbox.poll("late")], [3])
        self.assertEqual(self.outbox.ack("late", 3), 3)  # gap crossed
        self.assertEqual(self.outbox.lag("late"), 0)
        self.assertEqual(self.code_of(self.outbox.ack, "late", 1),
                         "unknown_event")


class TestLegacyDatabase(unittest.TestCase):
    def test_pre_11_11_schema_migrates(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "coord.db")
            conn = sqlite3.connect(path)
            conn.executescript(
                "CREATE TABLE outbox(seq INTEGER PRIMARY KEY AUTOINCREMENT,"
                " event_id TEXT UNIQUE NOT NULL, topic TEXT NOT NULL,"
                " payload BLOB NOT NULL, digest TEXT NOT NULL);"
                "CREATE TABLE subscriptions(name TEXT PRIMARY KEY,"
                " cursor INTEGER NOT NULL DEFAULT 0);"
                "CREATE TABLE deliveries(sub TEXT NOT NULL,"
                " seq INTEGER NOT NULL,"
                " attempts INTEGER NOT NULL DEFAULT 0,"
                " dead INTEGER NOT NULL DEFAULT 0,"
                " acked INTEGER NOT NULL DEFAULT 0,"
                " PRIMARY KEY(sub,seq));"
                "INSERT INTO subscriptions VALUES('s',1);"
                "INSERT INTO deliveries VALUES('s',1,2,1,0);")
            import hashlib
            raw = b"null"
            conn.execute("INSERT INTO outbox VALUES(1,'e1','top',?,?)",
                         (raw, hashlib.sha256(raw).hexdigest()))
            conn.commit()
            conn.close()
            outbox = Outbox(path, max_attempts=2)
            try:
                # A dead row that survived in a legacy DB is listable
                # and requeueable after migration.
                self.assertEqual(
                    [r.event_id for r in outbox.list_dead_letters()],
                    ["e1"])
                outbox.requeue("s", 1)
                self.assertEqual([e.seq for e in outbox.poll("s")], [1])
            finally:
                outbox.close()


class TestOutboxAdminCli(unittest.TestCase):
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

    def seed_dead(self):
        outbox = Outbox(self.db, max_attempts=1)
        try:
            outbox.subscribe("s")
            outbox.append("e1", "top", {"secret": "payload"})
            outbox.append("e2", "top", None)
            outbox.poll("s")
            outbox.nack("s", 1)  # dead at max_attempts=1
            outbox.ack("s", 2)
        finally:
            outbox.close()

    def test_dead_requeue_prune_roundtrip(self):
        self.seed_dead()
        code, out, _ = self.run_cli("dead")
        payload = json.loads(out)
        self.assertEqual(code, 0)
        self.assertEqual((payload["count"], payload["truncated"]),
                         (1, False))
        self.assertEqual(payload["dead"], [{
            "subscription": "s", "seq": 1, "event_id": "e1",
            "topic": "top", "attempts": 1}])
        self.assertNotIn("secret", out)  # payload never shown
        code, out, _ = self.run_cli("status")
        self.assertEqual(json.loads(out)["dead_letters"], 1)
        # Dry-run prune is read-only and dead e1 blocks, e2 eligible.
        code, out, _ = self.run_cli("prune", "--dry-run")
        self.assertEqual(json.loads(out),
                         {"command": "prune", "dry_run": True,
                          "count": 1, "limit": 1000})
        code, out, _ = self.run_cli("requeue", "--subscription", "s",
                                    "--seq", "1")
        self.assertEqual(json.loads(out), {
            "command": "requeue", "subscription": "s", "seq": 1,
            "event_id": "e1", "topic": "top", "attempts": 0})
        code, out, _ = self.run_cli("lag", "--subscription", "s")
        self.assertEqual(json.loads(out)["lag"], 1)  # requeued counts
        code, out, _ = self.run_cli("dead")
        self.assertEqual(json.loads(out)["count"], 0)
        # Second requeue and non-dead seq are refused, state unchanged.
        for seq in ("1", "2"):
            code, _, err = self.run_cli(
                "requeue", "--subscription", "s", "--seq", seq)
            self.assertEqual((code, json.loads(err)["error"]),
                             (2, "not_dead_letter"))
        # Real prune deletes only e2; requeued e1 remains deliverable.
        code, out, _ = self.run_cli("prune")
        self.assertEqual(json.loads(out)["count"], 1)
        outbox = Outbox(self.db, max_attempts=1)
        try:
            self.assertEqual([e.seq for e in outbox.poll("s")], [1])
            self.assertEqual(
                self._code(outbox.append, "e2", "top", None),
                "event_retired")
        finally:
            outbox.close()

    def _code(self, fn, *args):
        with self.assertRaises(CoordinationError) as ctx:
            fn(*args)
        return ctx.exception.code

    def test_missing_db_and_limit_hygiene(self):
        for argv in (("dead",), ("prune", "--dry-run"), ("prune",),
                     ("requeue", "--subscription", "s", "--seq", "1")):
            code, _, err = self.run_cli(*argv)
            self.assertEqual((code, json.loads(err)["error"]),
                             (2, "coordination_db_missing"), argv)
            self.assertFalse(os.path.exists(self.db))
        # Limit validation precedes the missing-file check.
        for argv in (("dead", "--limit", "0"),
                     ("dead", "--limit", "1001"),
                     ("prune", "--limit", "0"),
                     ("prune", "--dry-run", "--limit", "100001")):
            code, _, err = self.run_cli(*argv)
            self.assertEqual(json.loads(err)["error"], "invalid_limit")
            self.assertFalse(os.path.exists(self.db))

    def test_dead_without_outbox_tables_empty_and_read_only(self):
        ledger = ToolLedger(self.db)  # ledger-only DB, no outbox tables
        ledger.close()
        code, out, _ = self.run_cli("dead")
        self.assertEqual((code, json.loads(out)["count"]), (0, 0))
        code, out, _ = self.run_cli("prune", "--dry-run")
        self.assertEqual((code, json.loads(out)["count"]), (0, 0))
        code, _, err = self.run_cli("dead", "--subscription", "s")
        self.assertEqual(json.loads(err)["error"], "unknown_subscription")
        # Read-only commands created no outbox tables.
        conn = sqlite3.connect(self.db)
        try:
            tables = {r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
        finally:
            conn.close()
        self.assertNotIn("outbox", tables)
        self.assertNotIn("deliveries", tables)

    def test_dead_filter_unknown_and_truncated(self):
        outbox = Outbox(self.db, max_attempts=1)
        try:
            outbox.subscribe("s")
            for i in (1, 2):
                outbox.append(f"e{i}", "top", None)
            outbox.poll("s")
            outbox.nack("s", 1)
            outbox.nack("s", 2)
        finally:
            outbox.close()
        code, _, err = self.run_cli("dead", "--subscription", "nope")
        self.assertEqual((code, json.loads(err)["error"]),
                         (2, "unknown_subscription"))
        code, out, _ = self.run_cli("dead", "--subscription", "s",
                                    "--limit", "1")
        payload = json.loads(out)
        self.assertEqual((payload["count"], payload["truncated"]),
                         (1, True))
        self.assertEqual(payload["dead"][0]["seq"], 1)

    def test_requeue_bad_seq_on_existing_db(self):
        self.seed_dead()
        for seq, error in (("0", "invalid_seq"), ("-1", "invalid_seq"),
                           ("99", "unknown_event")):
            code, _, err = self.run_cli(
                "requeue", "--subscription", "s", "--seq", seq)
            self.assertEqual((code, json.loads(err)["error"]),
                             (2, error))
        code, out, _ = self.run_cli("dead")
        self.assertEqual(json.loads(out)["count"], 1)  # unchanged


if __name__ == "__main__":
    unittest.main()
