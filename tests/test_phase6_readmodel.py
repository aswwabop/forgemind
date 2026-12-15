import json
import tempfile
import unittest
from dataclasses import FrozenInstanceError, asdict, replace
from pathlib import Path
from unittest.mock import patch

from forgemind.bootstrap import build_controller
from forgemind.core.errors import GatewayError
from forgemind.core.models import Task, TaskEvent
from forgemind.gateway.mock import MockGateway
from forgemind.readmodel import EventPage, InvalidCursor, ReadError, ReadService
from forgemind.scheduler import RetryPolicy, Scheduler
from forgemind.storage import SqliteTaskRepository

PRIVATE = "PRIVATE_SYNTHETIC_MARKER"


class ReadModelTests(unittest.TestCase):
    def setUp(self):
        self.repo = SqliteTaskRepository()
        self.addCleanup(self.repo.close)
        self.service = ReadService(self.repo)
        self.task = Task(prompt=PRIVATE)
        self.repo.create(self.task)

    def append(self, when, kind="task.assigned", payload=None):
        event = TaskEvent(
            task_id=self.task.id,
            type=kind,
            actor=PRIVATE,
            payload=payload or {},
            created_at=when,
        )
        self.repo.record_event(event)
        return event.id

    def test_created_task_has_empty_history_and_null_timers(self):
        task = self.service.get_task(self.task.id)
        self.assertEqual(
            json.loads(json.dumps(asdict(task))),
            dict(
                id=self.task.id, status="created", version=0, expert_id=None,
                attempts=0, revisions=0, input_tokens=0, output_tokens=0,
                deadline_at=None, retry_at=None,
            ),
        )
        self.assertEqual(self.service.get_events(task.id), EventPage(0, (), None))
        with self.assertRaises(FrozenInstanceError):
            task.version = 1

    def test_missing_resources(self):
        for query in (self.service.get_task, self.service.get_events, self.service.get_graph):
            with self.subTest(query=query), self.assertRaises(KeyError) as caught:
                query(PRIVATE)
            self.assertEqual(caught.exception.args, ("not_found",))
            self.assertIsNone(caught.exception.__context__)

    def test_repository_diagnostics_are_private(self):
        for method, query in (
            ("get", self.service.get_task),
            ("event_window", self.service.get_events),
            ("load_graph", self.service.get_graph),
        ):
            with self.subTest(method=method), patch.object(
                self.repo, method, side_effect=RuntimeError(PRIVATE)
            ):
                with self.assertRaisesRegex(ReadError, "^read_failed$") as caught:
                    query(self.task.id)
                self.assertIsNone(caught.exception.__context__)
                self.assertIsNone(caught.exception.__cause__)

    def test_insertion_order_across_pages(self):
        ids = [self.append(t) for t in (7.5, 7.5, 3, 1)]
        first = self.service.get_events(self.task.id, limit=2)
        self.assertIsNotNone(first.next_cursor)
        second = self.service.get_events(self.task.id, limit=2, cursor=first.next_cursor)
        self.assertIsNone(second.next_cursor)
        self.assertEqual([e.id for e in first.events + second.events], ids)
        self.assertEqual([e.created_at for e in second.events], [3, 1])

    def test_append_between_pages_updates_observed_version(self):
        ids = [self.append(7), self.append(7), self.append(4)]
        first = self.service.get_events(self.task.id, limit=2)
        event = TaskEvent(task_id=self.task.id, type="task.assigned", created_at=1)
        self.repo.commit(replace(self.task, version=1), event, expected_version=0)
        last = self.service.get_events(self.task.id, cursor=first.next_cursor, limit=2)
        self.assertEqual((first.task_version, last.task_version), (0, 1))
        self.assertEqual([e.id for e in first.events + last.events], ids + [event.id])
        self.assertIsNone(last.next_cursor)

    def test_cursor_must_belong_to_task(self):
        other = Task(prompt=PRIVATE)
        self.repo.create(other)
        event_id = self.append(1)
        self.append(2)
        cursor = self.service.get_events(self.task.id, limit=1).next_cursor
        self.assertNotIn(event_id, cursor)
        with self.assertRaises(InvalidCursor):
            self.service.get_events(other.id, cursor=cursor)
        for bad in (
            "", "1", event_id, cursor + "=", cursor + "!", cursor + "\n", 1, b"foo",
            "v1.", "v2." + cursor[3:], "v1.雪", "v1._w", "v1.A", "v1.bWlzc2luZw",
        ):
            with self.subTest(cursor=bad), self.assertRaisesRegex(InvalidCursor, "^invalid_cursor$"):
                self.service.get_events(self.task.id, cursor=bad)

    def test_page_boundaries(self):
        ids = [self.append(i) for i in range(201)]
        self.assertEqual(len(self.service.get_events(self.task.id).events), 50)
        first = self.service.get_events(self.task.id, limit=200)
        self.assertEqual([e.id for e in first.events], ids[:200])
        last = self.service.get_events(self.task.id, cursor=first.next_cursor)
        self.assertEqual([e.id for e in last.events], ids[200:])
        self.assertIsNone(last.next_cursor)
        for invalid in (0, -1, True, 1.0, "2", None, 201):
            with self.subTest(limit=invalid), self.assertRaises(ValueError):
                self.service.get_events(self.task.id, limit=invalid)

    def test_only_allowlisted_failures_have_codes(self):
        self.append(1, payload={"reason": "review rejected", "feedback": PRIVATE})
        for reason in ("review rejected", "review rejected " + PRIVATE, [PRIVATE], None):
            self.append(2, "task.failed", {"reason": reason, "error": PRIVATE})
        page = self.service.get_events(self.task.id)
        self.assertEqual(
            [e.reason_code for e in page.events],
            [None, "review_rejected", "unknown", "unknown", "unknown"],
        )
        self.assertNotIn(PRIVATE, json.dumps(asdict(page)))


