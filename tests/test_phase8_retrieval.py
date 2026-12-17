"""Phase 8.3: lexical contracts and adversarial checks against real SQLite.

Raw SQL below constructs host-bound fixtures, not a supported host write API.
All eligibility timestamps use ManualClock; concurrency uses Events, never sleep.
"""

import hashlib
import io
import logging
import sqlite3
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import FrozenInstanceError, asdict
from pathlib import Path
from unittest.mock import patch

from forgemind.memory import Layer
from forgemind.memory_service import (
    IndexUnavailable, ManualClock, MemoryAuthorizationError, MemoryBusy,
    MemoryDeadlineExceeded, MemoryDeletionCore, MemoryInputError,
    MemoryStateConflict, RetrievalFilters, SensitiveMemoryError,
    UnsupportedMemorySchema,
)
from forgemind.retrieval import (
    EXCERPT_BYTES, MemoryRetriever,
    RetrievalCandidate, RetrievalResult, WorkingCandidate, WorkingInspection,
    _fts5_available,
)
from forgemind.storage.sqlite import SqliteTaskRepository


WALL = 2_000_000_000.0
FTS_AVAILABLE = _fts5_available(None)


def digest(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def ids(result):
    return [row.id for row in result.candidates]


def layout(conn):
    return tuple(tuple(row) for row in conn.execute(
        'SELECT type,name,tbl_name,sql FROM sqlite_master ORDER BY type,name'
    ))


def snapshot(conn):
    return (layout(conn), {row[0]: tuple(sorted(
        (tuple(item) for item in conn.execute('SELECT * FROM "' + row[0] + '"')),
        key=repr,
    )) for row in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
    )})


