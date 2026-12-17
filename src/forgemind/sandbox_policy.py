"""Phase 10-A: sandbox policy, job freezing, reservation ledger, audit.

This is the *contract layer only*. It contains pure logic: level
selection, a frozen :class:`SandboxJob`, a thread-safe in-memory
reservation ledger, and bounded audit records. It does not execute
code and it does not implement a container or microVM backend; a
backend name/level here is a host-supplied declaration, not proof of
isolation. See docs/phase10-increment-10.1.md.

Fail-closed rules (design section 3.3/3.4/3.8):

* The required level is ``max(host_minimum, plugin_minimum)``; only an
  available backend at or above it, inside the plugin's supported set
  and carrying every required capability, may be selected. There is
  no downgrade path (in particular, never a silent fall back to a
  local/subprocess backend).
* The ledger reserves host job/memory totals atomically. ``unknown``
  jobs keep their slot and memory. A reservation is only released
  before start with a host attestation of no side effect, and an
  ``unknown`` job only leaves that state with a host attestation of
  termination (plus no-side-effect attestation to be *released*
  rather than finished). Attestations are trusted host/backend
  assertions; this layer records them, it cannot verify evidence.
* The ledger is authoritative only for one process lifetime and one
  ledger instance. It is not durable and not shared across processes;
  duplicate ``call_id`` rejection is bounded by ``max_entries`` and
  fails closed (refuses new reservations) instead of evicting.
"""

from __future__ import annotations

import math
import re
import threading
from dataclasses import dataclass, field

__all__ = [
    "AUDIT_REASON_CODES",
    "LEVELS",
    "AuditRecord",
    "BackendCapability",
    "LedgerSnapshot",
    "PolicyError",
    "Reservation",
    "ReservationLedger",
    "SandboxJob",
    "SandboxLimits",
    "SandboxPolicy",
    "freeze_job",
    "level_rank",
    "make_audit",
    "select_backend",
]

# Ordered weakest to strongest; names match plugin_manifest.ISOLATION_LEVELS.
LEVELS = ("trusted_inprocess", "subprocess", "container", "microvm")
_RANK = {name: rank for rank, name in enumerate(LEVELS)}

_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:@-]{0,127}")
_DIGEST_RE = re.compile(r"[0-9a-f]{64}")
_CAPABILITY_RE = re.compile(r"[a-z][a-z0-9_.-]{0,63}")
_BACKEND_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_PLUGIN_ID_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}")
_VERSION_RE = re.compile(r"[0-9A-Za-z][0-9A-Za-z.+-]{0,63}")

AUDIT_REASON_CODES = frozenset(
    {
        "reserved",
        "started",
        "finished",
        "unknown",
        "released",
        "refused_no_backend",
        "refused_capability",
        "refused_limits",
        "refused_capacity",
        "invalid_transition",
        "deadline_exceeded",
        "terminated",
        "proof_accepted",
    }
)

_STATES = ("reserved", "started", "finished", "unknown", "released")
_ACTIVE_STATES = frozenset({"reserved", "started", "unknown"})

# (state, new_state) pairs that are ever legal; proof requirements are
# checked separately in ReservationLedger.transition.
_LEGAL_TRANSITIONS = frozenset(
    {
        ("reserved", "started"),
        ("reserved", "unknown"),
        ("reserved", "released"),
        ("started", "finished"),
        ("started", "unknown"),
        ("unknown", "finished"),
        ("unknown", "released"),
    }
)


class PolicyError(ValueError):
    """A policy/ledger operation was refused; ``code`` is a fixed code.

    Codes: invalid_job, invalid_limits, invalid_policy, invalid_level,
    invalid_backend, no_satisfying_backend, capability_unavailable,
    limits_exceeded, network_not_allowed, capacity_exceeded,
    duplicate_call_id, unknown_call_id, invalid_transition,
    proof_required, ledger_full, invalid_audit.
    """

    def __init__(self, message: str, *, code: str) -> None:
        super().__init__(message)
        self.code = code


