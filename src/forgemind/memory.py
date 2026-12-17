"""Explicit, evidence-gated memory on the repository's SQLite connection."""

from __future__ import annotations

import hashlib
import math
import re
import sqlite3
import sys
import threading
import time
import unicodedata
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, replace
from enum import Enum
from heapq import nsmallest
from typing import Iterator

from .core.models import MAX_TEXT_BYTES


class Layer(str, Enum):
    WORKING = "working"
    EPISODIC = "episodic"
    SEMANTIC = "semantic"
    PROCEDURAL = "procedural"


SCHEMA = """
CREATE TABLE IF NOT EXISTS memories(
 id TEXT PRIMARY KEY, layer TEXT NOT NULL, key TEXT NOT NULL, content TEXT NOT NULL,
 author TEXT NOT NULL, source TEXT NOT NULL, created_at REAL NOT NULL,
 expires_at REAL, verifier TEXT, evidence TEXT, verified_at REAL, confidence REAL NOT NULL,
 parent_id TEXT REFERENCES memories(id),
 CHECK(layer IN ('working','episodic','semantic','procedural')),
 CHECK(confidence BETWEEN 0 AND 1),
 CHECK((verifier IS NULL AND evidence IS NULL AND verified_at IS NULL AND confidence=0)
    OR (confidence>0 AND verifier IS NOT NULL AND verifier<>author AND length(trim(verifier))>0
        AND evidence IS NOT NULL AND length(trim(evidence))>0 AND verified_at IS NOT NULL)),
 CHECK((layer='working' AND expires_at IS NOT NULL AND parent_id IS NULL)
    OR (layer<>'working' AND parent_id IS NOT NULL AND verifier IS NOT NULL)));
CREATE INDEX IF NOT EXISTS memory_lookup ON memories(layer,key,expires_at);
CREATE INDEX IF NOT EXISTS memory_expiry ON memories(layer,expires_at);
"""

# v1/v2 keep the original declaration verbatim. In v3 parent_id is historical
# lineage; ownership belongs to the cascading sidecars below.
V3_MEMORY_SCHEMA = SCHEMA.replace("parent_id TEXT REFERENCES memories(id)", "parent_id TEXT")
MEMORY_COLUMNS = (
    "id", "layer", "key", "content", "author", "source", "created_at",
    "expires_at", "verifier", "evidence", "verified_at", "confidence", "parent_id",
)
MEMORY_CONFIG_VERSION = "phase8-memory-v1"
LEGACY_SOURCE_CLASS = "legacy/unbound"
LEGACY_POLICY_VERSION = "legacy-v1"

