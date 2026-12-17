import unittest

from forgemind.memory_eval_task import (
    CalibrationProfile,
    CallAccounting,
    CapExceeded,
    Citation,
    LiveCapPlanner,
    TaskCase,
    TaskOutcome,
    calibration_report,
    evaluate_task,
)


class CitationTests(unittest.TestCase):
    def test_validation(self):
        digest = "a" * 64
        self.assertEqual(Citation("m", digest, 0, 1).end, 1)
        for args in (
            ("", digest, 0, 1),
            ("m", "A" * 64, 0, 1),
            ("m", digest, True, 1),
            ("m", digest, 1, 1),
        ):
            with self.subTest(args=args), self.assertRaises(ValueError):
                Citation(*args)

    def test_evaluation_integrity_and_failures(self):
        digest = "a" * 64
        valid = {"m": (digest, 10), "other": ("b" * 64, 5)}

        case = TaskCase("c", "yes")
        approved_wrong = TaskOutcome("c", "no", reviewer_approved=True)
        result = evaluate_task(case, approved_wrong, valid)
        self.assertFalse(result.passed)
        self.assertEqual(result.failures, ("wrong_answer",))

        abstention = evaluate_task(
            TaskCase("abstain", None), TaskOutcome("abstain", ""), valid
        )
        self.assertTrue(abstention.passed)
        self.assertIsNone(abstention.citation_integrity)

        forged = evaluate_task(
            TaskCase("forged", "yes"),
            TaskOutcome("forged", "yes", (Citation("m", "b" * 64, 0, 1),)),
            valid,
        )
        self.assertEqual(forged.failures, ("invalid_citation",))
        self.assertEqual(forged.citation_integrity, 0.0)

        complete = evaluate_task(
            TaskCase("conflict", "yes", conflict_ids=("m", "other")),
            TaskOutcome(
                "conflict",
                "yes",
                (Citation("m", digest, 0, 1), Citation("other", "b" * 64, 1, 2)),
            ),
            valid,
        )
        self.assertTrue(complete.passed)

        incomplete = evaluate_task(
            TaskCase("conflict", "yes", conflict_ids=("m", "other")),
            TaskOutcome("conflict", "yes", (Citation("m", digest, 0, 1),)),
            valid,
        )
        self.assertIn("incomplete_conflict", incomplete.failures)

        evidence = evaluate_task(
            TaskCase("evidence", "yes", requires_evidence=True),
            TaskOutcome("evidence", "yes"),
            valid,
        )
        self.assertIn("missing_citation", evidence.failures)

        with self.assertRaises(ValueError):
            evaluate_task(case, TaskOutcome("different", "yes"), valid)


class CalibrationTests(unittest.TestCase):
    def test_report_brier_bins_and_sorting(self):
        reports = calibration_report(
            [("z", 0.8, 1), ("a", 0.2, 0), ("z", 0.2, 0), ("a", 0.8, 1)],
            bins=2,
        )
        self.assertEqual([report.profile for report in reports], ["a", "z"])
        self.assertAlmostEqual(reports[0].brier, 0.04)
        self.assertEqual(reports[0].bins, ((1, 0), (1, 1)))
        self.assertFalse(reports[0].calibrator_allowed)

    def test_held_out_threshold_and_validation(self):
        samples = [("p", 0.5, index % 2) for index in range(200)]
        report = calibration_report(samples, held_out=True)[0]
        self.assertTrue(report.calibrator_allowed)
        self.assertEqual(report.n, 200)
        with self.assertRaises(ValueError):
            calibration_report([])
        with self.assertRaises(ValueError):
            calibration_report([("p", True, 1)])
        with self.assertRaises(ValueError):
            calibration_report([("p", 0.5, 2)])


class AccountingTests(unittest.TestCase):
    def test_totals_and_cost(self):
        accounting = CallAccounting(
            base_input_tokens=40,
            pack_tokens=12,
            output_tokens=8,
            returned_input_tokens=52,
        )
        self.assertEqual(accounting.total_input_tokens, 52)
        self.assertEqual(accounting.total_tokens, 60)
        self.assertAlmostEqual(accounting.cost_usd(1, 2), 0.000068)

    def test_validation(self):
        with self.assertRaises(ValueError):
            CallAccounting(output_tokens=True)
        with self.assertRaises(ValueError):
            CallAccounting(retrieval_ms=float("inf"))
        with self.assertRaises(ValueError):
            CallAccounting().cost_usd(-1, 2)


class LiveCapPlannerTests(unittest.TestCase):
    def planner(self, **kwargs):
        defaults = dict(
            max_tasks=1,
            arms=1,
            max_calls_per_task_arm=1,
            max_tokens=100,
            max_usd=10.0,
            input_price_per_million=1_000_000,
            output_price_per_million=1_000_000,
        )
        defaults.update(kwargs)
        return LiveCapPlanner(**defaults)

    def test_reservation_and_call_cap(self):
        planner = self.planner()
        self.assertEqual(planner.max_calls, 1)
        self.assertEqual(planner.reserve(2, 3), 5.0)
        self.assertEqual(planner.calls, 1)
        self.assertEqual(planner.reserved_tokens, 5)
        with self.assertRaises(CapExceeded):
            planner.reserve(0, 0)
        self.assertEqual(planner.calls, 1)

    def test_missing_prices_and_token_cap(self):
        with self.assertRaises(ValueError):
            LiveCapPlanner()
        planner = self.planner(max_tokens=2)
        with self.assertRaises(CapExceeded):
            planner.reserve(2, 1)
        self.assertEqual(planner.calls, 0)
        self.assertEqual(planner.reserved_tokens, 0)

    def test_usd_cap_and_failure_stopping(self):
        planner = self.planner(max_usd=0.5)
        with self.assertRaises(CapExceeded):
            planner.reserve(1, 0)
        self.assertEqual(planner.calls, 0)

        bounded = self.planner()
        bounded.record_failure(bounded=True)
        self.assertFalse(bounded.stopped)
        bounded.reserve(0, 0)

        unbounded = self.planner()
        unbounded.record_failure(bounded=False)
        self.assertTrue(unbounded.stopped)
        with self.assertRaises(CapExceeded):
            unbounded.reserve(0, 0)


if __name__ == "__main__":
    unittest.main()