def level_rank(level: object) -> int:
    if type(level) is not str or level not in _RANK:
        raise PolicyError(f"unknown isolation level {level!r}", code="invalid_level")
    return _RANK[level]


def _check_id(value: object, what: str) -> str:
    # Rejects NUL, whitespace, and control characters by construction.
    if type(value) is not str or not _ID_RE.fullmatch(value):
        raise PolicyError(f"invalid {what}", code="invalid_job")
    return value


def _check_digest(value: object, what: str) -> str:
    if type(value) is not str or not _DIGEST_RE.fullmatch(value):
        raise PolicyError(f"invalid {what} digest", code="invalid_job")
    return value


def _check_int(value: object, what: str, low: int, high: int, code: str) -> int:
    if type(value) is not int or not low <= value <= high:  # bool is not int here
        raise PolicyError(f"{what} must be an integer in {low}..{high}", code=code)
    return value


@dataclass(frozen=True, slots=True)
class SandboxLimits:
    """Per-job resource ceilings. Defaults follow design section 3.4."""

    memory_mib: int = 256
    cpu_seconds: int = 2
    wall_seconds: int = 5
    pids: int = 16
    disk_mib: int = 64
    output_bytes: int = 65536
    network_bytes: int = 0

    _CAPS = {
        "memory_mib": 8192,
        "cpu_seconds": 3600,
        "wall_seconds": 3600,
        "pids": 1024,
        "disk_mib": 16384,
        "output_bytes": 16 * 1024 * 1024,
        "network_bytes": 16 * 1024 * 1024,
    }

    def __post_init__(self) -> None:
        for name, cap in self._CAPS.items():
            low = 0 if name == "network_bytes" else 1
            _check_int(getattr(self, name), f"limits.{name}", low, cap,
                       "invalid_limits")

    def exceeds(self, ceiling: "SandboxLimits") -> str | None:
        """Return the first field name above ``ceiling``, else None."""
        for name in self._CAPS:
            if getattr(self, name) > getattr(ceiling, name):
                return name
        return None


@dataclass(frozen=True, slots=True)
class BackendCapability:
    """A host-declared backend. ``available`` and ``capabilities`` are
    host assertions that must come from real probes before a backend
    may be offered; this layer only refuses on missing declarations."""

    name: str
    level: str
    capabilities: frozenset = frozenset()
    available: bool = True

    def __post_init__(self) -> None:
        if type(self.name) is not str or not _BACKEND_NAME_RE.fullmatch(self.name):
            raise PolicyError("invalid backend name", code="invalid_backend")
        level_rank(self.level)
        if type(self.available) is not bool:
            raise PolicyError("backend available must be bool", code="invalid_backend")
        caps = self.capabilities
        if type(caps) not in (frozenset, set, tuple, list):
            raise PolicyError("invalid backend capabilities", code="invalid_backend")
        frozen = frozenset(caps)
        if any(type(c) is not str or not _CAPABILITY_RE.fullmatch(c) for c in frozen):
            raise PolicyError("invalid backend capability", code="invalid_backend")
        object.__setattr__(self, "capabilities", frozen)


def _check_capabilities(value: object, what: str) -> frozenset:
    if type(value) not in (frozenset, set, tuple, list):
        raise PolicyError(f"invalid {what}", code="capability_unavailable")
    frozen = frozenset(value)
    if any(type(c) is not str or not _CAPABILITY_RE.fullmatch(c) for c in frozen):
        raise PolicyError(f"invalid {what}", code="capability_unavailable")
    return frozen