class WorkflowReadTests(unittest.TestCase):
    def controller(self, script, **kwargs):
        muse = build_controller(gateway=MockGateway(script), **kwargs)
        self.addCleanup(muse.repo.close)
        return muse, ReadService(muse.repo)

    def assert_redacted(self, *snapshots):
        for value in snapshots:
            self.assertNotIn(PRIVATE, repr(value))
            self.assertNotIn(PRIVATE, json.dumps(asdict(value), allow_nan=False))

    def test_revision_keeps_usage_and_hides_both_drafts_feedback_and_summary(self):
        muse, service = self.controller([
            PRIVATE + " draft", "revision: " + PRIVATE, PRIVATE + " revised",
            "approved: " + PRIVATE, PRIVATE + " summary",
        ])
        task = muse.submit("design " + PRIVATE)
        before = service.get_task(task.id)
        result = muse.run(task.id)
        self.assertIn(PRIVATE, result.feedback)
        self.assertIn(PRIVATE, result.result)
        self.assertIn(PRIVATE, result.summary)
        muse.remember_result(task.id)
        snapshot = service.get_task(task.id)
        page = service.get_events(task.id)
        self.assertEqual(before.version, 0)
        self.assertEqual(snapshot.status, "completed")
        self.assertEqual(snapshot.expert_id, "architect")
        self.assertEqual((snapshot.attempts, snapshot.revisions), (2, 1))
        self.assertEqual(snapshot.input_tokens, result.usage.input_tokens)
        self.assertEqual(snapshot.output_tokens, result.usage.output_tokens)
        self.assertEqual(snapshot.version, page.task_version)
        self.assertEqual(page.task_version, 10)
        self.assertEqual([e.type for e in page.events], [
            "task.assigned", "task.running", "task.submitted", "task.reviewing",
            "task.assigned", "task.running", "task.submitted", "task.reviewing",
            "task.summarizing", "task.completed",
        ])
        self.assertTrue(all(e.reason_code is None for e in page.events))
        self.assert_redacted(before, snapshot, page)

    def test_rejection_keeps_saved_draft_private(self):
        muse, service = self.controller([PRIVATE + " draft", "rejected: " + PRIVATE])
        result = muse.run(muse.submit(PRIVATE).id)
        self.assertIn(PRIVATE, muse.repo.get(result.id).result)
        snapshot = service.get_task(result.id)
        page = service.get_events(result.id)
        self.assertEqual((snapshot.status, snapshot.version), ("failed", 5))
        self.assertEqual((snapshot.attempts, snapshot.revisions), (1, 0))
        self.assertEqual(page.task_version, snapshot.version)
        self.assertEqual(page.events[-1].type, "task.failed")
        self.assertEqual(page.events[-1].reason_code, "review_rejected")
        self.assert_redacted(snapshot, page)

    def test_scheduled_retry_has_persisted_wall_clock_timers(self):
        muse, service = self.controller([PRIVATE, "approved", PRIVATE], time_budget=60)
        now = 1_700_000_000.25
        scheduler = Scheduler(muse, retry=RetryPolicy(initial=5), clock=lambda: now)
        task = scheduler.submit("graph", {"node": PRIVATE})["node"]
        with patch.object(muse.gateway, "generate", side_effect=GatewayError(PRIVATE)):
            scheduler.run_ready("graph")
        delayed = service.get_task(task.id)
        self.assertEqual(delayed, service.get_graph("graph").nodes[0].task)
        self.assertEqual(delayed.status, "assigned")
        self.assertEqual(delayed.deadline_at, now + 60)
        self.assertEqual(delayed.retry_at, now + 5)
        self.assert_redacted(delayed, service.get_events(task.id))
        now += 5
        scheduler.run_ready("graph")
        completed = service.get_task(task.id)
        self.assertEqual(completed.status, "completed")
        self.assertEqual(completed.deadline_at, delayed.deadline_at)
        self.assertIsNone(completed.retry_at)
        self.assertEqual(delayed.retry_at, now)

    def test_terminal_graph_and_cursor_survive_reopen(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "graph.db"
            graph_id = "集計/α + β?"
            root, branch, end = "start/雪", "é/レビュー", "<join>&/完"
            muse = build_controller(path, gateway=MockGateway([
                PRIVATE, "approved", PRIVATE, PRIVATE, "rejected: " + PRIVATE,
            ]))
            try:
                service = ReadService(muse.repo)
                scheduler = Scheduler(muse)
                scheduler.submit(
                    graph_id, {name: PRIVATE for name in (root, branch, end)},
                    {branch: [root], end: [branch, root]},
                )
                initial = service.get_graph(graph_id)
                scheduler.run(graph_id)
                terminal = service.get_graph(graph_id)
                nodes = {n.name: n for n in terminal.nodes}
                self.assertEqual(terminal.graph_id, graph_id)
                self.assertEqual(list(nodes), sorted((root, branch, end)))
                self.assertEqual(nodes[root].parents, ())
                self.assertEqual(nodes[branch].parents, (root,))
                self.assertEqual(nodes[end].parents, tuple(sorted([branch, root])))
                self.assertTrue(all(n.task.version == 0 for n in initial.nodes))
                self.assertEqual(nodes[root].task.status, "completed")
                self.assertEqual(nodes[branch].task.status, "failed")
                self.assertEqual(nodes[end].task.status, "cancelled")
                branch_id = nodes[branch].task.id
                first = service.get_events(branch_id, limit=2)
                self.assertIsNotNone(first.next_cursor)
                tail = service.get_events(branch_id, cursor=first.next_cursor)
                self.assertEqual(tail.events[-1].reason_code, "review_rejected")
                self.assert_redacted(initial, terminal, first, tail)
            finally:
                muse.repo.close()
            repo = SqliteTaskRepository(path)
            try:
                reopened = ReadService(repo)
                self.assertEqual(reopened.get_graph(graph_id), terminal)
                for node in terminal.nodes:
                    self.assertEqual(reopened.get_task(node.task.id), node.task)
                self.assertEqual(reopened.get_events(branch_id, limit=2), first)
                self.assertEqual(reopened.get_events(branch_id, cursor=first.next_cursor), tail)
            finally:
                repo.close()
