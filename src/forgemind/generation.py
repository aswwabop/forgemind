"""Phase 10-D contract layer: plugin generations, upgrade planning and
state machine, revocation checks, and the release gate.

Contract layer only, pure standard library, no I/O. This module freezes
a plugin set into a generation snapshot, plans a deterministic upgrade
(topological start order, reverse stop order), models the upgrade
execution state machine as immutable transitions, decides yanked
generation questions, and evaluates a release report against a
fail-closed gate. It does not install, start, stop, or health-check
any plugin, does not switch a live generation, and does not measure
anything: every digest, count, and metric value is supplied by the
caller, and a decision here is an instruction for a future host /
runner, not an action taken. See docs/phase10-increment-10.4.md.

Trust boundary: a snapshot digest only binds the fields listed in the
canonical form; it does not authenticate a publisher, prove the
artifact bytes behind ``artifact_digest`` exist, or prove the host
actually ran the generation it reports. Revoked-generation sets,
test counts, and metric values are host assertions evaluated as
given. Design: docs/phase9-10-design.md sections 2.5-2.7, 3.10
(P10-D), and 4.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass, field

from .plugin_manifest import ManifestError, SemVer

__all__ = [
    "DEFAULT_REQUIRED_METRICS",
    "FAILURE_REASONS",
    "GENERATION_STATES",
    "MAX_DEPENDENCY_DEPTH",
    "MAX_DEPENDENCY_EDGES",
    "MAX_PLUGINS_PER_GENERATION",
    "CapabilityResult",
    "ChangedPlugin",
    "DependencyEdge",
    "GenerationDiff",
    "GenerationError",
    "GenerationSnapshot",
    "MetricResult",
    "PluginSnapshot",
    "ReleaseGateDecision",
    "ReleaseReport",
    "RequiredMetric",
    "RevocationDecision",
    "TestCounts",
    "UpgradeExecution",
    "UpgradePlan",
    "check_generation_target",
    "diff_generations",
    "evaluate_release_gate",
    "plan_upgrade",
]

# Design 2.6 default resolution limits. Depth is the longest dependency
# chain measured in edges: a lone plugin has depth 0, a chain of nine
# plugins has depth 8 and is allowed, ten plugins (depth 9) is not.
MAX_PLUGINS_PER_GENERATION = 64
MAX_DEPENDENCY_EDGES = 256
MAX_DEPENDENCY_DEPTH = 8
_MAX_GENERATION_NUMBER = 2**63 - 1
_FORMAT_VERSION = 1

_PLUGIN_ID_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}")
_DIGEST_RE = re.compile(r"[0-9a-f]{64}")
_NAME_RE = re.compile(r"[a-z][a-z0-9_]{0,63}")
_UNIT_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_/.-]{0,31}")

GENERATION_STATES = frozenset(
    {
        "planned",
        "starting",
        "health_check",
        "committed",
        "failed",
        "rolling_back",
        "rolled_back",
        "quarantined",
    }
)

# Fixed failure reason codes, and the states each may be reported from.
# A health failure cannot be reported before the health phase, and a
# dependency start failure cannot be reported during it; a late or
# misattributed failure is refused rather than recorded.
FAILURE_REASONS = {
    "dependency_start_failed": frozenset({"starting"}),
    "health_check_failed": frozenset({"health_check"}),
    "upgrade_timeout": frozenset({"starting", "health_check"}),
}


class GenerationError(ValueError):
    """A generation/planner/state/release operation was refused.

    ``code`` is a fixed machine-readable reason; callers must branch on
    it, never on the message text. Codes: invalid_plugin_id, invalid_snapshot,
    invalid_version, invalid_digest, invalid_generation_number,
    duplicate_plugin_id, plugin_limit_exceeded,
    generation_not_monotonic, yanked_generation,
    yanked_rollback_target, operator_override_required,
    same_version_artifact_replacement, invalid_dependency_edge,
    duplicate_dependency_edge, edge_limit_exceeded,
    missing_dependency, dependency_cycle, depth_limit_exceeded,
    invalid_revoked_set, invalid_purpose, stale_expected_state,
    invalid_transition, invalid_failure_reason, rollback_incomplete,
    quarantined, invalid_test_counts, invalid_metric,
    invalid_capability, invalid_report.
    """

    def __init__(self, message: str, *, code: str) -> None:
        super().__init__(message)
        self.code = code


def _check_plugin_id(value: object) -> str:
    if type(value) is not str or not _PLUGIN_ID_RE.fullmatch(value):
        raise GenerationError("invalid plugin_id", code="invalid_plugin_id")
    return value


def _check_digest(value: object, what: str) -> str:
    if type(value) is not str or not _DIGEST_RE.fullmatch(value):
        raise GenerationError(
            f"{what} must be 64 lowercase hex characters",
            code="invalid_digest",
        )
    return value


def _check_generation_number(value: object) -> int:
    if type(value) is not int or not 0 <= value <= _MAX_GENERATION_NUMBER:
        raise GenerationError(
            "generation number must be an integer in "
            f"0..{_MAX_GENERATION_NUMBER}",
            code="invalid_generation_number",
        )
    return value


def _check_revoked(value: object) -> frozenset:
    if isinstance(value, (str, bytes)) or value is None:
        raise GenerationError(
            "revoked generations must be a collection of integers",
            code="invalid_revoked_set",
        )
    try:
        items = frozenset(value)  # type: ignore[arg-type]
    except TypeError:
        raise GenerationError(
            "revoked generations must be a collection of integers",
            code="invalid_revoked_set",
        ) from None
    for item in items:
        if type(item) is not int or not 0 <= item <= _MAX_GENERATION_NUMBER:
            raise GenerationError(
                "revoked generation entries must be generation numbers",
                code="invalid_revoked_set",
            )
    return items


# ---------------------------------------------------------------------------
# Generation snapshot
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PluginSnapshot:
    """One frozen plugin entry of a generation.

    ``version`` must be strict SemVer (design 2.6); build metadata is
    preserved in the string but, per SemVer, does not create a new
    version for the same-version artifact-replacement rule.
    ``artifact_digest`` binds the immutable artifact bytes and
    ``policy_digest`` the effective policy the plugin was approved
    under; both are 64 lowercase hex SHA-256 digests.
    """

    plugin_id: str
    version: str
    artifact_digest: str
    policy_digest: str

    def __post_init__(self) -> None:
        _check_plugin_id(self.plugin_id)
        try:
            SemVer.parse(self.version)
        except ManifestError:
            raise GenerationError(
                "plugin version must be strict SemVer",
                code="invalid_version",
            ) from None
        _check_digest(self.artifact_digest, "artifact_digest")
        _check_digest(self.policy_digest, "policy_digest")

    @property
    def semver(self) -> SemVer:
        return SemVer.parse(self.version)


@dataclass(frozen=True, slots=True)
class GenerationSnapshot:
    """A frozen plugin set under one generation number.

    ``plugins`` is normalised to a tuple sorted by ``plugin_id`` ASCII
    order at construction, so input order never affects equality or
    the snapshot digest, and no mutable input reference is retained.
    An empty plugin set is a legal snapshot (nothing enabled); it is
    distinct from a missing snapshot and has its own digest. Numbers
    are host-assigned and must increase monotonically across an
    upgrade (checked by the planner); this type only bounds the range.
    """

    number: int
    plugins: tuple = ()

    def __post_init__(self) -> None:
        _check_generation_number(self.number)
        if isinstance(self.plugins, (str, bytes)) or self.plugins is None:
            raise GenerationError(
                "plugins must be a collection of PluginSnapshot",
                code="invalid_snapshot",
            )
        try:
            items = tuple(self.plugins)
        except TypeError:
            raise GenerationError(
                "plugins must be a collection of PluginSnapshot",
                code="invalid_snapshot",
            ) from None
        for item in items:
            if type(item) is not PluginSnapshot:
                raise GenerationError(
                    "plugins must be PluginSnapshot entries",
                    code="duplicate_plugin_id",
                )
        if len(items) > MAX_PLUGINS_PER_GENERATION:
            raise GenerationError(
                f"more than {MAX_PLUGINS_PER_GENERATION} plugins",
                code="plugin_limit_exceeded",
            )
        ids = [item.plugin_id for item in items]
        if len(set(ids)) != len(ids):
            raise GenerationError(
                "duplicate plugin_id in generation",
                code="duplicate_plugin_id",
            )
        object.__setattr__(
            self, "plugins", tuple(sorted(items, key=lambda p: p.plugin_id))
        )

    @property
    def plugin_ids(self) -> tuple:
        return tuple(item.plugin_id for item in self.plugins)

    def get(self, plugin_id: str) -> PluginSnapshot | None:
        for item in self.plugins:
            if item.plugin_id == plugin_id:
                return item
        return None

    def canonical_bytes(self) -> bytes:
        """Versioned canonical form: sorted keys, compact JSON, ASCII.

        Covers the generation number and every plugin field; the
        digest itself is not an input.
        """
        payload = {
            "v": _FORMAT_VERSION,
            "number": self.number,
            "plugins": [
                {
                    "plugin_id": item.plugin_id,
                    "version": item.version,
                    "artifact_digest": item.artifact_digest,
                    "policy_digest": item.policy_digest,
                }
                for item in self.plugins
            ],
        }
        return json.dumps(
            payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True
        ).encode("ascii")

    @property
    def digest(self) -> str:
        return hashlib.sha256(self.canonical_bytes()).hexdigest()


# ---------------------------------------------------------------------------
# Diff
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ChangedPlugin:
    """A plugin present in both generations with different fields.

    ``artifact_replaced`` marks different artifact bytes. When the
    version is also unchanged (SemVer equality, build metadata
    ignored) that is a same-version byte replacement, which design
    2.6 forbids: the planner refuses it. A policy-digest-only change
    is a host policy change, not new artifact bytes, and does not
    require a version bump.
    """

    plugin_id: str
    old: PluginSnapshot
    new: PluginSnapshot

    @property
    def version_changed(self) -> bool:
        return self.old.semver != self.new.semver

    @property
    def artifact_replaced(self) -> bool:
        return self.old.artifact_digest != self.new.artifact_digest

    @property
    def policy_changed(self) -> bool:
        return self.old.policy_digest != self.new.policy_digest

    @property
    def same_version_artifact_replacement(self) -> bool:
        return self.artifact_replaced and not self.version_changed


@dataclass(frozen=True, slots=True)
class GenerationDiff:
    """Mutually exclusive per-id classification, each tuple sorted."""

    added: tuple = ()
    removed: tuple = ()
    changed: tuple = ()  # tuple[ChangedPlugin, ...]
    unchanged: tuple = ()


def diff_generations(
    current: GenerationSnapshot, target: GenerationSnapshot
) -> GenerationDiff:
    """Classify plugin ids between two snapshots. Pure reporting:
    a same-version artifact replacement is marked on the changed
    entry, not refused here; refusing it is the planner's job."""
    if type(current) is not GenerationSnapshot or type(
        target
    ) is not GenerationSnapshot:
        raise GenerationError(
            "diff needs two GenerationSnapshot values",
            code="invalid_generation_number",
        )
    old = {item.plugin_id: item for item in current.plugins}
    new = {item.plugin_id: item for item in target.plugins}
    added = tuple(sorted(new.keys() - old.keys()))
    removed = tuple(sorted(old.keys() - new.keys()))
    changed = []
    unchanged = []
    for plugin_id in sorted(old.keys() & new.keys()):
        if old[plugin_id] == new[plugin_id]:
            unchanged.append(plugin_id)
        else:
            changed.append(
                ChangedPlugin(plugin_id, old[plugin_id], new[plugin_id])
            )
    return GenerationDiff(
        added=added,
        removed=removed,
        changed=tuple(changed),
        unchanged=tuple(unchanged),
    )