def select_backend(
    *,
    host_minimum: str,
    plugin_minimum: str,
    backends,
    supported_levels=None,
    required_capabilities=(),
) -> BackendCapability:
    """Pick the weakest sufficient backend, or refuse. Never downgrades.

    A candidate must be available, at or above
    ``max(host_minimum, plugin_minimum)``, inside ``supported_levels``
    when given, and carry every required capability. Ties break by
    (level rank, name) so selection is deterministic.
    """
    required_rank = max(level_rank(host_minimum), level_rank(plugin_minimum))
    required_caps = _check_capabilities(required_capabilities, "required capabilities")
    supported = None
    if supported_levels is not None:
        supported = frozenset(supported_levels)
        for level in supported:
            level_rank(level)
        if not supported:
            raise PolicyError("empty supported level set",
                              code="no_satisfying_backend")
    candidates = []
    saw_level = False
    for backend in backends:
        if type(backend) is not BackendCapability:
            raise PolicyError("backends must be BackendCapability",
                              code="invalid_backend")
        if not backend.available:
            continue
        if _RANK[backend.level] < required_rank:
            continue
        if supported is not None and backend.level not in supported:
            continue
        saw_level = True
        if not required_caps <= backend.capabilities:
            continue
        candidates.append(backend)
    if not candidates:
        if saw_level and required_caps:
            raise PolicyError(
                "no backend at the required level carries every required "
                "capability; refusing instead of downgrading",
                code="capability_unavailable",
            )
        raise PolicyError(
            "no available backend satisfies the required isolation level; "
            "refusing instead of downgrading",
            code="no_satisfying_backend",
        )
    return min(candidates, key=lambda b: (_RANK[b.level], b.name))


@dataclass(frozen=True, slots=True)
class SandboxPolicy:
    """Host policy. The default minimum is ``container`` (design 3.3
    first-release target); a host that wants subprocess execution must
    say so explicitly. Lowering this is a host decision, never a
    fallback taken by selection."""

    host_minimum: str = "container"
    max_limits: SandboxLimits = field(
        default_factory=lambda: SandboxLimits(
            memory_mib=1024, cpu_seconds=60, wall_seconds=60, pids=64,
            disk_mib=1024, output_bytes=1024 * 1024, network_bytes=0,
        )
    )
    allow_network: bool = False

    def __post_init__(self) -> None:
        level_rank(self.host_minimum)
        if type(self.max_limits) is not SandboxLimits:
            raise PolicyError("max_limits must be SandboxLimits",
                              code="invalid_policy")
        if type(self.allow_network) is not bool:
            raise PolicyError("allow_network must be bool", code="invalid_policy")
        if self.max_limits.network_bytes and not self.allow_network:
            raise PolicyError(
                "max_limits.network_bytes requires allow_network",
                code="invalid_policy",
            )


@dataclass(frozen=True, slots=True)
class SandboxJob:
    """A frozen, fully validated job description (design 3.4).

    ``deadline_monotonic`` is an absolute ``time.monotonic()`` value
    chosen by the host; this layer validates its shape and can compare
    it against a supplied ``now`` but never reads a clock itself.
    """

    call_id: str
    principal: str
    artifact_digest: str
    policy_digest: str
    backend_name: str
    level: str
    limits: SandboxLimits
    deadline_monotonic: float
    generation: int
    plugin_id: str | None = None
    plugin_version: str | None = None

    def __post_init__(self) -> None:
        _check_id(self.call_id, "call_id")
        _check_id(self.principal, "principal")
        _check_digest(self.artifact_digest, "artifact")
        _check_digest(self.policy_digest, "policy")
        if type(self.backend_name) is not str or not _BACKEND_NAME_RE.fullmatch(
            self.backend_name
        ):
            raise PolicyError("invalid backend name", code="invalid_job")
        level_rank(self.level)
        if type(self.limits) is not SandboxLimits:
            raise PolicyError("limits must be SandboxLimits", code="invalid_job")
        deadline = self.deadline_monotonic
        if type(deadline) not in (int, float) or not math.isfinite(deadline) \
                or deadline <= 0:
            raise PolicyError("deadline must be a finite positive monotonic value",
                              code="invalid_job")
        object.__setattr__(self, "deadline_monotonic", float(deadline))
        _check_int(self.generation, "generation", 0, 2**63 - 1, "invalid_job")
        if self.plugin_id is not None and (
            type(self.plugin_id) is not str
            or not _PLUGIN_ID_RE.fullmatch(self.plugin_id)
        ):
            raise PolicyError("invalid plugin_id", code="invalid_job")
        if self.plugin_version is not None and (
            type(self.plugin_version) is not str
            or not _VERSION_RE.fullmatch(self.plugin_version)
        ):
            raise PolicyError("invalid plugin_version", code="invalid_job")

    def is_expired(self, now_monotonic: float) -> bool:
        if type(now_monotonic) not in (int, float) \
                or not math.isfinite(now_monotonic):
            raise PolicyError("now must be finite", code="invalid_job")
        return now_monotonic >= self.deadline_monotonic


