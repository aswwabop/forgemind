import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from forgemind.bootstrap import build_controller
from forgemind.core.errors import GatewayError
from forgemind.core.models import TaskStatus as S
from forgemind.gateway import MockGateway
from forgemind.scheduler import RetryPolicy, Scheduler


class Clock:
    def __init__(self):
        self.now = 100.0
        self.sleeps = []

    def sleep(self, delay):
        self.sleeps.append(delay)
        self.now += delay


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "graph.sqlite"
        self.clock = Clock()

    def scheduler(self, gateway=None, retry=RetryPolicy(), **limits):
        muse = build_controller(self.path, gateway, **limits)
        self.addCleanup(muse.repo.close)
        return Scheduler(
            muse,
            clock=lambda: self.clock.now,
            sleep=self.clock.sleep,
            max_workers=1,
            retry=retry,
        )

    def test_policy(self):
        policy = RetryPolicy(0.5, 3)
        self.assertEqual(
            [policy.delay(k) for k in (1, 2, 3, 4, 100000)], [0.5, 1, 2, 3, 3]
        )
        self.assertEqual(RetryPolicy(0).delay(5000), 0)
        for invalid in (-1, True, "2", float("nan"), float("inf")):
            with self.assertRaises(ValueError):
                RetryPolicy(invalid)
            with self.assertRaises(ValueError):
                RetryPolicy(cap=invalid)
        for invalid in (0, False, 0.2):
            with self.assertRaises(ValueError):
                policy.delay(invalid)

    def test_restart_every_stage(self):
        # Roll back the next transition to leave a real committed checkpoint.
        for status, next_event, calls in (
            (S.CREATED, "task.assigned", 3),
            (S.ASSIGNED, "task.running", 3),
            (S.RUNNING, "task.submitted", 3),
            (S.SUBMITTED, "task.reviewing", 2),
            (S.REVIEWING, "task.summarizing", 2),
            (S.SUMMARIZING, "task.completed", 1),
        ):
            with self.subTest(status=status):
                graph = status.value
                scheduler = self.scheduler()
                repo = scheduler.muse.repo
                task = scheduler.submit(graph, {"a": "design API"})["a"]
                insert = repo._insert_event

                def crash(event):
                    if event.type == next_event:
                        raise OSError("interrupted")
                    insert(event)

                with (
                    patch.object(repo, "_insert_event", crash),
                    self.assertRaises(OSError),
                ):
                    scheduler.run(graph)
                before = repo.get(task.id)
                self.assertEqual(before.status, status)
                self.assertEqual(
                    before.deadline_at,
                    None if status == S.CREATED else self.clock.now + 600,
                )
                repo.close()
                recovered = self.scheduler()
                done = recovered.run(graph)["a"]
                self.assertEqual(done.status, S.COMPLETED)
                self.assertEqual(done.expert_id, "architect")
                self.assertEqual(done.attempts, 2 if status == S.RUNNING else 1)
                self.assertEqual(len(recovered.muse.gateway.calls), calls)
                repo = recovered.muse.repo
                self.assertEqual(len(repo.events(task.id)), done.version)
                for table in ("agent_runs", "reviews"):
                    self.assertEqual(
                        repo._conn.execute(
                            f"SELECT count(*) FROM {table} WHERE task_id=?", (task.id,)
                        ).fetchone()[0],
                        1,
                    )
                self.assertGreaterEqual(done.usage.total, before.usage.total)
                repo.close()

    def test_retry_releases_slot_and_survives_restart(self):
        scheduler = self.scheduler(retry=RetryPolicy(5))
        scheduler.submit("g", {"a": "code", "b": "audit", "c": "test"}, {"c": ["a"]})
        execute = scheduler.muse.runtime.execute

        def flaky(expert, task):
            if task.prompt == "code":
                raise GatewayError
            return execute(expert, task)

        with patch.object(scheduler.muse.runtime, "execute", flaky):
            tasks = scheduler.run_ready("g")
        self.assertEqual(tasks["a"].retry_at, 105)
        self.assertEqual(tasks["a"].attempts, 1)
        self.assertEqual(tasks["b"].status, S.COMPLETED)
        self.assertEqual(tasks["c"].status, S.CREATED)
        self.assertFalse(self.clock.sleeps)
        scheduler.muse.repo.close()
        self.clock.now = 103
        scheduler = self.scheduler()
        self.assertEqual(scheduler.run_ready("g"), tasks)
        done = scheduler.run("g")
        self.assertEqual(self.clock.sleeps, [2])
        self.assertEqual(done["a"].attempts, 2)
        self.assertIsNone(done["a"].retry_at)
        self.assertEqual(done["b"], tasks["b"])
        self.assertEqual(done["c"].status, S.COMPLETED)
        self.assertEqual(len(scheduler.muse.gateway.calls), 6)

    def test_exhaustion(self):
        scheduler = self.scheduler(max_attempts=5, retry=RetryPolicy(2, 5))
        scheduler.submit("g", {"a": "code"})
        with patch.object(scheduler.muse.runtime, "execute", side_effect=GatewayError):
            task = scheduler.run("g")["a"]
        self.assertEqual(self.clock.sleeps, [2, 4, 5, 5])
        self.assertEqual(task.attempts, 5)
        self.assertEqual(task.status, S.FAILED)
        self.assertIsNone(task.retry_at)

    def test_interrupted_last_attempt(self):
        scheduler = self.scheduler(max_attempts=1)
        scheduler.submit("g", {"a": "code"})
        with (
            patch.object(scheduler.muse.runtime, "execute", side_effect=RuntimeError),
            self.assertRaises(RuntimeError),
        ):
            scheduler.run("g")
        scheduler.muse.repo.close()
        recovered = self.scheduler(max_attempts=1)
        task = recovered.run("g")["a"]
        self.assertEqual(task.status, S.FAILED)
        self.assertEqual(task.attempts, 1)
        self.assertFalse(recovered.muse.gateway.calls)

    def test_deadline_preempts_delayed_retry(self):
        scheduler = self.scheduler(time_budget=3, retry=RetryPolicy(10))
        scheduler.submit("g", {"a": "code"})
        with patch.object(scheduler.muse.runtime, "execute", side_effect=GatewayError):
            scheduler.run_ready("g")
        scheduler.muse.repo.close()
        self.clock.now = 102
        scheduler = self.scheduler()
        task = scheduler.run("g")["a"]
        self.assertEqual(task.status, S.FAILED)
        self.assertEqual(self.clock.sleeps, [1])
        self.assertFalse(scheduler.muse.gateway.calls)
        self.assertIsNone(task.retry_at)

    def test_revision_feedback_and_usage_survive_retry(self):
        scheduler = self.scheduler(MockGateway(["draft", "REVISION: fix this"]))
        scheduler.submit("g", {"a": "code"})
        execute = scheduler.muse.runtime.execute

        def flaky(expert, task):
            if task.revisions:
                raise GatewayError
            return execute(expert, task)

        with patch.object(scheduler.muse.runtime, "execute", flaky):
            waiting = scheduler.run_ready("g")["a"]
        scheduler.muse.repo.close()
        gateway = MockGateway(["fixed", "APPROVED", "done"])
        done = self.scheduler(gateway).run("g")["a"]
        self.assertEqual(self.clock.sleeps, [1])
        self.assertIn("fix this", gateway.calls[0].prompt)
        self.assertEqual((done.attempts, done.revisions), (3, 1))
        self.assertGreater(done.usage.total, waiting.usage.total)
        self.assertEqual(done.summary, "done")

    def test_zero_delay_with_exhaustion(self):
        scheduler = self.scheduler(retry=RetryPolicy(0), max_attempts=3)
        scheduler.submit("g", {"a": "code"})
        with patch.object(scheduler.muse.runtime, "execute", side_effect=GatewayError):
            task = scheduler.run_ready("g")["a"]
        self.assertEqual((task.attempts, task.status), (3, S.FAILED))
        self.assertFalse(self.clock.sleeps)

    def test_retry_and_event_rollback_together(self):
        scheduler = self.scheduler()
        task = scheduler.submit("g", {"a": "code"})["a"]
        repo = scheduler.muse.repo
        insert = repo._insert_event

        def interrupt(event):
            if "retry_at" in event.payload:
                raise OSError
            insert(event)

        with (
            patch.object(repo, "_insert_event", interrupt),
            patch.object(scheduler.muse.runtime, "execute", side_effect=GatewayError),
            self.assertRaises(OSError),
        ):
            scheduler.run("g")
        saved = repo.get(task.id)
        self.assertIsNone(saved.retry_at)
        self.assertEqual(saved.status, S.RUNNING)
        self.assertEqual(len(repo.events(task.id)), 2)
