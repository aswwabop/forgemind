"""Host-bound Phase 8.3 lexical retrieval and explicit optional FTS lifecycle.

Fusion and opt-in packing are separate APIs; no controller or network integration.
"""

from __future__ import annotations

import re
import sqlite3
import unicodedata
from contextlib import contextmanager
from dataclasses import dataclass
from heapq import nsmallest
from typing import TYPE_CHECKING, Callable, Iterator

from .memory import (
    FTS_SCHEMA, LEXICAL_PROFILE, LEXICAL_TOKENIZER, Layer, _exact_digest,
    _index_enabled, _lexical_normalize,
)
from .memory_service import (
    Clock, EmbeddingProfileError, IndexUnavailable, MemoryAuthorizationError,
    MemoryBusy, MemoryDeadlineExceeded, MemoryInputError, MemoryStateConflict,
    RankingConfig, RetrievalFilters, SourceRef, SystemClock, UnsupportedMemorySchema,
    _number, _text, assert_no_known_secret,
)
from .vector import EmbeddingProfile, VectorIndexStatus, VectorStore

if TYPE_CHECKING:
    from .storage.sqlite import SqliteTaskRepository


CONFIG_VERSION = "phase8-lexical-ranking-v1"
KEY_WEIGHT = 4.0
CONTENT_WEIGHT = 1.0
CANDIDATE_LIMIT = 100
EXCERPT_BYTES = 512
QUERY_DEADLINE_SECONDS = 0.2
_WORDS = re.compile(r"\w+")


@dataclass(frozen=True)
class RetrievalAlias:
    id: str
    layer: Layer
    key: str
    source_class: str


@dataclass(frozen=True)
class RetrievalCandidate:
    """Safe canonical fields; deliberately excludes raw source/evidence."""

    id: str
    layer: Layer
    key: str
    author: str
    author_principal: str
    source_class: str
    verifier_principal: str
    evidence_kind: str
    evidence_digest_prefix: str
    created_at: float
    verified_at: float | None
    expires_at: float | None
    confidence: float
    content_digest: str
    excerpt: str
    excerpt_start: int
    excerpt_end: int
    citation: str
    rank: int
    raw_score: float
    branch: str
    aliases: tuple[RetrievalAlias, ...]
    explanation: str


@dataclass(frozen=True)
class RetrievalResult:
    candidates: tuple[RetrievalCandidate, ...]
    generation: int
    branch: str
    query_terms: tuple[str, ...]
    config_version: str
    profile_version: str
    truncated: bool
    candidate_limit_reached: bool
    branch_reason: str


@dataclass(frozen=True)
class WorkingCandidate:
    """Unverified inspection data, intentionally not RetrievalCandidate."""

    id: str
    layer: Layer
    key: str
    content: str
    author: str
    source_class: str
    created_at: float
    expires_at: float | None
    confidence: float
    raw_score: int


@dataclass(frozen=True)
class WorkingInspection:
    candidates: tuple[WorkingCandidate, ...]
    generation: int
    query_terms: tuple[str, ...]


@dataclass(frozen=True)
class IndexStatus:
    enabled: bool
    profile: str | None
    tokenizer: str | None
    indexed_generation: int | None
    generation: int
    indexed_count: int
    active_count: int
    parity_ok: bool
    fts_available: bool


def _fts5_available(connection: sqlite3.Connection) -> bool:
    """Probe this process's SQLite without ever writing the owned database.

    Kept separate (and injectable) for hosts/tests on builds without FTS5.
    A compile-option flag alone is insufficient for extension-enabled builds.
    """
    probe = sqlite3.connect(":memory:")
    try:
        probe.execute(
            "CREATE VIRTUAL TABLE probe USING fts5("
            "text,tokenize='unicode61 remove_diacritics 0')"
        )
        return True
    except sqlite3.DatabaseError:
        return False
    finally:
        probe.close()


def _terms(text: str) -> tuple[str, ...]:
    return tuple(dict.fromkeys(_WORDS.findall(_lexical_normalize(text))))


