import sqlite3
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from forgemind.core.errors import ConcurrencyError, InvalidTransition
from forgemind.core.models import (
    AgentResult,
    ReviewDecision,
    Task,
    TaskEvent,
    Usage,
    Verdict,
)
from forgemind.core.models import TaskStatus as S
from forgemind.storage import SqliteTaskRepository
from forgemind.tasks import TaskEngine


class EngineTests(unittest.TestCase):
    def setUp(self) -> None:
        self.repo = SqliteTaskRepository()
        self.addCleanup(self.repo.close)
        self.engine = TaskEngine(self.repo)

    def test_all_state_pairs(self) -> None:
        path = [
            S.CREATED,
            S.ASSIGNED,
            S.RUNNING,
            S.SUBMITTED,
            S.REVIEWING,
            S.SUMMARIZING,
            S.COMPLETED,
        ]
        allowed = set(zip(path, path[1:]))
        allowed.update([(S.RUNNING, S.ASSIGNED), (S.REVIEWING, S.ASSIGNED)])
        allowed.update(
            (start, end) for start in path[:-1] for end in (S.FAILED, S.CANCELLED)
        )
        for start in S:
            for end in S:
                with self.subTest(start=start, end=end):
                    task = Task("work", status=start, version=5)
                    self.repo.create(task)
                    if (start, end) in allowed:
                        new = self.engine.transition(
                            task.id, end, actor="worker", payload={"n": 2}
                        )
                        self.assertEqual((new.version, new.status), (6, end))
                        self.assertEqual(self.repo.get(task.id), new)
                        self.assertEqual(
                            self.repo.events(task.id),
                            [
                                dict(
                                    type="task." + end.value,
                                    actor="worker",
                                    payload={"n": 2},
                                )
                            ],
                        )
                    else:
                        with self.assertRaises(InvalidTransition):
                            self.engine.transition(task.id, end)
                        self.assertEqual(self.repo.get(task.id), task)
                        self.assertEqual(self.repo.events(task.id), [])

    def test_stale_version_prevents_mutation(self) -> None:
        task = Task("work", version=1)
        self.repo.create(task)
        mutate = Mock()
        with self.assertRaises(ConcurrencyError):
            self.engine.transition(
                task.id, S.ASSIGNED, expected_version=0, mutate=mutate
            )
        mutate.assert_not_called()
        self.assertEqual(self.repo.get(task.id), task)

    def test_mutation_cannot_redirect_transition_or_skip_versions(self) -> None:
        task, other = Task("work"), Task("other")
        self.repo.create(task)
        self.repo.create(other)
        for field, value in [("id", other.id), ("version", 99)]:
            with self.subTest(field=field):
                with self.assertRaises(ValueError):
                    self.engine.transition(
                        task.id, S.ASSIGNED, mutate=lambda t: setattr(t, field, value)
                    )
                for original in (task, other):
                    self.assertEqual(self.repo.get(original.id), original)
                    self.assertEqual(self.repo.events(original.id), [])


class StorageTests(unittest.TestCase):
    @unittest.skipUnless(os.name == "posix", "POSIX file modes only")
    def test_new_database_is_private_before_open(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "private.db"
            repo = SqliteTaskRepository(path)
            try:
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            finally:
                repo.close()

    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "tasks.db"
        self.repo = SqliteTaskRepository(self.path)
        self.addCleanup(self.repo.close)
        self.task = Task(
            "résumé 🚀",
            expert_id="writer",
            attempts=3,
            revisions=1,
            result="草稿",
            summary="done",
            feedback="edit",
            usage=Usage(7, 9),
        )
        self.repo.create(self.task)

    def test_reopen_equal_timestamps_and_standalone_records(self) -> None:
        task = self.task
        for number in (1, 2):
            task.version = number
            event = TaskEvent(
                task.id, "step", payload={"nested": ["é", number]}, created_at=1
            )
            self.repo.commit(task, event, number - 1)
        run = AgentResult(task.id, "writer", "草稿", Usage(5, 6))
        review = ReviewDecision(task.id, "reviewer", Verdict.REVISION, "edit", "why")
        self.repo.record_run(run)
        self.repo.record_review(review)
        self.repo.close()
        repo = SqliteTaskRepository(self.path)
        self.addCleanup(repo.close)
        self.assertEqual(repo.get(task.id), task)
        self.assertEqual(
            [e["payload"] for e in repo.events(task.id)],
            [{"nested": ["é", 1]}, {"nested": ["é", 2]}],
        )
        self.assertEqual(
            tuple(repo._conn.execute("SELECT * FROM agent_runs").fetchone()),
            (run.id, task.id, "writer", "草稿", 5, 6, run.created_at),
        )
        row = repo._conn.execute("SELECT * FROM reviews").fetchone()
        self.assertEqual(
            tuple(row),
            (
                review.id,
                task.id,
                "reviewer",
                "revision",
                "edit",
                "why",
                review.created_at,
            ),
        )

    def test_missing_and_duplicate(self) -> None:
        with self.assertRaises(KeyError):
            self.repo.get("missing")
        self.assertEqual(self.repo.events("missing"), [])
        with self.assertRaises(sqlite3.IntegrityError):
            self.repo.create(Task("replacement", id=self.task.id))
        self.assertEqual(self.repo.get(self.task.id), self.task)

    def test_invalid_commit_rolls_back_all_writes(self) -> None:
        key = self.task.id
        cases = [
            (TaskEvent("other", "step"), None, ValueError),
            (TaskEvent(key, "step"), AgentResult("other", "a", "x"), ValueError),
            (TaskEvent(key, "step"), TaskEvent(key, "unknown"), TypeError),
            (TaskEvent(key, "step", payload={"bad": object()}), None, TypeError),
        ]
        for event, record, error in cases:
            with self.subTest(event=event, record=record):
                changed = self.repo.get(key)
                changed.version += 1
                with self.assertRaises(error):
                    self.repo.commit(changed, event, 0, record=record)  # type: ignore[arg-type]  # Deliberately invalid input.
                self.assertEqual(self.repo.get(key), self.task)
                self.assertEqual(self.repo.events(key), [])
                self.assertEqual(self.repo.events("other"), [])
                self.assertFalse(self.repo._conn.in_transaction)
