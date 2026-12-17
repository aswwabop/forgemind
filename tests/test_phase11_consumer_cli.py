"""Phase 11.7-11.9: outbox consumer, bootstrap wiring, CLI."""

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

from forgemind.bootstrap import (
    build_controller,
    build_coordination,
    build_scheduler,
)
from forgemind.cli import main
from forgemind.coordination import (
    CoordinationError,
    LeaseStore,
    Outbox,
    OutboxConsumer,
    StaleFencingError,
)


class ConsumerCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "coord.db")
        self.outbox = Outbox(self.path, max_attempts=2)
        self.outbox.subscribe("sub")

    def tearDown(self):
        self.outbox.close()
        self.tmp.cleanup()

    def seed(self, n=3, topic="tool.outcome"):
        for i in range(n):
            self.outbox.append(f"ev-{i}", topic, {"i": i})


class TestConsumer(ConsumerCase):
    def test_ack_after_handler_in_order(self):
        self.seed()
        seen = []
        consumer = OutboxConsumer(
            self.outbox, "sub",
            {"tool.outcome": lambda e: seen.append(e.event_id)})
        stats = consumer.run_once()
        self.assertEqual(seen, ["ev-0", "ev-1", "ev-2"])
        self.assertEqual((stats.polled, stats.acked, stats.nacked), (3, 3, 0))
        self.assertEqual(stats.cursor, 3)
        self.assertEqual(self.outbox.lag("sub"), 0)

    def test_handler_failure_nacks_and_redelivers(self):
        self.seed(1)
        calls = []

        def flaky(event):
            calls.append(event.event_id)
            if len(calls) == 1:
                raise RuntimeError("boom")

        consumer = OutboxConsumer(self.outbox, "sub", {"tool.outcome": flaky})
        stats = consumer.run_once()
        self.assertEqual((stats.acked, stats.nacked, stats.dead_lettered),
                         (0, 1, 0))
        stats = consumer.run_once()  # at-least-once redelivery
        self.assertEqual((stats.acked, stats.nacked), (1, 0))
        self.assertEqual(calls, ["ev-0", "ev-0"])

    def test_dead_letter_after_max_attempts(self):
        self.seed(2)

        def always_fail(event):
            raise RuntimeError("no")

        consumer = OutboxConsumer(self.outbox, "sub",
                                  {"tool.outcome": always_fail})
        consumer.run_once()
        stats = consumer.run_once()
        self.assertEqual(stats.dead_lettered, 2)
        self.assertEqual(self.outbox.lag("sub"), 0)  # cursor passed them

    def test_unknown_topic_nacks_default_handler_catches(self):
        self.seed(1, topic="other.topic")
        consumer = OutboxConsumer(self.outbox, "sub", {})
        stats = consumer.run_once()
        self.assertEqual((stats.acked, stats.nacked), (0, 1))
        seen = []
        consumer = OutboxConsumer(self.outbox, "sub", {},
                                  default_handler=seen.append)
        stats = consumer.run_once()
        self.assertEqual(stats.acked, 1)
        self.assertEqual(seen[0].topic, "other.topic")

    def test_run_until_idle_drains_batches_and_stops_on_nack(self):
        self.seed(5)
        consumer = OutboxConsumer(self.outbox, "sub",
                                  {"tool.outcome": lambda e: None}, batch=2)
        stats = consumer.run_until_idle()
        self.assertEqual((stats.polled, stats.acked, stats.batches), (5, 5, 4))

        self.seed(0)
        self.outbox.append("ev-bad", "tool.outcome", {})
        failing = OutboxConsumer(
            self.outbox, "sub",
            {"tool.outcome": lambda e: (_ for _ in ()).throw(RuntimeError())})
        stats = failing.run_until_idle(max_batches=10)
        self.assertEqual((stats.batches, stats.nacked), (1, 1))

    def test_validation(self):
        with self.assertRaises(CoordinationError):
            OutboxConsumer(self.outbox, "sub", {"t": "not-callable"})
        with self.assertRaises(CoordinationError):
            OutboxConsumer(self.outbox, "bad name!", {})
        with self.assertRaises(CoordinationError):
            OutboxConsumer(self.outbox, "sub", {}, batch=0)

    def test_lease_single_consumer_and_release(self):
        self.seed(1)
        leases = LeaseStore(self.path)
        try:
            consumer = OutboxConsumer(
                self.outbox, "sub", {"tool.outcome": lambda e: None},
                lease_store=leases, lease_owner="consumer-a")
            held = leases.acquire(consumer.lease_resource, "other", 60)
            self.assertIsNotNone(held)
            with self.assertRaises(CoordinationError) as ctx:
                consumer.run_once()
            self.assertEqual(ctx.exception.code, "lease_held")
            leases.release(held)
            stats = consumer.run_once()
            self.assertEqual(stats.acked, 1)
            # Batch lease released afterwards.
            self.assertIsNone(leases.current(consumer.lease_resource))
        finally:
            leases.close()

    def test_lease_lost_mid_batch_stops_before_ack(self):
        self.seed(1)
        leases = LeaseStore(self.path)
        now = [1000.0]
        try:
            consumer = OutboxConsumer(
                self.outbox, "sub", {"tool.outcome": lambda e: None},
                lease_store=leases, lease_owner="consumer-a",
                lease_ttl=10, clock=lambda: now[0])

            def handler(event):
                now[0] += 20  # lease expires during handling
                takeover = leases.acquire(consumer.lease_resource,
                                          "consumer-b", 60, now=now[0])
                self.assertIsNotNone(takeover)

            consumer.handlers["tool.outcome"] = handler
            with self.assertRaises(StaleFencingError):
                consumer.run_once()
            self.assertEqual(self.outbox.lag("sub"), 1)  # not acked
        finally:
            leases.close()