# ---------------------------------------------------------------------------
# Revocation (yanked generations)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class RevocationDecision:
    """Pure decision about using a generation as a target.

    ``reason_code`` is ``ok`` when nothing was revoked,
    ``yanked_generation`` / ``yanked_rollback_target`` for refusals,
    and ``emergency_rollback_override`` when an explicit operator
    override allowed an emergency rollback to a yanked generation;
    the host must record that code in its audit trail.
    """

    allowed: bool
    reason_code: str
    generation_number: int
    purpose: str
    operator_override: bool = False


def check_generation_target(
    generation_number: int,
    revoked_generations,
    *,
    purpose: str = "upgrade",
    operator_override: bool = False,
) -> RevocationDecision:
    """Decide whether a generation may be an upgrade/rollback target.

    A yanked generation is never an upgrade target, and an operator
    override does not change that. Rolling back to a yanked
    generation is refused unless ``operator_override`` is explicitly
    True (emergency rollback); the decision then carries the
    ``emergency_rollback_override`` reason code for audit. This only
    decides; it executes nothing and reads no external state.
    """
    _check_generation_number(generation_number)
    revoked = _check_revoked(revoked_generations)
    if purpose not in ("upgrade", "rollback"):
        raise GenerationError(
            "purpose must be 'upgrade' or 'rollback'", code="invalid_purpose"
        )
    if type(operator_override) is not bool:
        raise GenerationError(
            "operator_override must be a bool",
            code="operator_override_required",
        )
    if generation_number not in revoked:
        return RevocationDecision(
            True, "ok", generation_number, purpose, operator_override
        )
    if purpose == "upgrade":
        return RevocationDecision(
            False, "yanked_generation", generation_number, purpose,
            operator_override,
        )
    if not operator_override:
        return RevocationDecision(
            False, "yanked_rollback_target", generation_number, purpose,
            False,
        )
    return RevocationDecision(
        True, "emergency_rollback_override", generation_number, purpose,
        True,
    )