def freeze_job(
    policy: SandboxPolicy,
    *,
    call_id: str,
    principal: str,
    artifact_digest: str,
    policy_digest: str,
    plugin_minimum: str,
    backends,
    limits: SandboxLimits,
    deadline_monotonic: float,
    generation: int,
    supported_levels=None,
    required_capabilities=(),
    plugin_id: str | None = None,
    plugin_version: str | None = None,
) -> SandboxJob:
    """Validate limits against policy, select a backend, freeze the job.

    Refuses (never clamps, never downgrades) on limits above the policy
    ceiling, network bytes without ``allow_network``, or no satisfying
    backend.
    """
    if type(policy) is not SandboxPolicy:
        raise PolicyError("policy must be SandboxPolicy", code="invalid_policy")
    if type(limits) is not SandboxLimits:
        raise PolicyError("limits must be SandboxLimits", code="invalid_limits")
    exceeded = limits.exceeds(policy.max_limits)
    if exceeded is not None:
        raise PolicyError(f"limits.{exceeded} exceeds host policy ceiling",
                          code="limits_exceeded")
    if limits.network_bytes and not policy.allow_network:
        raise PolicyError("network egress is not allowed by host policy",
                          code="network_not_allowed")
    backend = select_backend(
        host_minimum=policy.host_minimum,
        plugin_minimum=plugin_minimum,
        backends=backends,
        supported_levels=supported_levels,
        required_capabilities=required_capabilities,
    )
    return SandboxJob(
        call_id=call_id,
        principal=principal,
        artifact_digest=artifact_digest,
        policy_digest=policy_digest,
        backend_name=backend.name,
        level=backend.level,
        limits=limits,
        deadline_monotonic=deadline_monotonic,
        generation=generation,
        plugin_id=plugin_id,
        plugin_version=plugin_version,
    )


@dataclass(frozen=True, slots=True)
class Reservation:
    call_id: str
    state: str
    memory_mib: int
    generation: int
    level: str


@dataclass(frozen=True, slots=True)
class LedgerSnapshot:
    active_jobs: int
    active_memory_mib: int
    available_jobs: int
    available_memory_mib: int
    counts: tuple  # tuple[tuple[state, int], ...] in _STATES order


