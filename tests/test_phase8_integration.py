"""Phase 8.8 integration/release: hook, trace, perf, live caps, gates.

Offline only: the live runner is exercised exclusively with a scripted
mocked transport; no network, no default transport, no promotion.
"""
import hashlib
import json
import unittest
from types import SimpleNamespace

from forgemind import evaluation as ev
from forgemind.bootstrap import build_controller
from forgemind.core.models import TaskStatus
from forgemind.gateway import MockGateway
from forgemind.memory_eval_task import Citation, TaskCase, TaskOutcome, evaluate_task
from forgemind.memory_integration import (
    IntegrationError,
    LiveCaps,
    LiveCase,
    LiveExperimentRunner,
    LiveResponse,
    MemoryWorkerHook,
    ModelPrices,
    ProfileGate,
    ProfileMeasurement,
    ScriptedTransport,
    TaskSnapshotTrace,
    evaluate_release,
    measure_perf,
    percentile,
    release_profiles,
    retrieval_pack_provider,
    rss_bytes,
    trace_from_citations,
    trace_from_pack,
)

SENTINEL = "SENTINEL-BODY-9f3c-never-in-trace"
DIGEST = hashlib.sha256(b"cache fact").hexdigest()


def fake_pack(text=None):
    return SimpleNamespace(
        text=text if text is not None else f"[mem:m01:{DIGEST[:8]}] {SENTINEL}",
        groups=(object(),),
        omissions=(object(), object()),
        tokens=42,
        budget=512,
        generation=7,
        trace=SimpleNamespace(ids=("m01",), digests=(DIGEST,), token_counts=(42,)),
    )


class DisabledBaselineTests(unittest.TestCase):
    def test_six_case_baseline_unchanged(self):
        report = ev.run_suite()
        self.assertEqual(len(report.outcomes), 6)
        self.assertTrue(all(o.success for o in report.outcomes))
        self.assertEqual(report.metrics["passed"], 6)

    def test_default_controller_has_no_hook(self):
        controller = build_controller(gateway=MockGateway(["ok", "APPROVED", "done"]))
        self.addCleanup(controller.repo.close)
        self.assertIsNone(controller.memory_hook)
        task = controller.run(controller.submit("Design a cache.").id)
        self.assertIs(task.status, TaskStatus.COMPLETED)
        self.assertEqual(controller.memory_traces, [])

    def test_disabled_hook_never_calls_provider(self):
        calls = []

        def provider(task):
            calls.append(task.id)
            raise AssertionError("disabled provider must not run")

        gateway = MockGateway(["queue", "APPROVED", "Use a queue."])
        controller = build_controller(
            gateway=gateway, memory_hook=MemoryWorkerHook(provider, enabled=False)
        )
        self.addCleanup(controller.repo.close)
        task = controller.run(controller.submit("Design a FIFO buffer.").id)
        self.assertIs(task.status, TaskStatus.COMPLETED)
        self.assertEqual(calls, [])
        self.assertEqual(controller.memory_traces, [])
        self.assertNotIn("[mem:", gateway.calls[0].prompt)