# ---------------------------------------------------------------------------
# Upgrade planner
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class DependencyEdge:
    """``plugin_id`` depends on ``depends_on``: the dependency starts
    first and stops last. Edges describe the target generation's
    graph (or, for ``current_edges``, the current generation's)."""

    plugin_id: str
    depends_on: str

    def __post_init__(self) -> None:
        _check_plugin_id(self.plugin_id)
        _check_plugin_id(self.depends_on)


@dataclass(frozen=True, slots=True)
class UpgradePlan:
    """A validated upgrade: deterministic orders plus the diff.

    ``start_order`` is a topological order of the target graph with
    same-layer ties broken by ``plugin_id`` ASCII order;
    ``stop_order`` is its strict reverse. ``rollback_start_order``
    is the topological start order of the *current* generation and
    is only present when the caller supplied ``current_edges``;
    without them this layer does not guess an old-graph order.
    """

    current: GenerationSnapshot
    target: GenerationSnapshot
    start_order: tuple
    stop_order: tuple
    diff: GenerationDiff
    rollback_start_order: tuple | None = None
    rollback_stop_order: tuple | None = None

    def __post_init__(self) -> None:
        # A plan value must be internally consistent even if built
        # directly instead of via plan_upgrade: orders are exact
        # permutations, stop is the strict reverse, the diff matches
        # the snapshots, and numbers increase. (Whether the order
        # respects a particular edge set is the planner's check; the
        # edges are not retained here.)
        if type(self.current) is not GenerationSnapshot or type(
            self.target
        ) is not GenerationSnapshot:
            raise GenerationError(
                "plan needs two GenerationSnapshot values",
                code="invalid_generation_number",
            )
        if self.target.number <= self.current.number:
            raise GenerationError(
                "target generation number must exceed the current one",
                code="generation_not_monotonic",
            )
        for name in ("start_order", "stop_order"):
            value = getattr(self, name)
            if isinstance(value, (str, bytes)) or value is None:
                raise GenerationError(
                    f"{name} must be a tuple of plugin ids",
                    code="invalid_dependency_edge",
                )
            object.__setattr__(self, name, tuple(value))
        if sorted(self.start_order) != sorted(self.target.plugin_ids) \
                or len(set(self.start_order)) != len(self.start_order):
            raise GenerationError(
                "start_order must list each target plugin once",
                code="invalid_dependency_edge",
            )
        if self.stop_order != tuple(reversed(self.start_order)):
            raise GenerationError(
                "stop_order must be the strict reverse of start_order",
                code="invalid_dependency_edge",
            )
        if type(self.diff) is not GenerationDiff or self.diff != \
                diff_generations(self.current, self.target):
            raise GenerationError(
                "diff does not match the snapshots",
                code="invalid_dependency_edge",
            )
        if (self.rollback_start_order is None) != \
                (self.rollback_stop_order is None):
            raise GenerationError(
                "rollback orders come as a pair",
                code="invalid_dependency_edge",
            )
        if self.rollback_start_order is not None:
            object.__setattr__(
                self, "rollback_start_order",
                tuple(self.rollback_start_order))
            object.__setattr__(
                self, "rollback_stop_order",
                tuple(self.rollback_stop_order))
            if sorted(self.rollback_start_order) != \
                    sorted(self.current.plugin_ids) or \
                    self.rollback_stop_order != \
                    tuple(reversed(self.rollback_start_order)):
                raise GenerationError(
                    "rollback order must list each current plugin once "
                    "with stop as its strict reverse",
                    code="invalid_dependency_edge",
                )


