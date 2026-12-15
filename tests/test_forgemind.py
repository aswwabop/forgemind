import sys
import unittest

sys.path.insert(0, "src")
from forgemind.bootstrap import build_controller
from forgemind.core.errors import ConcurrencyError, InvalidTransition
from forgemind.core.models import Task, TaskStatus
from forgemind.gateway import MockGateway
from forgemind.storage import SqliteTaskRepository
from forgemind.tasks import TaskEngine


class LoopTest(unittest.TestCase):
    def test_full_loop_completes(self) -> None:
        ctl = build_controller()
        task = ctl.run(ctl.submit("implement a hello world CLI").id)
        self.assertEqual(task.status, TaskStatus.COMPLETED)
        self.assertEqual(task.expert_id, "developer")
        self.assertTrue(task.summary)
        self.assertGreater(task.usage.total, 0)

    def test_events_recorded(self) -> None:
        ctl = build_controller()
        task = ctl.run(ctl.submit("design a cache").id)
        types = [e["type"] for e in ctl.repo.events(task.id)]
        self.assertEqual(types[0], "task.assigned")
        self.assertEqual(types[-1], "task.completed")

    def test_revision_loop_then_approve(self) -> None:
        gw = MockGateway(
            script=[
                "draft v1",
                "REVISION: add tests",
                "draft v2",
                "APPROVED: good",
                "Summary: done",
            ]
        )
        ctl = build_controller(gateway=gw)
        task = ctl.run(ctl.submit("implement feature").id)
        self.assertEqual(task.status, TaskStatus.COMPLETED)
        self.assertEqual(task.revisions, 1)

    def test_revision_budget_exhausted_fails(self) -> None:
        gw = MockGateway(
            script=["v1", "REVISION: no", "v2", "REVISION: no", "v3", "REVISION: no"]
        )
        ctl = build_controller(gateway=gw, max_revisions=1)
        task = ctl.run(ctl.submit("implement feature").id)
        self.assertEqual(task.status, TaskStatus.FAILED)


class EngineTest(unittest.TestCase):
    def test_illegal_transition(self) -> None:
        repo = SqliteTaskRepository()
        eng = TaskEngine(repo)
        t = Task(prompt="x")
        repo.create(t)
        with self.assertRaises(InvalidTransition):
            eng.transition(t.id, TaskStatus.COMPLETED)

    def test_terminal_immutable(self) -> None:
        repo = SqliteTaskRepository()
        eng = TaskEngine(repo)
        t = Task(prompt="x")
        repo.create(t)
        eng.transition(t.id, TaskStatus.CANCELLED)
        with self.assertRaises(InvalidTransition):
            eng.transition(t.id, TaskStatus.ASSIGNED)

    def test_optimistic_concurrency(self) -> None:
        repo = SqliteTaskRepository()
        t = Task(prompt="x")
        repo.create(t)
        stale = repo.get(t.id)
        eng = TaskEngine(repo)
        eng.transition(t.id, TaskStatus.ASSIGNED)
        from forgemind.core.models import TaskEvent

        stale.version = 99
        with self.assertRaises(ConcurrencyError):
            repo.commit(stale, TaskEvent(task_id=t.id, type="x"), expected_version=0)


class RoutingTest(unittest.TestCase):
    def test_routes_by_capability(self) -> None:
        ctl = build_controller()
        self.assertEqual(ctl.registry.route("audit security risks").id, "security")
        self.assertEqual(
            ctl.registry.route("research and compare options").id, "researcher"
        )
        self.assertNotEqual(ctl.registry.route("review this").id, "reviewer")


if __name__ == "__main__":
    unittest.main()
