import unittest
from copy import deepcopy
from threading import Event, Thread
from unittest.mock import patch

from forgemind.bootstrap import build_controller
from forgemind.core.errors import ConcurrencyError
from forgemind.core.models import TaskEvent, TaskStatus
from forgemind.events import EventBus
from forgemind.readmodel import ReadService


class EventTests(unittest.TestCase):
    def test_event_payload_is_frozen_before_first_listener(self):
        bus = EventBus()
        muse = build_controller(event_bus=bus)
        self.addCleanup(muse.repo.close)
        task = muse.submit("code")
        payload = {"reason": "review rejected", "details": {"values": [1]}}
        expected = deepcopy(payload)
        seen = []

        def first(event):
            seen.append(event)
            payload["details"]["values"].append(2)
            payload["reason"] = "token budget exhausted"

        bus.subscribe("task.failed", first)
        bus.subscribe("*", seen.append)
        muse.engine.transition(task.id, TaskStatus.FAILED, payload=payload)
        journal, = muse.repo.events(task.id)
        projected, = (
            event
            for event in ReadService(muse.repo).get_events(task.id).events
            if event.type == journal["type"]
        )
        self.assertEqual(len(seen), 2)
        self.assertEqual([event.payload for event in seen], [expected, expected])
        self.assertEqual(journal["payload"], expected)
        self.assertEqual([event.id for event in seen], [projected.id] * 2)
        self.assertEqual(payload["details"]["values"], [1, 2])
        self.assertIsNot(seen[0].payload["details"], seen[1].payload["details"])

    def test_engine_copies_payload_before_mutation_callback(self):
        muse = build_controller()
        self.addCleanup(muse.repo.close)
        task = muse.submit("code")
        payload = {"details": {"values": [1]}}

        def mutate(task):
            payload["details"]["values"].append(2)

        muse.engine.transition(task.id, TaskStatus.FAILED, payload=payload, mutate=mutate)
        self.assertEqual(muse.repo.events(task.id)[0]["payload"],
                         {"details": {"values": [1]}})
        self.assertEqual(payload["details"]["values"], [1, 2])

    def test_standalone_publish_freezes_before_persistence_hook(self):
        stored, seen = [], []
        event = TaskEvent("id", "topic", actor="original", payload={"a": [1]})
        expected = deepcopy(event)

        def persist(record):
            stored.append(deepcopy(record))
            event.payload["a"].append(2)
            event.id = "changed-id"
            event.task_id = "changed-task"
            event.type = "changed-topic"
            event.actor = "changed-actor"
            event.created_at = 0
            record.payload["a"].append(3)

        bus = EventBus(persist)
        bus.subscribe("topic", seen.append)
        bus.subscribe("*", seen.append)
        bus.publish(event)
        self.assertEqual(stored, [expected])
        self.assertEqual(seen, [expected, expected])
        self.assertIsNot(stored[0], seen[0])
        self.assertEqual(event.payload, {"a": [1, 2]})

    def test_prepared_delivery_freezes_entire_event(self):
        bus = EventBus()
        event = TaskEvent("id", "topic", payload={"a": [1]})
        expected = deepcopy(event)
        seen = []

        def first(received):
            seen.append(deepcopy(received))
            received.payload["a"].append(3)

        bus.subscribe("topic", first)
        bus.subscribe("*", seen.append)
        deliver = bus.prepare_delivery(event)
        event.payload["a"].append(2)
        event.id = event.task_id = event.type = event.actor = "changed"
        event.created_at = 0
        deliver()
        self.assertEqual(seen, [expected, expected])

    def test_subscription_during_persistence_starts_with_next_publish(self):
        entered = Event()
        release = Event()
        seen = []

        def persist(event):
            entered.set()
            self.assertTrue(release.wait(2))

        bus = EventBus(persist)
        bus.subscribe("topic", lambda event: seen.append("early"))
        publisher = Thread(target=bus.publish, args=(TaskEvent("id", "topic"),))
        publisher.start()
        self.assertTrue(entered.wait(2))
        bus.subscribe("topic", lambda event: seen.append("late"))
        release.set()
        publisher.join(2)
        self.assertFalse(publisher.is_alive())
        self.assertEqual(seen, ["early"])
        bus.publish(TaskEvent("id", "topic"))
        self.assertEqual(seen, ["early", "early", "late"])

    def test_engine_freezes_subscriptions_before_commit(self):
        bus = EventBus()
        muse = build_controller(event_bus=bus)
        self.addCleanup(muse.repo.close)
        task = muse.submit("code")
        committed = Event()
        release = Event()
        late = []
        commit = muse.repo.commit

        def paused_commit(*args, **kwargs):
            commit(*args, **kwargs)
            committed.set()
            self.assertTrue(release.wait(2))

        with patch.object(muse.repo, "commit", side_effect=paused_commit):
            publisher = Thread(
                target=muse.engine.transition,
                args=(task.id, TaskStatus.ASSIGNED),
            )
            publisher.start()
            self.assertTrue(committed.wait(2))
            bus.subscribe("task.assigned", late.append)
            release.set()
            publisher.join(2)
        self.assertFalse(publisher.is_alive())
        self.assertEqual(late, [])

    def test_standalone_listener_cancellation_prevents_next_call(self):
        for count, stage in enumerate(("running", "reviewing", "summarizing")):
            with self.subTest(stage=stage):
                bus = EventBus()
                muse = build_controller(event_bus=bus)
                self.addCleanup(muse.repo.close)
                task = muse.submit("code")
                bus.subscribe(
                    f"task.{stage}",
                    lambda event, engine=muse.engine: engine.transition(
                        event.task_id, TaskStatus.CANCELLED
                    ),
                )
                with self.assertRaises(ConcurrencyError):
                    muse.run(task.id)
                self.assertIs(muse.repo.get(task.id).status, TaskStatus.CANCELLED)
                self.assertEqual(len(muse.gateway.calls), count)

    def test_standalone_deadline_expires_during_running_notification(self):
        bus = EventBus()
        muse = build_controller(event_bus=bus, time_budget=1)
        self.addCleanup(muse.repo.close)
        with patch("forgemind.muse.controller.monotonic", return_value=0) as clock:
            bus.subscribe(
                "task.running", lambda event: setattr(clock, "return_value", 1)
            )
            task = muse.run(muse.submit("code").id)
        self.assertIs(task.status, TaskStatus.FAILED)
        self.assertEqual(muse.gateway.calls, [])

    def test_listener_snapshot_and_recursive_publish(self):
        bus = EventBus()
        seen = []

        def first(event):
            seen.append("first")
            unsubscribe()
            unsubscribe()
            bus.subscribe("a", lambda e: seen.append("late"))
            bus.publish(TaskEvent("id", "b"))

        unsubscribe = bus.subscribe("a", first)
        bus.subscribe("*", lambda event: seen.append(event.type))
        bus.publish(TaskEvent("id", "a"))
        bus.publish(TaskEvent("id", "a"))
        self.assertEqual(seen, ["first", "b", "a", "a", "late"])

    def test_listener_and_persistence_isolation(self):
        stored = []
        seen = []
        event = TaskEvent("id", "topic", payload={"a": [1]})
        bus = EventBus(stored.append)

        def broken(e):
            e.payload["a"].append(2)
            raise ValueError("private data")

        bus.subscribe("*", broken)
        bus.subscribe("topic", seen.append)
        with self.assertLogs("forgemind.events") as logs:
            bus.publish(event)
        self.assertNotIn("private data", str(logs.output))
        self.assertEqual(stored, seen)
        self.assertEqual(seen[0].payload, {"a": [1]})
        self.assertIsNot(seen[0], event)

    def test_persistence_failure_suppresses_notification(self):
        seen = []

        def fail(event):
            raise OSError

        bus = EventBus(fail)
        bus.subscribe("*", seen.append)
        with self.assertRaises(OSError):
            bus.publish(TaskEvent("id", "a"))
        self.assertFalse(seen)

    def test_committed_events_exactly_once_and_rollback_silent(self):
        muse = build_controller()
        self.addCleanup(muse.repo.close)
        task = muse.submit("design")
        bus = EventBus(muse.repo.record_event)
        muse.engine.event_bus = bus
        seen = []
        bus.subscribe(
            "*", lambda e: seen.append((e.type, len(muse.repo.events(e.task_id))))
        )
        bus.publish(TaskEvent(task.id, "notice"))
        with (
            patch.object(muse.repo, "_insert_event", side_effect=OSError),
            self.assertRaises(OSError),
        ):
            muse.engine.transition(task.id, TaskStatus.ASSIGNED)
        self.assertEqual(seen, [("notice", 1)])
        done = muse.run(task.id)
        events = muse.repo.events(task.id)
        self.assertEqual(len(events), done.version + 1)
        self.assertEqual(seen, [(e["type"], i + 1) for i, e in enumerate(events)])
