"""Phase 8.5 optional local vectors: host-injected encoder, exact index, jobs.

Local-first and opt-in. The core bundles no model weights, downloads nothing,
imports no third-party package and never falls back to a remote embedding
service. A host may inject a real local encoder adapter implementing
``EmbeddingProvider``; ``HashingEmbeddingProvider`` is a deterministic
stdlib-only baseline with no semantic-quality claim. There is no in-process
query/vector cache: every search reads the current sidecar snapshot, which is
also the cache-isolation boundary. Embedding sidecars are sensitive
derivatives and are removed by cascade/triggers on erase, tombstone and
content change (see ``VECTOR_SCHEMA``).
"""
from __future__ import annotations

import hashlib
import math
import re
import secrets
import sqlite3
import struct
import unicodedata
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Protocol

from .memory_service import (
    EmbeddingProfileError, IndexUnavailable, MemoryAuthorizationError,
    MemoryInputError, UnsupportedMemorySchema, assert_no_known_secret,
)

__all__ = [
    "CHUNKER_VERSION", "MAX_CHUNK_BYTES", "CHUNK_OVERLAP_BYTES",
    "MAX_VECTOR_CHUNKS", "EmbeddingProfile", "EmbeddingProvider",
    "HashingEmbeddingProvider", "VectorChunk", "chunk_content",
    "chunk_encode_text", "normalize_vector", "pack_vector", "unpack_vector",
    "cosine", "encode_texts", "VectorHit", "rank_hits", "VECTOR_SCHEMA",
    "ensure_vector_schema", "vector_schema_present", "vector_schema_valid",
    "VectorIndexStatus", "VectorSearchResult", "VectorStore",
]

CHUNKER_VERSION = "phase8-chunker-v1"
MAX_CHUNK_BYTES = 1024
CHUNK_OVERLAP_BYTES = 128
MAX_VECTOR_CHUNKS = 50_000
_HASHING_ALGORITHM = "forgemind-hashing-encoder-v1"
_WORD = re.compile(r"\w+", re.UNICODE)
_DIGEST = re.compile(r"[0-9a-f]{64}")
_MAX_JOB_ATTEMPTS = 3
# Opaque running claims only, never text/vectors. A live worker must not be
# mistaken for a crashed worker by another maintenance call in this process.
_LIVE_JOB_CLAIMS: set[str] = set()


def _int_field(value: object, name: str, low: int, high: int) -> int:
    if type(value) is not int or not low <= value <= high:
        raise EmbeddingProfileError(f"invalid embedding {name}")
    return value


@dataclass(frozen=True)
class EmbeddingProfile:
    """Pinned local-encoder profile; any field change is a new profile."""

    model_digest: str
    dimension: int = 384
    chunker_version: str = CHUNKER_VERSION
    normalization: str = "l2"
    similarity_floor: float = 0.20
    max_chunks: int = MAX_VECTOR_CHUNKS
    batch_size: int = 32
    max_input_bytes: int | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.model_digest, str) or _DIGEST.fullmatch(self.model_digest) is None:
            raise EmbeddingProfileError("invalid embedding model digest")
        _int_field(self.dimension, "dimension", 1, 4096)
        if self.chunker_version != CHUNKER_VERSION:
            raise EmbeddingProfileError("unsupported embedding chunker version")
        if self.normalization != "l2":
            raise EmbeddingProfileError("unsupported embedding normalization")
        if type(self.similarity_floor) not in (int, float) \
                or not -1.0 <= self.similarity_floor <= 1.0 \
                or not math.isfinite(self.similarity_floor):
            raise EmbeddingProfileError("invalid embedding similarity floor")
        object.__setattr__(self, "similarity_floor", float(self.similarity_floor))
        _int_field(self.max_chunks, "max_chunks", 1, MAX_VECTOR_CHUNKS)
        _int_field(self.batch_size, "batch_size", 1, 32)
        if self.max_input_bytes is not None:
            _int_field(self.max_input_bytes, "max_input_bytes", 1, 1 << 24)

    @property
    def identity(self) -> str:
        """Deterministic digest over every pinned profile field."""
        parts = (
            self.model_digest, str(self.dimension), self.chunker_version,
            self.normalization, repr(self.similarity_floor), str(self.max_chunks),
            str(self.batch_size), "" if self.max_input_bytes is None else str(self.max_input_bytes),
        )
        return hashlib.sha256("\x1f".join(parts).encode("utf-8")).hexdigest()


class EmbeddingProvider(Protocol):
    """Host-selected local encoder. Construction is not authentication."""

    profile: EmbeddingProfile

    def encode(self, texts: Sequence[str]) -> Sequence[Sequence[float]]:
        ...


def _validate_provider(provider: object) -> EmbeddingProfile:
    profile = getattr(provider, "profile", None)
    if not isinstance(profile, EmbeddingProfile) or not callable(getattr(provider, "encode", None)):
        raise EmbeddingProfileError("invalid embedding provider")
    return profile


