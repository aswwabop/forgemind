"""Phase 8 synthetic evaluation dataset contracts."""

import unittest
from dataclasses import FrozenInstanceError, replace

from forgemind.memory_eval_dataset import (
    CATEGORIES,
    SPLITS,
    SyntheticMemory,
    dataset_digest,
    generate_synthetic_dataset,
    manifest,
)


class Phase8EvalDatasetTests(unittest.TestCase):
    def test_default_size_counts_and_manifest(self):
        dataset = generate_synthetic_dataset()
        self.assertEqual(len(dataset.queries), 240)
        self.assertEqual(len(dataset.memories), 2 * (60 + 2 * 20 + 2 * 15 + 2 * 15))

        pins = manifest(dataset)
        expected = {
            "lexical": 60,
            "paraphrase": 20,
            "temporal_conflict": 15,
            "dedup": 15,
            "no_answer": 10,
        }
        self.assertEqual(pins["query_count"], 240)
        self.assertEqual(pins["counts"], {
            split: expected.copy() for split in SPLITS
        })
        self.assertEqual(pins["authenticity"], "not_authenticated")
        self.assertEqual(pins["dataset_sha256"], dataset_digest(dataset))
        self.assertEqual(len(pins["dataset_sha256"]), 64)
        self.assertEqual(set(expected), set(CATEGORIES))

    def test_generated_records_are_deterministic_and_secret_free(self):
        dataset = generate_synthetic_dataset()
        again = generate_synthetic_dataset()
        changed_seed = generate_synthetic_dataset(seed=809)
        renamed = replace(dataset, name="renamed-synthetic")
        self.assertEqual(dataset_digest(dataset), dataset_digest(again))
        self.assertNotEqual(dataset_digest(dataset), dataset_digest(changed_seed))
        self.assertNotEqual(dataset_digest(dataset), dataset_digest(renamed))

        for record in (*dataset.memories, *dataset.queries):
            self.assertIn(record.family, record.content if isinstance(record, SyntheticMemory) else record.text)
            text = record.content if isinstance(record, SyntheticMemory) else record.text
            self.assertIn(str(dataset.seed), text)
            if isinstance(record, SyntheticMemory):
                self.assertIn(record.family, record.key)
                self.assertIn(str(dataset.seed), record.key)
                self.assertEqual(record.source_class, "public/check")

    def test_small_counts_apply_to_each_split(self):
        dataset = generate_synthetic_dataset(
            per_split={"lexical": 1, "no_answer": 1}
        )
        self.assertEqual(len(dataset.queries), 4)
        self.assertEqual(len(dataset.memories), 2)
        self.assertEqual(manifest(dataset)["counts"], {
            split: {
                "lexical": 1,
                "paraphrase": 0,
                "temporal_conflict": 0,
                "dedup": 0,
                "no_answer": 1,
            }
            for split in SPLITS
        })
        by_category = {query.category: query for query in dataset.queries if query.split == SPLITS[0]}
        lexical = by_category["lexical"]
        self.assertEqual(lexical.family, f"{SPLITS[0]}-lexical-0")
        self.assertEqual(lexical.query_id, f"q-{SPLITS[0][:3]}-lexical-0")
        self.assertEqual(lexical.labels.grades, ((f"m-{SPLITS[0][:3]}-lexical-0-a", 3),))
        self.assertTrue(by_category["no_answer"].labels.no_answer)
        self.assertEqual(by_category["no_answer"].labels.grades, ())

    def test_category_grading_shapes(self):
        dataset = generate_synthetic_dataset(per_split={
            "lexical": 1, "paraphrase": 1, "temporal_conflict": 1, "dedup": 1,
        })
        queries = {
            (query.split, query.category): query
            for query in dataset.queries
        }
        for split in SPLITS:
            with self.subTest(split=split):
                self.assertEqual(dict(queries[(split, "lexical")].labels.grades), {
                    f"m-{split[:3]}-lexical-0-a": 3,
                })
                self.assertEqual(dict(queries[(split, "paraphrase")].labels.grades), {
                    f"m-{split[:3]}-paraphrase-0-a": 3,
                    f"m-{split[:3]}-paraphrase-0-b": 1,
                })
                self.assertEqual(dict(queries[(split, "temporal_conflict")].labels.grades), {
                    f"m-{split[:3]}-temporal_conflict-0-a": 2,
                    f"m-{split[:3]}-temporal_conflict-0-b": 2,
                })
                self.assertEqual(queries[(split, "dedup")].labels.grades, ((
                    f"m-{split[:3]}-dedup-0-a", 3,
                ),))
                self.assertEqual(queries[(split, "dedup")].labels.aliases, ((
                    f"m-{split[:3]}-dedup-0-b", f"m-{split[:3]}-dedup-0-a",
                ),))

    def test_per_split_validation(self):
        for counts in (
            {"unknown": 1},
            {"lexical": True},
            {"lexical": -1},
            {"lexical": 1.5},
            {"lexical": 0, "paraphrase": 0, "temporal_conflict": 0,
             "dedup": 0, "no_answer": 0},
        ):
            with self.subTest(counts=counts), self.assertRaises(ValueError):
                generate_synthetic_dataset(per_split=counts)
        with self.assertRaises(ValueError):
            generate_synthetic_dataset(per_split=[("lexical", 1)])
        no_answer_only = generate_synthetic_dataset(per_split={"no_answer": 1})
        self.assertEqual(len(no_answer_only.queries), 2)
        self.assertEqual(no_answer_only.memories, ())

    def test_family_cannot_cross_splits(self):
        dataset = generate_synthetic_dataset(per_split={"no_answer": 1})
        first, second = dataset.queries
        queries = (first, replace(second, family=first.family))
        with self.assertRaisesRegex(ValueError, "family cannot appear in both splits"):
            replace(dataset, queries=queries)

    def test_missing_grade_id_is_rejected(self):
        dataset = generate_synthetic_dataset(per_split={"lexical": 1})
        query = dataset.queries[0]
        labels = replace(query.labels, grades=(("missing-memory", 3),))
        with self.assertRaisesRegex(ValueError, "grade id.*does not exist"):
            replace(dataset, queries=(replace(query, labels=labels), *dataset.queries[1:]))

    def test_dedup_requires_alias(self):
        dataset = generate_synthetic_dataset(per_split={"dedup": 1})
        query = dataset.queries[0]
        labels = replace(query.labels, aliases=())
        with self.assertRaisesRegex(ValueError, "dedup queries require at least one alias"):
            replace(dataset, queries=(replace(query, labels=labels), *dataset.queries[1:]))

    def test_temporal_conflict_requires_two_relevant_memories(self):
        dataset = generate_synthetic_dataset(per_split={"temporal_conflict": 1})
        query = dataset.queries[0]
        a_id, b_id = (identifier for identifier, _ in query.labels.grades)
        labels = replace(query.labels, grades=((a_id, 2), (b_id, 1)))
        with self.assertRaisesRegex(ValueError, "at least two grade-2-or-higher"):
            replace(dataset, queries=(replace(query, labels=labels), *dataset.queries[1:]))

    def test_schema_and_config_digest_validation(self):
        dataset = generate_synthetic_dataset(per_split={"lexical": 1})
        with self.assertRaisesRegex(ValueError, "schema must be integer 1"):
            replace(dataset, schema=2)
        with self.assertRaisesRegex(ValueError, "config_digest must be empty or 64"):
            replace(dataset, config_digest="bad")

    def test_dataset_records_are_frozen(self):
        dataset = generate_synthetic_dataset(per_split={"lexical": 1})
        for value, field in (
            (dataset, "name"),
            (dataset.memories[0], "content"),
            (dataset.queries[0], "text"),
            (dataset.queries[0].labels, "category"),
        ):
            with self.subTest(record=type(value).__name__), self.assertRaises(FrozenInstanceError):
                setattr(value, field, "changed")


if __name__ == "__main__":
    unittest.main()
