import unittest
from typing import Any
from unittest.mock import patch

from forgemind.bootstrap import build_controller
from forgemind.core.models import Task, TaskStatus, Usage
from forgemind.gateway import MockGateway
from forgemind.tasks import TaskEngine


class SnapshotTests(unittest.TestCase):
    def setUp(self) -> None:
        self.ctl = build_controller(
            gateway=MockGateway(
                ["draft", "REVISION: edit", "final", "APPROVED", "done"]
            )
        )
        self.addCleanup(self.ctl.repo.close)
        self.task = self.ctl.submit("work")

    def test_one_read_across_revision(self) -> None:
        repo = self.ctl.repo
        with patch.object(repo, "get", wraps=repo.get) as read:
            done = self.ctl.run(self.task.id)
        read.assert_called_once_with(self.task.id)
        self.assertEqual(done, repo.get(done.id))
        self.assertEqual(done.version, 10)
        events = repo.events(done.id)
        self.assertEqual(len(events), done.version)
        events[1]["payload"]["edit"] = True
        self.assertEqual(events[2]["payload"], {})
        self.assertEqual(repo.events(done.id)[1]["payload"], {})

    def test_worker_can_retain_each_attempt(self) -> None:
        runtime = self.ctl.runtime
        with patch.object(runtime, "execute", wraps=runtime.execute) as execute:
            done = self.ctl.run(self.task.id)
        first, second = [call.args[1] for call in execute.call_args_list]
        self.assertEqual(
            (first.status, first.version, first.usage), (TaskStatus.RUNNING, 2, Usage())
        )
        self.assertEqual(
            (second.status, second.version, second.result),
            (TaskStatus.RUNNING, 6, "draft"),
        )
        self.assertEqual(done.result, "final")

    def test_custom_engine_receives_each_version(self) -> None:
        versions = []

        class RecordingEngine(TaskEngine):
            def transition(self, *args: Any, **kwargs: Any) -> Task:
                versions.append(kwargs["expected_version"])
                return super().transition(*args, **kwargs)

        self.ctl.engine = RecordingEngine(self.ctl.repo)
        done = self.ctl.run(self.task.id)
        self.assertEqual(versions, list(range(done.version)))
