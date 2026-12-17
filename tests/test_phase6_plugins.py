import gc
import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import FrozenInstanceError, asdict, replace
from itertools import count
from pathlib import Path
from threading import Barrier, Event, Thread, current_thread
from unittest.mock import Mock, patch
from weakref import ref

from forgemind import evaluation
from forgemind.bootstrap import build_controller
from forgemind.core.models import TaskEvent, TaskStatus
from forgemind.events import EventBus
from forgemind.gateway import MockGateway
from forgemind.plugins import (
    EVENT_TYPES,
    PLUGIN_API_MAJOR,
    Observer,
    PluginDescriptor,
    PluginHost,
    PluginStats,
    TerminalCounter,
)
from forgemind.readmodel import EventSnapshot, ReadService


DONE = PluginDescriptor("done", "1.2.3", PLUGIN_API_MAJOR, ("task.completed",))
MARKER = "omitted-field-marker"


def completed(event_id):
    return TaskEvent("task", "task.completed", id=event_id)


class RegistrationTests(unittest.TestCase):
    def test_validate_whole_batch_before_first_factory(self):
        bus = EventBus()
        factory = Mock(return_value=Observer(Mock()))
        for field, values in (
            ("plugin_id", ["", " ", "bad id", "a/b", ".abc", "a" * 129, 1, None]),
            ("version", ["", " ", "1.0\n", "v", "..", "1-.", "1+.", "1..2", -1, None]),
            ("api_major", [0, 2, "1", True, 1.0, None]),
            ("event_types", [(), None, "task.failed", ["task.failed"], (None,), ("",),
                             ("*",), ("task.*",), ("task.created",), ("tool.execute",),
                             ("task.failed", "task.failed"), ("task.failed", "task.unknown")]),
        ):
            for value in values:
                with self.subTest(field=field, value=value):
                    descriptor = replace(DONE, **{"plugin_id": "second", field: value})
                    with self.assertRaises(ValueError):
                        PluginHost(bus, [(DONE, factory), (descriptor, factory)])
        factory.assert_not_called()

    def test_duplicate_id_even_with_different_versions_and_topics(self):
        factory = Mock()
        other = replace(DONE, version="2.0.0", event_types=("task.failed",))
        with self.assertRaisesRegex(ValueError, "duplicate plugin ID"):
            PluginHost(EventBus(), ((d, factory) for d in (DONE, other)))
        factory.assert_not_called()

    def test_factory_cannot_change_later_registration_after_validation(self):
        bus = EventBus()
        seen = []
        spec = replace(DONE, plugin_id="second", version="2.1.0-rc.2+build.1")
        pair = [spec, lambda: Observer(seen.append)]

        def first():
            pair[0] = replace(spec, event_types=("tool.run",), api_major=0)
            pair[1] = Mock(side_effect=AssertionError)
            return Observer(Mock())

        with PluginHost(bus, [(DONE, first), pair]):
            bus.publish(TaskEvent("task", "tool.run"))
            bus.publish(completed("accepted"))
        self.assertEqual([e.id for e in seen], ["accepted"])
        pair[1].assert_not_called()

    def test_reject_async_and_generator_functions_without_running_them(self):
        async def asynchronous(*args):
            pass

        class AsyncObserver:
            async def __call__(self, event):
                pass

        def lazy(*args):
            yield None

        for callback in (asynchronous, AsyncObserver(), lazy):
            with self.subTest(callback=callback):
                with self.assertRaises(ValueError):
                    PluginHost(EventBus(), [(DONE, callback)])
                for instance in (Observer(callback), Observer(Mock(), callback)):
                    with self.assertRaises(RuntimeError):
                        PluginHost(EventBus(), [(DONE, lambda: instance)])

    def test_no_discovery_or_factory_by_name(self):
        bus = EventBus()
        with (
            patch("importlib.metadata.entry_points") as discover,
            patch("importlib.import_module") as load,
            patch.object(bus, "subscribe", wraps=bus.subscribe) as subscribe,
        ):
            with PluginHost(bus) as host:
                bus.publish(TaskEvent("task", "task.completed", payload={"plugin": "demo.name"}))
                self.assertEqual(host.stats(), {})
            for plugin in ((DONE, "demo.name:build"), (asdict(DONE), Mock())):
                with self.assertRaises(ValueError):
                    PluginHost(bus, [plugin])
            discover.assert_not_called()
            load.assert_not_called()
            subscribe.assert_not_called()

    def test_invalid_queue_size_cannot_disable_bound(self):
        factory = Mock()
        for size in (0, -1, 1.5, True, "10", None):
            with self.subTest(size=size), self.assertRaises(ValueError):
                PluginHost(EventBus(), [(DONE, factory)], queue_size=size)
        factory.assert_not_called()

    def test_factory_failure_closes_predecessors_and_hides_diagnostics(self):
        bus = EventBus()
        closed = Mock()
        first = Mock(return_value=Observer(Mock(), closed))
        second = Mock(side_effect=RuntimeError(MARKER))
        with (
            patch.object(bus, "subscribe", wraps=bus.subscribe) as subscribe,
            self.assertRaisesRegex(RuntimeError, "initialization failed") as raised,
        ):
            PluginHost(bus, [(DONE, first), (replace(DONE, plugin_id="bad"), second)])
        first.assert_called_once_with()
        second.assert_called_once_with()
        closed.assert_called_once_with()
        subscribe.assert_not_called()
        self.assertIsNone(raised.exception.__context__)
        self.assertNotIn(MARKER, str(raised.exception))

    def test_invalid_observer_is_rejected_and_cleaned_up(self):
        close = Mock()
        for result in (None, {}, Observer(None, close), Observer(Mock(), "bad")):
            with self.subTest(result=result), self.assertRaises(RuntimeError):
                PluginHost(EventBus(), [(DONE, lambda: result)])
        close.assert_called_once_with()

    def test_partial_subscription_failure_cannot_deliver(self):
        bus = EventBus()
        counter = TerminalCounter()
        callback, close = Mock(), Mock()
        original = bus.subscribe
        handles = []

        def subscribe(topic, listener):
            if handles:
                bus.publish(completed("early"))
                raise RuntimeError(MARKER)
            handles.append(Mock(wraps=original(topic, listener)))
            return handles[-1]

        with patch.object(bus, "subscribe", subscribe), self.assertRaises(RuntimeError):
            PluginHost(bus, [(counter.descriptor, lambda: Observer(callback, close))])
        handles[0].assert_called_once_with()
        close.assert_called_once_with()
        callback.assert_not_called()
        with PluginHost(bus, [(counter.descriptor, counter)]):
            bus.publish(completed("late"))
        self.assertEqual(counter.counts(), {"task.completed": 1})

    def test_thread_construction_or_start_failure_rolls_back_all_factories(self):
        for stage in ("construct", "start"):
            with self.subTest(stage=stage):
                first, last = Mock(side_effect=ValueError(MARKER)), Mock()
                bus = EventBus()
                workers = []

                def make_thread(**kwargs):
                    thread = Thread(**kwargs)
                    if workers:
                        if stage == "construct":
                            raise RuntimeError(MARKER)
                        thread.start = Mock(side_effect=RuntimeError(MARKER))
                    workers.append(thread)
                    return thread

                with patch("forgemind.plugins.Thread", make_thread), self.assertRaises(RuntimeError):
                    PluginHost(bus, [
                        (DONE, lambda: Observer(Mock(), first)),
                        (replace(DONE, plugin_id="last"), lambda: Observer(Mock(), last)),
                    ])
                first.assert_called_once_with()
                last.assert_called_once_with()
                self.assertFalse(any(t.is_alive() for t in workers))
                self.assertEqual(len(bus._listeners), 0)


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        self.bus = EventBus()

    def test_redacted_immutable_exact_subscriptions(self):
        seen = []
        descriptor = replace(DONE, event_types=("task.failed", "task.completed"))
        reasons = ["review rejected", "review rejected " + MARKER, [MARKER], None]
        with PluginHost(self.bus, [(descriptor, lambda: Observer(seen.append))]) as host:
            for index, reason in enumerate(reasons):
                self.bus.publish(TaskEvent(
                    MARKER, "task.failed", MARKER,
                    {"reason": reason, "feedback": MARKER, "nested": {"prompt": MARKER}},
                    id=str(index), created_at=3 - index,
                ))
            self.bus.publish(TaskEvent(MARKER, "task.cancelled"))
            self.bus.publish(TaskEvent(MARKER, "task.running"))
            self.bus.publish(TaskEvent(MARKER, "task.completed", MARKER,
                                       {"reason": "review rejected"}, id="last", created_at=5))
        self.assertEqual(seen, [
            EventSnapshot("0", "task.failed", 3, "review_rejected"),
            EventSnapshot("1", "task.failed", 2, "unknown"),
            EventSnapshot("2", "task.failed", 1, "unknown"),
            EventSnapshot("3", "task.failed", 0, "unknown"),
            EventSnapshot("last", "task.completed", 5, None),
        ])
        self.assertNotIn(MARKER, json.dumps([asdict(event) for event in seen]))
        with self.assertRaises(FrozenInstanceError):
            seen[0].type = "changed"
        self.assertEqual(host.stats(), {"done": PluginStats(5, 0, 0)})

    def test_bounded_fifo_drops_newest_and_slow_observer_cannot_block_peer(self):
        started, release, received = Event(), Event(), Event()
        slow, fast, threads = [], [], []

        def blocked(event):
            threads.append(current_thread())
            started.set()
            release.wait(5)
            slow.append(event.id)

        def record(event):
            fast.append(event.id)
            received.set()

        plugins = [(DONE, lambda: Observer(blocked)),
                   (replace(DONE, plugin_id="fast"), lambda: Observer(record))]
        with PluginHost(self.bus, plugins, queue_size=1) as host:
            try:
                for event_id in ("one", "two", "three", "four"):
                    received.clear()
                    self.bus.publish(completed(event_id))
                    self.assertTrue(started.wait(2))
                    self.assertTrue(received.wait(2))
                self.assertEqual(slow, [])
                self.assertEqual(host.stats()["done"], PluginStats(0, 2, 0))
            finally:
                release.set()
        self.assertEqual(fast, ["one", "two", "three", "four"])
        self.assertEqual(slow, ["one", "two"])
        self.assertNotIn(current_thread(), threads)
        self.assertEqual(host.stats(), {"done": PluginStats(2, 2, 0),
                                        "fast": PluginStats(4, 0, 0)})

    def test_callback_and_close_errors_are_isolated_and_counted(self):
        fail = Mock(side_effect=[RuntimeError(MARKER), None])
        close = Mock(side_effect=ValueError(MARKER))
        peer = Mock()
        with self.assertNoLogs(level="WARNING"), PluginHost(self.bus, [
            (DONE, lambda: Observer(fail, close)),
            (replace(DONE, plugin_id="peer"), lambda: Observer(peer)),
        ]) as host:
            self.bus.publish(completed("first"))
            self.bus.publish(completed("second"))
        self.assertEqual(fail.call_count, 2)
        self.assertEqual(peer.call_count, 2)
        close.assert_called_once_with()
        self.assertEqual(host.stats()["done"], PluginStats(1, 0, 2))
        self.assertEqual(host.stats()["peer"], PluginStats(2, 0, 0))

    def test_callback_exit_does_not_kill_worker_or_skip_cleanup(self):
        callback = Mock(side_effect=[SystemExit(MARKER), None])
        close = Mock(side_effect=SystemExit(MARKER))
        with PluginHost(self.bus, [(DONE, lambda: Observer(callback, close))]) as host:
            self.bus.publish(completed("first"))
            self.bus.publish(completed("next"))
        self.assertEqual(callback.call_count, 2)
        close.assert_called_once_with()
        self.assertEqual(host.stats()["done"], PluginStats(1, 0, 2))

    def test_drop_bad_metadata_and_keep_delivering(self):
        class Tagged(str):
            pass

        seen = []
        with PluginHost(self.bus, [(DONE, lambda: Observer(seen.append))]) as host:
            for invalid in ("", "  ", "nul\x00", "\ud800", None, [], True, Tagged("bad")):
                self.bus.publish(completed(invalid))
            for invalid in (True, float("inf"), float("nan"), 10**500, {}, MARKER):
                self.bus.publish(TaskEvent("task", "task.completed", created_at=invalid))
            self.bus.publish(TaskEvent("task", Tagged("task.completed")))
            self.bus.publish(completed("valid/雪"))
        self.assertEqual(host.stats()["done"], PluginStats(1, 15, 0))
        self.assertEqual([e.id for e in seen], ["valid/雪"])

    def test_shutdown_from_callback_and_multiple_other_threads(self):
        started, release, requested = Event(), Event(), Event()
        close = Mock()

        def stop(event):
            started.set()
            release.wait(5)
            host.shutdown()
            requested.set()

        def external_stop():
            barrier.wait(3)
            host.shutdown()
            return close.call_count

        barrier = Barrier(5)
        with PluginHost(self.bus, [(DONE, lambda: Observer(stop, close))]) as host:
            self.bus.publish(completed("first"))
            self.assertTrue(started.wait(2))
            with ThreadPoolExecutor(max_workers=4) as executor:
                stops = [executor.submit(external_stop) for _ in range(4)]
                try:
                    barrier.wait(3)
                finally:
                    release.set()
                self.assertTrue(requested.wait(2))
                self.assertEqual([f.result(3) for f in stops], [1] * 4)
        close.assert_called_once_with()
        self.assertEqual(host.stats()["done"], PluginStats(1, 0, 0))

    def test_shutdown_drains_once_and_rejects_stale_delivery_snapshots(self):
        calls = []
        existing = Mock()
        self.bus.subscribe("task.completed", existing)
        observer = Observer(lambda e: calls.append(e.id), lambda: calls.append("close"))
        with PluginHost(self.bus, [(DONE, lambda: observer)]) as host:
            stale = self.bus.prepare_delivery(completed("stale"))
            self.bus.publish(completed("a"))
            self.bus.publish(completed("b"))
            host.shutdown()
            stale()
        host.shutdown()
        self.bus.publish(completed("after"))
        self.assertEqual(calls, ["a", "b", "close"])
        self.assertEqual(existing.call_count, 4)
        self.assertEqual(host.stats()["done"], PluginStats(2, 0, 0))

    def test_shutdown_timeout_detaches_immediately_and_can_resume_waiting(self):
        started, release = Event(), Event()
        seen = []
        close = Mock()

        def blocked(event):
            started.set()
            release.wait(5)
            seen.append(event.id)

        with PluginHost(self.bus, [(DONE, lambda: Observer(blocked, close))]) as host:
            try:
                self.bus.publish(completed("running"))
                self.assertTrue(started.wait(2))
                self.bus.publish(completed("pending"))
                self.assertFalse(host.shutdown(timeout=0))
                self.bus.publish(completed("detached"))
                self.assertFalse(host.shutdown(timeout=0))
                close.assert_not_called()
            finally:
                release.set()
            self.assertTrue(host.shutdown(timeout=2))
        self.assertTrue(host.shutdown(timeout=0))
        self.assertEqual(seen, ["running", "pending"])
        close.assert_called_once_with()

    def test_bad_timeout_does_not_detach_observer(self):
        counter = TerminalCounter()
        with PluginHost(self.bus, [(counter.descriptor, counter)]) as host:
            for invalid in (True, -1, "1", float("nan"), float("inf"), 10**500):
                with self.subTest(timeout=invalid), self.assertRaises(ValueError):
                    host.shutdown(timeout=invalid)
            self.bus.publish(completed("still active"))
        self.assertEqual(counter.counts(), {"task.completed": 1})

    def test_stats_survive_shutdown_without_retaining_callback_owner(self):
        counter = TerminalCounter()
        owner = ref(counter)
        with PluginHost(self.bus, [(counter.descriptor, counter)]) as host:
            self.bus.publish(completed("sample"))
        del counter
        gc.collect()
        self.assertIsNone(owner())
        self.assertEqual(host.stats(), {"terminal-counter": PluginStats(1, 0, 0)})

    def test_concurrent_publishers_account_for_every_notification(self):
        seen = []
        barrier = Barrier(4)

        def publish_batch(sender):
            barrier.wait(3)
            for item in range(50):
                self.bus.publish(completed(f"{sender}-{item}"))

        with PluginHost(self.bus, [(DONE, lambda: Observer(seen.append))], queue_size=8) as host:
            with ThreadPoolExecutor(max_workers=4) as pool:
                list(pool.map(publish_batch, range(4)))
        stats = host.stats()["done"]
        self.assertEqual(stats.delivered + stats.dropped, 200)
        self.assertEqual(stats.errors, 0)
        self.assertEqual(len(seen), stats.delivered)
        self.assertEqual(len({event.id for event in seen}), stats.delivered)
        for sender in range(4):
            numbers = [int(e.id.split("-")[1]) for e in seen if e.id.startswith(f"{sender}-")]
            self.assertEqual(numbers, sorted(numbers))

    def test_nested_publish_and_stats_from_callback_do_not_deadlock(self):
        received = Event()
        snapshots = []

        def record(event):
            snapshots.append(host.stats().pop("done"))
            if event.id == "first":
                self.bus.publish(completed("second"))
            else:
                received.set()

        with PluginHost(self.bus, [(DONE, lambda: Observer(record))], queue_size=1) as host:
            self.bus.publish(completed("first"))
            self.assertTrue(received.wait(2))
        self.assertEqual(snapshots, [PluginStats(0, 0, 0), PluginStats(1, 0, 0)])
        self.assertEqual(host.stats()["done"], PluginStats(2, 0, 0))


