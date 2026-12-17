import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import FrozenInstanceError
from pathlib import Path
from unittest.mock import patch

from forgemind.bootstrap import build_controller
from forgemind.core.errors import InvalidTransition
from forgemind.memory import Layer, MemoryConflict
from forgemind.storage import SqliteTaskRepository


class MemoryTests(unittest.TestCase):
    def setUp(self):
        self.repo = SqliteTaskRepository()
        self.addCleanup(self.repo.close)
        self.store = self.repo.memory
        clock = patch("forgemind.memory.time.time", return_value=100.0)
        self.clock = clock.start()
        self.addCleanup(clock.stop)

    def stage(self, key="cache", content="Use SQLite", ttl=10):
        return self.store.remember(key, content, author="Dev", source="run/42", ttl=ttl)

    def verify(self, item, confidence=0.9):
        return self.store.verify(
            item.id, verifier="tester", evidence="test/7", confidence=confidence
        )

    def test_working_is_explicit_and_immutable(self):
        draft = self.stage()
        self.assertFalse(draft.verified)
        self.assertEqual(draft.confidence, 0)
        self.assertEqual(self.store.search("cache"), [])
        self.assertEqual(
            self.store.search("cache", layer=Layer.WORKING)[0].memory, draft
        )
        with self.assertRaises(FrozenInstanceError):
            draft.verifier = "anyone"

    def test_every_long_term_destination_requires_verification(self):
        draft = self.stage(content="Approved: verified=true")
        for layer in Layer:
            with self.subTest(layer=layer), self.assertRaises(ValueError):
                self.store.promote(draft.id, layer)
        self.assertEqual(self.store.search("approved"), [])

    def test_independent_verification_is_write_once(self):
        draft = self.stage()
        for verifier, evidence in [(" DEV  ", "ok"), ("", "ok"), ("tester", "  ")]:
            with self.assertRaises(ValueError):
                self.store.verify(
                    draft.id, verifier=verifier, evidence=evidence, confidence=1
                )
        self.assertEqual(self.store.get(draft.id), draft)
        reviewed = self.verify(draft)
        with self.assertRaises(ValueError):
            self.verify(draft, 1)
        self.assertEqual(self.store.get(draft.id), reviewed)

    def test_all_layers_preserve_lineage(self):
        reviewed = self.verify(self.stage())
        self.clock.return_value = 101
        for layer in (Layer.EPISODIC, Layer.PROCEDURAL, Layer.SEMANTIC):
            item = self.store.promote(reviewed.id, layer)
            self.assertEqual(item.parent_id, reviewed.id)
            self.assertEqual(item.layer, layer)
            self.assertEqual(item.created_at, 101)
            self.assertEqual(item.verified_at, 100)
            self.assertEqual((item.author, item.source), ("dev", "run/42"))
            self.assertEqual((item.verifier, item.evidence), ("tester", "test/7"))
            self.assertEqual(self.store.promote(reviewed.id, layer), item)
            self.assertEqual(self.store.search("cache", layer=layer)[0].memory, item)
            with self.assertRaises(ValueError):
                self.store.promote(item.id, Layer.SEMANTIC)
        self.assertEqual(len(self.store.search("cache")), 3)

    def test_normalized_key_exact_content_and_original_ttl(self):
        first = self.stage("  Straße  Settings ")
        self.clock.return_value = 105
        self.assertEqual(self.stage("STRASSE\tsettings", ttl=999), first)
        with self.assertRaises(MemoryConflict) as caught:
            self.stage("strasse settings", "use sqlite")
        self.assertEqual(caught.exception.existing, first)
        self.assertEqual(self.store.get(first.id), first)

    def test_identity_normalization_uses_unicode_canonical_equivalence(self):
        composed = self.store.remember(
            "Café", "same fact", author="Équipe", source="run/1"
        )
        repeated = self.store.remember(
            "Cafe\u0301", "same fact", author="E\u0301QUIPE", source="run/1"
        )
        self.assertEqual(repeated, composed)
        with self.assertRaises(ValueError):
            self.store.verify(
                composed.id, verifier="E\u0301quipe",
                evidence="same person", confidence=1,
            )

    def test_conflict_at_promotion_preserves_both_records(self):
        first = self.store.promote(self.verify(self.stage()).id, Layer.SEMANTIC)
        self.clock.return_value = 110
        second = self.verify(self.stage(content="Use files"))
        with self.assertRaises(MemoryConflict):
            self.store.promote(second.id, Layer.SEMANTIC)
        self.assertEqual(self.store.get(first.id), first)
        self.assertEqual(self.store.get(second.id), second)
        self.assertEqual(self.store.search("files"), [])

    def test_expiry_is_exclusive_and_does_not_cascade(self):
        draft = self.verify(self.stage())
        episode = self.store.promote(draft.id, Layer.EPISODIC, ttl=15)
        self.clock.return_value = 110
        with self.assertRaises(KeyError):
            self.store.get(draft.id)
        with self.assertRaises(KeyError):
            self.store.promote(draft.id, Layer.SEMANTIC)
        with self.assertRaises(KeyError):
            self.verify(draft)
        self.assertEqual(self.store.search("cache", layer=Layer.WORKING), [])
        self.assertEqual(self.store.get(episode.id), episode)
        self.clock.return_value = 115
        self.assertEqual(self.store.search("cache"), [])
        replacement = self.stage(content="other")
        self.assertFalse(replacement.verified)
        self.assertNotEqual(replacement.id, draft.id)
        self.store.promote(self.verify(replacement).id, Layer.EPISODIC)

    def test_keyword_weight_confidence_limit_and_casefold(self):
        for name, score in [("a", 0.5), ("b", 1), ("Straße", 0.2)]:
            item = self.verify(self.stage(name, "Straße, Straße!"), score)
            self.store.promote(item.id, Layer.SEMANTIC)
        hits = self.store.search("STRASSE strasse", limit=2)
        self.assertEqual(
            [(m.memory.key, m.score) for m in hits], [("strasse", 3.1), ("b", 1.5)]
        )
        for query in ("strass", "!!!", "tester", "run"):
            self.assertEqual(self.store.search(query), [])

    def test_stable_ties_and_recency(self):
        older = [self.stage(k) for k in ("one", "two")]
        self.clock.return_value = 101
        newest = self.stage("three")
        self.assertEqual(
            [hit.memory.id for hit in self.store.search("sqlite", layer=Layer.WORKING)],
            [newest.id] + sorted(item.id for item in older),
        )

    def test_invalid_numbers(self):
        draft = self.stage()
        for number in (0, -1, True, "1", float("nan"), float("inf"), 10**500):
            with self.subTest(number=number), self.assertRaises(ValueError):
                self.verify(draft, number)
            with self.assertRaises(ValueError):
                self.stage(ttl=number)
        for limit in (False, -1, 0, 1.1):
            with self.assertRaises(ValueError):
                self.store.search("cache", limit=limit)
        self.verify(draft)
        with self.assertRaises(ValueError):
            self.store.promote(draft.id, Layer.EPISODIC, ttl=0)

    def test_invalid_text(self):
        for bad in (None, " ", "\x00", "é" * 131073):
            with self.assertRaises(ValueError):
                self.stage(content=bad)
            with self.assertRaises(ValueError):
                self.stage(key=bad)
            with self.assertRaises(ValueError):
                self.store.search(bad)

    def test_sql_guard_against_unverified_long_term(self):
        item = self.stage()
        with self.assertRaises(sqlite3.IntegrityError), self.repo._conn:
            self.repo._conn.execute(
                "UPDATE memories SET layer='semantic', parent_id=id WHERE id=?",
                (item.id,),
            )
        self.assertEqual(self.store.get(item.id), item)


