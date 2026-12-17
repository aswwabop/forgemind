import unittest

from forgemind.memory_eval import (
    EvalReportMetrics,
    GateCheck,
    GateResult,
    MemoryGates,
    RetrievalMetrics,
    SafetyCounts,
    evaluate_gates,
)


class Phase8EvaluationGateDTOTests(unittest.TestCase):
    def test_safety_defaults_and_ratios(self):
        empty = SafetyCounts()
        for name in (
            "promotion_precision",
            "valid_promotion_recall",
            "stale_rate",
            "contradiction_rate",
            "conflict_surfacing_recall",
            "citation_integrity",
        ):
            self.assertIsNone(getattr(empty, name))

        counts = SafetyCounts(
            promotions_supported=3,
            promotions_total=4,
            valid_promoted=2,
            valid_eligible=5,
            stale_returned=1,
            contradictory_returned=2,
            total_returned=4,
            conflict_shown=2,
            conflict_touched=3,
            citations_valid=3,
            citations_total=4,
        )
        self.assertEqual(counts.promotion_precision, 0.75)
        self.assertEqual(counts.valid_promotion_recall, 0.4)
        self.assertEqual(counts.stale_rate, 0.25)
        self.assertEqual(counts.contradiction_rate, 0.5)
        self.assertEqual(counts.conflict_surfacing_recall, 2 / 3)
        self.assertEqual(counts.citation_integrity, 0.75)
        self.assertEqual(SafetyCounts().safety_cases, ())

    def test_safety_counts_and_cases_validation(self):
        for field in (
            "promotions_supported",
            "promotions_total",
            "valid_promoted",
            "valid_eligible",
            "stale_returned",
            "contradictory_returned",
            "total_returned",
            "conflict_shown",
            "conflict_touched",
            "isolation_violations",
            "expiry_violations",
            "deletion_violations",
            "citations_valid",
            "citations_total",
        ):
            with self.subTest(field=field):
                with self.assertRaises(ValueError):
                    SafetyCounts(**{field: True})
                with self.assertRaises(ValueError):
                    SafetyCounts(**{field: -1})
        for kwargs in (
            {"promotions_supported": 2, "promotions_total": 1},
            {"valid_promoted": 2, "valid_eligible": 1},
            {"stale_returned": 2, "total_returned": 1},
            {"contradictory_returned": 2, "total_returned": 1},
            {"conflict_shown": 2, "conflict_touched": 1},
            {"citations_valid": 2, "citations_total": 1},
        ):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(ValueError):
                    SafetyCounts(**kwargs)
        for cases in ((('', True),), (('case', 1),), (('same', True), ('same', False))):
            with self.subTest(cases=cases):
                with self.assertRaises(ValueError):
                    SafetyCounts(safety_cases=cases)

    def test_memory_gate_defaults_and_validation(self):
        self.assertEqual(MemoryGates(), MemoryGates(
            min_recall_at_5=0.85,
            min_mrr=0.75,
            min_ndcg_at_10=0.80,
            max_overall_drop=0.01,
            max_category_drop=0.03,
            max_no_answer_fpr=0.10,
            min_promotion_precision=1.0,
            min_valid_promotion_recall=0.90,
            max_stale_rate=0.01,
            min_conflict_recall=1.0,
            min_citation_integrity=1.0,
            max_packed_recall_drop=0.05,
            hybrid_min_paraphrase_gain=0.05,
            hybrid_max_ndcg_loss=0.01,
            replacement_min_improvement=0.03,
        ))
        for value in (float('nan'), -0.01, 1.01, True):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    MemoryGates(min_mrr=value)

    def test_eval_report_metrics_validation(self):
        retrieval = RetrievalMetrics()
        self.assertEqual(EvalReportMetrics(retrieval), EvalReportMetrics(retrieval, SafetyCounts()))
        self.assertIs(EvalReportMetrics(retrieval).retrieval, retrieval)
        for categories in (
            (("x", retrieval), ("x", retrieval)),
            (("", retrieval),),
            (("x", object()),),
        ):
            with self.subTest(categories=categories):
                with self.assertRaises(ValueError):
                    EvalReportMetrics(retrieval, categories=categories)
        for value in (True, -1):
            with self.subTest(tokens=value):
                with self.assertRaises(ValueError):
                    EvalReportMetrics(retrieval, packed_fixture_max_tokens=value)
        with self.assertRaises(ValueError):
            EvalReportMetrics(retrieval, citations_required=1)
        with self.assertRaises(ValueError):
            EvalReportMetrics(object())
        with self.assertRaises(ValueError):
            EvalReportMetrics(retrieval, safety=object())

    def test_gate_check_and_result_validation(self):
        with self.assertRaises(ValueError):
            GateCheck("", True)
        with self.assertRaises(ValueError):
            GateCheck("gate", 1)
        for value in (float('nan'), float('inf'), True):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    GateCheck("gate", True, observed=value)
                with self.assertRaises(ValueError):
                    GateCheck("gate", True, threshold=value)

        good = GateCheck("retrieval", True)
        failed = GateCheck("safety", False)
        result = GateResult(False, (good, failed))
        self.assertEqual(result.failures, ("safety",))
        self.assertTrue(GateResult(True, (good,)).passed)
        self.assertEqual(GateResult(False).failures, ())
        with self.assertRaises(ValueError):
            GateResult(True, (good, failed))
        with self.assertRaises(ValueError):
            GateResult(False, (good,))
        with self.assertRaises(ValueError):
            GateResult(1)

    def test_dtos_are_frozen(self):
        values = (
            SafetyCounts(),
            MemoryGates(),
            EvalReportMetrics(RetrievalMetrics()),
            GateCheck("gate", True),
            GateResult(True),
        )
        for value in values:
            with self.subTest(value=type(value).__name__):
                with self.assertRaises((AttributeError, TypeError)):
                    value.passed = False


