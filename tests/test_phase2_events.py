import unittest
from unittest.mock import patch

from forgemind.bootstrap import build_controller
from forgemind.core.errors import ConcurrencyError
from forgemind.core.models import TaskEvent, TaskStatus
from forgemind.events import EventBus


class EventTests(unittest.TestCase):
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