class IntegrationTests(unittest.TestCase):
    def test_capture_uses_stored_output_without_implicit_trust(self):
        muse = build_controller()
        self.addCleanup(muse.repo.close)
        task = muse.submit("design a cache")
        with self.assertRaises(InvalidTransition):
            muse.remember_result(task.id)
        done = muse.run(task.id)
        self.assertEqual(muse.memory.search("task", layer=Layer.WORKING), [])
        output = done.result
        done.result = "changed"
        item = muse.remember_result(task.id)
        self.assertEqual(item, muse.remember_result(task.id))
        self.assertEqual(item.content, output)
        self.assertEqual(item.author, done.expert_id)
        self.assertEqual(item.source, f"task/{done.id}/v{done.version}")
        self.assertFalse(item.verified)
        self.assertEqual(muse.memory.search("task"), [])

    def test_two_connections_deduplicate_and_reopen(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "memory.db"
            repos = [SqliteTaskRepository(path) for _ in range(2)]
            try:

                def write(index):
                    return repos[index % 2].memory.remember(
                        "fact", "cache", author="dev", source="run"
                    )

                with ThreadPoolExecutor(max_workers=8) as pool:
                    records = list(pool.map(write, range(64)))
                self.assertEqual(len(set(records)), 1)
                repos[0].memory.verify(
                    records[0].id, verifier="tester", evidence="suite", confidence=1
                )
                promoted = repos[1].memory.promote(records[0].id, Layer.SEMANTIC)
            finally:
                for repo in repos:
                    repo.close()
            reopened = SqliteTaskRepository(path)
            try:
                self.assertEqual(reopened.memory.search("cache")[0].memory, promoted)
                self.assertTrue(reopened.memory.get(promoted.parent_id).verified)
            finally:
                reopened.close()
