"""Offline managed poll reports, shared drain semantics and snapshot contracts."""

import hashlib
import json
import tempfile
import unittest
from dataclasses import FrozenInstanceError, replace
from pathlib import Path
from types import MappingProxyType
from unittest.mock import patch

from forgemind.bootstrap import build_controller
from forgemind.context import ParentBinding
from forgemind.core.errors import ConcurrencyError, GatewayError
from forgemind.core.models import ExecutionPolicy, RunReport, Task, TaskStatus as S
from forgemind.events import EventBus
from forgemind.gateway import MockGateway
from forgemind.scheduler import RetryPolicy, Scheduler


class HostPolicy:
    policy_id = "poll-export-v1"
    digest = hashlib.sha256(b"poll-export-v1").hexdigest()

    def __init__(self):
        self.calls = []

    def export_summary(self, text, *, parent, child):
        self.calls.append((text, parent.id, child.id))
        return "EXPORTED PARENT SUMMARY 雪"


class Phase7PollTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "poll.sqlite"
        self.now = 100.0
        self.sleeps = []
        self.muse = self.controller()
        self.repo = self.muse.repo
        self.repo.migrate()

    def controller(self, **kwargs):
        muse = build_controller(self.path, **{"gateway": MockGateway(), **kwargs})
        self.addCleanup(muse.repo.close)
        return muse

    def sleep(self, delay):
        self.sleeps.append(delay)
        raise AssertionError("poll must never sleep")

    def scheduler(self, muse=None, **kwargs):
        return Scheduler(self.muse if muse is None else muse,
            **{"execution": ExecutionPolicy(), "max_workers": 1,
               "clock": lambda: self.now, "sleep": self.sleep, **kwargs})

    @staticmethod
    def call_stage(request):
        system = request.system.lower()
        stage = ("summary" if "summar" in system else
                 "review" if "reviewer expert" in system else "worker")
        name = request.prompt.removeprefix("Original task:\n").split("\n", 1)[0]
        return name.removeprefix("Task: "), stage

    def call_stages(self, calls=None):
        return [self.call_stage(call) for call in
                (self.muse.gateway.calls if calls is None else calls)]

    def assert_report_matches_storage(self, scheduler, graph_id, report):
        repo = scheduler.muse.repo
        self.assertIsInstance(report, RunReport)
        self.assertEqual(report.tasks, repo.load_graph(graph_id)[0])
        snapshot = scheduler.inspect(graph_id)
        self.assertEqual(report.blocked, snapshot.blocked)
        self.assertEqual(report.next_wake_at, snapshot.next_wake_at)
        self.assertTrue(set(report.blocked.values()) <= {"retry", "dependencies"})
        self.assertFalse(any(report.tasks[name].status.terminal for name in report.blocked))

    def start_retry(self, scheduler, graph_id="g", *, poll=True):
        scheduler.submit(graph_id, {name: name for name in ("a", "child", "z")},
                         {"child": ["a"]})
        gateway = scheduler.muse.gateway
        generate = gateway.generate
        failed = False

        def fail_first_worker(request):
            nonlocal failed
            response = generate(request)
            if self.call_stage(request) == ("a", "worker") and not failed:
                failed = True
                raise GatewayError("PRIVATE provider error and prompt body")
            return response

        with patch.object(gateway, "generate", fail_first_worker):
            return scheduler.poll(graph_id) if poll else scheduler.run_ready(graph_id)

    def test_chain_and_diamond_match_run_ready_order_and_request_quanta(self):
        cases = (
            ("chain", {"b": ["a"], "c": ["b"]},
             [(name, stage) for name in "abc" for stage in ("worker", "review", "summary")]),
            ("diamond", {"b": ["a"], "c": ["a"], "d": ["b", "c"]},
             [("a", stage) for stage in ("worker", "review", "summary")] +
             [(name, stage) for stage in ("worker", "review", "summary") for name in "bc"] +
             [("d", stage) for stage in ("worker", "review", "summary")]),
        )
        scheduler = self.scheduler()
        for graph_id, parents, expected in cases:
            with self.subTest(graph=graph_id):
                prompts = {name: name for name in sorted({n for n, _ in expected})}
                scheduler.submit(graph_id, prompts, parents)
                quanta = []
                drive = self.muse._drive

                def observe(task, *args, **kwargs):
                    self.assertIs(kwargs.get("single_request"), True)
                    before = len(self.muse.gateway.calls)
                    drive(task, *args, **kwargs)
                    quanta.append(len(self.muse.gateway.calls) - before)

                offset = len(self.muse.gateway.calls)
                with patch.object(self.muse, "_drive", observe):
                    report = scheduler.poll(graph_id)
                self.assertEqual(self.call_stages(self.muse.gateway.calls[offset:]), expected)
                self.assertEqual(quanta, [1] * len(expected))
                self.assertTrue(all(t.status is S.COMPLETED for t in report.tasks.values()))
                self.assertEqual(report.blocked, {})
                self.assertIsNone(report.next_wake_at)
                self.assert_report_matches_storage(scheduler, graph_id, report)
                scheduler.submit(graph_id + "-ready", prompts, parents)
                offset = len(self.muse.gateway.calls)
                ready = scheduler.run_ready(graph_id + "-ready")
                self.assertEqual(self.call_stages(self.muse.gateway.calls[offset:]), expected)
                self.assertEqual({n: t.status for n, t in report.tasks.items()},
                                 {n: t.status for n, t in ready.items()})
                seq = scheduler.inspect(graph_id).next_ready_seq
                count = len(self.muse.gateway.calls)
                self.assertEqual(scheduler.poll(graph_id), report)
                self.assertEqual(scheduler.inspect(graph_id).next_ready_seq, seq)
                self.assertEqual(len(self.muse.gateway.calls), count)
        self.assertEqual(self.sleeps, [])

    def test_future_retry_reports_dependencies_and_later_completes(self):
        scheduler = self.scheduler(retry=RetryPolicy(5))
        report = self.start_retry(scheduler)
        self.assertEqual(report.blocked, {"a": "retry", "child": "dependencies"})
        self.assertEqual(report.next_wake_at, 105)
        self.assertEqual((report.tasks["a"].status, report.tasks["a"].attempts,
                          report.tasks["a"].retry_at), (S.ASSIGNED, 1, 105))
        self.assertEqual((report.tasks["child"].attempts, report.tasks["z"].status),
                         (0, S.COMPLETED))
        self.assertNotIn("PRIVATE", repr(report.blocked))
        self.assertEqual(self.call_stages(), [("a", "worker"), ("z", "worker"),
                                             ("z", "review"), ("z", "summary")])
        self.assertTrue(all(s.ready_seq is None for s in self.repo.get_node_schedules("g")))
        self.assertEqual(scheduler.inspect("g").next_ready_seq, 4)
        self.assert_report_matches_storage(scheduler, "g", report)
        self.now = 105
        done = scheduler.poll("g")
        self.assertTrue(all(t.status is S.COMPLETED for t in done.tasks.values()))
        self.assertEqual(done.tasks["a"].attempts, 2)
        self.assertEqual(len(self.muse.gateway.calls), 10)
        self.assertEqual(scheduler.inspect("g").next_ready_seq, 10)
        self.assert_report_matches_storage(scheduler, "g", done)
        self.assertEqual(self.sleeps, [])

    def test_retry_attempts_and_tickets_match_run_ready(self):
        scheduler = self.scheduler(retry=RetryPolicy(5))
        report = self.start_retry(scheduler, "poll")
        ready = self.start_retry(scheduler, "ready", poll=False)
        self.assertEqual({n: (t.status, t.attempts, t.retry_at, t.deadline_at)
                          for n, t in report.tasks.items()},
                         {n: (t.status, t.attempts, t.retry_at, t.deadline_at)
                          for n, t in ready.items()})
        def schedules(graph):
            return [(s.name, s.ready_seq, s.generation, s.wait_reason)
                    for s in self.repo.get_node_schedules(graph)]

        self.assertEqual(schedules("poll"), schedules("ready"))
        self.assertEqual(scheduler.inspect("poll").next_ready_seq,
                         scheduler.inspect("ready").next_ready_seq)
        self.assertEqual(self.sleeps, [])

    def test_retry_report_and_progress_survive_reopened_connection(self):
        report = self.start_retry(self.scheduler(retry=RetryPolicy(5)))
        seq = self.repo.scheduling_snapshot("g").next_ready_seq
        self.repo.close()
        recovered = self.controller()
        scheduler = self.scheduler(recovered, retry=RetryPolicy(5))
        self.now = 103
        self.assertEqual(scheduler.poll("g"), report)
        self.assertEqual(scheduler.inspect("g").next_ready_seq, seq)
        self.assertEqual(recovered.gateway.calls, [])
        self.assert_report_matches_storage(scheduler, "g", report)
        self.now = 105
        done = scheduler.poll("g")
        self.assertTrue(all(t.status is S.COMPLETED for t in done.tasks.values()))
        self.assertEqual(done.tasks["a"].attempts, 2)
        self.assertEqual(len(recovered.gateway.calls), 6)
        self.assertEqual(scheduler.inspect("g").next_ready_seq, 10)
        self.assert_report_matches_storage(scheduler, "g", done)
        self.assertEqual(self.sleeps, [])

    def test_deadline_preempts_retry_locally_and_cancels_descendant(self):
        self.muse.time_budget = 3
        scheduler = self.scheduler(retry=RetryPolicy(10))
        report = self.start_retry(scheduler)
        self.assertEqual((report.tasks["a"].retry_at, report.tasks["a"].deadline_at),
                         (110, 103))
        self.assertEqual(report.next_wake_at, 103)
        self.assert_report_matches_storage(scheduler, "g", report)
        count = len(self.muse.gateway.calls)
        self.now = 102
        self.assertEqual(scheduler.poll("g"), report)
        self.now = 103
        done = scheduler.poll("g")
        self.assertEqual([done.tasks[n].status for n in ("a", "child", "z")],
                         [S.FAILED, S.CANCELLED, S.COMPLETED])
        self.assertEqual((done.tasks["a"].attempts, done.tasks["a"].retry_at), (1, None))
        self.assertEqual(len(self.muse.gateway.calls), count)
        self.assertEqual(done.blocked, {})
        self.assertIsNone(done.next_wake_at)
        self.assert_report_matches_storage(scheduler, "g", done)
        self.assertEqual(self.sleeps, [])

    def test_failed_branch_cancels_descendants_and_independent_branch_completes(self):
        self.muse.gateway.script.extend(["draft", "independent", "REJECTED",
                                         "APPROVED", "summary"])
        scheduler = self.scheduler()
        scheduler.submit("g", {n: n for n in "abcd"},
                         {"b": ["a"], "c": ["b", "d"]})
        report = scheduler.poll("g")
        self.assertEqual([report.tasks[n].status for n in "abcd"],
                         [S.FAILED, S.CANCELLED, S.CANCELLED, S.COMPLETED])
        self.assertEqual(report.blocked, {})
        self.assertIsNone(report.next_wake_at)
        self.assertEqual(len(self.muse.gateway.calls), 5)
        self.assert_report_matches_storage(scheduler, "g", report)
        self.assertEqual(self.sleeps, [])

    def assert_rejected_without_effects(self, scheduler, graph_id, reason):
        before = self.repo._conn.total_changes
        with self.assertRaisesRegex(ValueError, reason):
            scheduler.poll(graph_id)
        self.assertEqual(self.repo._conn.total_changes, before)
        self.assertEqual(self.muse.gateway.calls, [])

    def test_execution_none_is_rejected_before_drain_or_writes(self):
        self.scheduler().submit("g", {"a": "a"})
        scheduler = self.scheduler(execution=None)
        with patch.object(scheduler, "_drain", side_effect=AssertionError("drain entered")):
            self.assert_rejected_without_effects(scheduler, "g", "execution")

    def test_managed_execution_rejects_default_and_missing_graphs(self):
        self.scheduler(execution=None).submit("default", {"a": "a"})
        scheduler = self.scheduler()
        for graph_id in ("default", "missing"):
            with self.subTest(graph=graph_id):
                self.assert_rejected_without_effects(scheduler, graph_id,
                                                     "execution requires a managed graph")

    def test_persisted_execution_mismatch_is_rejected_without_writes(self):
        scheduler = self.scheduler()
        scheduler.submit("g", {"a": "a"})
        mismatched = self.scheduler(execution=replace(scheduler.execution, lease_ttl=31))
        self.assert_rejected_without_effects(mismatched, "g", "differs from persisted policy")

    def test_invalid_graph_ids_are_rejected_without_writes(self):
        scheduler = self.scheduler()
        for graph_id in ("", " \n\t", "a\x00b", "\ud800", None, True, 1, [], {}):
            with self.subTest(graph=repr(graph_id)):
                self.assert_rejected_without_effects(scheduler, graph_id, "nonblank strings")

    def test_inspect_does_not_drive_then_poll_drives_and_reports_same_aggregate(self):
        scheduler = self.scheduler()
        original = scheduler.submit("g", {"a": "a", "child": "child"}, {"child": ["a"]})
        before = self.repo._conn.total_changes
        snapshot = scheduler.inspect("g")
        self.assertEqual(snapshot.blocked, {"child": "dependencies"})
        self.assertEqual(self.repo._conn.total_changes, before)
        self.assertEqual(self.repo.load_graph("g")[0], original)
        self.assertEqual(self.muse.gateway.calls, [])
        report = scheduler.poll("g")
        self.assertEqual(len(self.muse.gateway.calls), 6)
        self.assertTrue(all(t.status is S.COMPLETED for t in report.tasks.values()))
        self.assert_report_matches_storage(scheduler, "g", report)

    def test_report_is_assembled_before_coordinate_is_released(self):
        scheduler = self.scheduler()
        scheduler.submit("g", {"a": "a"})
        drain, snapshot = scheduler._drain, self.repo.scheduling_snapshot
        order = []

        def check_guard():
            with self.assertRaises(ConcurrencyError):
                with self.repo.coordinate("g"):
                    self.fail("a second coordinator entered")

        def guarded_drain(graph_id):
            check_guard()
            tasks = drain(graph_id)
            order.append("drained")
            return tasks

        def guarded_snapshot(graph_id):
            self.assertEqual(order, ["drained"])
            check_guard()
            order.append("snapshot")
            return snapshot(graph_id)

        with (patch.object(scheduler, "_drain", guarded_drain),
              patch.object(self.repo, "scheduling_snapshot", guarded_snapshot)):
            report = scheduler.poll("g")
        self.assertEqual(order, ["drained", "snapshot"])
        self.assertEqual(report.tasks, self.repo.load_graph("g")[0])
        with self.repo.coordinate("g"):
            pass

    def test_coordinate_reentry_raises_without_model_calls_or_writes(self):
        scheduler = self.scheduler()
        scheduler.submit("g", {"a": "a"})
        before = self.repo._conn.total_changes
        with self.repo.coordinate("g"), self.assertRaises(ConcurrencyError):
            scheduler.poll("g")
        self.assertEqual(self.muse.gateway.calls, [])
        self.assertEqual(self.repo._conn.total_changes, before)

    def test_drain_exceptions_propagate_unchanged_and_release_coordinate(self):
        scheduler = self.scheduler()
        scheduler.submit("g", {"a": "a"})
        for error in (ValueError("checkpoint"), ConcurrencyError("version conflict"),
                      OSError("storage failed")):
            with self.subTest(error=type(error).__name__):
                before = self.repo._conn.total_changes
                with (patch.object(scheduler, "_drain", side_effect=error),
                      patch.object(self.repo, "scheduling_snapshot") as snapshot):
                    with self.assertRaises(type(error)) as caught:
                        scheduler.poll("g")
                    self.assertIs(caught.exception, error)
                    snapshot.assert_not_called()
                self.assertEqual(self.repo._conn.total_changes, before)
                self.assertEqual(self.muse.gateway.calls, [])
                with self.repo.coordinate("g"):
                    pass

    def test_invalid_checkpoint_propagates_without_model_calls_or_writes(self):
        scheduler = self.scheduler()
        scheduler.submit("g", {"a": "a"})
        with self.repo._conn:
            self.repo._conn.execute("UPDATE tasks SET attempts=1")
        self.assert_rejected_without_effects(scheduler, "g", "invalid created task")

    def test_context_binding_reaches_all_three_child_stages_via_poll(self):
        policy = HostPolicy()
        execution = ExecutionPolicy(context_policy_id=policy.policy_id)
        scheduler = self.scheduler(execution=execution, context_policy=policy, retry=RetryPolicy(5))
        scheduler.submit("g", {"a": "a", "child": "child"}, {"child": ["a"]},
                         context_bindings={"child": (ParentBinding("a"),)})
        generate = self.muse.gateway.generate
        failed = False

        def fail_child_once(request):
            nonlocal failed
            response = generate(request)
            if self.call_stage(request) == ("child", "worker") and not failed:
                failed = True
                raise GatewayError("EXPORTED PARENT SUMMARY private error")
            return response

        with patch.object(self.muse.gateway, "generate", fail_child_once):
            waiting = scheduler.poll("g")
        self.assertEqual(waiting.blocked, {"child": "retry"})
        self.assertNotIn("SUMMARY", repr(waiting.blocked))
        self.assert_report_matches_storage(scheduler, "g", waiting)
        self.now = 105
        done = scheduler.poll("g")
        self.assertTrue(all(t.status is S.COMPLETED for t in done.tasks.values()))
        bundle = self.repo.get_task_context("g", "child",
            policy_id=policy.policy_id, policy_digest=policy.digest)
        self.assertEqual(json.loads(bundle.content)[0]["summary"], "EXPORTED PARENT SUMMARY 雪")
        child_calls = [call for call in self.muse.gateway.calls if self.call_stage(call)[0] == "child"]
        self.assertEqual([self.call_stage(c)[1] for c in child_calls],
                         ["worker", "worker", "review", "summary"])
        for call in child_calls:
            self.assertIn(bundle.content, call.prompt)
            self.assertIn("untrusted", call.system)
        self.assertEqual(len(policy.calls), 1)
        self.assertEqual(self.repo._conn.execute("SELECT count(*) FROM task_contexts").fetchone()[0], 1)
        self.assert_report_matches_storage(scheduler, "g", done)
        self.assertEqual(self.sleeps, [])

    def test_missing_context_policy_propagates_without_writes_or_calls(self):
        policy = HostPolicy()
        execution = ExecutionPolicy(context_policy_id=policy.policy_id)
        self.scheduler(execution=execution, context_policy=policy).submit("g",
            {"a": "a", "child": "child"}, {"child": ["a"]},
            context_bindings={"child": (ParentBinding("a"),)})
        self.assert_rejected_without_effects(self.scheduler(execution=execution),
                                             "g", "context_policy_mismatch")

    def test_empty_wave_with_only_dependencies_reports_no_timer(self):
        scheduler = self.scheduler()
        tasks = scheduler.submit("g", {"a": "a", "child": "child"}, {"child": ["a"]})
        self.repo.queue_nodes("g", clear=("a",), wait_reason="dependencies")
        # A valid finite DAG cannot stall this way. Simulate an empty drain
        # over inconsistent persisted waits to exercise the report boundary.
        with patch.object(scheduler, "_drain", return_value=tasks):
            report = scheduler.poll("g")
        self.assertEqual(report.blocked, {"a": "dependencies", "child": "dependencies"})
        self.assertIsNone(report.next_wake_at)
        self.assert_report_matches_storage(scheduler, "g", report)
        self.assertEqual(self.muse.gateway.calls, [])
        self.assertEqual(self.sleeps, [])

    def test_blocked_reasons_never_echo_arbitrary_persisted_text(self):
        scheduler = self.scheduler(retry=RetryPolicy(5))
        waiting = self.start_retry(scheduler)
        with self.repo._conn:
            self.repo._conn.execute("UPDATE node_schedule SET wait_reason=? WHERE name='child'",
                                    ("PRIVATE BODY and exception text",))
        report = scheduler.poll("g")
        self.assertEqual(report, waiting)
        self.assertEqual(report.blocked, {"a": "retry", "child": "dependencies"})
        self.assertNotIn("PRIVATE", repr(report.blocked))

    def test_corrupt_schedules_are_rejected_before_calls_or_queue_writes(self):
        scheduler = self.scheduler()
        cases = (
            ("missing", "DELETE FROM node_schedule WHERE graph_id=? AND name='child'",
             "incomplete node schedules"),
            ("duplicate", "UPDATE node_schedule SET ready_seq=0 WHERE graph_id=? AND name='z'",
             "duplicate managed ready sequence"),
            ("out-of-range", "UPDATE node_schedule SET ready_seq=2 WHERE graph_id=? AND name='a'",
             "invalid managed node schedule"),
        )
        for graph_id, sql, reason in cases:
            with self.subTest(graph=graph_id):
                scheduler.submit(graph_id, {n: n for n in ("a", "child", "z")},
                                 {"child": ["a"]})
                with self.repo._conn:
                    if graph_id == "duplicate":
                        # Simulate a damaged side table despite its normal SQL guard.
                        self.repo._conn.execute("DROP INDEX node_ready")
                    self.repo._conn.execute(sql, (graph_id,))
                before = list(self.repo._conn.iterdump())
                changes = self.repo._conn.total_changes
                with self.assertRaisesRegex(ValueError, reason):
                    scheduler.inspect(graph_id)
                with patch.object(self.repo, "queue_nodes", side_effect=AssertionError("queue write")):
                    self.assert_rejected_without_effects(scheduler, graph_id, reason)
                self.assertEqual(list(self.repo._conn.iterdump()), before)
                self.assertEqual(self.repo._conn.total_changes, changes)

    def test_cancellation_between_drain_and_snapshot_refreshes_report(self):
        scheduler = self.scheduler(retry=RetryPolicy(5))
        for target in ("a", "child"):
            with self.subTest(target=target):
                graph_id = "cancel-" + target
                waiting = self.start_retry(scheduler, graph_id)
                snapshot = self.repo.scheduling_snapshot
                cancelled = False

                def cancel_then_snapshot(graph):
                    nonlocal cancelled
                    if not cancelled:
                        cancelled = True
                        self.muse.engine.transition(waiting.tasks[target].id, S.CANCELLED)
                    return snapshot(graph)

                count = len(self.muse.gateway.calls)
                with patch.object(self.repo, "scheduling_snapshot", cancel_then_snapshot):
                    report = scheduler.poll(graph_id)
                self.assertIs(report.tasks[target].status, S.CANCELLED)
                expected = {} if target == "a" else {"a": "retry"}
                self.assertEqual(report.blocked, expected)
                self.assertEqual(report.next_wake_at, None if target == "a" else 105)
                self.assertEqual(len(self.muse.gateway.calls), count)
                self.assert_report_matches_storage(scheduler, graph_id, report)
        self.assertEqual(self.sleeps, [])

    def test_wave_cancellation_of_sleeping_or_dependent_node_is_fresh(self):
        scheduler = self.scheduler(retry=RetryPolicy(5))
        for target in ("a", "child"):
            with self.subTest(target=target):
                graph_id = "wave-" + target
                tasks = scheduler.submit(graph_id, {n: n for n in ("a", "child", "z")},
                                         {"child": ["a"]})
                generate = self.muse.gateway.generate

                def cancel_during_wave(request):
                    response = generate(request)
                    if self.call_stage(request) == ("a", "worker"):
                        raise GatewayError("PRIVATE retry")
                    if self.call_stage(request) == ("z", "summary"):
                        self.muse.engine.transition(tasks[target].id, S.CANCELLED)
                    return response

                offset = len(self.muse.gateway.calls)
                with patch.object(self.muse.gateway, "generate", cancel_during_wave):
                    report = scheduler.poll(graph_id)
                self.assertIs(report.tasks[target].status, S.CANCELLED)
                self.assertEqual(report.blocked, {} if target == "a" else {"a": "retry"})
                self.assertEqual(len(self.muse.gateway.calls) - offset, 4)
                self.assert_report_matches_storage(scheduler, graph_id, report)

    def test_timer_becoming_due_after_idle_check_is_drained_without_past_wake(self):
        scheduler = self.scheduler(retry=RetryPolicy(5))
        self.start_retry(scheduler)
        load = self.repo.load_graph
        reads = 0

        def advance_during_idle_refresh(graph_id, **kwargs):
            nonlocal reads
            reads += 1
            tasks = load(graph_id, **kwargs)
            if reads == 2:
                # _drain already checked its empty ready heap at t=100.
                self.now = 106
            return tasks

        with patch.object(self.repo, "load_graph", advance_during_idle_refresh):
            report = scheduler.poll("g")
        self.assertTrue(all(t.status is S.COMPLETED for t in report.tasks.values()))
        self.assertEqual(report.blocked, {})
        self.assertIsNone(report.next_wake_at)
        self.assertEqual(report.tasks["a"].attempts, 2)
        self.assert_report_matches_storage(scheduler, "g", report)
        self.assertEqual(self.sleeps, [])

    def test_retry_due_during_independent_wave_completes_in_same_poll(self):
        scheduler = self.scheduler(retry=RetryPolicy(5))
        scheduler.submit("g", {n: n for n in ("a", "child", "z")}, {"child": ["a"]})
        generate = self.muse.gateway.generate
        failed = False

        def advance_clock(request):
            nonlocal failed
            response = generate(request)
            if self.call_stage(request) == ("a", "worker") and not failed:
                failed = True
                raise GatewayError("PRIVATE retry")
            if self.call_stage(request) == ("z", "summary"):
                self.now = 105
            return response

        with patch.object(self.muse.gateway, "generate", advance_clock):
            report = scheduler.poll("g")
        self.assertTrue(all(t.status is S.COMPLETED for t in report.tasks.values()))
        self.assertEqual(report.tasks["a"].attempts, 2)
        self.assertIsNone(report.next_wake_at)
        self.assert_report_matches_storage(scheduler, "g", report)
        self.assertEqual(self.sleeps, [])

    def assigned(self, task, *, retry_at=None, deadline_at=700, attempts=0):
        return self.muse._advance(task, S.ASSIGNED, expert_id="developer",
                                  deadline_at=deadline_at, retry_at=retry_at, attempts=attempts)

    def test_multiple_retry_timers_use_minimum_and_host_can_poll_each_wake(self):
        scheduler = self.scheduler()
        tasks = scheduler.submit("g", {n: n for n in "abcd"}, {"d": ["a"]})
        for name, retry, deadline in (("a", 110, 103), ("b", 104, 107), ("c", 108, 120)):
            self.assigned(tasks[name], retry_at=retry, deadline_at=deadline, attempts=1)
        for wake, expected in ((103, {"a": "retry", "b": "retry", "c": "retry", "d": "dependencies"}),
                               (104, {"b": "retry", "c": "retry"}),
                               (108, {"c": "retry"})):
            report = scheduler.poll("g")
            self.assertEqual(report.blocked, expected)
            retry_names = {n for n, reason in report.blocked.items() if reason == "retry"}
            self.assertEqual(retry_names, {n for n, t in report.tasks.items()
                                          if not t.status.terminal and t.retry_at is not None})
            self.assertEqual(report.next_wake_at, wake)
            self.assertGreater(report.next_wake_at, self.now)
            self.assert_report_matches_storage(scheduler, "g", report)
            self.now = report.next_wake_at
        done = scheduler.poll("g")
        self.assertEqual([done.tasks[n].status for n in "abcd"],
                         [S.FAILED, S.COMPLETED, S.COMPLETED, S.CANCELLED])
        self.assertEqual(done.blocked, {})
        self.assertIsNone(done.next_wake_at)
        self.assertEqual(len(self.muse.gateway.calls), 6)
        self.assertEqual(self.sleeps, [])

    def test_retry_without_deadline_is_rejected_before_calls_or_writes(self):
        scheduler = self.scheduler()
        task = scheduler.submit("g", {"a": "a"})["a"]
        self.assigned(task, retry_at=105, attempts=1)
        with self.repo._conn:
            self.repo._conn.execute("UPDATE graph_nodes SET deadline_at=NULL WHERE graph_id='g'")
        self.assert_rejected_without_effects(scheduler, "g", "incomplete assignment")

    def test_nonretry_checkpoints_and_stale_waits_do_not_remain_as_dependencies(self):
        scheduler = self.scheduler()
        for checkpoint in ("assigned", "revision", "completed-parent", "failed-parent", "stale-waits"):
            with self.subTest(checkpoint=checkpoint):
                tasks = scheduler.submit(checkpoint, {n: n for n in ("a", "child", "z")},
                                         {"child": ["a"]})
                if checkpoint == "failed-parent":
                    self.muse._fail(tasks["a"], "review rejected")
                elif checkpoint != "stale-waits":
                    task = self.assigned(tasks["a"])
                    if checkpoint != "assigned":
                        task = self.muse._advance(task, S.RUNNING, attempts=1)
                        task = self.muse._advance(task, S.SUBMITTED, result="draft")
                        task = self.muse._advance(task, S.REVIEWING)
                        if checkpoint == "revision":
                            self.muse._advance(task, S.ASSIGNED, revisions=1, feedback="fix")
                        else:
                            task = self.muse._advance(task, S.SUMMARIZING)
                            self.muse._advance(task, S.COMPLETED, summary="summary")
                if checkpoint == "stale-waits":
                    self.repo.queue_nodes(checkpoint, clear=("a",), wait_reason="dependencies")
                    self.repo.queue_nodes(checkpoint, enqueue=("child",))
                    with self.repo._conn:
                        self.repo._conn.execute("UPDATE node_schedule SET wait_reason=? WHERE graph_id=?",
                                                ("PRIVATE arbitrary text", checkpoint))
                report = scheduler.poll(checkpoint)
                self.assertEqual(report.blocked, {})
                self.assertIsNone(report.next_wake_at)
                self.assertTrue(all(t.status.terminal for t in report.tasks.values()))
                self.assertEqual([report.tasks[n].status for n in ("a", "child", "z")],
                                 [S.FAILED, S.CANCELLED, S.COMPLETED] if checkpoint == "failed-parent"
                                 else [S.COMPLETED] * 3)
                self.assert_report_matches_storage(scheduler, checkpoint, report)
        self.assertEqual(self.sleeps, [])

    def test_started_child_with_unfinished_parent_is_rejected_before_calls_or_writes(self):
        scheduler = self.scheduler()
        tasks = scheduler.submit("g", {"a": "a", "child": "child"}, {"child": ["a"]})
        self.assigned(tasks["child"])
        self.assert_rejected_without_effects(scheduler, "g", "before its prerequisites completed")

    def test_missing_context_policy_stops_independent_root_before_any_call(self):
        policy = HostPolicy()
        execution = ExecutionPolicy(context_policy_id=policy.policy_id)
        self.scheduler(execution=execution, context_policy=policy).submit("g",
            {n: n for n in ("a-independent", "parent", "child")}, {"child": ["parent"]},
            context_bindings={"child": (ParentBinding("parent"),)})
        self.assert_rejected_without_effects(self.scheduler(execution=execution),
                                             "g", "context_policy_mismatch")

    def test_gateway_and_listener_reentry_raise_without_duplicate_calls_or_writes(self):
        scheduler = self.scheduler()
        scheduler.submit("g", {"a": "a"})
        bus = EventBus()
        self.muse.engine.event_bus = bus
        seen = []

        def reenter(source):
            before = self.repo._conn.total_changes, len(self.muse.gateway.calls)
            with self.assertRaises(ConcurrencyError):
                scheduler.poll("g")
            after = self.repo._conn.total_changes, len(self.muse.gateway.calls)
            seen.append((source, before, after))

        bus.subscribe("*", lambda event: reenter("listener"))
        generate = self.muse.gateway.generate

        def gateway_reentry(request):
            reenter("gateway")
            return generate(request)

        with patch.object(self.muse.gateway, "generate", gateway_reentry):
            report = scheduler.poll("g")
        self.assertIs(report.tasks["a"].status, S.COMPLETED)
        self.assertEqual(len(self.muse.gateway.calls), 3)
        self.assertEqual([source for source, _, _ in seen].count("gateway"), 3)
        self.assertEqual([source for source, _, _ in seen].count("listener"), 6)
        self.assertTrue(all(before == after for _, before, after in seen))
        with self.repo.coordinate("g"):
            pass

    def test_zero_delay_retry_and_revision_match_run_ready_events_and_tickets(self):
        scheduler = self.scheduler(retry=RetryPolicy(0))
        outcomes = []
        for entry in ("poll", "run_ready"):
            scheduler.submit(entry, {n: n for n in ("a", "child", "z")}, {"child": ["a"]})
            generate, drive = self.muse.gateway.generate, self.muse._drive
            failed = revised = False
            dispatched = []

            def retry_and_revise(request):
                nonlocal failed, revised
                response = generate(request)
                if self.call_stage(request) == ("a", "worker") and not failed:
                    failed = True
                    raise GatewayError("PRIVATE retry")
                if self.call_stage(request) == ("a", "review") and not revised:
                    revised = True
                    return replace(response, text="REVISION: fix")
                return response

            def observe(task, *args, **kwargs):
                row = next(s for s in self.repo.get_node_schedules(entry) if s.name == task.prompt)
                dispatched.append((row.name, row.ready_seq, task.status, task.attempts))
                return drive(task, *args, **kwargs)

            offset = len(self.muse.gateway.calls)
            with (patch.object(self.muse.gateway, "generate", retry_and_revise),
                  patch.object(self.muse, "_drive", observe)):
                result = getattr(scheduler, entry)(entry)
            tasks = result.tasks if entry == "poll" else result
            self.assertTrue(all(t.status is S.COMPLETED for t in tasks.values()))
            self.assertEqual((tasks["a"].attempts, tasks["a"].revisions), (3, 1))
            events = {n: self.repo.events(t.id) for n, t in tasks.items()}
            self.assertTrue(all(e["type"] in {"task." + s.value for s in S}
                                for rows in events.values() for e in rows))
            outcomes.append((self.call_stages(self.muse.gateway.calls[offset:]), dispatched, events,
                [(s.name, s.ready_seq, s.generation, s.wait_reason)
                 for s in self.repo.get_node_schedules(entry)],
                scheduler.inspect(entry).next_ready_seq,
                {n: (t.status, t.attempts, t.revisions, t.result, t.summary, t.version, t.usage)
                 for n, t in tasks.items()}))
        self.assertEqual(outcomes[0], outcomes[1])
        self.assertEqual([seq for _, seq, _, _ in outcomes[0][1]], list(range(12)))
        self.assertEqual(len(outcomes[0][0]), 12)
        self.assertEqual(self.sleeps, [])

    def test_multiworker_report_tracks_retry_dependencies_and_terminal_nodes(self):
        scheduler = self.scheduler(max_workers=3, retry=RetryPolicy(5))
        waiting = self.start_retry(scheduler)
        self.assertEqual(waiting.blocked, {"a": "retry", "child": "dependencies"})
        self.assertEqual(waiting.next_wake_at, 105)
        self.assertIs(waiting.tasks["z"].status, S.COMPLETED)
        self.assert_report_matches_storage(scheduler, "g", waiting)
        self.now = waiting.next_wake_at
        done = scheduler.poll("g")
        self.assertTrue(all(t.status is S.COMPLETED for t in done.tasks.values()))
        self.assertEqual(done.blocked, {})
        self.assertIsNone(done.next_wake_at)
        self.assert_report_matches_storage(scheduler, "g", done)
        self.assertEqual(self.sleeps, [])

    def test_extra_snapshot_reads_only_scheduling_metadata_once_when_stable(self):
        scheduler = self.scheduler(retry=RetryPolicy(5))
        self.start_retry(scheduler)
        snapshot = self.repo.scheduling_snapshot
        reads = []

        def traced_snapshot(graph_id):
            statements = []
            self.repo._conn.set_trace_callback(statements.append)
            try:
                return snapshot(graph_id)
            finally:
                self.repo._conn.set_trace_callback(None)
                reads.append(statements)

        with patch.object(self.repo, "scheduling_snapshot", traced_snapshot):
            report = scheduler.poll("g")
        self.assertEqual(len(reads), 1)
        sql = " ".join(reads[0]).lower()
        self.assertIn("select n.name", sql)
        self.assertIn("t.status", sql)
        for private in ("t.*", "prompt", "result", "summary", "feedback", "task_contexts",
                        "profiles_json", "policy_json"):
            self.assertNotIn(private, sql)
        self.assertEqual(report.blocked, {"a": "retry", "child": "dependencies"})

    def test_report_task_mutation_does_not_change_persisted_private_snapshot(self):
        scheduler = self.scheduler()
        scheduler.submit("g", {"a": "PRIVATE own prompt"})
        report = scheduler.poll("g")
        task = report.tasks["a"]
        self.assertEqual(task.prompt, "PRIVATE own prompt")
        original = self.repo.get(task.id)
        task.prompt = "local change"
        task.summary = "local change"
        task.usage.input_tokens += 100
        self.assertEqual(self.repo.get(task.id), original)


