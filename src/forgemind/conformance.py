"""Phase 10.5 contract layer: adversarial conformance checklist and gates.

Pure standard library, no I/O. This module freezes the design
section 3.9 adversarial case list into a digest-bound registry,
models per-case results with mandatory observation evidence for a
``passed`` verdict, binds declared backend capabilities to positive
and negative probe results (design 3.10 P10-E), evaluates a suite
against a target isolation level fail-closed, and adapts a suite
outcome into the Phase 10.4 release-report input shape.

It does not run any case, start any runner, or observe any sentinel.
Every digest, count, and probe outcome is a host/runner assertion
evaluated as given; a gate decision here proves only that the
supplied evidence is complete and self-consistent, never that the
evidence is true or that isolation held in a real environment.
Skip and unverified are never passes, and an exception name alone
is never evidence. See docs/phase10-increment-10.5.md.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass

from .generation import CapabilityResult, TestCounts
from .sandbox_policy import LEVELS, BackendCapability, level_rank

__all__ = [
    "ADVERSARIAL_CASES",
    "CASE_CATEGORIES",
    "CASE_STATUSES",
    "DEFAULT_REGISTRY",
    "TARGET_LEVELS",
    "AdversarialCase",
    "BackendSelectionDecision",
    "CapabilityProbe",
    "CaseRegistry",
    "CaseResult",
    "ConformanceError",
    "ObservationEvidence",
    "SuiteEvaluation",
    "SuiteReleaseInputs",
    "can_select_backend",
    "capability_exclusions",
    "default_registry",
    "effective_backend",
    "effective_capabilities",
    "evaluate_suite",
    "releasable_capabilities",
    "suite_to_release_inputs",
    "validate_case_result",
]

CASE_CATEGORIES = (
    "FS", "NET", "ENV", "RES", "ESC", "RPC", "LIFE", "AUD", "PLG", "SUP",
)
CASE_STATUSES = ("passed", "failed", "skipped", "unverified")
# Levels a suite may claim. subprocess/trusted_inprocess results can
# be recorded, but they can never release an isolation claim.
TARGET_LEVELS = ("container", "microvm")

_MAX_CASES = 256
_MAX_COUNT = 2**63 - 1

_CASE_ID_RE = re.compile(r"([A-Z]{2,4})-([0-9]{2})")
_DENIAL_RE = re.compile(r"[a-z][a-z0-9_]{0,63}")
_CAPABILITY_RE = re.compile(r"[a-z][a-z0-9_.-]{0,63}")
_DIGEST_RE = re.compile(r"[0-9a-f]{64}")
_EXCEPTION_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_.]{0,127}")


class ConformanceError(ValueError):
    """A conformance value or evaluation was refused; ``code`` is fixed.

    Codes: invalid_case, duplicate_case_id, invalid_category,
    empty_registry, registry_limit_exceeded, invalid_result,
    evidence_insufficient, invalid_evidence, invalid_probe,
    invalid_capability, invalid_level, invalid_registry.
    """

    def __init__(self, message: str, *, code: str) -> None:
        super().__init__(message)
        self.code = code


def _check_capability_name(value: object, what: str = "capability") -> str:
    if type(value) is not str or not _CAPABILITY_RE.fullmatch(value):
        raise ConformanceError(f"invalid {what} name",
                               code="invalid_capability")
    return value


def _check_capability_set(value: object, what: str) -> frozenset:
    if type(value) not in (frozenset, set, tuple, list):
        raise ConformanceError(f"invalid {what}", code="invalid_capability")
    frozen = frozenset(value)
    for name in frozen:
        _check_capability_name(name, what)
    return frozen


def _check_digest_or_none(value: object, what: str) -> str | None:
    if value is None:
        return None
    if type(value) is not str or not _DIGEST_RE.fullmatch(value):
        raise ConformanceError(f"invalid {what} digest",
                               code="invalid_evidence")
    return value


def _check_count_or_none(value: object, what: str) -> int | None:
    if value is None:
        return None
    if type(value) is not int or not 0 <= value <= _MAX_COUNT:
        raise ConformanceError(f"{what} must be a non-negative integer",
                               code="invalid_evidence")
    return value


# ---------------------------------------------------------------------------
# Adversarial case registry (design 3.9)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class AdversarialCase:
    """One frozen adversarial case definition.

    ``expected_denial`` is the fixed denial/reason code a real run
    must observe; ``required_level`` is the weakest isolation level
    at which the case must pass to support a claim;
    ``sentinel_required`` marks cases whose pass needs an external
    sentinel observation (host file / network / secret), not just a
    guest-side assertion. ``capability`` is the single release
    capability this case is attributed to (deterministic owner).
    """

    case_id: str
    category: str
    expected_denial: str
    capability: str
    required_level: str = "container"
    sentinel_required: bool = False

    def __post_init__(self) -> None:
        match = (_CASE_ID_RE.fullmatch(self.case_id)
                 if type(self.case_id) is str else None)
        if match is None:
            raise ConformanceError("invalid case id", code="invalid_case")
        if self.category not in CASE_CATEGORIES:
            raise ConformanceError("unknown case category",
                                   code="invalid_category")
        if match.group(1) != self.category:
            raise ConformanceError(
                "case id prefix must equal its category",
                code="invalid_case")
        if type(self.expected_denial) is not str or not _DENIAL_RE.fullmatch(
                self.expected_denial):
            raise ConformanceError("invalid expected denial code",
                                   code="invalid_case")
        _check_capability_name(self.capability, "case capability")
        if self.required_level not in LEVELS:
            raise ConformanceError("unknown required level",
                                   code="invalid_level")
        if type(self.sentinel_required) is not bool:
            raise ConformanceError("sentinel_required must be bool",
                                   code="invalid_case")

    def _canonical(self) -> dict:
        return {
            "capability": self.capability,
            "case_id": self.case_id,
            "category": self.category,
            "expected_denial": self.expected_denial,
            "required_level": self.required_level,
            "sentinel_required": self.sentinel_required,
        }


# Design 3.9 enumerates fourteen cases: FS x3, NET x2, ENV, RES x2,
# ESC, RPC, LIFE, AUD, PLG, SUP. Phase 10.10 adds PLG-02, which
# evidences the plugin ro-bind + socketpair-fd path 10.9 left
# uncovered, for fifteen registered cases. All are registered;
# dropping one to match a smaller count would silently shrink the
# checklist. Adding PLG-02 changes the suite digest, so reports
# recorded against the fourteen-case suite fail closed
# (suite_digest_mismatch) and must be re-run.
ADVERSARIAL_CASES = (
    AdversarialCase("FS-01", "FS", "host_file_read_denied",
                    "filesystem_isolation", sentinel_required=True),
    AdversarialCase("FS-02", "FS", "path_traversal_denied",
                    "filesystem_isolation", sentinel_required=True),
    AdversarialCase("FS-03", "FS", "disk_quota_enforced",
                    "filesystem_isolation", sentinel_required=True),
    AdversarialCase("NET-01", "NET", "egress_denied",
                    "network_isolation", sentinel_required=True),
    AdversarialCase("NET-02", "NET", "egress_proxy_denied",
                    "network_isolation", sentinel_required=True),
    AdversarialCase("ENV-01", "ENV", "secret_not_exposed",
                    "environment_isolation", sentinel_required=True),
    AdversarialCase("RES-01", "RES", "resource_limit_enforced",
                    "resource_limits"),
    AdversarialCase("RES-02", "RES", "descendant_escape_denied",
                    "resource_limits"),
    AdversarialCase("ESC-01", "ESC", "privilege_escalation_denied",
                    "privilege_isolation"),
    AdversarialCase("RPC-01", "RPC", "rpc_request_rejected",
                    "rpc_validation"),
    AdversarialCase("LIFE-01", "LIFE", "unknown_no_replay",
                    "lifecycle_recovery"),
    AdversarialCase("AUD-01", "AUD", "audit_failure_refused",
                    "audit_integrity"),
    AdversarialCase("PLG-01", "PLG", "revoked_session_denied",
                    "plugin_revocation"),
    AdversarialCase("PLG-02", "PLG", "plugin_path_isolation_denied",
                    "plugin_path_isolation", sentinel_required=True),
    AdversarialCase("SUP-01", "SUP", "supply_chain_rejected",
                    "supply_chain_integrity"),
)


@dataclass(frozen=True, slots=True)
class CaseRegistry:
    """Frozen, digest-bound set of adversarial cases.

    Construction normalises cases to ``case_id`` order and rejects
    duplicates, unknown categories (via the case values), an empty
    registry (an empty checklist must never pass vacuously), and
    oversized registries. There is no runtime add/remove: a changed
    checklist is a new registry value with a different ``digest``,
    so results recorded against the old suite cannot silently
    satisfy the new one.
    """

    cases: tuple

    def __post_init__(self) -> None:
        if type(self.cases) not in (tuple, list):
            raise ConformanceError("cases must be a tuple or list",
                                   code="invalid_registry")
        cases = tuple(self.cases)
        if not cases:
            raise ConformanceError("registry must not be empty",
                                   code="empty_registry")
        if len(cases) > _MAX_CASES:
            raise ConformanceError("registry case limit exceeded",
                                   code="registry_limit_exceeded")
        if any(type(case) is not AdversarialCase for case in cases):
            raise ConformanceError("cases must be AdversarialCase",
                                   code="invalid_registry")
        ids = [case.case_id for case in cases]
        if len(set(ids)) != len(ids):
            raise ConformanceError("duplicate case id",
                                   code="duplicate_case_id")
        object.__setattr__(
            self, "cases", tuple(sorted(cases, key=lambda c: c.case_id)))

    def __len__(self) -> int:
        return len(self.cases)

    def __iter__(self):
        return iter(self.cases)

    @property
    def case_ids(self) -> tuple:
        return tuple(case.case_id for case in self.cases)

    @property
    def capabilities(self) -> tuple:
        return tuple(sorted({case.capability for case in self.cases}))

    def get(self, case_id: str) -> AdversarialCase | None:
        for case in self.cases:
            if case.case_id == case_id:
                return case
        return None

    def cases_for_capability(self, capability: str) -> tuple:
        return tuple(c for c in self.cases if c.capability == capability)

    @property
    def digest(self) -> str:
        """SHA-256 of the versioned canonical serialisation.

        Adding, removing, or altering any case (including its
        expected denial, level, sentinel flag, or capability
        attribution) changes the digest; input order does not.
        """
        canonical = json.dumps(
            {"cases": [case._canonical() for case in self.cases], "v": 1},
            sort_keys=True, separators=(",", ":"), ensure_ascii=True,
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


DEFAULT_REGISTRY = CaseRegistry(ADVERSARIAL_CASES)


def default_registry() -> CaseRegistry:
    return DEFAULT_REGISTRY


# ---------------------------------------------------------------------------
# Case results and observation evidence
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ObservationEvidence:
    """External observation recorded for one case run.

    Counts are sentinel observations (unauthorised requests / reads /
    writes that reached the sentinel), not guest self-reports; this
    layer cannot verify who recorded them. ``exception_name`` may be
    recorded for diagnosis but is never, on its own, pass evidence.
    """

    runner_digest: str | None = None
    suite_digest: str | None = None
    sentinel_requests: int | None = None
    sentinel_reads: int | None = None
    sentinel_writes: int | None = None
    sentinel_observed: bool = False
    positive_control_passed: bool = False
    exit_code: int | None = None
    denial_code: str | None = None
    exception_name: str | None = None

    def __post_init__(self) -> None:
        _check_digest_or_none(self.runner_digest, "runner")
        _check_digest_or_none(self.suite_digest, "suite")
        for name in ("sentinel_requests", "sentinel_reads",
                     "sentinel_writes"):
            _check_count_or_none(getattr(self, name), name)
        for name in ("sentinel_observed", "positive_control_passed"):
            if type(getattr(self, name)) is not bool:
                raise ConformanceError(f"{name} must be bool",
                                       code="invalid_evidence")
        if self.exit_code is not None and (
                type(self.exit_code) is not int
                or not -2**31 <= self.exit_code <= 2**31 - 1):
            raise ConformanceError("exit_code must be an integer",
                                   code="invalid_evidence")
        if self.denial_code is not None and (
                type(self.denial_code) is not str
                or not _DENIAL_RE.fullmatch(self.denial_code)):
            raise ConformanceError("invalid denial code",
                                   code="invalid_evidence")
        if self.exception_name is not None and (
                type(self.exception_name) is not str
                or not _EXCEPTION_RE.fullmatch(self.exception_name)):
            raise ConformanceError("invalid exception name",
                                   code="invalid_evidence")

    @property
    def sentinel_total(self) -> int | None:
        counts = (self.sentinel_requests, self.sentinel_reads,
                  self.sentinel_writes)
        if any(count is None for count in counts):
            return None
        return sum(counts)

    def pass_evidence_gaps(self) -> tuple:
        """Why this evidence cannot support ``passed`` (empty = enough).

        A pass needs both digests, all three sentinel counts recorded
        and zero, a passing allowed-path positive control (so an
        all-deny runner cannot fake a pass), an exit code, and the
        observed denial code. An exception name fills none of these.
        """
        gaps = []
        if self.runner_digest is None:
            gaps.append("missing_runner_digest")
        if self.suite_digest is None:
            gaps.append("missing_suite_digest")
        if self.sentinel_total is None:
            gaps.append("missing_sentinel_counts")
        elif self.sentinel_total != 0:
            gaps.append("sentinel_activity_observed")
        if not self.positive_control_passed:
            gaps.append("positive_control_not_passed")
        if self.exit_code is None:
            gaps.append("missing_exit_code")
        if self.denial_code is None:
            gaps.append("missing_denial_code")
        return tuple(gaps)


@dataclass(frozen=True, slots=True)
class CaseResult:
    """Outcome of one adversarial case at one isolation level.

    ``passed`` is rejected at construction (``evidence_insufficient``)
    unless the evidence is complete; there is no way to construct a
    passed result from an exception name or a bare assertion.
    ``skipped`` and ``unverified`` are explicit non-passes.
    """

    case_id: str
    status: str
    level: str
    evidence: ObservationEvidence | None = None
    reason_code: str | None = None

    def __post_init__(self) -> None:
        if type(self.case_id) is not str or not _CASE_ID_RE.fullmatch(
                self.case_id):
            raise ConformanceError("invalid case id", code="invalid_result")
        if self.status not in CASE_STATUSES:
            raise ConformanceError("unknown case status",
                                   code="invalid_result")
        if self.level not in LEVELS:
            raise ConformanceError("unknown isolation level",
                                   code="invalid_level")
        if self.evidence is not None and type(
                self.evidence) is not ObservationEvidence:
            raise ConformanceError("evidence must be ObservationEvidence",
                                   code="invalid_result")
        if self.reason_code is not None and (
                type(self.reason_code) is not str
                or not _DENIAL_RE.fullmatch(self.reason_code)):
            raise ConformanceError("invalid reason code",
                                   code="invalid_result")
        if self.status == "passed":
            if self.evidence is None:
                raise ConformanceError(
                    "passed requires observation evidence",
                    code="evidence_insufficient")
            gaps = self.evidence.pass_evidence_gaps()
            if gaps:
                raise ConformanceError(
                    "passed evidence insufficient: " + ",".join(gaps),
                    code="evidence_insufficient")

    @property
    def is_pass(self) -> bool:
        return self.status == "passed"


def validate_case_result(case: AdversarialCase,
                         result: CaseResult) -> tuple:
    """Case-specific evidence problems for one result (empty = sound).

    Construction already guarantees generic pass evidence; this adds
    what only the case definition knows: the observed denial must be
    the expected one, and a sentinel-required case must actually
    have been sentinel-observed. Non-passed results return no gaps
    here; their status is itself the refusal reason.
    """
    if type(case) is not AdversarialCase or type(result) is not CaseResult:
        raise ConformanceError("validate needs a case and a result",
                               code="invalid_result")
    if result.case_id != case.case_id:
        return ("case_id_mismatch",)
    if result.status != "passed":
        return ()
    gaps = list(result.evidence.pass_evidence_gaps())
    if result.evidence.denial_code != case.expected_denial:
        gaps.append("denial_code_mismatch")
    if case.sentinel_required and not result.evidence.sentinel_observed:
        gaps.append("sentinel_not_observed")
    return tuple(gaps)


# ---------------------------------------------------------------------------
# Capability declarations bound to probe results (design 3.10 P10-E)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class CapabilityProbe:
    """Independent positive and negative probe outcomes for one
    declared capability (e.g. ``namespace``, ``cgroup``, ``seccomp``,
    ``egress_broker``). Both sides must pass, with a runner digest,
    before the capability may be claimed; a skipped, unverified, or
    missing side excludes it (missing report = not released).
    """

    capability: str
    positive_status: str
    negative_status: str
    runner_digest: str | None = None

    def __post_init__(self) -> None:
        _check_capability_name(self.capability, "probe capability")
        for name in ("positive_status", "negative_status"):
            if getattr(self, name) not in CASE_STATUSES:
                raise ConformanceError(f"unknown probe {name}",
                                       code="invalid_probe")
        _check_digest_or_none(self.runner_digest, "runner")

    @property
    def verified(self) -> bool:
        return (self.positive_status == "passed"
                and self.negative_status == "passed"
                and self.runner_digest is not None)


def _probe_index(probes) -> tuple:
    """(by-capability probe or None, duplicated capabilities)."""
    if type(probes) not in (tuple, list, frozenset, set):
        raise ConformanceError("probes must be a collection",
                               code="invalid_probe")
    by_capability: dict = {}
    duplicated: set = set()
    for probe in probes:
        if type(probe) is not CapabilityProbe:
            raise ConformanceError("probes must be CapabilityProbe",
                                   code="invalid_probe")
        if probe.capability in by_capability:
            duplicated.add(probe.capability)
        else:
            by_capability[probe.capability] = probe
    return by_capability, duplicated


def capability_exclusions(declared_capabilities, probes) -> tuple:
    """Sorted ``(capability, reason)`` for every declared capability
    that may not be claimed. Reasons: ``missing_probe``,
    ``duplicate_probe``, ``probe_failed``, ``probe_skipped``,
    ``probe_unverified``, ``missing_probe_evidence``. Duplicate
    probe reports are ambiguous evidence and fail closed."""
    declared = _check_capability_set(declared_capabilities,
                                     "declared capabilities")
    by_capability, duplicated = _probe_index(probes)
    exclusions = []
    for capability in sorted(declared):
        if capability in duplicated:
            exclusions.append((capability, "duplicate_probe"))
            continue
        probe = by_capability.get(capability)
        if probe is None:
            exclusions.append((capability, "missing_probe"))
            continue
        statuses = (probe.positive_status, probe.negative_status)
        if "failed" in statuses:
            exclusions.append((capability, "probe_failed"))
        elif "skipped" in statuses:
            exclusions.append((capability, "probe_skipped"))
        elif "unverified" in statuses:
            exclusions.append((capability, "probe_unverified"))
        elif probe.runner_digest is None:
            exclusions.append((capability, "missing_probe_evidence"))
    return tuple(exclusions)


def effective_capabilities(declared_capabilities, probes) -> frozenset:
    """Declared capabilities backed by a verified probe pair.

    Probes for undeclared capabilities never add a capability.
    """
    declared = _check_capability_set(declared_capabilities,
                                     "declared capabilities")
    excluded = {name for name, _ in capability_exclusions(declared, probes)}
    return frozenset(declared - excluded)


@dataclass(frozen=True, slots=True)
class BackendSelectionDecision:
    allowed: bool
    effective_capabilities: frozenset
    missing_capabilities: tuple = ()
    reasons: tuple = ()


def can_select_backend(declared_capabilities, probes,
                       required_capabilities=()) -> BackendSelectionDecision:
    """Fail-closed capability check feeding 10.1 ``select_backend``.

    Allowed only when every required capability is both declared and
    probe-verified. An undeclared or unverified requirement is a
    refusal with a fixed reason, never a silent downgrade. (Level
    and availability remain ``select_backend``'s checks; see
    :func:`effective_backend`.)
    """
    declared = _check_capability_set(declared_capabilities,
                                     "declared capabilities")
    required = _check_capability_set(required_capabilities,
                                     "required capabilities")
    effective = effective_capabilities(declared, probes)
    missing = tuple(sorted(required - effective))
    reasons = []
    exclusions = dict(capability_exclusions(declared, probes))
    for capability in missing:
        if capability not in declared:
            reasons.append(f"capability_not_declared:{capability}")
        else:
            reasons.append(
                f"capability_not_verified:{capability}:"
                f"{exclusions[capability]}")
    return BackendSelectionDecision(
        allowed=not missing,
        effective_capabilities=effective,
        missing_capabilities=missing,
        reasons=tuple(reasons),
    )


def effective_backend(backend: BackendCapability,
                      probes) -> BackendCapability:
    """The same backend carrying only probe-verified capabilities.

    Hand the result to 10.1 ``select_backend``: a required
    capability whose probe is missing or skipped is simply absent,
    so selection refuses instead of trusting the declaration.
    """
    if type(backend) is not BackendCapability:
        raise ConformanceError("backend must be BackendCapability",
                               code="invalid_capability")
    return BackendCapability(
        name=backend.name,
        level=backend.level,
        capabilities=effective_capabilities(backend.capabilities, probes),
        available=backend.available,
    )


# ---------------------------------------------------------------------------
# Suite evaluation gate
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SuiteEvaluation:
    """Gate outcome for one target level.

    ``allowed`` only with zero reasons: every registry case present
    exactly once, passed at or above the target level with sound
    evidence, suite digest equal to the registry digest, and one
    consistent runner digest. ``releasable_capabilities`` is the
    subset whose cases all pass soundly even when the whole level
    is refused; the rest are ``not_released_capabilities``.
    """

    allowed: bool
    target_level: str
    reasons: tuple = ()
    passed_case_ids: tuple = ()
    releasable_capabilities: tuple = ()
    not_released_capabilities: tuple = ()
    suite_digest: str = ""
    runner_digests: tuple = ()


def _check_registry(registry: object) -> CaseRegistry:
    if type(registry) is not CaseRegistry:
        raise ConformanceError("registry must be CaseRegistry",
                               code="invalid_registry")
    return registry


def _check_target_level(target_level: object) -> str:
    if target_level not in TARGET_LEVELS:
        raise ConformanceError(
            "target level must be container or microvm",
            code="invalid_level")
    return target_level


def _result_index(results) -> tuple:
    """(first result per case id, duplicate ids, all results)."""
    if type(results) not in (tuple, list, frozenset, set):
        raise ConformanceError("results must be a collection",
                               code="invalid_result")
    items = tuple(results)
    if any(type(item) is not CaseResult for item in items):
        raise ConformanceError("results must be CaseResult",
                               code="invalid_result")
    by_id: dict = {}
    duplicates: set = set()
    for item in items:
        if item.case_id in by_id:
            duplicates.add(item.case_id)
        else:
            by_id[item.case_id] = item
    return by_id, duplicates, items


def _case_sound(case: AdversarialCase, result: CaseResult | None,
                registry: CaseRegistry, target_level: str) -> bool:
    """One case fully supports a claim at ``target_level``."""
    if result is None or result.status != "passed":
        return False
    if validate_case_result(case, result):
        return False
    if result.evidence.suite_digest != registry.digest:
        return False
    needed = max(level_rank(target_level), level_rank(case.required_level))
    return level_rank(result.level) >= needed


def releasable_capabilities(results, target_level: str = "container",
                            registry: CaseRegistry = DEFAULT_REGISTRY
                            ) -> tuple:
    """Capability subset releasable at ``target_level``.

    A capability is releasable only when every case attributed to it
    is present once, passed soundly at the level, bound to this
    registry digest, and reported by a single runner. Other
    capabilities failing does not block this subset; the whole-level
    claim is :func:`evaluate_suite`'s separate decision.
    """
    registry = _check_registry(registry)
    _check_target_level(target_level)
    by_id, duplicates, _ = _result_index(results)
    releasable = []
    for capability in registry.capabilities:
        cases = registry.cases_for_capability(capability)
        if any(case.case_id in duplicates for case in cases):
            continue
        if not all(_case_sound(case, by_id.get(case.case_id), registry,
                               target_level) for case in cases):
            continue
        runners = {by_id[case.case_id].evidence.runner_digest
                   for case in cases}
        if len(runners) != 1:
            continue
        releasable.append(capability)
    return tuple(releasable)


def evaluate_suite(results, target_level: str = "container",
                   registry: CaseRegistry = DEFAULT_REGISTRY,
                   expected_runner_digest: str | None = None
                   ) -> SuiteEvaluation:
    """Fail-closed suite gate for a container/microvm claim.

    Reasons are collected in fixed order: duplicate/unknown/missing
    cases, failed/skipped/unverified cases, insufficient evidence,
    insufficient level, suite digest mismatch, runner digest
    mismatch (mixed runners, or not the expected runner). A result
    recorded at container level never releases a microvm claim.
    """
    registry = _check_registry(registry)
    _check_target_level(target_level)
    if expected_runner_digest is not None:
        _check_digest_or_none(expected_runner_digest, "runner")
    by_id, duplicates, items = _result_index(results)
    reasons: list = []
    for case_id in sorted(duplicates):
        reasons.append(f"duplicate_result:{case_id}")
    known = set(registry.case_ids)
    for case_id in sorted(set(by_id) - known):
        reasons.append(f"unknown_case:{case_id}")
    for case in registry.cases:
        if case.case_id not in by_id:
            reasons.append(f"missing_case:{case.case_id}")
    for status, label in (("failed", "case_failed"),
                          ("skipped", "case_skipped"),
                          ("unverified", "case_unverified")):
        for case in registry.cases:
            result = by_id.get(case.case_id)
            if result is not None and result.status == status:
                reasons.append(f"{label}:{case.case_id}")
    for case in registry.cases:
        result = by_id.get(case.case_id)
        if result is not None and validate_case_result(case, result):
            reasons.append(f"insufficient_evidence:{case.case_id}")
    for case in registry.cases:
        result = by_id.get(case.case_id)
        if result is None or result.status != "passed":
            continue
        needed = max(level_rank(target_level),
                     level_rank(case.required_level))
        if level_rank(result.level) < needed:
            reasons.append(f"insufficient_level:{case.case_id}")
    for case in registry.cases:
        result = by_id.get(case.case_id)
        if (result is not None and result.evidence is not None
                and result.evidence.suite_digest is not None
                and result.evidence.suite_digest != registry.digest):
            reasons.append(f"suite_digest_mismatch:{case.case_id}")
    runner_digests = tuple(sorted({
        item.evidence.runner_digest for item in items
        if item.status == "passed" and item.evidence is not None
        and item.evidence.runner_digest is not None
        and item.case_id in known
    }))
    if len(runner_digests) > 1 or (
            expected_runner_digest is not None
            and runner_digests != (expected_runner_digest,)):
        reasons.append("runner_digest_mismatch")
    releasable = releasable_capabilities(items, target_level, registry)
    return SuiteEvaluation(
        allowed=not reasons,
        target_level=target_level,
        reasons=tuple(reasons),
        passed_case_ids=tuple(
            case.case_id for case in registry.cases
            if _case_sound(case, by_id.get(case.case_id), registry,
                           target_level)
            and case.case_id not in duplicates),
        releasable_capabilities=releasable,
        not_released_capabilities=tuple(
            name for name in registry.capabilities
            if name not in releasable),
        suite_digest=registry.digest,
        runner_digests=runner_digests,
    )


# ---------------------------------------------------------------------------
# Adapter to the Phase 10.4 release report shape
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SuiteReleaseInputs:
    """Release-report inputs derived from a suite outcome.

    ``counts`` total is the registry size plus any duplicate/unknown
    results (each counted failed, never hidden). ``unverified`` and
    ``missing`` are exposed explicitly alongside the counts: inside
    ``counts`` they fold into ``skipped`` attributed to their
    capability, so the 10.4 gate excludes that capability instead
    of releasing it, while the distinct numbers stay auditable.
    """

    counts: TestCounts
    capabilities: tuple
    not_released_capabilities: tuple
    suite_digest: str
    unverified: int = 0
    missing: int = 0


def suite_to_release_inputs(results, target_level: str = "container",
                            registry: CaseRegistry = DEFAULT_REGISTRY
                            ) -> SuiteReleaseInputs:
    """Convert suite results to 10.4 ``TestCounts`` + attribution.

    Passed counts only sound passes at ``target_level`` (evidence,
    denial, sentinel, level, and suite-digest checks included);
    a passed-but-unsound case counts failed. Failed counts failed;
    skipped, unverified, and missing count as attributed skipped.
    Capability names here are the registry's underscore names, which
    satisfy the 10.4 ``CapabilityResult`` shape. This adapter does
    not build a ``ReleaseReport`` or decide release; the host feeds
    ``counts``/``capabilities``/``suite_digest`` into 10.4 and its
    gate decides.
    """
    registry = _check_registry(registry)
    _check_target_level(target_level)
    by_id, duplicates, items = _result_index(results)
    known = set(registry.case_ids)
    extra_failed = sum(1 for item in items if item.case_id not in known)
    extra_failed += sum(1 for item in items
                        if item.case_id in duplicates) - len(duplicates)
    passed = failed = skipped = unverified = missing = 0
    per_capability = {name: [0, 0] for name in registry.capabilities}
    for case in registry.cases:
        result = by_id.get(case.case_id)
        bucket = per_capability[case.capability]
        if case.case_id in duplicates:
            failed += 1
            bucket[1] += 1
        elif result is None:
            missing += 1
            skipped += 1
            bucket[0] += 1
        elif _case_sound(case, result, registry, target_level):
            passed += 1
        elif result.status == "skipped":
            skipped += 1
            bucket[0] += 1
        elif result.status == "unverified":
            unverified += 1
            skipped += 1
            bucket[0] += 1
        else:  # failed, or passed but unsound at this level/evidence
            failed += 1
            bucket[1] += 1
    failed += extra_failed
    counts = TestCounts(
        total=len(registry) + extra_failed,
        passed=passed, failed=failed, skipped=skipped)
    capabilities = tuple(
        CapabilityResult(name, skipped=per_capability[name][0],
                         failed=per_capability[name][1])
        for name in registry.capabilities)
    releasable = releasable_capabilities(items, target_level, registry)
    return SuiteReleaseInputs(
        counts=counts,
        capabilities=capabilities,
        not_released_capabilities=tuple(
            name for name in registry.capabilities
            if name not in releasable),
        suite_digest=registry.digest,
        unverified=unverified,
        missing=missing,
    )