class HashingEmbeddingProvider:
    """Deterministic stdlib hashing encoder; no semantic-quality claim."""

    def __init__(self, *, dimension: int = 384, similarity_floor: float = 0.20,
                 max_chunks: int = MAX_VECTOR_CHUNKS, batch_size: int = 32) -> None:
        digest = hashlib.sha256(f"{_HASHING_ALGORITHM}:{dimension}".encode("utf-8")).hexdigest()
        self.profile = EmbeddingProfile(
            model_digest=digest, dimension=dimension,
            similarity_floor=similarity_floor, max_chunks=max_chunks,
            batch_size=batch_size,
        )

    def encode(self, texts: Sequence[str]) -> tuple[tuple[float, ...], ...]:
        dimension = self.profile.dimension
        out = []
        for text in texts:
            if not isinstance(text, str):
                raise EmbeddingProfileError("invalid embedding input")
            normalized = unicodedata.normalize(
                "NFC", unicodedata.normalize("NFC", text).casefold())
            terms = _WORD.findall(normalized)
            vector = [0.0] * dimension
            # No word terms (punctuation/whitespace): hash the exact text so
            # the vector is still nonzero and deterministic.
            seeds = terms if terms else [text]
            for seed in seeds:
                raw = hashlib.sha256(
                    f"{_HASHING_ALGORITHM}\x1f{seed}".encode("utf-8")).digest()
                bucket = int.from_bytes(raw[:8], "little") % dimension
                vector[bucket] += 1.0 if raw[8] % 2 == 0 else -1.0
            if not any(vector):
                raw = hashlib.sha256(
                    f"{_HASHING_ALGORITHM}\x1f{text}".encode("utf-8")).digest()
                vector[int.from_bytes(raw[:8], "little") % dimension] = 1.0
            out.append(normalize_vector(vector, dimension))
        return tuple(out)


@dataclass(frozen=True)
class VectorChunk:
    ordinal: int
    start_byte: int
    end_byte: int
    excerpt: str
    excerpt_digest: str


def chunk_content(key: str, content: str) -> tuple[VectorChunk, ...]:
    """Split content into <=1024-byte UTF-8 spans with <=128-byte overlap.

    Longest valid UTF-8 prefix per span; the next span starts at the first
    UTF-8 boundary at or after ``end - 128``. Always progresses and covers
    every input byte. Empty content yields no chunks.
    """
    for value in (key, content):
        if not isinstance(value, str):
            raise MemoryInputError("invalid memory text")
        assert_no_known_secret(value)
    data = content.encode("utf-8")
    if not data:
        return ()
    chunks: list[VectorChunk] = []
    start = 0
    while start < len(data):
        end = min(len(data), start + MAX_CHUNK_BYTES)
        while end > start and end < len(data) and (data[end] & 0xC0) == 0x80:
            end -= 1
        excerpt_bytes = data[start:end]
        chunks.append(VectorChunk(
            len(chunks), start, end, excerpt_bytes.decode("utf-8"),
            hashlib.sha256(excerpt_bytes).hexdigest(),
        ))
        if end >= len(data):
            break
        nxt = max(start + 1, end - CHUNK_OVERLAP_BYTES)
        while nxt < end and (data[nxt] & 0xC0) == 0x80:
            nxt += 1
        start = nxt
    return tuple(chunks)


def chunk_encode_text(key: str, chunk: VectorChunk) -> str:
    return key + "\n" + chunk.excerpt


def normalize_vector(vector: object, dimension: int) -> tuple[float, ...]:
    _int_field(dimension, "dimension", 1, 4096)
    if isinstance(vector, (str, bytes, bytearray)) or not isinstance(vector, Sequence):
        raise EmbeddingProfileError("invalid embedding vector")
    if len(vector) != dimension:
        raise EmbeddingProfileError("embedding dimension mismatch")
    values = []
    for item in vector:
        if type(item) not in (int, float):
            raise EmbeddingProfileError("invalid embedding vector")
        try:
            value = float(item)
        except (ValueError, OverflowError):
            raise EmbeddingProfileError("invalid embedding vector") from None
        if not math.isfinite(value):
            raise EmbeddingProfileError("invalid embedding vector")
        values.append(value)
    scale = max(abs(v) for v in values)
    if scale == 0.0:
        raise EmbeddingProfileError("invalid embedding vector")
    scaled = tuple(v / scale for v in values)
    norm = math.sqrt(sum(v * v for v in scaled))
    return tuple(v / norm for v in scaled)


def pack_vector(vector: Sequence[float]) -> bytes:
    return struct.pack(f"<{len(vector)}f", *vector)


def unpack_vector(blob: object, dimension: int) -> tuple[float, ...]:
    _int_field(dimension, "dimension", 1, 4096)
    if not isinstance(blob, (bytes, bytearray)) or len(blob) != 4 * dimension:
        raise EmbeddingProfileError("invalid stored embedding vector")
    return normalize_vector(struct.unpack(f"<{dimension}f", bytes(blob)), dimension)


def cosine(left: Sequence[float], right: Sequence[float]) -> float:
    if len(left) != len(right):
        raise EmbeddingProfileError("embedding dimension mismatch")
    return max(-1.0, min(1.0, sum(a * b for a, b in zip(left, right))))


