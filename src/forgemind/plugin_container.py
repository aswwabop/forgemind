"""Phase 10.9: catalog plugins inside the gated bubblewrap container.

This is the production path that moves a plugin whose manifest
isolation minimum is ``container`` into the Phase 10.6/10.7
bubblewrap guest, behind the Phase 10.8 conformance gate. It is a
bubblewrap-isolated plugin runner, not a container security
guarantee: the guest shares the host kernel, cgroup accounting is
still unimplemented, and microVM is still not released.

Admission is fail-closed at every step, with fixed reason codes and
no weaker fallback anywhere:

* The plugin must be ``enabled`` in the catalog and pass
  ``catalog.verify`` (artifact/payload digests) at construction and
  again immediately before spawn. The payload directory is bound
  read-only at the fixed guest path ``/plugin``; the host path is
  never sent to the guest (not in env, not in protocol frames).
  Catalog payloads contain no symlinks (extraction refuses them)
  and are sealed read-only, and any symlink inside the guest would
  resolve inside the guest mount namespace regardless. The residual
  TOCTOU is the documented one: a same-user host writer who swaps
  the sealed payload between the pre-spawn verify and the bind is
  outside this layer's threat model.
* ``container`` must be in the manifest's supported set and neither
  the host nor the plugin minimum may exceed it (``microvm`` is
  ``level_not_released``). A minimum below ``container`` may still
  run here when the host requires container and the manifest
  supports it -- stronger isolation, never weaker.
* Capabilities: there is no broker. The guest filesystem is the
  read-only ``/plugin`` bind plus a size-limited tmpfs ``/tmp``,
  the network namespace has no egress, and the environment is the
  runner's allowlist rebuild. A manifest *required* capability is
  therefore ``capability_unavailable``; a host-requested grant the
  manifest did not declare in ``requested`` is
  ``capability_not_declared``; a declared grant this backend cannot
  actually provide is ``capability_unavailable``. Optional
  (requested, not required, not granted) capabilities simply are
  not provided -- the plugin must cope, as the manifest contract
  already requires.
* Resources: the manifest's memory/cpu/pids/disk must equal the
  bubblewrap runner's limits, because those values are baked into
  the digest-bound argv template the conformance report covers.
  Mismatch is ``limits_mismatch``; the remedy is to construct the
  runner with the manifest's limits and run conformance for that
  digest. Semantics are the runner's: ``RLIMIT_AS`` address space,
  cumulative ``RLIMIT_CPU``, per-file ``RLIMIT_FSIZE`` plus the
  tmpfs size cap for total writable storage, ``RLIMIT_NPROC``.
  ``wall_seconds`` caps each individual RPC deadline (with the
  runner limits' per-op timeouts); it is not a session lifetime.
* Gate: ``select_untrusted_backend`` + ``evaluate_gate`` must pass
  at construction, again at ``start``, and again before every new
  call (checked at enqueue and finally in the worker immediately
  before the RPC, so a queued call cannot slip past a revocation
  or an expiring report). A gate failure refuses with the gate's
  fixed code (``conformance_report_missing``, ``report_expired``,
  ``runner_digest_mismatch``, ...) and, mid-session, terminates
  the session rather than grandfathering it. There is no code path
  from here to ``SubprocessPluginRunner``. Since Phase 10.11 the
  per-call revalidation caches only the immutable allow conclusion
  in a single-entry, instance-local cache keyed on every input the
  gate binds (report/runner/suite/host digests, declared
  capabilities, creation epoch, limits, levels, max age, registry);
  any change is a miss and a full re-verification. Revocation is
  checked on every call and never cached, refusals are never
  cached, and the wall clock is checked on every call: the cache
  deadline is the earlier of 30 seconds after computation and the
  first instant the gate would refuse the report as expired, so a
  hit can never outlive the evidence.

Lifecycle mirrors the subprocess runner (same queue, worker,
protocol v1 over an inherited socketpair fd, fixed-shape acks,
plugin return values discarded). Differences: timeouts and
teardown kill the whole descendant tree (a guest ``setsid`` does
not escape; killing the PID-namespace init reaps the namespace),
revocation (``RevocationRegistry`` session/principal/generation,
or :meth:`ContainerPluginRunner.revoke`) refuses new calls and
terminates the session while shutdown/cleanup stays allowed, and
session-granularity audit events are written to an optional
``AuditSpool`` (gate/capability/limits refusals, ``started`` only
after initialize/start actually acked (``session_id`` must be
unique per session when a spool is configured -- the spool's
``(call_id, event)`` uniqueness refuses a reused id), ``finished``
on clean
shutdown, ``deadline_exceeded``/``terminated``/``revoked`` on the
corresponding teardown; artifact digest = plugin sha256, policy
digest = conformance report digest). If a spool is configured and
cannot accept records, start is refused (``audit_unavailable``)
rather than running unaudited; a refusal-path audit append is
best-effort so the original refusal code is never masked.

Honest boundaries: the conformance cases exercise the shared
namespace/seccomp/env construction, not the plugin bind or fd
passing specifically -- the plugin argv template and bootstrap are
bound into the runner digest (so old reports fail closed), but the
report is not evidence that the bind/fd path was conformance
tested. Ack authenticity is not against the plugin itself (it
shares the guest process with the bootstrap, as in the subprocess
runner). ``report_digest`` is not a signature (see
``conformance_gate``).
"""

