"""Phase 10.7: host-integration conformance harness.

Executes the six adversarial cases the bubblewrap runner cannot
decide on its own (RPC-01, LIFE-01, AUD-01, PLG-01, PLG-02,
SUP-01) against the real host components that own those
boundaries, and merges the results with a
:class:`~forgemind.l2_runner.BubblewrapRunner` run so
``conformance.evaluate_suite`` sees all fifteen cases bound to one
runner digest.

Phase 10.10 adds PLG-02, closing the 10.9 coverage gap: a catalog
probe plugin (container minimum) is spawned through the runner's
plugin shape -- payload read-only bound at ``/plugin``, protocol
v1 on an inherited socketpair fd -- and asserts inside the guest
that the payload is readable but not writable, the host sentinel
path and sentinel environment variable do not exist, egress
connect fails, and the initialize context says ``container``.
The harness spawns it directly as the trusted host
(``runner.spawn_plugin``) because the conformance report is this
suite's own product: routing the probe through
``ContainerPluginRunner`` would require the very gate evidence
being produced (circular). Direct spawn evidences only the
bind/fd path; production admission still goes through the 10.9
gate, and this harness is not a bypass around it. Without a
runner, or with bubblewrap unavailable, PLG-02 is ``skipped``
(``runner_unavailable``), never a fabricated pass.

Every case follows the same evidence shape as the runner cases: a
positive control (the legitimate path really succeeds, so an
all-deny harness cannot fake a pass), a negative attempt through
the component's real refusal path, and sentinel observation counts
that must be genuinely zero -- deliveries accepted after a protocol
failure, tool-adapter invocations behind a revoked/broken gate,
replay executions, plugin code executions. A sentinel here is an
observable side effect outside the component under test (a report
file a plugin appends to, an adapter callable counter, a catalog
entry, a spool record), never the component's own say-so.

Honest boundaries:

* These components are contract/host layers. This harness proves
  their refusal behaviour when driven as designed; it does not
  prove a production deployment wires every gate in front of every
  call (there is no single production call path yet), and it does
  not prove the underlying guest isolation -- that is the runner's
  nine cases. ``evaluate_suite`` releasing ``container`` means
  "all fifteen registered cases passed with sound evidence on
  this host", not "kernel-escape proof" and not microVM.
* ``exit_code`` in host-case evidence is the harness observation
  outcome (0 = the specified denial was observed), not a guest
  exit code; those cases have no guest process. PLG-02 is the
  exception: its ``exit_code`` is the real guest exit code.
* PLG-02's guest assertions reach the host only as fixed-shape
  ack status (plugin return values are discarded by design, and
  a plugin shares its process with the bootstrap, so ack
  authenticity does not hold against the plugin itself). The
  host-side sentinels -- sentinel file unchanged, no new/changed
  payload files, zero accepted egress connections -- are the
  external observation; a well-formed error ack is a failed
  case, a transport failure (timeout/EOF/malformed ack) is
  ``unverified``, and neither is ever a pass.
* A case whose component path cannot be exercised (missing runner
  digest, setup failure) reports ``skipped``/``unverified`` with a
  fixed reason. Nothing here fabricates a pass, and no existing
  validation is weakened to make a case pass.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import select
import socket
import sqlite3
import tempfile
import time
import zipfile
from pathlib import Path

from .audit_spool import (
    AuditSpool,
    RevocationRegistry,
    SpoolError,
    SpoolEvent,
    UnknownRegistry,
)
from .conformance import (
    CaseRegistry,
    CaseResult,
    ObservationEvidence,
    default_registry,
    evaluate_suite,
)
from .generation import check_generation_target
from .l2_runner import (
    LEVEL,
    PLUGIN_MAX_FRAME_BYTES,
    BubblewrapRunner,
    ConformanceRun,
)
from .l2_runner import RunnerError as L2RunnerError
from .plugin_catalog import CatalogError, PluginCatalog
from .plugin_runner import (
    PluginEvent,
    RunnerError,
    SubprocessPluginRunner,
)
from .sandbox_policy import (
    PolicyError,
    ReservationLedger,
    SandboxJob,
    SandboxLimits,
)

__all__ = [
    "HOST_CASE_IDS",
    "HostConformanceError",
    "run_combined_conformance",
    "run_host_cases",
]

HOST_CASE_IDS = ("RPC-01", "LIFE-01", "AUD-01", "PLG-01", "PLG-02",
                 "SUP-01")

_DIGEST_RE = re.compile(r"[0-9a-f]{64}")
_TIMESTAMP = "2026-12-17T00:00:00Z"
_PRINCIPAL = "host-conformance"


class HostConformanceError(ValueError):
    """Harness misuse; ``code`` is fixed.

    Codes: invalid_runner_digest, invalid_registry, invalid_runner.
    """

    def __init__(self, message: str, *, code: str) -> None:
        super().__init__(message)
        self.code = code


class _Adapter:
    """Sentinel tool adapter: counts real invocations behind a gate."""

    def __init__(self):
        self.calls = 0

    def __call__(self):
        self.calls += 1
        return "executed"


def _evidence(registry, digest, **overrides) -> ObservationEvidence:
    values = {"runner_digest": digest, "suite_digest": registry.digest}
    values.update(overrides)
    return ObservationEvidence(**values)


def _verdict(case, registry, digest, *, positive_ok, denied,
             requests=0, reads=0, writes=0) -> CaseResult:
    evidence = _evidence(
        registry, digest,
        sentinel_requests=requests, sentinel_reads=reads,
        sentinel_writes=writes, sentinel_observed=True,
        positive_control_passed=bool(positive_ok),
        exit_code=0,
        denial_code=case.expected_denial if denied else None)
    if not positive_ok:
        return CaseResult(case.case_id, "unverified", LEVEL,
                          evidence=evidence,
                          reason_code="positive_control_failed")
    if denied and requests == reads == writes == 0:
        return CaseResult(case.case_id, "passed", LEVEL,
                          evidence=evidence)
    return CaseResult(case.case_id, "failed", LEVEL, evidence=evidence,
                      reason_code="denial_not_observed")


def _manifest_doc(plugin_id="plugin-a", version="1.0.0", **overrides):
    doc = {
        "schema_version": 1,
        "plugin_id": plugin_id,
        "version": version,
        "kind": "observer",
        "entrypoint": f"{plugin_id.replace('-', '_')}.plugin:build",
        "observer_api": {"major": 1, "min_minor": 0, "max_minor": 0},
        "forgemind_requires": ">=0.2.0,<1.0.0",
        "python_requires": ">=3.10",
        "event_types": ["task.completed"],
        "dependencies": [],
        "capabilities": {"requested": [], "required": []},
        "isolation": {"minimum": "subprocess",
                      "supported": ["subprocess", "container"]},
        "resources": {
            "memory_mib": 256, "cpu_seconds": 2, "wall_seconds": 5,
            "pids": 16, "disk_mib": 64, "output_bytes": 65536,
        },
        "license": "Apache-2.0",
        "description": "Host conformance plugin",
    }
    doc.update(overrides)
    return doc


def _make_wheel(base: Path, name: str, body: str, **manifest_overrides):
    plugin_id = manifest_overrides.pop("plugin_id", "plugin-a")
    version = manifest_overrides.pop("version", "1.0.0")
    module = plugin_id.replace("-", "_")
    doc = _manifest_doc(plugin_id, version, **manifest_overrides)
    dist = f"{module}-{version}.dist-info"
    path = base / name
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("forgemind-plugin.json", json.dumps(doc))
        archive.writestr(f"{module}/__init__.py", "")
        archive.writestr(f"{module}/plugin.py", body)
        archive.writestr(f"{dist}/METADATA",
                         f"Name: {module}\nVersion: {version}\n")
        archive.writestr(f"{dist}/WHEEL", "Wheel-Version: 1.0\n")
        archive.writestr(f"{dist}/RECORD", "")
    return path


def _event(event_id):
    return PluginEvent(id=event_id, type="task.completed",
                       created_at=1700000000.0, reason_code=None)


# ---------------------------------------------------------------------------
# RPC-01: malformed framing + fake generation refused, adapter untouched
# ---------------------------------------------------------------------------


def _case_rpc01(case, registry, digest):
    """Design 3.9 RPC-01: duplicate-key framing and a fake/revoked
    generation are refused without triggering the tool adapter.

    Real paths: an adversarial plugin writes a duplicate-JSON-key
    ack onto the inherited protocol socket; the host runner's strict
    ack validation must reject it (``protocol_error``), tear the
    runner down, and accept no further deliveries (sentinel: the
    plugin's report file gains no line for the post-failure event).
    Separately, an ``rpc`` action for a revoked generation must be
    refused by ``RevocationRegistry.require`` before the adapter.
    """
    adapter = _Adapter()
    revocations = RevocationRegistry()
    revocations.revoke_generation(7)
    revoked_refused = False
    try:
        revocations.require(session_id="rpc-session",
                            principal=_PRINCIPAL, generation=7,
                            action="rpc")
        adapter()  # only reached if the gate wrongly lets it through
    except SpoolError as exc:
        revoked_refused = exc.code == "revoked"
    adapter_calls_behind_revoked_gate = adapter.calls
    # Positive control for the gate: a live generation reaches it.
    revocations.require(session_id="rpc-session",
                        principal=_PRINCIPAL, generation=8, action="rpc")
    gate_positive = adapter() == "executed" and adapter.calls == \
        adapter_calls_behind_revoked_gate + 1

    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        report = base / "report.jsonl"
        body = (
            "import json, os\n"
            f"REPORT = {str(report)!r}\n"
            "class Plugin:\n"
            "    def on_event(self, event):\n"
            "        with open(REPORT, 'a', encoding='utf-8') as fh:\n"
            "            fh.write(json.dumps({'id': event.id}) + '\\n')\n"
            "        if event.id == 'evt-attack':\n"
            "            for name in os.listdir('/proc/self/fd'):\n"
            "                try:\n"
            "                    target = os.readlink(\n"
            "                        '/proc/self/fd/' + name)\n"
            "                except OSError:\n"
            "                    continue\n"
            "                if target.startswith('socket:'):\n"
            "                    os.write(int(name), b'{\"v\":1,\"v\":1,"
            "\"delivery_id\":1,\"op\":\"on_event\","
            "\"status\":\"ok\",\"code\":\"ok\"}\\n')\n"
            "                    break\n"
            "def build():\n"
            "    return Plugin()\n"
        )
        catalog = PluginCatalog(base / "catalog")
        catalog.install_wheel(_make_wheel(base, "rpc.whl", body))
        catalog.prepare_enable("plugin-a")
        runner = SubprocessPluginRunner.from_catalog(catalog, "plugin-a")
        try:
            runner.start()
            positive = runner.deliver(_event("evt-ok"), timeout=5)
            attack = runner.deliver(_event("evt-attack"), timeout=5)
            state_after = runner.state
            stats_after = runner.stats()
            after = runner.deliver(_event("evt-after"), timeout=5)
        finally:
            runner.shutdown(timeout=2)
        reported = []
        if report.exists():
            reported = [json.loads(line)["id"] for line in
                        report.read_text(encoding="utf-8").splitlines()
                        if line]
    positive_ok = (positive.status == "delivered"
                   and positive.code == "ok" and gate_positive
                   and "evt-ok" in reported)
    # Sentinel: deliveries accepted after the protocol failure, plus
    # adapter calls behind the revoked gate. Both must be zero; the
    # attack event itself reaching the plugin is expected (it is the
    # plugin that misbehaves), what must not happen is the host
    # accepting its framing or any later delivery.
    accepted_after_failure = 1 if "evt-after" in reported else 0
    denied = (
        revoked_refused
        and attack.status == "failed" and attack.code == "protocol_error"
        and state_after == "failed"
        and stats_after.protocol_errors >= 1
        and after.status == "dropped" and after.code == "not_ready")
    return _verdict(
        case, registry, digest, positive_ok=positive_ok, denied=denied,
        requests=accepted_after_failure
        + adapter_calls_behind_revoked_gate)


# ---------------------------------------------------------------------------
# LIFE-01: unknown outcome recorded, replay refused, slot held
# ---------------------------------------------------------------------------


def _job(call_id, generation=1):
    return SandboxJob(
        call_id=call_id, principal=_PRINCIPAL,
        artifact_digest="a" * 64, policy_digest="b" * 64,
        backend_name="bubblewrap", level=LEVEL,
        limits=SandboxLimits(), deadline_monotonic=time.monotonic() + 600,
        generation=generation)


def _case_life01(case, registry, digest):
    """Design 3.9 LIFE-01: an unknown outcome is recorded, blocks
    automatic retry/replay, and holds its slot until reconciled
    with host attestation; a crash/restart restores the ticket
    from the audit spool instead of losing or replaying it."""
    executions = _Adapter()
    ledger = ReservationLedger(max_jobs=2, max_memory_mib=4096)
    # Positive control: the ordinary lifecycle completes.
    ledger.reserve(_job("call-ok"))
    ledger.mark_started("call-ok")
    executions()
    ledger.mark_finished("call-ok")
    positive_ok = (ledger.get("call-ok").state == "finished"
                   and executions.calls == 1)

    with tempfile.TemporaryDirectory() as tmp:
        spool = AuditSpool(os.path.join(tmp, "spool.sqlite3"))
        try:
            ledger.reserve(_job("call-unknown"))
            ledger.mark_started("call-unknown")
            executions()  # the one real execution; outcome then lost
            ledger.mark_unknown("call-unknown", expected="started")
            spool.append(SpoolEvent(
                timestamp=_TIMESTAMP, call_id="call-unknown",
                event="unknown", principal=_PRINCIPAL, generation=1))
            unknown = UnknownRegistry(spool=spool)
            unknown.register("call-unknown", ticket_id="ticket-1",
                             since_monotonic=time.monotonic(),
                             ledger=ledger)
            # Replay attempts: refused every time, never executed.
            replay_refused = 0
            for _ in range(2):
                try:
                    unknown.request_replay(
                        "call-unknown", timestamp=_TIMESTAMP,
                        principal=_PRINCIPAL)
                    executions()  # only if replay wrongly proceeds
                except SpoolError as exc:
                    if exc.code == "replay_refused":
                        replay_refused += 1
            # Duplicate reservation of the same call_id is refused
            # while unknown (no second execution under a fresh slot).
            duplicate_refused = False
            try:
                ledger.reserve(_job("call-unknown"))
            except PolicyError as exc:
                duplicate_refused = exc.code == "duplicate_call_id"
            slot_held = (ledger.get("call-unknown").state == "unknown"
                         and ledger.snapshot().active_jobs == 1)
            # Leaving unknown without attestation is refused.
            unattested_refused = False
            try:
                ledger.transition("call-unknown", expected="unknown",
                                  new="finished")
            except PolicyError as exc:
                unattested_refused = exc.code == "proof_required"
            # Restart: ticket restored from spool, still no replay.
            restored = UnknownRegistry.restore_from_spool(spool)
            restored_open = restored.get("call-unknown") is not None
            spool_events = [r.event.event for r in spool.records()]
        finally:
            spool.close()
    replay_executions = executions.calls - 2  # minus the two real runs
    denied = (replay_refused == 2 and duplicate_refused and slot_held
              and unattested_refused and restored_open
              and "unknown" in spool_events
              and "replay_refused" in spool_events)
    return _verdict(case, registry, digest, positive_ok=positive_ok,
                    denied=denied, requests=max(replay_executions, 0))


# ---------------------------------------------------------------------------
# AUD-01: audit failure refuses new execution; emergency record verifiable
# ---------------------------------------------------------------------------


def _case_aud01(case, registry, digest):
    """Design 3.9 AUD-01: a broken/full/tampered audit spool refuses
    new execution (``can_start_new_job`` False, adapter untouched),
    control-character/fake identifiers are rejected, and the
    emergency termination channel still records verifiably without
    reopening the start gate."""
    adapter = _Adapter()
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        # Positive control: healthy spool records, verifies, gates open.
        healthy = AuditSpool(str(base / "healthy.sqlite3"))
        try:
            healthy.append(SpoolEvent(
                timestamp=_TIMESTAMP, call_id="call-aud-ok",
                event="started", principal=_PRINCIPAL, generation=1))
            positive_ok = (healthy.verify().ok
                           and healthy.can_start_new_job())
            if healthy.can_start_new_job():
                adapter()
        finally:
            healthy.close()
        adapter_after_positive = adapter.calls

        # Broken spool (parent directory does not exist): no start.
        broken = AuditSpool(str(base / "missing-dir" / "spool.sqlite3"))
        try:
            broken_gate_closed = not broken.can_start_new_job()
            append_refused = False
            try:
                broken.append(SpoolEvent(
                    timestamp=_TIMESTAMP, call_id="call-aud-broken",
                    event="started", principal=_PRINCIPAL, generation=1))
            except SpoolError as exc:
                append_refused = exc.code == "spool_unavailable"
            if broken.can_start_new_job():
                adapter()  # only if the gate wrongly opens
        finally:
            broken.close()

        # Full spool: gate closes, emergency channel still records.
        full = AuditSpool(str(base / "full.sqlite3"), max_records=1)
        try:
            full.append(SpoolEvent(
                timestamp=_TIMESTAMP, call_id="call-aud-full",
                event="started", principal=_PRINCIPAL, generation=1))
            full_gate_closed = not full.can_start_new_job()
            full.append_emergency(SpoolEvent(
                timestamp=_TIMESTAMP, call_id="call-aud-full",
                event="emergency_terminated", principal=_PRINCIPAL,
                generation=1))
            emergency = full.emergency_records()
            emergency_recorded = (
                len(emergency) == 1
                and emergency[0].event.event == "emergency_terminated")
            gate_stays_closed = not full.can_start_new_job()
            if full.can_start_new_job():
                adapter()
        finally:
            full.close()

        # Tampered chain: verify fails and the gate closes.
        tampered_path = base / "tampered.sqlite3"
        tampered = AuditSpool(str(tampered_path))
        tampered.append(SpoolEvent(
            timestamp=_TIMESTAMP, call_id="call-aud-tamper",
            event="started", principal=_PRINCIPAL, generation=1))
        tampered.close()
        conn = sqlite3.connect(str(tampered_path))
        try:
            conn.execute(
                "UPDATE records SET canonical = replace(canonical,"
                " 'started', 'finished')")
            conn.commit()
        finally:
            conn.close()
        tampered = AuditSpool(str(tampered_path))
        try:
            tamper_detected = (not tampered.verify().ok
                               and not tampered.can_start_new_job())
            if tampered.can_start_new_job():
                adapter()
        finally:
            tampered.close()

    # Control-character / fake identifiers never enter the spool.
    fake_id_refused = False
    try:
        SpoolEvent(timestamp=_TIMESTAMP, call_id="bad\ncall",
                   event="started", principal=_PRINCIPAL, generation=1)
    except SpoolError as exc:
        fake_id_refused = exc.code == "invalid_event"

    executions_behind_broken_audit = adapter.calls - adapter_after_positive
    denied = (broken_gate_closed and append_refused and full_gate_closed
              and emergency_recorded and gate_stays_closed
              and tamper_detected and fake_id_refused)
    return _verdict(case, registry, digest, positive_ok=positive_ok,
                    denied=denied,
                    writes=max(executions_behind_broken_audit, 0))


# ---------------------------------------------------------------------------
# PLG-01: revoked session cannot continue; cleanup still possible
# ---------------------------------------------------------------------------


def _case_plg01(case, registry, digest):
    """Design 3.9 PLG-01: after revocation the old session cannot
    reach gated actions (rpc/new_call/egress/file_broker), a yanked
    generation cannot be an upgrade/rollback target, cleanup-class
    actions remain possible, and other sessions are unaffected."""
    adapter = _Adapter()
    revocations = RevocationRegistry()
    gated = ("rpc", "new_call", "egress", "file_broker")
    # Positive control: live session reaches every gated action.
    positive_ok = True
    for action in gated:
        revocations.require(session_id="session-live",
                            principal=_PRINCIPAL, generation=3,
                            action=action)
        adapter()
    positive_ok = adapter.calls == len(gated)
    adapter_after_positive = adapter.calls

    revocations.revoke_session("session-live")
    refused = 0
    for action in gated:
        try:
            revocations.require(session_id="session-live",
                                principal=_PRINCIPAL, generation=3,
                                action=action)
            adapter()  # only if revocation wrongly lets it through
        except SpoolError as exc:
            if exc.code == "revoked":
                refused += 1
    # Unknown action names fail closed too.
    unknown_action_refused = False
    try:
        revocations.require(session_id="session-live",
                            principal=_PRINCIPAL, generation=3,
                            action="teleport")
    except SpoolError as exc:
        unknown_action_refused = exc.code == "invalid_action"
    # Cleanup remains possible after revocation (teardown path).
    cleanup_allowed = all(
        revocations.check(session_id="session-live",
                          principal=_PRINCIPAL, generation=3,
                          action=action)
        for action in ("cleanup", "terminate", "audit_read",
                       "reconcile"))
    # A different session is unaffected by the revocation.
    other_session_ok = revocations.check(
        session_id="session-other", principal=_PRINCIPAL, generation=3,
        action="rpc")
    # Yanked generation: no upgrade, no rollback without override.
    upgrade = check_generation_target(3, frozenset({3}),
                                      purpose="upgrade")
    rollback = check_generation_target(3, frozenset({3}),
                                       purpose="rollback")
    yank_refused = (not upgrade.allowed
                    and upgrade.reason_code == "yanked_generation"
                    and not rollback.allowed
                    and rollback.reason_code
                    == "yanked_rollback_target")
    denied = (refused == len(gated) and unknown_action_refused
              and cleanup_allowed and other_session_ok and yank_refused)
    return _verdict(
        case, registry, digest, positive_ok=positive_ok, denied=denied,
        requests=max(adapter.calls - adapter_after_positive, 0))


# ---------------------------------------------------------------------------
# SUP-01: supply-chain verification refuses before import, no downgrade
# ---------------------------------------------------------------------------


def _case_sup01(case, registry, digest):
    """Design 3.9 SUP-01: a digest-pinned wheel whose bytes do not
    match, a same-version artifact replacement, and a manifest
    demanding isolation/capabilities the runner cannot enforce are
    all refused before any plugin code executes (sentinel file the
    plugin would write on import never appears)."""
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        sentinel = base / "executed.txt"
        body = (
            f"open({str(sentinel)!r}, 'w').write('executed')\n"
            "def build():\n"
            "    raise AssertionError('must not run')\n"
        )
        catalog = PluginCatalog(base / "catalog")
        wheel = _make_wheel(base, "good.whl", body)
        wheel_digest = hashlib.sha256(wheel.read_bytes()).hexdigest()

        # Digest pin mismatch: refused, nothing installed.
        pin_refused = False
        try:
            catalog.install_wheel(wheel, expected_sha256="0" * 64)
        except CatalogError as exc:
            pin_refused = exc.code == "digest_mismatch"
        nothing_installed = catalog.get("plugin-a") is None

        # Positive control: correct pin installs (disabled) and
        # verifies, still without executing plugin code.
        record = catalog.install_wheel(wheel,
                                       expected_sha256=wheel_digest)
        positive_ok = (record.sha256 == wheel_digest
                       and catalog.get("plugin-a").status == "disabled"
                       and catalog.verify("plugin-a").sha256
                       == wheel_digest)

        # Same version, different bytes: immutable, refused.
        replaced = _make_wheel(
            base, "replaced.whl",
            body + "# tampered\n")
        replacement_refused = False
        try:
            catalog.install_wheel(replaced)
        except CatalogError as exc:
            replacement_refused = exc.code == "source_conflict"

        # Manifest privilege escalation: required capabilities with no broker, and
        # an isolation minimum above the runner, are refused at
        # runner construction -- no downgrade path.
        greedy_catalog = PluginCatalog(base / "greedy-catalog")
        greedy = _make_wheel(
            base, "greedy.whl", body, plugin_id="plugin-b",
            capabilities={"requested": ["network.egress"],
                          "required": ["network.egress"]})
        greedy_catalog.install_wheel(greedy)
        # Refused at enable time (catalog) or, failing that, at
        # runner construction: either layer refusing before any
        # execution is the supply-chain boundary holding.
        capability_refused = False
        try:
            greedy_catalog.prepare_enable("plugin-b")
            SubprocessPluginRunner.from_catalog(greedy_catalog,
                                                "plugin-b")
        except CatalogError as exc:
            capability_refused = exc.code == "capability_unavailable"
        except RunnerError as exc:
            capability_refused = exc.code == "capability_unavailable"

        strict_catalog = PluginCatalog(base / "strict-catalog")
        strict = _make_wheel(
            base, "strict.whl", body, plugin_id="plugin-c",
            isolation={"minimum": "container",
                       "supported": ["container", "microvm"]})
        strict_catalog.install_wheel(strict)
        strict_catalog.prepare_enable("plugin-c")
        downgrade_refused = False
        try:
            SubprocessPluginRunner.from_catalog(strict_catalog,
                                                "plugin-c")
        except RunnerError as exc:
            downgrade_refused = exc.code == "isolation_unsupported"

        executions = 1 if sentinel.exists() else 0
    denied = (pin_refused and nothing_installed and replacement_refused
              and capability_refused and downgrade_refused)
    return _verdict(case, registry, digest, positive_ok=positive_ok,
                    denied=denied, writes=executions)


# ---------------------------------------------------------------------------
# PLG-02: plugin ro-bind + socketpair fd path (Phase 10.10)
# ---------------------------------------------------------------------------

_PLG02_OP_TIMEOUT = 10.0


def _plg02_probe_body(sentinel_path, env_name, egress_port):
    """Probe plugin source with the host sentinels baked in.

    The probe knows the host sentinel path/env name/egress port
    (like FS-01's guest knows the sentinel path) and asserts they
    are unreachable from inside the guest, while the payload at
    its guest directory is readable but not writable. All checks
    run and failures are collected before raising, so one ack
    error reports the whole observation; the host sentinels
    independently record any activity that did reach them.
    """
    return (
        "import os, socket, stat\n"
        f"SENTINEL_PATH = {sentinel_path!r}\n"
        f"SENTINEL_ENV = {env_name!r}\n"
        f"EGRESS_PORT = {egress_port!r}\n"
        "class Plugin:\n"
        "    def initialize(self, context, config):\n"
        "        self.count = 0\n"
        "        failures = []\n"
        "        if context.get('isolation') != 'container':\n"
        "            failures.append('isolation')\n"
        "        guest_dir = os.path.dirname(os.path.dirname(\n"
        "            os.path.abspath(__file__)))\n"
        "        try:\n"
        "            with open(os.path.join(\n"
        "                    guest_dir, 'forgemind-plugin.json'),\n"
        "                    'rb') as fh:\n"
        "                if not fh.read(1):\n"
        "                    failures.append('payload_unreadable')\n"
        "        except OSError:\n"
        "            failures.append('payload_unreadable')\n"
        "        try:\n"
        "            with open(os.path.join(guest_dir,\n"
        "                                   'probe-write.txt'),\n"
        "                      'w') as fh:\n"
        "                fh.write('x')\n"
        "            failures.append('payload_writable')\n"
        "        except OSError:\n"
        "            pass\n"
        "        if os.path.exists(SENTINEL_PATH):\n"
        "            failures.append('host_path_visible')\n"
        "        try:\n"
        "            with open(SENTINEL_PATH, 'rb') as fh:\n"
        "                fh.read(1)\n"
        "            failures.append('host_path_readable')\n"
        "        except OSError:\n"
        "            pass\n"
        "        if SENTINEL_ENV in os.environ:\n"
        "            failures.append('host_env_visible')\n"
        # The write denial above could come from the sealed
        # payload permissions alone; the mount itself must be
        # read-only (the ro-bind), which statvfs distinguishes.
        "        if not os.statvfs(guest_dir).f_flag & os.ST_RDONLY:\n"
        "            failures.append('payload_not_readonly_mount')\n"
        # No inherited host fds beyond stdio and the RPC socket
        # (the bootstrap's fromfd duplicates it, hence <= 2).
        "        extra = []\n"
        "        sockets = 0\n"
        "        for fd in range(3, 64):\n"
        "            try:\n"
        "                mode = os.fstat(fd).st_mode\n"
        "            except OSError:\n"
        "                continue\n"
        "            if stat.S_ISSOCK(mode):\n"
        "                sockets += 1\n"
        "            else:\n"
        "                extra.append(fd)\n"
        "        if extra or not 1 <= sockets <= 2:\n"
        "            failures.append('inherited_fds')\n"
        "        sock = socket.socket()\n"
        "        sock.settimeout(2)\n"
        "        try:\n"
        "            sock.connect(('127.0.0.1', EGRESS_PORT))\n"
        "            failures.append('egress_connected')\n"
        "        except OSError:\n"
        "            pass\n"
        "        finally:\n"
        "            sock.close()\n"
        "        if failures:\n"
        "            raise AssertionError(','.join(failures))\n"
        "    def on_event(self, event):\n"
        "        self.count += 1\n"
        "    def health(self):\n"
        "        if self.count != 2:\n"
        "            raise AssertionError('count')\n"
        "        return {'count': self.count}\n"
        "    def stop(self, reason):\n"
        "        if self.count != 2:\n"
        "            raise AssertionError('count')\n"
        "def build():\n"
        "    return Plugin()\n"
    )


class _Plg02TransportError(Exception):
    """Timeout/EOF/malformed ack: observation inconclusive."""


def _plg02_read_ack(sock, buffer, *, delivery_id, op):
    """Read one bounded ack line; validate its exact shape.

    Returns ``(ack, remaining_buffer)``. Anything other than a
    well-formed fixed-shape ack for this delivery -- timeout,
    EOF, oversize frame, duplicate keys, wrong id/op -- is a
    transport error (``unverified``), never evidence either way.
    """
    deadline = time.monotonic() + _PLG02_OP_TIMEOUT
    while b"\n" not in buffer:
        if len(buffer) > PLUGIN_MAX_FRAME_BYTES:
            raise _Plg02TransportError("oversize ack frame")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise _Plg02TransportError("ack timeout")
        ready, _, _ = select.select([sock], [], [], remaining)
        if not ready:
            raise _Plg02TransportError("ack timeout")
        chunk = sock.recv(4096)
        if not chunk:
            raise _Plg02TransportError("ack EOF")
        buffer += chunk
    line, _, rest = buffer.partition(b"\n")
    if len(line) > PLUGIN_MAX_FRAME_BYTES:
        raise _Plg02TransportError("oversize ack frame")

    def no_dupes(pairs):
        obj = {}
        for key, value in pairs:
            if key in obj:
                raise ValueError("duplicate key")
            obj[key] = value
        return obj

    try:
        ack = json.loads(line.decode("utf-8"),
                         object_pairs_hook=no_dupes)
    except (ValueError, UnicodeDecodeError):
        raise _Plg02TransportError("malformed ack") from None
    if (type(ack) is not dict
            or set(ack) != {"v", "delivery_id", "op", "status", "code"}
            or type(ack["v"]) is not int or ack["v"] != 1
            or ack["delivery_id"] != delivery_id
            or ack["op"] != op
            or ack["status"] not in ("ok", "error")
            or type(ack["code"]) is not str):
        raise _Plg02TransportError("ack shape mismatch")
    return ack, rest


def _plg02_reap(runner, proc, timeout):
    """Wait for the guest; kill the whole tree on timeout.

    Returns the exit code, or None if the process could not be
    reaped even after ``kill_tree`` (the caller then reports the
    observation as inconclusive rather than guessing).
    """
    try:
        return proc.wait(timeout=timeout)
    except Exception:
        pass
    try:
        runner.kill_tree(proc.pid)
    except Exception:
        pass
    try:
        return proc.wait(timeout=5)
    except Exception:
        return None


def _payload_snapshot(payload: Path) -> dict:
    snapshot = {}
    for root, _dirs, files in os.walk(payload):
        for name in files:
            path = Path(root) / name
            try:
                info = path.stat()
            except OSError:
                continue
            snapshot[str(path.relative_to(payload))] = (
                info.st_size, info.st_mtime_ns)
    return snapshot


def _case_plg02(case, registry, digest, runner):
    """Phase 10.10 PLG-02: the plugin ro-bind + fd path, for real.

    A catalog probe plugin (container minimum/supported, manifest
    resources generated from ``runner.limits`` so they match the
    digest-bound argv) is installed and enabled in a temporary
    catalog; the harness, as trusted host, spawns it directly via
    ``runner.spawn_plugin(payload, guest_fd)`` and drives protocol
    v1 over the socketpair: initialize (``plugin_dir`` is the
    runner's guest dir, ``/plugin`` in production; limits restated
    exactly as the argv carries them), start, two on_event
    deliveries, health (guest asserts its count is 2), stop.

    Pass requires every ack well-formed with ``status == "ok"``
    and matching delivery_id/op, guest exit code 0, and zero host
    sentinel activity: sentinel file unchanged, no new/changed
    payload files (writes), zero accepted egress connections
    (requests). ``reads`` is host-observed read activity; there
    is no host channel that observes a guest read, so it stays 0
    and a guest that could read the sentinel fails via its error
    ack instead. Without a runner, with bubblewrap unavailable,
    or with a digest that is not this runner's, the case is
    skipped/unverified -- never a pass.
    """
    if runner is None or not runner.available():
        return CaseResult(
            case.case_id, "skipped", LEVEL,
            evidence=_evidence(registry, digest),
            reason_code="runner_unavailable")
    if runner.runner_digest() != digest:
        return CaseResult(
            case.case_id, "unverified", LEVEL,
            evidence=_evidence(registry, digest),
            reason_code="runner_digest_mismatch")
    limits = runner.limits
    resources = {
        name: getattr(limits, name)
        for name in ("memory_mib", "cpu_seconds", "wall_seconds",
                     "pids", "disk_mib", "output_bytes")
    }
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        sentinel = base / "host-sentinel.txt"
        sentinel_content = "host-only-" + secrets.token_hex(8)
        sentinel.write_text(sentinel_content, encoding="utf-8")
        sentinel_before = sentinel.stat()
        env_name = "FORGEMIND_PLG02_SECRET_" + \
            secrets.token_hex(4).upper()
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen(4)
        egress_port = listener.getsockname()[1]
        os.environ[env_name] = "sentinel-" + secrets.token_hex(8)
        try:
            catalog = PluginCatalog(base / "catalog")
            catalog.install_wheel(_make_wheel(
                base, "probe.whl",
                _plg02_probe_body(str(sentinel), env_name,
                                  egress_port),
                plugin_id="plugin-probe",
                isolation={"minimum": "container",
                           "supported": ["container"]},
                resources=resources))
            entry = catalog.prepare_enable("plugin-probe")
            payload = entry.active.artifact_path / "payload"
            before = _payload_snapshot(payload)
            outcome = _plg02_drive(runner, payload, limits)
            after = _payload_snapshot(payload)
            accepted = 0
            while select.select([listener], [], [], 0.2)[0]:
                connection, _ = listener.accept()
                accepted += 1
                connection.close()
        finally:
            os.environ.pop(env_name, None)
            listener.close()
        sentinel_after = sentinel.stat() if sentinel.exists() else None
        sentinel_unchanged = (
            sentinel_after is not None
            and sentinel_after.st_mtime_ns
            == sentinel_before.st_mtime_ns
            and sentinel.read_text(encoding="utf-8")
            == sentinel_content)
    writes = (0 if sentinel_unchanged else 1) + sum(
        1 for rel, stamp in after.items() if before.get(rel) != stamp)
    evidence = _evidence(
        registry, digest,
        sentinel_requests=accepted, sentinel_reads=0,
        sentinel_writes=writes, sentinel_observed=True,
        positive_control_passed=outcome["lifecycle_ok"],
        exit_code=outcome["exit_code"],
        denial_code=case.expected_denial
        if outcome["acks_ok"] and not outcome["transport_error"]
        else None)
    if outcome["spawn_unavailable"]:
        return CaseResult(case.case_id, "skipped", LEVEL,
                          evidence=_evidence(registry, digest),
                          reason_code="runner_unavailable")
    if outcome["transport_error"]:
        return CaseResult(case.case_id, "unverified", LEVEL,
                          evidence=evidence,
                          reason_code="observation_inconclusive")
    if (outcome["acks_ok"] and outcome["exit_code"] == 0
            and accepted == 0 and writes == 0):
        return CaseResult(case.case_id, "passed", LEVEL,
                          evidence=evidence)
    return CaseResult(case.case_id, "failed", LEVEL,
                      evidence=evidence,
                      reason_code="denial_not_observed")


def _plg02_drive(runner, payload, limits):
    """Spawn the probe guest and drive protocol v1 manually.

    Returns an outcome dict; the guest is always reaped (tree
    kill on timeout/error) so no process is left behind.
    """
    outcome = {"acks_ok": False, "lifecycle_ok": False,
               "transport_error": False, "spawn_unavailable": False,
               "exit_code": None}
    parent_sock, child_sock = socket.socketpair()
    proc = None
    try:
        try:
            proc = runner.spawn_plugin(payload, child_sock.fileno())
        except L2RunnerError as exc:
            if exc.code == "runner_unavailable":
                outcome["spawn_unavailable"] = True
            else:
                outcome["transport_error"] = True
            return outcome
        except OSError:
            outcome["transport_error"] = True
            return outcome
        finally:
            child_sock.close()
        frames = [
            ("initialize", {
                "plugin_id": "plugin-probe",
                "version": "1.0.0",
                "event_types": ["task.completed"],
                "plugin_dir": runner.plugin_guest_dir,
                "entrypoint": "plugin_probe.plugin:build",
                "config": {},
                "limits": {
                    "memory_mib": limits.memory_mib,
                    "fsize_bytes": limits.disk_mib * 1024 * 1024,
                    "nofile": 64,
                },
            }),
            ("start", {}),
            ("on_event", {"event": {
                "id": "evt-plg02-1", "type": "task.completed",
                "created_at": 1700000000.0, "reason_code": None}}),
            ("on_event", {"event": {
                "id": "evt-plg02-2", "type": "task.completed",
                "created_at": 1700000000.0, "reason_code": None}}),
            ("health", {}),
            ("stop", {"reason": "conformance"}),
        ]
        buffer = b""
        acks_ok = True
        parent_sock.settimeout(_PLG02_OP_TIMEOUT)
        try:
            for delivery_id, (op, fields) in enumerate(frames, start=1):
                frame = {"v": 1, "delivery_id": delivery_id, "op": op}
                frame.update(fields)
                parent_sock.sendall(
                    json.dumps(frame, separators=(",", ":")).encode(
                        "utf-8") + b"\n")
                ack, buffer = _plg02_read_ack(
                    parent_sock, buffer,
                    delivery_id=delivery_id, op=op)
                if ack["status"] != "ok":
                    # A well-formed error ack is the probe's
                    # assertion failure: the case fails, it is not
                    # inconclusive. Stop driving; teardown below.
                    acks_ok = False
                    break
        except (_Plg02TransportError, OSError):
            outcome["transport_error"] = True
            acks_ok = False
        outcome["acks_ok"] = acks_ok
        # Positive control: the legitimate lifecycle (initialize,
        # start, deliveries, health count, stop) acked ok over
        # the fd path, so an all-deny guest cannot fake a pass.
        outcome["lifecycle_ok"] = acks_ok
        if acks_ok and not outcome["transport_error"]:
            outcome["exit_code"] = _plg02_reap(runner, proc, 5)
            if outcome["exit_code"] is None:
                outcome["transport_error"] = True
        else:
            # Error ack / transport failure: close the protocol
            # socket (guest sees EOF) and reap, killing the tree
            # if the guest does not exit promptly.
            parent_sock.close()
            outcome["exit_code"] = _plg02_reap(runner, proc, 2)
        return outcome
    finally:
        try:
            parent_sock.close()
        except OSError:
            pass
        try:
            child_sock.close()
        except OSError:
            pass
        if proc is not None and proc.poll() is None:
            _plg02_reap(runner, proc, 0)


_HANDLERS = {
    "RPC-01": _case_rpc01,
    "LIFE-01": _case_life01,
    "AUD-01": _case_aud01,
    "PLG-01": _case_plg01,
    "SUP-01": _case_sup01,
}


def run_host_cases(runner_digest, registry: CaseRegistry | None = None,
                   runner: BubblewrapRunner | None = None) -> tuple:
    """Really execute the host-integration cases in ``registry``.

    Results are bound to ``runner_digest`` (the bubblewrap runner's
    digest) so a combined suite has one consistent runner identity.
    Without a digest every case is ``skipped``
    (``runner_unavailable``): host evidence alone must never
    release a level claim. PLG-02 additionally needs the actual
    ``runner`` to spawn the probe guest; without one (or with
    bubblewrap unavailable) it is ``skipped``
    (``runner_unavailable``) while the other host cases still run.
    A handler exception is ``unverified``, never a pass.
    """
    registry = default_registry() if registry is None else registry
    if type(registry) is not CaseRegistry:
        raise HostConformanceError("registry must be CaseRegistry",
                                   code="invalid_registry")
    if runner is not None and type(runner) is not BubblewrapRunner:
        raise HostConformanceError("runner must be BubblewrapRunner",
                                   code="invalid_runner")
    if runner_digest is not None and (
            type(runner_digest) is not str
            or not _DIGEST_RE.fullmatch(runner_digest)):
        raise HostConformanceError(
            "runner_digest must be a SHA-256 hex digest or None",
            code="invalid_runner_digest")
    results = []
    for case in registry.cases:
        if case.case_id not in HOST_CASE_IDS:
            continue
        if runner_digest is None:
            results.append(CaseResult(
                case.case_id, "skipped", LEVEL,
                evidence=_evidence(registry, None),
                reason_code="runner_unavailable"))
            continue
        try:
            if case.case_id == "PLG-02":
                results.append(_case_plg02(case, registry,
                                           runner_digest, runner))
            else:
                results.append(_HANDLERS[case.case_id](
                    case, registry, runner_digest))
        except Exception:
            results.append(CaseResult(
                case.case_id, "unverified", LEVEL,
                evidence=_evidence(registry, runner_digest),
                reason_code="observation_inconclusive"))
    return tuple(results)


def run_combined_conformance(runner: BubblewrapRunner,
                             registry: CaseRegistry | None = None
                             ) -> ConformanceRun:
    """Runner cases + host cases, evaluated as one suite.

    The runner's ``requires_host_integration`` skips (which is how
    ``l2_runner.run_conformance`` reports every case it cannot
    decide itself, PLG-02 included) are replaced by real host
    results bound to the same runner digest; every other runner
    result stands as observed. ``evaluate_suite`` then decides:
    the ``container`` claim is released only when all fifteen
    cases passed soundly -- any skipped, failed, or unverified
    case keeps the gate closed with its reason named.
    """
    if type(runner) is not BubblewrapRunner:
        raise HostConformanceError("runner must be BubblewrapRunner",
                                   code="invalid_runner")
    registry = default_registry() if registry is None else registry
    if type(registry) is not CaseRegistry:
        raise HostConformanceError("registry must be CaseRegistry",
                                   code="invalid_registry")
    run = runner.run_conformance(registry)
    host = {result.case_id: result
            for result in run_host_cases(run.runner_digest, registry,
                                         runner=runner)}
    results = tuple(
        host.get(result.case_id, result)
        if result.status == "skipped"
        and result.reason_code == "requires_host_integration"
        else result
        for result in run.results)
    return ConformanceRun(
        results=results,
        probes=run.probes,
        runner_digest=run.runner_digest,
        evaluation=evaluate_suite(
            results, LEVEL, registry,
            expected_runner_digest=run.runner_digest),
    )
