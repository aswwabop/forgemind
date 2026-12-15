import io
import json
import sqlite3
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from itertools import count
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from forgemind import evaluation as ev
from forgemind.core.errors import GatewayError
from forgemind.core.models import ModelRequest
from forgemind.gateway import MockGateway


def benchmark(factory=ev.ReplayGateway):
    return ev.run_suite(factory, clock=count(step=2_000_000).__next__)


def change(report, index=0, **changes):
    rows = list(report.outcomes)
    rows[index] = replace(rows[index], **changes)
    return ev.Report(tuple(rows))


class HarnessTests(unittest.TestCase):
    def test_fixed_suite(self):
        report = benchmark()
        self.assertEqual(
            report.metrics,
            {
                "cases": 6,
                "passed": 6,
                "success_rate": 1,
                "calls": 20,
                "tokens": 375,
                "mean_latency_ms": 2,
                "review_agreement": 1,
            },
        )
        self.assertEqual(report.to_json(), benchmark().to_json())
        self.assertEqual(len({c.expert for c in ev.SUITE}), 5)
        self.assertEqual([r.calls for r in report.outcomes], [3, 5, 4, 2, 3, 3])
        self.assertEqual(report.outcomes[1].reviews, ("revision", "approved"))
        self.assertEqual(report.outcomes[3].status, "failed")
        self.assertTrue(report.outcomes[3].rejection_seen)

    def test_missing_context_and_exhaustion(self):
        case = ev.SUITE[1]
        gateway = ev.ReplayGateway(case)
        request = ModelRequest(model="mock", system="worker", prompt=case.prompt)
        self.assertEqual(gateway.generate(request).text, "5")
        with self.assertRaises(GatewayError):
            gateway.generate(request)
        with self.assertRaises(GatewayError):
            gateway.generate(request)
        with self.assertRaises(GatewayError):
            ev.ReplayGateway(replace(case, replies=())).generate(request)

    def test_false_approval_loses_despite_lower_cost(self):
        def approve(case):
            if case.name == "revision":
                return MockGateway(["5", "APPROVED", "Six."])
            return ev.ReplayGateway(case)

        candidate = benchmark(approve)
        row = candidate.outcomes[1]
        self.assertEqual(row.status, "completed")
        self.assertFalse(row.result_ok)
        self.assertFalse(row.success)
        self.assertEqual(row.agreement, 0)
        self.assertEqual(candidate.metrics["review_agreement"], 5 / 7)
        diff = ev.compare(benchmark(), candidate)
        self.assertLess(diff.deltas["tokens"], 0)
        self.assertEqual(
            diff.regressions,
            ("revision lost success", "revision review agreement decreased"),
        )

    def test_correct_review_wrong_artifact(self):
        report = benchmark(lambda c: MockGateway(["stack", "APPROVED", "Use a queue."]))
        first = report.outcomes[0]
        self.assertEqual(first.agreement, 1)
        self.assertTrue(first.summary_ok)
        self.assertFalse(first.success)

    def test_usage_includes_earlier_calls_on_exception_and_closes_repos(self):
        repos = []
        original = ev.build_controller

        def build(**kwargs):
            controller = original(**kwargs)
            repos.append(controller.repo)
            return controller

        class Broken(ev.ReplayGateway):
            def generate(self, request):
                if "Expert output" in request.prompt:
                    raise RuntimeError("sensitive data")
                return super().generate(request)

        with patch.object(ev, "build_controller", build):
            report = benchmark(
                lambda c: Broken(c) if c.name == "design" else ev.ReplayGateway(c)
            )
        row = report.outcomes[0]
        self.assertTrue(row.error)
        self.assertEqual(row.calls, 2)
        self.assertEqual(row.input_tokens, len(ev.SUITE[0].prompt) // 4 + 1)
        self.assertEqual(row.output_tokens, 2)
        self.assertEqual(report.metrics["passed"], 5)
        self.assertNotIn("sensitive data", report.to_json() + report.markdown())
        self.assertEqual(len(set(repos)), 6)
        for repo in repos:
            with self.assertRaises(sqlite3.ProgrammingError):
                repo.verdicts("absent")

    def test_clock_backwards(self):
        with self.assertRaises(ValueError):
            ev.run_suite(clock=iter([2, 1]).__next__)

    def test_worker_failure_does_not_satisfy_rejection(self):
        report = benchmark(lambda c: ev.ReplayGateway(replace(c, replies=())))
        self.assertEqual(report.metrics["passed"], 0)
        self.assertEqual(report.metrics["review_agreement"], 0)
        self.assertEqual(report.metrics["tokens"], 0)
        self.assertFalse(report.outcomes[3].rejection_seen)


class ReportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.base = benchmark()

    def test_round_trip(self):
        raw = self.base.to_json()
        self.assertEqual(ev.Report.from_json(raw), self.base)
        self.assertIn("6/6 passed", self.base.markdown())
        self.assertIn("| reject | failed | yes |", self.base.markdown())
        for case in ev.SUITE:
            self.assertNotIn(case.prompt, raw)

    def test_inconsistent_data(self):
        for mutate in (
            lambda d: d.update(schema=2),
            lambda d: d.update(suite="other"),
            lambda d: d["metrics"].update(passed=0),
            lambda d: d["outcomes"].pop(),
            lambda d: d["outcomes"].reverse(),
            lambda d: d["outcomes"].append(d["outcomes"][0]),
            lambda d: d["outcomes"][0].update(success=False),
            lambda d: d.update(outcomes=None),
            lambda d: d["outcomes"][0].pop("calls"),
            lambda d: d["outcomes"][0].update(tokens=0),
        ):
            data = json.loads(self.base.to_json())
            mutate(data)
            with self.subTest(data=data), self.assertRaises(ValueError):
                ev.Report.from_json(json.dumps(data))

    def test_invalid_observations(self):
        for fields in (
            {"calls": True},
            {"latency_ns": -1},
            {"input_tokens": 0.2},
            {"output_tokens": -3},
            {"reviews": ("maybe",)},
            {"status": "invalid"},
            {"name": "other"},
            {"route_ok": 1},
            {"calls": 0},
        ):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                change(self.base, **fields)

    def test_each_check_affects_success(self):
        for fields in (
            {"route_ok": False},
            {"summary_ok": False},
            {"calls": 4},
            {"reviews": ()},
            {"result_ok": False},
            {"error": True},
            {"status": "failed"},
            {"rejection_seen": True},
        ):
            with self.subTest(fields=fields):
                self.assertEqual(change(self.base, **fields).metrics["passed"], 5)

    def test_missing_and_extra_decisions(self):
        missing = change(self.base, 1, reviews=("revision",))
        extra = change(self.base, reviews=("approved", "approved"))
        self.assertEqual(missing.metrics["review_agreement"], 6 / 7)
        self.assertEqual(extra.metrics["review_agreement"], 7 / 8)
        self.assertFalse(extra.outcomes[0].success)

    def test_paired_cost_threshold(self):
        a, b = self.base.outcomes[:2]
        report = change(
            change(self.base, input_tokens=a.input_tokens + 2),
            1,
            input_tokens=b.input_tokens - 3,
        )
        diff = ev.compare(self.base, report)
        self.assertEqual(diff.deltas["tokens"], -1)
        self.assertEqual(diff.regressions, ("design used 2 more tokens",))
        self.assertFalse(ev.compare(self.base, report, token_allowance=2).regressions)

    def test_latency_opt_in(self):
        report = change(self.base, latency_ns=8_000_000)
        diff = ev.compare(self.base, report)
        self.assertEqual(diff.deltas["mean_latency_ms"], 1)
        self.assertFalse(diff.regressions)
        self.assertFalse(
            ev.compare(self.base, report, latency_allowance_ms=6).regressions
        )
        self.assertTrue(
            ev.compare(self.base, report, latency_allowance_ms=5).regressions
        )

    def test_allowances(self):
        for invalid in [-1, True, 1.2, float("nan")]:
            with self.assertRaises(ValueError):
                ev.compare(self.base, self.base, token_allowance=invalid)
            with self.assertRaises(ValueError):
                ev.compare(self.base, self.base, latency_allowance_ms=invalid)


class CommandTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = str(Path(directory.name) / "baseline.json")
        self.output = io.StringIO()
        self.enter = redirect_stdout(self.output)
        self.enter.__enter__()
        self.addCleanup(self.enter.__exit__, None, None, None)

    def test_save_and_compare(self):
        self.assertEqual(ev.main(["--json", self.path]), 0)
        self.assertEqual(ev.main(["--baseline", self.path]), 0)
        self.assertIn("Candidate minus baseline", self.output.getvalue())

    def test_regression_exit(self):
        base = benchmark()
        Path(self.path).write_text(change(base, output_tokens=0).to_json())
        self.assertEqual(ev.main(["--baseline", self.path]), 1)
        self.assertIn("Regression in design", self.output.getvalue())
        self.assertEqual(
            ev.main(["--baseline", self.path, "--token-allowance", "10"]), 0
        )

    def test_failed_case_exit_without_baseline(self):
        with patch.object(
            ev, "run_suite", return_value=change(benchmark(), route_ok=False)
        ):
            self.assertEqual(ev.main([]), 1)

    def test_bad_input_and_overwrite(self):
        for args in (
            ["--baseline", self.path],
            ["--latency-allowance-ms", "-1"],
            ["--baseline", self.path, "--json", self.path],
        ):
            with (
                redirect_stderr(io.StringIO()),
                self.assertRaises(SystemExit) as raised,
            ):
                ev.main(args)
            self.assertEqual(raised.exception.code, 2)
            Path(self.path).write_text(benchmark().to_json())