V3_SIDECAR_SCHEMA = """
CREATE TABLE memory_collection(
 id INTEGER PRIMARY KEY CHECK(id=1),
 generation INTEGER NOT NULL CHECK(generation>=0), config_version TEXT NOT NULL);
CREATE TABLE memory_meta(
 memory_id TEXT PRIMARY KEY REFERENCES memories(id) ON DELETE CASCADE,
 content_digest TEXT NOT NULL, revision INTEGER NOT NULL CHECK(revision>=0),
 state TEXT NOT NULL CHECK(state IN ('active','quarantined','superseded','tombstoned')),
 source_class TEXT NOT NULL, policy_version TEXT NOT NULL, purge_after REAL,
 review_due_at REAL, deleted_at REAL,
 conflict_pending INTEGER NOT NULL CHECK(conflict_pending IN (0,1)));
CREATE TABLE memory_assessments(
 memory_id TEXT PRIMARY KEY REFERENCES memories(id) ON DELETE CASCADE,
 content_digest TEXT NOT NULL, principal_id TEXT NOT NULL, author_principal_id TEXT NOT NULL,
 evidence_digest TEXT NOT NULL, evidence_kind TEXT NOT NULL,
 principal_binding TEXT NOT NULL CHECK(principal_binding IN ('host_bound','legacy_unbound')),
 verifier_profile TEXT, assessed_at REAL NOT NULL,
 CHECK(principal_binding<>'host_bound' OR principal_id<>author_principal_id));
CREATE TABLE memory_relations(
 id TEXT PRIMARY KEY, left_id TEXT NOT NULL REFERENCES memories(id) ON DELETE CASCADE,
 right_id TEXT NOT NULL REFERENCES memories(id) ON DELETE CASCADE,
 kind TEXT NOT NULL CHECK(kind IN ('contradicts','supersedes','duplicates')),
 reviewer_principal TEXT NOT NULL, evidence_ref TEXT NOT NULL, created_at REAL NOT NULL,
 CHECK(left_id<>right_id), UNIQUE(left_id,right_id,kind));
CREATE TABLE memory_deletions(
 request_id TEXT NOT NULL, memory_id TEXT NOT NULL, deleted_at REAL NOT NULL,
 mode TEXT NOT NULL CHECK(mode IN ('tombstone','erase')), reason_code TEXT NOT NULL,
 purge_completed_at REAL, PRIMARY KEY(request_id,memory_id));
CREATE INDEX memory_meta_visibility ON memory_meta(state,source_class,memory_id);
CREATE INDEX memory_meta_purge ON memory_meta(purge_after,memory_id);
CREATE INDEX memory_verified_time ON memories(layer,verified_at,confidence,id);
CREATE INDEX memory_source_time ON memories(source,created_at,id);
CREATE INDEX memory_relation_right ON memory_relations(right_id,kind);
"""

# Optional v3 derivative. Keep complete statements (triggers contain ';') so
# callers can execute every DDL statement inside their own transaction.
LEXICAL_PROFILE = "phase8-lexical-nfc-casefold-v1"
LEXICAL_TOKENIZER = "unicode61 remove_diacritics 0"
FTS_SCHEMA = (
    "CREATE TABLE memory_fts_docs("
    "memory_id TEXT PRIMARY KEY REFERENCES memories(id) ON DELETE CASCADE,"
    "key_text TEXT NOT NULL, content_text TEXT NOT NULL)",
    "CREATE VIRTUAL TABLE memory_fts USING fts5("
    "key_text,content_text,content='memory_fts_docs',content_rowid='rowid',"
    "tokenize='unicode61 remove_diacritics 0')",
    "CREATE TRIGGER memory_fts_ai AFTER INSERT ON memory_fts_docs BEGIN "
    "INSERT INTO memory_fts(rowid,key_text,content_text) "
    "VALUES (new.rowid,new.key_text,new.content_text); END",
    "CREATE TRIGGER memory_fts_ad AFTER DELETE ON memory_fts_docs BEGIN "
    "INSERT INTO memory_fts(memory_fts,rowid,key_text,content_text) "
    "VALUES ('delete',old.rowid,old.key_text,old.content_text); END",
    "CREATE TRIGGER memory_fts_au AFTER UPDATE ON memory_fts_docs BEGIN "
    "INSERT INTO memory_fts(memory_fts,rowid,key_text,content_text) "
    "VALUES ('delete',old.rowid,old.key_text,old.content_text); "
    "INSERT INTO memory_fts(rowid,key_text,content_text) "
    "VALUES (new.rowid,new.key_text,new.content_text); END",
    "CREATE TABLE memory_index_state("
    "id INTEGER PRIMARY KEY CHECK(id=1),profile TEXT NOT NULL,"
    "indexed_generation INTEGER NOT NULL CHECK(indexed_generation>=0))",
)


def _lexical_normalize(text: str) -> str:
    return unicodedata.normalize("NFC", unicodedata.normalize("NFC", text).casefold())


def _index_enabled(conn: sqlite3.Connection) -> bool:
    # Never cache this: another connection may enable/disable the derivative.
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='memory_index_state'"
    ).fetchone() is not None


