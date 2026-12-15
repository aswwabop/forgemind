import random
import sqlite3
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

from forgemind.bootstrap import build_controller
from forgemind.core.errors import ConcurrencyError, GatewayError
from forgemind.core.models import TaskEvent, TaskStatus as S
from forgemind.events import EventBus
from forgemind.scheduler import RetryPolicy, Scheduler


class PhaseTwoReviewTests(unittest.TestCase):
    def setUp(self):
        self.bus = EventBus()
        self.muse = build_controller(event_bus=self.bus)
        self.repo = self.muse.repo
        self.addCleanup(self.repo.close)
        self.scheduler = Scheduler(self.muse, max_workers=1, clock=lambda: 100)

    def test_cancel_before_each_provider_call(self):
        for stage, calls in [("running", 0), ("reviewing", 1), ("summarizing", 2)]:
            with self.subTest(stage=stage):
                self.muse.gateway.calls.clear()
                self.scheduler.submit(stage, {"a": "code"})
                off = self.bus.subscribe(
                    "task." + stage,
                    lambda e: self.muse.engine.transition(e.task_id, S.CANCELLED),
                )
                task = self.scheduler.run(stage)["a"]
                off()
                self.assertEqual(task.status, S.CANCELLED)
                self.assertEqual(len(self.muse.gateway.calls), calls)

    def test_nested_engine_events_follow_journal(self):
        task = self.scheduler.submit("g", {"a": "code"})["a"]
        seen = []
        self.bus.subscribe(
            "task.assigned",
            lambda e: self.muse.engine.transition(e.task_id, S.CANCELLED),
        )
        self.bus.subscribe("*", lambda e: seen.append(e.type))
        self.scheduler.run("g")
        self.assertEqual(seen, [e["type"] for e in self.repo.events(task.id)])
        self.assertEqual(seen, ["task.assigned", "task.cancelled"])

    def test_clock_rollback_and_duplicate_event_id(self):
        bus = EventBus(self.repo.record_event)
        seen = []
        bus.subscribe("*", lambda e: seen.append(e.type))
        bus.publish(TaskEvent("t", "first", created_at=20))
        second = TaskEvent("t", "second", created_at=10)
        bus.publish(second)
        with self.assertRaises(sqlite3.IntegrityError):
            bus.publish(second)
        self.assertEqual(seen, ["first", "second"])
        self.assertEqual([e["type"] for e in self.repo.events("t")], seen)

    def test_cancel_queued_retry_and_blocked_child(self):
        tasks = self.scheduler.submit(
            "g", {n: n for n in "abcd"}, {"c": ["a"], "d": ["c"]}
        )
        self.muse.gateway.script.extend(["draft", "REJECTED"])
        execute = self.muse.runtime.execute

        def work(expert, task):
            if task.prompt == "a":
                raise GatewayError
            self.muse.engine.transition(tasks["a"].id, S.CANCELLED)
            self.muse.engine.transition(tasks["c"].id, S.CANCELLED)
            return execute(expert, task)

        with patch.object(self.muse.runtime, "execute", work):
            result = self.scheduler.run_ready("g")
        self.assertEqual(
            [result[n].status for n in "abcd"],
            [S.CANCELLED, S.FAILED, S.CANCELLED, S.CANCELLED],
        )
        self.assertIsNone(result["a"].retry_at)

    def test_failure_propagation_racing_child_cancellation(self):
        tasks = self.scheduler.submit("g", {"a": "a", "b": "b", "c": "c"}, {"b": ["a"]})
        self.muse.gateway.script.extend(["draft", "REJECTED"])
        self.bus.subscribe(
            "task.failed",
            lambda e: self.muse.engine.transition(tasks["b"].id, S.CANCELLED),
        )
        result = self.scheduler.run("g")
        self.assertEqual(result["c"].status, S.COMPLETED)
        self.assertEqual(result["b"].version, 1)

    def test_expiration_during_running_listener(self):
        self.scheduler.submit("g", {"a": "code"})
        with patch("forgemind.muse.controller.monotonic", return_value=0) as clock:
            self.bus.subscribe(
                "task.running", lambda e: setattr(clock, "return_value", float("inf"))
            )
            result = self.scheduler.run("g")
        self.assertEqual(result["a"].status, S.FAILED)
        self.assertFalse(self.muse.gateway.calls)

    def test_reduced_attempt_limit_on_resume(self):
        self.scheduler.submit("g", {"a": "code"})
        with patch.object(self.muse.runtime, "execute", side_effect=GatewayError):
            self.scheduler.run_ready("g")
        self.muse.max_attempts = 1
        self.scheduler.clock = lambda: 101
        task = self.scheduler.run("g")["a"]
        self.assertEqual((task.attempts, task.status), (1, S.FAILED))
        self.assertFalse(self.muse.gateway.calls)

    def test_missing_deadline_rejected_before_any_dispatch(self):
        self.scheduler.submit("g", {"a": "code", "b": "audit"})
        with patch.object(self.muse.runtime, "execute", side_effect=GatewayError):
            self.scheduler.run_ready("g")
        with self.repo._conn as db:
            db.execute("UPDATE graph_nodes SET deadline_at=NULL WHERE name='b'")
        self.scheduler.clock = lambda: 101
        with self.assertRaises(ValueError):
            self.scheduler.run_ready("g")
        self.assertFalse(self.muse.gateway.calls)

    def test_malformed_plan_and_graph_lookup(self):
        self.scheduler.submit("1", {"a": "code"})
        with self.assertRaises(ValueError):
            self.scheduler.run_ready(1)
        for prompts, deps in [
            ([], {}),
            ({"a": "code"}, []),
            ({"a": "code"}, {"a": bytearray()}),
        ]:
            with self.assertRaises(ValueError):
                self.scheduler.submit("g", prompts, deps)
        with self.assertRaises(ValueError):
            RetryPolicy(10**400)

    def test_coordinator_reentry_and_release_after_exception(self):
        self.scheduler.submit("g", {"a": "code"})
        other = Scheduler(self.muse, clock=self.scheduler.clock)
        with patch.object(
            self.muse.runtime, "execute", side_effect=lambda *args: other.run_ready("g")
        ):
            with self.assertRaisesRegex(ConcurrencyError, "active coordinator"):
                self.scheduler.run("g")
        self.assertEqual(other.run_ready("g")["a"].status, S.ASSIGNED)
        self.assertFalse(self.muse.gateway.calls)

    def test_invalid_checkpoint_blocks_independent_root(self):
        for field, value in [("attempts", -1), ("usage_in", -1), ("id", "orphan")]:
            with self.subTest(field=field):
                tasks = self.scheduler.submit(field, {"a": "a", "b": "b"})
                db = self.repo._conn
                db.execute("PRAGMA foreign_keys=OFF")
                with db:
                    db.execute(
                        f"UPDATE tasks SET {field}=? WHERE id=?", (value, tasks["b"].id)
                    )
                db.execute("PRAGMA foreign_keys=ON")
                with self.assertRaises(ValueError):
                    self.scheduler.run_ready(field)
                self.assertFalse(self.muse.gateway.calls)

    def test_subscription_snapshot_at_nested_commit(self):
        self.scheduler.submit("g", {"a": "code"})
        seen = []
        off = self.bus.subscribe("task.cancelled", lambda e: seen.append("original"))

        def cancel(event):
            self.muse.engine.transition(event.task_id, S.CANCELLED)
            off()
            self.bus.subscribe("task.cancelled", lambda e: seen.append("late"))

        self.bus.subscribe("task.assigned", cancel)
        self.scheduler.run("g")
        self.assertEqual(seen, ["original"])

    def test_parallel_failures_exact_retry_bound(self):
        now = [100]
        sleeps = []

        def advance(delay):
            sleeps.append(delay)
            now[0] += delay

        scheduler = Scheduler(
            self.muse, max_workers=4, clock=lambda: now[0], sleep=advance
        )
        self.muse.max_attempts = 4
        roots = [str(i) for i in range(32)]
        scheduler.submit("g", {n: n for n in roots + ["join"]}, {"join": roots})
        with patch.object(
            self.muse.runtime, "execute", side_effect=GatewayError
        ) as work:
            done = scheduler.run("g")
        self.assertEqual(sleeps, [1, 2, 4])
        self.assertEqual(work.call_count, 128)
        self.assertEqual(done["join"].status, S.CANCELLED)
        self.assertEqual(done["join"].attempts, 0)
        for n in roots:
            self.assertEqual((done[n].status, done[n].attempts), (S.FAILED, 4))
            self.assertEqual(len(self.repo.events(done[n].id)), done[n].version)

    def test_reopen_diamond_after_one_branch_cancelled(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "graph.db"
            first = build_controller(path)
            try:
                tasks = Scheduler(first).submit(
                    "g",
                    {n: n for n in "abcde"},
                    {"b": ["a"], "c": ["a"], "d": ["c", "b"]},
                )
                first.engine.transition(tasks["b"].id, S.CANCELLED)
            finally:
                first.repo.close()
            second = build_controller(path)
            try:
                result = Scheduler(second).run("g")
                self.assertEqual(
                    [result[n].id for n in "abcde"], [tasks[n].id for n in "abcde"]
                )
                self.assertEqual(
                    [result[n].status for n in "abcde"],
                    [S.COMPLETED, S.CANCELLED, S.COMPLETED, S.CANCELLED, S.COMPLETED],
                )
                self.assertEqual(
                    second.repo.events(result["d"].id)[0]["payload"],
                    {"blocked_by": "b"},
                )
            finally:
                second.repo.close()

    def test_seeded_dags_match_reference_with_partial_failure(self):
        rng = random.Random(382)
        scheduler = Scheduler(self.muse, max_workers=4)
        execute = self.muse.runtime.execute
        for trial in range(8):
            names = list("abcdefghijklmnop")
            rng.shuffle(names)
            parents = {
                n: [p for p in names[:i] if rng.random() < 0.18]
                for i, n in enumerate(names)
            }
            expected = {}
            for n in names:
                if any(expected[p] != S.COMPLETED for p in parents[n]):
                    expected[n] = S.CANCELLED
                else:
                    expected[n] = S.FAILED if rng.random() < 0.3 else S.COMPLETED
            graph = str(trial)
            tasks = scheduler.submit(graph, {n: n for n in reversed(names)}, parents)

            def work(expert, task):
                for parent in parents[task.prompt]:
                    self.assertEqual(
                        self.repo.get(tasks[parent].id).status, S.COMPLETED
                    )
                if expected[task.prompt] == S.FAILED:
                    return None
                return execute(expert, task)

            with patch.object(self.muse.runtime, "execute", work):
                result = scheduler.run(graph)
            self.assertEqual({n: t.status for n, t in result.items()}, expected)
            self.assertEqual(scheduler.run(graph), result)