from __future__ import annotations

import re
import socket
import threading
import time
import uuid
from datetime import datetime, timezone

from .audit_spool import AuditSpool, RevocationRegistry, SpoolError, SpoolEvent
from .conformance_gate import (
    DEFAULT_MAX_AGE_SECONDS,
    FUTURE_SKEW_SECONDS,
    ConformanceGateError,
    evaluate_gate,
    host_identity_hash,
    select_untrusted_backend,
)
from .l2_runner import PLUGIN_GUEST_DIR, PLUGIN_MAX_FRAME_BYTES, BubblewrapRunner
from .l2_runner import RunnerError as L2RunnerError
from .plugin_catalog import CatalogError, PluginCatalog
from .plugin_manifest import ISOLATION_LEVELS
from .plugin_runner import (
    DeliveryOutcome,
    PluginEvent,
    RunnerError,
    RunnerHealth,
    RunnerLimits,
    SubprocessPluginRunner,
    _TOKEN,
    _validate_config,
)
from .sandbox_policy import PolicyError

__all__ = [
    "ContainerPluginRunner",
    "open_plugin_runner",
]

_LEVEL = "container"
_RANK = {name: rank for rank, name in enumerate(ISOLATION_LEVELS)}
_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:@-]{0,127}")
# Capabilities this backend can actually grant through a broker.
# Empty by design in 10.9: fs/net/env are fixed by the guest shape
# (ro /plugin + tmpfs /tmp, no egress, allowlist env), and no
# state/tool/secret broker exists yet.
_GRANTABLE_CAPABILITIES = frozenset()
# Upper bound on how long a cached gate allow may be reused, however
# fresh the report is. The effective deadline is the earlier of this
# and the report's expiry instant (see _gate_now); revocation and
# the wall clock are still checked on every call.
_GATE_CACHE_TTL_SECONDS = 30.0


def _check_id(value, what):
    if type(value) is not str or not _ID_RE.fullmatch(value):
        raise RunnerError(f"invalid {what}", code="invalid_config")
    return value