def _sync_index_rows(conn: sqlite3.Connection, ids: tuple[str, ...]) -> None:
    """Called under the owner's transaction, after canonical/meta changes."""
    if not _index_enabled(conn):
        return
    for memory_id in ids:
        row = conn.execute(
            "SELECT m.key,m.content FROM memories m JOIN memory_meta meta "
            "ON meta.memory_id=m.id WHERE m.id=? AND meta.state='active'",
            (memory_id,),
        ).fetchone()
        if row is None:
            conn.execute("DELETE FROM memory_fts_docs WHERE memory_id=?", (memory_id,))
        else:
            conn.execute(
                "INSERT INTO memory_fts_docs(memory_id,key_text,content_text) VALUES (?,?,?) "
                "ON CONFLICT(memory_id) DO UPDATE SET "
                "key_text=excluded.key_text,content_text=excluded.content_text",
                (memory_id, _lexical_normalize(row[0]), _lexical_normalize(row[1])),
            )


def _advance_memory_generation(conn: sqlite3.Connection) -> None:
    # A known-stale derivative must remain stale until an explicit rebuild.
    if _index_enabled(conn):
        conn.execute(
            "UPDATE memory_index_state SET indexed_generation=indexed_generation+1 "
            "WHERE id=1 AND indexed_generation="
            "(SELECT generation FROM memory_collection WHERE id=1)"
        )
    conn.execute("UPDATE memory_collection SET generation=generation+1 WHERE id=1")


def _exact_digest(text: str) -> str:
    # Equivalent to memory_service.content_digest's hash, without its ingress
    # validation: migration preserves even legacy raw-SQL text. Importing the
    # service here would introduce a cycle (the service imports Layer).
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _insert_meta(conn: sqlite3.Connection, item: Memory, state: str = "active") -> None:
    conn.execute(
        "INSERT INTO memory_meta(memory_id,content_digest,revision,state,source_class,"
        "policy_version,purge_after,review_due_at,deleted_at,conflict_pending) "
        "VALUES (?,?,0,?,?,?,?,NULL,NULL,0)",
        (item.id, _exact_digest(item.content), state, LEGACY_SOURCE_CLASS,
         LEGACY_POLICY_VERSION, item.expires_at),
    )


def _insert_legacy_assessment(conn: sqlite3.Connection, item: Memory) -> None:
    conn.execute(
        "INSERT INTO memory_assessments(memory_id,content_digest,principal_id,"
        "author_principal_id,evidence_digest,evidence_kind,principal_binding,"
        "verifier_profile,assessed_at) VALUES (?,?,?,?,?,'legacy','legacy_unbound',NULL,?)",
        (item.id, _exact_digest(item.content), item.verifier, item.author,
         _exact_digest(item.evidence), item.verified_at),
    )


@dataclass(frozen=True)
class Memory:
    id: str
    layer: Layer
    key: str
    content: str
    author: str
    source: str
    created_at: float
    expires_at: float | None
    verifier: str | None
    evidence: str | None
    verified_at: float | None
    confidence: float
    parent_id: str | None

    @property
    def verified(self) -> bool:
        return _independent(self.author, self.verifier)


@dataclass(frozen=True)
class Match:
    memory: Memory
    score: float


class MemoryConflict(ValueError):
    def __init__(self, existing: Memory) -> None:
        self.existing = existing
        super().__init__(f"conflict with memory {existing.id}")


def _text(value: str, limit: int = 512) -> str:
    if (
        not isinstance(value, str)
        or len(value) > limit
        or not value.strip()
        or "\0" in value
        or len(value.encode()) > limit
    ):
        raise ValueError(f"expected nonblank text up to {limit} UTF-8 bytes")
    return value


def _identity(value: str) -> str:
    normalized = unicodedata.normalize("NFC", _text(value)).casefold()
    return _text(unicodedata.normalize("NFC", " ".join(normalized.split())))


def _independent(author: str, verifier: str | None) -> bool:
    # Canonically equivalent and case-fold-equivalent identities are the same.
    return verifier is not None and unicodedata.normalize(
        "NFC", author.casefold()
    ) != unicodedata.normalize("NFC", verifier.casefold())