def _topological_order(snapshot: GenerationSnapshot, edges: tuple) -> tuple:
    """Validate the graph and return the deterministic start order.

    Refusal priority is fixed so the same input always yields the
    same code: edge limit, duplicate edge, missing dependency,
    cycle (a self-dependency is a cycle), then depth limit.
    """
    if len(edges) > MAX_DEPENDENCY_EDGES:
        raise GenerationError(
            f"more than {MAX_DEPENDENCY_EDGES} dependency edges",
            code="edge_limit_exceeded",
        )
    seen = set()
    for edge in edges:
        if type(edge) is not DependencyEdge:
            raise GenerationError(
                "edges must be DependencyEdge entries",
                code="invalid_dependency_edge",
            )
        key = (edge.plugin_id, edge.depends_on)
        if key in seen:
            raise GenerationError(
                "duplicate dependency edge", code="duplicate_dependency_edge"
            )
        seen.add(key)
    known = set(snapshot.plugin_ids)
    for edge in sorted(seen):
        if edge[0] not in known or edge[1] not in known:
            raise GenerationError(
                "dependency edge names a plugin outside the generation",
                code="missing_dependency",
            )
    deps = {plugin_id: set() for plugin_id in known}
    for plugin_id, depends_on in seen:
        deps[plugin_id].add(depends_on)
    # Layered Kahn: each layer is every node whose dependencies are all
    # in earlier layers, sorted by plugin_id ASCII order.
    placed: list = []
    placed_set: set = set()
    remaining = dict(deps)
    depth = 0
    while remaining:
        layer = sorted(
            pid for pid, needs in remaining.items() if needs <= placed_set
        )
        if not layer:
            raise GenerationError(
                "dependency cycle", code="dependency_cycle"
            )
        if placed and depth >= MAX_DEPENDENCY_DEPTH:
            # A further layer would make the longest chain exceed the
            # depth limit (layers - 1 edges).
            raise GenerationError(
                f"dependency depth over {MAX_DEPENDENCY_DEPTH}",
                code="depth_limit_exceeded",
            )
        if placed:
            depth += 1
        for pid in layer:
            placed.append(pid)
            placed_set.add(pid)
            del remaining[pid]
    return tuple(placed)


