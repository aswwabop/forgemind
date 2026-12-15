"""Explicit, evidence-gated memory on the repository's SQLite connection."""

from __future__ import annotations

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
    return _text(" ".join(_text(value).casefold().split()))


def _independent(author: str, verifier: str | None) -> bool:
    # Compare case-folded identifiers without changing persisted keys.
    return verifier is not None and unicodedata.normalize(
        "NFC", author
    ) != unicodedata.normalize("NFC", verifier)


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

    @contextmanager
    def _write(self) -> Iterator[float]:
        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            yield time.time()

    def _get(self, memory_id: str, now: float) -> Memory:
        row = self._conn.execute(
            "SELECT * FROM memories WHERE id=? AND (expires_at IS NULL OR expires_at>?)",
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
            return self._get(item.id, now)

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
