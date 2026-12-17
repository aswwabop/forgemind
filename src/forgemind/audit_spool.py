"""Phase 10-C contract layer: durable audit spool, watchdog lease logic,
unknown reconciliation, and revocation registry.

Contract layer only. This module persists bounded audit records in a
local sqlite spool with a hash chain and provides pure decision logic
for watchdog expiry, unknown tickets, and permission revocation. It
does not execute code, terminate processes, or prove isolation; a
``terminate``/``quarantine`` decision is an instruction for a future
runner, not an action taken here. See
docs/phase10-increment-10.3.md.

Trust boundary (design 3.7): the hash chain detects edits relative to
a trusted hash. Anyone who can rewrite the whole spool *and* replace
the externally kept checkpoint can forge a consistent chain; the
checkpoint only detects truncation/tampering if its copy lives
outside the spool's trust domain. Host root is out of scope.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sqlite3
import threading
from dataclasses import dataclass

from .sandbox_policy import AUDIT_REASON_CODES, AuditRecord, level_rank

__all__ = [
    "SPOOL_EVENT_CODES",
    "AuditSpool",
    "Checkpoint",
    "Lease",
    "LeaseDecision",
    "RevocationRegistry",
    "SpoolError",
    "SpoolEvent",
    "StoredRecord",
    "UnknownRegistry",
    "UnknownTicket",
    "VerificationResult",
    "evaluate_lease",
]

_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:@-]{0,127}")
_DIGEST_RE = re.compile(r"[0-9a-f]{64}")
_PLUGIN_ID_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}")
_VERSION_RE = re.compile(r"[0-9A-Za-z][0-9A-Za-z.+-]{0,63}")
GENESIS_HASH = "0" * 64
_FORMAT_VERSION = 1

SPOOL_EVENT_CODES = AUDIT_REASON_CODES | frozenset(
    {
        "emergency_terminated",
        "replay_refused",
        "revoked",
        "watchdog_terminate",
        "watchdog_quarantine",
        "reconciled_terminated",
        "reconciled_no_side_effect",
        "still_unknown",
        "escalated",
    }
)
_EMERGENCY_CODES = frozenset(
    {"emergency_terminated", "terminated", "watchdog_terminate",
     "watchdog_quarantine"}
)
RECONCILIATION_CONCLUSIONS = frozenset(
    {"terminated_attested", "no_side_effect", "still_unknown"}
)
# Actions that must keep working after revocation (design 3.8:
# fail-closed still allows disable/destroy/revoke/cleanup).
_CLEANUP_ACTIONS = frozenset(
    {"cleanup", "terminate", "audit_read", "reconcile"}
)
_GATED_ACTIONS = frozenset({"rpc", "new_call", "egress", "file_broker"})


class SpoolError(ValueError):
    """A spool/registry operation was refused; ``code`` is fixed.

    Codes: invalid_event, duplicate_conflict, spool_unavailable,
    spool_full, chain_broken, replay_refused, unknown_ticket,
    invalid_conclusion, revoked, invalid_action, invalid_lease,
    invalid_revocation.
    """

    def __init__(self, message: str, *, code: str) -> None:
        super().__init__(message)
        self.code = code


def _check_id(value: object, what: str) -> str:
    if type(value) is not str or not _ID_RE.fullmatch(value):
        raise SpoolError(f"invalid {what}", code="invalid_event")
    return value


def _check_int(value: object, what: str, low: int, high: int) -> int:
    if type(value) is not int or not low <= value <= high:
        raise SpoolError(f"{what} must be an integer in {low}..{high}",
                         code="invalid_event")
    return value


@dataclass(frozen=True, slots=True)
class SpoolEvent:
    """One bounded audit event. No free-text field exists by design:
    no code, stdout/stderr, URL, secret, or raw exception text can be
    carried; ``event`` must be a fixed code from SPOOL_EVENT_CODES."""

    timestamp: str
    call_id: str
    event: str
    principal: str
    generation: int = 0
    level: str = "container"
    artifact_digest: str = GENESIS_HASH
    policy_digest: str = GENESIS_HASH
    reserved_memory_mib: int = 0
    duration_ms: int = 0
    plugin_id: str | None = None
    plugin_version: str | None = None

    def __post_init__(self) -> None:
        if type(self.timestamp) is not str or not self.timestamp \
                or len(self.timestamp) > 64 \
                or any(ord(c) < 0x20 or ord(c) == 0x7F
                       for c in self.timestamp):
            raise SpoolError("invalid timestamp", code="invalid_event")
        _check_id(self.call_id, "call_id")
        _check_id(self.principal, "principal")
        if self.event not in SPOOL_EVENT_CODES:
            raise SpoolError("unknown event code", code="invalid_event")
        _check_int(self.generation, "generation", 0, 2**63 - 1)
        try:
            level_rank(self.level)
        except Exception:
            raise SpoolError("invalid level", code="invalid_event") from None
        for name in ("artifact_digest", "policy_digest"):
            value = getattr(self, name)
            if type(value) is not str or not _DIGEST_RE.fullmatch(value):
                raise SpoolError(f"invalid {name}", code="invalid_event")
        _check_int(self.reserved_memory_mib, "reserved_memory_mib",
                   0, 1024 * 1024)
        _check_int(self.duration_ms, "duration_ms", 0, 10**12)
        if self.plugin_id is not None and (
            type(self.plugin_id) is not str
            or not _PLUGIN_ID_RE.fullmatch(self.plugin_id)
        ):
            raise SpoolError("invalid plugin_id", code="invalid_event")
        if self.plugin_version is not None and (
            type(self.plugin_version) is not str
            or not _VERSION_RE.fullmatch(self.plugin_version)
        ):
            raise SpoolError("invalid plugin_version", code="invalid_event")

    @classmethod
    def from_audit(cls, record: AuditRecord) -> "SpoolEvent":
        if type(record) is not AuditRecord:
            raise SpoolError("record must be AuditRecord",
                             code="invalid_event")
        return cls(
            timestamp=record.timestamp, call_id=record.call_id,
            event=record.reason_code, principal=record.principal,
            generation=record.generation, level=record.level,
            artifact_digest=record.artifact_digest,
            policy_digest=record.policy_digest,
            reserved_memory_mib=record.reserved_memory_mib,
            duration_ms=record.duration_ms, plugin_id=record.plugin_id,
            plugin_version=record.plugin_version,
        )

    def canonical(self) -> str:
        """Versioned canonical serialization covered by the hash."""
        payload = {
            "v": _FORMAT_VERSION,
            "timestamp": self.timestamp,
            "call_id": self.call_id,
            "event": self.event,
            "principal": self.principal,
            "generation": self.generation,
            "level": self.level,
            "artifact_digest": self.artifact_digest,
            "policy_digest": self.policy_digest,
            "reserved_memory_mib": self.reserved_memory_mib,
            "duration_ms": self.duration_ms,
            "plugin_id": self.plugin_id,
            "plugin_version": self.plugin_version,
        }
        return json.dumps(payload, sort_keys=True, separators=(",", ":"),
                          ensure_ascii=True)


def _chain_hash(prev_hash: str, canonical: str) -> str:
    return hashlib.sha256(
        (prev_hash + "\n" + canonical).encode("ascii")
    ).hexdigest()


@dataclass(frozen=True, slots=True)
class StoredRecord:
    seq: int
    event: SpoolEvent
    prev_hash: str
    record_hash: str


@dataclass(frozen=True, slots=True)
class Checkpoint:
    """Highest seq + its hash, for the caller to keep *outside* the
    spool. Truncation is only detectable against such a copy."""

    seq: int
    record_hash: str


@dataclass(frozen=True, slots=True)
class VerificationResult:
    ok: bool
    records: int
    last_seq: int
    last_hash: str
    error_code: str | None = None


_SCHEMA = """
CREATE TABLE IF NOT EXISTS records (
    seq INTEGER PRIMARY KEY,
    call_id TEXT NOT NULL,
    event TEXT NOT NULL,
    canonical TEXT NOT NULL,
    prev_hash TEXT NOT NULL,
    record_hash TEXT NOT NULL,
    UNIQUE (call_id, event)
)
"""


def _event_from_canonical(canonical: str) -> SpoolEvent:
    data = json.loads(canonical)
    if type(data) is not dict or data.get("v") != _FORMAT_VERSION:
        raise SpoolError("unknown canonical version", code="chain_broken")
    return SpoolEvent(
        timestamp=data["timestamp"], call_id=data["call_id"],
        event=data["event"], principal=data["principal"],
        generation=data["generation"], level=data["level"],
        artifact_digest=data["artifact_digest"],
        policy_digest=data["policy_digest"],
        reserved_memory_mib=data["reserved_memory_mib"],
        duration_ms=data["duration_ms"], plugin_id=data["plugin_id"],
        plugin_version=data["plugin_version"],
    )


class AuditSpool:
    """Append-only sqlite audit spool with a hash chain.

    Duplicate semantics: the same ``(call_id, event)`` with a byte-
    identical canonical payload is idempotent (returns the stored
    record, writes nothing); the same pair with different fields is
    refused with ``duplicate_conflict`` and writes nothing.

    Construction never raises for storage problems: a spool that
    cannot be opened/created (read-only directory, corrupt file) is
    returned in a broken state where ``can_start_new_job()`` is
    False and ``append`` refuses. Invalid arguments still raise.
    """

    def __init__(self, path, *, max_records: int = 1_000_000,
                 emergency_path=None) -> None:
        _check_int(max_records, "max_records", 1, 100_000_000)
        self._path = os.fspath(path)
        self._emergency_path = (
            os.fspath(emergency_path) if emergency_path is not None
            else self._path + ".emergency"
        )
        self._max_records = max_records
        self._lock = threading.Lock()
        self._broken = False
        self._conn = None
        try:
            self._conn = self._open(self._path)
            self._conn.execute(_SCHEMA)
            self._conn.commit()
            # Pre-create the emergency channel now, while storage is
            # known-good, so a later full/broken main spool does not
            # also have to create files. This reserves the file and
            # schema, not disk blocks: a completely full filesystem
            # can still refuse emergency writes (documented boundary).
            emergency = self._open(self._emergency_path)
            try:
                emergency.execute(_SCHEMA)
                emergency.commit()
            finally:
                emergency.close()
        except (sqlite3.Error, OSError):
            self._broken = True
            if self._conn is not None:
                try:
                    self._conn.close()
                except sqlite3.Error:
                    pass
                self._conn = None

    @staticmethod
    def _open(path: str) -> sqlite3.Connection:
        conn = sqlite3.connect(path, timeout=5.0, check_same_thread=False)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=FULL")
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None

    def __enter__(self) -> "AuditSpool":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # -- writing -----------------------------------------------------
    def append(self, event: SpoolEvent) -> StoredRecord:
        if type(event) is not SpoolEvent:
            raise SpoolError("event must be SpoolEvent",
                             code="invalid_event")
        with self._lock:
            return self._append_locked(self._conn, event, emergency=False)

    def append_audit(self, record: AuditRecord) -> StoredRecord:
        return self.append(SpoolEvent.from_audit(record))

    def append_emergency(self, event: SpoolEvent) -> StoredRecord:
        """Write an emergency termination record to the separate
        pre-created emergency spool. Only termination-class codes are
        accepted, so this channel cannot become a general audit
        bypass; it never makes ``can_start_new_job()`` true."""
        if type(event) is not SpoolEvent:
            raise SpoolError("event must be SpoolEvent",
                             code="invalid_event")
        if event.event not in _EMERGENCY_CODES:
            raise SpoolError("event not allowed on emergency channel",
                             code="invalid_event")
        with self._lock:
            try:
                conn = self._open(self._emergency_path)
            except (sqlite3.Error, OSError):
                raise SpoolError("emergency spool unavailable",
                                 code="spool_unavailable") from None
            try:
                conn.execute(_SCHEMA)
                conn.commit()
                return self._append_locked(conn, event, emergency=True)
            finally:
                conn.close()

    def _append_locked(self, conn, event: SpoolEvent, *,
                       emergency: bool) -> StoredRecord:
        if conn is None or (self._broken and not emergency):
            raise SpoolError("audit spool unavailable; refusing",
                             code="spool_unavailable")
        canonical = event.canonical()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT seq, canonical, prev_hash, record_hash FROM records"
                " WHERE call_id=? AND event=?",
                (event.call_id, event.event),
            ).fetchone()
            if row is not None:
                conn.execute("ROLLBACK")
                if row[1] == canonical:
                    return StoredRecord(row[0], event, row[2], row[3])
                raise SpoolError(
                    "duplicate call_id+event with different fields",
                    code="duplicate_conflict")
            last = conn.execute(
                "SELECT seq, record_hash FROM records"
                " ORDER BY seq DESC LIMIT 1").fetchone()
            seq = (last[0] + 1) if last else 1
            if not emergency and seq > self._max_records:
                conn.execute("ROLLBACK")
                self._broken = True  # full spool: gate closes
                raise SpoolError("audit spool full; refusing",
                                 code="spool_full")
            prev_hash = last[1] if last else GENESIS_HASH
            record_hash = _chain_hash(prev_hash, canonical)
            conn.execute(
                "INSERT INTO records VALUES (?,?,?,?,?,?)",
                (seq, event.call_id, event.event, canonical,
                 prev_hash, record_hash))
            conn.execute("COMMIT")
        except SpoolError:
            raise
        except sqlite3.Error:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            if not emergency:
                self._broken = True
            raise SpoolError("audit spool write failed; refusing",
                             code="spool_unavailable") from None
        return StoredRecord(seq, event, prev_hash, record_hash)

    # -- reading / verification --------------------------------------
    def _rows(self):
        if self._conn is None:
            raise SpoolError("audit spool unavailable",
                             code="spool_unavailable")
        return self._conn.execute(
            "SELECT seq, canonical, prev_hash, record_hash FROM records"
            " ORDER BY seq").fetchall()

    def records(self) -> tuple:
        with self._lock:
            try:
                rows = self._rows()
            except sqlite3.Error:
                self._broken = True
                raise SpoolError("audit spool read failed",
                                 code="spool_unavailable") from None
            return tuple(
                StoredRecord(seq, _event_from_canonical(canonical),
                             prev, digest)
                for seq, canonical, prev, digest in rows
            )

    def emergency_records(self) -> tuple:
        with self._lock:
            try:
                conn = self._open(self._emergency_path)
                try:
                    conn.execute(_SCHEMA)
                    rows = conn.execute(
                        "SELECT seq, canonical, prev_hash, record_hash"
                        " FROM records ORDER BY seq").fetchall()
                finally:
                    conn.close()
            except (sqlite3.Error, OSError):
                raise SpoolError("emergency spool unavailable",
                                 code="spool_unavailable") from None
            return tuple(
                StoredRecord(seq, _event_from_canonical(canonical),
                             prev, digest)
                for seq, canonical, prev, digest in rows
            )

    def checkpoint(self) -> Checkpoint:
        result = self.verify()
        if not result.ok:
            raise SpoolError("cannot checkpoint a broken chain",
                             code="chain_broken")
        return Checkpoint(result.last_seq, result.last_hash)

    def verify(self, expected: Checkpoint | None = None
               ) -> VerificationResult:
        """Recompute the whole chain. Detects edited rows, deleted
        middle rows (seq gap / prev mismatch), and -- only when an
        externally kept ``expected`` checkpoint is supplied --
        truncation or wholesale replacement."""
        with self._lock:
            if self._conn is None:
                return VerificationResult(False, 0, 0, GENESIS_HASH,
                                          "spool_unavailable")
            try:
                rows = self._rows()
            except sqlite3.Error:
                self._broken = True
                return VerificationResult(False, 0, 0, GENESIS_HASH,
                                          "spool_unavailable")
            prev_hash = GENESIS_HASH
            seen_at_checkpoint = None
            for index, (seq, canonical, prev, digest) in enumerate(rows):
                if seq != index + 1 or prev != prev_hash \
                        or _chain_hash(prev, canonical) != digest:
                    self._broken = True
                    return VerificationResult(
                        False, index, seq - 1 if seq else 0, prev_hash,
                        "chain_broken")
                try:
                    event = _event_from_canonical(canonical)
                except (SpoolError, ValueError, KeyError, TypeError):
                    self._broken = True
                    return VerificationResult(False, index, seq - 1,
                                              prev_hash, "chain_broken")
                if event.canonical() != canonical:
                    self._broken = True
                    return VerificationResult(False, index, seq - 1,
                                              prev_hash, "chain_broken")
                if expected is not None and seq == expected.seq:
                    seen_at_checkpoint = digest
                prev_hash = digest
            last_seq = rows[-1][0] if rows else 0
            if expected is not None and (
                expected.seq > last_seq
                or (expected.seq > 0
                    and seen_at_checkpoint != expected.record_hash)
                or (expected.seq == 0
                    and expected.record_hash != GENESIS_HASH)
            ):
                return VerificationResult(False, len(rows), last_seq,
                                          prev_hash, "truncated")
            return VerificationResult(True, len(rows), last_seq, prev_hash)

    def can_start_new_job(self) -> bool:
        """Fail-closed start gate (design 3.7/3.8): any unavailable,
        full, corrupt, or chain-broken spool means no new guest."""
        with self._lock:
            if self._broken or self._conn is None:
                return False
            try:
                count = self._conn.execute(
                    "SELECT COUNT(*) FROM records").fetchone()[0]
            except sqlite3.Error:
                self._broken = True
                return False
            if count >= self._max_records:
                return False
        return self.verify().ok


# ---------------------------------------------------------------------
# Watchdog lease pure logic
# ---------------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class Lease:
    """A runner lease. All times are host-supplied; nothing here
    reads a clock. ``issued_wall``/``issued_monotonic`` are the paired
    readings at issue, used to detect wall-clock rollback/jumps."""

    call_id: str
    deadline_monotonic: float
    heartbeat_timeout_seconds: float
    issued_monotonic: float
    issued_wall: float
    skew_tolerance_seconds: float = 5.0

    def __post_init__(self) -> None:
        _check_id(self.call_id, "call_id")
        for name in ("deadline_monotonic", "heartbeat_timeout_seconds",
                     "issued_monotonic", "issued_wall",
                     "skew_tolerance_seconds"):
            value = getattr(self, name)
            if type(value) not in (int, float) \
                    or not math.isfinite(value):
                raise SpoolError(f"invalid lease {name}",
                                 code="invalid_lease")
            object.__setattr__(self, name, float(value))
        if self.heartbeat_timeout_seconds <= 0 \
                or self.skew_tolerance_seconds < 0 \
                or self.deadline_monotonic <= self.issued_monotonic:
            raise SpoolError("invalid lease bounds", code="invalid_lease")


@dataclass(frozen=True, slots=True)
class LeaseDecision:
    action: str  # "continue" | "terminate" | "quarantine"
    reason_code: str


def evaluate_lease(lease: Lease, *, now_monotonic: float,
                   now_wall: float, last_heartbeat_monotonic: float,
                   job_state: str = "started") -> LeaseDecision:
    """Decide what the runner must do. Clock anomalies fail closed to
    quarantine (state cannot be trusted); deadline expiry and lost
    controller heartbeat terminate, except that a job already
    ``unknown`` is quarantined instead (its slot stays held for
    reconciliation rather than being freed on a guess)."""
    if type(lease) is not Lease:
        raise SpoolError("lease must be Lease", code="invalid_lease")
    for value in (now_monotonic, now_wall, last_heartbeat_monotonic):
        if type(value) not in (int, float) or not math.isfinite(value):
            return LeaseDecision("quarantine", "watchdog_quarantine")
    if now_monotonic < lease.issued_monotonic \
            or last_heartbeat_monotonic > now_monotonic:
        return LeaseDecision("quarantine", "watchdog_quarantine")
    expected_wall = lease.issued_wall + (
        now_monotonic - lease.issued_monotonic)
    if abs(now_wall - expected_wall) > lease.skew_tolerance_seconds:
        return LeaseDecision("quarantine", "watchdog_quarantine")
    if now_monotonic >= lease.deadline_monotonic:
        if job_state == "unknown":
            return LeaseDecision("quarantine", "watchdog_quarantine")
        return LeaseDecision("terminate", "deadline_exceeded")
    if now_monotonic - last_heartbeat_monotonic \
            > lease.heartbeat_timeout_seconds:
        if job_state == "unknown":
            return LeaseDecision("quarantine", "watchdog_quarantine")
        return LeaseDecision("terminate", "watchdog_terminate")
    return LeaseDecision("continue", "started")


# ---------------------------------------------------------------------
# Unknown reconciliation
# ---------------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class UnknownTicket:
    call_id: str
    ticket_id: str
    since_monotonic: float
    attempts: int = 0
    escalated: bool = False
    conclusion: str | None = None


class UnknownRegistry:
    """Tracks unknown tickets; the slot itself stays held in the
    ReservationLedger (state ``unknown``) until reconciliation with
    host attestation moves it. Replay is always refused."""

    def __init__(self, *, spool: AuditSpool | None = None,
                 escalation_after_seconds: float = 3600.0) -> None:
        if type(escalation_after_seconds) not in (int, float) \
                or not math.isfinite(escalation_after_seconds) \
                or escalation_after_seconds <= 0:
            raise SpoolError("invalid escalation timeout",
                             code="invalid_lease")
        self._spool = spool
        self._escalation_after = float(escalation_after_seconds)
        self._lock = threading.Lock()
        self._tickets: dict[str, UnknownTicket] = {}
        self._replay_refusals: list[str] = []

    def register(self, call_id: str, *, ticket_id: str,
                 since_monotonic: float, ledger=None) -> UnknownTicket:
        _check_id(call_id, "call_id")
        _check_id(ticket_id, "ticket_id")
        if type(since_monotonic) not in (int, float) \
                or not math.isfinite(since_monotonic):
            raise SpoolError("invalid since_monotonic",
                             code="invalid_lease")
        if ledger is not None:
            entry = ledger.get(call_id)
            if entry is None or entry.state != "unknown":
                raise SpoolError(
                    "ledger entry is not unknown; slot not held",
                    code="unknown_ticket")
        with self._lock:
            existing = self._tickets.get(call_id)
            if existing is not None and existing.conclusion is None:
                if existing.ticket_id == ticket_id:
                    return existing
                raise SpoolError("call_id already has an unknown ticket",
                                 code="duplicate_conflict")
            ticket = UnknownTicket(call_id, ticket_id,
                                   float(since_monotonic))
            self._tickets[call_id] = ticket
            return ticket

    def get(self, call_id: str) -> UnknownTicket | None:
        with self._lock:
            return self._tickets.get(call_id)

    def open_tickets(self) -> tuple:
        with self._lock:
            return tuple(t for t in self._tickets.values()
                         if t.conclusion is None)

    def reconcile(self, call_id: str, conclusion: str, *,
                  ledger=None) -> UnknownTicket:
        """Apply a reconciliation conclusion. ``terminated_attested``
        finishes the ledger entry (slot freed, charge kept);
        ``no_side_effect`` releases it; ``still_unknown`` keeps the
        ticket and slot and counts the attempt. Attestations are
        host assertions recorded here, not evidence verified here."""
        if conclusion not in RECONCILIATION_CONCLUSIONS:
            raise SpoolError("invalid conclusion",
                             code="invalid_conclusion")
        with self._lock:
            ticket = self._tickets.get(call_id)
            if ticket is None or ticket.conclusion is not None:
                raise SpoolError("no open unknown ticket for call_id",
                                 code="unknown_ticket")
            if ledger is not None:
                if conclusion == "terminated_attested":
                    ledger.transition(
                        call_id, expected="unknown", new="finished",
                        host_attested_terminated=True)
                elif conclusion == "no_side_effect":
                    ledger.transition(
                        call_id, expected="unknown", new="released",
                        host_attested_no_side_effect=True,
                        host_attested_terminated=True)
            updated = UnknownTicket(
                call_id=ticket.call_id, ticket_id=ticket.ticket_id,
                since_monotonic=ticket.since_monotonic,
                attempts=ticket.attempts + 1,
                escalated=ticket.escalated,
                conclusion=None if conclusion == "still_unknown"
                else conclusion)
            self._tickets[call_id] = updated
            return updated

    def request_replay(self, call_id: str, *, timestamp: str,
                       principal: str) -> None:
        """Automatic replay is prohibited (external execution count
        must stay <= 1): every request is refused and recorded."""
        _check_id(call_id, "call_id")
        with self._lock:
            self._replay_refusals.append(call_id)
            attempt = self._replay_refusals.count(call_id)
        if self._spool is not None:
            # The spool's (call_id, event) uniqueness keeps the first
            # refusal as the durable record; later attempts differ
            # only in the attempt counter and are counted in memory.
            try:
                self._spool.append(SpoolEvent(
                    timestamp=timestamp, call_id=call_id,
                    event="replay_refused", principal=principal,
                    generation=attempt))
            except SpoolError as exc:
                if exc.code != "duplicate_conflict":
                    raise
        raise SpoolError("automatic replay is prohibited",
                         code="replay_refused")

    def replay_refusals(self) -> tuple:
        with self._lock:
            return tuple(self._replay_refusals)

    def check_escalations(self, now_monotonic: float) -> tuple:
        """Mark open tickets past the manual-reconciliation timeout
        as escalated; returns the newly escalated tickets. Escalation
        never frees the slot or authorizes replay."""
        if type(now_monotonic) not in (int, float) \
                or not math.isfinite(now_monotonic):
            raise SpoolError("invalid now_monotonic",
                             code="invalid_lease")
        newly = []
        with self._lock:
            for call_id, ticket in list(self._tickets.items()):
                if ticket.conclusion is None and not ticket.escalated \
                        and now_monotonic - ticket.since_monotonic \
                        >= self._escalation_after:
                    updated = UnknownTicket(
                        ticket.call_id, ticket.ticket_id,
                        ticket.since_monotonic, ticket.attempts,
                        escalated=True, conclusion=None)
                    self._tickets[call_id] = updated
                    newly.append(updated)
        return tuple(newly)

    @classmethod
    def restore_from_spool(cls, spool: AuditSpool, **kwargs
                           ) -> "UnknownRegistry":
        """Rebuild open tickets from spool records after a restart:
        an ``unknown`` event with no later reconciliation event
        reopens a ticket (call_id is not lost, nothing is replayed).
        ``since_monotonic`` restarts at 0, so escalation timing is
        conservative after restore."""
        registry = cls(spool=spool, **kwargs)
        open_calls: dict[str, str] = {}
        for record in spool.records():
            event = record.event
            if event.event == "unknown":
                open_calls[event.call_id] = event.principal
            elif event.event in ("reconciled_terminated",
                                 "reconciled_no_side_effect",
                                 "finished", "released"):
                open_calls.pop(event.call_id, None)
        for call_id in open_calls:
            registry.register(call_id, ticket_id="restored",
                              since_monotonic=0.0)
        return registry


# ---------------------------------------------------------------------
# Revocation registry
# ---------------------------------------------------------------------

class RevocationRegistry:
    """Session/principal/generation revocation (design 3.6/3.8).

    Revoking never rewrites audit history. After a yank, gated
    actions (rpc/new_call/egress/file_broker) are refused while
    cleanup-class actions (cleanup/terminate/audit_read/reconcile)
    remain allowed so a dangerous execution domain can still be
    torn down. Unknown action names are refused (fail-closed).
    Generation revocation covers that generation and older ones;
    a newer generation needs fresh host authorization elsewhere --
    this registry only records revocations, it grants nothing."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._sessions: set[str] = set()
        self._principals: set[str] = set()
        self._revoked_through_generation: int = -1

    def revoke_session(self, session_id: str) -> None:
        _check_id(session_id, "session_id")
        with self._lock:
            self._sessions.add(session_id)

    def revoke_principal(self, principal: str) -> None:
        _check_id(principal, "principal")
        with self._lock:
            self._principals.add(principal)

    def revoke_generation(self, generation: int) -> None:
        _check_int(generation, "generation", 0, 2**63 - 1)
        with self._lock:
            self._revoked_through_generation = max(
                self._revoked_through_generation, generation)

    # Yank = revoke a whole generation (plugin pulled).
    yank_generation = revoke_generation

    def is_revoked(self, *, session_id: str, principal: str,
                   generation: int) -> bool:
        _check_id(session_id, "session_id")
        _check_id(principal, "principal")
        _check_int(generation, "generation", 0, 2**63 - 1)
        with self._lock:
            return (
                session_id in self._sessions
                or principal in self._principals
                or generation <= self._revoked_through_generation
            )

    def check(self, *, session_id: str, principal: str,
              generation: int, action: str) -> bool:
        # Cleanup stays allowed after revocation, but identity shape
        # is still validated: it is not an anonymous bypass.
        _check_id(session_id, "session_id")
        _check_id(principal, "principal")
        _check_int(generation, "generation", 0, 2**63 - 1)
        if action in _CLEANUP_ACTIONS:
            return True
        if action not in _GATED_ACTIONS:
            return False
        return not self.is_revoked(session_id=session_id,
                                   principal=principal,
                                   generation=generation)

    def require(self, *, session_id: str, principal: str,
                generation: int, action: str) -> None:
        if action not in _CLEANUP_ACTIONS \
                and action not in _GATED_ACTIONS:
            raise SpoolError("unknown action", code="invalid_action")
        if not self.check(session_id=session_id, principal=principal,
                          generation=generation, action=action):
            raise SpoolError("revoked", code="revoked")