def _query(query: object, limit: object) -> tuple[str, ...]:
    # Validation precedes locks/SQL, even for punctuation-only input.
    _text(query, "retrieval query", 4096)
    assert_no_known_secret(query, field="retrieval_query")
    if type(limit) is not int or not 1 <= limit <= 50:
        raise MemoryInputError("invalid retrieval limit")
    terms = _terms(query)
    if len(terms) > 32:
        raise MemoryInputError("too many retrieval terms")
    return terms


def _match_expression(terms: tuple[str, ...]) -> str:
    return " OR ".join('"' + term.replace('"', '""') + '"' for term in terms)


def _tokenizer_compatible(text: str) -> bool:
    """Conservative unicode61/Python boundary compatibility guard.

    SQLite pins Unicode 6.1 while Python's Unicode tables evolve. Common Latin,
    Greek, Cyrillic and CJK words are safe; other letter ranges use the exact
    Python fallback. Marks/private characters can join words only in unicode61.
    Underscores inside words are handled by the SQL whole-word recheck, but a
    word made entirely of underscores has no FTS token at all.
    """
    normalized = _lexical_normalize(text)
    if any(not term.strip("_") for term in _terms(normalized)):
        return False
    for char in normalized:
        code = ord(char)
        if code < 128:
            continue
        category = unicodedata.category(char)
        if category.startswith("M") or category in ("Co", "Cn"):
            return False
        if category[0] in "LN" and not (
            0x00A0 <= code <= 0x024F or 0x0370 <= code <= 0x052F
            or 0x3400 <= code <= 0x4DBF or 0x4E00 <= code <= 0x9FFF
        ):
            return False
    return True


def _principal(text: str | None) -> str | None:
    if not isinstance(text, str):
        return None
    return _lexical_normalize(" ".join(text.split()))


def _digest(text: object) -> str | None:
    return _exact_digest(text) if isinstance(text, str) else None


def _hits(row: sqlite3.Row, terms: tuple[str, ...]) -> int:
    return _text_hits(row["key"], row["content"], terms)


def _text_hits(key: str, content: str, terms: tuple[str, ...]) -> int:
    query = set(terms)
    return 2 * len(query.intersection(_terms(key))) + len(
        query.intersection(_terms(content))
    )


def _excerpt(content: str, terms: tuple[str, ...]) -> tuple[str, int, int]:
    # Keep combining marks with their canonical word while finding an original
    # character position. Return original bytes, never normalized shadow text.
    start_char = 0
    position = 0
    wanted = set(terms)
    while (match := _WORDS.search(content, position)) is not None:
        end = match.end()
        while end < len(content) and (
            unicodedata.category(content[end]).startswith("M")
            or _WORDS.fullmatch(content[end]) is not None
        ):
            end += 1
        if wanted.intersection(_terms(content[match.start():end])):
            start_char = match.start()
            break
        position = end
    encoded = content.encode("utf-8")
    start = len(content[:start_char].encode("utf-8"))
    excerpt = encoded[start:start + EXCERPT_BYTES].decode("utf-8", errors="ignore")
    return excerpt, start, start + len(excerpt.encode("utf-8"))


