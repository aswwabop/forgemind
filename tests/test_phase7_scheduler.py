import inspect
import tempfile
import threading
import unittest
from dataclasses import FrozenInstanceError, replace
from pathlib import Path
from unittest.mock import patch

from forgemind.bootstrap import build_controller
from forgemind.core.errors import GatewayError
from forgemind.core.models import AgentResult, ExecutionPolicy, ExpertSpec, ManagedGraphLimits, TaskStatus as S, Usage
from forgemind.events import EventBus
from forgemind.gateway import MockGateway
from forgemind.muse import MuseController
from forgemind.runtime import ExpertRegistry
from forgemind.scheduler import RetryPolicy, Scheduler


class Phase7SchedulerTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "schedule.sqlite"
        self.now = 100.0
        self.sleeps = []
        self.bus = EventBus()
        self.muse = self.controller()
        self.muse.repo.migrate()

    def controller(self, **kwargs):
        muse = build_controller(self.path, event_bus=self.bus, **kwargs)
        self.addCleanup(muse.repo.close)
        return muse

    def sleep(self, delay):
        self.sleeps.append(delay)
        self.now += delay

    def scheduler(self, muse=None, **kwargs):
        return Scheduler(
            self.muse if muse is None else muse, execution=ExecutionPolicy(),
            clock=lambda: self.now, sleep=self.sleep, **{"max_workers": 1, **kwargs},
        )

    def change_registry(self, muse):
        muse.registry = ExpertRegistry([
            ExpertSpec("developer", "Other", ["design"], "changed worker", "changed"),
            ExpertSpec("reviewer", "Other", [], "changed reviewer", "changed"),
        ])

    def call_stages(self, gateway=None):
        calls = self.muse.gateway.calls if gateway is None else gateway.calls
        stages = []
        for call in calls:
            if "summar" in call.system.lower():
                stage = "summary"
            elif "reviewer expert" in call.system.lower():
                stage = "review"
            else:
                stage = "worker"
            name = call.prompt.split("\n", 1)[0]
            if stage != "worker":
                name = name.removeprefix("Task: ")
            stages.append((name, stage))
        return stages

    def checkpoint(self, task, status, *, muse=None, attempts=1, revisions=0,
                   retry_at=None, deadline_at=700, usage=None):
        muse = self.muse if muse is None else muse
        if status is S.CREATED:
            return task
        task = muse._advance(task, S.ASSIGNED, expert_id="developer",
            deadline_at=deadline_at, usage=Usage() if usage is None else usage,
            attempts=attempts if status is S.ASSIGNED else 0,
            revisions=revisions if status is S.ASSIGNED else 0, retry_at=retry_at)
        if status is S.ASSIGNED:
            return task
        task = muse._advance(task, S.RUNNING, attempts=attempts, revisions=revisions)
        for stage, changes in ((S.SUBMITTED, {"result": "draft"}),
                               (S.REVIEWING, {}), (S.SUMMARIZING, {})):
            if task.status is status:
                break
            task = muse._advance(task, stage, **changes)
        return task

    def test_zero_call_local_failures_commit_terminal_progress(self):
        cases = (
            ("created-time", S.CREATED, {}, {}, [1600], "time budget exhausted"),
            ("assigned-time", S.ASSIGNED, {"attempts": 0}, {}, [1600], "time budget exhausted"),
            ("assigned-attempts", S.ASSIGNED, {"attempts": 2, "retry_at": 100}, {},
             [1000], "draft budget exhausted"),
            ("assigned-revisions", S.ASSIGNED, {"revisions": 1}, {"max_revisions": 0},
             [1000], "draft budget exhausted"),
            ("running-time", S.ASSIGNED, {"attempts": 0}, {}, [1000, 1600], "time budget exhausted"),
            ("interrupted-last-attempt", S.RUNNING, {"attempts": 2}, {}, [], "worker interrupted"),
            ("submitted-time", S.SUBMITTED, {}, {}, [1600], "time budget exhausted"),
            ("reviewing-time", S.REVIEWING, {}, {}, [1600], "time budget exhausted"),
            ("summary-time", S.SUMMARIZING, {}, {}, [1600], "time budget exhausted"),
            ("entry-tokens", S.SUMMARIZING, {"usage": Usage(1, 2)},
             {"token_budget": 3}, [], "token budget exhausted"),
        )
        for graph_id, status, checkpoint, limits, times, reason in cases:
            with self.subTest(case=graph_id):
                muse = self.controller(**limits)
                scheduler = self.scheduler(muse, retry=RetryPolicy(0))
                task = scheduler.submit(graph_id, {"a": "a"})["a"]
                task = self.checkpoint(task, status, muse=muse, **checkpoint)
                version = task.version
                with (patch("forgemind.scheduler.time.monotonic", return_value=1000),
                      patch("forgemind.muse.controller.monotonic", side_effect=times),
                      patch.object(muse, "_drive", wraps=muse._drive) as drive):
                    failed = scheduler.run_ready(graph_id)["a"]
                self.assertEqual(drive.call_count, 1)
                self.assertEqual((failed.status, failed.retry_at), (S.FAILED, None))
                self.assertGreater(failed.version, version)
                self.assertEqual(muse.repo.events(task.id)[-1]["payload"], {"reason": reason})
                self.assertFalse(muse.gateway.calls)
                self.assertEqual([(s.ready_seq, s.generation)
                    for s in muse.repo.get_node_schedules(graph_id)], [(None, 1)])
        self.assertFalse(self.sleeps)

    def test_local_self_review_failure_is_terminal_without_call(self):
        scheduler = self.scheduler()
        task = scheduler.submit("g", {"a": "a"})["a"]
        self.checkpoint(task, S.SUBMITTED)
        with patch("forgemind.runtime.registry.FrozenRegistry.reviewer",
                   return_value=self.muse.registry.get("developer")):
            failed = scheduler.run_ready("g")["a"]
        self.assertEqual((failed.status, failed.attempts), (S.FAILED, 1))
        self.assertEqual(self.muse.repo.events(task.id)[-1]["payload"],
                         {"reason": "review gateway error"})
        self.assertFalse(self.muse.gateway.calls)
        self.assertIsNone(self.muse.repo.get_node_schedules("g")[0].ready_seq)

    def test_gateway_errors_and_invalid_replies_are_bounded_quanta(self):
        cases = (
            ("worker-retry", ["ignored", "draft", "APPROVED", "summary"], {1}, {}, None, 2, 0),
            ("worker-exhaustion", ["ignored"] * 3, {1, 2, 3}, {"max_attempts": 3},
             "expert gateway error", 3, 0),
            ("review-error", ["draft", "ignored"], {2}, {}, "review gateway error", 1, 0),
            ("summary-error", ["draft", "APPROVED", "ignored"], {3}, {}, "summary gateway error", 1, 0),
            ("invalid-worker", ["mutable reply"], set(), {}, "invalid worker result", 1, 0),
            ("invalid-review", ["draft", "mutable reply"], set(), {}, "review gateway error", 1, 0),
            ("invalid-summary", ["draft", "APPROVED", "mutable reply"], set(), {}, "summary gateway error", 1, 0),
            ("invalid-adapter-replies", [None, None], set(), {}, "expert gateway error", 2, 0),
            ("rejected", ["draft", "REJECTED"], set(), {}, "review rejected", 1, 0),
            ("revision-limit", ["draft", "REVISION: fix"], set(), {"max_revisions": 0},
             "revision budget exhausted", 1, 0),
            ("retry-after-revision", ["ignored", "draft", "REVISION: fix", "ignored"], {1, 4}, {},
             "expert gateway error", 3, 1),
        )
        for graph_id, replies, errors, limits, reason, attempts, revisions in cases:
            with self.subTest(case=graph_id):
                gateway = MockGateway(replies)
                generate = gateway.generate
                muse = self.controller(gateway=gateway, **limits)
                scheduler = self.scheduler(muse, retry=RetryPolicy(0))
                scheduler.submit(graph_id, {"a": "a"})
                drive = muse._drive
                quanta = []

                def respond(request):
                    response = generate(request)
                    if len(gateway.calls) in errors:
                        raise GatewayError("offline")
                    if response.text == "mutable reply":
                        # Revalidate even replies mutated after construction.
                        response.text = ""
                    return response

                def observe(task, *args, **kwargs):
                    self.assertLess(len(quanta), 8, "non-progressing dispatch loop")
                    before, version = len(gateway.calls), task.version
                    result = drive(task, *args, **kwargs)
                    quanta.append(len(gateway.calls) - before)
                    self.assertEqual(quanta[-1], 1)
                    self.assertGreater(result.version, version)
                    return result

                with patch.object(gateway, "generate", respond), patch.object(muse, "_drive", observe):
                    task = scheduler.run_ready(graph_id)["a"]
                self.assertEqual(len(gateway.calls), len(replies))
                self.assertEqual((task.status, task.attempts, task.revisions, task.retry_at),
                                 (S.COMPLETED if reason is None else S.FAILED, attempts, revisions, None))
                if reason is not None:
                    self.assertEqual(muse.repo.events(task.id)[-1]["payload"], {"reason": reason})
                self.assertEqual(scheduler.inspect(graph_id).next_ready_seq, len(quanta))
                self.assertIsNone(muse.repo.get_node_schedules(graph_id)[0].ready_seq)
        self.assertFalse(self.sleeps)

    def test_custom_runtime_zero_call_result_makes_progress_or_fails(self):
        for valid in (False, True):
            with self.subTest(valid=valid):
                muse = self.controller()
                scheduler = self.scheduler(muse)
                scheduler.submit(str(valid), {"a": "a"})

                def execute(expert, task):
                    return AgentResult(task.id, expert.id, "draft", Usage()) if valid else object()

                with patch.object(muse.runtime, "execute", execute):
                    task = scheduler.run_ready(str(valid))["a"]
                self.assertEqual((task.status, task.attempts), (S.COMPLETED if valid else S.FAILED, 1))
                self.assertEqual(len(muse.gateway.calls), 2 if valid else 0)
                self.assertEqual(scheduler.inspect(str(valid)).next_ready_seq, 3 if valid else 1)
                self.assertIsNone(muse.repo.get_node_schedules(str(valid))[0].ready_seq)

    def test_single_request_quanta_interleave_independent_roots(self):
        scheduler = self.scheduler()
        scheduler.submit("g", {"a": "a", "b": "b"})
        drive = self.muse._drive
        quanta = []

        def observe(task, *args, **kwargs):
            self.assertTrue(kwargs["single_request"])
            before = len(self.muse.gateway.calls)
            version = task.version
            result = drive(task, *args, **kwargs)
            calls = len(self.muse.gateway.calls) - before
            self.assertLessEqual(calls, 1)
            self.assertTrue(calls or result.version > version or result.status.terminal
                            or result.retry_at is not None)
            quanta.append(calls)
            return result

        with patch.object(self.muse, "_drive", observe):
            tasks = scheduler.run_ready("g")
        self.assertEqual(self.call_stages(), [(name, stage)
            for stage in ("worker", "review", "summary") for name in "ab"])
        self.assertEqual(quanta, [1] * 6)
        self.assertTrue(all(t.status is S.COMPLETED for t in tasks.values()))
        self.assertEqual(scheduler.inspect("g").next_ready_seq, 6)
        self.assertEqual([(s.ready_seq, s.generation) for s in self.muse.repo.get_node_schedules("g")],
                         [(None, 3), (None, 3)])
        self.assertFalse(self.sleeps)

    def test_wave_retirement_and_requeue_survive_crash_atomically(self):
        scheduler = self.scheduler(max_workers=2)
        scheduler.submit("g", {name: name for name in "abz"})
        repo = self.muse.repo
        # Use a durable order different from names, as retries/revisions can do.
        repo.queue_nodes("g", clear="abz", enqueue="zab")
        queue = repo.queue_nodes

        def crash_after_retirement(graph_id, **kwargs):
            result = queue(graph_id, **kwargs)
            if kwargs.get("consumed"):
                raise OSError("crash after durable wave update")
            return result

        with patch.object(repo, "queue_nodes", crash_after_retirement), self.assertRaises(OSError):
            scheduler.run_ready("g")
        self.assertEqual({s.name: s.ready_seq for s in repo.get_node_schedules("g")},
                         {"a": 7, "b": 5, "z": 6})
        self.assertEqual(scheduler.inspect("g").next_ready_seq, 8)
        self.assertEqual(sorted(self.call_stages()), [("a", "worker"), ("z", "worker")])
        repo.close()
        recovered = self.controller()
        tasks = self.scheduler(recovered).run_ready("g")
        self.assertEqual(self.call_stages(recovered.gateway), [("b", "worker"),
            ("z", "review"), ("a", "review"), ("b", "review"),
            ("z", "summary"), ("a", "summary"), ("b", "summary")])
        self.assertTrue(all(task.status is S.COMPLETED for task in tasks.values()))
        self.assertEqual(self.scheduler(recovered).inspect("g").next_ready_seq, 12)
        self.assertEqual([(s.ready_seq, s.generation) for s in recovered.repo.get_node_schedules("g")],
                         [(None, 3)] * 3)

    def test_multiworker_quanta_requeue_by_ticket_despite_reverse_completion(self):
        scheduler = self.scheduler(max_workers=2)
        scheduler.submit("g", {name: name for name in "ab"})
        drive = self.muse._drive
        barrier = threading.Barrier(2, timeout=5)
        finished_b = {status: threading.Event()
                      for status in (S.CREATED, S.SUBMITTED, S.SUMMARIZING)}
        finished = []
        tickets = {}

        def observe(task, *args, **kwargs):
            name, status = task.prompt, task.status
            tickets[name, status] = next(s.ready_seq
                for s in self.muse.repo.get_node_schedules("g") if s.name == name)
            before = self.call_stages().count((name, {S.CREATED: "worker",
                S.SUBMITTED: "review", S.SUMMARIZING: "summary"}[status]))
            barrier.wait()
            result = drive(task, *args, **kwargs)
            if name == "a":
                self.assertTrue(finished_b[status].wait(5))
            finished.append((name, status))
            if name == "b":
                finished_b[status].set()
            self.assertEqual(sum(node == name for node, _ in self.call_stages()),
                             {S.CREATED: 1, S.SUBMITTED: 2, S.SUMMARIZING: 3}[status])
            self.assertEqual(before, 0)
            return result

        with patch.object(self.muse, "_drive", observe):
            tasks = scheduler.run_ready("g")
        statuses = (S.CREATED, S.SUBMITTED, S.SUMMARIZING)
        self.assertEqual(finished, [(name, status) for status in statuses for name in "ba"])
        self.assertEqual([tickets[name, status] for status in statuses for name in "ab"], list(range(6)))
        calls = self.call_stages()
        self.assertEqual([sorted(calls[i:i+2]) for i in range(0, 6, 2)],
            [[(name, stage) for name in "ab"] for stage in ("worker", "review", "summary")])
        self.assertTrue(all(task.status is S.COMPLETED for task in tasks.values()))
        self.assertEqual(scheduler.inspect("g").next_ready_seq, 6)

    def test_new_child_follows_same_wave_continuation_and_older_ticket(self):
        scheduler = self.scheduler(max_workers=2)
        tasks = scheduler.submit("g", {name: name for name in "abxz"}, {"x": ["a"]})
        self.checkpoint(tasks["a"], S.SUMMARIZING)
        queue = self.muse.repo.queue_nodes

        def stop_after_wave(graph_id, **kwargs):
            result = queue(graph_id, **kwargs)
            if kwargs.get("consumed"):
                raise OSError("between waves")
            return result

        with patch.object(self.muse.repo, "queue_nodes", stop_after_wave), self.assertRaises(OSError):
            scheduler.run_ready("g")
        self.assertEqual(sorted(self.call_stages()), [("a", "summary"), ("b", "worker")])
        self.assertEqual({s.name: s.ready_seq for s in self.muse.repo.get_node_schedules("g")},
                         {"a": None, "b": 3, "x": 4, "z": 2})
        self.muse.repo.close()
        recovered = self.controller()
        done = self.scheduler(recovered).run_ready("g")
        self.assertEqual(self.call_stages(recovered.gateway), [("z", "worker"),
            ("b", "review"), ("x", "worker"), ("z", "review"),
            ("b", "summary"), ("x", "review"), ("z", "summary"), ("x", "summary")])
        self.assertTrue(all(task.status is S.COMPLETED for task in done.values()))
        self.assertEqual(self.scheduler(recovered).inspect("g").next_ready_seq, 10)

    def test_due_retry_follows_queued_tickets_and_wave_continuation(self):
        scheduler = self.scheduler(retry=RetryPolicy(5))
        scheduler.submit("g", {name: name for name in "abz"})
        gateway = self.muse.gateway
        generate, drive = gateway.generate, self.muse._drive
        tickets = []

        def fail_first(request):
            response = generate(request)
            if len(gateway.calls) == 1:
                raise GatewayError("offline")
            return response

        def observe(task, *args, **kwargs):
            tickets.append((task.prompt, next(s.ready_seq
                for s in self.muse.repo.get_node_schedules("g") if s.name == task.prompt)))
            result = drive(task, *args, **kwargs)
            if task.prompt == "b" and result.status is S.SUBMITTED:
                self.now = 105
            return result

        with patch.object(gateway, "generate", fail_first), patch.object(self.muse, "_drive", observe):
            tasks = scheduler.run_ready("g")
        self.assertEqual(tickets, list(zip("abzbazbaza", range(10))))
        self.assertEqual(self.call_stages(), [("a", "worker"), ("b", "worker"),
            ("z", "worker"), ("b", "review"), ("a", "worker"),
            ("z", "review"), ("b", "summary"), ("a", "review"),
            ("z", "summary"), ("a", "summary")])
        self.assertTrue(all(task.status is S.COMPLETED for task in tasks.values()))
        self.assertEqual((tasks["a"].attempts, scheduler.inspect("g").next_ready_seq), (2, 10))
        self.assertFalse(self.sleeps)

    def test_revision_worker_rejoins_tail_after_other_roots_review(self):
        self.muse.gateway.script.extend(["a draft", "b draft", "REVISION: fix",
                                        "APPROVED", "a revised", "b summary",
                                        "APPROVED", "a summary"])
        scheduler = self.scheduler()
        scheduler.submit("g", {"a": "a", "b": "b"})
        tasks = scheduler.run_ready("g")
        self.assertEqual(self.call_stages(), [("a", "worker"), ("b", "worker"),
            ("a", "review"), ("b", "review"), ("a", "worker"),
            ("b", "summary"), ("a", "review"), ("a", "summary")])
        self.assertIn("REVISION: fix", self.muse.gateway.calls[4].prompt)
        self.assertEqual((tasks["a"].status, tasks["a"].attempts, tasks["a"].revisions),
                         (S.COMPLETED, 2, 1))
        self.assertEqual((tasks["a"].result, tasks["a"].summary), ("a revised", "a summary"))
        self.assertEqual(scheduler.inspect("g").next_ready_seq, 8)

    def test_running_recovery_yields_with_observable_progress_and_no_call(self):
        scheduler = self.scheduler(retry=RetryPolicy(0))
        task = scheduler.submit("g", {"a": "a", "b": "b"})["a"]
        task = self.muse._advance(task, S.ASSIGNED, expert_id="developer", deadline_at=700)
        self.muse._advance(task, S.RUNNING, attempts=1)
        drive = self.muse._drive
        quanta = []

        def observe(task, *args, **kwargs):
            before = len(self.muse.gateway.calls)
            status, version = task.status, task.version
            result = drive(task, *args, **kwargs)
            quanta.append((status, result.status, len(self.muse.gateway.calls) - before))
            self.assertGreater(result.version, version)
            return result

        with patch.object(self.muse, "_drive", observe):
            tasks = scheduler.run_ready("g")
        self.assertEqual(quanta[0], (S.RUNNING, S.ASSIGNED, 0))
        self.assertEqual(self.call_stages(), [(name, stage)
            for stage in ("worker", "review", "summary") for name in "ba"])
        self.assertEqual((tasks["a"].status, tasks["a"].attempts), (S.COMPLETED, 2))
        self.assertEqual(scheduler.inspect("g").next_ready_seq, 7)
        self.assertEqual([s.generation for s in self.muse.repo.get_node_schedules("g")], [4, 3])
        self.assertFalse(self.sleeps)

    def test_managed_token_boundaries_including_zero_call_failure(self):
        for limit, calls in ((0, 0), (3, 1), (6, 2), (8, 3), (9, 3)):
            with self.subTest(limit=limit):
                gateway = MockGateway(["draft", "APPROVED", "summary"])
                generate = gateway.generate
                muse = self.controller(gateway=gateway, token_budget=limit)
                scheduler = self.scheduler(muse)
                graph_id = f"budget-{limit}"
                scheduler.submit(graph_id, {"a": "a"})

                def fixed_usage(request):
                    return replace(generate(request), usage=Usage(1, 2))

                with patch.object(gateway, "generate", fixed_usage):
                    task = scheduler.run_ready(graph_id)["a"]
                self.assertEqual(len(gateway.calls), calls)
                self.assertEqual(task.usage.total, calls * 3)
                self.assertEqual(task.status, S.COMPLETED if limit == 9 else S.FAILED)
                self.assertEqual(scheduler.inspect(graph_id).next_ready_seq, max(1, calls))
                self.assertIsNone(muse.repo.get_node_schedules(graph_id)[0].ready_seq)
        self.assertFalse(self.sleeps)

    def test_deadline_between_quanta_stops_before_next_request(self):
        for stop_after in (S.SUBMITTED, S.SUMMARIZING):
            with self.subTest(stop_after=stop_after):
                muse = self.controller(time_budget=3)
                scheduler = self.scheduler(muse)
                scheduler.submit(stop_after.value, {"a": "a"})
                drive = muse._drive
                started = self.now

                def expire(task, *args, **kwargs):
                    result = drive(task, *args, **kwargs)
                    if result.status is stop_after:
                        self.now = started + 3
                    return result

                with patch.object(muse, "_drive", expire):
                    task = scheduler.run_ready(stop_after.value)["a"]
                self.assertEqual(task.status, S.FAILED)
                self.assertEqual(task.deadline_at, started + 3)
                self.assertEqual(len(muse.gateway.calls), 1 if stop_after is S.SUBMITTED else 2)
                self.assertIsNotNone(task.result)
                self.assertEqual(muse.repo.events(task.id)[-1]["payload"],
                                 {"reason": "time budget exhausted"})
        self.assertFalse(self.sleeps)

    def test_cancellation_wins_version_race_in_each_request_stage(self):
        for stage in range(3):
            with self.subTest(stage=stage):
                muse = self.controller()
                scheduler = self.scheduler(muse)
                graph_id = f"cancel-{stage}"
                task = scheduler.submit(graph_id, {"a": "a"})["a"]
                generate = muse.gateway.generate

                def cancel(request):
                    response = generate(request)
                    if len(muse.gateway.calls) == stage + 1:
                        muse.engine.transition(task.id, S.CANCELLED)
                    return response

                with patch.object(muse.gateway, "generate", cancel):
                    result = scheduler.run_ready(graph_id)["a"]
                self.assertEqual(result.status, S.CANCELLED)
                self.assertEqual(len(muse.gateway.calls), stage + 1)
                self.assertIsNone(result.summary)
                self.assertIsNone(muse.repo.get_node_schedules(graph_id)[0].ready_seq)

    def test_fifo_old_root_precedes_new_small_named_child(self):
        scheduler = self.scheduler()
        tasks = scheduler.submit("g", {"z": "audit", "b": "code", "a": "test"}, {"a": ["b"]})
        seen = []
        self.bus.subscribe("task.completed", lambda event: seen.append(event.task_id))
        scheduler.run("g")
        self.assertEqual(seen, [tasks[name].id for name in "bza"])
        # Existing GraphTests.test_newly_unblocked_node_competes_with_queued_roots
        # fixes the default-path order for the same graph at b,a,z.
        snapshot = scheduler.inspect("g")
        # Three nodes each receive worker, review and summary tickets.
        self.assertEqual((snapshot.ready_count, snapshot.waiting_count, snapshot.next_ready_seq), (0, 0, 9))
        self.assertTrue(all(s.ready_seq is None for s in self.muse.repo.get_node_schedules("g")))

    def test_tickets_survive_connection_reopen_without_name_reranking(self):
        scheduler = self.scheduler()
        tasks = scheduler.submit("g", {name: name for name in "azb"}, {"a": ["b"]})
        initial = self.muse.repo.get_node_schedules("g")
        self.muse.repo.close()
        recovered = self.controller()
        self.change_registry(recovered)
        self.assertEqual(recovered.repo.get_node_schedules("g"), initial)
        seen = []
        self.bus.subscribe("task.completed", lambda event: seen.append(event.task_id))
        self.scheduler(recovered).run("g")
        self.assertEqual(seen, [tasks[name].id for name in "bza"])
        self.assertTrue(all(call.model == "mock" for call in recovered.gateway.calls))

    def test_zero_delay_retry_joins_tail_behind_older_root(self):
        scheduler = self.scheduler(retry=RetryPolicy(0))
        scheduler.submit("g", {"a": "code", "z": "audit"})
        gateway = self.muse.gateway
        generate = gateway.generate
        seen = []

        def flaky(request):
            if "Reviewer" not in request.system and "summar" not in request.system:
                seen.append(request.prompt)
                if seen == ["code"]:
                    raise GatewayError("offline failure")
            return generate(request)

        with patch.object(gateway, "generate", flaky):
            tasks = scheduler.run_ready("g")
        self.assertEqual(seen, ["code", "audit", "code"])
        self.assertTrue(all(t.status is S.COMPLETED for t in tasks.values()))
        self.assertEqual(tasks["a"].attempts, 2)
        # Six successful stages plus the initial failed worker quantum.
        self.assertEqual(scheduler.inspect("g").next_ready_seq, 7)
        self.assertFalse(self.sleeps)

    def test_interrupted_wave_keeps_undispatched_ticket_across_reopen(self):
        scheduler = self.scheduler()
        tasks = scheduler.submit("g", {n: n for n in "abz"}, {"a": ["b"]})
        drive = self.muse._drive

        def interrupt(task, *args, **kwargs):
            if task.prompt == "z":
                raise OSError("stop before dispatch")
            return drive(task, *args, **kwargs)

        with patch.object(self.muse, "_drive", interrupt), self.assertRaises(OSError):
            scheduler.run("g")
        queued = {s.name: s.ready_seq for s in self.muse.repo.get_node_schedules("g")}
        self.assertEqual(queued, {"a": None, "b": 2, "z": 1})
        self.assertEqual(self.muse.repo.get(tasks["b"].id).status, S.SUBMITTED)
        self.assertEqual(scheduler.inspect("g").next_ready_seq, 3)
        self.assertEqual([s.generation for s in self.muse.repo.get_node_schedules("g")], [0, 1, 0])
        self.muse.repo.close()
        recovered = self.controller()
        self.change_registry(recovered)
        seen = []
        self.bus.subscribe("task.completed", lambda event: seen.append(event.task_id))
        self.scheduler(recovered).run("g")
        self.assertEqual(seen, [tasks[n].id for n in "bza"])
        self.assertEqual(self.call_stages(recovered.gateway), [("z", "worker"),
            ("b", "review"), ("z", "review"), ("b", "summary"),
            ("z", "summary"), ("a", "worker"), ("a", "review"), ("a", "summary")])
        self.assertEqual(self.scheduler(recovered).inspect("g").next_ready_seq, 9)
        self.assertTrue(all(call.model == "mock" for call in recovered.gateway.calls))

    def test_future_retry_waits_and_survives_reopen(self):
        scheduler = self.scheduler(retry=RetryPolicy(5))
        scheduler.submit("g", {"a": "code", "z": "audit", "child": "test"}, {"child": ["a"]})
        execute = self.muse.runtime.execute

        def flaky(expert, task):
            if task.prompt == "code":
                raise GatewayError
            return execute(expert, task)

        with patch.object(self.muse.runtime, "execute", flaky):
            waiting = scheduler.run_ready("g")
        snapshot = scheduler.inspect("g")
        self.assertEqual((snapshot.ready_count, snapshot.waiting_count, snapshot.next_wake_at), (0, 2, 105))
        self.assertEqual(snapshot.blocked, {"a": "retry", "child": "dependencies"})
        self.assertIsNone(self.muse.repo.get_node_schedules("g")[0].ready_seq)
        self.assertEqual(waiting["z"].status, S.COMPLETED)
        self.assertFalse(self.sleeps)
        self.muse.repo.close()
        self.now = 103
        recovered = self.controller()
        self.change_registry(recovered)
        runner = self.scheduler(recovered)
        self.assertEqual(runner.run_ready("g"), waiting)
        tasks = runner.run("g")
        self.assertEqual(self.sleeps, [2])
        self.assertTrue(all(t.status is S.COMPLETED for t in tasks.values()))
        # Nine successful stages and a failed worker that waited on a timer.
        self.assertEqual(runner.inspect("g").next_ready_seq, 10)
        self.assertEqual(len(recovered.gateway.calls), 6)
        self.assertTrue(all(call.model == "mock" for call in recovered.gateway.calls))

    def test_due_retry_keeps_its_existing_ticket_on_restart(self):
        scheduler = self.scheduler(retry=RetryPolicy(0))
        tasks = scheduler.submit("g", {n: n for n in "abz"}, {"b": ["z"]})
        drive = self.muse._drive
        work = self.muse.runtime.execute
        attempted = []

        def fail_first(expert, task):
            attempted.append(task.prompt)
            if attempted == ["a"]:
                raise GatewayError
            return work(expert, task)

        def interrupt_retry(task, *args, **kwargs):
            if task.prompt == "a" and task.retry_at is not None:
                raise OSError("stop after retry was enqueued")
            return drive(task, *args, **kwargs)

        with (patch.object(self.muse.runtime, "execute", fail_first),
              patch.object(self.muse, "_drive", interrupt_retry), self.assertRaises(OSError)):
            scheduler.run("g")
        self.assertEqual({s.name: s.ready_seq for s in self.muse.repo.get_node_schedules("g")},
                         {"a": 2, "b": None, "z": 3})
        self.muse.repo.close()
        recovered = self.controller()
        seen = []
        self.bus.subscribe("task.completed", lambda event: seen.append(event.task_id))
        self.scheduler(recovered).run("g")
        self.assertEqual(seen, [tasks[n].id for n in "zab"])

    def test_deadline_preempts_future_retry(self):
        self.muse.time_budget = 3
        scheduler = self.scheduler(retry=RetryPolicy(10))
        scheduler.submit("g", {"a": "code"})
        with patch.object(self.muse.runtime, "execute", side_effect=GatewayError):
            scheduler.run_ready("g")
        self.assertEqual(scheduler.inspect("g").next_wake_at, 103)
        self.now = 102
        task = scheduler.run("g")["a"]
        self.assertEqual((task.status, task.retry_at, task.attempts), (S.FAILED, None, 1))
        self.assertEqual(self.sleeps, [1])
        self.assertFalse(self.muse.gateway.calls)

    def test_expired_assignment_never_reaches_model(self):
        scheduler = self.scheduler()
        task = scheduler.submit("g", {"a": "code"})["a"]
        def assign(snapshot):
            snapshot.expert_id = "developer"
            snapshot.deadline_at = 99
        self.muse.engine.transition(task.id, S.ASSIGNED, mutate=assign)
        result = scheduler.run("g")["a"]
        self.assertEqual((result.status, result.attempts), (S.FAILED, 0))
        self.assertFalse(self.muse.gateway.calls)
        self.assertIsNone(self.muse.repo.get_node_schedules("g")[0].ready_seq)

    def test_execution_none_rejects_managed_graph_before_writes_or_calls(self):
        self.scheduler().submit("g", {"a": "code"})
        runner = Scheduler(self.muse)
        for method in (runner.run, runner.run_ready):
            before = self.muse.repo._conn.total_changes
            with self.assertRaisesRegex(ValueError, "execution"):
                method("g")
            self.assertEqual(self.muse.repo._conn.total_changes, before)
        self.assertFalse(self.muse.gateway.calls)

    def test_inspect_is_readonly_aggregate_and_never_reads_private_text(self):
        scheduler = self.scheduler()
        scheduler.submit("g", {"a": "PRIVATE BODY", "b": "PRIVATE CHILD"}, {"b": ["a"]})
        before = self.muse.repo._conn.total_changes
        tickets_before = self.muse.repo.get_node_schedules("g")
        tail_before = self.muse.repo._conn.execute("SELECT next_ready_seq FROM graph_execution WHERE graph_id='g'").fetchone()[0]
        statements = []
        self.muse.repo._conn.set_trace_callback(statements.append)
        snapshot = scheduler.inspect("g")
        self.muse.repo._conn.set_trace_callback(None)
        self.assertEqual((snapshot.mode, snapshot.node_count, snapshot.ready_count,
                          snapshot.waiting_count, snapshot.next_ready_seq), ("fifo_v1", 2, 1, 1, 1))
        self.assertEqual(snapshot.blocked, {"b": "dependencies"})
        self.assertIsNone(snapshot.next_wake_at)
        self.assertEqual(self.muse.repo._conn.total_changes, before)
        self.assertEqual(self.muse.repo.get_node_schedules("g"), tickets_before)
        self.assertEqual(self.muse.repo._conn.execute("SELECT next_ready_seq FROM graph_execution WHERE graph_id='g'").fetchone()[0], tail_before)
        self.assertNotIn("PRIVATE", repr(snapshot))
        self.assertFalse(any(private in query.lower() for query in statements
                             for private in ("prompt", "profiles_json", "policy_json", "content")))
        self.assertFalse(self.muse.gateway.calls)
        with self.assertRaises(FrozenInstanceError):
            snapshot.ready_count = 0
        with self.assertRaises(TypeError):
            snapshot.blocked["b"] = "bad"

    def test_inspect_default_graph_is_explicitly_rejected(self):
        default = Scheduler(self.muse)
        default.submit("default", {"a": "code"})
        with self.assertRaisesRegex(ValueError, "managed"):
            default.inspect("default")
        with self.assertRaisesRegex(ValueError, "managed"):
            default.inspect("missing")

    def test_inspect_rejects_missing_schedules_without_writes_or_private_reads(self):
        scheduler = self.scheduler()
        scheduler.submit("g", {"a": "PRIVATE root", "b": "PRIVATE child"}, {"b": ["a"]})
        for missing in ("b", "a"):
            with self.subTest(missing=missing):
                with self.muse.repo._conn:
                    self.muse.repo._conn.execute("DELETE FROM node_schedule WHERE name=?", (missing,))
                before = self.muse.repo._conn.total_changes
                statements = []
                self.muse.repo._conn.set_trace_callback(statements.append)
                try:
                    with self.assertRaisesRegex(ValueError, "incomplete node schedules"):
                        scheduler.inspect("g")
                finally:
                    self.muse.repo._conn.set_trace_callback(None)
                self.assertEqual(self.muse.repo._conn.total_changes, before)
                self.assertFalse(any(private in query.lower() for query in statements
                                     for private in ("prompt", "profiles_json", "policy_json", "content")))
        self.assertFalse(self.muse.gateway.calls)

    def test_inspect_rejects_duplicate_or_out_of_range_tickets_without_repair(self):
        scheduler = self.scheduler()
        scheduler.submit("g", {"a": "code", "b": "test"})
        for damage, reason in (("UPDATE node_schedule SET ready_seq=2 WHERE name='b'", "node schedule"),
                               ("UPDATE node_schedule SET ready_seq=0 WHERE name='b'", "duplicate")):
            with self.subTest(damage=damage):
                with self.muse.repo._conn:
                    self.muse.repo._conn.execute("DROP INDEX IF EXISTS node_ready")
                    self.muse.repo._conn.execute(damage)
                before = self.muse.repo.get_node_schedules("g"), self.muse.repo._conn.total_changes
                with self.assertRaisesRegex(ValueError, reason):
                    scheduler.inspect("g")
                self.assertEqual((self.muse.repo.get_node_schedules("g"), self.muse.repo._conn.total_changes), before)
        self.assertFalse(self.muse.gateway.calls)

    def test_failed_branch_blocks_descendants_independent_root_completes(self):
        self.muse.gateway = MockGateway(["draft", "separate", "REJECTED", "APPROVED", "summary"])
        self.muse.runtime.gateway = self.muse.gateway
        scheduler = self.scheduler()
        scheduler.submit("g", {n: n for n in "abcd"}, {"b": ["a"], "c": ["b", "d"]})
        tasks = scheduler.run("g")
        self.assertEqual([tasks[n].status for n in "abcd"], [S.FAILED, S.CANCELLED, S.CANCELLED, S.COMPLETED])
        self.assertEqual(tasks["c"].attempts, 0)
        self.assertEqual(self.muse.repo.events(tasks["c"].id)[0]["payload"], {"blocked_by": "b"})
        self.assertTrue(all(n.ready_seq is None for n in self.muse.repo.get_node_schedules("g")))
        snapshot = scheduler.inspect("g")
        self.assertEqual((snapshot.ready_count, snapshot.waiting_count, snapshot.node_count), (0, 0, 4))
        self.assertEqual(snapshot.blocked, {})

    def test_cancelled_parent_blocks_descendants(self):
        scheduler = self.scheduler()
        scheduler.submit("g", {n: n for n in "abc"}, {"b": ["a"]})
        execute = self.muse.runtime.execute

        def cancel(expert, task):
            if task.prompt == "a":
                self.muse.engine.transition(task.id, S.CANCELLED)
            return execute(expert, task)

        with patch.object(self.muse.runtime, "execute", cancel):
            tasks = scheduler.run("g")
        self.assertEqual([tasks[n].status for n in "abc"], [S.CANCELLED, S.CANCELLED, S.COMPLETED])
        self.assertIsNone(tasks["a"].result)

    def test_wave_barrier_capacity_and_stable_new_child_tickets(self):
        scheduler = self.scheduler(max_workers=2)
        scheduler.submit("g", {n: n for n in "abczxy"}, {"x": ["b"], "y": ["a"]})
        barrier = threading.Barrier(2, timeout=5)
        seen = []
        execute = self.muse.runtime.execute

        def work(expert, task):
            seen.append(task.prompt)
            barrier.wait()
            return execute(expert, task)

        with patch.object(self.muse.runtime, "execute", work):
            tasks = scheduler.run("g")
        self.assertEqual([sorted(seen[i:i+2]) for i in range(0, 6, 2)], [list("ab"), list("cz"), list("xy")])
        self.assertTrue(all(t.status is S.COMPLETED for t in tasks.values()))
        # Six nodes, three request tickets apiece.
        self.assertEqual(scheduler.inspect("g").next_ready_seq, 18)

    def test_nonterminal_after_dispatch_reenters_tail(self):
        scheduler = self.scheduler()
        scheduler.submit("g", {"a": "code", "z": "audit"})
        drive = self.muse._drive
        seen = []

        def yield_once(task, *args, **kwargs):
            seen.append(task.prompt)
            if seen == ["code"]:
                # A zero-call quantum must still commit observable progress.
                return self.muse._advance(task, S.ASSIGNED, expert_id="developer",
                                          deadline_at=kwargs["deadline_at"])
            return drive(task, *args, **kwargs)

        with patch.object(self.muse, "_drive", yield_once):
            tasks = scheduler.run("g")
        self.assertEqual(seen, ["code", "audit", "code", "audit", "code", "audit", "code"])
        self.assertTrue(all(t.status is S.COMPLETED for t in tasks.values()))
        # Six requests plus the local assignment quantum.
        self.assertEqual(scheduler.inspect("g").next_ready_seq, 7)

    def test_terminal_commit_clears_ticket_even_outside_drain(self):
        scheduler = self.scheduler()
        task = scheduler.submit("g", {"a": "code"})["a"]
        self.muse.engine.transition(task.id, S.CANCELLED)
        self.assertIsNone(self.muse.repo.get_node_schedules("g")[0].ready_seq)
        self.assertEqual(scheduler.inspect("g").ready_count, 0)

    def test_execution_policy_rejects_default_graph_without_writes_or_calls(self):
        tasks = Scheduler(self.muse).submit(
            "default", {n: n for n in "abz"}, {"a": ["b"]},
        )
        seen = []
        self.bus.subscribe("task.completed", lambda event: seen.append(event.task_id))
        before = self.muse.repo._conn.total_changes
        for method in (self.scheduler().run, self.scheduler().run_ready):
            with self.assertRaisesRegex(ValueError, "execution requires a managed graph"):
                method("default")
        self.assertEqual(self.muse.repo._conn.total_changes, before)
        self.assertFalse(self.muse.gateway.calls)
        Scheduler(self.muse, max_workers=1).run("default")
        self.assertEqual(seen, [tasks[n].id for n in "baz"])
        self.assertFalse(self.muse.repo.is_managed_graph("default"))

    def test_execution_policy_mismatch_is_rejected_before_writes_or_calls(self):
        self.scheduler().submit("g", {"a": "code"})
        for policy in (ExecutionPolicy(limits=ManagedGraphLimits(nodes=1)),
                       ExecutionPolicy(lease_ttl=60), ExecutionPolicy(budget_scope="other")):
            with self.subTest(policy=policy):
                runner = Scheduler(self.muse, execution=policy)
                for method in (runner.run, runner.run_ready):
                    before = self.muse.repo._conn.total_changes
                    with self.assertRaisesRegex(ValueError, "persisted policy"):
                        method("g")
                    self.assertEqual(self.muse.repo._conn.total_changes, before)
        self.assertFalse(self.muse.gateway.calls)

    def test_same_wave_multiple_requeues_do_not_collide_with_ready_index(self):
        scheduler = self.scheduler(max_workers=2, retry=RetryPolicy(0))
        scheduler.submit("g", {n: n for n in "abz"})
        attempts = {}
        lock = threading.Lock()
        execute = self.muse.runtime.execute
        def work(expert, task):
            with lock:
                attempts[task.prompt] = attempts.get(task.prompt, 0) + 1
                attempt = attempts[task.prompt]
            if task.prompt in "ab" and attempt == 1:
                raise GatewayError("retry together")
            return execute(expert, task)
        with patch.object(self.muse.runtime, "execute", work):
            tasks = scheduler.run("g")
        self.assertEqual(attempts, {"a": 2, "b": 2, "z": 1})
        self.assertTrue(all(t.status is S.COMPLETED for t in tasks.values()))
        # Nine successful stages plus two failed worker quanta.
        self.assertEqual(scheduler.inspect("g").next_ready_seq, 11)
        self.assertTrue(all(s.ready_seq is None for s in self.muse.repo.get_node_schedules("g")))

    def test_child_unlock_and_due_retry_share_wave_without_ticket_collision(self):
        scheduler = self.scheduler(max_workers=2, retry=RetryPolicy(5))
        scheduler.submit("g", {n: n for n in "abcz"}, {"c": ["b"]})
        execute = self.muse.runtime.execute
        drive = self.muse._drive
        failed = threading.Event()
        attempts = []
        def work(expert, task):
            if task.prompt == "a" and not attempts:
                attempts.append(task.prompt)
                raise GatewayError
            return execute(expert, task)
        def dispatch(task, *args, **kwargs):
            if task.prompt == "b" and task.status is S.SUMMARIZING:
                # Make the retry due in the wave that actually unlocks c.
                self.assertTrue(failed.wait(5))
                self.now = 105
            result = drive(task, *args, **kwargs)
            if task.prompt == "a":
                failed.set()
            return result
        with patch.object(self.muse.runtime, "execute", work), patch.object(self.muse, "_drive", dispatch):
            tasks = scheduler.run_ready("g")
        self.assertTrue(all(t.status is S.COMPLETED for t in tasks.values()))
        self.assertEqual(tasks["a"].attempts, 2)
        # Twelve successful stages plus one failed worker quantum.
        self.assertEqual(scheduler.inspect("g").next_ready_seq, 13)
        self.assertFalse(self.sleeps)

    def test_duplicate_tickets_in_damaged_database_are_rejected(self):
        scheduler = self.scheduler()
        scheduler.submit("g", {"a": "code", "b": "test"})
        with self.muse.repo._conn:
            self.muse.repo._conn.execute("DROP INDEX node_ready")
            self.muse.repo._conn.execute("UPDATE node_schedule SET ready_seq=0")
        before = self.muse.repo._conn.total_changes
        with self.assertRaisesRegex(ValueError, "duplicate managed ready sequence"):
            scheduler.run("g")
        self.assertEqual(self.muse.repo._conn.total_changes, before)
        self.assertFalse(self.muse.gateway.calls)

    def test_legacy_constructor_forms_preserve_default_order(self):
        for graph_id, runner in (("positional", Scheduler(self.muse)),
                                 ("keyword", Scheduler(muse=self.muse, max_workers=1,
                                    retry=RetryPolicy(0), clock=lambda: self.now, sleep=self.sleep))):
            dependencies = {"a": ["b"]}
            if graph_id == "positional":
                dependencies["z"] = ["a"]
            tasks = runner.submit(graph_id, {n: n for n in "abz"}, dependencies)
            seen = []
            unsubscribe = self.bus.subscribe("task.completed", lambda e: seen.append(e.task_id))
            runner.run(graph_id)
            unsubscribe()
            self.assertEqual(seen, [tasks[n].id for n in "baz"])

    def test_reopen_and_resume_every_workflow_stage(self):
        for status, next_event, calls in (
            (S.CREATED, "task.assigned", 3),
            (S.ASSIGNED, "task.running", 3),
            (S.RUNNING, "task.submitted", 3),
            (S.SUBMITTED, "task.reviewing", 2),
            (S.REVIEWING, "task.summarizing", 2),
            (S.SUMMARIZING, "task.completed", 1),
        ):
            with self.subTest(status=status):
                muse = self.controller()
                scheduler = self.scheduler(muse)
                task = scheduler.submit(status.value, {"a": "design API"})["a"]
                repo = muse.repo
                insert = repo._insert_event

                def crash(event):
                    if event.type == next_event:
                        raise OSError("interrupted transition")
                    insert(event)

                with patch.object(repo, "_insert_event", crash), self.assertRaises(OSError):
                    scheduler.run(status.value)
                self.assertEqual(repo.get(task.id).status, status)
                frozen = repo.load_managed_graph(status.value)[1]
                repo.close()
                recovered = self.controller()
                self.change_registry(recovered)
                done = self.scheduler(recovered).run(status.value)["a"]
                self.assertEqual((done.status, done.expert_id), (S.COMPLETED, "architect"))
                self.assertEqual(done.attempts, 2 if status is S.RUNNING else 1)
                self.assertEqual(len(recovered.gateway.calls), calls)
                self.assertEqual(recovered.repo.load_managed_graph(status.value)[1], frozen)
                self.assertIsNone(recovered.repo.get_node_schedules(status.value)[0].ready_seq)

    def test_reopen_between_worker_review_and_revision_keeps_stage_and_tickets(self):
        for phase, status, label, tail in (
            ("worker", S.SUBMITTED, "APPROVED", [("b", "worker"), ("a", "review"),
                ("b", "review"), ("a", "summary"), ("b", "summary")]),
            ("review", S.SUMMARIZING, "APPROVED",
                [("b", "review"), ("a", "summary"), ("b", "summary")]),
            ("revision", S.ASSIGNED, "REVISION: fix", [("b", "review"),
                ("a", "worker"), ("b", "summary"), ("a", "review"), ("a", "summary")]),
        ):
            with self.subTest(phase=phase):
                muse = self.controller(gateway=MockGateway(["a draft", "b draft", label]))
                scheduler = self.scheduler(muse)
                task = scheduler.submit(phase, {name: name for name in "ab"})["a"]
                queue, drive = muse.repo.queue_nodes, muse._drive
                dispatched = []

                def observe(snapshot, *args, **kwargs):
                    dispatched.append(next(s.ready_seq for s in muse.repo.get_node_schedules(phase)
                                           if s.name == snapshot.prompt))
                    return drive(snapshot, *args, **kwargs)

                def crash_after_quantum(graph_id, **kwargs):
                    result = queue(graph_id, **kwargs)
                    if kwargs.get("consumed") and muse.repo.get(task.id).status is status:
                        raise OSError("between request quanta")
                    return result

                with (patch.object(muse, "_drive", observe),
                      patch.object(muse.repo, "queue_nodes", crash_after_quantum), self.assertRaises(OSError)):
                    scheduler.run_ready(phase)
                checkpoint = muse.repo.get(task.id)
                schedules = muse.repo.get_node_schedules(phase)
                seq = scheduler.inspect(phase).next_ready_seq
                expected = {"a": 2, "b": 1} if phase == "worker" else {"a": 4, "b": 3}
                self.assertEqual({s.name: s.ready_seq for s in schedules}, expected)
                self.assertEqual(seq, 3 if phase == "worker" else 5)
                self.assertEqual((checkpoint.result, checkpoint.attempts), ("a draft", 1))
                muse.repo.close()
                recovered = self.controller()
                runner = self.scheduler(recovered)
                self.assertEqual(recovered.repo.get_node_schedules(phase), schedules)
                self.assertEqual(runner.inspect(phase).next_ready_seq, seq)
                resume = recovered._drive

                def observe_resume(snapshot, *args, **kwargs):
                    dispatched.append(next(s.ready_seq for s in recovered.repo.get_node_schedules(phase)
                                           if s.name == snapshot.prompt))
                    return resume(snapshot, *args, **kwargs)

                with patch.object(recovered, "_drive", observe_resume):
                    tasks = runner.run_ready(phase)
                self.assertEqual(self.call_stages(recovered.gateway), tail)
                self.assertEqual(dispatched, list(range(8 if phase == "revision" else 6)))
                self.assertEqual(runner.inspect(phase).next_ready_seq, len(dispatched))
                self.assertTrue(all(t.status is S.COMPLETED for t in tasks.values()))
                self.assertEqual((tasks["a"].attempts, tasks["a"].revisions),
                                 (2, 1) if phase == "revision" else (1, 0))
                if phase == "revision":
                    self.assertIn("REVISION: fix", recovered.gateway.calls[1].prompt)
                for table in ("agent_runs", "reviews"):
                    count = recovered.repo._conn.execute(
                        f"SELECT count(*) FROM {table} WHERE task_id=?", (task.id,)).fetchone()[0]
                    self.assertEqual(count, 2 if phase == "revision" else 1)
                self.assertEqual([(s.ready_seq, s.generation)
                    for s in recovered.repo.get_node_schedules(phase)],
                    [(None, 5 if phase == "revision" else 3), (None, 3)])

    def test_committed_phase_before_ticket_retirement_resumes_without_replay(self):
        for phase, status, label, next_stage in (
            ("worker", S.SUBMITTED, "APPROVED", "review"),
            ("review", S.SUMMARIZING, "APPROVED", "summary"),
            ("revision", S.ASSIGNED, "REVISION: fix", "worker"),
        ):
            with self.subTest(phase=phase):
                graph_id = f"commit-{phase}"
                muse = self.controller(gateway=MockGateway(["draft", label]))
                scheduler = self.scheduler(muse)
                task = scheduler.submit(graph_id, {"a": "a"})["a"]
                drive = muse._drive

                def crash_after_commit(snapshot, *args, **kwargs):
                    result = drive(snapshot, *args, **kwargs)
                    if result.status is status:
                        raise OSError("phase committed, wave not retired")
                    return result

                with patch.object(muse, "_drive", crash_after_commit), self.assertRaises(OSError):
                    scheduler.run_ready(graph_id)
                schedules = muse.repo.get_node_schedules(graph_id)
                seq = scheduler.inspect(graph_id).next_ready_seq
                self.assertEqual((schedules[0].ready_seq, schedules[0].generation),
                                 (0, 0) if phase == "worker" else (1, 1))
                muse.repo.close()
                recovered = self.controller()
                runner = self.scheduler(recovered)
                self.assertEqual(recovered.repo.get_node_schedules(graph_id), schedules)
                self.assertEqual(runner.inspect(graph_id).next_ready_seq, seq)
                done = runner.run_ready(graph_id)["a"]
                self.assertEqual(self.call_stages(recovered.gateway)[0], ("a", next_stage))
                self.assertEqual(len(recovered.gateway.calls), {"worker": 2, "review": 1, "revision": 3}[phase])
                self.assertEqual((done.status, done.attempts, done.revisions),
                                 (S.COMPLETED, 2, 1) if phase == "revision" else (S.COMPLETED, 1, 0))
                # The outstanding dispatch ticket is retired once on recovery.
                self.assertEqual(runner.inspect(graph_id).next_ready_seq, 4 if phase == "revision" else 2)
                self.assertIsNone(recovered.repo.get_node_schedules(graph_id)[0].ready_seq)

    def test_running_recovery_across_two_reopens_does_not_increment_attempts(self):
        scheduler = self.scheduler(retry=RetryPolicy(0))
        task = scheduler.submit("g", {"a": "a"})["a"]
        running = self.checkpoint(task, S.RUNNING)
        self.muse.repo.close()
        recovered = self.controller()
        runner = self.scheduler(recovered, retry=RetryPolicy(0))
        drive = recovered._drive

        def interrupt_recovery(snapshot, *args, **kwargs):
            result = drive(snapshot, *args, **kwargs)
            self.assertEqual((result.status, result.attempts, result.retry_at), (S.ASSIGNED, 1, 100))
            raise OSError("interrupt after recovery transition")

        with patch.object(recovered, "_drive", interrupt_recovery), self.assertRaises(OSError):
            runner.run_ready("g")
        self.assertFalse(recovered.gateway.calls)
        saved = recovered.repo.get(task.id)
        self.assertEqual(saved.version, running.version + 1)
        self.assertEqual(recovered.repo.events(task.id)[-1]["payload"],
                         {"retry": 1, "interrupted": True, "retry_at": 100})
        recovered.repo.close()
        resumed = self.controller()
        self.assertEqual(resumed.repo.get(task.id), saved)
        done = self.scheduler(resumed, retry=RetryPolicy(0)).run_ready("g")["a"]
        self.assertEqual((done.status, done.attempts, done.revisions), (S.COMPLETED, 2, 0))
        self.assertEqual(len(resumed.gateway.calls), 3)
        self.assertEqual(sum(e["type"] == "task.running" for e in resumed.repo.events(task.id)), 2)
        self.assertEqual(self.scheduler(resumed).inspect("g").next_ready_seq, 4)
        self.assertFalse(self.sleeps)

    def test_default_drive_signature_call_order_events_and_returns(self):
        parameter = inspect.signature(MuseController._drive).parameters["single_request"]
        self.assertIs(parameter.kind, inspect.Parameter.KEYWORD_ONLY)
        self.assertIs(parameter.default, False)
        for mode in ("standalone", "unmanaged"):
            with self.subTest(mode=mode):
                muse = self.controller(gateway=MockGateway(["draft", "REVISION: fix",
                    "revised", "APPROVED", "summary", "b draft", "APPROVED", "b summary"]))
                drive = muse._drive
                seen = []

                def observe(task, *args, **kwargs):
                    self.assertNotIn("single_request", kwargs)
                    result = drive(task, *args, **kwargs)
                    seen.append((task.prompt, result.status))
                    return result

                with patch.object(muse, "_drive", observe):
                    if mode == "standalone":
                        result = muse.run(muse.submit("a").id)
                    else:
                        scheduler = Scheduler(muse, max_workers=1, clock=lambda: self.now)
                        scheduler.submit(mode, {name: name for name in "ab"})
                        tasks = scheduler.run_ready(mode)
                        result = tasks["a"]
                        self.assertEqual(tasks["b"], muse.repo.get(tasks["b"].id))
                        self.assertEqual(tasks["b"].summary, "b summary")
                expected = [("a", "worker"), ("a", "review"), ("a", "worker"),
                            ("a", "review"), ("a", "summary")]
                if mode == "unmanaged":
                    expected.extend(("b", stage) for stage in ("worker", "review", "summary"))
                self.assertEqual(self.call_stages(muse.gateway), expected)
                self.assertEqual(seen, [(name, S.COMPLETED)
                    for name in ("a" if mode == "standalone" else "ab")])
                self.assertEqual(result, muse.repo.get(result.id))
                self.assertEqual((result.status, result.result, result.summary, result.attempts, result.revisions),
                                 (S.COMPLETED, "revised", "summary", 2, 1))
                events = muse.repo.events(result.id)
                self.assertEqual(result.version, 10)
                self.assertEqual(events, [dict(type=f"task.{stage}", actor=actor, payload=payload)
                    for stage, actor, payload in (
                        ("assigned", "muse", {"expert": "developer"}),
                        ("running", "muse", {}), ("submitted", "developer", {}),
                        ("reviewing", "muse", {}), ("assigned", "muse", {"feedback": "REVISION: fix"}),
                        ("running", "muse", {}), ("submitted", "developer", {}),
                        ("reviewing", "muse", {}), ("summarizing", "muse", {}),
                        ("completed", "muse", {}))])

    def test_created_queue_wait_starts_deadline_at_first_dispatch_in_both_modes(self):
        for managed in (False, True):
            with self.subTest(managed=managed):
                self.now = 100
                muse = self.controller(time_budget=30)
                scheduler = self.scheduler(muse) if managed else Scheduler(
                    muse, max_workers=1, clock=lambda: self.now, sleep=self.sleep)
                graph_id = f"created-wait-{managed}"
                scheduler.submit(graph_id, {name: name for name in "ab"})
                drive = muse._drive

                def advance_clock(task, *args, **kwargs):
                    result = drive(task, *args, **kwargs)
                    if task.prompt == "a":
                        self.now = 110
                    return result

                with patch.object(muse, "_drive", advance_clock):
                    tasks = scheduler.run_ready(graph_id)
                self.assertEqual((tasks["a"].deadline_at, tasks["b"].deadline_at), (130, 140))
                self.assertTrue(all(t.status is S.COMPLETED for t in tasks.values()))
        self.assertFalse(self.sleeps)

    def test_assigned_queue_wait_counts_toward_deadline_in_both_modes(self):
        for managed in (False, True):
            with self.subTest(managed=managed):
                self.now = 100
                muse = self.controller()
                scheduler = self.scheduler(muse) if managed else Scheduler(
                    muse, max_workers=1, clock=lambda: self.now, sleep=self.sleep)
                graph_id = f"assigned-wait-{managed}"
                tasks = scheduler.submit(graph_id, {name: name for name in "az"})
                self.checkpoint(tasks["z"], S.ASSIGNED, muse=muse, attempts=0, deadline_at=103)
                drive = muse._drive

                def advance_clock(task, *args, **kwargs):
                    result = drive(task, *args, **kwargs)
                    if task.prompt == "a":
                        self.now = 103
                    return result

                with patch.object(muse, "_drive", advance_clock):
                    task = scheduler.run_ready(graph_id)["z"]
                self.assertEqual((task.status, task.deadline_at, task.attempts), (S.FAILED, 103, 0))
                self.assertEqual(muse.repo.events(task.id)[-1]["payload"], {"reason": "time budget exhausted"})
                self.assertTrue(all(name == "a" for name, _ in self.call_stages(muse.gateway)))
        self.assertFalse(self.sleeps)

    def test_other_nodes_queue_wait_expires_review_and_summary_before_call(self):
        for status in (S.SUBMITTED, S.SUMMARIZING):
            with self.subTest(status=status):
                self.now = 100
                muse = self.controller()
                scheduler = self.scheduler(muse)
                graph_id = f"stage-wait-{status.value}"
                tasks = scheduler.submit(graph_id, {name: name for name in "az"})
                self.checkpoint(tasks["z"], status, muse=muse, deadline_at=103)
                generate = muse.gateway.generate

                def advance_clock(request):
                    response = generate(request)
                    self.now = 103
                    return response

                with patch.object(muse.gateway, "generate", advance_clock):
                    task = scheduler.run_ready(graph_id)["z"]
                self.assertEqual((task.status, task.deadline_at, task.attempts, task.result),
                                 (S.FAILED, 103, 1, "draft"))
                self.assertEqual(self.call_stages(muse.gateway),
                                 [("a", stage) for stage in ("worker", "review", "summary")])
                self.assertEqual(muse.repo.events(task.id)[-1]["payload"], {"reason": "time budget exhausted"})
        self.assertFalse(self.sleeps)

    def test_custom_runtime_request_count_is_outside_worker_stage_boundary(self):
        scheduler = self.scheduler()
        scheduler.submit("g", {"a": "a"})
        execute, drive = self.muse.runtime.execute, self.muse._drive
        quanta = []

        def custom_execute(expert, task):
            execute(expert, task)
            return execute(expert, task)

        def observe(task, *args, **kwargs):
            before = len(self.muse.gateway.calls)
            result = drive(task, *args, **kwargs)
            quanta.append(len(self.muse.gateway.calls) - before)
            return result

        with patch.object(self.muse.runtime, "execute", custom_execute), patch.object(self.muse, "_drive", observe):
            task = scheduler.run_ready("g")["a"]
        self.assertEqual((task.status, task.attempts), (S.COMPLETED, 1))
        self.assertEqual(quanta, [2, 1, 1])
        self.assertEqual(scheduler.inspect("g").next_ready_seq, 3)