class EnabledHookTests(unittest.TestCase):
    def test_enabled_hook_injects_citation_and_traces_counts_only(self):
        gateway = MockGateway(["queue", "APPROVED", "Use a queue."])
        hook = MemoryWorkerHook(lambda task: fake_pack(), enabled=True)
        controller = build_controller(gateway=gateway, memory_hook=hook)
        self.addCleanup(controller.repo.close)
        task = controller.run(controller.submit("Design a FIFO buffer.").id)
        self.assertIs(task.status, TaskStatus.COMPLETED)
        self.assertIn("[mem:m01:", gateway.calls[0].prompt)
        # Review/summary stages do not receive the worker injection.
        self.assertNotIn(SENTINEL, gateway.calls[1].prompt)
        self.assertEqual(len(controller.memory_traces), 1)
        trace = controller.memory_traces[0]
        self.assertEqual(trace.citation_ids, ("m01",))
        self.assertEqual(trace.token_count, 42)
        self.assertNotIn(SENTINEL, repr(trace))
        self.assertNotIn(SENTINEL, json.dumps(trace.to_dict()))

    def test_enabled_hook_failure_fails_closed_without_leak(self):
        def provider(task):
            raise RuntimeError(SENTINEL)

        controller = build_controller(
            gateway=MockGateway(["queue"]),
            memory_hook=MemoryWorkerHook(provider, enabled=True),
        )
        self.addCleanup(controller.repo.close)
        task = controller.run(controller.submit("Design a FIFO buffer.").id)
        self.assertIs(task.status, TaskStatus.FAILED)
        events = controller.repo.events(task.id)
        self.assertNotIn(SENTINEL, json.dumps(events, default=str))

    def test_enabled_empty_pack_still_traces(self):
        hook = MemoryWorkerHook(lambda task: None, enabled=True)
        injection = hook.prepare(SimpleNamespace(id="t1", prompt="q"))
        self.assertEqual(injection.text, "")
        self.assertEqual(injection.trace.citation_ids, ())

    def test_retrieval_pack_provider_wiring(self):
        seen = {}
        retriever = SimpleNamespace(
            retrieve_fused=lambda q, limit: seen.update(q=q, limit=limit) or "result"
        )
        packer = SimpleNamespace(
            pack=lambda result, **kw: seen.update(result=result, **kw) or fake_pack()
        )
        provider = retrieval_pack_provider(retriever, packer, limit=3, context_window=4096)
        pack = provider(SimpleNamespace(id="t1", prompt="cache question"))
        self.assertEqual(pack.tokens, 42)
        self.assertEqual(seen["q"], "cache question")
        self.assertEqual(seen["limit"], 3)
        with self.assertRaises(IntegrationError):
            retrieval_pack_provider(object(), packer)


class TracePrivacyTests(unittest.TestCase):
    def test_trace_from_pack_allowlist_fields(self):
        trace = trace_from_pack("task-1", fake_pack())
        self.assertEqual(
            set(trace.to_dict()),
            {
                "task_id", "stage", "citation_ids", "digests", "group_count",
                "omission_count", "token_count", "budget", "generation",
                "snapshot_digest",
            },
        )
        self.assertEqual((trace.group_count, trace.omission_count), (1, 2))
        self.assertNotIn(SENTINEL, json.dumps(trace.to_dict()))

    def test_trace_digest_tamper_rejected(self):
        trace = trace_from_pack("task-1", fake_pack())
        with self.assertRaises(IntegrationError):
            TaskSnapshotTrace(
                **{**trace.to_dict(), "citation_ids": ("m02",),
                   "digests": (DIGEST,)}
            )

    def test_trace_from_citations_dedupes(self):
        citation = Citation("m01", DIGEST, 0, 5)
        trace = trace_from_citations("task-1", [citation, citation], token_count=9)
        self.assertEqual(trace.citation_ids, ("m01",))
        self.assertEqual(trace.token_count, 9)

    def test_citation_task_case_pass_and_wrong_approved_answer_fails(self):
        case = TaskCase(
            "c1", "queue", required_citation_ids=("m01",), requires_evidence=True
        )
        valid = {"m01": (DIGEST, 100)}
        good = evaluate_task(
            case,
            TaskOutcome("c1", "queue", (Citation("m01", DIGEST, 0, 5),), True),
            valid,
        )
        self.assertTrue(good.passed)
        self.assertEqual(good.citation_integrity, 1.0)
        # Review approved a wrong remembered answer: exact check still fails.
        wrong = evaluate_task(
            case,
            TaskOutcome("c1", "stack", (Citation("m01", DIGEST, 0, 5),), True),
            valid,
        )
        self.assertFalse(wrong.passed)
        self.assertIn("wrong_answer", wrong.failures)