class ContainerPluginRunner(SubprocessPluginRunner):
    """One catalog plugin in one gated bubblewrap guest.

    Construct via :meth:`from_catalog` (or :func:`open_plugin_runner`
    for minimum-based routing), then :meth:`start`. Single-use,
    like the subprocess runner: after failure, revocation, gate
    expiry, or shutdown it never restarts and never replays.
    """

    isolation = _LEVEL

    def __init__(self, token, *, manifest, payload_dir, config, limits,
                 catalog, record, bubblewrap_runner, evidence,
                 host_minimum, audit_spool, revocation_registry,
                 session_id, principal, generation, clock,
                 max_age_seconds, expected_host_id_hash, registry,
                 report_digest, effective_capabilities) -> None:
        super().__init__(token, manifest=manifest,
                         payload_dir=payload_dir, config=config,
                         limits=limits)
        self._catalog = catalog
        self._record = record
        self._bwrap = bubblewrap_runner
        self._evidence = evidence
        self._host_minimum = host_minimum
        self._audit_spool = audit_spool
        self._revocations = revocation_registry
        self._session_id = session_id
        self._principal = principal
        self._generation = generation
        self._clock = clock
        self._max_age = max_age_seconds
        self._expected_host_id_hash = expected_host_id_hash
        self._registry = registry
        self._report_digest = report_digest
        self._effective_capabilities = effective_capabilities
        self._revoked_local = False
        # Single-entry gate allow cache: (key, deadline, report,
        # decision) or None. A dedicated leaf lock guards it; the
        # lifecycle condition (self._cond) is not reused because
        # holding it across a gate recomputation would stall worker
        # state transitions and risk lock-order inversion with
        # teardown. The lock is never held while calling the gate,
        # the clock, or the revocation registry.
        self._gate_cache_lock = threading.Lock()
        self._gate_cache = None
        self._audit_started = False
        self._audit_terminal = False
        self._started_at = None

    # -- construction --------------------------------------------------

    @classmethod
    def from_catalog(cls, catalog: PluginCatalog, plugin_id: str, *,
                     bubblewrap_runner=None, evidence=None,
                     config: dict | None = None,
                     limits: RunnerLimits | None = None,
                     host_minimum: str = _LEVEL,
                     granted_capabilities=(),
                     audit_spool: AuditSpool | None = None,
                     revocation_registry: RevocationRegistry | None = None,
                     session_id: str | None = None,
                     principal: str = "host",
                     generation: int = 0,
                     clock=time.time,
                     max_age_seconds: int = DEFAULT_MAX_AGE_SECONDS,
                     expected_host_id_hash: str | None = None,
                     registry=None,
                     ) -> "ContainerPluginRunner":
        """Validate catalog, manifest, capabilities, limits, and the
        conformance gate. Does not spawn; ``start`` re-verifies the
        catalog digests and the gate before spawning.

        ``evidence`` is a ``ConformanceReport``, a fresh combined
        ``ConformanceRun``, or ``None`` (refused
        ``conformance_report_missing`` -- never a subprocess
        fallback). Refusals raise :class:`RunnerError` with a fixed
        ``code`` (gate/policy codes preserved verbatim, sub-reasons
        in ``reasons``).
        """
        if not isinstance(catalog, PluginCatalog):
            raise RunnerError("catalog must be PluginCatalog",
                              code="invalid_config")
        if host_minimum not in _RANK:
            raise RunnerError("unknown host_minimum", code="invalid_config")
        if type(bubblewrap_runner) is not BubblewrapRunner:
            raise RunnerError(
                "container plugin requires a BubblewrapRunner; "
                "refusing without isolation",
                code="runner_unavailable")
        if audit_spool is not None and type(audit_spool) is not AuditSpool:
            raise RunnerError("audit_spool must be AuditSpool",
                              code="invalid_config")
        if revocation_registry is not None and \
                type(revocation_registry) is not RevocationRegistry:
            raise RunnerError(
                "revocation_registry must be RevocationRegistry",
                code="invalid_config")
        if not callable(clock):
            raise RunnerError("clock must be callable",
                              code="invalid_config")
        session_id = _check_id(
            session_id if session_id is not None
            else f"plugin-{uuid.uuid4().hex}", "session_id")
        principal = _check_id(principal, "principal")
        if type(generation) is not int or not 0 <= generation <= 2**63 - 1:
            raise RunnerError("invalid generation", code="invalid_config")
        limits = limits if limits is not None else RunnerLimits()
        if type(limits) is not RunnerLimits:
            raise RunnerError("limits must be RunnerLimits",
                              code="invalid_config")

        # Audit context is only complete once the record is known;
        # refusals before that point cannot be spooled with an
        # artifact digest and are raised unaudited (documented).
        audit_ctx = {}

        def refuse(message, code, reasons=(), audit_event=None):
            if audit_event is not None and audit_spool is not None \
                    and "record" in audit_ctx:
                _audit_best_effort(
                    audit_spool, session_id=session_id,
                    principal=principal, generation=generation,
                    event=audit_event, record=audit_ctx["record"],
                    report_digest=audit_ctx.get("report_digest"))
            raise RunnerError(message, code=code, reasons=reasons)

        entry = catalog.get(plugin_id)
        if entry is None:
            raise RunnerError(f"unknown plugin {plugin_id!r}",
                              code="not_found")
        if entry.status == "quarantined":
            raise RunnerError(f"plugin {plugin_id!r} is quarantined",
                              code="quarantined")
        if entry.status != "enabled":
            raise RunnerError(
                f"plugin {plugin_id!r} is {entry.status}, not enabled",
                code="not_enabled")
        try:
            record = catalog.verify(plugin_id)
        except CatalogError as exc:
            raise RunnerError(str(exc), code=exc.code) from None
        audit_ctx["record"] = record
        manifest = record.manifest

        if _RANK[host_minimum] > _RANK[_LEVEL] \
                or _RANK[manifest.isolation.minimum] > _RANK[_LEVEL]:
            refuse(
                "container evidence does not release a stronger "
                f"isolation level (host {host_minimum}, plugin "
                f"{manifest.isolation.minimum})",
                "level_not_released", ("level_not_released",),
                audit_event="refused_no_backend")
        if _LEVEL not in manifest.isolation.supported:
            refuse(
                f"plugin does not support container isolation "
                f"(supported {list(manifest.isolation.supported)})",
                "isolation_unsupported", audit_event="refused_no_backend")

        # Capabilities vs manifest (fs/net/env are fixed by the guest
        # shape; broker capabilities do not exist yet).
        if manifest.capabilities.required:
            refuse(
                "required capabilities "
                f"{sorted(manifest.capabilities.required)} cannot be "
                "enforced without a broker; refusing to start",
                "capability_unavailable",
                audit_event="refused_capability")
        granted = _check_granted(granted_capabilities)
        undeclared = granted - set(manifest.capabilities.requested)
        if undeclared:
            refuse(
                f"capability grant {sorted(undeclared)} exceeds the "
                "manifest's requested capabilities",
                "capability_not_declared",
                audit_event="refused_capability")
        ungrantable = granted - _GRANTABLE_CAPABILITIES
        if ungrantable:
            refuse(
                f"capability grant {sorted(ungrantable)} cannot be "
                "provided by the container backend (no broker)",
                "capability_unavailable",
                audit_event="refused_capability")

        # Resources vs digest-bound runner limits.
        resources = manifest.resources
        runner_limits = bubblewrap_runner.limits
        mismatched = [
            name for name in ("memory_mib", "cpu_seconds", "pids",
                              "disk_mib")
            if getattr(resources, name) != getattr(runner_limits, name)
        ]
        if limits.max_frame_bytes != PLUGIN_MAX_FRAME_BYTES:
            mismatched.append("max_frame_bytes")
        if resources.output_bytes < PLUGIN_MAX_FRAME_BYTES:
            mismatched.append("output_bytes")
        if mismatched:
            refuse(
                f"manifest resources {mismatched} do not match the "
                "bubblewrap runner limits bound by the conformance "
                "report; construct the runner with the manifest's "
                "limits and re-run conformance",
                "limits_mismatch", ("limits_mismatch",),
                audit_event="refused_limits")

        payload_dir = record.artifact_path / "payload"
        if payload_dir.is_symlink() or not payload_dir.is_dir():
            raise RunnerError("verified payload directory is missing",
                              code="digest_mismatch")
        validated_config = _validate_config(manifest, config)

        # Gate: selection + decision, fixed codes preserved.
        try:
            report, decision = _gate(
                bubblewrap_runner, evidence, manifest=manifest,
                host_minimum=host_minimum, registry=registry,
                now=clock(), max_age_seconds=max_age_seconds,
                expected_host_id_hash=expected_host_id_hash)
        except RunnerError as exc:
            if audit_spool is not None:
                _audit_best_effort(
                    audit_spool, session_id=session_id,
                    principal=principal, generation=generation,
                    event="refused_no_backend", record=record,
                    report_digest=None)
            raise

        return cls(
            _TOKEN,
            manifest=manifest,
            payload_dir=payload_dir,
            config=validated_config,
            limits=limits,
            catalog=catalog,
            record=record,
            bubblewrap_runner=bubblewrap_runner,
            evidence=report,
            host_minimum=host_minimum,
            audit_spool=audit_spool,
            revocation_registry=revocation_registry,
            session_id=session_id,
            principal=principal,
            generation=generation,
            clock=clock,
            max_age_seconds=max_age_seconds,
            expected_host_id_hash=expected_host_id_hash,
            registry=registry,
            report_digest=report.report_digest,
            effective_capabilities=decision.effective_capabilities,
        )

    @property
    def session_id(self) -> str:
        return self._session_id

    @property
    def report_digest(self) -> str:
        return self._report_digest

    @property
    def effective_capabilities(self) -> frozenset:
        """Backend capabilities the gate verified (not plugin grants)."""
        return self._effective_capabilities

    # -- gate / revocation admission -----------------------------------

    def _gate_cache_key(self):
        """Every immutable input the gate binds, cheaply read.

        The stored evidence is the frozen report built at
        construction (a ``ConformanceRun`` is converted there), so
        its fields are the evidence identity; the runner digest is
        recomputed (sub-millisecond) so a changed runner
        configuration is a miss, never a masked allow. Any anomaly
        (tampered field types, unhashable values) raises and the
        caller falls back to full verification.
        """
        evidence = self._evidence
        limits = self._bwrap.limits
        resources = self._manifest.resources
        registry = self._registry
        return (
            evidence.report_digest,
            evidence.level,
            evidence.runner_digest,
            evidence.suite_digest,
            evidence.host_id_hash,
            evidence.created_at_epoch,
            evidence.declared_capabilities,
            # Full case/probe/evaluation values, snapshotted field
            # by field -- not the dataclass objects themselves,
            # whose identity shortcut in tuple equality would make
            # in-place tampering invisible to the key comparison.
            # Any content change is a miss and the full gate then
            # reports the tamper, never a hit.
            tuple(
                (case.case_id, case.status, case.level,
                 case.reason_code,
                 None if case.evidence is None else (
                     case.evidence.runner_digest,
                     case.evidence.suite_digest,
                     case.evidence.sentinel_requests,
                     case.evidence.sentinel_reads,
                     case.evidence.sentinel_writes,
                     case.evidence.sentinel_observed,
                     case.evidence.positive_control_passed,
                     case.evidence.exit_code,
                     case.evidence.denial_code,
                     case.evidence.exception_name))
                for case in evidence.cases),
            tuple(
                (probe.capability, probe.positive_status,
                 probe.negative_status, probe.runner_digest)
                for probe in evidence.probes),
            (evidence.evaluation.allowed,
             evidence.evaluation.target_level,
             evidence.evaluation.reasons,
             evidence.evaluation.passed_case_ids,
             evidence.evaluation.releasable_capabilities,
             evidence.evaluation.not_released_capabilities,
             evidence.evaluation.suite_digest,
             evidence.evaluation.runner_digests),
            self._bwrap.runner_digest(),
            self._bwrap.declared_capabilities,
            (limits.memory_mib, limits.cpu_seconds,
             limits.wall_seconds, limits.pids, limits.disk_mib,
             limits.output_bytes, limits.network_bytes),
            (resources.memory_mib, resources.cpu_seconds,
             resources.wall_seconds, resources.pids,
             resources.disk_mib, resources.output_bytes),
            self._manifest.isolation.minimum,
            tuple(self._manifest.isolation.supported),
            self._host_minimum,
            self._max_age,
            self._expected_host_id_hash
            if self._expected_host_id_hash is not None
            else host_identity_hash(),
            None if registry is None
            else (id(registry), registry.digest),
        )

    def _clear_gate_cache(self) -> None:
        with self._gate_cache_lock:
            self._gate_cache = None

    def _gate_now(self):
        """Re-verify the gate against the current clock.

        Returns ``(report, decision)`` or raises RunnerError with
        the gate's fixed code. Only an allow conclusion is cached
        (single entry, this instance), keyed on
        :meth:`_gate_cache_key`; a key change, a deadline pass, or
        any anomaly is a miss and a full ``evaluate_gate`` +
        ``select_untrusted_backend`` re-verification. The wall
        clock is consulted on every call: at or past the first
        instant the gate would refuse the report as expired
        (``created + max_age + 1``, matching the gate's integer
        age comparison), or before its future-skew window, the
        cache is cleared and the full gate refuses -- a hit can
        never extend the evidence. Refusals clear the cache and
        are never cached, so new evidence is never masked by an
        old refusal. Revocation is not part of this cache at all;
        :meth:`_admission_refusal` checks it on every call.
        """
        now = self._clock()
        created = getattr(self._evidence, "created_at_epoch", None)
        usable_clock = type(now) in (int, float) and now == now \
            and now not in (float("inf"), float("-inf"))
        in_window = usable_clock and type(created) is int \
            and created - FUTURE_SKEW_SECONDS <= now \
            < created + self._max_age + 1
        key = None
        if in_window:
            try:
                key = self._gate_cache_key()
                hash(key)
            except Exception:
                # Tampered/unreadable inputs: never allow from
                # cache; the full gate decides (fail-closed).
                key = None
                self._clear_gate_cache()
            if key is not None:
                with self._gate_cache_lock:
                    entry = self._gate_cache
                if entry is not None and entry[0] == key \
                        and now < entry[1]:
                    return entry[2], entry[3]
        else:
            # Expired, from the future, or an unusable clock:
            # drop any cached allow before the full gate refuses
            # with its fixed code.
            self._clear_gate_cache()
        try:
            report, decision = _gate(
                self._bwrap, self._evidence, manifest=self._manifest,
                host_minimum=self._host_minimum,
                registry=self._registry, now=now,
                max_age_seconds=self._max_age,
                expected_host_id_hash=self._expected_host_id_hash)
        except RunnerError:
            self._clear_gate_cache()
            raise
        if key is not None:
            # Store only if the keyed inputs are still the ones the
            # gate just evaluated (no concurrent change mid-check).
            try:
                unchanged = self._gate_cache_key() == key
            except Exception:
                unchanged = False
            deadline = min(now + _GATE_CACHE_TTL_SECONDS,
                           created + self._max_age + 1)
            if unchanged and now < deadline:
                with self._gate_cache_lock:
                    self._gate_cache = (key, deadline, report, decision)
        return report, decision

    def _is_revoked(self) -> bool:
        if self._revoked_local:
            return True
        registry = self._revocations
        return registry is not None and registry.is_revoked(
            session_id=self._session_id, principal=self._principal,
            generation=self._generation)

    def _admission_refusal(self) -> str | None:
        """Fixed refusal code for a new call right now, or None."""
        if self._is_revoked():
            return "revoked"
        try:
            self._gate_now()
        except RunnerError as exc:
            return exc.code
        return None

    def revoke(self) -> None:
        """Revoke this session: refuse new calls and terminate.

        Also records the revocation in the registry when one is
        configured. Shutdown/cleanup remains allowed afterwards.
        Idempotent; safe before start (start will then refuse).
        """
        self._revoked_local = True
        self._clear_gate_cache()
        if self._revocations is not None:
            self._revocations.revoke_session(self._session_id)
        with self._cond:
            state = self._state
        if state in ("ready", "draining", "starting"):
            self._teardown("revoked", crash=False)

    # -- lifecycle hooks -------------------------------------------------

    def _pre_spawn(self) -> None:
        refusal = self._admission_refusal()
        if refusal is not None:
            self._audit_refusal(refusal)
            raise RunnerError(
                f"container plugin admission refused: {refusal}",
                code=refusal, reasons=(refusal,))
        # Re-verify catalog digests immediately before the bind so
        # the verified bytes are the bound bytes (residual same-user
        # TOCTOU documented in the module docstring).
        try:
            record = self._catalog.verify(self.plugin_id)
        except CatalogError as exc:
            raise RunnerError(str(exc), code=exc.code) from None
        if record.sha256 != self._record.sha256:
            raise RunnerError(
                "plugin artifact changed since construction",
                code="digest_mismatch")
        if self._audit_spool is not None \
                and not self._audit_spool.can_start_new_job():
            raise RunnerError(
                "audit spool cannot accept records; refusing to run "
                "unaudited", code="audit_unavailable")

    def _spawn(self) -> None:
        parent_sock, child_sock = socket.socketpair()
        try:
            proc = self._bwrap.spawn_plugin(
                self._payload_dir, child_sock.fileno())
        except L2RunnerError as exc:
            parent_sock.close()
            child_sock.close()
            raise RunnerError(str(exc), code=exc.code) from None
        except OSError as exc:
            parent_sock.close()
            child_sock.close()
            raise RunnerError("failed to spawn container plugin guest",
                              code="io_error") from exc
        child_sock.close()
        self._proc = proc
        self._sock = parent_sock
        self._started_at = time.monotonic()

    def _guest_plugin_dir(self) -> str:
        return self._bwrap.plugin_guest_dir

    def _initialize_limits(self) -> dict:
        runner_limits = self._bwrap.limits
        return {
            "memory_mib": runner_limits.memory_mib,
            "fsize_bytes": runner_limits.disk_mib * 1024 * 1024,
            "nofile": 64,
        }

    def _post_start(self) -> None:
        # ``started`` means initialize/start actually acked. If the
        # spool cannot record it, tear down rather than run
        # unaudited (can_start_new_job was checked pre-spawn; this
        # covers a spool that broke in between).
        if self._audit_spool is not None:
            try:
                self._audit("started")
            except RunnerError:
                raise
            self._audit_started = True

    def _op_timeout(self, op: str) -> float:
        # wall_seconds (manifest and digest-bound runner limits)
        # caps each individual RPC; it is not a session lifetime.
        return min(super()._op_timeout(op),
                   float(self._manifest.resources.wall_seconds),
                   float(self._bwrap.limits.wall_seconds))

    def _before_call(self, op: str) -> str | None:
        if op == "stop":
            return None
        return self._admission_refusal()

    def _enqueue_item(self, event: PluginEvent):
        # Fast-path admission at enqueue; the worker re-checks
        # immediately before the RPC (see _before_call), so this is
        # an optimization, not the security boundary. A refusal here
        # also terminates the session: evidence/revocation no longer
        # releases continued execution.
        if type(event) is PluginEvent and self._is_revoked():
            with self._cond:
                self._counts["dropped_revoked"] += 1
                self._last_error_code = "revoked"
                live = self._state in ("ready", "draining")
            if live:
                # External revocation discovered at enqueue: the
                # session terminates, it is not left running.
                self._teardown("revoked", crash=False)
            return DeliveryOutcome("failed", "revoked")
        if type(event) is PluginEvent:
            with self._cond:
                ready = self._state == "ready"
                subscribed = event.type in self._manifest.event_types
            if ready and subscribed:
                refusal = self._admission_refusal()
                if refusal is not None:
                    with self._cond:
                        self._counts["failed"] += 1
                        self._last_error_code = refusal
                    self._teardown(refusal, crash=False)
                    return DeliveryOutcome("failed", refusal)
        return super()._enqueue_item(event)

    def health(self, timeout: float | None = None) -> RunnerHealth:
        # A health probe is a new RPC: refused after revocation/gate
        # expiry (snapshot only, no probe, session terminated by the
        # worker check if a probe was already queued).
        with self._cond:
            state = self._state
        if state in ("ready", "draining"):
            refusal = self._admission_refusal()
            if refusal is not None:
                with self._cond:
                    self._last_error_code = refusal
                self._teardown(refusal, crash=False)
                return RunnerHealth(
                    state=self.state, child_alive=self._child_alive(),
                    stats=self.stats(), last_error_code=refusal)
        return super().health(timeout)

    def drain(self, timeout: float | None = None) -> bool:
        with self._cond:
            state = self._state
        if state in ("ready", "draining"):
            refusal = self._admission_refusal()
            if refusal is not None:
                with self._cond:
                    self._last_error_code = refusal
                self._teardown(refusal, crash=False)
                return False
        return super().drain(timeout)

    def _kill_proc(self, proc) -> None:
        # Descendant-tree kill: group kill cannot reach a guest in
        # its own session/PID namespace, and a setsid descendant
        # escapes the group entirely.
        self._bwrap.kill_tree(proc.pid)

    def _on_teardown(self, code: str) -> None:
        if self._audit_spool is None or self._audit_terminal:
            return
        if code == "revoked":
            self._audit_terminal = True
            _audit_best_effort(
                self._audit_spool, session_id=self._session_id,
                principal=self._principal, generation=self._generation,
                event="revoked", record=self._record,
                report_digest=self._report_digest,
                duration_ms=self._duration_ms())
            return
        if not self._audit_started:
            return
        self._audit_terminal = True
        if code == "timeout":
            _audit_best_effort(
                self._audit_spool, session_id=self._session_id,
                principal=self._principal, generation=self._generation,
                event="deadline_exceeded", record=self._record,
                report_digest=self._report_digest,
                duration_ms=self._duration_ms())
        _audit_best_effort(
            self._audit_spool, session_id=self._session_id,
            principal=self._principal, generation=self._generation,
            event="terminated", record=self._record,
            report_digest=self._report_digest,
            duration_ms=self._duration_ms())

    def _after_shutdown(self, clean: bool) -> None:
        if self._audit_spool is None or not self._audit_started \
                or self._audit_terminal:
            return
        self._audit_terminal = True
        _audit_best_effort(
            self._audit_spool, session_id=self._session_id,
            principal=self._principal, generation=self._generation,
            event="finished" if clean else "terminated",
            record=self._record, report_digest=self._report_digest,
            duration_ms=self._duration_ms())

    # -- audit helpers ---------------------------------------------------

    def _duration_ms(self) -> int:
        if self._started_at is None:
            return 0
        return max(0, int((time.monotonic() - self._started_at) * 1000))

    def _audit(self, event: str) -> None:
        try:
            self._audit_spool.append(SpoolEvent(
                timestamp=datetime.now(timezone.utc).isoformat(
                    timespec="seconds"),
                call_id=self._session_id, event=event,
                principal=self._principal, generation=self._generation,
                level=_LEVEL, artifact_digest=self._record.sha256,
                policy_digest=self._report_digest,
                reserved_memory_mib=self._bwrap.limits.memory_mib,
                duration_ms=self._duration_ms(),
                plugin_id=self.plugin_id, plugin_version=self.version))
        except SpoolError as exc:
            raise RunnerError(
                "audit spool refused the record; refusing to run "
                "unaudited", code="audit_unavailable") from exc

    def _audit_refusal(self, code: str) -> None:
        if self._audit_spool is None:
            return
        event = "revoked" if code == "revoked" else "refused_no_backend"
        _audit_best_effort(
            self._audit_spool, session_id=self._session_id,
            principal=self._principal, generation=self._generation,
            event=event, record=self._record,
            report_digest=self._report_digest)