class IntegrationTests(unittest.TestCase):
    def test_plugin_failure_code_matches_journal_after_source_mutation(self):
        bus = EventBus()
        controller = build_controller(event_bus=bus)
        self.addCleanup(controller.repo.close)
        task = controller.submit("code")
        payload = {"reason": "review rejected"}
        seen = []

        def change_source(event):
            payload["reason"] = "token budget exhausted"

        bus.subscribe("task.failed", change_source)
        descriptor = replace(DONE, event_types=("task.failed",))
        with PluginHost(bus, [(descriptor, lambda: Observer(seen.append))]) as host:
            controller.engine.transition(task.id, TaskStatus.FAILED, payload=payload)
        journal = ReadService(controller.repo).get_events(task.id).events
        self.assertEqual(len(seen), 1)
        self.assertEqual(tuple(seen), journal)
        self.assertEqual(seen[0].reason_code, "review_rejected")
        self.assertEqual(payload["reason"], "token budget exhausted")
        self.assertEqual(host.stats(), {"done": PluginStats(1, 0, 0)})

    def test_task_text_and_model_replies_cannot_select_plugins(self):
        bus = EventBus()
        factory = Mock(return_value=Observer(Mock()))
        named_code = "demo.module:factory"
        gateway = MockGateway([named_code, "approved", named_code])
        controller = build_controller(event_bus=bus, gateway=gateway)
        self.addCleanup(controller.repo.close)
        with (
            patch("importlib.metadata.entry_points") as discover,
            patch("importlib.import_module") as load,
            PluginHost(bus, [(DONE, factory)]) as host,
        ):
            task = controller.run(controller.submit(named_code).id)
            self.assertEqual(task.summary, named_code)
            bus.publish(TaskEvent("task", "task.completed", payload={"plugin": named_code}))
            load.assert_not_called()
            discover.assert_not_called()
        factory.assert_called_once_with()
        self.assertEqual(host.stats(), {"done": PluginStats(2, 0, 0)})
        self.assertNotIn(named_code, repr(factory.return_value.on_event.call_args_list))

    def test_overflow_reconciles_by_id_from_paged_committed_history(self):
        bus = EventBus()
        controller = build_controller(event_bus=bus)
        self.addCleanup(controller.repo.close)
        task = controller.submit("code")
        service = ReadService(controller.repo)
        started, release = Event(), Event()
        live = []

        def hold_first(event):
            started.set()
            release.wait(5)
            live.append(event)

        descriptor = replace(DONE, event_types=tuple(sorted(EVENT_TYPES)))
        with PluginHost(bus, [(descriptor, lambda: Observer(hold_first))], queue_size=1) as host:
            try:
                controller.engine.transition(task.id, TaskStatus.ASSIGNED)
                self.assertTrue(started.wait(2))
                controller.engine.transition(task.id, TaskStatus.RUNNING)
                controller.engine.transition(task.id, TaskStatus.FAILED,
                                             payload={"reason": "worker interrupted"})
            finally:
                release.set()
        self.assertEqual(host.stats(), {"done": PluginStats(2, 1, 0)})
        by_id = {event.id: event for event in live}
        cursor = None
        missed = []
        while True:
            page = service.get_events(task.id, cursor=cursor, limit=1)
            for event in page.events:
                if event.id not in by_id:
                    missed.append(event)
                    by_id[event.id] = event
            cursor = page.next_cursor
            if cursor is None:
                break
        self.assertEqual([e.reason_code for e in missed], ["worker_interrupted"])
        self.assertEqual(tuple(by_id.values()), service.get_events(task.id).events)

    def test_failed_commit_does_not_notify(self):
        bus = EventBus()
        controller = build_controller(event_bus=bus)
        self.addCleanup(controller.repo.close)
        counter = TerminalCounter()
        task = controller.submit("test")
        with (
            PluginHost(bus, [(counter.descriptor, counter)]) as host,
            patch.object(controller.repo, "commit", side_effect=RuntimeError(MARKER)),
            self.assertRaises(RuntimeError),
        ):
            controller.engine.transition(task.id, TaskStatus.CANCELLED)
        self.assertEqual(ReadService(controller.repo).get_events(task.id).events, ())
        self.assertEqual(counter.counts(), {})
        self.assertEqual(host.stats()[counter.descriptor.plugin_id], PluginStats(0, 0, 0))

    def test_live_snapshot_matches_journal_for_every_transition(self):
        bus = EventBus()
        controller = build_controller(event_bus=bus)
        self.addCleanup(controller.repo.close)
        service = ReadService(controller.repo)
        seen, expected = [], []
        descriptor = replace(DONE, event_types=tuple(
            f"task.{s.value}" for s in TaskStatus if s is not TaskStatus.CREATED
        ))
        counter = TerminalCounter()
        with PluginHost(bus, [(descriptor, lambda: Observer(seen.append)),
                              (counter.descriptor, counter)]):
            success = controller.run(controller.submit("code " + MARKER).id)
            expected.extend(service.get_events(success.id).events)
            for status, reason in (
                (TaskStatus.CANCELLED, "time budget exhausted"),
                (TaskStatus.FAILED, "time budget exhausted"),
                (TaskStatus.FAILED, "time budget exhausted " + MARKER),
            ):
                task = controller.submit(MARKER)
                controller.engine.transition(task.id, status, actor=MARKER,
                                             payload={"reason": reason, "draft": MARKER})
                expected.extend(service.get_events(task.id).events)
        self.assertEqual(seen, expected)
        self.assertNotIn(MARKER, repr(seen))
        self.assertEqual(counter.counts(), {
            "task.completed": 1, "task.cancelled": 1, "task.failed": 2,
        })

    def test_history_unchanged_and_restart_disabled(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "observer.db"
            bus = EventBus()
            counter = TerminalCounter()
            original = build_controller(path, event_bus=bus)
            try:
                with PluginHost(bus, [(counter.descriptor, counter)]):
                    task = original.run(original.submit("code").id)
                    before = ReadService(original.repo).get_events(task.id)
                    history = original.repo.events(task.id)
            finally:
                original.repo.close()
            restarted = build_controller(path, event_bus=bus)
            try:
                self.assertEqual(ReadService(restarted.repo).get_events(task.id), before)
                other = restarted.run(restarted.submit("code").id)
                self.assertEqual(restarted.repo.events(other.id), history)
                self.assertEqual(restarted.repo.events(task.id), history)
            finally:
                restarted.repo.close()
            self.assertEqual(counter.counts(), {"task.completed": 1})

    def test_offline_evaluation_identical_with_plugins_enabled(self):
        baseline = evaluation.run_suite(clock=count().__next__)
        bus = EventBus()
        counter = TerminalCounter()
        with (
            patch.object(evaluation, "build_controller",
                         side_effect=lambda **kw: build_controller(event_bus=bus, **kw)),
            PluginHost(bus, [(counter.descriptor, counter)]) as host,
        ):
            candidate = evaluation.run_suite(clock=count().__next__)
        self.assertEqual(candidate, baseline)
        self.assertEqual(evaluation.compare(baseline, candidate).regressions, ())
        self.assertEqual(counter.counts(), {"task.completed": 5, "task.failed": 1})
        self.assertEqual(host.stats()[counter.descriptor.plugin_id], PluginStats(6, 0, 0))