class TestBootstrap(unittest.TestCase):
    def test_default_controller_unchanged(self):
        controller = build_controller()
        try:
            self.assertIsNone(controller.coordination)
            self.assertIsNone(controller.scheduler)
        finally:
            controller.repo.close()

    def test_coordination_db_wires_bundle_and_scheduler(self):
        with tempfile.TemporaryDirectory() as tmp:
            controller = build_controller(
                os.path.join(tmp, "a.db"),
                coordination_db=os.path.join(tmp, "c.db"),
                lease_owner="owner-1", lease_ttl=45)
            try:
                bundle = controller.coordination
                self.assertIsNotNone(bundle)
                self.assertIs(controller.scheduler.lease_store,
                              bundle.lease_store)
                self.assertEqual(controller.scheduler.lease_owner, "owner-1")
                self.assertEqual(controller.scheduler.lease_ttl, 45.0)
                # Stores share the file: outbox event visible via bundle.
                bundle.outbox.subscribe("s")
                bundle.outbox.append("e1", "t", {"x": 1})
                self.assertEqual(bundle.outbox.lag("s"), 1)
            finally:
                controller.coordination.close()
                controller.repo.close()

    def test_build_scheduler_without_bundle_has_no_lease(self):
        controller = build_controller()
        try:
            scheduler = build_scheduler(controller)
            self.assertIsNone(scheduler.lease_store)
        finally:
            controller.repo.close()

    def test_build_coordination_context_manager(self):
        with tempfile.TemporaryDirectory() as tmp:
            with build_coordination(os.path.join(tmp, "c.db")) as bundle:
                lease = bundle.lease_store.acquire("r", "o", 60)
                self.assertIsNotNone(lease)
                bundle.ledger.reserve("k", "tool", 1, 10)


class TestCoordinationCli(unittest.TestCase):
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

    def test_status_missing_db_is_error_and_creates_nothing(self):
        code, _, err = self.run_cli("status")
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(err)["error"], "coordination_db_missing")
        self.assertFalse(os.path.exists(self.db))

    def test_subscribe_append_status_lag_roundtrip(self):
        code, out, _ = self.run_cli("subscribe", "--subscription", "sub")
        self.assertEqual((code, json.loads(out)["cursor"]), (0, 0))
        code, out, _ = self.run_cli(
            "append", "--event-id", "e1", "--topic", "tool.outcome",
            "--payload-json", '{"ok": true}')
        self.assertEqual((code, json.loads(out)["seq"]), (0, 1))
        # Idempotent replay returns the same seq.
        code, out, _ = self.run_cli(
            "append", "--event-id", "e1", "--topic", "tool.outcome",
            "--payload-json", '{"ok": true}')
        self.assertEqual(json.loads(out)["seq"], 1)
        code, out, _ = self.run_cli("status")
        status = json.loads(out)
        self.assertEqual(status["events"], 1)
        self.assertEqual(status["subscriptions"],
                         [{"name": "sub", "cursor": 0}])
        code, out, _ = self.run_cli("lag", "--subscription", "sub")
        self.assertEqual(json.loads(out)["lag"], 1)

    def test_append_conflict_and_bad_json(self):
        self.run_cli("append", "--event-id", "e1", "--topic", "t",
                     "--payload-json", "1")
        code, _, err = self.run_cli("append", "--event-id", "e1",
                                    "--topic", "t", "--payload-json", "2")
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(err)["error"], "event_id_conflict")
        code, _, err = self.run_cli("append", "--event-id", "e2",
                                    "--topic", "t", "--payload-json", "{")
        self.assertEqual(json.loads(err)["error"], "invalid_payload_json")

    def test_lag_unknown_subscription_and_lease_holder(self):
        self.run_cli("subscribe", "--subscription", "sub")
        code, _, err = self.run_cli("lag", "--subscription", "nope")
        self.assertEqual((code, json.loads(err)["error"]),
                         (2, "unknown_subscription"))
        leases = LeaseStore(self.db)
        try:
            leases.acquire("graph/x", "owner-1", 600)
        finally:
            leases.close()
        code, out, _ = self.run_cli("lease", "--resource", "graph/x")
        holder = json.loads(out)["holder"]
        self.assertEqual(holder["owner"], "owner-1")
        self.assertGreaterEqual(holder["fencing_token"], 1)
        code, out, _ = self.run_cli("lease", "--resource", "graph/y")
        self.assertIsNone(json.loads(out)["holder"])


if __name__ == "__main__":
    unittest.main()