def plan_upgrade(
    current: GenerationSnapshot,
    target: GenerationSnapshot,
    edges=(),
    *,
    current_edges=None,
    revoked_generations=frozenset(),
    operator_override: bool = False,
) -> UpgradePlan:
    """Plan an upgrade from ``current`` to ``target`` or refuse it.

    Fail-closed with a fixed refusal priority: snapshot types,
    monotonic number (target must be strictly newer), yanked target
    (an operator override never allows upgrading *to* a yanked
    generation), same-version artifact replacement, then the target
    graph checks of :func:`_topological_order`, then the current
    graph when ``current_edges`` is supplied. An empty target set is
    a legal disable-all upgrade. Planning starts and stops nothing.
    """
    if type(current) is not GenerationSnapshot or type(
        target
    ) is not GenerationSnapshot:
        raise GenerationError(
            "plan needs two GenerationSnapshot values",
            code="invalid_generation_number",
        )
    if target.number <= current.number:
        raise GenerationError(
            "target generation number must exceed the current one",
            code="generation_not_monotonic",
        )
    decision = check_generation_target(
        target.number,
        revoked_generations,
        purpose="upgrade",
        operator_override=operator_override,
    )
    if not decision.allowed:
        raise GenerationError(
            "target generation is yanked", code=decision.reason_code
        )
    diff = diff_generations(current, target)
    for entry in diff.changed:
        if entry.same_version_artifact_replacement:
            raise GenerationError(
                "same version with different artifact bytes; "
                "publish a new version",
                code="same_version_artifact_replacement",
            )
    if isinstance(edges, (str, bytes)) or edges is None:
        raise GenerationError(
            "edges must be a collection of DependencyEdge",
            code="invalid_dependency_edge",
        )
    try:
        edge_tuple = tuple(edges)
    except TypeError:
        raise GenerationError(
            "edges must be a collection of DependencyEdge",
            code="invalid_dependency_edge",
        ) from None
    start_order = _topological_order(target, edge_tuple)
    rollback_start = None
    rollback_stop = None
    if current_edges is not None:
        if isinstance(current_edges, (str, bytes)):
            raise GenerationError(
                "current_edges must be a collection of DependencyEdge",
                code="invalid_dependency_edge",
            )
        try:
            current_tuple = tuple(current_edges)
        except TypeError:
            raise GenerationError(
                "current_edges must be a collection of DependencyEdge",
                code="invalid_dependency_edge",
            ) from None
        rollback_start = _topological_order(current, current_tuple)
        rollback_stop = tuple(reversed(rollback_start))
    return UpgradePlan(
        current=current,
        target=target,
        start_order=start_order,
        stop_order=tuple(reversed(start_order)),
        diff=diff,
        rollback_start_order=rollback_start,
        rollback_stop_order=rollback_stop,
    )


# ---------------------------------------------------------------------------
# Upgrade execution state machine (pure logic)
# ---------------------------------------------------------------------------

_EXECUTION_SEAL = object()