class MemoryRetriever:
    """One repository's owned connection/lock is the retrieval trust boundary.

    Host authorization is an exact source-class set; an empty set permits no
    retrieval or working inspection. Index diagnostics/maintenance are host-only
    database-wide operations, independent of that result scope.
    """

    def __init__(
        self, repository: SqliteTaskRepository, *,
        authorized_source_classes: set[str] | frozenset[str] | tuple[str, ...] | list[str],
        allow_legacy_unbound: bool = False, fts_mode: str = "optional",
        clock: Clock | None = None,
        fts_probe: Callable[[sqlite3.Connection], bool] | None = None,
        ranking_config: RankingConfig | None = None,
        embedding_provider: object | None = None,
    ) -> None:
        if not isinstance(authorized_source_classes, (set, frozenset, tuple, list)):
            raise MemoryInputError("expected authorized source classes")
        for source in authorized_source_classes:
            SourceRef(source)
        if type(allow_legacy_unbound) is not bool:
            raise MemoryInputError("invalid legacy binding policy")
        if not isinstance(fts_mode, str) or fts_mode not in ("optional", "required", "disabled"):
            raise MemoryInputError("invalid FTS mode")
        if fts_probe is not None and not callable(fts_probe):
            raise MemoryInputError("invalid FTS probe")
        if ranking_config is not None and not isinstance(ranking_config, RankingConfig):
            raise MemoryInputError("expected ranking configuration")
        if embedding_provider is not None and (
                not isinstance(getattr(embedding_provider, "profile", None), EmbeddingProfile)
                or not callable(getattr(embedding_provider, "encode", None))):
            raise EmbeddingProfileError("invalid embedding provider")
        self._embedding_provider = embedding_provider
        self._ranking = RankingConfig() if ranking_config is None else ranking_config
        self._fusion_owner = object()
        self._repo = repository
        self._conn = repository._conn
        self._lock = repository._lock
        self._sources = frozenset(authorized_source_classes)
        self._legacy = allow_legacy_unbound
        self._mode = fts_mode
        self._clock = SystemClock() if clock is None else clock
        self._probe = fts_probe
        self._vector_store = VectorStore(self)
        with self._lock:
            self._conn.create_function("fm_p8_digest", 1, _digest, deterministic=True)
            self._conn.create_function("fm_p8_principal", 1, _principal, deterministic=True)
            self._conn.create_function("fm_p8_tokenizer_compatible", 1, _tokenizer_compatible, deterministic=True)
            self._conn.create_function(
                "fm_p8_hits", 3, lambda key, content, query: _text_hits(key, content, _terms(query)),
                deterministic=True,
            )

    def _available(self) -> bool:
        return bool((self._probe or _fts5_available)(self._conn))

    @contextmanager
    def _transaction(
        self, *, write: bool, deadline: bool = False, require_fts: bool = False,
    ) -> Iterator[None]:
        with self._lock:
            if self._conn.execute("PRAGMA user_version").fetchone()[0] != 3:
                raise UnsupportedMemorySchema("lexical retrieval requires schema version 3")
            if write and self._repo._read_only:
                raise MemoryAuthorizationError("index maintenance requires a writable repository")
            if self._conn.in_transaction:
                raise MemoryStateConflict("lexical retrieval requires no active transaction")
            if write and not self._conn.execute("PRAGMA foreign_keys").fetchone()[0]:
                raise MemoryStateConflict("memory ownership enforcement is disabled")
            if require_fts and self._mode == "required" and not self._available():
                raise IndexUnavailable("required lexical index unavailable")
            timeout = self._conn.execute("PRAGMA busy_timeout").fetchone()[0]
            self._conn.execute("PRAGMA busy_timeout=250")
            end = self._clock.monotonic() + QUERY_DEADLINE_SECONDS if deadline else None
            if deadline:
                self._conn.set_progress_handler(lambda: int(self._clock.monotonic() >= end), 1000)
            try:
                with self._conn:
                    self._conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                    if self._conn.execute("PRAGMA user_version").fetchone()[0] != 3:
                        raise UnsupportedMemorySchema("lexical retrieval requires schema version 3")
                    yield
            except sqlite3.OperationalError as exc:
                code = getattr(exc, "sqlite_errorcode", None)
                if code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED) or str(exc) in (
                    "database is locked", "database table is locked",
                ):
                    raise MemoryBusy("memory database is busy") from None
                if deadline and (code == sqlite3.SQLITE_INTERRUPT or str(exc) == "interrupted"):
                    raise MemoryDeadlineExceeded("lexical query deadline exceeded") from None
                raise
            finally:
                if deadline:
                    self._conn.set_progress_handler(None, 0)
                self._conn.execute(f"PRAGMA busy_timeout={timeout}")

    def _verify_layout(self) -> None:
        try:
            self._repo._verify_schema(3)
        except (ValueError, sqlite3.DatabaseError):
            raise UnsupportedMemorySchema("invalid lexical index layout") from None

    def _generation(self) -> int:
        row = self._conn.execute("SELECT generation FROM memory_collection WHERE id=1").fetchone()
        if row is None:
            raise MemoryStateConflict("missing memory collection state")
        return row[0]

    def _eligibility(self, filters: RetrievalFilters, now: float) -> tuple[str, tuple]:
        sources = self._sources
        if filters.source_allowlist is not None:
            sources = sources.intersection(filters.source_allowlist)
        predicates = [
            "meta.state='active'", "(m.expires_at IS NULL OR m.expires_at>?)",
            "m.layer IN (" + ",".join("?" for _ in filters.layers) + ")",
            "m.confidence>=?",
            "meta.source_class IN (" + (",".join("?" for _ in sources) or "NULL") + ")",
            "a.content_digest=meta.content_digest",
            "meta.content_digest=fm_p8_digest(m.content)",
            "fm_p8_principal(a.principal_id)<>fm_p8_principal(a.author_principal_id)",
            "a.principal_binding IN ('host_bound','legacy_unbound')" if self._legacy
            else "a.principal_binding='host_bound'",
        ]
        params = [now, *(layer.value for layer in filters.layers), filters.min_confidence, *sorted(sources)]
        for window, column in (("created", "m.created_at"), ("verified", "m.verified_at")):
            for suffix, operator in (("from", ">="), ("before", "<")):
                value = getattr(filters, f"{window}_{suffix}")
                if value is not None:
                    predicates.append(column + operator + "?")
                    params.append(value)
        return " AND ".join(predicates), tuple(params)

    def _branch(self, generation: int) -> tuple[str, str]:
        if self._mode == "disabled":
            reason = "fts_disabled"
        elif not self._available():
            reason = "fts_unavailable"
        elif not _index_enabled(self._conn):
            reason = "fts_not_enabled"
        else:
            state = self._conn.execute(
                "SELECT profile,indexed_generation FROM memory_index_state WHERE id=1"
            ).fetchone()
            if state is None or state[0] != LEXICAL_PROFILE:
                reason = "index_profile_mismatch"
            elif state[1] != generation:
                reason = "index_stale"
            else:
                return "fts5", "ready"
        if self._mode == "required":
            raise IndexUnavailable("required lexical index unavailable")
        return "lexical_fallback", reason

    def _scan(self, sql: str, params: tuple, terms: tuple[str, ...], cap: int) -> list[tuple[float, sqlite3.Row]]:
        deadline = self._clock.monotonic() + QUERY_DEADLINE_SECONDS

        def matches():
            for row in self._conn.execute(sql, params):
                if self._clock.monotonic() >= deadline:
                    raise MemoryDeadlineExceeded("lexical query deadline exceeded")
                hits = _hits(row, terms)
                if hits:
                    yield hits, row

        return nsmallest(cap, matches(), key=lambda hit: (
            -hit[0], -hit[1]["confidence"], -hit[1]["created_at"], hit[1]["id"],
        ))

    def retrieve(
        self, query: str, *, filters: RetrievalFilters | None = None, limit: int = 10,
    ) -> RetrievalResult:
        terms = _query(query, limit)
        if filters is None:
            filters = RetrievalFilters()
        if not isinstance(filters, RetrievalFilters):
            raise MemoryInputError("expected retrieval filters")
        with self._transaction(write=False, deadline=True):
            now = _number(self._clock.wall(), "retrieval time")
            generation = self._generation()
            best, branch, reason = self._lexical_candidates(terms, filters, now, generation)
            candidates = self._group(best, terms, branch, generation)[:limit]
            reached = len(best) == CANDIDATE_LIMIT
            return RetrievalResult(
                tuple(candidates), generation, branch, terms, CONFIG_VERSION,
                LEXICAL_PROFILE, reached, reached, reason,
            )

    def _lexical_candidates(self, terms, filters, now, generation):
        """Shared ungrouped, eligibility-before-cap 8.3 branch pipeline."""
        branch, reason = self._branch(generation)
        predicate, params = self._eligibility(filters, now)
        select = (
            "SELECT m.*,meta.content_digest,meta.revision,meta.source_class,a.principal_id,"
            "a.author_principal_id,a.evidence_kind,a.evidence_digest,a.assessed_at,meta.conflict_pending "
            "FROM memories m JOIN memory_meta meta ON meta.memory_id=m.id "
            "JOIN memory_assessments a ON a.memory_id=m.id "
        )
        best = []
        if terms:
            if branch == "fts5" and self._conn.execute(
                "SELECT 1 FROM memories m JOIN memory_meta meta ON meta.memory_id=m.id "
                "JOIN memory_assessments a ON a.memory_id=m.id WHERE " + predicate
                + " AND (NOT fm_p8_tokenizer_compatible(m.key) "
                "OR NOT fm_p8_tokenizer_compatible(m.content)) LIMIT 1", params,
            ).fetchone() is not None:
                if self._mode == "required":
                    raise IndexUnavailable("required lexical tokenizer unavailable")
                branch, reason = "lexical_fallback", "tokenizer_incompatible"
            if branch == "fts5":
                rows = self._conn.execute(
                    select.replace("SELECT m.*", "SELECT bm25(memory_fts,4.0,1.0) AS lexical_score,m.*")
                    + "JOIN memory_fts_docs docs ON docs.memory_id=m.id "
                    "JOIN memory_fts ON memory_fts.rowid=docs.rowid "
                    "WHERE memory_fts MATCH ? AND " + predicate
                    # unicode61 may split a Python word (e.g. cache_hidden).
                    # Reject those partial matches before the branch cap.
                    + " AND fm_p8_hits(m.key,m.content,?)>0"
                    + " ORDER BY lexical_score ASC,m.confidence DESC,m.created_at DESC,m.id ASC LIMIT ?",
                    (_match_expression(terms), *params, " ".join(terms), CANDIDATE_LIMIT),
                ).fetchall()
                best = [(row["lexical_score"], row) for row in rows]
            else:
                best = self._scan(select + "WHERE " + predicate, params, terms, CANDIDATE_LIMIT)
        return best, branch, reason

    def retrieve_fused(
        self, query: str, *, filters: RetrievalFilters | None = None, limit: int = 10,
        vector_ranks: tuple[str, ...] | list[str] | None = None,
        vector_enabled: bool = True, include_superseded: bool = False,
        strict_vector: bool = False,
    ):
        """8.4/8.5 fusion: explicit synthetic ranks, else the local vector branch.

        Synthetic ``vector_ranks`` never call the encoder. Without them, an
        injected embedding provider supplies the real exact-cosine branch;
        failure falls back to lexical-only with ``vector_unavailable`` unless
        ``strict_vector`` raises instead.
        """
        from .fusion import retrieve_fused
        return retrieve_fused(
            self, query, filters=filters, limit=limit, vector_ranks=vector_ranks,
            vector_enabled=vector_enabled, include_superseded=include_superseded,
            strict_vector=strict_vector,
        )

    def vector_status(self) -> VectorIndexStatus:
        """Host maintenance status for the optional local vector index."""
        return self._vector_store.status(self._embedding_provider)

    def rebuild_vector_index(self) -> VectorIndexStatus:
        """Explicitly enable/rebuild the local vector index (host maintenance)."""
        if self._embedding_provider is None:
            raise IndexUnavailable("no embedding provider configured")
        return self._vector_store.rebuild(self._embedding_provider)

    def enqueue_vector_jobs(self) -> VectorIndexStatus:
        if self._embedding_provider is None:
            raise IndexUnavailable("no embedding provider configured")
        return self._vector_store.enqueue(self._embedding_provider)

    def process_vector_jobs(self, limit: int = 32) -> VectorIndexStatus:
        if self._embedding_provider is None:
            raise IndexUnavailable("no embedding provider configured")
        return self._vector_store.process(self._embedding_provider, limit)

    def add_relation(self, left_id, right_id, kind, *, reviewer_principal, evidence_ref):
        """Host-only management write, at the same trust boundary as index_status."""
        from .fusion import add_relation
        return add_relation(self, left_id, right_id, kind,
                            reviewer_principal=reviewer_principal, evidence_ref=evidence_ref)

    def _group(self, best, terms, branch, generation) -> list[RetrievalCandidate]:
        if not best:
            return []
        ids = tuple(row["id"] for _, row in best)
        placeholders = ",".join("?" for _ in ids)
        digests = {item["id"]: item["content_digest"] for _, item in best}
        separate = set()
        for row in self._conn.execute(
            "SELECT left_id,right_id FROM memory_relations WHERE kind IN ('contradicts','supersedes') "
            f"AND left_id IN ({placeholders}) AND right_id IN ({placeholders})", (*ids, *ids),
        ):
            # Only same-text relations matter; an unrelated conflicting peer
            # must not change grouping or disclose a peer outside this branch.
            if digests[row[0]] == digests[row[1]]:
                separate.update(row)
        groups = {}
        for rank, (score, row) in enumerate(best, 1):
            key = (row["content_digest"], row["id"] if row["id"] in separate else None)
            groups.setdefault(key, []).append((rank, score, row))
        result = []
        for group in groups.values():
            rank, score, row = group[0]
            aliases = tuple(RetrievalAlias(
                alias["id"], Layer(alias["layer"]), alias["key"], alias["source_class"],
            ) for _, _, alias in group[1:])
            excerpt, start, end = _excerpt(row["content"], terms)
            matched = tuple(term for term in terms if term in set(_terms(row["key"])) | set(_terms(row["content"])))
            weights = "key=4.0 content=1.0 BM25 ASC" if branch == "fts5" else "key=2 content=1 hits DESC"
            evidence_kind = row["evidence_kind"]
            if re.fullmatch(r"[A-Za-z0-9_.:-]{1,64}", evidence_kind) is None:
                evidence_kind = "opaque"
            evidence_digest = row["evidence_digest"]
            evidence_prefix = evidence_digest[:12] if re.fullmatch(r"[0-9a-f]{64}", evidence_digest) else ""
            result.append(RetrievalCandidate(
                row["id"], Layer(row["layer"]), row["key"], row["author"],
                row["author_principal_id"], row["source_class"], row["principal_id"],
                evidence_kind, evidence_prefix, row["created_at"], row["verified_at"],
                row["expires_at"], row["confidence"], row["content_digest"],
                excerpt, start, end,
                f"[mem:{row['id']}:{row['content_digest'][:12]}:{start}-{end}]",
                rank, score, branch, aliases,
                f"{branch}; matched={matched!r}; {weights}; rank={rank}; "
                f"config={CONFIG_VERSION}; profile={LEXICAL_PROFILE}; generation={generation}",
            ))
        return result

    def inspect_working(self, query: str, *, limit: int = 10) -> WorkingInspection:
        terms = _query(query, limit)
        with self._transaction(write=False, deadline=True):
            now = _number(self._clock.wall(), "inspection time")
            params = (now, *sorted(self._sources))
            sql = (
                "SELECT m.*,meta.source_class FROM memories m JOIN memory_meta meta ON meta.memory_id=m.id "
                "WHERE meta.state='active' AND m.layer='working' AND m.expires_at>? "
                "AND meta.source_class IN (" + (",".join("?" for _ in self._sources) or "NULL") + ")"
            )
            best = self._scan(sql, params, terms, limit) if terms else []
            return WorkingInspection(tuple(WorkingCandidate(
                row["id"], Layer.WORKING, row["key"], row["content"], row["author"],
                row["source_class"], row["created_at"], row["expires_at"], row["confidence"], score,
            ) for score, row in best), self._generation(), terms)

    def _integrity(self, *, writing: bool) -> bool:
        try:
            if writing:
                self._conn.execute("INSERT INTO memory_fts(memory_fts,rank) VALUES ('integrity-check',1)")
            else:
                # FTS5's integrity-check is an INSERT command, rejected by a
                # read-only connection. Check a consistent in-memory backup;
                # never relax query_only or write the caller's database.
                clone = sqlite3.connect(":memory:")
                try:
                    self._conn.backup(clone)
                    clone.execute("INSERT INTO memory_fts(memory_fts,rank) VALUES ('integrity-check',1)")
                finally:
                    clone.close()
            return True
        except sqlite3.DatabaseError:
            return False

    def _status(self, *, writing: bool = False) -> IndexStatus:
        available = self._available()
        enabled = _index_enabled(self._conn)
        generation = self._generation()
        active = self._conn.execute("SELECT count(*) FROM memory_meta WHERE state='active'").fetchone()[0]
        if not enabled:
            return IndexStatus(False, None, None, None, generation, 0, active, False, available)
        state = self._conn.execute("SELECT profile,indexed_generation FROM memory_index_state WHERE id=1").fetchone()
        count = self._conn.execute("SELECT count(*) FROM memory_fts_docs").fetchone()[0]
        mismatch = self._conn.execute(
            "SELECT m.id,m.key,m.content,d.key_text,d.content_text FROM memories m "
            "JOIN memory_meta meta ON meta.memory_id=m.id "
            "LEFT JOIN memory_fts_docs d ON d.memory_id=m.id WHERE meta.state='active'"
        )
        text_ok = all(row[3] == _lexical_normalize(row[1]) and row[4] == _lexical_normalize(row[2])
                      for row in mismatch)
        parity = (state is not None and state[0] == LEXICAL_PROFILE and state[1] == generation
                  and count == active and text_ok and available and self._integrity(writing=writing))
        return IndexStatus(True, state[0] if state else None, LEXICAL_TOKENIZER,
                           state[1] if state else None, generation, count, active, bool(parity), available)

    def index_status(self) -> IndexStatus:
        with self._transaction(write=False):
            self._verify_layout()
            return self._status()

    def enable_fts(self) -> IndexStatus:
        # Rebuild is also the explicit enable operation. Repeated enable repairs
        # parity and never advances the canonical collection generation.
        return self.rebuild_indexes()

    def rebuild_indexes(self) -> IndexStatus:
        with self._transaction(write=True, require_fts=True):
            self._verify_layout()
            if not self._available():
                if self._mode == "required":
                    raise IndexUnavailable("required lexical index unavailable")
                return self._status(writing=True)
            if not _index_enabled(self._conn):
                for statement in FTS_SCHEMA:
                    self._conn.execute(statement)
            else:
                # Repair postings from the current shadow first. DELETE's
                # triggers otherwise assume all old postings still exist.
                self._conn.execute("INSERT INTO memory_fts(memory_fts) VALUES ('rebuild')")
            self._conn.execute("DELETE FROM memory_fts_docs")
            for row in self._conn.execute(
                "SELECT m.id,m.key,m.content FROM memories m JOIN memory_meta meta "
                "ON meta.memory_id=m.id WHERE meta.state='active' ORDER BY m.id"
            ):
                self._conn.execute(
                    "INSERT INTO memory_fts_docs(memory_id,key_text,content_text) VALUES (?,?,?)",
                    (row[0], _lexical_normalize(row[1]), _lexical_normalize(row[2])),
                )
            self._conn.execute("INSERT INTO memory_fts(memory_fts) VALUES ('rebuild')")
            self._conn.execute(
                "INSERT INTO memory_index_state VALUES (1,?,?) ON CONFLICT(id) DO UPDATE "
                "SET profile=excluded.profile,indexed_generation=excluded.indexed_generation",
                (LEXICAL_PROFILE, self._generation()),
            )
            status = self._status(writing=True)
            if not status.parity_ok:
                raise IndexUnavailable("lexical index rebuild failed integrity check")
            return status

    def disable_fts(self) -> IndexStatus:
        with self._transaction(write=True):
            self._verify_layout()
            if _index_enabled(self._conn):
                for name in ("memory_fts_ai", "memory_fts_ad", "memory_fts_au"):
                    self._conn.execute(f"DROP TRIGGER {name}")
                for name in ("memory_fts", "memory_fts_docs", "memory_index_state"):
                    self._conn.execute(f"DROP TABLE {name}")
            return self._status(writing=True)
