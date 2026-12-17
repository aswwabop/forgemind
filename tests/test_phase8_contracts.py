"""Phase 8.1 contracts, synthetic fixtures, and legacy evaluation boundary."""

import hashlib
import json
import unittest
from dataclasses import FrozenInstanceError, replace

from forgemind import evaluation
from forgemind import memory_service as m
from forgemind.memory import Layer


class Phase8ContractsTests(unittest.TestCase):
    def _memory(self, **changes):
        values = dict(
            id="m01", layer=Layer.SEMANTIC, key="cache",
            content="Store café cache in sqlite.", author_subject="author",
            source_class="public/check", created_at=10, expires_at=None,
            verified_at=20, confidence=0.9, canonical_group="g-cache",
        )
        values.update(changes)
        values.setdefault("content_digest", m.content_digest(values["content"]))
        return m.DatasetMemory(**values)

    def _query(self, **changes):
        values = dict(
            id="q01", text="Where is the café cache?", category="lexical",
            clock=50, grades=(("g-cache", 3), ("g-build", 0)),
            expected_groups=("g-cache",),
        )
        values.update(changes)
        return m.DatasetQuery(**values)

    def _dataset(self, *, memories=None, queries=None, **changes):
        values = dict(
            memories=memories if memories is not None else (
                self._memory(),
                self._memory(id="m02", key="cache-alias",
                             content="The sqlite cache holds café records.",
                             layer=Layer.EPISODIC),
                self._memory(id="m03", key="build", content="Run the build.",
                             canonical_group="g-build", layer=Layer.PROCEDURAL),
            ),
            queries=queries if queries is not None else (
                self._query(),
                self._query(id="q02", text="What is the weather?",
                            category="no_answer", grades=(("g-cache", 1),),
                            expected_groups=()),
            ),
            split="mini", seed=8, ranking_config_version=m.RankingConfig().version,
            tokenizer_version="fixture-tokenizer-v1", policy_version="fixture-policy-v1",
        )
        values.update(changes)
        return m.build_dataset(**values)

    def _binding(self, **changes):
        values = dict(
            memory_id="m01", content_digest=m.content_digest("café cache"),
            author=m.HostPrincipal("author"), verifier=m.HostPrincipal("reviewer"),
            evidence=m.EvidenceRef("synthetic check", "a" * 64, "test"),
            confidence=0.9, assessed_at=20,
        )
        values.update(changes)
        return m.VerificationBinding(**values)

    def test_exception_hierarchy(self):
        for child, parent in (
            (m.MemoryInputError, ValueError),
            (m.MemoryInputError, m.MemoryServiceError),
            (m.SensitiveMemoryError, m.MemoryInputError),
            (m.MigrationError, m.MemoryServiceError),
            (m.UnsupportedMemorySchema, m.MigrationError),
            (m.VerificationBindingError, m.MemoryServiceError),
        ):
            with self.subTest(child=child.__name__, parent=parent.__name__):
                self.assertTrue(issubclass(child, parent))

    def test_dtos_are_frozen(self):
        dataset = self._dataset()
        for value, attribute in (
            (m.HostPrincipal("author"), "subject_id"),
            (m.SourceRef("public/check"), "source_class"),
            (self._binding().evidence, "label"),
            (self._binding(), "confidence"),
            (m.RetrievalFilters(), "layers"),
            (m.RankingConfig(), "rrf_k"),
            (dataset.manifest, "seed"),
            (dataset.memories[0], "content"),
            (dataset.queries[0], "text"),
            (dataset, "memories"),
            (m.MemoryServiceConfig(), "enabled"),
        ):
            with self.subTest(dto=type(value).__name__):
                with self.assertRaises(FrozenInstanceError):
                    setattr(value, attribute, getattr(value, attribute))

    def test_principal_normalization_and_independence(self):
        for author, verifier in (
            ("DEV", " dev "), ("Équipe", "E\u0301QUIPE"), ("Straße", "STRASSE"),
        ):
            with self.subTest(author=author):
                left, right = m.HostPrincipal(author), m.HostPrincipal(verifier)
                self.assertTrue(m.same_principal(left, right))
                with self.assertRaises(m.VerificationBindingError):
                    m.ensure_independent(left, right)
        left, right = m.HostPrincipal("alice"), m.HostPrincipal("bob")
        self.assertFalse(m.same_principal(left, right))
        self.assertIsNone(m.ensure_independent(left, right))

    def test_invalid_principals(self):
        for subject in ("", " \t\n", "a\0b", "\ud800", None, True):
            with self.subTest(subject=repr(subject)):
                with self.assertRaises(m.MemoryInputError):
                    m.HostPrincipal(subject)

    def test_source_refs_are_exact_and_reject_whitespace(self):
        self.assertNotEqual(m.SourceRef("public/check"), m.SourceRef("public/check-extra"))
        for source in ("", " public/check", "public/check ", "public/ check",
                       "public/\tcheck", "public/\ncheck", "public/\u00a0check"):
            with self.subTest(source=source):
                with self.assertRaises(m.MemoryInputError):
                    m.SourceRef(source)

    def test_evidence_rejects_bad_digests(self):
        self.assertEqual(m.EvidenceRef("check", "a" * 64, "test").digest, "a" * 64)
        for digest in ("", "a" * 63, "a" * 65, "A" * 64, "g" * 64, None, True):
            with self.subTest(digest=digest):
                with self.assertRaises(m.MemoryInputError):
                    m.EvidenceRef("check", digest, "test")

    def test_content_digest_hashes_exact_utf8(self):
        for content in ("cache sqlite", "café", "cafe\u0301", " café "):
            with self.subTest(content=content):
                self.assertEqual(m.content_digest(content),
                                 hashlib.sha256(content.encode("utf-8")).hexdigest())
        self.assertNotEqual(m.content_digest("café"), m.content_digest("cafe\u0301"))

    def test_content_digest_rejects_empty_or_invalid_content(self):
        for content in ("", " ", "\t\n", "\u00a0", "bad\0text", "\ud800", None, True):
            with self.subTest(content=repr(content)):
                with self.assertRaises(m.MemoryInputError):
                    m.content_digest(content)

    def test_verification_binding_accepts_matching_content(self):
        binding = self._binding()
        self.assertIsNone(binding.validate_against("café cache"))
        self.assertIsNone(binding.validate_against(
            "café cache", expected_digest=m.content_digest("café cache")))

    def test_verification_binding_rejects_tampering_without_echo(self):
        for content, expected in (("changed private café text", None),
                                  ("café cache", m.content_digest("different"))):
            with self.subTest(expected=expected):
                with self.assertRaises(m.VerificationBindingError) as raised:
                    self._binding().validate_against(content, expected_digest=expected)
                self.assertNotIn(content, str(raised.exception))
                self.assertNotIn("café cache", str(raised.exception))

    def test_verification_confidence_boundaries(self):
        self.assertEqual(self._binding(confidence=1).confidence, 1)
        for confidence in (0, -0.1, 1.1, True, False, float("nan"), float("inf")):
            with self.subTest(confidence=confidence):
                with self.assertRaises(m.MemoryInputError):
                    self._binding(confidence=confidence)

    def test_retrieval_defaults(self):
        filters = m.RetrievalFilters()
        self.assertEqual(filters.layers, (Layer.EPISODIC, Layer.SEMANTIC, Layer.PROCEDURAL))
        self.assertEqual(filters.min_confidence, 0)
        self.assertIsNone(filters.source_allowlist)
        for name in ("created_from", "created_before", "verified_from", "verified_before"):
            with self.subTest(name=name):
                self.assertIsNone(getattr(filters, name))

    def test_retrieval_layers_validate_freeze_and_deduplicate(self):
        layers = [Layer.PROCEDURAL, Layer.EPISODIC, Layer.PROCEDURAL, Layer.SEMANTIC]
        filters = m.RetrievalFilters(layers=layers)
        layers.clear()
        self.assertEqual(filters.layers, (Layer.PROCEDURAL, Layer.EPISODIC, Layer.SEMANTIC))
        self.assertIsInstance(filters.layers, tuple)
        for invalid in ("semantic", Layer.SEMANTIC, (), (Layer.WORKING,),
                        (Layer.SEMANTIC, Layer.WORKING), ["semantic"], None):
            with self.subTest(layers=invalid):
                with self.assertRaises(m.MemoryInputError):
                    m.RetrievalFilters(layers=invalid)

    def test_retrieval_confidence_boundaries(self):
        for confidence in (0, 0.5, 1):
            with self.subTest(valid=confidence):
                self.assertEqual(m.RetrievalFilters(min_confidence=confidence).min_confidence,
                                 confidence)
        for confidence in (-0.1, 1.1, True, False, float("nan"), float("inf")):
            with self.subTest(invalid=confidence):
                with self.assertRaises(m.MemoryInputError):
                    m.RetrievalFilters(min_confidence=confidence)

    def test_retrieval_source_allowlist_preserves_empty_and_exact_values(self):
        self.assertEqual(m.RetrievalFilters(source_allowlist=()).source_allowlist, ())
        sources = ["public/check", "public/check-extra"]
        filters = m.RetrievalFilters(source_allowlist=sources)
        sources.clear()
        self.assertEqual(filters.source_allowlist, ("public/check", "public/check-extra"))
        for invalid in ("public/check", ["public/ check"], [None]):
            with self.subTest(allowlist=invalid):
                with self.assertRaises(m.MemoryInputError):
                    m.RetrievalFilters(source_allowlist=invalid)

    def test_retrieval_time_windows(self):
        for window in ("created", "verified"):
            lower, upper = f"{window}_from", f"{window}_before"
            with self.subTest(window=window, valid=True):
                filters = m.RetrievalFilters(**{lower: 10, upper: 20})
                self.assertEqual(getattr(filters, lower), 10)
                self.assertEqual(getattr(filters, upper), 20)
            for start, end in ((10, 10), (20, 10)):
                with self.subTest(window=window, start=start, end=end):
                    with self.assertRaises(m.MemoryInputError):
                        m.RetrievalFilters(**{lower: start, upper: end})
            for name in (lower, upper):
                for invalid in (-1, True, float("nan")):
                    with self.subTest(name=name, invalid=invalid):
                        with self.assertRaises(m.MemoryInputError):
                            m.RetrievalFilters(**{name: invalid})
        # Creation and verification windows have independent bounds.
        m.RetrievalFilters(created_from=100, created_before=200,
                           verified_from=10, verified_before=20)

    def test_ranking_defaults(self):
        ranking = m.RankingConfig()
        self.assertEqual(ranking.version, "phase8-ranking-v1")
        self.assertEqual((ranking.lexical_weight, ranking.vector_weight), (1, 1))
        self.assertEqual(ranking.rrf_k, 60)
        self.assertEqual((ranking.episodic_half_life_days, ranking.semantic_half_life_days,
                          ranking.procedural_half_life_days), (30, 180, 90))
        self.assertEqual(ranking.decay_floor, 0.70)

    def test_ranking_rejects_invalid_parameters(self):
        cases = [dict(lexical_weight=0, vector_weight=0), dict(rrf_k=0),
                 dict(rrf_k=-1), dict(rrf_k=1.5)]
        for name in ("lexical_weight", "vector_weight", "rrf_k",
                     "episodic_half_life_days", "semantic_half_life_days",
                     "procedural_half_life_days", "decay_floor"):
            cases.extend(({name: True}, {name: float("nan")}))
        for changes in cases:
            with self.subTest(changes=changes):
                with self.assertRaises(m.MemoryInputError):
                    m.RankingConfig(**changes)
        self.assertEqual(m.RankingConfig(lexical_weight=0).vector_weight, 1)
        self.assertEqual(m.RankingConfig(vector_weight=0).lexical_weight, 1)

    def test_ranking_half_life_for_long_term_layers(self):
        ranking = m.RankingConfig()
        for layer, expected in ((Layer.EPISODIC, 30), (Layer.SEMANTIC, 180),
                                (Layer.PROCEDURAL, 90)):
            with self.subTest(layer=layer):
                self.assertEqual(ranking.half_life_for(layer), expected)
        for invalid in (Layer.WORKING, "semantic", None):
            with self.subTest(invalid=invalid):
                with self.assertRaises(m.MemoryInputError):
                    ranking.half_life_for(invalid)

    def test_manual_clock_advance_and_wall_reset(self):
        clock = m.ManualClock(100, 5)
        clock.advance(2.5)
        self.assertEqual((clock.wall(), clock.monotonic()), (102.5, 7.5))
        clock.set_wall(50)
        self.assertEqual((clock.wall(), clock.monotonic()), (50, 7.5))
        clock.advance(0)
        self.assertEqual((clock.wall(), clock.monotonic()), (50, 7.5))

    def test_manual_clock_rejects_invalid_advance_atomically(self):
        clock = m.ManualClock(100, 5)
        for seconds in (-1, True, float("nan"), float("inf")):
            with self.subTest(seconds=seconds):
                with self.assertRaises(m.MemoryInputError):
                    clock.advance(seconds)
                self.assertEqual((clock.wall(), clock.monotonic()), (100, 5))

    def test_sequential_ids(self):
        generator = m.SequentialIdGenerator()
        self.assertEqual(generator.next_id(), "m01")
        self.assertEqual(generator(), "m02")
        self.assertEqual(m.SequentialIdGenerator(prefix="case_", start=0)(), "case_00")
        self.assertEqual(m.SequentialIdGenerator(start=100)(), "m100")

    def test_sequential_ids_reject_invalid_inputs(self):
        for prefix in ("", " ", "1m", "m x", "m/", "é", "m\0", None):
            with self.subTest(prefix=prefix):
                with self.assertRaises(m.MemoryInputError):
                    m.SequentialIdGenerator(prefix=prefix)
        for start in (-1, True, 1.0, "1", None):
            with self.subTest(start=start):
                with self.assertRaises(m.MemoryInputError):
                    m.SequentialIdGenerator(start=start)

    def test_dataset_build_validate_and_reproduce_digest(self):
        dataset = self._dataset()
        self.assertEqual(dataset.manifest.split, "mini")
        self.assertGreaterEqual(len(dataset.memories), 3)
        self.assertGreaterEqual(len(dataset.queries), 2)
        self.assertEqual(dataset.memories[0].canonical_group,
                         dataset.memories[1].canonical_group)
        self.assertNotEqual(dataset.memories[0].id, dataset.memories[1].id)
        self.assertIn("no_answer", [query.category for query in dataset.queries])
        self.assertIsNone(dataset.validate())
        self.assertEqual(dataset.canonical_json(), dataset.canonical_json())
        self.assertEqual(dataset.canonical_json(), self._dataset().canonical_json())
        self.assertEqual(m.compute_dataset_digest(dataset.manifest, dataset.memories,
                                                  dataset.queries),
                         dataset.manifest.dataset_digest)
        self.assertEqual(hashlib.sha256(dataset.canonical_json().encode("utf-8")).hexdigest(),
                         dataset.manifest.dataset_digest)
        self.assertNotIn("dataset_digest", json.loads(dataset.canonical_json())["manifest"])

    def test_dataset_rejects_tampered_manifest_digest(self):
        dataset = self._dataset()
        manifest = replace(dataset.manifest, dataset_digest="0" * 64)
        with self.assertRaises(m.MemoryInputError):
            replace(dataset, manifest=manifest)

    def test_dataset_rejects_duplicate_memory_or_query_ids(self):
        dataset = self._dataset()
        for changes in (
            dict(memories=dataset.memories + (dataset.memories[0],)),
            dict(queries=dataset.queries + (dataset.queries[0],)),
        ):
            with self.subTest(field=next(iter(changes))):
                with self.assertRaises(m.MemoryInputError):
                    self._dataset(**changes)

    def test_dataset_rejects_unknown_grade_or_expected_groups(self):
        for changes in (dict(grades=(("missing", 3),)),
                        dict(expected_groups=("missing",))):
            with self.subTest(field=next(iter(changes))):
                query = self._query(**changes)
                with self.assertRaises(m.MemoryInputError):
                    self._dataset(queries=(query,))

    def test_dataset_query_grade_and_no_answer_validation(self):
        for grade in (-1, 4, True, 2.0):
            with self.subTest(grade=grade):
                with self.assertRaises(m.MemoryInputError):
                    self._query(grades=(("g-cache", grade),))
        for grade in (2, 3):
            with self.subTest(no_answer_grade=grade):
                with self.assertRaises(m.MemoryInputError):
                    self._query(category="no_answer", grades=(("g-cache", grade),),
                                expected_groups=())
        self.assertEqual(self._query(category="no_answer", grades=(),
                                     expected_groups=()).grades, ())

    def test_dataset_memory_rejects_invalid_digest_or_assessment(self):
        cases = (
            dict(content_digest="0" * 64),
            dict(layer=Layer.WORKING, confidence=0.1, verified_at=None, expires_at=30),
            dict(layer=Layer.WORKING, confidence=0, verified_at=20, expires_at=30),
            dict(layer=Layer.WORKING, confidence=0, verified_at=None, expires_at=None),
            dict(verified_at=None), dict(confidence=0),
        )
        for changes in cases:
            with self.subTest(changes=changes):
                with self.assertRaises(m.MemoryInputError):
                    self._memory(**changes)
        working = self._memory(layer=Layer.WORKING, confidence=0,
                               verified_at=None, expires_at=30)
        self.assertEqual(working.confidence, 0)
        for layer in (Layer.EPISODIC, Layer.SEMANTIC, Layer.PROCEDURAL):
            with self.subTest(layer=layer):
                with self.assertRaises(m.MemoryInputError):
                    self._memory(layer=layer, verified_at=None)

    def test_dataset_manifest_rejects_unsupported_schema_and_split(self):
        manifest = self._dataset().manifest
        with self.assertRaises(m.UnsupportedMemorySchema):
            replace(manifest, schema_version=2)
        for split in ("", "train", "MINI", None):
            with self.subTest(split=split):
                with self.assertRaises(m.MemoryInputError):
                    replace(manifest, split=split)
        for split in ("development", "held_out", "mini"):
            with self.subTest(valid_split=split):
                self.assertEqual(self._dataset(split=split).manifest.split, split)

    def test_secret_guard_rejects_synthetic_patterns_without_echo(self):
        samples = (
            "-----BEGIN " + "PRIVATE KEY-----",
            "-----BEGIN " + "RSA PRIVATE KEY-----",
            "AKIA" + "A" * 16,
            "ghp_" + "b" * 30,
            "sk-" + "c" * 20,
            "Bearer " + "d" * 40,
        )
        for index, sample in enumerate(samples):
            for field in ("content", sample):
                with self.subTest(pattern=index, safe_field=field == "content"):
                    with self.assertRaises(m.SensitiveMemoryError) as raised:
                        m.assert_no_known_secret(sample, field=field)
                    self.assertNotIn(sample, str(raised.exception))

    def test_secret_guard_allows_ordinary_text_and_short_prefix(self):
        for text in ("cache sqlite", "sk-short"):
            with self.subTest(text=text):
                self.assertIsNone(m.assert_no_known_secret(text))

    def test_memory_service_is_disabled_by_default(self):
        config = m.MemoryServiceConfig()
        self.assertIs(config.enabled, False)
        self.assertEqual(config.ranking, m.RankingConfig())
        with self.assertRaises(m.MemoryAuthorizationError):
            config.ensure_enabled()

    def test_memory_service_enablement_requires_bool(self):
        self.assertIsNone(m.MemoryServiceConfig(enabled=True).ensure_enabled())
        for enabled in (1, 0, "true", None):
            with self.subTest(enabled=enabled):
                with self.assertRaises(m.MemoryInputError):
                    m.MemoryServiceConfig(enabled=enabled)

    def test_legacy_evaluation_suite_retains_six_cases(self):
        self.assertEqual(len(evaluation.SUITE), 6)


if __name__ == "__main__":
    unittest.main()
