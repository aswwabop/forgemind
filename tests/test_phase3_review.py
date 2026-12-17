import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from forgemind.bootstrap import build_controller
from forgemind.memory import Layer, MemoryConflict
from forgemind.storage import SqliteTaskRepository


class MemoryReviewTests(unittest.TestCase):
    def setUp(self):
        self.repo = SqliteTaskRepository()
        self.addCleanup(self.repo.close)
        self.store = self.repo.memory
        clock = patch("forgemind.memory.time.time", return_value=100.0)
        self.clock = clock.start()
        self.addCleanup(clock.stop)

    def stage(self, key, author="dev"):
        return self.store.remember(key, "shared word", author=author, source="run")

    def verify(self, draft, confidence=1, verifier="tester"):
        return self.store.verify(
            draft.id, verifier=verifier, evidence="suite", confidence=confidence
        )

    def test_canonical_equivalents_cannot_self_verify(self):
        draft = self.stage("one", "Jose\u0301")
        with self.assertRaises(ValueError):
            self.verify(draft, verifier=" JOSÉ ")
        self.assertEqual(self.store.get(draft.id), draft)

    def test_task_capture_rejects_misattributed_replays(self):
        muse = build_controller()
        self.addCleanup(muse.repo.close)
        for wrong_author in (True, False):
            task = muse.run(muse.submit("design a cache").id)
            existing = muse.memory.remember(
                f"task/{task.id}/result",
                task.result,
                author="other" if wrong_author else task.expert_id,
                source=f"task/{task.id}/v{task.version}" if wrong_author else "other",
            )
            with self.subTest(author=wrong_author), self.assertRaises(MemoryConflict):
                muse.remember_result(task.id)
            self.assertEqual(muse.memory.get(existing.id), existing)

    def test_confidence_order_survives_rounded_scores(self):
        first = self.verify(self.stage("first"), 2e-20)
        self.clock.return_value += 1
        self.verify(self.stage("second"), 1e-20)
        best = self.store.search("word", layer=Layer.WORKING, limit=1)
        self.assertEqual(best[0].memory, first)

    def test_history_does_not_dominate_search_or_key_reuse(self):
        conn = self.repo._conn
        with conn:
            conn.executemany(
                "INSERT INTO memories(id,layer,key,content,author,source,created_at,"
                "expires_at,confidence) VALUES (?,'working','old','word','dev','run',0,1,0)",
                ((str(i),) for i in range(5000)),
            )
        steps = []
        conn.set_progress_handler(lambda: steps.append(1), 100)
        try:
            self.assertEqual(self.store.search("word"), [])
            self.assertEqual(self.store.search("word", layer=Layer.WORKING), [])
            self.stage("old")
        finally:
            conn.set_progress_handler(None, 0)
        self.assertLess(len(steps), 50)

    def test_expiry_branches_share_ranking_and_limit(self):
        for key, ttl, rating in [("a", None, 0.5), ("b", 1, 1), ("c", 2, 0.7)]:
            draft = self.verify(self.stage(key), rating)
            self.store.promote(draft.id, Layer.SEMANTIC, ttl=ttl)
        for now, keys in [(100, "bc"), (101, "ca"), (102, "a")]:
            self.clock.return_value = now
            for layer in (None, Layer.SEMANTIC):
                hits = self.store.search("shared", layer=layer, limit=2)
                self.assertEqual([hit.memory.key for hit in hits], list(keys))

    def test_failed_verification_rolls_back_and_releases_lock(self):
        draft = self.stage("one")
        self.repo._conn.execute(
            "CREATE TEMP TRIGGER fail AFTER UPDATE ON memories WHEN NEW.verifier='fail' "
            "BEGIN SELECT RAISE(FAIL,'forced failure'); END"
        )
        with self.assertRaises(sqlite3.IntegrityError):
            self.verify(draft, verifier="fail")
        self.assertEqual(self.store.get(draft.id), draft)
        self.assertTrue(self.verify(draft).verified)

    def test_one_verifier_wins_across_connections(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "memory.db"
            a, b = SqliteTaskRepository(path), SqliteTaskRepository(path)
            try:
                draft = a.memory.remember("key", "word", author="dev", source="run")

                def verify(repo, name):
                    try:
                        return repo.memory.verify(
                            draft.id, verifier=name, evidence=name, confidence=1
                        )
                    except ValueError:
                        return None

                with ThreadPoolExecutor(2) as pool:
                    results = list(pool.map(verify, (a, b), ("one", "two")))
                (winner,) = [item for item in results if item is not None]
                self.assertEqual(winner.verifier, winner.evidence)
            finally:
                a.close()
                b.close()
            reopened = SqliteTaskRepository(path)
            try:
                self.assertEqual(reopened.memory.get(draft.id), winner)
            finally:
                reopened.close()

    def test_legacy_self_verification_cannot_be_reused(self):
        draft = self.verify(self.stage("one", "Jose\u0301"))
        fact = self.store.promote(draft.id, Layer.SEMANTIC)
        with self.repo._conn:
            # Older writers kept decomposed identities. These names differ in
            # SQLite but identify the same person under the current NFC check.
            self.repo._conn.execute(
                "UPDATE memories SET author=?, verifier=?", ("jose\u0301", "josé")
            )
        for item in (draft, fact):
            legacy = self.store.get(item.id)
            self.assertNotEqual(legacy.author, legacy.verifier)
            self.assertFalse(legacy.verified)
        self.assertEqual(self.store.search("word"), [])
        self.assertEqual(self.store.search("word", layer=Layer.SEMANTIC), [])
        with self.assertRaises(ValueError):
            self.verify(draft)
        with self.assertRaises(ValueError):
            self.store.promote(draft.id, Layer.EPISODIC)
        self.assertEqual(self.store.get(draft.id).verifier, "josé")
        self.clock.return_value += 3600
        replacement = self.verify(self.stage("one"))
        with self.assertRaises(MemoryConflict):
            self.store.promote(replacement.id, Layer.SEMANTIC)

    def test_sql_guard_against_self_verification(self):
        draft = self.verify(self.stage("one", "Jose\u0301"))
        records = [draft] + [
            self.store.promote(draft.id, layer)
            for layer in Layer if layer is not Layer.WORKING
        ]
        for item in records:
            for field, identity in (("verifier", item.author), ("author", item.verifier)):
                with self.subTest(layer=item.layer, field=field):
                    with self.assertRaises(sqlite3.IntegrityError), self.repo._conn:
                        self.repo._conn.execute(
                            f"UPDATE memories SET {field}=? WHERE id=?", (identity, item.id)
                        )
                    self.assertEqual(self.store.get(item.id), item)

    def test_sql_guard_against_incomplete_verification(self):
        draft = self.stage("one")
        assessments = (
            (None, "suite", 100, 1),
            ("tester", None, 100, 1),
            ("tester", "suite", None, 1),
            ("tester", "suite", 100, 0),
            ("tester", "suite", 100, 1.1),
            ("tester", " ", 100, 1),
            (" ", "suite", 100, 1),
        )
        for assessment in assessments:
            with self.subTest(assessment=assessment):
                with self.assertRaises(sqlite3.IntegrityError), self.repo._conn:
                    self.repo._conn.execute(
                        "UPDATE memories SET verifier=?, evidence=?, verified_at=?, "
                        "confidence=? WHERE id=?", (*assessment, draft.id)
                    )
                self.assertEqual(self.store.get(draft.id), draft)
        self.assertTrue(self.verify(draft).verified)

    def test_ordinary_replay_keeps_original_attribution(self):
        draft = self.stage("one")
        self.assertEqual(self.stage("one", author="other"), draft)
