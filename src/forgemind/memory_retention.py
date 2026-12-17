"""Phase 8.7 retention/privacy hardening on top of the 8.2 deletion core.

Host-owned operational layer: source retention policies, safe export,
untrusted import staging, backup inventory, best-effort compaction and
payload-free operational receipts. No schema change, no background timer,
no entry-point integration; the host authorizes and schedules every call.

Nothing here claims forensic erasure. SQLite DELETE, secure_delete,
checkpointing and VACUUM are best-effort file hygiene: old WAL frames,
backups, filesystem snapshots and SSD wear leveling are outside their
reach, so every receipt carries ``external_copies_possible=True`` and
``forensic_erasure_claimed=False``.
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Iterator

from .core.models import MAX_TEXT_BYTES
from .memory import Layer, MemoryConflict, _advance_memory_generation, _sync_index_rows
from .memory_service import (
    Clock, DeletionReceipt, MemoryAuthorizationError, MemoryDeletionCore,
    MemoryInputError, MemoryStateConflict, SensitiveMemoryError, SystemClock,
    UnsupportedMemorySchema, _number, _text, assert_no_known_secret,
)

if TYPE_CHECKING:
    from .storage.sqlite import SqliteTaskRepository

__all__ = [
    "DAY", "RetentionPolicy", "RetentionStamp", "OverdueReport",
    "ExportRecord", "ExportBundle", "ImportOutcome", "ImportReceipt",
    "BackupCopy", "BackupInventory", "BackupReport",
    "OperationalReceipt", "CompactionReceipt", "DeletionReceiptRecord",
    "ReplayReceipt", "MemoryRetentionManager", "BACKUP_CATEGORIES",
]

DAY = 86400.0
_TOMBSTONE_SECONDS = DAY
_MAX_BATCH = 1000
_LABEL = re.compile(r"[a-z][a-z0-9_./-]{0,127}\Z")

BACKUP_CATEGORIES = (
    "managed_backup", "exported_report", "task_history", "shell_history",
    "model_call_log", "third_party_backup", "filesystem_snapshot",
    "other_declared",
)

_COUNT_KEYS = frozenset({
    "staged", "existing", "conflict", "rejected", "exported",
    "skipped_sensitive", "excluded_expired", "excluded_nonactive",
    "purged", "remaining_due", "pruned_receipts", "receipts_applied",
    "resurrected_erased", "retombstoned", "already_absent", "overdue",
    "backups_overdue", "sentinel_hits", "batches", "erased", "tombstoned",
})


def _label(value: object, name: str) -> str:
    if not isinstance(value, str) or _LABEL.fullmatch(value) is None:
        raise MemoryInputError(f"invalid {name}")
    assert_no_known_secret(value, field=name.replace(" ", "_"))
    return value


def _count(value: object, name: str) -> int:
    if type(value) is not int or value < 0:
        raise MemoryInputError(f"invalid {name}")
    return value


@dataclass(frozen=True)
class RetentionPolicy:
    """Host retention defaults (design section 6); policy, not model choice.

    Source-class caps may only shorten a layer TTL, never extend it. Host
    exemption (indefinite) is available to long-term layers only; working
    memory always keeps a positive TTL. Reads never renew any deadline.
    """

    policy_version: str = "phase8-retention-v1"
    working_ttl: float = 3600.0
    episodic_ttl: float = 90 * DAY
    semantic_ttl: float = 365 * DAY
    semantic_review: float = 180 * DAY
    procedural_ttl: float = 180 * DAY
    procedural_review: float = 90 * DAY
    feedback_ttl: float = 30 * DAY
    receipt_retention: float = 30 * DAY
    backup_retention: float = 7 * DAY
    source_caps: tuple[tuple[str, float], ...] = ()
    exempt_source_classes: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _label(self.policy_version, "policy version")
        for name in ("working_ttl", "episodic_ttl", "semantic_ttl",
                     "semantic_review", "procedural_ttl", "procedural_review",
                     "feedback_ttl", "receipt_retention", "backup_retention"):
            object.__setattr__(self, name, _number(getattr(self, name), name, positive=True))
        if self.semantic_review > self.semantic_ttl or self.procedural_review > self.procedural_ttl:
            raise MemoryInputError("review due must not exceed layer ttl")
        caps = []
        seen = set()
        for entry in self.source_caps:
            if not isinstance(entry, (tuple, list)) or len(entry) != 2:
                raise MemoryInputError("invalid source cap")
            source_class = _label(entry[0], "source class")
            cap = _number(entry[1], "source cap", positive=True)
            if source_class in seen:
                raise MemoryInputError("duplicate source cap")
            seen.add(source_class)
            caps.append((source_class, cap))
        object.__setattr__(self, "source_caps", tuple(caps))
        exempt = tuple(_label(v, "source class") for v in self.exempt_source_classes)
        if len(set(exempt)) != len(exempt) or seen & set(exempt):
            raise MemoryInputError("source class cannot be both capped and exempt")
        object.__setattr__(self, "exempt_source_classes", exempt)

    def layer_ttl(self, layer: Layer) -> float:
        return {
            Layer.WORKING: self.working_ttl, Layer.EPISODIC: self.episodic_ttl,
            Layer.SEMANTIC: self.semantic_ttl, Layer.PROCEDURAL: self.procedural_ttl,
        }[Layer(layer)]

    def deadline(self, layer: Layer, source_class: str, created_at: float,
                 ) -> tuple[float | None, float | None]:
        """(expires_at, review_due_at) from insertion/promotion time."""
        layer = Layer(layer)
        _label(source_class, "source class")
        created = _number(created_at, "created at", minimum=0)
        if layer is not Layer.WORKING and source_class in self.exempt_source_classes:
            return None, None
        ttl = self.layer_ttl(layer)
        cap = dict(self.source_caps).get(source_class)
        if cap is not None:
            ttl = min(ttl, cap)  # shorten only, never extend
        review = {Layer.SEMANTIC: self.semantic_review,
                  Layer.PROCEDURAL: self.procedural_review}.get(layer)
        review_due = None if review is None else created + min(review, ttl)
        return created + ttl, review_due


@dataclass(frozen=True)
class RetentionStamp:
    memory_id: str
    source_class: str
    policy_version: str
    expires_at: float | None
    review_due_at: float | None
    indefinite: bool


@dataclass(frozen=True)
class OverdueReport:
    """Counts only, no text: what an offline host owes after restart."""

    expired_not_purged: int
    tombstone_purge_due: int
    review_due: int
    indefinite: int
    receipts_past_retention: int
    oldest_receipt_at: float | None
    generation: int

    @property
    def overdue_total(self) -> int:
        return self.expired_not_purged + self.tombstone_purge_due


@dataclass(frozen=True)
class ExportRecord:
    memory_id: str
    layer: str
    key: str
    content: str
    author: str
    source: str
    created_at: float
    expires_at: float | None
    confidence: float
    parent_id: str | None
    source_class: str
    policy_version: str
    review_due_at: float | None
    evidence_ref: str | None  # assessment evidence digest, never raw by default
    evidence: str | None = None  # raw only under explicit host export policy


@dataclass(frozen=True)
class ExportBundle:
    exported_at: float
    records: tuple[ExportRecord, ...]
    manifest: Mapping[str, object]
    external_copies_possible: bool = field(default=True, init=False)
    forensic_erasure_claimed: bool = field(default=False, init=False)


@dataclass(frozen=True)
class ImportOutcome:
    index: int
    status: str  # staged | existing | conflict | rejected
    memory_id: str | None
    error_code: str | None


@dataclass(frozen=True)
class ImportReceipt:
    outcomes: tuple[ImportOutcome, ...]
    staged: int
    existing: int
    conflict: int
    rejected: int
    trusted: bool = field(default=False, init=False)


@dataclass(frozen=True)
class BackupCopy:
    """One host-declared copy; undeclared copies cannot be discovered."""

    label: str
    category: str
    created_at: float
    retain_until: float
    managed: bool = False

    def __post_init__(self) -> None:
        _label(self.label, "backup label")
        if self.category not in BACKUP_CATEGORIES:
            raise MemoryInputError("invalid backup category")
        object.__setattr__(self, "created_at", _number(self.created_at, "created at", minimum=0))
        object.__setattr__(self, "retain_until", _number(self.retain_until, "retain until", minimum=0))
        if self.retain_until < self.created_at or type(self.managed) is not bool:
            raise MemoryInputError("invalid backup copy")


@dataclass(frozen=True)
class BackupReport:
    total: int
    overdue: tuple[tuple[str, str, float], ...]  # label, category, overdue_by seconds
    oldest_created_at: float | None
    categories: tuple[str, ...]
    external_copies_possible: bool = field(default=True, init=False)


class BackupInventory:
    """Host-declared inventory of copies outside (or beside) the live DB."""

    def __init__(self, policy: RetentionPolicy | None = None) -> None:
        self._policy = RetentionPolicy() if policy is None else policy
        self._copies: dict[str, BackupCopy] = {}

    def declare(self, label: str, category: str, created_at: float, *,
                retain_until: float | None = None, managed: bool = False) -> BackupCopy:
        if retain_until is None:
            retain_until = _number(created_at, "created at", minimum=0) + self._policy.backup_retention
        copy = BackupCopy(label, category, created_at, retain_until, managed)
        if copy.label in self._copies:
            raise MemoryInputError("duplicate backup label")
        self._copies[copy.label] = copy
        return copy

    def remove(self, label: str) -> None:
        if self._copies.pop(label, None) is None:
            raise KeyError("unknown backup label")

    @property
    def copies(self) -> tuple[BackupCopy, ...]:
        return tuple(self._copies[k] for k in sorted(self._copies))

    @property
    def oldest_created_at(self) -> float | None:
        return min((c.created_at for c in self._copies.values()), default=None)

    def report(self, now: float) -> BackupReport:
        moment = _number(now, "now", minimum=0)
        overdue = tuple(sorted(
            (c.label, c.category, moment - c.retain_until)
            for c in self._copies.values() if c.retain_until < moment
        ))
        return BackupReport(
            len(self._copies), overdue, self.oldest_created_at,
            tuple(sorted({c.category for c in self._copies.values()})),
        )


@dataclass(frozen=True)
class OperationalReceipt:
    """Allowlisted operational metadata only: no payload, digest, source,
    author, evidence or memory id can be represented in this type."""

    operation: str
    status: str
    started_at: float
    finished_at: float
    generation: int
    counts: tuple[tuple[str, int], ...] = ()
    external_copies_possible: bool = field(default=True, init=False)
    forensic_erasure_claimed: bool = field(default=False, init=False)

    def __post_init__(self) -> None:
        if self.operation not in ("delete", "sweep", "catch_up", "export",
                                  "import", "compact", "replay", "prune_receipts",
                                  "stamp_retention", "sentinel_scan"):
            raise MemoryInputError("invalid operation")
        if self.status not in ("complete", "pending", "failed", "partial"):
            raise MemoryInputError("invalid status")
        _number(self.started_at, "started at", minimum=0)
        _number(self.finished_at, "finished at", minimum=0)
        if self.finished_at < self.started_at or type(self.generation) is not int or self.generation < 0:
            raise MemoryInputError("invalid operational receipt")
        counts = []
        for entry in self.counts:
            if not isinstance(entry, (tuple, list)) or len(entry) != 2 or entry[0] not in _COUNT_KEYS:
                raise MemoryInputError("invalid count key")
            counts.append((entry[0], _count(entry[1], "count")))
        if len({k for k, _ in counts}) != len(counts):
            raise MemoryInputError("duplicate count key")
        object.__setattr__(self, "counts", tuple(sorted(counts)))

    def to_dict(self) -> dict[str, object]:
        return {
            "operation": self.operation, "status": self.status,
            "started_at": self.started_at, "finished_at": self.finished_at,
            "generation": self.generation, "counts": dict(self.counts),
            "external_copies_possible": True, "forensic_erasure_claimed": False,
        }


@dataclass(frozen=True)
class CompactionReceipt:
    status: str  # complete | pending_reader_blocked | failed
    started_at: float
    finished_at: float
    checkpoint_busy: int
    checkpoint_log: int
    checkpointed: int
    vacuumed: bool
    integrity_ok: bool | None
    page_count_before: int
    page_count_after: int
    freelist_before: int
    freelist_after: int
    secure_delete_enabled: bool
    error_code: str | None = None
    external_copies_possible: bool = field(default=True, init=False)
    forensic_erasure_claimed: bool = field(default=False, init=False)


@dataclass(frozen=True)
class DeletionReceiptRecord:
    """Safe receipt stream kept outside any backup it may need to repair."""

    request_id: str
    memory_ids: tuple[str, ...]
    mode: str
    deleted_at: float
    purge_completed_at: float | None
    generation: int

    def __post_init__(self) -> None:
        _text(self.request_id, "request id")
        ids = tuple(self.memory_ids)
        if not ids or len(set(ids)) != len(ids) or len(ids) > _MAX_BATCH:
            raise MemoryInputError("invalid receipt memory ids")
        for memory_id in ids:
            _text(memory_id, "memory id")
        object.__setattr__(self, "memory_ids", tuple(sorted(ids)))
        if self.mode not in ("tombstone", "erase"):
            raise MemoryInputError("invalid deletion mode")
        _number(self.deleted_at, "deleted at", minimum=0)
        if self.purge_completed_at is not None:
            _number(self.purge_completed_at, "purge completed at", minimum=0)
        if type(self.generation) is not int or self.generation < 0:
            raise MemoryInputError("invalid generation")

    @classmethod
    def from_receipt(cls, receipt: DeletionReceipt) -> "DeletionReceiptRecord":
        return cls(receipt.request_id, receipt.memory_ids, receipt.mode,
                   receipt.deleted_at, receipt.purge_completed_at, receipt.generation)


@dataclass(frozen=True)
class ReplayReceipt:
    receipts_applied: int
    resurrected_erased: int
    retombstoned: int
    already_absent: int
    generation: int
    external_copies_possible: bool = field(default=True, init=False)
    forensic_erasure_claimed: bool = field(default=False, init=False)


class MemoryRetentionManager:
    """Bound to one repository connection/lock, like MemoryDeletionCore.

    Construction binds scope, not authorization. The host must authorize
    export/import/compaction/replay calls and schedule catch-up itself.
    """

    def __init__(self, repository: "SqliteTaskRepository", *,
                 policy: RetentionPolicy | None = None,
                 clock: Clock | None = None,
                 inventory: BackupInventory | None = None) -> None:
        self._repo = repository
        self._conn = repository._conn
        self._lock = repository._lock
        self._policy = RetentionPolicy() if policy is None else policy
        self._clock = SystemClock() if clock is None else clock
        self._inventory = BackupInventory(self._policy) if inventory is None else inventory
        self._core = MemoryDeletionCore(repository, clock=self._clock)

    @property
    def policy(self) -> RetentionPolicy:
        return self._policy

    @property
    def inventory(self) -> BackupInventory:
        return self._inventory

    @contextmanager
    def _transaction(self, *, write: bool) -> Iterator[None]:
        with self._lock:
            if self._conn.execute("PRAGMA user_version").fetchone()[0] != 3:
                raise UnsupportedMemorySchema("retention requires schema version 3")
            if write and self._repo._read_only:
                raise MemoryAuthorizationError("retention requires a writable repository")
            if self._conn.in_transaction:
                raise MemoryStateConflict("retention requires no active transaction")
            if write and not self._conn.execute("PRAGMA foreign_keys").fetchone()[0]:
                raise MemoryStateConflict("memory ownership enforcement is disabled")
            with self._conn:
                self._conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                if self._conn.execute("PRAGMA user_version").fetchone()[0] != 3:
                    raise UnsupportedMemorySchema("retention requires schema version 3")
                yield

    def _generation(self) -> int:
        row = self._conn.execute("SELECT generation FROM memory_collection WHERE id=1").fetchone()
        if row is None:
            raise MemoryStateConflict("missing memory collection state")
        return row[0]

    def _now(self) -> float:
        return _number(self._clock.wall(), "time", minimum=0)

    # -- source policies -------------------------------------------------

    def stamp_retention(self, memory_id: str, source_class: str) -> RetentionStamp:
        """Apply the host policy to one live row from its creation time.

        An earlier existing expiry is never extended; exemption clears the
        expiry only for a host-declared exempt source class. Tombstoned
        rows keep their deletion schedule and cannot be re-stamped.
        """
        _text(memory_id, "memory id")
        _label(source_class, "source class")
        with self._transaction(write=True):
            row = self._conn.execute(
                "SELECT m.layer,m.created_at,m.expires_at,meta.state FROM memories m "
                "JOIN memory_meta meta ON meta.memory_id=m.id WHERE m.id=?", (memory_id,),
            ).fetchone()
            if row is None:
                raise KeyError("unknown memory id")
            if row["state"] == "tombstoned":
                raise MemoryStateConflict("tombstoned memory cannot be re-stamped")
            expires, review = self._policy.deadline(
                Layer(row["layer"]), source_class, row["created_at"])
            if expires is not None and row["expires_at"] is not None:
                expires = min(expires, row["expires_at"])
            self._conn.execute("UPDATE memories SET expires_at=? WHERE id=?",
                               (expires, memory_id))
            self._conn.execute(
                "UPDATE memory_meta SET source_class=?,policy_version=?,purge_after=?,"
                "review_due_at=? WHERE memory_id=?",
                (source_class, self._policy.policy_version, expires, review, memory_id))
            _advance_memory_generation(self._conn)
            return RetentionStamp(memory_id, source_class, self._policy.policy_version,
                                  expires, review, expires is None)

    # -- overdue / catch-up / receipt pruning ----------------------------

    def overdue_report(self) -> OverdueReport:
        now = self._now()
        with self._transaction(write=False):
            one = lambda sql, p=(): self._conn.execute(sql, p).fetchone()[0]
            return OverdueReport(
                expired_not_purged=one(
                    "SELECT count(*) FROM memories m JOIN memory_meta meta "
                    "ON meta.memory_id=m.id WHERE meta.state<>'tombstoned' "
                    "AND m.expires_at IS NOT NULL AND m.expires_at<=?", (now,)),
                tombstone_purge_due=one(
                    "SELECT count(*) FROM memory_meta WHERE state='tombstoned' "
                    "AND purge_after IS NOT NULL AND purge_after<=?", (now,)),
                review_due=one(
                    "SELECT count(*) FROM memory_meta WHERE state='active' "
                    "AND review_due_at IS NOT NULL AND review_due_at<=?", (now,)),
                indefinite=one(
                    "SELECT count(*) FROM memories WHERE expires_at IS NULL"),
                receipts_past_retention=one(
                    "SELECT count(*) FROM memory_deletions WHERE deleted_at<?",
                    (now - self._policy.receipt_retention,)),
                oldest_receipt_at=one("SELECT min(deleted_at) FROM memory_deletions"),
                generation=self._generation(),
            )

    def catch_up(self, *, max_batches: int = 10, max_rows: int = 100,
                 max_ms: float = 50) -> OperationalReceipt:
        """Bounded startup/daily catch-up; each batch releases locks."""
        if type(max_batches) is not int or not 1 <= max_batches <= 1000:
            raise MemoryInputError("invalid batch limit")
        started = self._now()
        purged = batches = remaining = 0
        for _ in range(max_batches):
            sweep = self._core.sweep(max_rows=max_rows, max_ms=max_ms)
            batches += 1
            purged += len(sweep.purged_ids)
            remaining = sweep.remaining_due
            if not sweep.purged_ids or remaining == 0:
                break
        with self._transaction(write=False):
            generation = self._generation()
        return OperationalReceipt(
            "catch_up", "complete" if remaining == 0 else "pending",
            started, self._now(), generation,
            (("batches", batches), ("purged", purged), ("remaining_due", remaining)))

    def prune_receipts(self) -> OperationalReceipt:
        """Drop receipts past retention, but never while a declared backup
        older than the cutoff could still be restored and need replay."""
        started = self._now()
        cutoff = started - self._policy.receipt_retention
        oldest_backup = self._inventory.oldest_created_at
        if oldest_backup is not None and oldest_backup < cutoff:
            raise MemoryStateConflict(
                "declared backup predates receipt cutoff; receipts must outlast it")
        with self._transaction(write=True):
            cursor = self._conn.execute(
                "DELETE FROM memory_deletions WHERE deleted_at<? "
                "AND memory_id NOT IN (SELECT id FROM memories)", (cutoff,))
            pruned = cursor.rowcount
            generation = self._generation()
        return OperationalReceipt("prune_receipts", "complete", started, self._now(),
                                  generation, (("pruned_receipts", pruned),))

    # -- export / import ---------------------------------------------------

    def export_memories(self, *, include_raw_evidence: bool = False,
                        limit: int = 1000) -> ExportBundle:
        """Authorized active, unexpired records only; never tombstones.

        Evidence is a digest reference unless the host explicitly enables
        raw evidence. Rows matching known-secret patterns are skipped and
        counted, never echoed.
        """
        if type(include_raw_evidence) is not bool:
            raise MemoryInputError("invalid raw evidence flag")
        if type(limit) is not int or not 1 <= limit <= 10000:
            raise MemoryInputError("invalid export limit")
        now = self._now()
        with self._transaction(write=False):
            rows = self._conn.execute(
                "SELECT m.*,meta.source_class,meta.policy_version,meta.review_due_at,"
                "a.evidence_digest FROM memories m JOIN memory_meta meta "
                "ON meta.memory_id=m.id LEFT JOIN memory_assessments a "
                "ON a.memory_id=m.id WHERE meta.state='active' "
                "AND (m.expires_at IS NULL OR m.expires_at>?) ORDER BY m.id LIMIT ?",
                (now, limit + 1)).fetchall()
            excluded_expired = self._conn.execute(
                "SELECT count(*) FROM memories m JOIN memory_meta meta "
                "ON meta.memory_id=m.id WHERE meta.state='active' "
                "AND m.expires_at IS NOT NULL AND m.expires_at<=?", (now,)).fetchone()[0]
            excluded_nonactive = self._conn.execute(
                "SELECT count(*) FROM memory_meta WHERE state<>'active'").fetchone()[0]
            deletion_counts = dict(self._conn.execute(
                "SELECT mode,count(*) FROM memory_deletions GROUP BY mode").fetchall())
            indefinite = self._conn.execute(
                "SELECT count(*) FROM memories WHERE expires_at IS NULL").fetchone()[0]
            generation = self._generation()
        truncated = len(rows) > limit
        records, skipped = [], 0
        for row in rows[:limit]:
            try:
                for field_name in ("key", "content", "author", "source"):
                    assert_no_known_secret(row[field_name], field=field_name)
                if include_raw_evidence and row["evidence"]:
                    assert_no_known_secret(row["evidence"], field="evidence")
            except SensitiveMemoryError:
                skipped += 1
                continue
            records.append(ExportRecord(
                row["id"], row["layer"], row["key"], row["content"], row["author"],
                row["source"], row["created_at"], row["expires_at"], row["confidence"],
                row["parent_id"], row["source_class"], row["policy_version"],
                row["review_due_at"], row["evidence_digest"],
                row["evidence"] if include_raw_evidence else None))
        manifest = {
            "policy_version": self._policy.policy_version,
            "generation": generation, "exported": len(records),
            "skipped_sensitive": skipped, "excluded_expired": excluded_expired,
            "excluded_nonactive": excluded_nonactive, "truncated": truncated,
            "indefinite": indefinite,
            "deletion_receipts_by_mode": deletion_counts,
            "raw_evidence_included": include_raw_evidence,
            "backup_categories": list(self._inventory.report(now).categories),
            "external_copies_possible": True, "forensic_erasure_claimed": False,
        }
        return ExportBundle(now, tuple(records), manifest)

    def stage_import(self, records: Sequence[Mapping[str, object]], *,
                     author: str, source_label: str) -> ImportReceipt:
        """Stage imports as untrusted working proposals for local review.

        Claimed layer/verified/verifier/confidence are ignored, never
        imported as fresh local trust. Known-secret patterns are rejected
        before staging; pattern scanning is not proof of safety.
        """
        _text(author, "author")
        _label(source_label, "source label")
        if not isinstance(records, Sequence) or isinstance(records, (str, bytes)):
            raise MemoryInputError("expected import record sequence")
        if len(records) > _MAX_BATCH:
            raise MemoryInputError("import exceeds 1000 records")
        ttl = self._policy.working_ttl
        cap = dict(self._policy.source_caps).get(source_label)
        if cap is not None:
            ttl = min(ttl, cap)
        outcomes = []
        for index, record in enumerate(records):
            outcome = self._stage_one(index, record, author, source_label, ttl)
            outcomes.append(outcome)
        tally = {s: sum(1 for o in outcomes if o.status == s)
                 for s in ("staged", "existing", "conflict", "rejected")}
        return ImportReceipt(tuple(outcomes), tally["staged"], tally["existing"],
                             tally["conflict"], tally["rejected"])

    def _stage_one(self, index: int, record: object, author: str,
                   source_label: str, ttl: float) -> ImportOutcome:
        try:
            if not isinstance(record, Mapping):
                raise MemoryInputError("invalid import record")
            key, content = record.get("key"), record.get("content")
            _text(key, "key")
            _text(content, "content", MAX_TEXT_BYTES)
            for value in record.values():
                if isinstance(value, str):
                    assert_no_known_secret(value, field="import")
            before = self._existing_id(key)
            item = self._repo.memory.remember(
                key, content, author=author, source=f"import:{source_label}", ttl=ttl)
            status = "existing" if before == item.id else "staged"
            return ImportOutcome(index, status, item.id, None)
        except SensitiveMemoryError:
            return ImportOutcome(index, "rejected", None, "sensitive_input")
        except MemoryConflict:
            return ImportOutcome(index, "conflict", None, "key_conflict")
        except (MemoryInputError, ValueError):
            return ImportOutcome(index, "rejected", None, "invalid_record")

    def _existing_id(self, key: str) -> str | None:
        from .memory import _identity
        with self._lock:
            row = self._conn.execute(
                "SELECT id FROM memories WHERE layer='working' AND key=?",
                (_identity(key),)).fetchone()
            return None if row is None else row[0]

    # -- deletion receipts: export + restore replay ------------------------

    def export_deletion_receipts(self) -> tuple[DeletionReceiptRecord, ...]:
        with self._transaction(write=False):
            rows = self._conn.execute(
                "SELECT request_id,memory_id,deleted_at,mode,reason_code,"
                "purge_completed_at FROM memory_deletions "
                "ORDER BY request_id,memory_id").fetchall()
        grouped: dict[str, list] = {}
        for row in rows:
            grouped.setdefault(row["request_id"], []).append(row)
        records = []
        for request_id in sorted(grouped):
            group = grouped[request_id]
            first = group[0]
            reason = first["reason_code"]
            generation = 0
            prefix = "host_request:generation:"
            if reason.startswith(prefix):
                try:
                    generation = int(reason[len(prefix):])
                except ValueError:
                    generation = 0
            records.append(DeletionReceiptRecord(
                request_id, tuple(r["memory_id"] for r in group), first["mode"],
                first["deleted_at"], first["purge_completed_at"], generation))
        return tuple(records)

    def replay_deletion_receipts(
            self, records: Sequence[DeletionReceiptRecord]) -> ReplayReceipt:
        """Re-apply receipts after restoring an older backup.

        Erase receipts (and tombstones whose purge time has passed) erase
        resurrected rows with full cascade; live tombstones are re-hidden.
        Idempotent: a second replay changes nothing. Receipt rows are
        restored too, upgrading tombstone to erase, never downgrading.
        """
        if not isinstance(records, Sequence) or isinstance(records, (str, bytes)):
            raise MemoryInputError("expected receipt sequence")
        for record in records:
            if not isinstance(record, DeletionReceiptRecord):
                raise MemoryInputError("expected deletion receipt records")
        now = self._now()
        erased = retombstoned = absent = 0
        with self._transaction(write=True):
            changed = False
            for record in records:
                purge_after = record.deleted_at + _TOMBSTONE_SECONDS
                for memory_id in record.memory_ids:
                    row = self._conn.execute(
                        "SELECT meta.state FROM memories m JOIN memory_meta meta "
                        "ON meta.memory_id=m.id WHERE m.id=?", (memory_id,)).fetchone()
                    if row is None:
                        absent += 1
                    elif record.mode == "erase" or purge_after <= now:
                        self._conn.execute("DELETE FROM memories WHERE id=?", (memory_id,))
                        erased += 1
                        changed = True
                    elif row["state"] != "tombstoned":
                        self._conn.execute(
                            "UPDATE memory_meta SET state='tombstoned',deleted_at=?,"
                            "purge_after=? WHERE memory_id=?",
                            (record.deleted_at, purge_after, memory_id))
                        _sync_index_rows(self._conn, (memory_id,))
                        retombstoned += 1
                        changed = True
                    completed = (record.purge_completed_at
                                 if record.mode == "erase" else None)
                    if record.mode == "erase" and completed is None:
                        completed = record.deleted_at
                    cursor = self._conn.execute(
                        "INSERT INTO memory_deletions VALUES (?,?,?,?,?,?) "
                        "ON CONFLICT(request_id,memory_id) DO UPDATE SET "
                        "mode=excluded.mode,deleted_at=excluded.deleted_at,"
                        "reason_code=excluded.reason_code,"
                        "purge_completed_at=excluded.purge_completed_at "
                        "WHERE memory_deletions.mode='tombstone' "
                        "AND excluded.mode='erase'",
                        (record.request_id, memory_id, record.deleted_at, record.mode,
                         f"host_request:generation:{record.generation}", completed))
                    changed = changed or cursor.rowcount > 0
            if changed:
                _advance_memory_generation(self._conn)
            generation = self._generation()
        return ReplayReceipt(len(records), erased, retombstoned, absent, generation)

    # -- sentinel verification ----------------------------------------------

    def sentinel_scan(self, sentinels: Sequence[str]) -> dict[str, int]:
        """Count live rows containing each sentinel, per table.

        Returns table -> hit rows only; sentinel text is never echoed.
        Covers canonical, sidecar, FTS docs/shadow and vector tables.
        Free pages/WAL remnants are compaction's concern, not live rows.
        """
        needles = []
        for sentinel in sentinels:
            _text(sentinel, "sentinel")
            needles.append(sentinel.casefold())
        if not needles or len(needles) > 100:
            raise MemoryInputError("expected 1..100 sentinels")
        hits: dict[str, int] = {}
        with self._transaction(write=False):
            tables = [r[0] for r in self._conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' "
                "AND name<>'sqlite_sequence' ORDER BY name")]
            for table in tables:
                count = 0
                for row in self._conn.execute(f'SELECT * FROM "{table}"'):
                    for value in tuple(row):
                        if isinstance(value, str):
                            haystack = value.casefold()
                        elif isinstance(value, (bytes, bytearray)):
                            haystack = bytes(value).decode("utf-8", "ignore").casefold()
                        else:
                            continue
                        if any(n in haystack for n in needles):
                            count += 1
                            break
                if count:
                    hits[table] = count
        return hits

    # -- compaction ----------------------------------------------------------

    def compact(self) -> CompactionReceipt:
        """Best-effort file compaction; pending when readers block the WAL.

        secure_delete=ON, wal_checkpoint(TRUNCATE), VACUUM (never inside a
        transaction), checkpoint again, integrity + FK check. A busy
        checkpoint yields ``pending_reader_blocked`` and no VACUUM claim.
        Live WAL/SHM files are never unlinked. Not forensic erasure.
        """
        started = self._now()
        with self._lock:
            if self._conn.execute("PRAGMA user_version").fetchone()[0] != 3:
                raise UnsupportedMemorySchema("compaction requires schema version 3")
            if self._repo._read_only:
                raise MemoryAuthorizationError("compaction requires a writable repository")
            if self._conn.in_transaction:
                raise MemoryStateConflict("compaction requires no active transaction")
            pages_before = self._conn.execute("PRAGMA page_count").fetchone()[0]
            free_before = self._conn.execute("PRAGMA freelist_count").fetchone()[0]
            self._conn.execute("PRAGMA secure_delete=ON")
            # FTS5 'delete' only tombstones index segments; deleted terms
            # stay in shadow tables until a merge. Optimize (in its own
            # transaction) so compaction actually drops erased terms.
            if self._conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' "
                    "AND name='memory_fts'").fetchone():
                with self._conn:
                    self._conn.execute(
                        "INSERT INTO memory_fts(memory_fts) VALUES('optimize')")
            secure = self._conn.execute("PRAGMA secure_delete").fetchone()[0] == 1
            busy, log, checkpointed = self._conn.execute(
                "PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
            if busy:
                return CompactionReceipt(
                    "pending_reader_blocked", started, self._now(), busy, log,
                    checkpointed, False, None, pages_before, pages_before,
                    free_before, free_before, secure, "wal_reader_blocked")
            try:
                self._conn.execute("VACUUM")
            except sqlite3.OperationalError:
                return CompactionReceipt(
                    "failed", started, self._now(), busy, log, checkpointed,
                    False, None, pages_before,
                    self._conn.execute("PRAGMA page_count").fetchone()[0],
                    free_before, self._conn.execute("PRAGMA freelist_count").fetchone()[0],
                    secure, "vacuum_blocked")
            busy, log, checkpointed = self._conn.execute(
                "PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
            integrity = self._conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            fk_clean = not self._conn.execute("PRAGMA foreign_key_check").fetchall()
            pages_after = self._conn.execute("PRAGMA page_count").fetchone()[0]
            free_after = self._conn.execute("PRAGMA freelist_count").fetchone()[0]
            if busy:
                status, error = "pending_reader_blocked", "wal_reader_blocked"
            elif not (integrity and fk_clean):
                status, error = "failed", "integrity_check_failed"
            else:
                status, error = "complete", None
            return CompactionReceipt(
                status, started, self._now(), busy, log, checkpointed, True,
                integrity and fk_clean, pages_before, pages_after,
                free_before, free_after, secure, error)

    # -- safe operational receipts -------------------------------------------

    def deletion_operational_receipt(self, receipt: DeletionReceipt) -> OperationalReceipt:
        """Counts-only log form of a deletion receipt (no ids or payload)."""
        if not isinstance(receipt, DeletionReceipt):
            raise MemoryInputError("expected deletion receipt")
        return OperationalReceipt(
            "delete", "complete", receipt.deleted_at, receipt.deleted_at,
            receipt.generation, (("erased" if receipt.mode == "erase" else "tombstoned",
                                  len(receipt.memory_ids)),))