def encode_texts(provider: object, texts: Sequence[str]) -> tuple[tuple[float, ...], ...]:
    """Validate and encode in profile batches; never echo provider errors."""
    profile = _validate_provider(provider)
    checked = []
    for text in texts:
        if not isinstance(text, str):
            raise EmbeddingProfileError("invalid embedding input")
        assert_no_known_secret(text)
        if profile.max_input_bytes is not None \
                and len(text.encode("utf-8")) > profile.max_input_bytes:
            raise EmbeddingProfileError("embedding input exceeds profile limit")
        checked.append(text)
    out: list[tuple[float, ...]] = []
    for offset in range(0, len(checked), profile.batch_size):
        batch = checked[offset:offset + profile.batch_size]
        try:
            raw = provider.encode(batch)  # type: ignore[attr-defined]
        except Exception:
            raise IndexUnavailable("embedding provider failed") from None
        if _validate_provider(provider) != profile:
            raise EmbeddingProfileError("embedding provider profile changed")
        if isinstance(raw, (str, bytes)) or not isinstance(raw, Sequence) \
                or len(raw) != len(batch):
            raise EmbeddingProfileError("invalid embedding provider output")
        out.extend(normalize_vector(v, profile.dimension) for v in raw)
    return tuple(out)


@dataclass(frozen=True)
class VectorHit:
    memory_id: str
    cosine: float
    ordinal: int
    start_byte: int
    end_byte: int


def rank_hits(candidates: Iterable[tuple[str, float, int, int, int]],
              floor: float, limit: int = 100) -> tuple[VectorHit, ...]:
    """Collapse to best chunk per memory, floor-inclusive, cosine desc/id asc."""
    if type(floor) not in (int, float) or not math.isfinite(float(floor)):
        raise EmbeddingProfileError("invalid embedding similarity floor")
    _int_field(limit, "limit", 1, 100)
    best: dict[str, VectorHit] = {}
    for memory_id, score, ordinal, start, end in candidates:
        if not math.isfinite(score):
            raise EmbeddingProfileError("invalid embedding vector")
        hit = VectorHit(memory_id, max(-1.0, min(1.0, float(score))), ordinal, start, end)
        current = best.get(memory_id)
        if current is None or hit.cosine > current.cosine \
                or (hit.cosine == current.cosine and hit.ordinal < current.ordinal):
            best[memory_id] = hit
    ranked = sorted(
        (h for h in best.values() if h.cosine >= float(floor)),
        key=lambda h: (-h.cosine, h.memory_id),
    )
    return tuple(ranked[:limit])


# Opt-in v3 derivative sidecars. Created only by explicit host maintenance
# (rebuild/enqueue/process), never by construction or retrieval. Ownership
# FKs cascade on canonical delete; triggers remove derivatives on tombstone /
# quarantine / supersede and on content, key, digest or revision change, so
# the 8.2 deletion core needs no vector awareness.
VECTOR_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS memory_vector_state("
    "id INTEGER PRIMARY KEY CHECK(id=1),profile_digest TEXT NOT NULL,"
    "model_digest TEXT NOT NULL,dimension INTEGER NOT NULL,"
    "chunker_version TEXT NOT NULL,normalization TEXT NOT NULL,"
    "similarity_floor REAL NOT NULL,max_chunks INTEGER NOT NULL,"
    "batch_size INTEGER NOT NULL,max_input_bytes INTEGER,"
    "active_generation INTEGER NOT NULL CHECK(active_generation>=0),"
    "pending_generation INTEGER,status TEXT NOT NULL,updated_at REAL NOT NULL)",
    "CREATE TABLE IF NOT EXISTS memory_vector_docs("
    "memory_id TEXT NOT NULL REFERENCES memories(id) ON DELETE CASCADE,"
    "vector_generation INTEGER NOT NULL,content_digest TEXT NOT NULL,"
    "revision INTEGER NOT NULL,chunk_count INTEGER NOT NULL CHECK(chunk_count>=0),"
    "PRIMARY KEY(memory_id,vector_generation))",
    "CREATE TABLE IF NOT EXISTS memory_vector_chunks("
    "memory_id TEXT NOT NULL REFERENCES memories(id) ON DELETE CASCADE,"
    "vector_generation INTEGER NOT NULL,ordinal INTEGER NOT NULL CHECK(ordinal>=0),"
    "start_byte INTEGER NOT NULL CHECK(start_byte>=0),"
    "end_byte INTEGER NOT NULL CHECK(end_byte>=start_byte),"
    "excerpt_digest TEXT NOT NULL,vector BLOB NOT NULL,"
    "PRIMARY KEY(memory_id,vector_generation,ordinal))",
    "CREATE TABLE IF NOT EXISTS memory_vector_jobs("
    "memory_id TEXT PRIMARY KEY REFERENCES memories(id) ON DELETE CASCADE,"
    "content_digest TEXT NOT NULL,revision INTEGER NOT NULL,"
    "vector_generation INTEGER NOT NULL,"
    "state TEXT NOT NULL CHECK(state IN ('pending','running','failed')),"
    "attempts INTEGER NOT NULL CHECK(attempts>=0),last_error_code TEXT,"
    "updated_at REAL NOT NULL)",
    "CREATE INDEX IF NOT EXISTS memory_vector_chunks_generation "
    "ON memory_vector_chunks(vector_generation,memory_id,ordinal)",
    "CREATE TRIGGER IF NOT EXISTS memory_vector_meta_state "
    "AFTER UPDATE OF state ON memory_meta WHEN new.state<>'active' BEGIN "
    "DELETE FROM memory_vector_docs WHERE memory_id=new.memory_id; "
    "DELETE FROM memory_vector_chunks WHERE memory_id=new.memory_id; "
    "DELETE FROM memory_vector_jobs WHERE memory_id=new.memory_id; END",
    "CREATE TRIGGER IF NOT EXISTS memory_vector_meta_digest "
    "AFTER UPDATE OF content_digest,revision ON memory_meta "
    "WHEN new.content_digest<>old.content_digest OR new.revision<>old.revision BEGIN "
    "DELETE FROM memory_vector_docs WHERE memory_id=new.memory_id; "
    "DELETE FROM memory_vector_chunks WHERE memory_id=new.memory_id; "
    "DELETE FROM memory_vector_jobs WHERE memory_id=new.memory_id; END",
    "CREATE TRIGGER IF NOT EXISTS memory_vector_memory_text "
    "AFTER UPDATE OF key,content ON memories "
    "WHEN new.key<>old.key OR new.content<>old.content BEGIN "
    "DELETE FROM memory_vector_docs WHERE memory_id=new.id; "
    "DELETE FROM memory_vector_chunks WHERE memory_id=new.id; "
    "DELETE FROM memory_vector_jobs WHERE memory_id=new.id; END",
)