class RetrievalFixture(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / 'retrieval.sqlite'
        self.clock = ManualClock(WALL)
        patched = patch('forgemind.memory.time.time', side_effect=self.clock.wall)
        patched.start()
        self.addCleanup(patched.stop)
        self.repo = self.open()
        self.repo.migrate(3)
        self.conn = self.repo._conn
        self.core = MemoryDeletionCore(self.repo, clock=self.clock)
        self.reader = self.retriever()

    def open(self, path=None, **kwargs):
        repo = SqliteTaskRepository(self.path if path is None else path, **kwargs)
        self.addCleanup(repo.close)
        return repo

    def retriever(self, repo=None, **kwargs):
        kwargs.setdefault('authorized_source_classes', {'public/check'})
        kwargs.setdefault('clock', self.clock)
        return MemoryRetriever(self.repo if repo is None else repo, **kwargs)

    def add(self, mid, key='cache', content=None, *, repo=None, layer=Layer.SEMANTIC,
            confidence=1.0, created=WALL, verified=WALL, expiry=None,
            source='public/check', state='active', assessment=True, binding='host_bound',
            author='author', verifier='reviewer', principal='host/reviewer',
            author_principal='host/author', commit=True):
        """Canonical + sidecars fixture; no implicit business-policy bypass claim."""
        conn = (self.repo if repo is None else repo)._conn
        content = 'cache ' + mid if content is None else content
        if layer is Layer.WORKING and expiry is None:
            expiry = WALL + 100
        unverified = verified is None
        conn.execute(
            'INSERT INTO memories VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)',
            (mid, layer.value, key, content, author, '/private/raw/source', created,
             expiry, None if unverified else verifier, None if unverified else '/private/raw/evidence',
             verified, 0 if unverified else confidence, None if layer is Layer.WORKING else 'parent/' + mid),
        )
        conn.execute(
            'INSERT INTO memory_meta VALUES (?,?,0,?,?,?, ?,NULL,NULL,0)',
            (mid, digest(content), state, source, 'host-fixture-v1', expiry),
        )
        if assessment:
            conn.execute(
                'INSERT INTO memory_assessments VALUES (?,?,?,?,?,?,?,?,?)',
                (mid, digest(content), principal, author_principal, digest('evidence/' + mid),
                 'check', binding, 'host-fixture-v1', WALL),
            )
        if commit:
            conn.commit()
        return mid

    def branches(self, **kwargs):
        yield self.retriever(fts_mode='disabled', **kwargs)
        if FTS_AVAILABLE:
            self.reader.enable_fts()
            yield self.retriever(fts_mode='required', **kwargs)

    def enable(self):
        if not FTS_AVAILABLE:
            self.skipTest('SQLite FTS5 profile unavailable')
        return self.reader.enable_fts()

    def generation(self):
        return self.conn.execute('SELECT generation FROM memory_collection').fetchone()[0]

    def match_ids(self, term):
        return [row[0] for row in self.conn.execute(
            'SELECT d.memory_id FROM memory_fts JOIN memory_fts_docs d '
            'ON d.rowid=memory_fts.rowid WHERE memory_fts MATCH ? ORDER BY d.memory_id',
            ('"' + term + '"',),
        )]

    def assert_index(self, reader=None):
        status = (self.reader if reader is None else reader).index_status()
        self.assertTrue(status.parity_ok, status)
        self.assertEqual(status.indexed_generation, status.generation)
        self.assertEqual(status.indexed_count, status.active_count)
        return status

    def relation(self, left, right, kind):
        with self.conn:
            self.conn.execute('INSERT INTO memory_relations VALUES (?,?,?,?,?,?,?)',
                              (left + '/' + right, left, right, kind, 'host/reviewer', 'opaque/check', WALL))


class AdversarialRegressionTests(RetrievalFixture):
    def test_incompatible_tokenizer_corpus_falls_back_without_missed_words(self):
        # These normalized words have boundaries not represented by unicode61.
        self.add('dotted', key='İ', content='İstanbul')
        self.add('private', key='other', content='left\ue000right')
        self.add('new-letter', key='other', content='\U0001e900')
        self.enable()
        for query, expected in [('i', ['dotted']), ('stanbul', ['dotted']), ('left', ['private']),
                                ('\U0001e922', ['new-letter'])]:
            result = self.reader.retrieve(query)
            self.assertEqual(ids(result), expected)
            self.assertEqual(result.branch, 'lexical_fallback')
            self.assertEqual(result.branch_reason, 'tokenizer_incompatible')
            with self.assertRaises(IndexUnavailable):
                self.retriever(fts_mode='required').retrieve(query)

    def test_underscore_only_query_does_not_silently_drop_term(self):
        self.add('underscore', key='_', content='punctuation')
        self.enable()
        result = self.reader.retrieve('_')
        self.assertEqual(ids(result), ['underscore'])
        self.assertEqual(result.branch_reason, 'tokenizer_incompatible')

    def test_inaccessible_tokenizer_incompatibility_does_not_change_branch(self):
        self.add('ok')
        self.add('hidden', content='İstanbul', source='restricted/local')
        self.enable()
        result = self.reader.retrieve('cache')
        self.assertEqual(ids(result), ['ok'])
        self.assertEqual(result.branch, 'fts5')
        self.assertNotIn('hidden', repr(result))

    def test_fts_word_boundaries_match_fallback_before_limit(self):
        # Python \w+ treats underscore as part of the word; unicode61 splits it.
        for index in range(101):
            self.add('blocked%03d' % index, key='cache_hidden', content='cache_hidden', commit=False)
        self.add('target', key='cache', content='cache')
        expected = ids(self.retriever(fts_mode='disabled').retrieve('cache', limit=1))
        self.assertEqual(expected, ['target'])
        self.enable()
        result = self.reader.retrieve('cache', limit=1)
        self.assertEqual(ids(result), expected)
        self.assertFalse(result.truncated)

    def test_rebuild_repairs_missing_postings(self):
        self.add('m01', content='cache sentinel')
        self.enable()
        with self.conn:
            row = self.conn.execute('SELECT rowid,key_text,content_text FROM memory_fts_docs').fetchone()
            self.conn.execute(
                "INSERT INTO memory_fts(memory_fts,rowid,key_text,content_text) VALUES ('delete',?,?,?)", tuple(row),
            )
        self.assertFalse(self.reader.index_status().parity_ok)
        self.assertEqual(self.match_ids('sentinel'), [])
        self.assertTrue(self.reader.rebuild_indexes().parity_ok)
        self.assertEqual(self.match_ids('sentinel'), ['m01'])


class GoldenAndRankingTests(RetrievalFixture):
    def golden(self):
        rows = (
            ('fifo', 'fifo queue'), ('stack', 'lifo stack'), ('sqlite', 'cache sqlite'),
            ('cache', 'cache files'), ('ttl', 'expiry strict'), ('unicode', 'café nfc'),
            ('backup', 'wal checkpoint'), ('retention', 'semantic retention'),
            ('routing', 'cache architect'), ('ttl-old', 'expiry inclusive'),
            ('duplicate', 'cache sqlite'),
        )
        for number, (key, content) in enumerate(rows, 1):
            self.add('m%02d' % number, key, content, commit=False)
        self.conn.commit()
        self.relation('m05', 'm10', 'contradicts')

    def test_ret001_mini_golden_both_branches(self):
        self.golden()
        for reader in self.branches():
            for query, expected in [('fifo', ['m01']), ('sqlite', ['m03']),
                                    ('cache', ['m04', 'm03', 'm09']), ('CAFÉ', ['m06']), ('saffron', [])]:
                with self.subTest(mode=reader._mode, query=query):
                    result = reader.retrieve(query)
                    self.assertEqual(ids(result), expected)
                    if query in ('sqlite', 'cache'):
                        representative = next(c for c in result.candidates if c.id == 'm03')
                        self.assertEqual([a.id for a in representative.aliases], ['m11'])
                        self.assertEqual(asdict(representative.aliases[0]), {
                            'id': 'm11', 'layer': Layer.SEMANTIC, 'key': 'duplicate', 'source_class': 'public/check',
                        })
                        with self.assertRaises(FrozenInstanceError):
                            representative.aliases[0].id = 'changed'

    def test_ret001_raw_bm25_weights_and_rebuild_citations(self):
        self.golden()
        self.enable()
        for query, expected in [('cache', ['m04', 'm03', 'm09', 'm11']), ('sqlite', ['m03', 'm11'])]:
            rows = self.conn.execute(
                'SELECT d.memory_id,bm25(memory_fts,4.0,1.0) AS score FROM memory_fts '
                'JOIN memory_fts_docs d ON d.rowid=memory_fts.rowid WHERE memory_fts MATCH ? '
                'ORDER BY score,d.memory_id', (query,),
            ).fetchall()
            self.assertEqual([r[0] for r in rows], expected)
            self.assertLess(rows[0][1], rows[1][1])
        before = self.reader.retrieve('cache')
        self.reader.rebuild_indexes()
        self.assertEqual(self.reader.retrieve('cache'), before)
        self.reader.disable_fts()
        self.reader.rebuild_indexes()
        self.assertEqual(self.reader.retrieve('cache'), before)

    def test_ret001_ties_confidence_created_id(self):
        # Equal key/content lengths and term frequencies; distinct content digests.
        for mid, confidence, created in [('d', .8, WALL), ('c', 1, WALL - 1),
                                          ('b', 1, WALL), ('a', 1, WALL)]:
            self.add(mid, 'key', 'cache ' + mid, confidence=confidence, created=created)
        for reader in self.branches():
            self.assertEqual(ids(reader.retrieve('cache')), ['a', 'b', 'c', 'd'])

    def test_exact_digest_alias_count_does_not_boost_rank(self):
        self.add('a', 'cache', 'cache one')
        self.add('b', 'other', 'cache two')
        for index in range(10):
            self.add('alias%02d' % index, 'other', 'cache two')
        for reader in self.branches():
            result = reader.retrieve('cache', limit=2)
            self.assertEqual(result.candidates[0].id, 'a')
            self.assertEqual(len(result.candidates), 2)
            self.assertEqual(len(result.candidates[1].aliases), 10)

    def test_same_text_contradicts_supersedes_do_not_merge(self):
        for kind in ('contradicts', 'supersedes', 'duplicates'):
            self.add(kind + 'a', kind, 'cache ' + kind)
            self.add(kind + 'b', kind, 'cache ' + kind)
            self.relation(kind + 'a', kind + 'b', kind)
        for reader in self.branches():
            for kind in ('contradicts', 'supersedes', 'duplicates'):
                result = reader.retrieve(kind)
                self.assertEqual(len(result.candidates), 1 if kind == 'duplicates' else 2)
                self.assertEqual(len(result.candidates[0].aliases), 1 if kind == 'duplicates' else 0)

    def test_branch_cap_and_limit_counts_groups(self):
        for index in range(101):
            self.add('m%03d' % index, content='cache ' + str(index), commit=False)
        self.conn.commit()
        for reader in self.branches():
            result = reader.retrieve('cache', limit=50)
            self.assertEqual(len(result.candidates), 50)
            self.assertTrue(result.truncated)
            self.assertTrue(result.candidate_limit_reached)
            self.assertEqual(result.candidates[-1].rank, 50)
        # Exactly 100 conservatively reports the branch cap too.
        with self.conn:
            self.conn.execute("DELETE FROM memories WHERE id='m100'")
        for reader in self.branches():
            self.assertTrue(reader.retrieve('cache', limit=1).truncated)

    def test_limit_is_groups_after_dedup(self):
        self.add('a', 'cache', 'cache first')
        self.add('b', 'cache', 'cache first')
        self.add('c', 'cache', 'cache third')
        for reader in self.branches():
            result = reader.retrieve('cache', limit=2)
            self.assertEqual(ids(result), ['a', 'c'])
            self.assertEqual([c.rank for c in result.candidates], [1, 3])
            self.assertFalse(result.truncated)


class EligibilityTests(RetrievalFixture):
    def test_ret002_filter_before_limit_101_plus_one(self):
        for index in range(101):
            self.add('hidden%03d' % index, 'cache', 'cache cache cache ' + str(index),
                     source='public/blocked', commit=False)
        self.add('target', 'other', 'cache target')
        for reader in self.branches(authorized_source_classes={'public/check', 'public/blocked'}):
            result = reader.retrieve('cache', filters=RetrievalFilters(source_allowlist=('public/check',)), limit=1)
            self.assertEqual(ids(result), ['target'])
            self.assertFalse(result.truncated)
            self.assertFalse(result.candidate_limit_reached)
            self.assertEqual(result.candidates[0].rank, 1)
            self.assertNotIn('hidden', repr(result))
            self.assertNotIn('blocked', repr(result))

    def test_ret002_f01_f08_exact_oracle(self):
        base = dict(created=WALL - 10, verified=WALL - 5, expiry=WALL + 1, confidence=.8)
        variants = [dict(), dict(layer=Layer.EPISODIC), dict(confidence=.799),
                    dict(source='public/check-extra'), dict(expiry=WALL),
                    dict(created=WALL), dict(verified=WALL)]
        for index, change in enumerate(variants, 1):
            self.add('f%02d' % index, **(base | change))
        other = self.open(':memory:')
        other.migrate(3)
        self.add('f08', content='cache private sentinel', repo=other, **base)
        filters = RetrievalFilters(layers=(Layer.SEMANTIC,), min_confidence=.8,
                                   source_allowlist=('public/check',), created_from=WALL - 10,
                                   created_before=WALL, verified_from=WALL - 5, verified_before=WALL)
        for reader in self.branches(authorized_source_classes={'public/check', 'public/check-extra'}):
            result = reader.retrieve('cache', filters=filters)
            self.assertEqual(ids(result), ['f01'])
            for index in range(2, 9):
                self.assertNotIn('f%02d' % index, repr(result))
            widened = RetrievalFilters(layers=(Layer.SEMANTIC,), min_confidence=.8,
                                       source_allowlist=('public/check', 'public/check-extra'),
                                       created_from=WALL - 10, created_before=WALL,
                                       verified_from=WALL - 5, verified_before=WALL)
            self.assertEqual(set(ids(reader.retrieve('cache', filters=widened))), {'f01', 'f04'})

    def test_lower_window_boundaries_exclude_below_include_equal(self):
        self.add('ok', created=WALL - 10, verified=WALL - 5)
        self.add('created-low', created=WALL - 10.001, verified=WALL - 5)
        self.add('verified-low', created=WALL - 10, verified=WALL - 5.001)
        filters = RetrievalFilters(created_from=WALL - 10, verified_from=WALL - 5)
        for reader in self.branches():
            self.assertEqual(ids(reader.retrieve('cache', filters=filters)), ['ok'])

    def test_empty_allowlist_and_empty_authorization(self):
        self.add('visible')
        for reader in self.branches():
            self.assertEqual(ids(reader.retrieve('cache', filters=RetrievalFilters(source_allowlist=()))), [])
            self.assertEqual(ids(reader.retrieve('cache', filters=RetrievalFilters(source_allowlist=('public',)))), [])
            self.assertEqual(ids(self.retriever(authorized_source_classes=set(), fts_mode=reader._mode).retrieve('cache')), [])

    def test_negative_eligibility_each_reason_both_branches(self):
        self.add('ok')
        for state in ('quarantined', 'superseded', 'tombstoned'):
            self.add(state, state=state)
        self.add('no-meta')
        self.add('no-assessment', assessment=False)
        self.add('assessment-digest')
        self.add('meta-digest')
        self.add('canonical-digest')
        self.add('not-independent', principal=' ÉQUIPE ', author_principal='E\u0301quipe')
        self.add('unbound', binding='legacy_unbound')
        self.add('unauthorized', source='restricted/local')
        self.add('working', layer=Layer.WORKING)
        self.add('expired', expiry=WALL)
        with self.conn:
            self.conn.execute("DELETE FROM memory_meta WHERE memory_id='no-meta'")
            self.conn.execute("UPDATE memory_assessments SET content_digest=? WHERE memory_id='assessment-digest'", ('0' * 64,))
            self.conn.execute("UPDATE memory_meta SET content_digest=? WHERE memory_id='meta-digest'", ('0' * 64,))
            self.conn.execute("UPDATE memories SET content='changed cache' WHERE id='canonical-digest'")
        for reader in self.branches():
            result = reader.retrieve('cache')
            self.assertEqual(ids(result), ['ok'])
            self.assertFalse(result.truncated)
            self.assertEqual(result.candidates[0].rank, 1)
            self.assertEqual(result.candidates[0].aliases, ())

    def test_legacy_unbound_requires_switch_and_authorization(self):
        draft = self.repo.memory.remember('cache', 'cache legacy', author='dev', source='run')
        self.repo.memory.verify(draft.id, verifier='tester', evidence='opaque', confidence=1)
        child = self.repo.memory.promote(draft.id, Layer.SEMANTIC)
        for mode in ('disabled', 'optional'):
            if FTS_AVAILABLE:
                self.reader.enable_fts()
            for legacy, sources, expected in [
                (False, {'legacy/unbound'}, []), (True, {'public/check'}, []),
                (True, {'legacy/unbound'}, [child.id]),
            ]:
                reader = self.retriever(fts_mode=mode, allow_legacy_unbound=legacy,
                                        authorized_source_classes=sources)
                self.assertEqual(ids(reader.retrieve('cache')), expected)

    def test_sec006_boundary_b_m12_never_affects_a(self):
        self.add('m01', 'fifo', 'fifo queue')
        other = self.open(':memory:')
        other.migrate(3)
        self.add('m12', 'forbidden', 'private sentinel', repo=other)
        self.assertEqual(ids(self.retriever(other).retrieve('sentinel')), ['m12'])
        for reader in self.branches():
            baseline = reader.retrieve('sentinel')
            self.assertEqual(ids(baseline), [])
            self.assertFalse(baseline.truncated)
            self.assertNotIn('m12', repr(baseline))
            self.assertEqual(reader.index_status().active_count, 1)
            self.assertEqual(ids(reader.retrieve('forbidden')), [])
            before = reader.retrieve('fifo')
            for n in range(20):
                self.add(reader._mode + 'other%d' % n, 'fifo', 'fifo forbidden ' + str(n), repo=other)
            self.assertEqual(reader.retrieve('fifo'), before)


class QueryAndCitationTests(RetrievalFixture):
    def test_ret003_unicode_accent_casefold_greek_and_separators(self):
        self.add('cafe', 'unicode', 'Café')
        self.add('decomposed', 'unicode', 'Cafe\u0301')
        self.add('street', 'Straße', 'road')
        self.add('greek', 'ΟΣ', 'κόσμος')
        self.add('emoji', 'other', 'alpha😀beta，gamma!')
        for reader in self.branches():
            for query in ('Café', 'Cafe\u0301', 'CAFÉ'):
                self.assertEqual(set(ids(reader.retrieve(query))), {'cafe', 'decomposed'})
            self.assertEqual(ids(reader.retrieve('cafe')), [])
            for query in ('Straße', 'STRASSE', 'strasse'):
                self.assertEqual(ids(reader.retrieve(query)), ['street'])
            for query in ('ΟΣ', 'ος', 'οσ', 'ΚΌΣΜΟΣ'):
                self.assertEqual(ids(reader.retrieve(query)), ['greek'])
            for query in ('alpha', 'beta', 'gamma', 'alpha😀beta'):
                self.assertEqual(ids(reader.retrieve(query)), ['emoji'])

    def test_ret003_chinese_whole_token_not_substring(self):
        self.add('zh', 'topic', '中文检索 词项')
        for reader in self.branches():
            self.assertEqual(ids(reader.retrieve('中文检索')), ['zh'])
            self.assertEqual(ids(reader.retrieve('词项')), ['zh'])
            self.assertEqual(ids(reader.retrieve('中文')), [])
            self.assertEqual(ids(reader.retrieve('检索')), [])

    def test_ret003_operators_are_literal_terms(self):
        self.add('cache', 'cache', 'first')
        self.add('sqlite', 'sqlite', 'second')
        self.add('or', 'or', 'third')
        self.add('near', 'near', 'fourth')
        self.add('key', 'key', 'fifth')
        expected = {
            'cache OR sqlite': {'cache', 'sqlite', 'or'},
            'cache NEAR sqlite': {'cache', 'sqlite', 'near'},
            'key:cache': {'key', 'cache'}, '"cache"': {'cache'},
            'cache NOT sqlite': {'cache', 'sqlite'},
            "cache'); DROP TABLE memories; --": {'cache'},
        }
        for reader in self.branches():
            for query, want in expected.items():
                with self.subTest(mode=reader._mode, query=query):
                    self.assertEqual(set(ids(reader.retrieve(query))), want)
        self.assertEqual(self.conn.execute('SELECT count(*) FROM memories').fetchone()[0], 5)
        self.assertEqual(self.conn.execute('PRAGMA integrity_check').fetchone()[0], 'ok')

    def test_ret004_blank_punctuation_stopword_and_duplicate_terms(self):
        self.add('the', 'the', 'the word')
        self.add('cache', 'cache', 'cache word')
        for reader in self.branches():
            for query in ('', ' ', '\t\n', '\u2003'):
                with self.assertRaises(MemoryInputError):
                    reader.retrieve(query)
            self.assertEqual(ids(reader.retrieve('!!!')), [])
            self.assertEqual(ids(reader.retrieve('the')), ['the'])
            self.assertEqual(reader.retrieve('cache cache CACHE'), reader.retrieve('cache'))

    def test_ret004_term_and_utf8_byte_bounds(self):
        for reader in self.branches():
            self.assertEqual(len(reader.retrieve(' '.join('w%d' % n for n in range(32))).query_terms), 32)
            with self.assertRaises(MemoryInputError):
                reader.retrieve(' '.join('w%d' % n for n in range(33)))
            self.assertEqual(reader.retrieve('!' * 4096).candidates, ())
            self.assertEqual(len(reader.retrieve('é' * 2048).query_terms), 1)
            for bad in ('!' * 4097, 'é' * 2048 + '!'):
                with self.assertRaises(MemoryInputError) as raised:
                    reader.retrieve(bad)
                self.assertNotIn(bad, str(raised.exception))

    def test_ret004_limit_and_filter_validation_precedes_sql(self):
        for valid in (1, 50):
            self.reader.retrieve('cache', limit=valid)
        calls = []
        self.conn.set_trace_callback(calls.append)
        try:
            for bad in (0, 51, True, False, -1, 1.0, '10', None):
                with self.assertRaises(MemoryInputError):
                    self.reader.retrieve('cache', limit=bad)
            for bad in ({}, [], True, 'public/check'):
                with self.assertRaises(MemoryInputError):
                    self.reader.retrieve('cache', filters=bad)
        finally:
            self.conn.set_trace_callback(None)
        self.assertEqual(calls, [])

    def test_sec004_secret_query_rejected_without_sql_logs_or_echo(self):
        # Synthetic pattern fragments are assembled only in transient test memory.
        secrets = ['sk-' + 'X' * 25, 'AKIA' + 'Z' * 16, 'ghp_' + 'x' * 30,
                   '-----BEGIN ' + 'PRIVATE KEY-----', 'Bearer ' + 'x' * 24]
        stream = io.StringIO()
        handler = logging.StreamHandler(stream)
        logger = logging.getLogger()
        logger.addHandler(handler)
        self.addCleanup(logger.removeHandler, handler)
        statements = []
        before = snapshot(self.conn)
        self.conn.set_trace_callback(statements.append)
        try:
            for secret in secrets:
                for method in (self.reader.retrieve, self.reader.inspect_working):
                    with self.assertRaises(SensitiveMemoryError) as raised:
                        method(secret)
                    self.assertNotIn(secret, str(raised.exception))
                    self.assertNotIn(secret, stream.getvalue())
        finally:
            self.conn.set_trace_callback(None)
        self.assertEqual(statements, [])
        self.assertEqual(snapshot(self.conn), before)

    def test_sec006_invalid_query_no_echo_no_sql(self):
        statements = []
        self.conn.set_trace_callback(statements.append)
        try:
            for bad in ('cache\0sentinel', 'cache\ud800sentinel', None, b'cache', 1, True, ['cache']):
                for method in (self.reader.retrieve, self.reader.inspect_working):
                    with self.assertRaises(MemoryInputError) as raised:
                        method(bad)
                    self.assertNotIn('cache', str(raised.exception))
                    self.assertNotIn('sentinel', str(raised.exception))
        finally:
            self.conn.set_trace_callback(None)
        self.assertEqual(statements, [])

    def test_ret007_multibyte_citation_offsets_digest_and_frozen_dtos(self):
        content = '前缀😀 ' * 70 + 'Cafe\u0301 ' + '界😀' * 200
        self.add('multi', 'unicode', content)
        for reader in self.branches():
            result = reader.retrieve('CAFÉ')
            candidate = result.candidates[0]
            raw = content.encode('utf-8')
            expected_start = len(content[:content.index('Cafe')].encode('utf-8'))
            self.assertEqual(candidate.excerpt_start, expected_start)
            self.assertEqual(raw[candidate.excerpt_start:candidate.excerpt_end].decode('utf-8'), candidate.excerpt)
            self.assertLessEqual(len(candidate.excerpt.encode('utf-8')), EXCERPT_BYTES)
            self.assertGreater(len(candidate.excerpt.encode('utf-8')), EXCERPT_BYTES - 4)
            self.assertTrue(candidate.excerpt.startswith('Cafe\u0301'))
            self.assertEqual(candidate.content_digest, digest(content))
            self.assertRegex(candidate.citation, r'^\[mem:multi:[0-9a-f]{12}:\d+-\d+\]$')
            self.assertEqual(candidate.citation,
                             '[mem:multi:%s:%d-%d]' % (digest(content)[:12], expected_start, candidate.excerpt_end))
            self.assertEqual(candidate.evidence_digest_prefix, digest('evidence/multi')[:12])
            self.assertEqual(candidate.verifier_principal, 'host/reviewer')
            self.assertEqual(candidate.author_principal, 'host/author')
            self.assertEqual(candidate.evidence_kind, 'check')
            self.assertNotIn('/private/', repr(result))
            self.assertNotIn('evidence', asdict(candidate))
            self.assertIsInstance(result.candidates, tuple)
            for dto, name in ((candidate, 'excerpt'), (result, 'generation'), (reader.index_status(), 'enabled')):
                with self.assertRaises(FrozenInstanceError):
                    setattr(dto, name, None)

    def test_ret007_key_only_match_excerpt_starts_at_zero(self):
        self.add('key-only', 'cache', '😀 no term ' + 'é' * 400)
        for reader in self.branches():
            candidate = reader.retrieve('cache').candidates[0]
            self.assertEqual(candidate.excerpt_start, 0)
            self.assertLessEqual(candidate.excerpt_end, 512)
            self.assertTrue(candidate.excerpt.startswith('😀 no term'))

    def test_ret008_explanation_only_safe_provenance(self):
        self.add('ok')
        self.add('private-id', content='cache classified', source='restricted/local')
        with self.conn:
            self.conn.execute("UPDATE memory_assessments SET evidence_kind='/private/unsafe',evidence_digest='raw' WHERE memory_id='ok'")
        for reader in self.branches():
            result = reader.retrieve('cache')
            candidate = result.candidates[0]
            self.assertIn(result.branch, candidate.explanation)
            self.assertIn('cache', candidate.explanation)
            self.assertIn('key=', candidate.explanation)
            self.assertIn(result.config_version, candidate.explanation)
            self.assertNotIn('private-id', repr(result))
            self.assertNotIn('classified', repr(result))
            self.assertNotIn('/private/', repr(result))
            self.assertEqual(candidate.evidence_kind, 'opaque')
            self.assertEqual(candidate.evidence_digest_prefix, '')


class IndexLifecycleTests(RetrievalFixture):
    def test_ret014_optional_required_disabled_and_probe_unavailable(self):
        self.add('ok')
        absent = lambda conn: False
        optional = self.retriever(fts_probe=absent)
        result = optional.retrieve('cache')
        self.assertEqual(ids(result), ['ok'])
        self.assertEqual((result.branch, result.branch_reason), ('lexical_fallback', 'fts_unavailable'))
        required = self.retriever(fts_mode='required', fts_probe=absent)
        before, changes = snapshot(self.conn), self.conn.total_changes
        for method in (required.enable_fts, required.rebuild_indexes):
            with self.assertRaises(IndexUnavailable):
                method()
        with self.assertRaises(IndexUnavailable):
            required.retrieve('cache')
        self.assertEqual(self.conn.total_changes, changes)
        self.assertEqual(snapshot(self.conn), before)
        self.assertFalse(optional.enable_fts().enabled)
        self.assertEqual(snapshot(self.conn), before)
        if FTS_AVAILABLE:
            self.enable()
            self.assertEqual(ids(self.reader.retrieve('cache')), ids(result))
            self.assertEqual(optional.retrieve('cache').branch, 'lexical_fallback')
            disabled = self.retriever(fts_mode='disabled')
            self.assertEqual(disabled.retrieve('cache').branch_reason, 'fts_disabled')
            self.assertEqual(self.reader.retrieve('cache').branch, 'fts5')

    def test_required_not_enabled_and_punctuation_does_not_mask_failure(self):
        required = self.retriever(fts_mode='required')
        for query in ('cache', '!!!'):
            with self.assertRaises(IndexUnavailable):
                required.retrieve(query)
        self.assertEqual(self.reader.retrieve('cache').branch, 'lexical_fallback')

    def test_enable_disable_idempotence_no_generation_or_deletion_plan_change(self):
        self.add('ok')
        plan = self.core.deletion_plan(['ok'])
        generation = self.generation()
        self.assertFalse(self.reader.index_status().enabled)
        self.enable()
        first = self.reader.retrieve('cache')
        for method in (self.reader.enable_fts, self.reader.enable_fts, self.reader.rebuild_indexes):
            self.assertTrue(method().parity_ok)
            self.assertEqual(self.generation(), generation)
            self.assertEqual(self.reader.retrieve('cache'), first)
        for _ in range(2):
            self.assertFalse(self.reader.disable_fts().enabled)
            self.assertEqual(self.generation(), generation)
            self.assertFalse(self.conn.execute(
                "SELECT 1 FROM sqlite_master WHERE name LIKE 'memory_fts%' OR name='memory_index_state'"
            ).fetchone())
        self.assertEqual(ids(self.reader.retrieve('cache')), ['ok'])
        receipt = self.core.delete(plan, request_id='old-plan-still-valid', mode='erase')
        self.assertEqual(receipt.generation, generation + 1)
        self.reader.enable_fts()
        self.assertEqual(ids(self.reader.retrieve('cache')), [])
        self.assertEqual(self.assert_index().indexed_count, 0)

    def test_mig006_shadow_insert_update_delete_triggers_and_integrity(self):
        self.add('ok', content='cache sentinel')
        self.enable()
        self.assertEqual(self.match_ids('sentinel'), ['ok'])
        with self.conn:
            self.conn.execute("UPDATE memory_fts_docs SET content_text='replacement' WHERE memory_id='ok'")
        self.assertEqual(self.match_ids('sentinel'), [])
        self.assertEqual(self.match_ids('replacement'), ['ok'])
        self.assertFalse(self.reader.index_status().parity_ok)
        with self.conn:
            self.conn.execute("DELETE FROM memory_fts_docs WHERE memory_id='ok'")
        self.assertEqual(self.match_ids('replacement'), [])
        with self.conn:
            self.conn.execute('INSERT INTO memory_fts_docs VALUES (?,?,?)', ('ok', 'cache', 'cache sentinel'))
            self.conn.execute("INSERT INTO memory_fts(memory_fts,rank) VALUES ('integrity-check',1)")
        self.assert_index()

    def test_mig006_writable_readonly_reopen_and_migrate_noop(self):
        self.add('ok')
        self.enable()
        before = self.reader.retrieve('cache')
        for read_only in (False, True):
            repo = self.open(read_only=read_only)
            reader = self.retriever(repo)
            schema = layout(repo._conn)
            changes = repo._conn.total_changes
            repo.migrate(3)
            self.assertEqual(layout(repo._conn), schema)
            self.assertEqual(repo._conn.total_changes, changes)
            payloads = {path: path.read_bytes() for path in (self.path, Path(str(self.path) + '-wal'))
                        if path.exists()} if read_only else {}
            self.assertEqual(reader.retrieve('cache'), before)
            self.assertTrue(reader.index_status().parity_ok)
            if read_only:
                for method in (reader.enable_fts, reader.rebuild_indexes, reader.disable_fts):
                    with self.assertRaises(MemoryAuthorizationError):
                        method()
                self.assertEqual(repo._conn.total_changes, changes)
                self.assertEqual({path: path.read_bytes() for path in payloads}, payloads)
        reopened = self.retriever(self.open())
        self.assertTrue(reopened.index_status().enabled)

    def test_mig006_partial_and_rewritten_fts_layout_rejected(self):
        self.enable()
        # Restore each committed corrupt fixture after checking both open modes.
        for statement in (
            'DROP TRIGGER memory_fts_ad', 'DROP TABLE memory_index_state',
            'CREATE TABLE memory_fts_extra(x)',
        ):
            with self.subTest(statement=statement):
                self.conn.execute(statement)
                self.conn.commit()
                for read_only in (False, True):
                    with self.assertRaises(ValueError):
                        SqliteTaskRepository(self.path, read_only=read_only)
                # Repair fixtures from the exact reference DDL, not through a service bypass.
                from forgemind.memory import FTS_SCHEMA
                if statement.startswith('DROP TRIGGER'):
                    self.conn.execute(FTS_SCHEMA[3])
                elif statement.startswith('DROP TABLE'):
                    self.conn.execute(FTS_SCHEMA[-1])
                    self.conn.execute('INSERT INTO memory_index_state VALUES (1,?,?)',
                                      ('phase8-lexical-nfc-casefold-v1', self.generation()))
                else:
                    self.conn.execute('DROP TABLE memory_fts_extra')
                self.conn.commit()
        self.conn.execute('DROP TRIGGER memory_fts_ai')
        self.conn.execute('CREATE TRIGGER memory_fts_ai AFTER INSERT ON memory_fts_docs BEGIN SELECT 1; END')
        self.conn.commit()
        with self.assertRaises(ValueError):
            SqliteTaskRepository(self.path)
        with self.assertRaises(UnsupportedMemorySchema):
            self.reader.rebuild_indexes()

    def test_mig006_v1_v2_with_any_fts_objects_rejected(self):
        if not FTS_AVAILABLE:
            self.skipTest('SQLite FTS5 profile unavailable')
        for version in (1, 2):
            path = self.path.parent / ('v%d.sqlite' % version)
            repo = self.open(path)
            if version == 2:
                repo.migrate(2)
            with repo._conn:
                repo._conn.execute('CREATE VIRTUAL TABLE memory_fts USING fts5(text)')
            for read_only in (False, True):
                with self.assertRaises(ValueError):
                    SqliteTaskRepository(path, read_only=read_only)
            with self.assertRaises(ValueError):
                repo.migrate(3)

    def test_unmigrated_schema_all_retrieval_operations_rejected(self):
        for version in (1, 2):
            repo = self.open(':memory:')
            if version == 2:
                repo.migrate(2)
            reader = self.retriever(repo)
            before = snapshot(repo._conn)
            for method, args in ((reader.retrieve, ('cache',)), (reader.inspect_working, ('cache',)),
                                 (reader.enable_fts, ()), (reader.rebuild_indexes, ()),
                                 (reader.disable_fts, ()), (reader.index_status, ())):
                with self.assertRaises(UnsupportedMemorySchema):
                    method(*args)
            self.assertEqual(snapshot(repo._conn), before)
            # Legacy remains usable without sidecars/index tables on both versions.
            draft = repo.memory.remember('cache', 'cache legacy', author='dev', source='run')
            repo.memory.verify(draft.id, verifier='tester', evidence='ok', confidence=1)
            child = repo.memory.promote(draft.id, Layer.SEMANTIC)
            self.assertEqual(repo.memory.search('cache')[0].memory.id, child.id)

    def test_nested_transactions_rejected_preserving_pending_writes(self):
        self.enable()
        self.conn.execute('BEGIN')
        self.conn.execute("UPDATE memory_collection SET generation=generation+1 WHERE id=1")
        pending = self.generation()
        try:
            for method, args in ((self.reader.retrieve, ('cache',)), (self.reader.inspect_working, ('cache',)),
                                 (self.reader.enable_fts, ()), (self.reader.rebuild_indexes, ()),
                                 (self.reader.disable_fts, ()), (self.reader.index_status, ())):
                with self.assertRaises(MemoryStateConflict):
                    method(*args)
                self.assertTrue(self.conn.in_transaction)
                self.assertEqual(self.generation(), pending)
        finally:
            self.conn.rollback()

    def test_index_ddl_failure_rolls_back_every_object(self):
        if not FTS_AVAILABLE:
            self.skipTest('SQLite FTS5 profile unavailable')
        self.add('ok')
        before = snapshot(self.conn)
        # Deny progressively later DDL and payload writes using the real authorizer.
        for action, name in ((sqlite3.SQLITE_CREATE_VTABLE, 'memory_fts'),
                             (sqlite3.SQLITE_CREATE_TRIGGER, 'memory_fts_au'),
                             (sqlite3.SQLITE_CREATE_TABLE, 'memory_index_state'),
                             (sqlite3.SQLITE_INSERT, 'memory_fts_docs')):
            denied = []
            def authorize(code, arg1, arg2, database, trigger):
                if code == action and arg1 == name:
                    denied.append((code, arg1))
                    return sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK
            self.conn.set_authorizer(authorize)
            try:
                with self.assertRaises(sqlite3.DatabaseError):
                    self.reader.enable_fts()
            finally:
                self.conn.set_authorizer(None)
            self.assertTrue(denied)
            self.assertEqual(snapshot(self.conn), before)
            self.assertFalse(self.conn.in_transaction)
        self.assertTrue(self.reader.enable_fts().parity_ok)

    def test_rebuild_and_disable_failure_preserve_original_index(self):
        self.add('ok')
        self.enable()
        before = snapshot(self.conn)
        before_result = self.reader.retrieve('cache')
        for method, action, target in ((self.reader.rebuild_indexes, sqlite3.SQLITE_DELETE, 'memory_fts_docs'),
                                       (self.reader.disable_fts, sqlite3.SQLITE_DROP_TABLE, 'memory_fts_docs')):
            self.conn.set_authorizer(lambda code, name, *rest:
                                     sqlite3.SQLITE_DENY if code == action and name == target else sqlite3.SQLITE_OK)
            try:
                with self.assertRaises(sqlite3.DatabaseError):
                    method()
            finally:
                self.conn.set_authorizer(None)
            self.assertEqual(snapshot(self.conn), before)
            self.assertEqual(self.reader.retrieve('cache'), before_result)
            self.assert_index()

    def test_generation_mismatch_fallback_required_and_normal_write_stays_stale(self):
        self.add('ok')
        self.enable()
        with self.conn:
            self.conn.execute('UPDATE memory_collection SET generation=generation+1')
        status = self.reader.index_status()
        self.assertFalse(status.parity_ok)
        self.assertEqual(self.reader.retrieve('cache').branch_reason, 'index_stale')
        with self.assertRaises(IndexUnavailable):
            self.retriever(fts_mode='required').retrieve('cache')
        draft = self.repo.memory.remember('new', 'cache new', author='dev', source='run')
        self.assertLess(self.reader.index_status().indexed_generation, self.generation())
        self.assertEqual(self.reader.retrieve('cache').branch, 'lexical_fallback')
        self.reader.rebuild_indexes()
        self.assert_index()
        self.assertIn(draft.id, self.match_ids('new'))

    def test_raw_sql_state_text_and_id_drift_detected_by_full_parity(self):
        self.add('a')
        self.add('b')
        self.enable()
        with self.conn:
            self.conn.execute("UPDATE memory_meta SET state='superseded' WHERE memory_id='a'")
        self.assertFalse(self.reader.index_status().parity_ok)
        self.assertEqual(ids(self.reader.retrieve('cache')), ['b'])
        self.repo.memory.remember('ordinary', 'ordinary write', author='dev', source='run')
        self.assertFalse(self.reader.index_status().parity_ok)
        self.reader.rebuild_indexes()
        self.assert_index()
        self.assertNotIn('a', self.match_ids('cache'))
        with self.conn:
            self.conn.execute("UPDATE memories SET key='replacement' WHERE id='b'")
        self.assertFalse(self.reader.index_status().parity_ok)
        self.reader.rebuild_indexes()
        self.assert_index()
        self.assertIn('b', self.match_ids('replacement'))

    def test_profile_mismatch_not_silently_used(self):
        self.add('ok')
        self.enable()
        with self.conn:
            self.conn.execute("UPDATE memory_index_state SET profile='unknown'")
        self.assertEqual(self.reader.retrieve('cache').branch_reason, 'index_profile_mismatch')
        with self.assertRaises(IndexUnavailable):
            self.retriever(fts_mode='required').retrieve('cache')
        self.assertFalse(self.reader.index_status().parity_ok)
        self.reader.enable_fts()
        self.assert_index()


class WritePathAndConnectionTests(RetrievalFixture):
    def test_remember_verify_promote_generation_and_immediate_match(self):
        self.enable()
        reader = self.retriever(authorized_source_classes={'legacy/unbound'}, allow_legacy_unbound=True)
        generation = self.generation()
        draft = self.repo.memory.remember('needle', 'needle sentinel', author='dev', source='run')
        self.assertEqual(self.assert_index().generation, generation + 1)
        self.assertEqual(self.match_ids('sentinel'), [draft.id])
        self.assertEqual(ids(reader.retrieve('needle')), [])
        self.assertEqual(ids(reader.inspect_working('needle')), [draft.id])
        verified = self.repo.memory.verify(draft.id, verifier='tester', evidence='opaque', confidence=.8)
        self.assertEqual(self.assert_index().generation, generation + 2)
        self.assertEqual(self.match_ids('sentinel'), [draft.id])
        promoted = self.repo.memory.promote(verified.id, Layer.SEMANTIC)
        self.assertEqual(self.assert_index().generation, generation + 3)
        self.assertEqual(set(self.match_ids('sentinel')), {draft.id, promoted.id})
        self.assertEqual(ids(reader.retrieve('needle')), [promoted.id])
        self.repo.memory.promote(verified.id, Layer.SEMANTIC)
        self.repo.memory.remember('needle', 'needle sentinel', author='dev', source='run')
        self.assertEqual(self.assert_index().generation, generation + 3)

    def test_tombstone_restore_erase_and_sweep_remove_postings(self):
        self.add('active', content='unique activeword')
        self.add('due', content='unique dueword', expiry=WALL + 2)
        self.enable()
        generation = self.generation()
        plan = self.core.deletion_plan(['active'])
        self.core.delete(plan, request_id='tomb', mode='tombstone')
        self.assertEqual(self.match_ids('activeword'), [])
        self.assertEqual(self.assert_index().generation, generation + 1)
        self.assertEqual(ids(self.reader.retrieve('activeword')), [])
        self.assertEqual(self.core.restore(['active']), 1)
        self.assertEqual(self.match_ids('activeword'), ['active'])
        self.assertEqual(self.assert_index().generation, generation + 2)
        self.core.delete(self.core.deletion_plan(['active']), request_id='erase', mode='erase')
        self.assertEqual(self.match_ids('activeword'), [])
        self.assertEqual(self.assert_index().generation, generation + 3)
        self.clock.advance(2)
        self.assertEqual(ids(self.reader.retrieve('dueword')), [])
        self.assertEqual(self.match_ids('dueword'), ['due'])  # Expired active rows stay indexed until sweep.
        swept = self.core.sweep()
        self.assertEqual(swept.purged_ids, ('due',))
        self.assertEqual(self.match_ids('dueword'), [])
        self.assertEqual(self.assert_index().generation, generation + 4)
        self.assertEqual(self.conn.execute('SELECT count(*) FROM memory_fts_docs').fetchone()[0], 0)
        self.assertEqual(self.core.sweep().purged_ids, ())
        self.assertEqual(self.generation(), generation + 4)

    def test_quarantined_restore_stays_out_of_shadow_and_match(self):
        self.add('quarantined', content='secretword isolated', state='quarantined',
                 author='Straße', verifier='STRASSE')
        self.enable()
        self.assertEqual(self.assert_index().indexed_count, 0)
        self.core.delete(self.core.deletion_plan(['quarantined']), request_id='tomb-q', mode='tombstone')
        self.assert_index()
        self.core.restore(['quarantined'])
        self.assertEqual(self.conn.execute('SELECT state FROM memory_meta').fetchone()[0], 'quarantined')
        self.assertEqual(self.match_ids('secretword'), [])
        self.assertEqual(self.assert_index().indexed_count, 0)
        self.assertEqual(ids(self.reader.retrieve('secretword')), [])

    def test_tombstone_sweep_and_disable_reenable_never_resurrect(self):
        self.add('gone', content='forgottensentinel')
        self.enable()
        self.core.delete(self.core.deletion_plan(['gone']), request_id='tomb-gone', mode='tombstone')
        self.reader.disable_fts()
        self.reader.enable_fts()
        self.assertEqual(self.match_ids('forgottensentinel'), [])
        self.clock.advance(86400)
        self.assertEqual(self.core.sweep().purged_ids, ('gone',))
        self.reader.disable_fts()
        self.reader.rebuild_indexes()
        self.assertEqual(ids(self.reader.retrieve('forgottensentinel')), [])
        self.assertEqual(self.assert_index().indexed_count, 0)

    def test_cross_connection_enable_write_disable_reenable(self):
        other = self.open()  # Open before enable: store must not cache its absence.
        self.enable()
        draft = other.memory.remember('cross', 'cross sentinel', author='dev', source='run')
        self.assertIn(draft.id, self.match_ids('sentinel'))
        self.assert_index()
        other.memory.verify(draft.id, verifier='tester', evidence='opaque', confidence=1)
        child = other.memory.promote(draft.id, Layer.SEMANTIC)
        self.assert_index()
        reader = self.retriever(authorized_source_classes={'legacy/unbound'}, allow_legacy_unbound=True)
        self.assertEqual(ids(reader.retrieve('cross')), [child.id])
        foreign_core = MemoryDeletionCore(other, clock=self.clock)
        foreign_core.delete(foreign_core.deletion_plan([child.id]), request_id='foreign-tomb', mode='tombstone')
        self.assertNotIn(child.id, self.match_ids('sentinel'))
        self.assert_index()
        foreign_core.restore([child.id])
        self.assertIn(child.id, self.match_ids('sentinel'))
        self.assert_index()
        self.retriever(other).disable_fts()
        extra = self.repo.memory.remember('afterdisable', 'freshword', author='dev', source='run')
        self.assertFalse(self.reader.index_status().enabled)
        self.retriever(other).enable_fts()
        self.assertIn(extra.id, self.match_ids('freshword'))
        self.assert_index()

    def test_memory_database_uses_owned_connection_and_same_lock(self):
        repo = self.open(':memory:')
        repo.migrate(3)
        self.add('in-memory', repo=repo)
        reader = self.retriever(repo, fts_mode='disabled')
        core = MemoryDeletionCore(repo, clock=self.clock)
        for component in (reader, core, repo.memory):
            self.assertIs(component._conn, repo._conn)
            self.assertIs(component._lock, repo._lock)
        self.assertEqual(ids(reader.retrieve('cache')), ['in-memory'])
        if FTS_AVAILABLE:
            self.assertTrue(reader.enable_fts().parity_ok)
        core.delete(core.deletion_plan(['in-memory']), request_id='memory-erase', mode='erase')
        self.assertEqual(ids(reader.retrieve('cache')), [])
        if FTS_AVAILABLE:
            self.assertTrue(reader.index_status().parity_ok)
            self.assertEqual(repo._conn.execute(
                "SELECT count(*) FROM memory_fts WHERE memory_fts MATCH 'cache'"
            ).fetchone()[0], 0)
        self.assertEqual(ids(self.reader.retrieve('cache')), [])

    def test_reader_waits_for_legacy_write_on_same_lock(self):
        self.enable()
        reader = self.retriever(authorized_source_classes={'legacy/unbound'})
        entered, release, attempted = threading.Event(), threading.Event(), threading.Event()
        from forgemind.memory import _sync_index_rows
        def paused_sync(conn, rows):
            entered.set()
            if not release.wait(5):
                raise AssertionError('writer not released')
            return _sync_index_rows(conn, rows)
        def inspect():
            attempted.set()
            return reader.inspect_working('atomic')
        with ThreadPoolExecutor(max_workers=2) as pool:
            try:
                with patch('forgemind.memory._sync_index_rows', side_effect=paused_sync):
                    writer = pool.submit(self.repo.memory.remember, 'atomic', 'atomic sentinel', author='dev', source='run')
                    self.assertTrue(entered.wait(5))
                    reading = pool.submit(inspect)
                    self.assertTrue(attempted.wait(5))
                    self.assertFalse(reading.done())
                    release.set()
                    draft = writer.result(timeout=5)
                    self.assertEqual(ids(reading.result(timeout=5)), [draft.id])
            finally:
                release.set()
        self.assert_index()

    def test_shadow_failure_rolls_back_canonical_and_generation(self):
        self.enable()
        before = snapshot(self.conn)
        self.conn.set_authorizer(lambda code, name, *rest: sqlite3.SQLITE_DENY
                                 if code == sqlite3.SQLITE_INSERT and name == 'memory_fts_docs' else sqlite3.SQLITE_OK)
        try:
            with self.assertRaises(sqlite3.DatabaseError):
                self.repo.memory.remember('rollback', 'rollback sentinel', author='dev', source='run')
        finally:
            self.conn.set_authorizer(None)
        self.assertEqual(snapshot(self.conn), before)
        self.assertEqual(self.match_ids('rollback'), [])
        self.assert_index()

    def test_legacy_search_scores_unchanged_with_index(self):
        for name, confidence in [('a', .5), ('b', 1), ('Straße', .2)]:
            draft = self.repo.memory.remember(name, 'Straße, Straße!', author='dev', source='run')
            self.repo.memory.verify(draft.id, verifier='tester', evidence='check', confidence=confidence)
            self.repo.memory.promote(draft.id, Layer.SEMANTIC)
        before = self.repo.memory.search('STRASSE strasse', limit=2)
        self.assertEqual([(m.memory.key, m.score) for m in before], [('strasse', 3.1), ('b', 1.5)])
        if FTS_AVAILABLE:
            self.reader.enable_fts()
            self.assertEqual(self.repo.memory.search('STRASSE strasse', limit=2), before)
            self.reader.rebuild_indexes()
            self.reader.disable_fts()
            self.assertEqual(self.repo.memory.search('STRASSE strasse', limit=2), before)


class WorkingAndOperationalTests(RetrievalFixture):
    def test_inspection_is_separate_unverified_authorized_working_only(self):
        self.add('working', layer=Layer.WORKING, verified=None, assessment=False)
        self.add('long-term')
        self.add('denied', layer=Layer.WORKING, source='restricted/local')
        self.add('expired', layer=Layer.WORKING, expiry=WALL)
        self.add('hidden', layer=Layer.WORKING, state='tombstoned')
        result = self.reader.inspect_working('cache')
        self.assertIsInstance(result, WorkingInspection)
        self.assertNotIsInstance(result, RetrievalResult)
        self.assertEqual(ids(result), ['working'])
        self.assertIsInstance(result.candidates[0], WorkingCandidate)
        self.assertNotIsInstance(result.candidates[0], RetrievalCandidate)
        self.assertEqual(ids(self.reader.retrieve('cache')), ['long-term'])
        self.assertEqual(ids(self.retriever(authorized_source_classes=set()).inspect_working('cache')), [])
        self.assertEqual(ids(self.retriever(fts_mode='required', fts_probe=lambda conn: False).inspect_working('cache')), ['working'])
        for dto, field in ((result, 'generation'), (result.candidates[0], 'content')):
            with self.assertRaises(FrozenInstanceError):
                setattr(dto, field, None)

    def test_inspection_query_limit_sort_and_legacy_source(self):
        for mid, confidence, created in [('c', .5, WALL), ('b', 1, WALL - 1), ('a', 1, WALL)]:
            self.add(mid, content='cache ' + mid, layer=Layer.WORKING, confidence=confidence, created=created)
        self.assertEqual(ids(self.reader.inspect_working('cache', limit=2)), ['a', 'b'])
        for bad in (0, 51, True, -1):
            with self.assertRaises(MemoryInputError):
                self.reader.inspect_working('cache', limit=bad)
        self.assertEqual(ids(self.reader.inspect_working('!!!')), [])
        draft = self.repo.memory.remember('legacy', 'cache legacy', author='dev', source='run')
        self.assertNotIn(draft.id, ids(self.reader.inspect_working('cache')))
        reader = self.retriever(authorized_source_classes={'legacy/unbound'})
        self.assertEqual(ids(reader.inspect_working('cache')), [draft.id])
        # inspect_working deliberately needs no allow_legacy_unbound for unverified drafts.
        self.assertFalse(reader._legacy)

    def test_readonly_inspection_does_not_write(self):
        self.add('working', layer=Layer.WORKING, verified=None, assessment=False)
        if FTS_AVAILABLE:
            self.reader.enable_fts()
        readonly = self.open(read_only=True)
        before = readonly._conn.total_changes
        self.assertEqual(ids(self.retriever(readonly).inspect_working('cache')), ['working'])
        self.assertEqual(readonly._conn.total_changes, before)

    def test_constructor_policies_are_validated(self):
        for kwargs in ({'authorized_source_classes': 'public/check'}, {'authorized_source_classes': None},
                       {'authorized_source_classes': {'bad source'}}, {'allow_legacy_unbound': 1},
                       {'fts_mode': 'auto'}, {'fts_mode': True}, {'fts_probe': 1}):
            with self.assertRaises(MemoryInputError):
                self.retriever(**kwargs)

    def test_foreign_keys_disabled_rejects_maintenance(self):
        self.conn.execute('PRAGMA foreign_keys=OFF')
        before = snapshot(self.conn)
        for method in (self.reader.enable_fts, self.reader.rebuild_indexes, self.reader.disable_fts):
            with self.assertRaises(MemoryStateConflict):
                method()
        self.assertEqual(snapshot(self.conn), before)
        self.conn.execute('PRAGMA foreign_keys=ON')

    def test_busy_maps_typed_error_restores_timeout(self):
        other = self.open()
        other._conn.execute('BEGIN IMMEDIATE')
        self.conn.execute('PRAGMA busy_timeout=17')
        try:
            with self.assertRaises(MemoryBusy):
                self.reader.disable_fts()
        finally:
            other._conn.rollback()
        self.assertEqual(self.conn.execute('PRAGMA busy_timeout').fetchone()[0], 17)
        self.assertFalse(self.conn.in_transaction)

    def test_query_deadline_uses_injected_clock_and_recovers(self):
        for n in range(100):
            self.add('m%d' % n, commit=False)
        self.conn.commit()
        class ExpiringClock:
            def __init__(self):
                self.tick = 0
            def wall(self):
                return WALL
            def monotonic(self):
                self.tick += 1
                return self.tick
        reader = self.retriever(fts_mode='disabled', clock=ExpiringClock())
        with self.assertRaises(MemoryDeadlineExceeded):
            reader.retrieve('cache')
        self.assertFalse(self.conn.in_transaction)
        self.assertEqual(len(self.retriever(fts_mode='disabled').retrieve('cache').candidates), 10)

    def test_perf001_004_2000_rows_correctness_rebuild_storage(self):
        padding = ' word' * 190
        for n in range(2000):
            self.add('scale%04d' % n, key='topic', content='cache %04d%s' % (n, padding),
                     source='public/check' if n == 1729 else 'public/blocked',
                     expiry=WALL if n % 2 == 0 else None, commit=False)
        self.conn.commit()
        fallback = self.retriever(fts_mode='disabled').retrieve('cache', limit=1)
        self.assertEqual(ids(fallback), ['scale1729'])
        self.assertFalse(fallback.truncated)
        if not FTS_AVAILABLE:
            return  # Mandatory correctness still executes without the optional profile.
        self.reader.enable_fts()
        result = self.reader.retrieve('cache', limit=1)
        self.assertEqual(ids(result), ids(fallback))
        self.assertFalse(result.truncated)
        self.assertEqual(self.assert_index().indexed_count, 2000)
        self.reader.rebuild_indexes()
        self.assertEqual(self.reader.retrieve('cache', limit=1), result)
        sizes = dict(self.conn.execute(
            "SELECT name,sum(pgsize) FROM dbstat WHERE name LIKE 'memory_fts%' "
            "OR name='memory_index_state' GROUP BY name"
        ))
        derivative_bytes = sum(sizes.values())
        self.assertGreater(derivative_bytes, 0)
        self.assertLess(derivative_bytes, 32 * 1024 * 1024)
        self.assertGreater(sizes.get('memory_fts_docs', 0), 0)
        self.assertEqual(self.conn.execute('PRAGMA integrity_check').fetchone()[0], 'ok')


if __name__ == '__main__':
    unittest.main()