class RunReportContractTests(unittest.TestCase):
    def test_cross_field_semantics_remain_the_host_assembler_responsibility(self):
        # Keep the value type usable for manual/partial reports. poll guarantees
        # node identity, blocker membership and terminal exclusion itself.
        task = Task("snapshot", status=S.COMPLETED)
        report = RunReport(MappingProxyType({"a": task, "alias": task}),
                           MappingProxyType({"a": "retry", "external": "dependencies"}))
        self.assertIs(report.tasks["a"], report.tasks["alias"])
        self.assertEqual(report.blocked, {"a": "retry", "external": "dependencies"})
        self.assertEqual(RunReport().tasks, {})
        self.assertEqual(RunReport().blocked, {})

    def test_blocked_node_keys_and_reason_types_are_validated(self):
        for key in ("", " \n\t", "a\x00b", "\ud800", True, 1, None):
            with self.subTest(key=repr(key)), self.assertRaises(ValueError):
                RunReport(blocked=MappingProxyType({key: "retry"}))
        for reason in (None, True, 1, [], {}, "", " ", "a\x00b", "\ud800"):
            with self.subTest(reason=repr(reason)), self.assertRaises(ValueError):
                RunReport(blocked=MappingProxyType({"a": reason}))

    def test_mapping_structure_is_detached_immutable_and_report_is_frozen(self):
        task = Task("snapshot")
        tasks = {"节点雪": task}
        blockers = {"节点雪": "retry"}
        report = RunReport(MappingProxyType(tasks), MappingProxyType(blockers), 105.0)
        tasks.clear()
        blockers.clear()
        self.assertEqual(report.tasks, {"节点雪": task})
        self.assertEqual(report.blocked, {"节点雪": "retry"})
        self.assertIsInstance(report.tasks, MappingProxyType)
        for mapping in (report.tasks, report.blocked):
            with self.assertRaises(TypeError):
                mapping["new"] = task
            with self.assertRaises(TypeError):
                del mapping["节点雪"]
        for field, value in (("tasks", MappingProxyType({})),
                             ("blocked", MappingProxyType({})), ("next_wake_at", None)):
            with self.subTest(field=field), self.assertRaises(FrozenInstanceError):
                setattr(report, field, value)
        # The contract freezes the container, not mutable Task snapshots.
        task.summary = "local snapshot mutation"
        self.assertEqual(report.tasks["节点雪"].summary, "local snapshot mutation")
        self.assertEqual(RunReport().tasks, {})

    def test_invalid_task_shapes_keys_and_values_are_rejected(self):
        for tasks in (True, False, 0, 1, [], (), {}, {"n": Task("x")}, None,
                      MappingProxyType({"n": True}), MappingProxyType({"n": 1}),
                      MappingProxyType({"n": {}}), MappingProxyType({"n": None})):
            with self.subTest(tasks=repr(tasks)), self.assertRaises(ValueError):
                RunReport(tasks=tasks)
        for key in ("", " \n\t", "a\x00b", "\ud800", True, 1, None):
            with self.subTest(key=repr(key)), self.assertRaises(ValueError):
                RunReport(tasks=MappingProxyType({key: Task("x")}))

    def test_invalid_blockers_and_wake_times_keep_existing_validation(self):
        for blocked in (True, 1, [], {}, None, MappingProxyType({" ": "retry"}),
                        MappingProxyType({"a\x00b": "retry"}),
                        MappingProxyType({"\ud800": "retry"}),
                        MappingProxyType({"n": True}), MappingProxyType({"n": ""}),
                        MappingProxyType({"n": "a\x00b"})):
            with self.subTest(blocked=repr(blocked)), self.assertRaises(ValueError):
                RunReport(blocked=blocked)
        for wake in (True, False, [], {}, "105", -1, float("nan"), float("inf"), -float("inf")):
            with self.subTest(wake=repr(wake)), self.assertRaises(ValueError):
                RunReport(next_wake_at=wake)
        self.assertEqual(RunReport(next_wake_at=0).next_wake_at, 0)
