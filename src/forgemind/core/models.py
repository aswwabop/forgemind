from __future__ import annotations

import time
import uuid
import hashlib
import json
import math
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from enum import Enum
from types import MappingProxyType

from .errors import GatewayError

MAX_TEXT_BYTES = 256 * 1024


def exceeds_text_limit(text: str) -> bool:
    """Check the UTF-8 byte limit without allocating a copy of ASCII text."""
    return len(text) > MAX_TEXT_BYTES or (
        not text.isascii() and len(text.encode()) > MAX_TEXT_BYTES
    )


def _valid_count(count: object) -> bool:
    return type(count) is int and 0 <= count <= 2**31 - 1


class TaskStatus(str, Enum):
    CREATED = "created"
    ASSIGNED = "assigned"
    RUNNING = "running"
    SUBMITTED = "submitted"
    REVIEWING = "reviewing"
    SUMMARIZING = "summarizing"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"

    @property
    def terminal(self) -> bool:
        return self in {self.COMPLETED, self.FAILED, self.CANCELLED}


class Verdict(str, Enum):
    APPROVED = "approved"
    REVISION = "revision"
    REJECTED = "rejected"


def _id() -> str:
    return uuid.uuid4().hex


def _now() -> float:
    return time.time()


@dataclass
class Usage:
    """Input and output counts for one response or a cumulative task total."""

    input_tokens: int = 0
    output_tokens: int = 0

    @property
    def total(self) -> int:
        return self.input_tokens + self.output_tokens

    def __add__(self, other: Usage) -> Usage:
        return Usage(
            self.input_tokens + other.input_tokens,
            self.output_tokens + other.output_tokens,
        )


@dataclass
class ExpertSpec:
    id: str
    role: str
    capabilities: list[str] = field(default_factory=list)
    system_prompt: str = ""
    model: str = "mock"


def canonical_json(value: object) -> str:
    """The UTF-8, sorted-key representation used by managed metadata."""
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":"), allow_nan=False)
    encoded.encode("utf-8")
    return encoded


def json_digest(encoded: str) -> str:
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _managed_int(value: object, name: str, minimum: int = 0) -> None:
    if type(value) is not int or not minimum <= value <= 2**63 - 1:
        raise ValueError(f"{name} must be an integer in {minimum}..2**63-1")


def _managed_text(value: object, name: str, *, blank: bool = False) -> None:
    if type(value) is not str or "\x00" in value or (not blank and not value.strip()):
        raise ValueError(f"invalid {name}")
    try:
        value.encode("utf-8")
    except UnicodeError:
        raise ValueError(f"invalid {name}") from None


def _managed_time(value: object, name: str, *, positive: bool = False) -> None:
    if type(value) not in (int, float):
        raise ValueError(f"invalid {name}")
    try:
        valid = math.isfinite(value) and (value > 0 if positive else value >= 0)
    except OverflowError:
        valid = False
    if not valid:
        raise ValueError(f"invalid {name}")


@dataclass(frozen=True)
class ManagedGraphLimits:
    nodes: int = 10000
    edges: int = 50000
    private_bytes: int = 64 * 1024 * 1024
    dependency_bytes: int = 8 * 1024 * 1024
    name_bytes: int = 128
    context_parents: int = 16

    def __post_init__(self) -> None:
        for name, value in vars(self).items():
            # Zero explicitly disables parent bindings. All other quotas are positive.
            _managed_int(value, name, 0 if name == "context_parents" else 1)