def _expiry(now: float, ttl: float) -> float:
    if type(ttl) not in (int, float) or not 0 < ttl <= sys.float_info.max:
        raise ValueError("expected finite positive TTL")
    end = now + ttl
    if not math.isfinite(end) or end <= now:
        raise ValueError("invalid expiry")
    return end


def _memory(row: sqlite3.Row) -> Memory:
    values = dict(row)
    values["layer"] = Layer(values["layer"])
    return Memory(**values)


def _terms(text: str) -> set[str]:
    return set(re.findall(r"\w+", text.casefold()))


class SqliteMemoryStore:
    """Owned by SqliteTaskRepository. All mutations serialize across connections."""

    def __init__(self, connection: sqlite3.Connection, lock: threading.Lock) -> None:
        self._conn = connection
        self._lock = lock

    def _is_v3(self) -> bool:
        # Probe inside the caller's lock/transaction, so another repository's
        # explicit migration is also observed by an already-open store.
        return self._conn.execute("PRAGMA user_version").fetchone()[0] == 3

    def _advance_generation(self) -> None:
        _advance_memory_generation(self._conn)

    @contextmanager
    def _write(self) -> Iterator[float]:
        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            yield time.time()

    def _get(self, memory_id: str, now: float) -> Memory:
        visibility = (
            " AND EXISTS (SELECT 1 FROM memory_meta WHERE memory_id=memories.id AND state='active')"
            if self._is_v3() else ""
        )
        row = self._conn.execute(
            "SELECT * FROM memories WHERE id=? AND (expires_at IS NULL OR expires_at>?)" + visibility,
            (memory_id, now),
        ).fetchone()
        if row is None:
            raise KeyError(memory_id)
        return _memory(row)

    def get(self, memory_id: str) -> Memory:
        with self._lock:
            return self._get(memory_id, time.time())

    def _active(
        self, scope: str, params: tuple[str, ...], now: float
    ) -> sqlite3.Cursor:
        # Disjoint ranges let SQLite seek past expired history in one snapshot.
        if self._is_v3():
            scope += (" AND EXISTS (SELECT 1 FROM memory_meta "
                      "WHERE memory_id=memories.id AND state='active')")
        select = f"SELECT * FROM memories WHERE {scope} AND expires_at"
        return self._conn.execute(
            f"{select} IS NULL UNION ALL {select}>?", (*params, *params, now)
        )

    def _insert(self, item: Memory, *, require_attribution: bool = False) -> Memory:
        row = self._active(
            "layer=? AND key=?",
            (item.layer.value, item.key),
            item.created_at,
        ).fetchone()
        if row is not None:
            existing = _memory(row)
            if existing.layer is not Layer.WORKING and not existing.verified:
                raise MemoryConflict(existing)
            if existing.content != item.content or (
                require_attribution
                and (existing.author, existing.source) != (item.author, item.source)
            ):
                raise MemoryConflict(existing)
            return existing
        self._conn.execute(
            "INSERT INTO memories(id,layer,key,content,author,source,created_at,"
            "expires_at,verifier,evidence,verified_at,confidence,parent_id) VALUES "
            "(:id,:layer,:key,:content,:author,:source,:created_at,:expires_at,"
            ":verifier,:evidence,:verified_at,:confidence,:parent_id)",
            vars(item),
        )
        if self._is_v3():
            _insert_meta(self._conn, item)
            if item.parent_id is not None:
                copied = self._conn.execute(
                    "INSERT INTO memory_assessments SELECT ?,content_digest,principal_id,"
                    "author_principal_id,evidence_digest,evidence_kind,principal_binding,"
                    "verifier_profile,assessed_at FROM memory_assessments WHERE memory_id=?",
                    (item.id, item.parent_id),
                )
                if copied.rowcount != 1:
                    raise ValueError("promotion requires a parent assessment")
            _sync_index_rows(self._conn, (item.id,))
            self._advance_generation()
        return item

    def remember(
        self,
        key: str,
        content: str,
        *,
        author: str,
        source: str,
        ttl: float = 3600,
        require_attribution: bool = False,
    ) -> Memory:
        """Stage one immutable proposal. Replays retain original provenance and TTL."""
        with self._write() as now:
            return self._insert(
                Memory(
                    id=uuid.uuid4().hex,
                    layer=Layer.WORKING,
                    key=_identity(key),
                    content=_text(content, MAX_TEXT_BYTES),
                    author=_identity(author),
                    source=_text(source),
                    created_at=now,
                    expires_at=_expiry(now, ttl),
                    verifier=None,
                    evidence=None,
                    verified_at=None,
                    confidence=0.0,
                    parent_id=None,
                ),
                require_attribution=require_attribution,
            )

    def verify(
        self, memory_id: str, *, verifier: str, evidence: str, confidence: float
    ) -> Memory:
        """Record a trusted caller's independent assessment of the exact proposal."""
        verifier = _identity(verifier)
        _text(evidence, 4096)
        if type(confidence) not in (int, float) or not 0 < confidence <= 1:
            raise ValueError("confidence must be positive and at most 1")
        with self._write() as now:
            item = self._get(memory_id, now)
            if (
                item.layer is not Layer.WORKING
                or item.verifier is not None
                or not _independent(item.author, verifier)
            ):
                raise ValueError(
                    "requires an unverified proposal and independent verifier"
                )
            self._conn.execute(
                "UPDATE memories SET verifier=?, evidence=?, verified_at=?, confidence=? WHERE id=?",
                (verifier, evidence, now, confidence, item.id),
            )
            verified = self._get(item.id, now)
            if self._is_v3():
                _insert_legacy_assessment(self._conn, verified)
                self._advance_generation()
            return verified

    def promote(
        self, memory_id: str, layer: Layer, *, ttl: float | None = None
    ) -> Memory:
        """Copy a verified working record into a long-term layer."""
        layer = Layer(layer)
        if layer is Layer.WORKING:
            raise ValueError("expected long-term destination")
        with self._write() as now:
            item = self._get(memory_id, now)
            if item.layer is not Layer.WORKING or not item.verified:
                raise ValueError("promotion requires verified working memory")
            return self._insert(
                replace(
                    item,
                    id=uuid.uuid4().hex,
                    layer=layer,
                    created_at=now,
                    expires_at=None if ttl is None else _expiry(now, ttl),
                    parent_id=item.id,
                )
            )

    def search(
        self, query: str, *, layer: Layer | None = None, limit: int = 10
    ) -> list[Match]:
        """Search long-term memory by default. Working memory requires opt-in."""
        terms = _terms(_text(query, 4096))
        if type(limit) is not int or limit <= 0:
            raise ValueError("expected positive integer limit")
        scope = (
            "layer IN ('episodic','semantic','procedural')"
            if layer is None
            else "layer=?"
        )
        params = () if layer is None else (Layer(layer).value,)
        if not terms:
            return []
        with self._lock:
            rows = self._active(scope, params, time.time())
            # Compare confidence separately so rounding cannot erase a tie-break.
            best = nsmallest(
                limit,
                self._matches(rows, terms),
                key=lambda hit: (
                    -hit[0],
                    -hit[1]["confidence"],
                    -hit[1]["created_at"],
                    hit[1]["id"],
                ),
            )
            return [
                Match(_memory(row), hits + row["confidence"] / 2) for hits, row in best
            ]

    @staticmethod
    def _matches(
        rows: sqlite3.Cursor, terms: set[str]
    ) -> Iterator[tuple[int, sqlite3.Row]]:
        for row in rows:
            if row["layer"] != "working" and not _independent(
                row["author"], row["verifier"]
            ):
                continue
            hits = 2 * len(terms & _terms(row["key"])) + len(
                terms & _terms(row["content"])
            )
            if hits:
                yield hits, row
