import math
import unittest

from forgemind.memory_eval import (
    QueryLabels,
    QueryObservation,
    RetrievalMetrics,
    aggregate_metrics,
    category_metrics,
    query_metrics,
)


class Phase8EvaluationMetricsTests(unittest.TestCase):
    def test_hand_check(self):
        labels = QueryLabels("q1", "cat", (("A", 3), ("B", 2), ("C", 2)))
        metrics = query_metrics(labels, QueryObservation("q1", ("X", "B", "A")))
        self.assertEqual(metrics.recall_at, ((1, 0.0), (5, 2 / 3), (10, 2 / 3)))
        self.assertEqual(metrics.reciprocal_rank, 0.5)
        self.assertAlmostEqual(metrics.ndcg_at[1][1], 0.5188972012643011)
        self.assertEqual(metrics.returned_groups, ("X", "B", "A"))

    def test_aggregate_macro_means(self):
        first = (
            QueryLabels("q1", "cat", (("A", 3), ("B", 2), ("C", 2))),
            QueryObservation("q1", ("X", "B", "A")),
        )
        second = (
            QueryLabels("q2", "cat", (("D", 2),)),
            QueryObservation("q2", ("D", "Y")),
        )
        result = aggregate_metrics((first, second))
        self.assertAlmostEqual(dict(result.recall_at)[5], 5 / 6)
        self.assertEqual(result.mrr, 3 / 4)
        grades = [3, 2, 2]
        idcg = sum((2**grade - 1) / math.log2(rank + 1) for rank, grade in enumerate(grades, 1))
        expected = (5.392789260714372 / idcg + 1.0) / 2
        self.assertAlmostEqual(dict(result.ndcg_at)[10], expected)

    def test_alias_dedup_and_returned_groups(self):
        labels = QueryLabels("q", "c", (("A", 3), ("B", 2)), (("B2", "B"),))
        metrics = query_metrics(labels, QueryObservation("q", ("B2", "B", "A")))
        self.assertEqual(metrics.returned_groups, ("B", "A"))
        self.assertEqual(dict(metrics.recall_at)[1], 0.5)

    def test_alias_validation(self):
        with self.assertRaises(ValueError):
            QueryLabels("q", "c", (("A", 2),), (("X", "Y"),))
        with self.assertRaises(ValueError):
            QueryLabels("q", "c", (("A", 2),), (("X", "Y"), ("Y", "X")))
        with self.assertRaises(ValueError):
            QueryLabels("q", "c", (("A", 2),), (("X", "Y"), ("X", "A")))
        with self.assertRaises(ValueError):
            QueryLabels("q", "c", (("A", 2),), (("X", "W"), ("Y", "X"), ("Z", "Y")))

    def test_grade_one_only_has_ndcg_but_is_not_answerable(self):
        labels = QueryLabels("q", "c", (("A", 1),))
        metrics = query_metrics(labels, QueryObservation("q", ("A",)))
        self.assertFalse(metrics.answerable)
        self.assertIsNone(metrics.reciprocal_rank)
        self.assertTrue(all(value is None for _, value in metrics.recall_at))
        self.assertIsNotNone(dict(metrics.ndcg_at)[1])

    def test_no_answer_false_positive_and_aggregate_counts(self):
        empty = (QueryLabels("empty", "c", (), no_answer=True), QueryObservation("empty"))
        returned = (QueryLabels("returned", "c", (), no_answer=True), QueryObservation("returned", ("X",)))
        empty_metrics = query_metrics(*empty)
        returned_metrics = query_metrics(*returned)
        self.assertFalse(empty_metrics.false_positive)
        self.assertTrue(returned_metrics.false_positive)
        result = aggregate_metrics((empty, returned))
        self.assertEqual(result.no_answer_count, 2)
        self.assertEqual(result.false_positive_count, 1)
        self.assertEqual(result.no_answer_fpr, 0.5)
        self.assertIsNone(result.mrr)

    def test_idcg_zero_and_empty_answerable_counts(self):
        pairs = tuple(
            (QueryLabels(name, "c", (("A", 0),)), QueryObservation(name))
            for name in ("q1", "q2")
        )
        result = aggregate_metrics(pairs)
        self.assertEqual(result.answerable_count, 0)
        self.assertEqual(result.idcg_zero_count, 2)
        self.assertEqual(result.ndcg_count, 0)
        self.assertIsNone(result.ndcg_at[0][1])

    def test_packed_recall(self):
        labels = QueryLabels("q", "c", (("A", 2), ("B", 2)))
        metrics = query_metrics(labels, QueryObservation("q", ("A", "B"), ("A",)))
        self.assertEqual(dict(metrics.recall_at)[5], 1.0)
        self.assertEqual(dict(metrics.packed_recall_at)[5], 0.5)

    def test_basic_validation(self):
        with self.assertRaises(ValueError):
            QueryLabels("", "c")
        with self.assertRaises(ValueError):
            QueryLabels("q", "")
        with self.assertRaises(ValueError):
            QueryLabels("q", "c", (("A", True),))
        with self.assertRaises(ValueError):
            QueryLabels("q", "c", (("A", 4),))
        with self.assertRaises(ValueError):
            QueryLabels("q", "c", (("A", 2), ("A", 1)))
        with self.assertRaises(ValueError):
            QueryLabels("q", "c", (("A", 1),), no_answer=True)
        with self.assertRaises(ValueError):
            QueryObservation("q", ("",))

    def test_query_and_ks_validation(self):
        labels = QueryLabels("q", "c", (("A", 2),))
        with self.assertRaises(ValueError):
            query_metrics(labels, QueryObservation("other"))
        for ks in ((), (0,), (True,), (1, 1)):
            with self.assertRaises(ValueError):
                query_metrics(labels, QueryObservation("q"), ks)
        with self.assertRaises(ValueError):
            aggregate_metrics(())
        with self.assertRaises(ValueError):
            aggregate_metrics(((labels, QueryObservation("q")), (labels, QueryObservation("q"))))

    def test_retrieval_metrics_validation_and_frozen(self):
        with self.assertRaises(ValueError):
            RetrievalMetrics(recall_at=((1, 1.1),))
        with self.assertRaises(ValueError):
            RetrievalMetrics(recall_at=((1, float("nan")),))
        with self.assertRaises(ValueError):
            RetrievalMetrics(mrr=True)
        with self.assertRaises(ValueError):
            RetrievalMetrics(query_count=True)
        with self.assertRaises(ValueError):
            RetrievalMetrics(no_answer_count=1, false_positive_count=2)
        metrics = RetrievalMetrics()
        with self.assertRaises((AttributeError, TypeError)):
            metrics.mrr = 0.5

    def test_category_metrics_sorted_and_split(self):
        pairs = (
            (QueryLabels("q2", "z", (("A", 2),)), QueryObservation("q2", ("A",))),
            (QueryLabels("q1", "a", (("A", 2),)), QueryObservation("q1")),
        )
        result = category_metrics(pairs)
        self.assertEqual(tuple(category for category, _ in result), ("a", "z"))
        self.assertEqual(dict(result[0][1].recall_at)[1], 0.0)
        self.assertEqual(dict(result[1][1].recall_at)[1], 1.0)


if __name__ == "__main__":
    unittest.main()