@dataclass(frozen=True, slots=True)
class UpgradeExecution:
    """Immutable upgrade execution state; transitions return new values.

    Path: planned -> starting -> health_check -> committed. A failure
    in starting/health_check (fixed reason codes, see
    FAILURE_REASONS) moves to failed, then rolling_back, then
    rolled_back only when the restored digest equals the complete
    old generation digest. The old generation stays the active one
    until commit, so a partial new/old mix can never become the
    committed state; after a rollback failure the execution is
    quarantined, no generation is trusted active, and new enablement
    is forbidden. Every transition is CAS-style: the caller states
    the ``expected`` state it observed; a mismatch is refused as
    ``stale_expected_state`` before legality is judged, so a late
    health result cannot overwrite a failed or rolled-back state.
    This models decisions only; a host performs the actual starts,
    stops, and health probes.
    """

    plan: UpgradePlan
    state: str = "planned"
    failure_reason: str | None = None
    rollback_override_reason: str | None = None
    # Transitions seal the values they produce; a non-planned state
    # cannot be constructed directly, so committed/rolled_back can
    # only be reached through the checked transition path.
    _seal: object = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        if type(self.plan) is not UpgradePlan:
            raise GenerationError(
                "execution needs an UpgradePlan", code="invalid_transition"
            )
        if self.state not in GENERATION_STATES:
            raise GenerationError(
                "unknown execution state", code="invalid_transition"
            )
        if self.state != "planned" and self._seal is not _EXECUTION_SEAL:
            raise GenerationError(
                "non-planned states are reached only by transition",
                code="invalid_transition",
            )
        if self.failure_reason is not None and (
            self.failure_reason not in FAILURE_REASONS
            and self.failure_reason != "rollback_failed"
        ):
            raise GenerationError(
                "unknown failure reason", code="invalid_failure_reason"
            )
        if self.state in ("planned", "starting", "health_check",
                          "committed") and self.failure_reason is not None:
            raise GenerationError(
                "failure reason set before any failure",
                code="invalid_failure_reason",
            )
        if self.state in ("failed", "rolling_back", "rolled_back") and \
                self.failure_reason not in FAILURE_REASONS:
            raise GenerationError(
                "failed/rolling-back states keep their failure reason",
                code="invalid_failure_reason",
            )
        if self.state == "quarantined" and \
                self.failure_reason != "rollback_failed":
            raise GenerationError(
                "quarantine is entered only by rollback failure",
                code="invalid_failure_reason",
            )
        if self.rollback_override_reason not in (
                None, "emergency_rollback_override"):
            raise GenerationError(
                "unknown rollback override reason",
                code="invalid_failure_reason",
            )
        if self.rollback_override_reason is not None and self.state not in (
                "rolling_back", "rolled_back", "quarantined"):
            raise GenerationError(
                "rollback override recorded before rollback",
                code="invalid_failure_reason",
            )

    @property
    def active_generation(self) -> GenerationSnapshot | None:
        """The generation trusted as active in this state.

        Old generation until commit; target only once committed; the
        complete old generation again once rolled back; ``None`` when
        quarantined (nothing may be assumed running intact).
        """
        if self.state == "committed":
            return self.plan.target
        if self.state == "quarantined":
            return None
        return self.plan.current

    @property
    def allows_new_enablement(self) -> bool:
        """New enablement is allowed only from a settled state:
        committed or rolled_back. In-flight states and quarantine
        forbid it (design: rollback failure quarantines the unit)."""
        return self.state in ("committed", "rolled_back")

    def _cas(self, expected: str) -> None:
        if expected not in GENERATION_STATES:
            raise GenerationError(
                "unknown expected state", code="invalid_transition"
            )
        if expected != self.state:
            raise GenerationError(
                f"expected {expected}, state is {self.state}",
                code="stale_expected_state",
            )

    def _require(self, expected: str, allowed_from: frozenset) -> None:
        self._cas(expected)
        if self.state == "quarantined":
            raise GenerationError(
                "execution is quarantined", code="quarantined"
            )
        if self.state not in allowed_from:
            raise GenerationError(
                f"cannot transition from {self.state}",
                code="invalid_transition",
            )

    def _next(self, state: str, **changes) -> "UpgradeExecution":
        values = {
            "plan": self.plan,
            "state": state,
            "failure_reason": self.failure_reason,
            "rollback_override_reason": self.rollback_override_reason,
            "_seal": _EXECUTION_SEAL,
        }
        values.update(changes)
        return UpgradeExecution(**values)

    def begin(self, *, expected: str = "planned") -> "UpgradeExecution":
        self._require(expected, frozenset({"planned"}))
        return self._next("starting")

    def begin_health_check(
        self, *, expected: str = "starting"
    ) -> "UpgradeExecution":
        self._require(expected, frozenset({"starting"}))
        return self._next("health_check")

    def commit(self, *, expected: str = "health_check") -> "UpgradeExecution":
        """Commit the complete target generation. Reachable only from
        health_check, so no partial start can be committed."""
        self._require(expected, frozenset({"health_check"}))
        return self._next("committed")

    def fail(
        self, reason: str, *, expected: str
    ) -> "UpgradeExecution":
        """Record a start/health/timeout failure with its fixed code."""
        self._cas(expected)
        if self.state == "quarantined":
            raise GenerationError(
                "execution is quarantined", code="quarantined"
            )
        if reason not in FAILURE_REASONS:
            raise GenerationError(
                "unknown failure reason", code="invalid_failure_reason"
            )
        if self.state not in FAILURE_REASONS[reason]:
            raise GenerationError(
                f"{reason} cannot be reported from {self.state}",
                code="invalid_failure_reason",
            )
        return self._next("failed", failure_reason=reason)

    def begin_rollback(
        self,
        *,
        expected: str = "failed",
        revoked_generations=frozenset(),
        operator_override: bool = False,
    ) -> "UpgradeExecution":
        """Start restoring the complete old generation.

        If the old generation has been yanked since planning, the
        rollback is refused (``yanked_rollback_target``) unless the
        operator explicitly overrides for an emergency rollback; the
        override reason code is then recorded on the execution for
        audit. Refusal leaves the execution in ``failed``.
        """
        self._require(expected, frozenset({"failed"}))
        decision = check_generation_target(
            self.plan.current.number,
            revoked_generations,
            purpose="rollback",
            operator_override=operator_override,
        )
        if not decision.allowed:
            raise GenerationError(
                "rollback target generation is yanked",
                code=decision.reason_code,
            )
        override_reason = (
            decision.reason_code
            if decision.reason_code == "emergency_rollback_override"
            else self.rollback_override_reason
        )
        return self._next(
            "rolling_back", rollback_override_reason=override_reason
        )

    def complete_rollback(
        self, restored_digest: str, *, expected: str = "rolling_back"
    ) -> "UpgradeExecution":
        """Finish rollback only on proof of the complete old
        generation: ``restored_digest`` must equal the old snapshot
        digest exactly. A partial/mixed restoration is refused as
        ``rollback_incomplete`` and the state stays rolling_back."""
        self._require(expected, frozenset({"rolling_back"}))
        _check_digest(restored_digest, "restored_digest")
        if restored_digest != self.plan.current.digest:
            raise GenerationError(
                "restored state is not the complete old generation",
                code="rollback_incomplete",
            )
        return self._next("rolled_back")

    def fail_rollback(
        self, *, expected: str = "rolling_back"
    ) -> "UpgradeExecution":
        """Rollback itself failed: quarantine the unit. No generation
        is trusted active and new enablement is forbidden until a
        host-side operator process resolves it (not modelled here)."""
        self._require(expected, frozenset({"rolling_back"}))
        return self._next("quarantined", failure_reason="rollback_failed")


# ---------------------------------------------------------------------------
# Release / capacity report and gate
# ---------------------------------------------------------------------------


def _check_count(value: object, what: str) -> int:
    if type(value) is not int or not 0 <= value <= 2**63 - 1:
        raise GenerationError(
            f"{what} must be a non-negative integer",
            code="invalid_test_counts",
        )
    return value


