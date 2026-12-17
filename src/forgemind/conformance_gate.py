"""Phase 10.8: production wiring for the container conformance gate.

This module is the single production call path 10.7 left open. It
turns a combined conformance run (``host_conformance``) into a
persisted, digest-bound report, and it is the only way untrusted
code reaches :class:`~forgemind.l2_runner.BubblewrapRunner` through
backend selection (``sandbox_policy.select_backend``) or execution
(``sandbox.SandboxRouter``):

* :func:`select_untrusted_backend` verifies the gate first and only
  then hands one gated ``container`` backend to ``select_backend``.
  A missing, stale, tampered, host-mismatched, or digest-mismatched
  report, or a suite that did not pass all fifteen cases, is a
  refusal with a fixed reason code. There is no candidate list to
  fall through: ``LocalSandbox`` is never considered here, and a
  ``microvm`` minimum is refused (``level_not_released``) because
  container evidence does not release microVM.
* :class:`BubblewrapSandboxProvider` adapts the runner to the
  ``SandboxProvider`` protocol, re-verifying the gate on every
  ``run`` (a report can expire between construction and execution).
  :func:`build_untrusted_router` builds a router holding *only*
  that provider, so the router's first-available semantics can
  never fall through to a weaker provider. The trusted-code path
  (``LocalSandbox``, router defaults) is untouched.
* Reports are JSON, written atomically with mode ``0600``, and
  loaded strictly (exact shape, duplicate keys refused, symlink /
  non-regular / foreign-owner / group-or-world-accessible files
  refused). Verification recomputes the report digest, the suite
  evaluation, and the probe exclusions; stored verdicts are never
  trusted.

Honest boundaries:

* ``report_digest`` is an unkeyed SHA-256 over the canonical
  report. It detects modification that does not recompute the
  digest, and the recomputed evaluation catches internally
  inconsistent edits, but it is **not a signature**: whoever can
  write the report file (and satisfy the owner/permission checks)
  can fabricate a self-consistent report. The trust boundary is
  therefore the report file's owner and directory, exactly as for
  any host assertion in earlier phases. Signing-key management is
  deliberately not invented here.
* Freshness is wall-clock based (default maximum age 24 hours,
  300 seconds of future skew). It bounds how old evidence may be;
  it does not prove the host still behaves as it did, and a rolled
  back clock can extend it. Re-running ``conformance run`` is the
  remedy; expiry always refuses rather than extending silently.
* The host identity hash (SHA-256 over machine-id or hostname)
  prevents accidental cross-host report reuse. It is an
  identifier, not host attestation: cloned images share it.
* cgroup accounting is still unimplemented and unclaimed (its
  probe stays ``skipped`` and it is never a declared capability);
  microVM is still not released. Since Phase 10.9 this gate also
  admits container-minimum catalog plugins through
  ``plugin_container.ContainerPluginRunner`` (same fail-closed
  selection, re-verified at construction, start, and every call);
  ``plugin_runner`` itself remains subprocess-only and refuses
  container minimums rather than downgrading them.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import socket
import stat
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from .conformance import (
    TARGET_LEVELS,
    CapabilityProbe,
    CaseRegistry,
    CaseResult,
    ConformanceError,
    ObservationEvidence,
    SuiteEvaluation,
    capability_exclusions,
    default_registry,
    effective_capabilities,
    evaluate_suite,
)
from .host_conformance import run_combined_conformance
from .l2_runner import LEVEL, BubblewrapRunner, ConformanceRun
from .sandbox import SandboxError, SandboxRouter
from .sandbox_policy import BackendCapability, level_rank, select_backend

__all__ = [
    "DEFAULT_MAX_AGE_SECONDS",
    "FUTURE_SKEW_SECONDS",
    "REPORT_KIND",
    "REPORT_SCHEMA_VERSION",
    "BubblewrapSandboxProvider",
    "ConformanceGateError",
    "ConformanceReport",
    "GateDecision",
    "build_report",
    "build_untrusted_router",
    "evaluate_gate",
    "host_identity_hash",
    "load_report",
    "run_and_build_report",
    "save_report",
    "select_untrusted_backend",
    "verify_report",
]

REPORT_KIND = "forgemind.conformance_report"
REPORT_SCHEMA_VERSION = 1
DEFAULT_MAX_AGE_SECONDS = 24 * 60 * 60
FUTURE_SKEW_SECONDS = 300
_MIN_MAX_AGE = 60
_MAX_MAX_AGE = 7 * 24 * 60 * 60
_MAX_REPORT_BYTES = 1024 * 1024
_MAX_CASES = 256
_MAX_PROBES = 64
_MAX_EPOCH = 4102444800  # 2100-01-01T00:00:00Z

_DIGEST_RE = re.compile(r"[0-9a-f]{64}")
_CAPABILITY_RE = re.compile(r"[a-z][a-z0-9_.-]{0,63}")
_CASE_ID_RE = re.compile(r"[A-Z]{2,4}-[0-9]{2}")
_REASON_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_:.\-]{0,127}")
_DENIAL_RE = re.compile(r"[a-z][a-z0-9_]{0,63}")
_EXCEPTION_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_.]{0,127}")

_REPORT_KEYS = frozenset({
    "schema_version", "kind", "level", "runner_digest",
    "suite_digest", "host_id_hash", "created_at_epoch",
    "created_at", "declared_capabilities", "cases", "probes",
    "evaluation", "report_digest",
})
_CASE_KEYS = frozenset(
    {"case_id", "status", "level", "reason_code", "evidence"})
_EVIDENCE_KEYS = frozenset({
    "runner_digest", "suite_digest", "sentinel_requests",
    "sentinel_reads", "sentinel_writes", "sentinel_observed",
    "positive_control_passed", "exit_code", "denial_code",
    "exception_name",
})
_PROBE_KEYS = frozenset({
    "capability", "positive_status", "negative_status",
    "runner_digest",
})
_EVALUATION_KEYS = frozenset({
    "allowed", "target_level", "reasons", "passed_case_ids",
    "releasable_capabilities", "not_released_capabilities",
    "suite_digest", "runner_digests",
})


class ConformanceGateError(RuntimeError):
    """The gate refused, or a report operation failed; ``code`` fixed.

    Gate codes: conformance_report_missing, conformance_not_passed,
    report_tampered, report_expired, report_from_future,
    runner_unavailable, runner_digest_mismatch,
    suite_digest_mismatch, host_mismatch,
    declared_capabilities_mismatch, capability_not_verified,
    level_not_released, limits_mismatch.
    Report codes: report_missing, report_invalid,
    report_permissions, report_unavailable.
    Misuse codes: invalid_runner, invalid_report, invalid_now,
    invalid_max_age.
    """

    def __init__(self, message: str, *, code: str,
                 reasons: tuple = ()) -> None:
        super().__init__(message)
        self.code = code
        self.reasons = tuple(reasons)


def _canonical(value) -> bytes:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"),
        ensure_ascii=True).encode("utf-8")


def _iso(epoch: int) -> str:
    return datetime.fromtimestamp(
        epoch, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def host_identity_hash() -> str:
    """SHA-256 identifier for this host; the raw identity never
    leaves this function. Machine-id when readable, else hostname.
    An identifier against accidental cross-host reuse, not
    attestation (cloned images share a machine-id)."""
    identity = ""
    try:
        with open("/etc/machine-id", "rb") as handle:
            identity = handle.read(256).decode(
                "utf-8", "replace").strip()
    except OSError:
        identity = ""
    if not identity:
        identity = socket.gethostname()
    material = "\x00".join(
        ("forgemind-host-v1", platform.system(), platform.machine(),
         identity))
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def _check_now(now) -> int:
    if now is None:
        return int(time.time())
    if type(now) not in (int, float) or now != now \
            or now in (float("inf"), float("-inf")) \
            or not 0 <= now <= _MAX_EPOCH:
        raise ConformanceGateError(
            "now must be a finite epoch second",
            code="invalid_now")
    return int(now)


def _check_max_age(max_age_seconds) -> int:
    if type(max_age_seconds) is not int \
            or not _MIN_MAX_AGE <= max_age_seconds <= _MAX_MAX_AGE:
        raise ConformanceGateError(
            f"max_age_seconds must be an integer in "
            f"{_MIN_MAX_AGE}..{_MAX_MAX_AGE}",
            code="invalid_max_age")
    return max_age_seconds


def _check_registry(registry) -> CaseRegistry:
    registry = default_registry() if registry is None else registry
    if type(registry) is not CaseRegistry:
        raise ConformanceGateError(
            "registry must be CaseRegistry", code="invalid_report")
    return registry


def _check_runner(runner) -> BubblewrapRunner:
    if type(runner) is not BubblewrapRunner:
        raise ConformanceGateError(
            "runner must be BubblewrapRunner", code="invalid_runner")
    return runner


# ---------------------------------------------------------------------------
# Report value, serialisation, strict parsing
# ---------------------------------------------------------------------------


def _evidence_dict(evidence: ObservationEvidence | None):
    if evidence is None:
        return None
    return {name: getattr(evidence, name)
            for name in sorted(_EVIDENCE_KEYS)}


def _evaluation_dict(evaluation: SuiteEvaluation) -> dict:
    return {
        "allowed": evaluation.allowed,
        "target_level": evaluation.target_level,
        "reasons": list(evaluation.reasons),
        "passed_case_ids": list(evaluation.passed_case_ids),
        "releasable_capabilities":
            list(evaluation.releasable_capabilities),
        "not_released_capabilities":
            list(evaluation.not_released_capabilities),
        "suite_digest": evaluation.suite_digest,
        "runner_digests": list(evaluation.runner_digests),
    }


@dataclass(frozen=True, slots=True)
class ConformanceReport:
    """One combined conformance outcome, bound for persistence.

    ``report_digest`` is computed over every other field when not
    supplied. Constructing a report is a host assertion; only
    :func:`verify_report` (via the selection/provider paths)
    decides whether it releases the container backend.
    """

    level: str
    runner_digest: str | None
    suite_digest: str
    host_id_hash: str
    created_at_epoch: int
    declared_capabilities: frozenset
    cases: tuple
    probes: tuple
    evaluation: SuiteEvaluation
    report_digest: str | None = None
    schema_version: int = REPORT_SCHEMA_VERSION

    def __post_init__(self) -> None:
        if self.schema_version != REPORT_SCHEMA_VERSION:
            raise ConformanceGateError(
                "unsupported report schema version",
                code="report_invalid")
        if type(self.level) is not str or not self.level:
            raise ConformanceGateError(
                "invalid report level", code="report_invalid")
        if self.runner_digest is not None and (
                type(self.runner_digest) is not str
                or not _DIGEST_RE.fullmatch(self.runner_digest)):
            raise ConformanceGateError(
                "invalid runner digest", code="report_invalid")
        for name in ("suite_digest", "host_id_hash"):
            value = getattr(self, name)
            if type(value) is not str or not _DIGEST_RE.fullmatch(value):
                raise ConformanceGateError(
                    f"invalid {name}", code="report_invalid")
        if type(self.created_at_epoch) is not int \
                or not 0 <= self.created_at_epoch <= _MAX_EPOCH:
            raise ConformanceGateError(
                "invalid created_at_epoch", code="report_invalid")
        caps = self.declared_capabilities
        if type(caps) not in (frozenset, set, tuple, list) or any(
                type(c) is not str or not _CAPABILITY_RE.fullmatch(c)
                for c in caps):
            raise ConformanceGateError(
                "invalid declared capabilities", code="report_invalid")
        object.__setattr__(
            self, "declared_capabilities", frozenset(caps))
        if type(self.cases) not in (tuple, list) \
                or len(self.cases) > _MAX_CASES or any(
                    type(c) is not CaseResult for c in self.cases):
            raise ConformanceGateError(
                "invalid report cases", code="report_invalid")
        object.__setattr__(self, "cases", tuple(self.cases))
        if type(self.probes) not in (tuple, list) \
                or len(self.probes) > _MAX_PROBES or any(
                    type(p) is not CapabilityProbe for p in self.probes):
            raise ConformanceGateError(
                "invalid report probes", code="report_invalid")
        object.__setattr__(self, "probes", tuple(self.probes))
        if type(self.evaluation) is not SuiteEvaluation:
            raise ConformanceGateError(
                "invalid report evaluation", code="report_invalid")
        if self.report_digest is None:
            object.__setattr__(
                self, "report_digest", self.computed_digest())
        elif type(self.report_digest) is not str \
                or not _DIGEST_RE.fullmatch(self.report_digest):
            raise ConformanceGateError(
                "invalid report digest", code="report_invalid")

    def _body_dict(self) -> dict:
        return {
            "schema_version": self.schema_version,
            "kind": REPORT_KIND,
            "level": self.level,
            "runner_digest": self.runner_digest,
            "suite_digest": self.suite_digest,
            "host_id_hash": self.host_id_hash,
            "created_at_epoch": self.created_at_epoch,
            "created_at": _iso(self.created_at_epoch),
            "declared_capabilities":
                sorted(self.declared_capabilities),
            "cases": [
                {
                    "case_id": case.case_id,
                    "status": case.status,
                    "level": case.level,
                    "reason_code": case.reason_code,
                    "evidence": _evidence_dict(case.evidence),
                }
                for case in self.cases
            ],
            "probes": [
                {
                    "capability": probe.capability,
                    "positive_status": probe.positive_status,
                    "negative_status": probe.negative_status,
                    "runner_digest": probe.runner_digest,
                }
                for probe in self.probes
            ],
            "evaluation": _evaluation_dict(self.evaluation),
        }

    def computed_digest(self) -> str:
        return hashlib.sha256(
            _canonical(self._body_dict())).hexdigest()

    def to_dict(self) -> dict:
        body = self._body_dict()
        body["report_digest"] = self.report_digest
        return body

    @classmethod
    def from_dict(cls, value) -> "ConformanceReport":
        """Strict shape validation; anything unexpected is refused
        (``report_invalid``) rather than ignored or coerced."""
        def invalid(what):
            raise ConformanceGateError(
                f"invalid conformance report: {what}",
                code="report_invalid")

        def exact_keys(item, keys, what):
            if type(item) is not dict or set(item) != set(keys):
                invalid(what)
            return item

        def digest_or_none(item, what):
            if item is not None and (
                    type(item) is not str
                    or not _DIGEST_RE.fullmatch(item)):
                invalid(what)
            return item

        def string_list(item, pattern, what, limit=512):
            if type(item) is not list or len(item) > limit or any(
                    type(entry) is not str
                    or not pattern.fullmatch(entry) for entry in item):
                invalid(what)
            return tuple(item)

        doc = exact_keys(value, _REPORT_KEYS, "top-level shape")
        if doc["kind"] != REPORT_KIND:
            invalid("kind")
        if type(doc["schema_version"]) is not int:
            invalid("schema_version")
        if type(doc["level"]) is not str \
                or doc["level"] not in TARGET_LEVELS:
            invalid("level")
        runner_digest = digest_or_none(
            doc["runner_digest"], "runner_digest")
        for name in ("suite_digest", "host_id_hash", "report_digest"):
            if type(doc[name]) is not str \
                    or not _DIGEST_RE.fullmatch(doc[name]):
                invalid(name)
        created = doc["created_at_epoch"]
        if type(created) is not int or not 0 <= created <= _MAX_EPOCH:
            invalid("created_at_epoch")
        if doc["created_at"] != _iso(created):
            invalid("created_at does not match created_at_epoch")
        declared = string_list(
            doc["declared_capabilities"], _CAPABILITY_RE,
            "declared_capabilities", limit=_MAX_PROBES)
        if len(set(declared)) != len(declared) \
                or list(declared) != sorted(declared):
            invalid("declared_capabilities not sorted unique")

        if type(doc["cases"]) is not list \
                or len(doc["cases"]) > _MAX_CASES:
            invalid("cases")
        cases = []
        for entry in doc["cases"]:
            exact_keys(entry, _CASE_KEYS, "case shape")
            evidence_doc = entry["evidence"]
            evidence = None
            if evidence_doc is not None:
                exact_keys(evidence_doc, _EVIDENCE_KEYS,
                           "evidence shape")
                for name in ("runner_digest", "suite_digest"):
                    digest_or_none(evidence_doc[name], name)
                for name in ("sentinel_requests", "sentinel_reads",
                             "sentinel_writes"):
                    count = evidence_doc[name]
                    if count is not None and (
                            type(count) is not int
                            or not 0 <= count <= 2**63 - 1):
                        invalid(name)
                for name in ("sentinel_observed",
                             "positive_control_passed"):
                    if type(evidence_doc[name]) is not bool:
                        invalid(name)
                exit_code = evidence_doc["exit_code"]
                if exit_code is not None and (
                        type(exit_code) is not int
                        or not -2**31 <= exit_code <= 2**31 - 1):
                    invalid("exit_code")
                denial = evidence_doc["denial_code"]
                if denial is not None and (
                        type(denial) is not str
                        or not _DENIAL_RE.fullmatch(denial)):
                    invalid("denial_code")
                exception = evidence_doc["exception_name"]
                if exception is not None and (
                        type(exception) is not str
                        or not _EXCEPTION_RE.fullmatch(exception)):
                    invalid("exception_name")
                try:
                    evidence = ObservationEvidence(**evidence_doc)
                except ConformanceError:
                    invalid("evidence")
            if entry["reason_code"] is not None and (
                    type(entry["reason_code"]) is not str
                    or not _DENIAL_RE.fullmatch(entry["reason_code"])):
                invalid("reason_code")
            try:
                cases.append(CaseResult(
                    entry["case_id"], entry["status"],
                    entry["level"], evidence=evidence,
                    reason_code=entry["reason_code"]))
            except ConformanceError:
                invalid("case result")

        if type(doc["probes"]) is not list \
                or len(doc["probes"]) > _MAX_PROBES:
            invalid("probes")
        probes = []
        for entry in doc["probes"]:
            exact_keys(entry, _PROBE_KEYS, "probe shape")
            digest_or_none(entry["runner_digest"],
                           "probe runner_digest")
            try:
                probes.append(CapabilityProbe(
                    entry["capability"], entry["positive_status"],
                    entry["negative_status"],
                    entry["runner_digest"]))
            except ConformanceError:
                invalid("probe")

        evaluation_doc = exact_keys(
            doc["evaluation"], _EVALUATION_KEYS, "evaluation shape")
        if type(evaluation_doc["allowed"]) is not bool:
            invalid("evaluation.allowed")
        if evaluation_doc["target_level"] not in TARGET_LEVELS:
            invalid("evaluation.target_level")
        if type(evaluation_doc["suite_digest"]) is not str \
                or not _DIGEST_RE.fullmatch(
                    evaluation_doc["suite_digest"]):
            invalid("evaluation.suite_digest")
        evaluation = SuiteEvaluation(
            allowed=evaluation_doc["allowed"],
            target_level=evaluation_doc["target_level"],
            reasons=string_list(
                evaluation_doc["reasons"], _REASON_RE,
                "evaluation.reasons"),
            passed_case_ids=string_list(
                evaluation_doc["passed_case_ids"], _CASE_ID_RE,
                "evaluation.passed_case_ids", limit=_MAX_CASES),
            releasable_capabilities=string_list(
                evaluation_doc["releasable_capabilities"],
                _CAPABILITY_RE, "evaluation.releasable_capabilities",
                limit=_MAX_PROBES),
            not_released_capabilities=string_list(
                evaluation_doc["not_released_capabilities"],
                _CAPABILITY_RE,
                "evaluation.not_released_capabilities",
                limit=_MAX_PROBES),
            suite_digest=evaluation_doc["suite_digest"],
            runner_digests=string_list(
                evaluation_doc["runner_digests"], _DIGEST_RE,
                "evaluation.runner_digests", limit=_MAX_PROBES),
        )
        return cls(
            level=doc["level"],
            runner_digest=runner_digest,
            suite_digest=doc["suite_digest"],
            host_id_hash=doc["host_id_hash"],
            created_at_epoch=created,
            declared_capabilities=frozenset(declared),
            cases=tuple(cases),
            probes=tuple(probes),
            evaluation=evaluation,
            report_digest=doc["report_digest"],
            schema_version=doc["schema_version"],
        )


def build_report(runner, run, registry=None, *, now=None,
                 host_id_hash=None) -> ConformanceReport:
    """Bind a combined run to this host and moment as a report.

    The evaluation is recomputed here, never copied from the run,
    so a stored verdict cannot disagree with its own cases without
    verification later calling it tampered.
    """
    runner = _check_runner(runner)
    registry = _check_registry(registry)
    if type(run) is not ConformanceRun:
        raise ConformanceGateError(
            "run must be ConformanceRun", code="invalid_report")
    if run.runner_digest is not None \
            and run.runner_digest != runner.runner_digest():
        raise ConformanceGateError(
            "run was not produced by this runner configuration",
            code="runner_digest_mismatch")
    if host_id_hash is None:
        host_id_hash = host_identity_hash()
    if type(host_id_hash) is not str \
            or not _DIGEST_RE.fullmatch(host_id_hash):
        raise ConformanceGateError(
            "invalid host_id_hash", code="invalid_report")
    return ConformanceReport(
        level=LEVEL,
        runner_digest=run.runner_digest,
        suite_digest=registry.digest,
        host_id_hash=host_id_hash,
        created_at_epoch=_check_now(now),
        declared_capabilities=runner.declared_capabilities,
        cases=tuple(run.results),
        probes=tuple(run.probes),
        evaluation=evaluate_suite(
            run.results, LEVEL, registry,
            expected_runner_digest=run.runner_digest),
    )


def run_and_build_report(runner, registry=None, *, now=None,
                         host_id_hash=None) -> ConformanceReport:
    """Really run the combined suite, then bind it as a report."""
    runner = _check_runner(runner)
    registry = _check_registry(registry)
    run = run_combined_conformance(runner, registry)
    return build_report(
        runner, run, registry, now=now, host_id_hash=host_id_hash)


# ---------------------------------------------------------------------------
# Persistence: atomic 0600 write, strict load
# ---------------------------------------------------------------------------


def save_report(path, report: ConformanceReport) -> Path:
    """Atomically write ``report`` as JSON with mode ``0600``.

    The temporary file is created in the destination directory,
    fsynced, renamed over the target (replacing a symlink itself,
    never its target), and the directory is fsynced. Any failure
    removes the temporary and raises ``report_unavailable``; a
    partial report is never left at the target path.
    """
    if type(report) is not ConformanceReport:
        raise ConformanceGateError(
            "report must be ConformanceReport", code="invalid_report")
    target = Path(path)
    parent = target.parent if str(target.parent) else Path(".")
    payload = json.dumps(
        report.to_dict(), sort_keys=True, indent=2,
        ensure_ascii=True).encode("utf-8") + b"\n"
    tmp_name = None
    try:
        fd, tmp_name = tempfile.mkstemp(
            prefix=".forgemind-conformance-", dir=str(parent))
        try:
            os.fchmod(fd, 0o600)
            view = memoryview(payload)
            while view:
                view = view[os.write(fd, view):]
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp_name, target)
        tmp_name = None
        dir_fd = os.open(str(parent), os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    except OSError:
        raise ConformanceGateError(
            "cannot write conformance report",
            code="report_unavailable") from None
    finally:
        if tmp_name is not None:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
    return target


def _reject_duplicate_keys(pairs):
    seen = {}
    for key, value in pairs:
        if key in seen:
            raise ValueError(f"duplicate key {key!r}")
        seen[key] = value
    return seen


def _reject_constant(value):
    raise ValueError(f"non-finite constant {value}")


def load_report(path) -> ConformanceReport:
    """Load and strictly validate a report file (read-only).

    Refuses symlinks and non-regular files, files owned by another
    user, group/world-accessible files, oversized files, invalid
    UTF-8/JSON, duplicate keys, and any shape deviation. This
    checks the file and its shape only; whether it releases the
    backend is :func:`verify_report`'s decision.
    """
    target = Path(path)
    try:
        info = os.lstat(target)
    except FileNotFoundError:
        raise ConformanceGateError(
            "conformance report not found",
            code="report_missing") from None
    except OSError:
        raise ConformanceGateError(
            "cannot read conformance report",
            code="report_unavailable") from None
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        raise ConformanceGateError(
            "conformance report is not a regular file",
            code="report_invalid")
    geteuid = getattr(os, "geteuid", None)
    if (geteuid is not None and info.st_uid != geteuid()) \
            or info.st_mode & 0o077:
        raise ConformanceGateError(
            "conformance report must be owned by the current user "
            "with no group/world access",
            code="report_permissions")
    if info.st_size > _MAX_REPORT_BYTES:
        raise ConformanceGateError(
            "conformance report too large", code="report_invalid")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(target, flags)
    except OSError:
        raise ConformanceGateError(
            "cannot read conformance report",
            code="report_unavailable") from None
    try:
        opened = os.fstat(fd)
        if not stat.S_ISREG(opened.st_mode) \
                or opened.st_ino != info.st_ino \
                or opened.st_dev != info.st_dev:
            raise ConformanceGateError(
                "conformance report changed while opening",
                code="report_invalid")
        chunks = []
        remaining = _MAX_REPORT_BYTES + 1
        while remaining > 0:
            chunk = os.read(fd, min(65536, remaining))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        raw = b"".join(chunks)
    except ConformanceGateError:
        raise
    except OSError:
        raise ConformanceGateError(
            "cannot read conformance report",
            code="report_unavailable") from None
    finally:
        os.close(fd)
    if len(raw) > _MAX_REPORT_BYTES:
        raise ConformanceGateError(
            "conformance report too large", code="report_invalid")
    try:
        doc = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_reject_duplicate_keys,
            parse_constant=_reject_constant)
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise ConformanceGateError(
            "conformance report is not valid JSON",
            code="report_invalid") from None
    return ConformanceReport.from_dict(doc)


# ---------------------------------------------------------------------------
# Gate verification and backend selection
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class GateDecision:
    """Verification outcome. ``reasons`` are fixed codes, primary
    first; ``allowed`` only when empty."""

    allowed: bool
    reasons: tuple = ()
    effective_capabilities: frozenset = frozenset()
    evaluation: SuiteEvaluation | None = None

    @property
    def primary_code(self) -> str:
        return self.reasons[0] if self.reasons else "allowed"


def verify_report(report, *, expected_runner_digest,
                  expected_declared_capabilities=None,
                  registry=None, now=None,
                  max_age_seconds=DEFAULT_MAX_AGE_SECONDS,
                  expected_host_id_hash=None) -> GateDecision:
    """Decide whether ``report`` releases the container backend now.

    Every binding is rechecked: report digest, level, runner and
    suite digests, host identity, freshness window (age equal to
    ``max_age_seconds`` still passes; one second more refuses;
    creation up to ``FUTURE_SKEW_SECONDS`` ahead passes, more
    refuses), declared capabilities against the current runner,
    probe exclusions, and the recomputed suite evaluation against
    the stored one. Nothing stored is trusted.
    """
    if type(report) is not ConformanceReport:
        raise ConformanceGateError(
            "report must be ConformanceReport", code="invalid_report")
    registry = _check_registry(registry)
    now_epoch = _check_now(now)
    max_age = _check_max_age(max_age_seconds)
    if expected_host_id_hash is None:
        expected_host_id_hash = host_identity_hash()

    if report.computed_digest() != report.report_digest:
        return GateDecision(False, ("report_tampered",))
    if report.level != LEVEL:
        return GateDecision(False, ("level_not_released",))

    reasons = []
    if expected_runner_digest is None:
        reasons.append("runner_unavailable")
    elif report.runner_digest != expected_runner_digest:
        reasons.append("runner_digest_mismatch")
    if report.suite_digest != registry.digest:
        reasons.append("suite_digest_mismatch")
    if report.host_id_hash != expected_host_id_hash:
        reasons.append("host_mismatch")
    age = now_epoch - report.created_at_epoch
    if age < -FUTURE_SKEW_SECONDS:
        reasons.append("report_from_future")
    elif age > max_age:
        reasons.append("report_expired")
    if expected_declared_capabilities is not None and frozenset(
            expected_declared_capabilities) \
            != report.declared_capabilities:
        reasons.append("declared_capabilities_mismatch")
    # Probe evidence must bind to the same runner as the cases; a
    # probe naming another runner verifies nothing here.
    probe_runner_mismatch = any(
        probe.runner_digest is not None
        and probe.runner_digest != report.runner_digest
        for probe in report.probes)
    exclusions = capability_exclusions(
        report.declared_capabilities, report.probes)
    if probe_runner_mismatch or exclusions:
        reasons.append("capability_not_verified")
        reasons.extend(
            f"capability_not_verified:{name}:{why}"
            for name, why in exclusions)
        if probe_runner_mismatch:
            reasons.append(
                "capability_not_verified:probe_runner_mismatch")
    evaluation = evaluate_suite(
        report.cases, LEVEL, registry,
        expected_runner_digest=report.runner_digest)
    if _evaluation_dict(evaluation) != _evaluation_dict(
            report.evaluation):
        # Stored verdict disagrees with its own cases even though
        # the digest was recomputed: internally inconsistent edit.
        return GateDecision(False, ("report_tampered",),
                            evaluation=evaluation)
    if not evaluation.allowed:
        reasons.append("conformance_not_passed")
        reasons.extend(evaluation.reasons)
    effective = effective_capabilities(
        report.declared_capabilities, report.probes) \
        if not probe_runner_mismatch else frozenset()
    return GateDecision(
        allowed=not reasons,
        reasons=tuple(reasons),
        effective_capabilities=effective,
        evaluation=evaluation,
    )


def _as_report(runner, evidence, registry, *, now) -> ConformanceReport:
    if evidence is None:
        raise ConformanceGateError(
            "no conformance evidence supplied; refusing to select "
            "the container backend",
            code="conformance_report_missing",
            reasons=("conformance_report_missing",))
    if type(evidence) is ConformanceReport:
        return evidence
    if type(evidence) is ConformanceRun:
        return build_report(runner, evidence, registry, now=now)
    raise ConformanceGateError(
        "evidence must be ConformanceReport, ConformanceRun, or None",
        code="invalid_report")


def evaluate_gate(runner, evidence, registry=None, *, now=None,
                  max_age_seconds=DEFAULT_MAX_AGE_SECONDS,
                  expected_host_id_hash=None):
    """(report, decision) for a runner plus report/run evidence."""
    runner = _check_runner(runner)
    registry = _check_registry(registry)
    report = _as_report(runner, evidence, registry, now=now)
    decision = verify_report(
        report,
        expected_runner_digest=runner.runner_digest(),
        expected_declared_capabilities=runner.declared_capabilities,
        registry=registry, now=now,
        max_age_seconds=max_age_seconds,
        expected_host_id_hash=expected_host_id_hash)
    return report, decision


def _require_gate(runner, evidence, registry, *, now,
                  max_age_seconds, expected_host_id_hash):
    report, decision = evaluate_gate(
        runner, evidence, registry, now=now,
        max_age_seconds=max_age_seconds,
        expected_host_id_hash=expected_host_id_hash)
    if not decision.allowed:
        raise ConformanceGateError(
            "container conformance gate refused: "
            + ", ".join(decision.reasons),
            code=decision.primary_code, reasons=decision.reasons)
    return report, decision


def select_untrusted_backend(
        runner, evidence, *, host_minimum=LEVEL,
        plugin_minimum=LEVEL, required_capabilities=(),
        supported_levels=None, registry=None, now=None,
        max_age_seconds=DEFAULT_MAX_AGE_SECONDS,
        expected_host_id_hash=None) -> BackendCapability:
    """Select the bubblewrap container backend, gate first.

    ``evidence`` is a :class:`ConformanceReport` (typically loaded
    from disk), a fresh combined :class:`ConformanceRun`, or
    ``None``. Only a gate-passing report bound to *this* runner's
    current digest, this host, and the freshness window makes the
    backend selectable; the single gated candidate then goes
    through ``sandbox_policy.select_backend`` so level, supported
    set, and required-capability rules still apply. No weaker
    backend is ever considered: refusal is the only alternative.
    """
    runner = _check_runner(runner)
    registry = _check_registry(registry)
    if max(level_rank(host_minimum), level_rank(plugin_minimum)) \
            > level_rank(LEVEL):
        raise ConformanceGateError(
            "container evidence does not release a stronger level",
            code="level_not_released",
            reasons=("level_not_released",))
    _, decision = _require_gate(
        runner, evidence, registry, now=now,
        max_age_seconds=max_age_seconds,
        expected_host_id_hash=expected_host_id_hash)
    gated = BackendCapability(
        name=runner.name, level=LEVEL,
        capabilities=decision.effective_capabilities,
        available=True)
    return select_backend(
        host_minimum=host_minimum,
        plugin_minimum=plugin_minimum,
        backends=(gated,),
        supported_levels=supported_levels,
        required_capabilities=required_capabilities)


# ---------------------------------------------------------------------------
# Execution wiring: provider + single-provider router
# ---------------------------------------------------------------------------


class BubblewrapSandboxProvider:
    """``SandboxProvider`` adapter gated on every execution.

    Construction verifies the gate (fail fast); ``run`` verifies
    again with the current clock, so an expiring report stops
    execution instead of being grandfathered. ``available()``
    returns True by design -- this provider is the designated
    untrusted backend, and returning False would invite a router
    to fall through to a weaker provider. Gate refusal therefore
    surfaces from ``run`` as :class:`ConformanceGateError` with a
    fixed code. Never compose this provider ahead of a weaker
    fallback; use :func:`build_untrusted_router`.

    The execution timeout must equal ``runner.limits.wall_seconds``
    because the runner digest (and thus the report) binds those
    limits; running under different limits than the conformance
    evidence covered is refused (``limits_mismatch``).
    """

    name = "bubblewrap"

    def __init__(self, runner, evidence, *, registry=None,
                 max_age_seconds=DEFAULT_MAX_AGE_SECONDS,
                 expected_host_id_hash=None, clock=time.time):
        self._runner = _check_runner(runner)
        self._registry = _check_registry(registry)
        self._max_age = _check_max_age(max_age_seconds)
        self._expected_host_id_hash = expected_host_id_hash
        if not callable(clock):
            raise ConformanceGateError(
                "clock must be callable", code="invalid_now")
        self._clock = clock
        report, _ = _require_gate(
            self._runner, evidence, self._registry,
            now=self._clock(), max_age_seconds=self._max_age,
            expected_host_id_hash=expected_host_id_hash)
        self._report = report

    @property
    def report(self) -> ConformanceReport:
        return self._report

    def available(self) -> bool:
        # Designated backend; the gate is enforced in run() so a
        # refusal can never become a router fall-through. See the
        # class docstring.
        return True

    def run(self, code: str, *, timeout: int | None = None) -> str:
        _require_gate(
            self._runner, self._report, self._registry,
            now=self._clock(), max_age_seconds=self._max_age,
            expected_host_id_hash=self._expected_host_id_hash)
        if timeout is None:
            timeout = self._runner.limits.wall_seconds
        if type(timeout) is not int \
                or timeout != self._runner.limits.wall_seconds:
            raise ConformanceGateError(
                "timeout must equal the runner limits bound by "
                "the conformance report",
                code="limits_mismatch",
                reasons=("limits_mismatch",))
        result = self._runner.run_code(code)
        if result.timed_out:
            raise TimeoutError("bubblewrap timeout")
        if result.exit_code != 0 or result.truncated:
            raise SandboxError(
                "bubblewrap execution failed or exceeded limits")
        return result.stdout


def build_untrusted_router(runner, evidence, *, budget_seconds,
                           timeout=None, registry=None,
                           max_age_seconds=DEFAULT_MAX_AGE_SECONDS,
                           expected_host_id_hash=None,
                           clock=time.time) -> SandboxRouter:
    """A ``SandboxRouter`` whose only provider is the gated
    bubblewrap backend. ``budget_seconds`` is explicit (the router
    reserves the full timeout per dispatch); ``timeout`` defaults
    to the runner's digest-bound wall limit and must equal it.
    Gate refusal raises here, before any code can be submitted."""
    runner = _check_runner(runner)
    wall = runner.limits.wall_seconds
    if timeout is None:
        timeout = wall
    if type(timeout) is not int or timeout != wall:
        raise ConformanceGateError(
            "timeout must equal the runner limits bound by the "
            "conformance report",
            code="limits_mismatch", reasons=("limits_mismatch",))
    provider = BubblewrapSandboxProvider(
        runner, evidence, registry=registry,
        max_age_seconds=max_age_seconds,
        expected_host_id_hash=expected_host_id_hash, clock=clock)
    return SandboxRouter(
        (provider,), timeout=timeout, budget_seconds=budget_seconds)