_VECTOR_TABLES = {
    "memory_vector_state": {
        "id", "profile_digest", "model_digest", "dimension", "chunker_version",
        "normalization", "similarity_floor", "max_chunks", "batch_size",
        "max_input_bytes", "active_generation", "pending_generation", "status",
        "updated_at",
    },
    "memory_vector_docs": {
        "memory_id", "vector_generation", "content_digest", "revision", "chunk_count",
    },
    "memory_vector_chunks": {
        "memory_id", "vector_generation", "ordinal", "start_byte", "end_byte",
        "excerpt_digest", "vector",
    },
    "memory_vector_jobs": {
        "memory_id", "content_digest", "revision", "vector_generation", "state",
        "attempts", "last_error_code", "updated_at",
    },
}


def vector_schema_present(conn: sqlite3.Connection) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE name IN (?,?,?,?)", tuple(_VECTOR_TABLES)
    ).fetchone()
    return row is not None


def vector_schema_valid(conn: sqlite3.Connection) -> bool:
    """All sidecar tables with all required columns; partial layout is corrupt."""
    for table, columns in _VECTOR_TABLES.items():
        found = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        if not columns.issubset(found):
            return False
    return True


def ensure_vector_schema(conn: sqlite3.Connection) -> None:
    for statement in VECTOR_SCHEMA:
        conn.execute(statement)


@dataclass(frozen=True)
class VectorIndexStatus:
    enabled: bool
    ready: bool
    status: str
    reason: str
    model_digest: str | None
    dimension: int | None
    active_generation: int | None
    indexed_memories: int
    indexed_chunks: int
    pending_jobs: int
    running_jobs: int
    failed_jobs: int
    updated_at: float | None


@dataclass(frozen=True)
class VectorSearchResult:
    hits: tuple[VectorHit, ...]
    reason: str | None
    generation: int


_INDEXABLE = (
    "meta.state='active' AND m.layer<>'working' "
    "AND a.content_digest=meta.content_digest "
    "AND meta.content_digest=fm_p8_digest(m.content) "
    "AND fm_p8_principal(a.principal_id)<>fm_p8_principal(a.author_principal_id) "
    "AND (m.expires_at IS NULL OR m.expires_at>?)"
)
_INDEXABLE_SELECT = (
    "SELECT m.id,m.key,m.content,meta.content_digest,meta.revision,"
    "coalesce((SELECT max(rowid) FROM memory_deletions WHERE memory_id=m.id),0) "
    "AS deletion_epoch "
    "FROM memories m JOIN memory_meta meta ON meta.memory_id=m.id "
    "JOIN memory_assessments a ON a.memory_id=m.id WHERE " + _INDEXABLE
)