@dataclass(frozen=True)
class ExecutionPolicy:
    mode: str = "fifo_v1"
    strict_shared: bool = False
    budget_scope: str | None = None
    resource_policy_id: str | None = None
    context_policy_id: str | None = None
    lease_ttl: float = 30.0
    limits: ManagedGraphLimits = field(default_factory=ManagedGraphLimits)

    def __post_init__(self) -> None:
        if type(self.mode) is not str or self.mode != "fifo_v1":
            raise ValueError("only fifo_v1 is supported")
        if type(self.strict_shared) is not bool:
            raise ValueError("strict_shared must be a bool")
        if self.strict_shared:
            raise ValueError("strict_shared execution is not implemented")
        for name in ("budget_scope", "resource_policy_id", "context_policy_id"):
            if getattr(self, name) is not None:
                _managed_text(getattr(self, name), name)
        _managed_time(self.lease_ttl, "lease_ttl", positive=True)
        if type(self.limits) is not ManagedGraphLimits:
            raise ValueError("limits must be ManagedGraphLimits")
        object.__setattr__(self, "lease_ttl", float(self.lease_ttl))

    def canonical_json(self) -> str:
        return canonical_json(asdict(self))

    @property
    def policy_digest(self) -> str:
        return json_digest(self.canonical_json())

    @classmethod
    def from_json(cls, encoded: str) -> ExecutionPolicy:
        try:
            values = json.loads(encoded)
            limits = ManagedGraphLimits(**values.pop("limits"))
            policy = cls(**values, limits=limits)
            if policy.canonical_json() != encoded:
                raise ValueError("noncanonical policy")
            return policy
        except (TypeError, KeyError, AttributeError) as error:
            raise ValueError("invalid execution policy") from error


@dataclass(frozen=True)
class FrozenExpert:
    id: str
    role: str
    capabilities: tuple[str, ...]
    system_prompt: str
    model: str
    gateway_pool: str = "default"
    profile_digest: str = ""

    def __post_init__(self) -> None:
        for name in ("id", "role", "model", "gateway_pool", "system_prompt"):
            _managed_text(getattr(self, name), name, blank=name == "system_prompt")
        if type(self.capabilities) not in (list, tuple):
            raise ValueError("capabilities must be a list or tuple of strings")
        capabilities = tuple(self.capabilities)
        for capability in capabilities:
            _managed_text(capability, "capability")
        object.__setattr__(self, "capabilities", capabilities)
        digest = json_digest(self.canonical_json())
        if self.profile_digest != "" and self.profile_digest != digest:
            raise ValueError("profile_digest mismatch")
        object.__setattr__(self, "profile_digest", digest)

    def canonical_json(self) -> str:
        return canonical_json({name: value for name, value in vars(self).items()
                               if name != "profile_digest"})

    @classmethod
    def from_spec(cls, expert: ExpertSpec, *, gateway_pool: str = "default") -> FrozenExpert:
        return cls(expert.id, expert.role, expert.capabilities, expert.system_prompt,
                   expert.model, gateway_pool)

    def to_spec(self) -> ExpertSpec:
        return ExpertSpec(self.id, self.role, list(self.capabilities),
                          self.system_prompt, self.model)


@dataclass(frozen=True)
class NodeSchedule:
    graph_id: str
    name: str
    planned_expert_id: str
    ready_seq: int | None
    generation: int = 0
    wait_reason: str | None = None
    next_call_seq: int = 0
    bound_context_id: str | None = None

    def __post_init__(self) -> None:
        for name in ("graph_id", "name", "planned_expert_id"):
            _managed_text(getattr(self, name), name)
        for name in ("generation", "next_call_seq"):
            _managed_int(getattr(self, name), name)
        if self.ready_seq is not None:
            _managed_int(self.ready_seq, "ready_seq")
        if self.wait_reason is not None:
            _managed_text(self.wait_reason, "wait_reason")
        if self.bound_context_id is not None:
            _managed_text(self.bound_context_id, "bound_context_id")


def _blocked_reasons(value: object) -> Mapping[str, str]:
    if type(value) is not MappingProxyType:
        raise ValueError("blocked must be an immutable mapping")
    for name, reason in value.items():
        _managed_text(name, "blocked node")
        _managed_text(reason, "blocked reason")
    # A mappingproxy can still wrap a caller-owned dict; detach that backing store.
    return MappingProxyType(dict(value))