class ReservationLedger:
    """Thread-safe in-memory reservation ledger (design 3.4).

    Host totals default to 4 concurrent jobs / 1 GiB job memory.
    ``reserved``/``started``/``unknown`` hold a slot and their memory;
    ``finished``/``released`` hold neither. Transitions are CAS-style:
    the caller names the expected current state and a mismatch (or an
    illegal pair, or a missing attestation) changes nothing.

    Scope: one process, one instance, no durability. ``max_entries``
    bounds retained call_ids (duplicate rejection); when full, new
    reservations are refused rather than evicting history.
    """

    def __init__(
        self,
        *,
        max_jobs: int = 4,
        max_memory_mib: int = 1024,
        max_entries: int = 100_000,
    ) -> None:
        _check_int(max_jobs, "max_jobs", 1, 10_000, "invalid_policy")
        _check_int(max_memory_mib, "max_memory_mib", 1, 1024 * 1024,
                   "invalid_policy")
        _check_int(max_entries, "max_entries", 1, 10_000_000, "invalid_policy")
        self._max_jobs = max_jobs
        self._max_memory_mib = max_memory_mib
        self._max_entries = max_entries
        self._lock = threading.Lock()
        self._entries: dict[str, Reservation] = {}

    def _active_locked(self) -> tuple[int, int]:
        jobs = 0
        memory = 0
        for entry in self._entries.values():
            if entry.state in _ACTIVE_STATES:
                jobs += 1
                memory += entry.memory_mib
        return jobs, memory

    def reserve(self, job: SandboxJob) -> Reservation:
        """Atomically check totals and charge slot + memory."""
        if type(job) is not SandboxJob:
            raise PolicyError("job must be SandboxJob", code="invalid_job")
        with self._lock:
            if job.call_id in self._entries:
                raise PolicyError(f"duplicate call_id {job.call_id!r}",
                                  code="duplicate_call_id")
            if len(self._entries) >= self._max_entries:
                raise PolicyError("ledger retention bound reached; refusing",
                                  code="ledger_full")
            jobs, memory = self._active_locked()
            if jobs + 1 > self._max_jobs \
                    or memory + job.limits.memory_mib > self._max_memory_mib:
                raise PolicyError("host job/memory totals would be exceeded",
                                  code="capacity_exceeded")
            entry = Reservation(
                call_id=job.call_id,
                state="reserved",
                memory_mib=job.limits.memory_mib,
                generation=job.generation,
                level=job.level,
            )
            self._entries[job.call_id] = entry
            return entry

    def get(self, call_id: str) -> Reservation | None:
        with self._lock:
            return self._entries.get(call_id)

    def transition(
        self,
        call_id: str,
        *,
        expected: str,
        new: str,
        host_attested_no_side_effect: bool = False,
        host_attested_terminated: bool = False,
    ) -> Reservation:
        """CAS-style state transition; failures change nothing.

        Attestations are trusted host/backend assertions recorded by
        this layer, not evidence it verifies: ``reserved -> released``
        requires no-side-effect; ``unknown -> finished`` requires
        terminated; ``unknown -> released`` requires both. ``unknown``
        therefore never frees its slot/memory on a mere timeout.
        """
        if type(host_attested_no_side_effect) is not bool \
                or type(host_attested_terminated) is not bool:
            raise PolicyError("attestations must be bool",
                              code="invalid_transition")
        with self._lock:
            entry = self._entries.get(call_id)
            if entry is None:
                raise PolicyError(f"unknown call_id {call_id!r}",
                                  code="unknown_call_id")
            if entry.state != expected or (expected, new) not in _LEGAL_TRANSITIONS:
                raise PolicyError(
                    f"illegal transition {entry.state} -> {new} "
                    f"(expected {expected})",
                    code="invalid_transition",
                )
            if new == "released" and not host_attested_no_side_effect:
                raise PolicyError(
                    "release requires host attestation of no side effect",
                    code="proof_required",
                )
            if expected == "unknown" and not host_attested_terminated:
                raise PolicyError(
                    "leaving unknown requires host attestation of termination",
                    code="proof_required",
                )
            updated = Reservation(
                call_id=entry.call_id,
                state=new,
                memory_mib=entry.memory_mib,
                generation=entry.generation,
                level=entry.level,
            )
            self._entries[call_id] = updated
            return updated

    def mark_started(self, call_id: str) -> Reservation:
        return self.transition(call_id, expected="reserved", new="started")

    def mark_unknown(self, call_id: str, *, expected: str) -> Reservation:
        return self.transition(call_id, expected=expected, new="unknown")

    def mark_finished(self, call_id: str, *, expected: str = "started",
                      host_attested_terminated: bool = False) -> Reservation:
        return self.transition(
            call_id, expected=expected, new="finished",
            host_attested_terminated=host_attested_terminated,
        )

    def release(self, call_id: str, *, expected: str = "reserved",
                host_attested_no_side_effect: bool = False,
                host_attested_terminated: bool = False) -> Reservation:
        return self.transition(
            call_id, expected=expected, new="released",
            host_attested_no_side_effect=host_attested_no_side_effect,
            host_attested_terminated=host_attested_terminated,
        )

    def snapshot(self) -> LedgerSnapshot:
        with self._lock:
            jobs, memory = self._active_locked()
            counts = tuple(
                (state, sum(1 for e in self._entries.values()
                            if e.state == state))
                for state in _STATES
            )
            return LedgerSnapshot(
                active_jobs=jobs,
                active_memory_mib=memory,
                available_jobs=self._max_jobs - jobs,
                available_memory_mib=self._max_memory_mib - memory,
                counts=counts,
            )