@dataclass(frozen=True, slots=True)
class TestCounts:
    """Test outcome counts; must be internally consistent."""

    total: int
    passed: int
    failed: int
    skipped: int

    def __post_init__(self) -> None:
        for name in ("total", "passed", "failed", "skipped"):
            _check_count(getattr(self, name), name)
        if self.passed + self.failed + self.skipped != self.total:
            raise GenerationError(
                "passed + failed + skipped must equal total",
                code="invalid_test_counts",
            )


@dataclass(frozen=True, slots=True)
class CapabilityResult:
    """Per-capability test attribution. A capability with skipped
    tests is marked not released (design 3.9/3.10: a skip is never a
    pass); other capabilities may still release."""

    name: str
    skipped: int = 0
    failed: int = 0

    def __post_init__(self) -> None:
        if type(self.name) is not str or not _NAME_RE.fullmatch(self.name):
            raise GenerationError(
                "invalid capability name", code="invalid_capability"
            )
        _check_count(self.skipped, "capability skipped")
        _check_count(self.failed, "capability failed")

    @property
    def releasable(self) -> bool:
        return self.skipped == 0 and self.failed == 0

    @property
    def status(self) -> str:
        return "released" if self.releasable else "not_released"


@dataclass(frozen=True, slots=True)
class RequiredMetric:
    """A performance metric the release must have measured, with the
    unit the measurement must be reported in."""

    name: str
    unit: str

    def __post_init__(self) -> None:
        if type(self.name) is not str or not _NAME_RE.fullmatch(self.name):
            raise GenerationError("invalid metric name", code="invalid_metric")
        if type(self.unit) is not str or not _UNIT_RE.fullmatch(self.unit):
            raise GenerationError("invalid metric unit", code="invalid_metric")


# Design 4.5 initial capacity targets. These are goals to measure
# against, not measurements; a report without values is unmeasured.
DEFAULT_REQUIRED_METRICS = (
    RequiredMetric("publisher_p95_increment", "ms"),
    RequiredMetric("job_cold_start_p95", "s"),
    RequiredMetric("termination_time", "s"),
    RequiredMetric("event_throughput", "events/s"),
)


@dataclass(frozen=True, slots=True)
class MetricResult:
    """One measured (or explicitly unmeasured) performance metric.

    ``value=None`` means unmeasured and never counts as meeting the
    target. ``direction`` is ``at_most`` (latency-style, value must
    be <= target) or ``at_least`` (throughput-style, value >=
    target); exactly meeting the target passes.
    """

    name: str
    value: float | None
    unit: str
    target: float
    direction: str = "at_most"

    def __post_init__(self) -> None:
        RequiredMetric(self.name, self.unit)  # shared name/unit shape
        if self.direction not in ("at_most", "at_least"):
            raise GenerationError(
                "direction must be at_most or at_least",
                code="invalid_metric",
            )
        for what, number in (("value", self.value), ("target", self.target)):
            if number is None and what == "value":
                continue
            if type(number) not in (int, float) or isinstance(number, bool) \
                    or not math.isfinite(number):
                raise GenerationError(
                    f"metric {what} must be a finite number",
                    code="invalid_metric",
                )
        object.__setattr__(
            self, "value", None if self.value is None else float(self.value)
        )
        object.__setattr__(self, "target", float(self.target))

    @property
    def status(self) -> str:
        if self.value is None:
            return "unmeasured"
        if self.direction == "at_most":
            return "passed" if self.value <= self.target else "failed"
        return "passed" if self.value >= self.target else "failed"


@dataclass(frozen=True, slots=True)
class ReleaseReport:
    """Frozen release evidence for one candidate generation.

    Digests may be ``None`` to represent missing evidence; the gate
    refuses such a report rather than the constructor hiding the gap.
    ``generation_digest`` is the intended generation and
    ``observed_generation_digests`` every generation digest observed
    active during verification: more than one distinct value is a
    mixed generation, and none is missing evidence. Both are host
    assertions; this layer cannot observe a live system.
    """

    artifact_digest: str | None
    policy_digest: str | None
    suite_digest: str | None
    tests: TestCounts
    metrics: tuple = ()
    required_metrics: tuple = DEFAULT_REQUIRED_METRICS
    capabilities: tuple = ()
    generation_digest: str | None = None
    observed_generation_digests: tuple = ()

    def __post_init__(self) -> None:
        for name in ("artifact_digest", "policy_digest", "suite_digest",
                     "generation_digest"):
            value = getattr(self, name)
            if value is not None and type(value) is not str:
                raise GenerationError(
                    f"{name} must be a digest string or None",
                    code="invalid_report",
                )
        if type(self.tests) is not TestCounts:
            raise GenerationError(
                "tests must be TestCounts", code="invalid_report"
            )
        for name, kind in (
            ("metrics", MetricResult),
            ("required_metrics", RequiredMetric),
            ("capabilities", CapabilityResult),
        ):
            value = getattr(self, name)
            if isinstance(value, (str, bytes)) or value is None:
                raise GenerationError(
                    f"{name} must be a collection", code="invalid_report"
                )
            try:
                items = tuple(value)
            except TypeError:
                raise GenerationError(
                    f"{name} must be a collection", code="invalid_report"
                ) from None
            if any(type(item) is not kind for item in items):
                raise GenerationError(
                    f"{name} entries have the wrong type",
                    code="invalid_report",
                )
            object.__setattr__(self, name, items)
        observed = self.observed_generation_digests
        if isinstance(observed, (str, bytes)) or observed is None:
            raise GenerationError(
                "observed_generation_digests must be a collection",
                code="invalid_report",
            )
        try:
            observed_tuple = tuple(observed)
        except TypeError:
            raise GenerationError(
                "observed_generation_digests must be a collection",
                code="invalid_report",
            ) from None
        if any(type(item) is not str for item in observed_tuple):
            raise GenerationError(
                "observed generation digests must be strings",
                code="invalid_report",
            )
        object.__setattr__(
            self, "observed_generation_digests", observed_tuple
        )