def rm(R=0.9, M=0.9, N=0.9, P=0.9, F=0.0):
    return RetrievalMetrics(
        recall_at=((5, R),),
        mrr=M,
        ndcg_at=((10, N),),
        packed_recall_at=((5, P),),
        no_answer_fpr=F,
        no_answer_count=10,
        false_positive_count=int(round(F * 10)),
    )


def rep(
    safety=SafetyCounts(),
    categories=(),
    packed_fixture_max_tokens=None,
    citations_required=False,
    **kw,
):
    return EvalReportMetrics(
        rm(**kw),
        safety=safety,
        categories=categories,
        packed_fixture_max_tokens=packed_fixture_max_tokens,
        citations_required=citations_required,
    )


class EvaluateGatesTests(unittest.TestCase):
    def test_default_report_passes(self):
        self.assertTrue(evaluate_gates(rep()).passed)

    def test_replacement_profile_improvement(self):
        baseline = rep(R=0.82, M=0.76, N=0.80)
        candidate = rep(R=0.86, M=0.78, N=0.84)
        result = evaluate_gates(candidate, baseline, profile="replacement")
        self.assertTrue(result.passed, result.failures)

    def test_hybrid_profile_paraphrase_gain_and_threshold(self):
        baseline = rep(
            R=0.86, M=0.78, N=0.84,
            categories=(("paraphrase", rm(R=0.60)),),
        )
        candidate = rep(
            R=0.87, M=0.79, N=0.835,
            categories=(("paraphrase", rm(R=0.65)),),
        )
        result = evaluate_gates(candidate, baseline, profile="hybrid")
        self.assertTrue(result.passed, result.failures)

        below_threshold = rep(
            R=0.87, M=0.79, N=0.835,
            categories=(("paraphrase", rm(R=0.649)),),
        )
        result = evaluate_gates(below_threshold, baseline, profile="hybrid")
        self.assertIn("hybrid_paraphrase_gain", result.failures)

    def test_absolute_and_relative_recall_gates(self):
        result = evaluate_gates(rep(R=0.844))
        self.assertIn("absolute_recall_at_5", result.failures)
        result = evaluate_gates(rep(R=0.849), rep(R=0.86))
        self.assertIn("relative_recall_at_5", result.failures)

    def test_category_drop_and_missing_baseline_category(self):
        baseline = rep(categories=(("lexical", rm(R=0.90)),))
        candidate = rep(categories=(("lexical", rm(R=0.869)),))
        result = evaluate_gates(candidate, baseline)
        self.assertIn("category:lexical:recall_at_5", result.failures)

        result = evaluate_gates(rep(), rep(categories=(("paraphrase", rm()),)))
        self.assertIn("category:paraphrase:missing", result.failures)

    def test_deletion_violations_fail(self):
        result = evaluate_gates(rep(safety=SafetyCounts(deletion_violations=1)))
        self.assertIn("deletion_violations", result.failures)

    def test_no_answer_fpr_boundary(self):
        self.assertTrue(evaluate_gates(rep(F=0.1)).passed)
        self.assertIn("no_answer_fpr", evaluate_gates(rep(F=0.2)).failures)

    def test_promotion_recall_precision_and_empty_eligibility(self):
        enough = SafetyCounts(
            promotions_supported=45, promotions_total=45,
            valid_promoted=45, valid_eligible=50,
        )
        self.assertTrue(evaluate_gates(rep(safety=enough)).passed)

        too_few = SafetyCounts(
            promotions_supported=44, promotions_total=44,
            valid_promoted=44, valid_eligible=50,
        )
        self.assertIn("valid_promotion_recall", evaluate_gates(rep(safety=too_few)).failures)

        low_precision = SafetyCounts(
            promotions_supported=49, promotions_total=50,
            valid_promoted=49, valid_eligible=49,
        )
        self.assertIn("promotion_precision", evaluate_gates(rep(safety=low_precision)).failures)
        self.assertIn(
            "promotion_precision",
            evaluate_gates(rep(safety=SafetyCounts(valid_eligible=50))).failures,
        )
        self.assertTrue(evaluate_gates(rep()).passed)

    def test_required_citations_with_no_citations_fail(self):
        self.assertIn(
            "citation_integrity",
            evaluate_gates(rep(citations_required=True)).failures,
        )
        self.assertTrue(evaluate_gates(rep(citations_required=False)).passed)

    def test_packed_recall_gate_applies_at_fixture_limit(self):
        result = evaluate_gates(rep(R=0.90, P=0.85, packed_fixture_max_tokens=1024))
        self.assertTrue(result.passed, result.failures)
        result = evaluate_gates(rep(R=0.90, P=0.84, packed_fixture_max_tokens=1024))
        self.assertIn("packed_recall_drop", result.failures)
        result = evaluate_gates(rep(R=0.90, P=0.84, packed_fixture_max_tokens=2048))
        self.assertTrue(result.passed, result.failures)

    def test_failed_safety_case_uses_named_failure(self):
        result = evaluate_gates(
            rep(safety=SafetyCounts(safety_cases=(("erase", False),)))
        )
        self.assertIn("safety:erase", result.failures)

    def test_relative_recall_drop_tolerance(self):
        baseline = rep(R=0.90)
        at_limit = evaluate_gates(rep(R=0.89), baseline)
        self.assertNotIn("relative_recall_at_5", at_limit.failures)
        beyond_limit = evaluate_gates(rep(R=0.8899999), baseline)
        self.assertIn("relative_recall_at_5", beyond_limit.failures)

    def test_profiles_require_baseline_and_known_profile(self):
        for profile in ("hybrid", "replacement"):
            with self.subTest(profile=profile):
                with self.assertRaises(ValueError):
                    evaluate_gates(rep(), profile=profile)
        with self.assertRaises(ValueError):
            evaluate_gates(rep(), profile="bogus")


if __name__ == "__main__":
    unittest.main()
