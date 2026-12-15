"""Check rejected transitions against the last durable snapshot."""

import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from forgemind.bootstrap import build_controller
from forgemind.core.errors import ConcurrencyError, InvalidTransition
from forgemind.core.models import (
    AgentResult,
    ModelRequest,
    ModelResponse,
    TaskEvent,
    TaskStatus,
    Usage,
)
from forgemind.storage import SqliteTaskRepository


class InvariantTests(unittest.TestCase):
    def setUp(self) -> None:
        self.controller = build_controller()
        self.repo = self.controller.repo
        self.addCleanup(self.repo.close)
        self.task = self.controller.submit("code")

    def test_engine_owned_fields(self) -> None:
        for field, value in [
            ("created_at", 0),
            ("status", TaskStatus.FAILED),
            ("version", False),
        ]:
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.controller.engine.transition(
                    self.task.id,
                    TaskStatus.ASSIGNED,
                    mutate=lambda task: setattr(task, field, value),
                )
        self.assertEqual(self.repo.get(self.task.id), self.task)
        self.assertEqual(self.repo.events(self.task.id), [])

    def test_invalid_destination(self) -> None:
        with self.assertRaises(InvalidTransition):
            self.controller.engine.transition(self.task.id, "assigned")  # type: ignore[arg-type]  # Deliberately invalid input.
        self.assertEqual(self.repo.events(self.task.id), [])

    def test_commit_requires_one_version_step(self) -> None:
        for version in [0, 2, -1, True, 1.0]:
            changed = self.repo.get(self.task.id)
            changed.version = version  # type: ignore[assignment]  # Deliberately invalid input.
            with self.subTest(version=version), self.assertRaises(ConcurrencyError):
                self.repo.commit(changed, TaskEvent(changed.id, "step"), 0)
        self.assertEqual(self.repo.get(self.task.id), self.task)
        self.assertEqual(self.repo.events(self.task.id), [])

    def test_runtime_result_contract(self) -> None:
        for worker, output, usage in [
            ("other", "draft", Usage()),
            ("developer", " ", Usage()),
            ("developer", "draft", Usage(-1, 0)),
        ]:
            task = self.controller.submit("code")
            result = AgentResult(task.id, worker, output, usage)
            with (
                self.subTest(result=result),
                patch.object(self.controller.runtime, "execute", return_value=result),
            ):
                failed = self.controller.run(task.id)
                self.assertEqual(failed.status, TaskStatus.FAILED)
                self.assertEqual(failed.usage, Usage())
                self.assertEqual(failed.attempts, 1)
                self.assertIsNone(failed.result)
        self.assertEqual(
            self.repo._conn.execute("SELECT count(*) FROM agent_runs").fetchone()[0], 0
        )

    def test_unsupported_database_is_unchanged(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "future.db"
            with closing(sqlite3.connect(path)) as db:
                db.execute("PRAGMA user_version=2")
            with self.assertRaisesRegex(ValueError, "version 2"):
                SqliteTaskRepository(path)
            with closing(sqlite3.connect(path)) as db:
                self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 2)
                self.assertEqual(
                    db.execute("SELECT count(*) FROM sqlite_master").fetchone()[0], 0
                )

    def test_oversized_deadline_rejected_at_construction(self) -> None:
        with self.assertRaisesRegex(ValueError, "time_budget"):
            build_controller(time_budget=10**400)

    def test_cancel_during_review_or_summary(self) -> None:
        for stage, review_count in [
            (TaskStatus.REVIEWING, 0),
            (TaskStatus.SUMMARIZING, 1),
        ]:
            with self.subTest(stage=stage):
                task = self.controller.submit("code")
                replies = iter(["draft", "approved", "summary"])

                def cancel_at_stage(request: ModelRequest) -> ModelResponse:
                    if self.repo.get(task.id).status is stage:
                        self.controller.engine.transition(task.id, TaskStatus.CANCELLED)
                    return ModelResponse(next(replies), Usage(1, 1))

                with (
                    patch.object(self.controller.gateway, "generate", cancel_at_stage),
                    self.assertRaises(ConcurrencyError),
                ):
                    self.controller.run(task.id)
                cancelled = self.repo.get(task.id)
                self.assertIs(cancelled.status, TaskStatus.CANCELLED)
                self.assertIsNone(cancelled.summary)
                self.assertEqual(cancelled.usage.total, 2 * (1 + review_count))
                history = self.repo.events(task.id)
                self.assertEqual(len(history), cancelled.version)
                self.assertEqual(history[-1]["type"], "task.cancelled")
                count = self.repo._conn.execute(
                    "SELECT count(*) FROM reviews WHERE task_id=?", (task.id,)
                ).fetchone()[0]
                self.assertEqual(count, review_count)

    def test_changed_reply_cannot_reduce_usage(self) -> None:
        for preceding in [["draft"], ["draft", "approved"]]:
            task = self.controller.submit("code")
            invalid = ModelResponse("approved")
            invalid.usage.input_tokens = -1
            replies = [ModelResponse(text, Usage(1, 1)) for text in preceding] + [
                invalid
            ]
            with (
                self.subTest(preceding=preceding),
                patch.object(self.controller.gateway, "generate", side_effect=replies),
            ):
                failed = self.controller.run(task.id)
                self.assertEqual(failed.status, TaskStatus.FAILED)
                self.assertEqual(failed.usage.total, len(preceding) * 2)
                self.assertEqual(failed, self.repo.get(task.id))