@dataclass(frozen=True)
class RunReport:
    """Frozen mappings of task snapshots and blockers; Task fields stay mutable."""

    tasks: Mapping[str, Task] = field(default_factory=lambda: MappingProxyType({}))
    blocked: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))
    next_wake_at: float | None = None

    def __post_init__(self) -> None:
        if type(self.tasks) is not MappingProxyType:
            raise ValueError("tasks must be an immutable mapping")
        for name, task in self.tasks.items():
            _managed_text(name, "task node")
            if not isinstance(task, Task):
                raise ValueError("tasks values must be Task snapshots")
        object.__setattr__(self, "tasks", MappingProxyType(dict(self.tasks)))
        object.__setattr__(self, "blocked", _blocked_reasons(self.blocked))
        if self.next_wake_at is not None:
            _managed_time(self.next_wake_at, "next_wake_at")


@dataclass(frozen=True)
class SchedulingSnapshot:
    graph_id: str
    mode: str
    node_count: int
    ready_count: int
    waiting_count: int
    next_ready_seq: int
    blocked: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))
    next_wake_at: float | None = None

    def __post_init__(self) -> None:
        _managed_text(self.graph_id, "graph_id")
        if type(self.mode) is not str or self.mode != "fifo_v1":
            raise ValueError("only fifo_v1 is supported")
        for name in ("node_count", "ready_count", "waiting_count", "next_ready_seq"):
            _managed_int(getattr(self, name), name)
        if self.ready_count + self.waiting_count > self.node_count:
            raise ValueError("invalid scheduling counts")
        object.__setattr__(self, "blocked", _blocked_reasons(self.blocked))
        if self.next_wake_at is not None:
            _managed_time(self.next_wake_at, "next_wake_at")


@dataclass
class Task:
    """Mutable snapshot of one task at a particular version."""

    prompt: str
    id: str = field(default_factory=_id)
    status: TaskStatus = TaskStatus.CREATED
    expert_id: str | None = None
    attempts: int = 0
    revisions: int = 0
    version: int = 0
    result: str | None = None
    summary: str | None = None
    feedback: str | None = None
    usage: Usage = field(default_factory=Usage)
    created_at: float = field(default_factory=_now)
    updated_at: float = field(default_factory=_now)
    graph_id: str | None = None
    deadline_at: float | None = None
    retry_at: float | None = None


@dataclass
class TaskEvent:
    task_id: str
    type: str
    actor: str = "system"
    payload: dict[str, object] = field(default_factory=dict)
    id: str = field(default_factory=_id)
    created_at: float = field(default_factory=_now)


@dataclass
class AgentResult:
    task_id: str
    expert_id: str
    output: str
    usage: Usage = field(default_factory=Usage)
    id: str = field(default_factory=_id)
    created_at: float = field(default_factory=_now)


@dataclass
class ReviewDecision:
    task_id: str
    reviewer_id: str
    verdict: Verdict
    feedback: str = ""
    rationale: str = ""
    usage: Usage = field(default_factory=Usage)
    id: str = field(default_factory=_id)
    created_at: float = field(default_factory=_now)


@dataclass
class ModelRequest:
    model: str
    system: str
    prompt: str
    max_output_tokens: int = 1000


@dataclass
class ModelResponse:
    """One validated model reply with per-call token counts."""

    text: str
    usage: Usage = field(default_factory=Usage)
    model: str = "mock"

    def __post_init__(self) -> None:
        validate_reply(self.text, self.usage)


def validate_reply(text: str, usage: Usage) -> None:
    """Check mutable replies both at construction and at adapter boundaries."""
    if not isinstance(text, str) or not text or text.isspace():
        raise GatewayError("model returned no usable text")
    try:
        if exceeds_text_limit(text):
            raise GatewayError("model text too large")
    except UnicodeError:
        raise GatewayError("invalid model text") from None
    if not (
        isinstance(usage, Usage)
        and _valid_count(usage.input_tokens)
        and _valid_count(usage.output_tokens)
    ):
        raise GatewayError("invalid model usage")
