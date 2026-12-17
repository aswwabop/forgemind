import random
import sqlite3
import threading
import unittest
from graphlib import CycleError
from unittest.mock import patch

from forgemind.bootstrap import build_controller
from forgemind.client import Client
from forgemind.core.errors import InvalidTransition
from forgemind.core.models import ExpertSpec, Task, TaskStatus as S
from forgemind.events import EventBus
from forgemind.gateway import MockGateway
from forgemind.runtime import ExpertRegistry
from forgemind.readmodel import ReadService
from forgemind.scheduler import Scheduler, TaskGraph
from forgemind.service import _query


class GraphTests(unittest.TestCase):
    def setUp(self):
        self.bus = EventBus()
        self.muse = build_controller(event_bus=self.bus)
        self.addCleanup(self.muse.repo.close)
        self.scheduler = Scheduler(self.muse, max_workers=2)

    def test_nul_graph_id_rejected_before_any_persistence(self):
        repo = self.muse.repo
        for graph_id in ("graph\x00A", "graph\ud800", "graph\udfff"):
            with (
                self.subTest(graph_id=repr(graph_id)),
                patch.object(repo, "create_graph", wraps=repo.create_graph) as create,
                patch.object(self.muse, "new_task", wraps=self.muse.new_task) as new,
            ):
                with self.assertRaises(ValueError):
                    self.scheduler.submit(graph_id, {"a": "code"})
                create.assert_not_called()
                new.assert_not_called()
                for table in ("graphs", "tasks", "graph_nodes", "task_events"):
                    self.assertEqual(repo._conn.execute(
                        f"SELECT count(*) FROM {table}").fetchone()[0], 0)

    def test_unicode_graph_and_node_names_round_trip_through_client(self):
        graph_id = "图/Ωμέγα 雪?+#%"
        tasks = self.scheduler.submit(graph_id, {"起点🌱": "code", "终点": "test"},
                                      {"终点": ["起点🌱"]})
        reads = ReadService(self.muse.repo)

        def transport(target, *, timeout):
            return 200, _query(reads, target)

        snapshot = Client(transport).get_graph(graph_id)
        self.assertEqual(snapshot, reads.get_graph(graph_id))
        self.assertEqual(snapshot.graph_id, graph_id)
        self.assertEqual({node.name for node in snapshot.nodes}, set(tasks))
        self.assertEqual(self.muse.repo.load_graph(graph_id)[0], tasks)

    def test_invalid_plans_create_nothing(self):
        for deps in (
            {"a": ["a"]},
            {"a": ["b"], "b": ["a"]},
            {"a": ["missing"]},
            {"z": []},
            {"a": "b"},
            {"a": ["b", "b"]},
            {"b": None},
        ):
            with self.subTest(deps=deps), self.assertRaises(ValueError):
                self.scheduler.submit("g", {"a": "a", "b": "b"}, deps)
        for prompts in ({}, {" ": "x"}, {"x": "x", "y": "  "},
                        {"a\x00b": "x"}, {"a\ud800": "x"}, {"a\udfff": "x"}):
            with self.assertRaises(ValueError):
                self.scheduler.submit("g", prompts)
        with self.assertRaises(KeyError):
            self.scheduler.run("g")
        self.assertEqual(
            self.muse.repo._conn.execute("SELECT count(*) FROM tasks").fetchone()[0], 0
        )
        for parents in (["a\x00b"], ["a\ud800"], ["a\udfff"]):
            with self.subTest(parents=repr(parents)), self.assertRaises(ValueError):
                TaskGraph({"a": parents})

    def test_long_chain_and_cycle(self):
        deps = {str(i): [str(i - 1)] if i else [] for i in range(3000)}
        self.assertEqual(TaskGraph(deps).order, tuple(deps))
        deps["0"] = ["2999"]
        with self.assertRaises(CycleError):
            TaskGraph(deps)

    def test_permutations_and_join(self):
        rng = random.Random(345)
        names = list("abcd")
        for _ in range(30):
            rng.shuffle(names)
            graph = TaskGraph({n: ["b", "a"] if n == "d" else [] for n in names})
            tasks = {n: Task(n) for n in names}
            self.assertEqual(graph.ready(tasks, 0), list("abc"))
            tasks["b"].status = S.COMPLETED
            tasks["a"].status = S.SUMMARIZING
            self.assertEqual(graph.ready(tasks, 0), list("ac"))
            tasks["a"].status = S.COMPLETED
            self.assertEqual(graph.ready(tasks, 0), list("cd"))

    def test_atomic_submit_and_duplicate_id(self):
        repo = self.muse.repo
        with patch.object(self.muse, "new_task", return_value=Task("x")):
            with self.assertRaises(sqlite3.IntegrityError):
                self.scheduler.submit("g", {"a": "one", "b": "two"})
        tasks = self.scheduler.submit("g", {"a": "original"})
        with self.assertRaises(sqlite3.IntegrityError):
            self.scheduler.submit("g", {"z": "replacement"})
        self.assertEqual(repo.load_graph("g")[0], tasks)
        self.assertEqual(
            repo._conn.execute("SELECT count(*) FROM tasks").fetchone()[0], 1
        )

    def test_no_single_task_bypass(self):
        tasks = self.scheduler.submit("g", {"a": "one", "b": "two"}, {"b": ["a"]})
        with self.assertRaises(InvalidTransition):
            self.muse.run(tasks["b"].id)

    def test_parallel_diamond(self):
        barrier = threading.Barrier(2, timeout=5)
        observed = []
        work = self.muse.runtime.execute

        def execute(expert, task):
            observed.append(task.prompt)
            if task.prompt in ("code", "audit"):
                barrier.wait()
            return work(expert, task)

        self.scheduler.submit(
            "g",
            {x: x for x in ("design", "audit", "code", "test")},
            {"code": ["design"], "audit": ["design"], "test": ["audit", "code"]},
        )
        with patch.object(self.muse.runtime, "execute", execute):
            tasks = self.scheduler.run("g")
        self.assertEqual(observed[0], "design")
        self.assertEqual(observed[-1], "test")
        self.assertEqual(
            {t.expert_id for t in tasks.values()},
            {"architect", "security", "developer", "tester"},
        )
        self.assertTrue(all(t.status == S.COMPLETED for t in tasks.values()))
        self.assertEqual(self.scheduler.run("g"), tasks)
        self.assertEqual(len(self.muse.gateway.calls), 12)

    def test_wave_bound_and_order(self):
        seen = []
        barrier = threading.Barrier(2, timeout=5)
        execute = self.muse.runtime.execute

        def observe(expert, task):
            seen.append(task.prompt)
            barrier.wait()
            return execute(expert, task)

        self.scheduler.submit("g", {n: n for n in "fdcbea"})
        with patch.object(self.muse.runtime, "execute", observe):
            self.scheduler.run("g")
        self.assertEqual(
            [sorted(seen[i : i + 2]) for i in range(0, 6, 2)],
            [list("ab"), list("cd"), list("ef")],
        )

    def test_rejected_branch_cancels_descendants(self):
        self.muse.gateway.script.extend(
            ["draft", "REJECTED", "separate", "APPROVED", "summary"]
        )
        scheduler = Scheduler(self.muse, max_workers=1)
        scheduler.submit("g", {n: n for n in "abcd"}, {"b": ["a"], "c": ["b", "d"]})
        tasks = scheduler.run("g")
        self.assertEqual(
            [tasks[n].status for n in "abcd"],
            [S.FAILED, S.CANCELLED, S.CANCELLED, S.COMPLETED],
        )
        self.assertEqual(tasks["c"].attempts, 0)
        self.assertEqual(
            self.muse.repo.events(tasks["c"].id)[0]["payload"], {"blocked_by": "b"}
        )

    def test_cancel_during_work(self):
        self.scheduler.submit("g", {"a": "a", "b": "b"}, {"b": ["a"]})
        execute = self.muse.runtime.execute

        def cancel(expert, task):
            self.muse.engine.transition(task.id, S.CANCELLED)
            return execute(expert, task)

        with patch.object(self.muse.runtime, "execute", cancel):
            tasks = self.scheduler.run("g")
        self.assertTrue(all(t.status == S.CANCELLED for t in tasks.values()))
        self.assertIsNone(tasks["a"].result)

    def test_revalidate_storage(self):
        self.scheduler.submit("g", {"a": "a"})
        with self.muse.repo._conn as db:
            db.execute("UPDATE graph_nodes SET parents=?", ('["a"]',))
        with self.assertRaises(CycleError):
            self.scheduler.run("g")
        self.assertFalse(self.muse.gateway.calls)

    def test_identity_and_capacity(self):
        for value in (True, 0, -1, 1.5):
            with self.assertRaises(ValueError):
                Scheduler(self.muse, max_workers=value)
        for ids in (["x", "x"], [" "]):
            with self.assertRaises(ValueError):
                ExpertRegistry(ExpertSpec(i, "role") for i in ids)
        self.muse.gateway = MockGateway(["APPROVED"])
        with patch.object(
            self.muse.registry,
            "reviewer",
            return_value=self.muse.registry.get("developer"),
        ):
            task = self.muse.run(self.muse.submit("code").id)
        self.assertEqual(task.status, S.FAILED)
        self.assertFalse(self.muse.gateway.calls)

    def test_chain_loads_graph_once(self):
        prompts = {str(i): "code" for i in range(120)}
        parents = {str(i): [str(i - 1)] for i in range(1, 120)}
        self.scheduler.submit("chain", prompts, parents)
        repo = self.muse.repo
        with patch.object(repo, "load_graph", wraps=repo.load_graph) as load:
            done = self.scheduler.run("chain")
        load.assert_called_once_with("chain")
        self.assertTrue(all(t.status == S.COMPLETED for t in done.values()))

    def test_newly_unblocked_node_competes_with_queued_roots(self):
        scheduler = Scheduler(self.muse, max_workers=1)
        tasks = scheduler.submit(
            "g", {"z": "audit", "b": "code", "a": "test"}, {"a": ["b"]}
        )
        seen = []
        self.bus.subscribe("task.completed", lambda event: seen.append(event.task_id))
        scheduler.run("g")
        self.assertEqual(seen, [tasks[n].id for n in "baz"])