def _check_granted(granted_capabilities) -> frozenset:
    if type(granted_capabilities) not in (tuple, list, set, frozenset):
        raise RunnerError("granted_capabilities must be a collection",
                          code="invalid_config")
    granted = frozenset(granted_capabilities)
    if any(type(name) is not str for name in granted):
        raise RunnerError("granted capability names must be strings",
                          code="invalid_config")
    return granted


def _gate(bubblewrap_runner, evidence, *, manifest, host_minimum,
          registry, now, max_age_seconds, expected_host_id_hash):
    """Gate decision + backend selection; RunnerError on refusal."""
    try:
        report, decision = evaluate_gate(
            bubblewrap_runner, evidence, registry, now=now,
            max_age_seconds=max_age_seconds,
            expected_host_id_hash=expected_host_id_hash)
        if not decision.allowed:
            raise ConformanceGateError(
                "container conformance gate refused: "
                + ", ".join(decision.reasons),
                code=decision.primary_code, reasons=decision.reasons)
        # Selection applies level/supported rules to the single gated
        # candidate; there is no weaker candidate to fall through to.
        select_untrusted_backend(
            bubblewrap_runner, report,
            host_minimum=host_minimum,
            plugin_minimum=manifest.isolation.minimum,
            supported_levels=manifest.isolation.supported,
            registry=registry, now=now,
            max_age_seconds=max_age_seconds,
            expected_host_id_hash=expected_host_id_hash)
    except ConformanceGateError as exc:
        raise RunnerError(str(exc), code=exc.code,
                          reasons=exc.reasons) from None
    except PolicyError as exc:
        raise RunnerError(str(exc), code=exc.code) from None
    return report, decision