class VectorStore:
    """Exact local vector index over one retriever's connection/lock.

    Maintenance (rebuild/enqueue/process/status counts) is a host database
    operation at the same trust boundary as ``index_status``. Search applies
    the retriever's authorization/eligibility predicate before ranking, so
    unauthorized rows never influence hits, ranks or explanations. Encoding
    always happens outside the store lock; commits revalidate existence,
    state, digest, revision and generation so a late job cannot resurrect
    erased memory.
    """

    def __init__(self, reader) -> None:
        self._reader = reader
        self._conn = reader._conn

    # -- internal helpers (call inside reader._transaction) ----------------
    def _state(self):
        return self._conn.execute(
            "SELECT * FROM memory_vector_state WHERE id=1").fetchone()

    def _profile_matches(self, state, profile: EmbeddingProfile) -> bool:
        return state is not None and state["profile_digest"] == profile.identity

    def _job_counts(self) -> tuple[int, int, int]:
        counts = dict(self._conn.execute(
            "SELECT state,count(*) FROM memory_vector_jobs GROUP BY state").fetchall())
        return counts.get("pending", 0), counts.get("running", 0), counts.get("failed", 0)

    def _incomplete_count(self, now: float, active_generation: int) -> int:
        return self._conn.execute(
            "SELECT count(*) FROM memories m "
            "JOIN memory_meta meta ON meta.memory_id=m.id "
            "JOIN memory_assessments a ON a.memory_id=m.id "
            "LEFT JOIN memory_vector_docs d ON d.memory_id=m.id "
            "AND d.vector_generation=? WHERE " + _INDEXABLE + " AND (d.memory_id IS NULL "
            "OR d.content_digest<>meta.content_digest OR d.revision<>meta.revision "
            "OR d.chunk_count<>(SELECT count(*) FROM memory_vector_chunks c "
            "WHERE c.memory_id=m.id AND c.vector_generation=?))",
            (active_generation, now, active_generation),
        ).fetchone()[0]

    def _status_locked(self, provider) -> VectorIndexStatus:
        now = float(self._reader._clock.wall())
        if not vector_schema_present(self._conn):
            return VectorIndexStatus(False, False, "not_enabled", "not_enabled",
                                     None, None, None, 0, 0, 0, 0, 0, None)
        if not vector_schema_valid(self._conn):
            return VectorIndexStatus(True, False, "index_corrupt", "index_corrupt",
                                     None, None, None, 0, 0, 0, 0, 0, None)
        state = self._state()
        if state is None:
            return VectorIndexStatus(True, False, "incomplete", "index_incomplete",
                                     None, None, None, 0, 0, 0, 0, 0, None)
        active = state["active_generation"]
        docs, chunks = self._conn.execute(
            "SELECT (SELECT count(*) FROM memory_vector_docs WHERE vector_generation=?),"
            "(SELECT count(*) FROM memory_vector_chunks WHERE vector_generation=?)",
            (active, active)).fetchone()
        pending, running, failed = self._job_counts()
        profile = _validate_provider(provider) if provider is not None else None
        if profile is not None and not self._profile_matches(state, profile):
            status, reason, ready = "profile_mismatch", "profile_mismatch", False
        elif pending or running:
            status, reason, ready = "incomplete", "pending_jobs", False
        elif failed:
            status, reason, ready = "failed", "failed_jobs", False
        elif self._incomplete_count(now, active):
            status, reason, ready = "incomplete", "index_incomplete", False
        elif state["status"] != "ready":
            status, reason, ready = "incomplete", "index_incomplete", False
        else:
            status, reason, ready = "ready", "", True
        return VectorIndexStatus(
            True, ready, status, reason, state["model_digest"], state["dimension"],
            active, docs, chunks, pending, running, failed, state["updated_at"])

    def _recover_jobs_locked(self, now: float) -> None:
        marks = ",".join("?" for _ in _LIVE_JOB_CLAIMS) or "NULL"
        unowned = f" AND (last_error_code IS NULL OR last_error_code NOT IN ({marks}))"
        params = tuple(_LIVE_JOB_CLAIMS)
        self._conn.execute(
            "UPDATE memory_vector_jobs SET state='failed',"
            "last_error_code='attempts_exhausted',updated_at=? "
            "WHERE state='running' AND attempts>=?" + unowned,
            (now, _MAX_JOB_ATTEMPTS, *params))
        self._conn.execute(
            "UPDATE memory_vector_jobs SET state='pending',last_error_code=NULL,updated_at=? "
            "WHERE state='running'" + unowned, (now, *params))

    def _write_state_locked(self, profile: EmbeddingProfile, active: int,
                            pending: int | None, status: str, now: float) -> None:
        self._conn.execute(
            "INSERT INTO memory_vector_state VALUES (1,?,?,?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(id) DO UPDATE SET profile_digest=excluded.profile_digest,"
            "model_digest=excluded.model_digest,dimension=excluded.dimension,"
            "chunker_version=excluded.chunker_version,"
            "normalization=excluded.normalization,"
            "similarity_floor=excluded.similarity_floor,"
            "max_chunks=excluded.max_chunks,batch_size=excluded.batch_size,"
            "max_input_bytes=excluded.max_input_bytes,"
            "active_generation=excluded.active_generation,"
            "pending_generation=excluded.pending_generation,"
            "status=excluded.status,updated_at=excluded.updated_at",
            (profile.identity, profile.model_digest, profile.dimension,
             profile.chunker_version, profile.normalization,
             profile.similarity_floor, profile.max_chunks, profile.batch_size,
             profile.max_input_bytes, active, pending, status, now))

    def _require_writable_schema(self) -> None:
        if self._conn.execute("PRAGMA user_version").fetchone()[0] != 3:
            raise UnsupportedMemorySchema("vector index requires schema version 3")
        if self._reader._repo._read_only:
            raise MemoryAuthorizationError("vector maintenance requires a writable repository")

    # -- public maintenance -------------------------------------------------
    def status(self, provider=None) -> VectorIndexStatus:
        with self._reader._transaction(write=False):
            return self._status_locked(provider)

    def rebuild(self, provider) -> VectorIndexStatus:
        profile = _validate_provider(provider)
        with self._reader._transaction(write=True):
            self._require_writable_schema()
            if vector_schema_present(self._conn) and not vector_schema_valid(self._conn):
                # Derivative-only repair: drop the partial sidecar layout and
                # recreate it; canonical memory is never touched.
                for name in ("memory_vector_meta_state", "memory_vector_meta_digest",
                             "memory_vector_memory_text"):
                    self._conn.execute(f"DROP TRIGGER IF EXISTS {name}")
                for name in ("memory_vector_jobs", "memory_vector_chunks",
                             "memory_vector_docs", "memory_vector_state"):
                    self._conn.execute(f"DROP TABLE IF EXISTS {name}")
            ensure_vector_schema(self._conn)
            now = float(self._reader._clock.wall())
            self._recover_jobs_locked(now)
            rows = [dict(r) for r in self._conn.execute(
                _INDEXABLE_SELECT + " ORDER BY m.id", (now,))]
            state = self._state()
            old_active = state["active_generation"] if state else 0
        # Chunk + encode outside the store lock.
        planned = []
        total_chunks = 0
        for row in rows:
            chunks = chunk_content(row["key"], row["content"])
            total_chunks += len(chunks)
            if total_chunks > profile.max_chunks:
                raise IndexUnavailable("vector capacity exceeded")
            planned.append((row, chunks))
        texts = [chunk_encode_text(row["key"], c) for row, chunks in planned for c in chunks]
        vectors = encode_texts(provider, texts)
        with self._reader._transaction(write=True):
            self._require_writable_schema()
            ensure_vector_schema(self._conn)
            now = float(self._reader._clock.wall())
            state = self._state()
            base = max(old_active, state["active_generation"] if state else 0,
                       state["pending_generation"] or 0 if state else 0)
            pending_gen = base + 1
            self._conn.execute(
                "DELETE FROM memory_vector_docs WHERE vector_generation=?", (pending_gen,))
            self._conn.execute(
                "DELETE FROM memory_vector_chunks WHERE vector_generation=?", (pending_gen,))
            if state is not None:
                self._conn.execute(
                    "UPDATE memory_vector_state SET pending_generation=?,updated_at=? "
                    "WHERE id=1", (pending_gen, now))
            # Revalidate each snapshot row; changed/erased rows are skipped,
            # never resurrected. New rows make the index incomplete, which
            # status/search report honestly until enqueue/process.
            live = {r["id"]: (r["content_digest"], r["revision"], r["key"], r["deletion_epoch"])
                    for r in self._conn.execute(_INDEXABLE_SELECT, (now,))}
            offset = 0
            for row, chunks in planned:
                row_vectors = vectors[offset:offset + len(chunks)]
                offset += len(chunks)
                if live.get(row["id"]) != (row["content_digest"], row["revision"],
                                           row["key"], row["deletion_epoch"]):
                    continue
                self._conn.execute(
                    "INSERT INTO memory_vector_docs VALUES (?,?,?,?,?)",
                    (row["id"], pending_gen, row["content_digest"],
                     row["revision"], len(chunks)))
                self._conn.executemany(
                    "INSERT INTO memory_vector_chunks VALUES (?,?,?,?,?,?,?)",
                    [(row["id"], pending_gen, c.ordinal, c.start_byte, c.end_byte,
                      c.excerpt_digest, pack_vector(v))
                     for c, v in zip(chunks, row_vectors)])
            self._conn.execute(
                "DELETE FROM memory_vector_docs WHERE vector_generation<>?", (pending_gen,))
            self._conn.execute(
                "DELETE FROM memory_vector_chunks WHERE vector_generation<>?", (pending_gen,))
            self._conn.execute("DELETE FROM memory_vector_jobs")
            self._write_state_locked(profile, pending_gen, None, "ready", now)
            return self._status_locked(provider)

    def enqueue(self, provider) -> VectorIndexStatus:
        profile = _validate_provider(provider)
        with self._reader._transaction(write=True):
            self._require_writable_schema()
            ensure_vector_schema(self._conn)
            now = float(self._reader._clock.wall())
            self._recover_jobs_locked(now)
            state = self._state()
            if state is None:
                self._write_state_locked(profile, 0, None, "incomplete", now)
                state = self._state()
            elif not self._profile_matches(state, profile):
                raise IndexUnavailable("vector profile mismatch; rebuild required")
            active = state["active_generation"]
            missing = self._conn.execute(
                "SELECT m.id,meta.content_digest,meta.revision FROM memories m "
                "JOIN memory_meta meta ON meta.memory_id=m.id "
                "JOIN memory_assessments a ON a.memory_id=m.id "
                "LEFT JOIN memory_vector_docs d ON d.memory_id=m.id "
                "AND d.vector_generation=? WHERE " + _INDEXABLE + " AND (d.memory_id IS NULL "
                "OR d.content_digest<>meta.content_digest OR d.revision<>meta.revision "
                "OR d.chunk_count<>(SELECT count(*) FROM memory_vector_chunks c "
                "WHERE c.memory_id=m.id AND c.vector_generation=?)) ORDER BY m.id",
                (active, now, active)).fetchall()
            for row in missing:
                self._conn.execute(
                    "INSERT INTO memory_vector_jobs VALUES (?,?,?,?,'pending',0,NULL,?) "
                    "ON CONFLICT(memory_id) DO UPDATE SET "
                    "content_digest=excluded.content_digest,revision=excluded.revision,"
                    "vector_generation=excluded.vector_generation,updated_at=excluded.updated_at "
                    "WHERE memory_vector_jobs.state='pending'",
                    (row[0], row[1], row[2], active, now))
            if missing and state["status"] == "ready":
                self._conn.execute(
                    "UPDATE memory_vector_state SET status='incomplete',updated_at=? "
                    "WHERE id=1", (now,))
            return self._status_locked(provider)

    def process(self, provider, limit: int = 32) -> VectorIndexStatus:
        profile = _validate_provider(provider)
        _int_field(limit, "limit", 1, 1000)
        with self._reader._transaction(write=True):
            self._require_writable_schema()
            ensure_vector_schema(self._conn)
            now = float(self._reader._clock.wall())
            self._recover_jobs_locked(now)
            state = self._state()
            if state is None or not self._profile_matches(state, profile):
                raise IndexUnavailable("vector profile mismatch; rebuild required")
            active = state["active_generation"]
            claimed = [(r[0], secrets.token_hex(16)) for r in self._conn.execute(
                "SELECT memory_id FROM memory_vector_jobs WHERE state='pending' AND attempts<3 "
                "ORDER BY memory_id LIMIT ?", (limit,))]
            for memory_id, claim in claimed:
                self._conn.execute(
                    "UPDATE memory_vector_jobs SET state='running',attempts=attempts+1,"
                    "last_error_code=?,updated_at=? WHERE memory_id=?", (claim, now, memory_id))
        _LIVE_JOB_CLAIMS.update(claim for _, claim in claimed)
        try:
            for memory_id, claim in claimed:
                self._process_one(provider, profile, active, memory_id, claim)
        finally:
            _LIVE_JOB_CLAIMS.difference_update(claim for _, claim in claimed)
        with self._reader._transaction(write=True):
            now = float(self._reader._clock.wall())
            state = self._state()
            if state is None or state["active_generation"] != active \
                    or not self._profile_matches(state, profile):
                return self._status_locked(provider)
            pending, running, failed = self._job_counts()
            complete = not (pending or running or failed) \
                and not self._incomplete_count(now, active)
            self._conn.execute(
                "UPDATE memory_vector_state SET status=?,updated_at=? WHERE id=1",
                ("ready" if complete else "incomplete", now))
            return self._status_locked(provider)

    def _process_one(self, provider, profile, active: int, memory_id: str, claim: str) -> None:
        with self._reader._transaction(write=False):
            job = self._conn.execute(
                "SELECT * FROM memory_vector_jobs WHERE memory_id=? AND state='running' "
                "AND last_error_code=? AND vector_generation=?",
                (memory_id, claim, active)).fetchone()
            state = self._state()
            if job is None or not self._profile_matches(state, profile) \
                    or state["active_generation"] != active:
                return
            now = float(self._reader._clock.wall())
            row = self._conn.execute(
                _INDEXABLE_SELECT + " AND m.id=?", (now, memory_id)).fetchone()
            row = dict(row) if row is not None else None
        if row is None or (row["content_digest"], row["revision"]) != (job["content_digest"], job["revision"]):
            # Erased/tombstoned/expired before encode: discard, no resurrection.
            with self._reader._transaction(write=True):
                self._conn.execute(
                    "DELETE FROM memory_vector_jobs WHERE memory_id=? AND last_error_code=?",
                    (memory_id, claim))
            return
        try:
            chunks = chunk_content(row["key"], row["content"])
            with self._reader._transaction(write=False):
                current = self._conn.execute(
                    "SELECT count(*) FROM memory_vector_chunks WHERE vector_generation=? "
                    "AND memory_id<>?", (active, memory_id)).fetchone()[0]
            if current + len(chunks) > profile.max_chunks:
                raise IndexUnavailable("vector capacity exceeded")
            vectors = encode_texts(
                provider, [chunk_encode_text(row["key"], c) for c in chunks])
        except Exception as exc:
            code = ("capacity_exceeded" if isinstance(exc, IndexUnavailable)
                    and "capacity" in str(exc) else
                    "invalid_vector" if isinstance(exc, EmbeddingProfileError)
                    else "encoder_failed")
            with self._reader._transaction(write=True):
                now = float(self._reader._clock.wall())
                job = self._conn.execute(
                    "SELECT attempts FROM memory_vector_jobs WHERE memory_id=? "
                    "AND state='running' AND last_error_code=?", (memory_id, claim)).fetchone()
                if job is not None:
                    state = "failed" if job[0] >= _MAX_JOB_ATTEMPTS else "pending"
                    self._conn.execute(
                        "UPDATE memory_vector_jobs SET state=?,last_error_code=?,"
                        "updated_at=? WHERE memory_id=?", (state, code, now, memory_id))
            return
        with self._reader._transaction(write=True):
            now = float(self._reader._clock.wall())
            live = self._conn.execute(_INDEXABLE_SELECT + " AND m.id=?", (now, memory_id)).fetchone()
            job = self._conn.execute(
                "SELECT 1 FROM memory_vector_jobs WHERE memory_id=? AND state='running' "
                "AND last_error_code=? AND content_digest=? AND revision=? AND vector_generation=?",
                (memory_id, claim, row["content_digest"], row["revision"], active)).fetchone()
            state = self._state()
            if job is None or live is None \
                    or any(live[k] != row[k] for k in ("content_digest", "revision", "key", "deletion_epoch")) \
                    or state is None or state["active_generation"] != active \
                    or not self._profile_matches(state, profile):
                # Late completion after erase/change/model switch: discard.
                self._conn.execute(
                    "DELETE FROM memory_vector_jobs WHERE memory_id=? AND last_error_code=?",
                    (memory_id, claim))
                return
            current = self._conn.execute(
                "SELECT count(*) FROM memory_vector_chunks WHERE vector_generation=? "
                "AND memory_id<>?", (active, memory_id)).fetchone()[0]
            if current + len(chunks) > profile.max_chunks:
                self._conn.execute(
                    "UPDATE memory_vector_jobs SET state=CASE WHEN attempts>=? THEN 'failed' "
                    "ELSE 'pending' END,last_error_code='capacity_exceeded',updated_at=? "
                    "WHERE memory_id=? AND last_error_code=?",
                    (_MAX_JOB_ATTEMPTS, now, memory_id, claim))
                return
            self._conn.execute(
                "DELETE FROM memory_vector_docs WHERE memory_id=? AND vector_generation=?",
                (memory_id, active))
            self._conn.execute(
                "DELETE FROM memory_vector_chunks WHERE memory_id=? AND vector_generation=?",
                (memory_id, active))
            self._conn.execute(
                "INSERT INTO memory_vector_docs VALUES (?,?,?,?,?)",
                (memory_id, active, row["content_digest"], row["revision"], len(chunks)))
            self._conn.executemany(
                "INSERT INTO memory_vector_chunks VALUES (?,?,?,?,?,?,?)",
                [(memory_id, active, c.ordinal, c.start_byte, c.end_byte,
                  c.excerpt_digest, pack_vector(v)) for c, v in zip(chunks, vectors)])
            self._conn.execute(
                "DELETE FROM memory_vector_jobs WHERE memory_id=?", (memory_id,))

    # -- search --------------------------------------------------------------
    def snapshot_locked(self, provider, filters, now: float):
        """Copy eligible chunk blobs; call inside reader's read transaction.

        Returns (chunk_rows, reason). Eligibility/authorization filtering
        happens in SQL before any ranking; unauthorized rows are never copied.
        """
        profile = _validate_provider(provider)
        if not vector_schema_present(self._conn):
            return (), "not_enabled"
        if not vector_schema_valid(self._conn):
            return (), "index_corrupt"
        state = self._state()
        if state is None:
            return (), "index_incomplete"
        if not self._profile_matches(state, profile):
            return (), "profile_mismatch"
        active = state["active_generation"]
        predicate, params = self._reader._eligibility(filters, now)
        base = (
            "FROM memories m JOIN memory_meta meta ON meta.memory_id=m.id "
            "JOIN memory_assessments a ON a.memory_id=m.id WHERE " + predicate)
        incomplete = self._conn.execute(
            "SELECT count(*) FROM memories m "
            "JOIN memory_meta meta ON meta.memory_id=m.id "
            "JOIN memory_assessments a ON a.memory_id=m.id "
            "LEFT JOIN memory_vector_docs d ON d.memory_id=m.id "
            "AND d.vector_generation=? WHERE " + predicate + " AND (d.memory_id IS NULL "
            "OR d.content_digest<>meta.content_digest OR d.revision<>meta.revision "
            "OR d.chunk_count<>(SELECT count(*) FROM memory_vector_chunks c "
            "WHERE c.memory_id=m.id AND c.vector_generation=?))",
            (active, *params, active)).fetchone()[0]
        if incomplete:
            return (), "index_incomplete"
        rows = self._conn.execute(
            "SELECT c.memory_id,c.ordinal,c.start_byte,c.end_byte,c.vector,"
            "meta.content_digest,meta.revision,m.key "
            + base.replace("WHERE", "JOIN memory_vector_chunks c ON c.memory_id=m.id "
                           "AND c.vector_generation=? WHERE", 1)
            + " ORDER BY c.memory_id,c.ordinal",
            (active, *params)).fetchall()
        if len(rows) > profile.max_chunks:
            return (), "capacity_exceeded"
        return tuple(tuple(r) for r in rows), None

    def hits_from_snapshot(self, provider, query_vector, chunk_rows):
        profile = _validate_provider(provider)
        candidates = []
        for memory_id, ordinal, start, end, blob, *_ in chunk_rows:
            vector = unpack_vector(blob, profile.dimension)
            candidates.append((memory_id, cosine(query_vector, vector), ordinal, start, end))
        return rank_hits(candidates, profile.similarity_floor, 100)

    def search(self, provider, filters, now: float, query_vector) -> VectorSearchResult:
        with self._reader._transaction(write=False):
            generation = self._reader._generation()
            chunk_rows, reason = self.snapshot_locked(provider, filters, now)
        if reason is not None:
            return VectorSearchResult((), reason, generation)
        try:
            hits = self.hits_from_snapshot(provider, query_vector, chunk_rows)
        except EmbeddingProfileError:
            return VectorSearchResult((), "index_corrupt", generation)
        return VectorSearchResult(hits, None, generation)
