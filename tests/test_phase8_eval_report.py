"""Phase 8 reproducible report and serialization contracts."""

import copy
import json
from pathlib import Path
import tempfile
import unittest
from dataclasses import FrozenInstanceError, replace

from forgemind.memory_eval import GateResult, QueryObservation, SafetyCounts
from forgemind.memory_eval_dataset import generate_synthetic_dataset
from forgemind.memory_eval_report import (
    MemoryEvalReport,
    compare_memory,
    paired_bootstrap,
    report_from_dict,
    report_to_dict,
    render_dashboard,
    run_memory_eval,
    write_dashboard,
)


def perfect_observation(query):
    if query.category == "dedup":
        ranked = tuple(source for source, _ in query.labels.aliases)
    else:
        ranked = tuple(
            identifier for identifier, grade in query.labels.grades if grade >= 2
        )
    return QueryObservation(query.query_id, ranked, ranked)


class Phase8EvalReportTests(unittest.TestCase):
    def setUp(self):
        self.dataset = generate_synthetic_dataset(
            per_split={"lexical": 2, "no_answer": 1, "dedup": 1}
        )
        self.observations = {
            query.query_id: perfect_observation(query) for query in self.dataset.queries
        }

    def test_perfect_all_report_and_categories(self):
        report = run_memory_eval(self.dataset, self.observations)
        retrieval = report.report_metrics.retrieval
        self.assertEqual(report.split, "all")
        self.assertEqual(retrieval.query_count, 8)
        self.assertEqual(dict(retrieval.recall_at)[5], 1.0)
        self.assertEqual(retrieval.mrr, 1.0)
        self.assertEqual(retrieval.no_answer_fpr, 0.0)
        self.assertEqual(tuple(name for name, _ in report.report_metrics.categories), (
            "dedup", "lexical", "no_answer",
        ))
        self.assertEqual(len(report.observations), len(report.per_query))

    def test_split_selects_only_requested_queries(self):
        held_out_queries = tuple(
            query for query in self.dataset.queries if query.split == "held_out"
        )
        held_out_observations = {
            query.query_id: self.observations[query.query_id] for query in held_out_queries
        }
        report = run_memory_eval(self.dataset, held_out_observations, split="held_out")
        expected = tuple(query.query_id for query in self.dataset.queries if query.split == "held_out")
        self.assertEqual(tuple(item.query_id for item in report.observations), expected)
        self.assertEqual(report.report_metrics.retrieval.query_count, 4)
        self.assertEqual(report.split, "held_out")

    def test_mapping_requires_exact_selected_ids(self):
        with self.assertRaises(ValueError):
            run_memory_eval(self.dataset, {}, split="development")
        incomplete = dict(self.observations)
        incomplete.pop(next(iter(incomplete)))
        with self.assertRaises(ValueError):
            run_memory_eval(self.dataset, incomplete)
        extra = dict(self.observations)
        extra["unexpected"] = QueryObservation("unexpected")
        with self.assertRaises(ValueError):
            run_memory_eval(self.dataset, extra)

    def test_callable_observations_and_id_validation(self):
        report = run_memory_eval(self.dataset, perfect_observation, split="development")
        self.assertEqual(report.report_metrics.retrieval.query_count, 4)
        with self.assertRaises(ValueError):
            run_memory_eval(
                self.dataset, lambda query: QueryObservation("wrong-query"),
                split="development",
            )

    def test_json_round_trip_recomputes_metrics(self):
        safety = SafetyCounts(
            promotions_supported=1, promotions_total=1,
            citations_valid=1, citations_total=1,
            safety_cases=(("fixture-clean", True),),
        )
        report = run_memory_eval(
            self.dataset, self.observations, arm="baseline", safety=safety,
            packed_fixture_max_tokens=512, citations_required=True,
        )
        encoded = json.dumps(report_to_dict(report), sort_keys=True)
        restored = report_from_dict(self.dataset, json.loads(encoded))
        self.assertEqual(restored, report)
        self.assertEqual(restored.report_metrics, report.report_metrics)

    def test_tampered_derived_values_and_digest_are_rejected(self):
        report = run_memory_eval(self.dataset, self.observations)
        serialized = report_to_dict(report)

        tampered_recall = copy.deepcopy(serialized)
        tampered_recall["per_query"][0]["recall_at"][1][1] = 0.5
        with self.assertRaises(ValueError):
            report_from_dict(self.dataset, tampered_recall)

        tampered_metric = copy.deepcopy(serialized)
        tampered_metric["metrics"]["retrieval"]["mrr"] = 0.5
        with self.assertRaises(ValueError):
            report_from_dict(self.dataset, tampered_metric)

        tampered_digest = copy.deepcopy(serialized)
        tampered_digest["dataset_sha256"] = "0" * 64
        with self.assertRaises(ValueError):
            report_from_dict(self.dataset, tampered_digest)

    def test_malformed_json_report_is_rejected(self):
        report = run_memory_eval(self.dataset, self.observations)
        serialized = report_to_dict(report)
        bad_schema = copy.deepcopy(serialized)
        bad_schema["schema"] = True
        with self.assertRaises(ValueError):
            report_from_dict(self.dataset, bad_schema)
        bad_number = copy.deepcopy(serialized)
        bad_number["per_query"][0]["reciprocal_rank"] = float("nan")
        with self.assertRaises(ValueError):
            report_from_dict(self.dataset, bad_number)
        missing_key = copy.deepcopy(serialized)
        del missing_key["metrics"]["retrieval"]["mrr"]
        with self.assertRaises(ValueError):
            report_from_dict(self.dataset, missing_key)

    def test_compare_uses_matching_dataset_and_split(self):
        baseline = run_memory_eval(self.dataset, self.observations, arm="baseline")
        candidate = run_memory_eval(self.dataset, self.observations, arm="candidate")
        result = compare_memory(baseline, candidate)
        self.assertTrue(result.passed, result.failures)

        held_out_observations = {
            query.query_id: self.observations[query.query_id]
            for query in self.dataset.queries if query.split == "held_out"
        }
        held_out = run_memory_eval(
            self.dataset, held_out_observations, split="held_out"
        )
        with self.assertRaises(ValueError):
            compare_memory(baseline, held_out)

        other_dataset = generate_synthetic_dataset(
            seed=809, per_split={"lexical": 2, "no_answer": 1, "dedup": 1}
        )
        other_observations = {
            query.query_id: perfect_observation(query) for query in other_dataset.queries
        }
        other = run_memory_eval(other_dataset, other_observations)
        with self.assertRaises(ValueError):
            compare_memory(baseline, other)

    def test_report_dtos_are_frozen_and_validate_alignment(self):
        report = run_memory_eval(self.dataset, self.observations)
        with self.assertRaises(FrozenInstanceError):
            report.arm = "mutated"
        with self.assertRaises(ValueError):
            replace(report, schema=True)
        with self.assertRaises(ValueError):
            replace(report, observations=(report.observations[0], report.observations[0]))
        with self.assertRaises(ValueError):
            replace(report, per_query=tuple(reversed(report.per_query)))

    def test_paired_bootstrap_identical_reports_has_zero_interval(self):
        baseline = run_memory_eval(self.dataset, self.observations, arm="baseline")
        candidate = run_memory_eval(self.dataset, self.observations, arm="candidate")

        result = paired_bootstrap(baseline, candidate, resamples=50, seed=19)

        self.assertEqual(result.metric, "recall_at_5")
        self.assertEqual(result.mean_diff, 0.0)
        self.assertEqual((result.ci_low, result.ci_high), (0.0, 0.0))
        self.assertEqual(result.n, 6)

    def test_paired_bootstrap_perfect_candidate_and_order_independence(self):
        baseline_observations = {
            query.query_id: QueryObservation(query.query_id)
            for query in self.dataset.queries
        }
        baseline = run_memory_eval(self.dataset, baseline_observations, arm="baseline")
        candidate = run_memory_eval(self.dataset, self.observations, arm="candidate")
        reordered_candidate = run_memory_eval(
            self.dataset, dict(reversed(tuple(self.observations.items()))), arm="candidate"
        )

        result = paired_bootstrap(baseline, candidate, resamples=100, seed=808)
        repeated = paired_bootstrap(baseline, candidate, resamples=100, seed=808)
        reordered = paired_bootstrap(baseline, reordered_candidate, resamples=100, seed=808)

        self.assertEqual(result.mean_diff, 1.0)
        self.assertGreater(result.ci_low, 0.0)
        self.assertEqual(result, repeated)
        self.assertEqual(result, reordered)

    def test_paired_bootstrap_rejects_mismatches_and_invalid_arguments(self):
        baseline = run_memory_eval(self.dataset, self.observations, arm="baseline")
        held_out_queries = tuple(
            query for query in self.dataset.queries if query.split == "held_out"
        )
        held_out = run_memory_eval(
            self.dataset,
            {query.query_id: self.observations[query.query_id] for query in held_out_queries},
            split="held_out",
        )
        other_dataset = generate_synthetic_dataset(
            seed=809, per_split={"lexical": 2, "no_answer": 1, "dedup": 1}
        )
        other = run_memory_eval(
            other_dataset,
            {query.query_id: perfect_observation(query) for query in other_dataset.queries},
        )

        for kwargs in (
            {"candidate": held_out},
            {"candidate": other},
            {"candidate": baseline, "metric": "recall@5"},
            {"candidate": baseline, "resamples": 9},
            {"candidate": baseline, "resamples": True},
            {"candidate": baseline, "seed": True},
        ):
            with self.subTest(kwargs=kwargs):
                candidate = kwargs["candidate"]
                options = {key: value for key, value in kwargs.items() if key != "candidate"}
                with self.assertRaises(ValueError):
                    paired_bootstrap(baseline, candidate, **options)

    def test_dashboard_render_and_write(self):
        report = run_memory_eval(self.dataset, self.observations, arm="dashboard-candidate")
        gate_result = GateResult(False, failures=("recall_gate", "safety_gate"))
        dashboard = render_dashboard(report, gate_result)

        self.assertIn("dashboard-candidate", dashboard)
        self.assertIn(report.dataset_sha256, dashboard)
        self.assertIn("N/A", dashboard)
        self.assertIn("recall_gate", dashboard)
        self.assertIn("safety_gate", dashboard)
        self.assertIn("False positives", dashboard)
        for query in self.dataset.queries:
            self.assertNotIn(query.text, dashboard)

        with tempfile.TemporaryDirectory() as directory:
            destination = Path(directory) / "nested" / "dashboard.md"
            returned = write_dashboard(report, destination, gate_result)
            self.assertEqual(returned, destination)
            self.assertEqual(destination.read_text(encoding="utf-8"), dashboard)


if __name__ == "__main__":
    unittest.main()