@dataclass(frozen=True, slots=True)
class AuditRecord:
    """Bounded audit record (design 3.7).

    There is deliberately no field that can carry code, stdout/stderr,
    configuration, URLs, secrets, or raw exception text; only bounded
    identifiers, digests, counters, and a fixed reason code.
    """

    timestamp: str
    call_id: str
    principal: str
    generation: int
    level: str
    reason_code: str
    artifact_digest: str
    policy_digest: str
    reserved_memory_mib: int
    duration_ms: int = 0
    plugin_id: str | None = None
    plugin_version: str | None = None

    def __post_init__(self) -> None:
        if type(self.timestamp) is not str or not self.timestamp \
                or len(self.timestamp) > 64 \
                or any(ord(c) < 0x20 or ord(c) == 0x7F for c in self.timestamp):
            raise PolicyError("invalid audit timestamp", code="invalid_audit")
        _check_id(self.call_id, "call_id")
        _check_id(self.principal, "principal")
        _check_int(self.generation, "generation", 0, 2**63 - 1, "invalid_audit")
        level_rank(self.level)
        if self.reason_code not in AUDIT_REASON_CODES:
            raise PolicyError("unknown audit reason code", code="invalid_audit")
        _check_digest(self.artifact_digest, "artifact")
        _check_digest(self.policy_digest, "policy")
        _check_int(self.reserved_memory_mib, "reserved_memory_mib", 0,
                   1024 * 1024, "invalid_audit")
        _check_int(self.duration_ms, "duration_ms", 0, 10**12, "invalid_audit")
        if self.plugin_id is not None and (
            type(self.plugin_id) is not str
            or not _PLUGIN_ID_RE.fullmatch(self.plugin_id)
        ):
            raise PolicyError("invalid plugin_id", code="invalid_audit")
        if self.plugin_version is not None and (
            type(self.plugin_version) is not str
            or not _VERSION_RE.fullmatch(self.plugin_version)
        ):
            raise PolicyError("invalid plugin_version", code="invalid_audit")

    def to_dict(self) -> dict:
        return {
            "timestamp": self.timestamp,
            "call_id": self.call_id,
            "principal": self.principal,
            "generation": self.generation,
            "level": self.level,
            "reason_code": self.reason_code,
            "artifact_digest": self.artifact_digest,
            "policy_digest": self.policy_digest,
            "reserved_memory_mib": self.reserved_memory_mib,
            "duration_ms": self.duration_ms,
            "plugin_id": self.plugin_id,
            "plugin_version": self.plugin_version,
        }


def make_audit(job: SandboxJob, reason_code: str, *, timestamp: str,
               duration_ms: int = 0) -> AuditRecord:
    if type(job) is not SandboxJob:
        raise PolicyError("job must be SandboxJob", code="invalid_job")
    return AuditRecord(
        timestamp=timestamp,
        call_id=job.call_id,
        principal=job.principal,
        generation=job.generation,
        level=job.level,
        reason_code=reason_code,
        artifact_digest=job.artifact_digest,
        policy_digest=job.policy_digest,
        reserved_memory_mib=job.limits.memory_mib,
        duration_ms=duration_ms,
        plugin_id=job.plugin_id,
        plugin_version=job.plugin_version,
    )