class PerfTests(unittest.TestCase):
    def test_percentile_nearest_rank(self):
        values = [float(i) for i in range(1, 101)]
        self.assertEqual(percentile(values, 50), 50.0)
        self.assertEqual(percentile(values, 95), 95.0)
        self.assertEqual(percentile([3.0], 95), 3.0)
        with self.assertRaises(IntegrationError):
            percentile([], 95)

    def test_measure_perf_reports_p95_and_rss(self):
        ticks = iter([0.0, 0.001, 0.001, 0.003, 0.003, 0.006])
        report = measure_perf(
            lambda: None, iterations=3, clock=lambda: next(ticks),
            rss=iter([1000, 1500]).__next__,
        )
        self.assertEqual(report.samples_ms, (1.0, 2.0, 3.0))
        self.assertEqual(report.p95_ms, 3.0)
        self.assertEqual(report.rss_delta_bytes, 500)
        self.assertEqual(report.to_dict()["iterations"], 3)

    def test_rss_bytes_real_or_none_and_bounds(self):
        value = rss_bytes()
        self.assertTrue(value is None or value > 0)
        with self.assertRaises(IntegrationError):
            measure_perf(lambda: None, iterations=0)
        with self.assertRaises(IntegrationError):
            measure_perf(lambda: None, iterations=10_001)


def runner(transport, **kw):
    kw.setdefault("opt_in", True)
    kw.setdefault("prices", ModelPrices(1.0, 1.0))
    kw.setdefault("reserve_input_tokens", 100)
    kw.setdefault("reserve_output_tokens", 100)
    return LiveExperimentRunner(transport, **kw)


CASES = [LiveCase("c1", "q1"), LiveCase("c2", "q2")]


