"""Phase 8.5 optional local vectors: chunking, exact index, jobs, fallback.

Raw SQL creates canonical+host_bound fixture rows as in 8.3/8.4. Fake
providers are deterministic; clocks are manual; never sleep, never network.
"""
import hashlib
import math
import tempfile
import unittest
from dataclasses import FrozenInstanceError
from pathlib import Path

from forgemind.fusion import MemoryContextPacker, MemoryContextPolicy
from forgemind.memory import Layer
from forgemind.memory_service import (
    EmbeddingProfileError, HostPrincipal, IndexUnavailable, ManualClock,
    MemoryAuthorizationError, MemoryDeletionCore, MemoryInputError,
    SensitiveMemoryError, UnsupportedMemorySchema,
)
from forgemind.retrieval import MemoryRetriever
from forgemind.storage.sqlite import SqliteTaskRepository
from forgemind.vector import (
    EmbeddingProfile, HashingEmbeddingProvider, VectorHit, chunk_content,
    chunk_encode_text, cosine, encode_texts, normalize_vector, pack_vector,
    rank_hits, unpack_vector,
)

WALL = 2_000_000_000.0
SOURCE = 'public/check'


def digest(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


class FakeProvider:
    """query 'buffer'=(1,0); m01=(1,0), m02=(.6,.8), everything else (0,1)."""

    def __init__(self, dimension=2, model='a' * 64, **profile_kw):
        self.profile = EmbeddingProfile(
            model_digest=model, dimension=dimension, **profile_kw)
        self.calls = []

    def encode(self, texts):
        self.calls.append(tuple(texts))
        out = []
        for text in texts:
            if 'm01' in text:
                out.append((1.0, 0.0))
            elif 'm02' in text:
                out.append((0.6, 0.8))
            elif 'buffer' in text:
                out.append((1.0, 0.0))
            else:
                out.append((0.0, 1.0))
        return out


class Fixture(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / 'vector.sqlite'
        self.clock = ManualClock(WALL)
        self.repo = self.open()
        self.repo.migrate(3)
        self.conn = self.repo._conn
        self.provider = FakeProvider()
        self.reader = self.reader_for()
        self.core = MemoryDeletionCore(self.repo, clock=self.clock)

    def open(self, path=None, **kw):
        repo = SqliteTaskRepository(self.path if path is None else path, **kw)
        self.addCleanup(repo.close)
        return repo

    def reader_for(self, repo=None, provider='default', **kw):
        kw.setdefault('authorized_source_classes', {SOURCE})
        kw.setdefault('clock', self.clock)
        kw.setdefault('fts_mode', 'disabled')
        if provider == 'default':
            provider = self.provider
        if provider is not None:
            kw['embedding_provider'] = provider
        return MemoryRetriever(self.repo if repo is None else repo, **kw)

    def add(self, mid, content=None, *, key=None, source=SOURCE, expiry=None,
            layer=Layer.SEMANTIC, state='active'):
        content = 'alpha ' + mid if content is None else content
        key = 'key-' + mid if key is None else key
        self.conn.execute(
            'INSERT INTO memories VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)',
            (mid, layer.value, key, content, 'author', '/private/source', WALL,
             expiry, 'verifier', '/private/evidence', WALL, 1.0,
             'parent-' + mid if layer is not Layer.WORKING else None))
        self.conn.execute(
            'INSERT INTO memory_meta VALUES (?,?,0,?,?,?,?,NULL,NULL,0)',
            (mid, digest(content), state, source, 'host-fixture', expiry))
        self.conn.execute(
            'INSERT INTO memory_assessments VALUES (?,?,?,?,?,?,?,?,?)',
            (mid, digest(content), 'host/reviewer', 'host/author',
             digest('evidence'), 'check', 'host_bound', 'host-fixture', WALL))
        self.conn.commit()
        return mid

    def add_trio(self):
        self.add('m01', 'alpha m01')
        self.add('m02', 'beta m02')
        self.add('m03', 'gamma m03')

    def erase(self, *mids):
        return self.core.delete(
            self.core.deletion_plan(mids, descendants=False),
            request_id='erase-' + '-'.join(mids), mode='erase')

    def count(self, table):
        return self.conn.execute(f'SELECT count(*) FROM {table}').fetchone()[0]


class ChunkingTests(unittest.TestCase):
    def test_ret015_ascii_256kib_coverage(self):
        content = 'a' * (256 * 1024)
        chunks = chunk_content('key', content)
        self.assertLessEqual(len(chunks), 300)
        covered = set()
        for chunk in chunks:
            self.assertLessEqual(chunk.end_byte - chunk.start_byte, 1024)
            self.assertEqual(chunk.excerpt, content[chunk.start_byte:chunk.end_byte])
            self.assertEqual(chunk.excerpt_digest, digest(chunk.excerpt))
            covered.update(range(chunk.start_byte, chunk.end_byte))
        self.assertEqual(len(covered), len(content))
        for prev, nxt in zip(chunks, chunks[1:]):
            self.assertGreater(nxt.start_byte, prev.start_byte)
            self.assertLessEqual(prev.end_byte - nxt.start_byte, 128)

    def test_ret015_multibyte_boundary_and_short(self):
        content = 'é' * 600 + '🙂' * 300 + 'tail'
        data = content.encode('utf-8')
        chunks = chunk_content('k', content)
        covered = set()
        for chunk in chunks:
            self.assertEqual(data[chunk.start_byte:chunk.end_byte].decode('utf-8'),
                             chunk.excerpt)
            covered.update(range(chunk.start_byte, chunk.end_byte))
        self.assertEqual(len(covered), len(data))
        self.assertEqual(chunk_content('k', ''), ())
        self.assertEqual(len(chunk_content('k', ' ')), 1)
        only = chunk_content('mykey', 'hello')[0]
        self.assertEqual(chunk_encode_text('mykey', only), 'mykey\nhello')

    def test_secret_content_not_chunked(self):
        with self.assertRaises(SensitiveMemoryError):
            chunk_content('k', '-----BEGIN PRIVATE KEY----- abc')


class VectorMathTests(unittest.TestCase):
    def test_ret015_invalid_vectors_rejected(self):
        for bad in ([0.0, 0.0], [float('nan'), 0.0], [float('inf'), 0.0],
                    [True, 0.0], ['1', 0.0], [1.0], 'ab', None):
            with self.assertRaises(EmbeddingProfileError):
                normalize_vector(bad, 2)
        self.assertEqual(normalize_vector([3, 4], 2), (0.6, 0.8))

    def test_float32_round_trip_and_cosine(self):
        blob = pack_vector((0.6, 0.8))
        self.assertEqual(len(blob), 8)
        back = unpack_vector(blob, 2)
        self.assertAlmostEqual(back[0], 0.6, places=6)
        self.assertAlmostEqual(cosine((1, 0), back), 0.6, places=6)
        with self.assertRaises(EmbeddingProfileError):
            unpack_vector(b'123', 2)
        with self.assertRaises(EmbeddingProfileError):
            unpack_vector(pack_vector((0.0, 0.0)), 2)

    def test_rank_hits_floor_tie_cap(self):
        hits = rank_hits([
            ('m02', 0.2, 1, 0, 5), ('m02', 0.2, 0, 0, 5),
            ('m01', 0.199, 0, 0, 5), ('m03', 0.9, 2, 0, 5),
        ], 0.20)
        self.assertEqual([h.memory_id for h in hits], ['m03', 'm02'])
        self.assertEqual(hits[1].ordinal, 0)  # tie -> lowest ordinal
        many = [(f'm{i:03d}', 1.0, 0, 0, 1) for i in range(150)]
        self.assertEqual(len(rank_hits(many, 0.2)), 100)

    def test_profile_validation(self):
        for kw in (dict(model_digest='xyz'), dict(model_digest='A' * 64),
                   dict(model_digest='a' * 64, dimension=0),
                   dict(model_digest='a' * 64, dimension=True),
                   dict(model_digest='a' * 64, similarity_floor=float('nan')),
                   dict(model_digest='a' * 64, max_chunks=50001),
                   dict(model_digest='a' * 64, batch_size=33),
                   dict(model_digest='a' * 64, chunker_version='other'),
                   dict(model_digest='a' * 64, normalization='none')):
            with self.assertRaises(EmbeddingProfileError):
                EmbeddingProfile(**kw)
        profile = EmbeddingProfile(model_digest='a' * 64)
        self.assertEqual(profile.dimension, 384)
        with self.assertRaises(FrozenInstanceError):
            profile.dimension = 2

    def test_hashing_encoder_deterministic(self):
        provider = HashingEmbeddingProvider(dimension=32)
        first = provider.encode(['cache buffer', 'cache buffer', '!!!'])
        self.assertEqual(first[0], first[1])
        self.assertAlmostEqual(math.sqrt(sum(v * v for v in first[0])), 1.0)
        self.assertTrue(any(first[2]))
        other = HashingEmbeddingProvider(dimension=64)
        self.assertNotEqual(provider.profile.model_digest,
                            other.profile.model_digest)

    def test_encode_texts_batches_and_failures(self):
        provider = FakeProvider(batch_size=2)
        encode_texts(provider, ['a', 'b', 'c'])
        self.assertEqual([len(c) for c in provider.calls], [2, 1])

        class Boom:
            profile = EmbeddingProfile(model_digest='b' * 64, dimension=2)
            def encode(self, texts):
                raise RuntimeError('secret-ish provider detail')
        with self.assertRaises(IndexUnavailable) as caught:
            encode_texts(Boom(), ['x'])
        self.assertNotIn('secret-ish', str(caught.exception))

        class Wrong:
            profile = EmbeddingProfile(model_digest='b' * 64, dimension=2)
            def encode(self, texts):
                return [(1.0, 0.0)]
        with self.assertRaises(EmbeddingProfileError):
            encode_texts(Wrong(), ['x', 'y'])

        limited = FakeProvider(max_input_bytes=3)
        with self.assertRaises(EmbeddingProfileError):
            encode_texts(limited, ['toolong'])


class HybridSearchTests(Fixture):
    def test_q07_hybrid_order_and_scores(self):
        self.add_trio()
        self.assertEqual(self.reader.vector_status().status, 'not_enabled')
        fallback = self.reader.retrieve_fused('buffer')
        self.assertEqual((fallback.vector_status, fallback.vector_reason),
                         ('vector_unavailable', 'not_enabled'))
        status = self.reader.rebuild_vector_index()
        self.assertTrue(status.ready)
        self.assertEqual((status.indexed_memories, status.indexed_chunks), (3, 3))
        result = self.reader.retrieve_fused('buffer')
        self.assertEqual(result.vector_status, 'vector_ready')
        self.assertEqual([c.id for c in result.candidates], ['m01', 'm02'])
        m01, m02 = result.candidates
        self.assertEqual((m01.vector_rank, m02.vector_rank), (1, 2))
        self.assertAlmostEqual(m01.vector_raw_score, 1.0)
        self.assertAlmostEqual(m02.vector_raw_score, 0.6, places=6)
        # Lexical branch available but empty: R=(1/61)/(2/61)=0.5, D=C=1.
        self.assertAlmostEqual(m01.scores.S, 0.5)
        self.assertIn('vector_raw_score=1.0', m01.explanation)

    def test_strict_and_disabled_and_synthetic(self):
        self.add_trio()
        with self.assertRaises(IndexUnavailable):
            self.reader.retrieve_fused('buffer', strict_vector=True)
        calls = len(self.provider.calls)
        disabled = self.reader.retrieve_fused('buffer', vector_enabled=False)
        self.assertEqual(disabled.vector_status, 'vector_disabled')
        synthetic = self.reader.retrieve_fused('alpha', vector_ranks=('m02', 'm01'))
        self.assertEqual(synthetic.vector_status, 'synthetic_ranks')
        self.assertEqual(len(self.provider.calls), calls)  # encoder untouched
        with self.assertRaises(MemoryInputError):
            self.reader.retrieve_fused('buffer', vector_enabled=False,
                                       strict_vector=True)
        empty = self.reader.retrieve_fused('!!!')
        self.assertEqual((empty.vector_status, empty.vector_reason),
                         ('vector_unavailable', 'empty_query'))
        self.assertEqual(len(self.provider.calls), calls)

    def test_no_provider_keeps_84_semantics(self):
        self.add_trio()
        reader = self.reader_for(provider=None)
        result = reader.retrieve_fused('alpha')
        self.assertEqual((result.vector_status, result.vector_reason),
                         ('vector_unavailable', 'no_provider'))
        with self.assertRaises(IndexUnavailable):
            reader.retrieve_fused('alpha', strict_vector=True)
        with self.assertRaises(IndexUnavailable):
            reader.rebuild_vector_index()

    def test_encoder_failure_fallback_and_strict(self):
        self.add_trio()
        self.reader.rebuild_vector_index()

        class Boom(FakeProvider):
            def encode(self, texts):
                raise RuntimeError('down')
        reader = self.reader_for(provider=Boom())
        result = reader.retrieve_fused('alpha')
        self.assertEqual((result.vector_status, result.vector_reason),
                         ('vector_unavailable', 'encoder_failed'))
        self.assertTrue(result.candidates)  # lexical-only still works
        with self.assertRaises(IndexUnavailable):
            reader.retrieve_fused('alpha', strict_vector=True)

    def test_unauthorized_and_filtered_rows_do_not_rank(self):
        self.add_trio()
        self.add('m09', 'alpha m01 secret-scope', source='restricted/local')
        self.reader.rebuild_vector_index()
        result = self.reader.retrieve_fused('buffer')
        self.assertNotIn('m09', [c.id for c in result.candidates])
        self.assertNotIn('m09', result.candidates[0].explanation)

    def test_profile_switch_never_mixes(self):
        self.add_trio()
        self.reader.rebuild_vector_index()
        other = self.reader_for(provider=FakeProvider(model='b' * 64))
        self.assertEqual(other.vector_status().status, 'profile_mismatch')
        result = other.retrieve_fused('buffer')
        self.assertEqual((result.vector_status, result.vector_reason),
                         ('vector_unavailable', 'profile_mismatch'))
        with self.assertRaises(IndexUnavailable):
            other.enqueue_vector_jobs()
        self.assertTrue(other.rebuild_vector_index().ready)
        self.assertEqual(other.retrieve_fused('buffer').vector_status, 'vector_ready')

    def test_new_row_makes_index_incomplete_not_partial(self):
        self.add_trio()
        self.reader.rebuild_vector_index()
        self.add('m04', 'delta m04')
        result = self.reader.retrieve_fused('buffer')
        self.assertEqual((result.vector_status, result.vector_reason),
                         ('vector_unavailable', 'index_incomplete'))
        self.reader.enqueue_vector_jobs()
        self.assertEqual(self.reader.vector_status().pending_jobs, 1)
        status = self.reader.process_vector_jobs()
        self.assertTrue(status.ready)
        self.assertEqual(self.reader.retrieve_fused('buffer').vector_status,
                         'vector_ready')

    def test_capacity_never_searches_prefix(self):
        self.add_trio()
        small = self.reader_for(provider=FakeProvider(max_chunks=2))
        with self.assertRaises(IndexUnavailable):
            small.rebuild_vector_index()
        self.assertFalse(small.vector_status().ready)

    def test_unrelated_relation_write_keeps_vectors(self):
        self.add_trio()
        self.reader.rebuild_vector_index()
        self.reader.add_relation('m01', 'm03', 'contradicts',
                                 reviewer_principal=HostPrincipal('host/reviewer'),
                                 evidence_ref='review:fixture')
        self.assertTrue(self.reader.vector_status().ready)
        result = self.reader.retrieve_fused('buffer')
        self.assertEqual(result.vector_status, 'vector_ready')

    def test_pack_real_vector_result(self):
        self.add_trio()
        self.reader.rebuild_vector_index()
        result = self.reader.retrieve_fused('buffer')
        policy = MemoryContextPolicy(
            enabled=True, allowed_source_destinations=((SOURCE, 'local'),))
        pack = MemoryContextPacker(self.reader, policy=policy).pack(
            result, context_window=10000)
        self.assertIn('m01', pack.text)


class JobsAndDeletionTests(Fixture):
    def test_enqueue_process_restart_and_retries(self):
        self.add_trio()
        status = self.reader.enqueue_vector_jobs()
        self.assertEqual(status.pending_jobs, 3)
        self.reader.enqueue_vector_jobs()  # idempotent
        self.assertEqual(self.reader.vector_status().pending_jobs, 3)
        # Simulate a crashed worker: running jobs recover on next process.
        self.conn.execute("UPDATE memory_vector_jobs SET state='running',attempts=1")
        self.conn.commit()
        status = self.reader.process_vector_jobs(limit=2)
        self.assertEqual(status.pending_jobs, 1)
        status = self.reader.process_vector_jobs()
        self.assertTrue(status.ready)

    def test_failed_job_bounded_retries(self):
        self.add('m01', 'alpha m01')
        self.reader.enqueue_vector_jobs()

        class Boom(FakeProvider):
            def encode(self, texts):
                raise RuntimeError('down')
        reader = self.reader_for(provider=Boom())
        for _ in range(3):
            status = reader.process_vector_jobs()
        self.assertEqual(status.failed_jobs, 1)
        self.assertFalse(status.ready)
        row = self.conn.execute(
            'SELECT state,last_error_code FROM memory_vector_jobs').fetchone()
        self.assertEqual(tuple(row), ('failed', 'encoder_failed'))

    def test_erase_and_tombstone_remove_derivatives(self):
        self.add_trio()
        self.reader.rebuild_vector_index()
        self.erase('m01')
        self.assertEqual(self.count('memory_vector_docs'), 2)
        self.assertEqual(self.count('memory_vector_chunks'), 2)
        result = self.reader.retrieve_fused('buffer')
        self.assertNotIn('m01', [c.id for c in result.candidates])
        # Tombstone m02: trigger clears derivatives; restore does not revive.
        plan = self.core.deletion_plan(['m02'], descendants=False)
        self.core.delete(plan, request_id='tomb-m02', mode='tombstone')
        self.assertEqual(self.count('memory_vector_docs'), 1)
        self.core.restore(['m02'])
        # Restore revives canonical visibility, never the deleted derivative.
        self.assertEqual(self.count('memory_vector_docs'), 1)
        self.assertEqual(self.reader.vector_status().status, 'incomplete')

    def test_content_change_clears_old_vector(self):
        self.add_trio()
        self.reader.rebuild_vector_index()
        self.conn.execute("UPDATE memories SET content='changed m01' WHERE id='m01'")
        self.conn.commit()
        self.assertEqual(self.conn.execute(
            "SELECT count(*) FROM memory_vector_chunks WHERE memory_id='m01'"
        ).fetchone()[0], 0)

    def test_late_job_after_erase_does_not_resurrect(self):
        self.add('m01', 'alpha m01')
        self.reader.enqueue_vector_jobs()
        self.erase('m01')  # FK cascade removes the job itself
        status = self.reader.process_vector_jobs()
        self.assertEqual(self.count('memory_vector_chunks'), 0)
        self.assertEqual(self.count('memory_vector_jobs'), 0)
        self.assertTrue(status.ready)

    def test_secret_row_never_sent_to_provider(self):
        self.add('m01', '-----BEGIN PRIVATE KEY----- abc m01')
        with self.assertRaises(SensitiveMemoryError):
            self.reader.rebuild_vector_index()
        self.assertEqual(self.provider.calls, [])

    def test_batch_limit_respected(self):
        for i in range(5):
            self.add(f'm{i:02d}', f'alpha m{i:02d}')
        reader = self.reader_for(provider=FakeProvider(batch_size=2))
        reader.rebuild_vector_index()
        self.assertTrue(all(len(c) <= 2 for c in reader._embedding_provider.calls))

    def test_read_only_search_and_maintenance_denied(self):
        self.add_trio()
        self.reader.rebuild_vector_index()
        ro = self.open(read_only=True)
        reader = self.reader_for(repo=ro)
        self.assertTrue(reader.vector_status().ready)
        self.assertEqual(reader.retrieve_fused('buffer').vector_status, 'vector_ready')
        with self.assertRaises(MemoryAuthorizationError):
            reader.rebuild_vector_index()
        with self.assertRaises(MemoryAuthorizationError):
            reader.enqueue_vector_jobs()

    def test_hashing_provider_end_to_end(self):
        self.add('m01', 'cache buffer eviction policy')
        self.add('m02', 'unrelated cooking recipe')
        reader = self.reader_for(provider=HashingEmbeddingProvider(dimension=64))
        self.assertTrue(reader.rebuild_vector_index().ready)
        result = reader.retrieve_fused('cache buffer')
        self.assertEqual(result.vector_status, 'vector_ready')
        self.assertEqual(result.candidates[0].id, 'm01')


class AdversarialTests(Fixture):
    def test_v2_schema_rejected_before_encode(self):
        repo = self.open(Path(self.path.parent) / 'v2.sqlite')
        repo.migrate(2)
        reader = self.reader_for(repo=repo)
        with self.assertRaises(UnsupportedMemorySchema):
            reader.retrieve_fused('buffer')
        with self.assertRaises(UnsupportedMemorySchema):
            reader.rebuild_vector_index()
        self.assertEqual(self.provider.calls, [])

    def test_encode_runs_outside_store_lock(self):
        self.add_trio()
        seen = []

        class Probe(FakeProvider):
            def encode(self, texts):
                seen.append(reader._lock.locked())
                return super().encode(texts)
        reader = self.reader_for(provider=Probe())
        reader.rebuild_vector_index()
        reader.retrieve_fused('buffer')
        self.assertTrue(seen)
        self.assertEqual(set(seen), {False})

    def test_late_job_erase_during_encode_discarded(self):
        self.add('m01', 'alpha m01')
        self.reader.enqueue_vector_jobs()
        core, erase = self.core, self.erase

        class Erasing(FakeProvider):
            def encode(self, texts):
                erase('m01')
                return super().encode(texts)
        reader = self.reader_for(provider=Erasing())
        reader.process_vector_jobs()
        self.assertEqual(self.count('memory_vector_chunks'), 0)
        self.assertEqual(self.count('memory_vector_jobs'), 0)
        self.assertEqual(self.count('memory_vector_docs'), 0)

    def test_corrupt_partial_schema_fallback_and_rebuild_repairs(self):
        self.add_trio()
        self.conn.execute(
            'CREATE TABLE memory_vector_state(id INTEGER PRIMARY KEY)')
        self.conn.commit()
        self.assertEqual(self.reader.vector_status().status, 'index_corrupt')
        result = self.reader.retrieve_fused('buffer')
        self.assertEqual((result.vector_status, result.vector_reason),
                         ('vector_unavailable', 'index_corrupt'))
        with self.assertRaises(IndexUnavailable):
            self.reader.retrieve_fused('buffer', strict_vector=True)
        self.assertTrue(self.reader.rebuild_vector_index().ready)

    def test_rebuild_failure_keeps_old_active(self):
        self.add_trio()
        self.reader.rebuild_vector_index()

        class Boom(FakeProvider):
            def encode(self, texts):
                raise RuntimeError('down')
        reader = self.reader_for(provider=Boom(model='b' * 64))
        with self.assertRaises(IndexUnavailable):
            reader.rebuild_vector_index()
        # Old active generation untouched; new profile honestly unavailable.
        self.assertEqual(self.reader.vector_status().status, 'ready')
        self.assertEqual(reader.vector_status().status, 'profile_mismatch')
        self.assertEqual(self.reader.retrieve_fused('buffer').vector_status,
                         'vector_ready')


if __name__ == '__main__':
    unittest.main()


class RoundTwoSearchTests(Fixture):
    def test_second_pass_drops_erased_lexical_and_reranks(self):
        self.add('m01', 'alpha m01')
        self.add('m02', 'alpha m02')
        self.reader.rebuild_vector_index()
        original = self.reader._vector_store.hits_from_snapshot
        def erase_after_snapshot(*args):
            hits = original(*args)
            self.erase('m01')
            return hits
        self.reader._vector_store.hits_from_snapshot = erase_after_snapshot
        result = self.reader.retrieve_fused('alpha')
        self.assertEqual([c.id for c in result.candidates], ['m02'])
        self.assertEqual(result.candidates[0].lexical_rank, 1)
        self.assertEqual(result.candidates[0].vector_rank, 1)
        self.assertLess(result.generation, self.reader._generation())

    def test_second_pass_drops_changed_vector_content_and_revision(self):
        for change in ('content', 'revision', 'key'):
            with self.subTest(change=change):
                self.conn.execute('DELETE FROM memories')
                self.conn.commit()
                self.add('m01', 'alpha m01')
                self.reader.rebuild_vector_index()
                original = self.reader._vector_store.hits_from_snapshot
                def mutate_after_snapshot(*args):
                    hits = original(*args)
                    if change == 'content':
                        self.conn.execute("UPDATE memories SET content='new m01'")
                        self.conn.execute('UPDATE memory_meta SET content_digest=?', (digest('new m01'),))
                        self.conn.execute('UPDATE memory_assessments SET content_digest=?', (digest('new m01'),))
                    elif change == 'revision':
                        self.conn.execute('UPDATE memory_meta SET revision=revision+1')
                    else:
                        self.conn.execute("UPDATE memories SET key='new key'")
                    self.conn.commit()
                    return hits
                self.reader._vector_store.hits_from_snapshot = mutate_after_snapshot
                try:
                    self.assertEqual(self.reader.retrieve_fused('buffer').candidates, ())
                finally:
                    self.reader._vector_store.hits_from_snapshot = original

    def test_provider_profile_exception_is_sanitized(self):
        class Boom(FakeProvider):
            def encode(self, texts):
                raise EmbeddingProfileError('private-provider-sentinel')
        with self.assertRaises(IndexUnavailable) as caught:
            encode_texts(Boom(), ['alpha'])
        self.assertEqual(str(caught.exception), 'embedding provider failed')
        self.assertTrue(caught.exception.__suppress_context__)

    def test_strict_empty_query_rejected_without_encode(self):
        with self.assertRaises(IndexUnavailable):
            self.reader.retrieve_fused('!!!', strict_vector=True)
        self.assertEqual(self.provider.calls, [])
