import io
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from forgemind.bootstrap import build_controller
from forgemind.core.errors import ConcurrencyError, GatewayError, InvalidTransition
from forgemind.core.models import ModelRequest, ModelResponse, TaskStatus, Usage
from forgemind.gateway import MockGateway, OpenAICompatGateway
from forgemind.storage import SqliteTaskRepository
from forgemind.tasks import TaskEngine


def scripted(*steps: str | GatewayError) -> Mock:
    gateway = Mock()
    gateway.generate.side_effect = [
        ModelResponse(s, Usage(2, 1)) if isinstance(s, str) else s for s in steps
    ]
    return gateway


class ControllerTests(unittest.TestCase):
    def test_revision_history_after_reopen(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            db = Path(directory) / "tasks.db"
            gateway = scripted("draft", "REVISION: edit", "final", "approved", "done")
            ctl = build_controller(db, gateway, max_attempts=1)
            task = ctl.run(ctl.submit("write").id)
            ctl.repo.close()
            repo = SqliteTaskRepository(db)
            self.addCleanup(repo.close)
            self.assertEqual(task.status, TaskStatus.COMPLETED)
            self.assertEqual(repo.get(task.id), task)
            self.assertEqual(task.usage, Usage(10, 5))
            self.assertEqual(len(repo.events(task.id)), task.version)
            for table in ("agent_runs", "reviews"):
                self.assertEqual(
                    repo._conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 2
                )

    def test_usage_at_each_stage(self) -> None:
        for limit, calls in [(0, 0), (3, 1), (6, 2), (8, 3), (9, 3)]:
            with self.subTest(limit=limit):
                gw = scripted("draft", "APPROVED", "summary")
                ctl = build_controller(gateway=gw, token_budget=limit)
                task = ctl.run(ctl.submit("task").id)
                self.assertEqual(gw.generate.call_count, calls)
                self.assertEqual(ctl.repo.get(task.id).usage.total, calls * 3)
                self.assertEqual(
                    task.status,
                    TaskStatus.COMPLETED if limit == 9 else TaskStatus.FAILED,
                )

    def test_failed_reviews_are_counted(self) -> None:
        for label in ("REJECTED", "REVISION: edit", "unclear"):
            ctl = build_controller(gateway=scripted("draft", label), max_revisions=0)
            task = ctl.run(ctl.submit("task").id)
            self.assertEqual(task.status, TaskStatus.FAILED)
            self.assertEqual(task.usage.total, 6)
            verdict = ctl.repo._conn.execute("SELECT verdict FROM reviews").fetchone()[
                0
            ]
            self.assertEqual(
                verdict, "revision" if label.startswith("REVISION") else "rejected"
            )

    def test_retry_count(self) -> None:
        ctl = build_controller(gateway=scripted(GatewayError(), GatewayError()))
        task = ctl.run(ctl.submit("task").id)
        self.assertEqual(task.attempts, 2)
        self.assertEqual(task.status, TaskStatus.FAILED)

    def test_bad_configuration_and_empty_prompt(self) -> None:
        for kw in [
            dict(max_attempts=0),
            dict(max_revisions=-1),
            dict(token_budget=1.5),
        ]:
            with self.assertRaises(ValueError):
                build_controller(**kw)  # type: ignore[arg-type]  # Deliberately invalid input.
        with self.assertRaises(ValueError):
            build_controller().submit("  ")

    def test_empty_stage_output(self) -> None:
        for script in [[None], ["draft", " "], ["draft", "APPROVED", ""]]:
            ctl = build_controller(gateway=MockGateway(script), max_attempts=1)  # type: ignore[arg-type]  # Deliberately invalid input.
            self.assertEqual(ctl.run(ctl.submit("task").id).status, TaskStatus.FAILED)

    def test_mock_summary(self) -> None:
        ctl = build_controller()
        task = ctl.run(ctl.submit("task").id)
        self.assertTrue(task.summary and task.summary.startswith("Summary:"))

    def test_cancellation_during_work(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            db = Path(directory) / "tasks.db"
            ctl = build_controller(db)
            other = SqliteTaskRepository(db)
            task = ctl.submit("task")

            def cancel(request: ModelRequest) -> ModelResponse:
                TaskEngine(other).transition(task.id, TaskStatus.CANCELLED)
                return ModelResponse("finished")

            with (
                patch.object(ctl.gateway, "generate", cancel),
                self.assertRaises(ConcurrencyError),
            ):
                ctl.run(task.id)
            self.assertEqual(other.get(task.id).status, TaskStatus.CANCELLED)
            self.assertEqual(
                other._conn.execute("SELECT count(*) FROM agent_runs").fetchone()[0], 0
            )
            other.close()
            ctl.repo.close()

    def test_running_task_cannot_be_restarted(self) -> None:
        ctl = build_controller()
        task = ctl.submit("task")
        ctl.engine.transition(task.id, TaskStatus.ASSIGNED)
        ctl.engine.transition(task.id, TaskStatus.RUNNING)
        with self.assertRaises(InvalidTransition):
            ctl.run(task.id)

    def test_record_failure_rolls_back_transition(self) -> None:
        for method, status in [
            ("_insert_run", TaskStatus.RUNNING),
            ("_insert_review", TaskStatus.REVIEWING),
        ]:
            ctl = build_controller()
            task = ctl.submit("task")
            with (
                patch.object(ctl.repo, method, side_effect=sqlite3.IntegrityError),
                self.assertRaises(sqlite3.IntegrityError),
            ):
                ctl.run(task.id)
            self.assertFalse(ctl.repo._conn.in_transaction)
            self.assertEqual(ctl.repo.get(task.id).status, status)
            self.assertEqual(
                ctl.repo.events(task.id)[-1]["type"], "task." + status.value
            )
            ctl.engine.transition(task.id, TaskStatus.CANCELLED)


class GatewayTests(unittest.TestCase):
    def generate(self, raw: bytes) -> ModelResponse:
        with patch("urllib.request.build_opener") as build:
            build.return_value.open.return_value = io.BytesIO(raw)
            return OpenAICompatGateway(api_key="fixture").generate(
                ModelRequest("m", "s", "p")
            )

    def test_response_shape(self) -> None:
        data = dict(
            output=[dict(content=[dict(type="output_text", text="answer")])],
            usage=dict(input_tokens=1, output_tokens=2),
        )
        self.assertEqual(self.generate(json.dumps(data).encode()).text, "answer")
        changes: list[dict[str, object]] = [
            dict(output=None),
            dict(status="incomplete"),
            dict(usage={}),
            dict(usage=dict(input_tokens=-1, output_tokens=1)),
        ]
        for change in changes:
            with self.assertRaises(GatewayError):
                self.generate(json.dumps(data | change).encode())

    def test_response_size(self) -> None:
        with patch("forgemind.gateway.openai_compat.MAX_RESPONSE_BYTES", 8):
            with self.assertRaisesRegex(GatewayError, "too large"):
                self.generate(b" " * 9)

    def test_transport_failure(self) -> None:
        with patch("urllib.request.build_opener") as build:
            build.return_value.open.side_effect = OSError("offline")
            with self.assertRaisesRegex(
                GatewayError, "^model request or response failed$"
            ):
                OpenAICompatGateway(api_key="fixture").generate(
                    ModelRequest("m", "s", "p")
                )


class LimitTests(unittest.TestCase):
    def test_utf8_size(self) -> None:
        from forgemind.core.models import MAX_TEXT_BYTES

        text = "é" * (MAX_TEXT_BYTES // 2)
        ctl = build_controller()
        self.assertEqual(ctl.submit(text).prompt, ModelResponse(text).text)
        with self.assertRaises(ValueError):
            ctl.submit(text + "a")
        with self.assertRaises(GatewayError):
            ModelResponse(text + "a")

    def test_deadline(self) -> None:
        for calls in range(4):
            gw = scripted("draft", "approved", "summary")
            ctl = build_controller(gateway=gw, time_budget=1)
            with patch(
                "forgemind.muse.controller.monotonic",
                side_effect=[0] * (calls + 1 + int(calls > 0)) + [1],
            ):
                task = ctl.run(ctl.submit("task").id)
            self.assertEqual(task.status, TaskStatus.FAILED)
            self.assertEqual(task.usage.total, 3 * calls)
            self.assertEqual(task.attempts, int(calls > 0))
            self.assertEqual(gw.generate.call_count, calls)