def _audit_best_effort(spool, *, session_id, principal, generation,
                       event, record, report_digest, duration_ms=0):
    """Append a refusal/terminal audit event; never mask the refusal.

    Duplicate (call_id, event) with identical fields is idempotent
    in the spool; a conflicting duplicate or a broken spool is
    swallowed here only -- the start path uses the strict append.
    """
    try:
        spool.append(SpoolEvent(
            timestamp=datetime.now(timezone.utc).isoformat(
                timespec="seconds"),
            call_id=session_id, event=event, principal=principal,
            generation=generation, level=_LEVEL,
            artifact_digest=record.sha256,
            policy_digest=report_digest or ("0" * 64),
            duration_ms=duration_ms,
            plugin_id=record.plugin_id,
            plugin_version=str(record.manifest.version)))
    except (SpoolError, ValueError):
        pass


def open_plugin_runner(catalog: PluginCatalog, plugin_id: str, *,
                       host_minimum: str = "subprocess",
                       bubblewrap_runner=None, evidence=None,
                       config: dict | None = None,
                       limits: RunnerLimits | None = None,
                       **container_kwargs):
    """Route by isolation minimum; never downgrade.

    ``max(host_minimum, manifest minimum)`` at or below
    ``subprocess`` keeps the trusted subprocess path (container
    arguments are then refused if supplied, so a caller cannot
    believe it got container isolation it did not ask the manifest
    for). ``container`` goes through the gated
    :class:`ContainerPluginRunner`; ``microvm`` is refused
    ``level_not_released``. The manifest peek here is routing only;
    the chosen runner re-verifies catalog state and digests.
    """
    if not isinstance(catalog, PluginCatalog):
        raise RunnerError("catalog must be PluginCatalog",
                          code="invalid_config")
    if host_minimum not in _RANK:
        raise RunnerError("unknown host_minimum", code="invalid_config")
    entry = catalog.get(plugin_id)
    if entry is None:
        raise RunnerError(f"unknown plugin {plugin_id!r}",
                          code="not_found")
    manifest = entry.active.manifest
    required = max(_RANK[host_minimum],
                   _RANK[manifest.isolation.minimum])
    if required > _RANK[_LEVEL]:
        raise RunnerError(
            "container evidence does not release microVM isolation",
            code="level_not_released", reasons=("level_not_released",))
    if required == _RANK[_LEVEL]:
        return ContainerPluginRunner.from_catalog(
            catalog, plugin_id, bubblewrap_runner=bubblewrap_runner,
            evidence=evidence, config=config, limits=limits,
            host_minimum=host_minimum, **container_kwargs)
    if bubblewrap_runner is not None or evidence is not None \
            or container_kwargs:
        raise RunnerError(
            "container arguments supplied for a subprocess-minimum "
            "plugin; raise host_minimum to container if container "
            "isolation is intended", code="invalid_config")
    return SubprocessPluginRunner.from_catalog(
        catalog, plugin_id, config=config, limits=limits,
        host_minimum=host_minimum)