@dataclass(frozen=True, slots=True)
class ReleaseGateDecision:
    """Gate outcome: allowed only with zero refusal reasons.

    ``reasons`` are fixed codes in a deterministic check order;
    metric reasons carry the metric name (``metric_unmeasured:<name>``).
    ``not_released_capabilities`` lists capabilities excluded by
    skipped/failed tests even when the rest may release.
    """

    allowed: bool
    reasons: tuple = ()
    not_released_capabilities: tuple = ()


def _digest_reason(value: str | None, label: str) -> str | None:
    if value is None or value == "":
        return f"missing_{label}_digest"
    if not _DIGEST_RE.fullmatch(value):
        return f"invalid_{label}_digest"
    return None


def evaluate_release_gate(report: ReleaseReport) -> ReleaseGateDecision:
    """Fail-closed release gate over a :class:`ReleaseReport`.

    Refuses (collecting every applicable reason, in fixed order)
    when: any artifact/policy/suite digest is missing or malformed;
    the generation evidence is missing, malformed, mixed (more than
    one distinct observed generation), or does not match the
    intended generation; there is no test evidence or any test
    failed; skipped tests are not fully attributed to capabilities
    (attributed skipped capabilities are excluded, not released,
    without blocking the rest); capability counts contradict the
    totals; a required metric is absent/unmeasured, reported in the
    wrong unit, duplicated, or misses its target. Passing this gate
    proves only that the supplied evidence is complete and
    consistent, not that the evidence is true.
    """
    if type(report) is not ReleaseReport:
        raise GenerationError(
            "gate needs a ReleaseReport", code="invalid_report"
        )
    reasons: list = []
    for label, value in (
        ("artifact", report.artifact_digest),
        ("policy", report.policy_digest),
        ("suite", report.suite_digest),
    ):
        reason = _digest_reason(value, label)
        if reason:
            reasons.append(reason)
    generation_reason = _digest_reason(report.generation_digest, "generation")
    if generation_reason:
        reasons.append(generation_reason)
    observed = report.observed_generation_digests
    if not observed:
        reasons.append("missing_generation_evidence")
    elif any(not _DIGEST_RE.fullmatch(item) for item in observed):
        reasons.append("invalid_observed_generation_digest")
    elif len(set(observed)) > 1:
        reasons.append("mixed_generation")
    elif generation_reason is None and observed[0] != report.generation_digest:
        reasons.append("generation_mismatch")

    tests = report.tests
    if tests.total == 0:
        reasons.append("no_test_evidence")
    if tests.failed > 0:
        reasons.append("failed_tests")

    capability_names = [item.name for item in report.capabilities]
    if len(set(capability_names)) != len(capability_names):
        reasons.append("duplicate_capability")
    attributed_skipped = sum(item.skipped for item in report.capabilities)
    attributed_failed = sum(item.failed for item in report.capabilities)
    if attributed_skipped > tests.skipped or attributed_failed > tests.failed:
        reasons.append("invalid_capability_counts")
    elif attributed_skipped < tests.skipped:
        # Skips exist that no capability owns: cannot tell what must
        # not be released, so refuse rather than guess.
        reasons.append("unattributed_skipped_tests")
    not_released = tuple(
        sorted(
            item.name for item in report.capabilities if not item.releasable
        )
    )

    metric_names = [item.name for item in report.metrics]
    if len(set(metric_names)) != len(metric_names):
        reasons.append("duplicate_metric")
    by_name = {}
    for item in report.metrics:
        by_name.setdefault(item.name, item)
    if not report.required_metrics:
        # Declaring no required metrics would silently waive the
        # capacity baseline; that is missing evidence, not a pass.
        reasons.append("no_required_metrics")
    required_names = [item.name for item in report.required_metrics]
    if len(set(required_names)) != len(required_names):
        reasons.append("duplicate_required_metric")
    for required in report.required_metrics:
        metric = by_name.get(required.name)
        if metric is None or metric.value is None:
            reasons.append(f"metric_unmeasured:{required.name}")
        elif metric.unit != required.unit:
            reasons.append(f"metric_unit_mismatch:{required.name}")
        elif metric.status != "passed":
            reasons.append(f"metric_target_missed:{required.name}")

    return ReleaseGateDecision(
        allowed=not reasons,
        reasons=tuple(reasons),
        not_released_capabilities=not_released,
    )