class LiveCapTests(unittest.TestCase):
    def test_opt_in_and_transport_and_prices_required(self):
        transport = ScriptedTransport([])
        with self.assertRaises(IntegrationError):
            LiveExperimentRunner(transport)  # not opted in
        with self.assertRaises(IntegrationError):
            LiveExperimentRunner(None, opt_in=True)
        with self.assertRaises(IntegrationError):
            LiveExperimentRunner(transport, opt_in=True)  # dollar cap, no prices
        # No dollar budget -> prices optional.
        LiveExperimentRunner(
            transport, opt_in=True, caps=LiveCaps(max_cost_usd=None)
        )

    def test_caps_cannot_exceed_ceilings(self):
        for kw in (
            {"max_cases": 21}, {"arms": 3}, {"max_calls_per_case_arm": 5},
            {"max_total_calls": 161}, {"max_tokens": 100_001},
            {"max_cost_usd": 2.01},
        ):
            with self.assertRaises(IntegrationError, msg=str(kw)):
                LiveCaps(**kw)
        self.assertEqual(LiveCaps().max_total_calls, 160)

    def test_paired_arms_run_and_report_is_body_free(self):
        transport = ScriptedTransport([LiveResponse(SENTINEL, 10, 5)] * 4)
        report = runner(transport).run(
            CASES, check=lambda case, arm, text: text == SENTINEL
        )
        self.assertEqual(report.calls_dispatched, 4)
        self.assertEqual(report.passed, 4)
        self.assertIsNone(report.stopped_reason)
        self.assertEqual(
            {(o.case_id, o.arm) for o in report.outcomes},
            {("c1", "disabled"), ("c1", "enabled"),
             ("c2", "disabled"), ("c2", "enabled")},
        )
        self.assertNotIn(SENTINEL, json.dumps(report.to_dict()))
        self.assertTrue(all(o.answer_digest for o in report.outcomes))

    def test_arm_order_deterministic_per_seed(self):
        def order():
            transport = ScriptedTransport([LiveResponse("a", 1, 1)] * 4)
            runner(transport, seed=7).run(CASES)
            return [(r.case_id, r.arm) for r in transport.requests]

        self.assertEqual(order(), order())

    def test_token_cap_reserved_before_dispatch(self):
        transport = ScriptedTransport([LiveResponse("a", 100, 100)] * 4)
        # Reservation/actual is 200 tokens; cap 250 admits exactly one.
        report = runner(transport, caps=LiveCaps(max_tokens=250)).run(CASES)
        self.assertEqual(report.calls_dispatched, 1)
        self.assertEqual(len(transport.requests), 1)
        self.assertEqual(report.stopped_reason, "token_cap")

    def test_call_and_cost_caps_stop_dispatch(self):
        transport = ScriptedTransport([LiveResponse("a", 1, 1)] * 4)
        report = runner(
            transport, caps=LiveCaps(max_cases=2, max_total_calls=2)
        ).run(CASES)
        self.assertEqual((report.calls_dispatched, report.stopped_reason), (2, "call_cap"))

        transport = ScriptedTransport([LiveResponse("a", 100, 100)] * 4)
        # Reserve/actual cost = 200/1000 * $1 = $0.20; cap $0.30 admits one.
        report = runner(transport, caps=LiveCaps(max_cost_usd=0.30)).run(CASES)
        self.assertEqual((report.calls_dispatched, report.stopped_reason), (1, "cost_cap"))

    def test_failed_call_charges_reservation_and_stops(self):
        transport = ScriptedTransport([RuntimeError("boom"), LiveResponse("a", 1, 1)])
        report = runner(transport).run(CASES)
        self.assertEqual(report.calls_dispatched, 1)
        self.assertEqual(report.stopped_reason, "failed_call_unresolved_spend")
        self.assertEqual(report.unresolved_reserved_tokens, 200)
        self.assertEqual(report.total_tokens, 200)  # never zero-cost
        self.assertGreater(report.total_cost_usd, 0)

    def test_usage_above_reservation_breaching_cap_stops(self):
        transport = ScriptedTransport([LiveResponse("a", 900, 900)] * 4)
        report = runner(transport, caps=LiveCaps(max_tokens=1000)).run(CASES)
        self.assertEqual(report.calls_dispatched, 1)
        self.assertEqual(report.stopped_reason, "token_cap_exceeded")
        self.assertEqual(report.total_tokens, 1800)

    def test_case_count_over_cap_rejected_before_dispatch(self):
        transport = ScriptedTransport([])
        with self.assertRaises(IntegrationError):
            runner(transport, caps=LiveCaps(max_cases=1, max_total_calls=2)).run(CASES)
        self.assertEqual(transport.requests, [])


class ReleaseGateTests(unittest.TestCase):
    def test_only_profiles_meeting_all_gates_release(self):
        gates = [
            ProfileGate("lexical", max_p95_ms=50, max_rss_bytes=10**9),
            ProfileGate("vector", max_p95_ms=50),
            ProfileGate("unmeasured"),
        ]
        measurements = [
            ProfileMeasurement("lexical", 1.0, 12.0, 10**8, 1.0, 0),
            ProfileMeasurement("vector", 1.0, 80.0, 10**8, 1.0, 0),
        ]
        self.assertEqual(release_profiles(measurements, gates), ("lexical",))
        decisions = {d.profile: d for d in evaluate_release(measurements, gates)}
        self.assertIn("p95_ms", decisions["vector"].reasons)
        self.assertEqual(decisions["unmeasured"].reasons, ("missing_measurement",))

    def test_missing_metric_and_safety_failure_block(self):
        gate = ProfileGate("lexical", max_p95_ms=50)
        for measurement in (
            ProfileMeasurement("lexical", 1.0, None, None, 1.0, 0),
            ProfileMeasurement("lexical", 1.0, 1.0, None, None, 0),
            ProfileMeasurement("lexical", 1.0, 1.0, None, 1.0, 1),
            ProfileMeasurement("lexical", 0.5, 1.0, None, 1.0, 0),
        ):
            self.assertEqual(release_profiles([measurement], [gate]), ())


if __name__ == "__main__":
    unittest.main()
