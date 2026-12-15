"""Host-configured tool authorization, accounting and sandbox dispatch."""

import json
import math
import re
import time
from collections import deque
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from threading import Lock
from typing import Protocol
from uuid import uuid4


def _valid_id(value: object) -> bool:
    return type(value) is str and bool(
        re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}", value)
    )


def _snapshot(value: object) -> object:
    """Copy plain JSON data without implicit key or tuple conversions."""
    if type(value) is dict:
        result = {}
        for key, item in value.items():
            if type(key) is not str:
                raise ValueError("expected a string key")
            result[key] = _snapshot(item)
        return result
    if type(value) is list:
        return [_snapshot(item) for item in value]
    if value is None or type(value) in (bool, int, float, str):
        return value
    raise ValueError("expected plain JSON data")


def _positive(value: int) -> None:
    if type(value) is not int or value <= 0:
        raise ValueError("expected a positive integer")


@dataclass(frozen=True, slots=True)
class ToolSpec:
    name: str
    max_calls: int = 10
    window_seconds: int = 60
    budget: int = 100
    cost: int = 1
    requires_approval: bool = True

    def __post_init__(self) -> None:
        if not _valid_id(self.name) or type(self.requires_approval) is not bool:
            raise ValueError("invalid tool name or approval flag")
        for value in (self.max_calls, self.window_seconds, self.cost):
            _positive(value)
        if type(self.budget) is not int or self.budget < 0:
            raise ValueError("expected a nonnegative integer budget")


class ToolRegistry:
    """Build once during host configuration. Registration cannot replace a tool."""

    def __init__(self, tools: Iterable[ToolSpec] = ()) -> None:
        self._tools: dict[str, ToolSpec] = {}
        for tool in tools:
            self.register(tool)

    def register(self, tool: ToolSpec) -> None:
        if type(tool) is not ToolSpec or tool.name in self._tools:
            raise ValueError("expected a unique ToolSpec")
        self._tools[tool.name] = tool

    def get(self, name: str) -> ToolSpec:
        return self._tools[name]

    def all(self) -> tuple[ToolSpec, ...]:
        return tuple(self._tools.values())


def _rules(mapping: Mapping[str, Iterable[str]] | None) -> frozenset[tuple[str, str]]:
    pairs = set()
    if mapping is not None:
        for agent, names in mapping.items():
            if not _valid_id(agent) or isinstance(names, str):
                raise ValueError("expected agent ID and collection of tool names")
            for name in names:
                if not _valid_id(name):
                    raise ValueError("invalid tool name")
                pairs.add((agent, name))
    return frozenset(pairs)


class ToolPolicy:
    def __init__(
        self,
        *,
        allow: Mapping[str, Iterable[str]] | None = None,
        deny: Mapping[str, Iterable[str]] | None = None,
    ) -> None:
        self._allow = _rules(allow)
        self._deny = _rules(deny)

    def allows(self, agent_id: str, tool: str) -> bool:
        pair = (agent_id, tool)
        return pair in self._allow and pair not in self._deny


@dataclass(frozen=True, slots=True)
class ToolCall:
    call_id: str
    agent_id: str
    tool: ToolSpec
    arguments_json: str = field(repr=False)


class Sandbox(Protocol):
    """Trusted adapter responsible for isolation and tool-specific validation."""

    def execute(self, call: ToolCall) -> str: ...


@dataclass(frozen=True, slots=True)
class AuditEntry:
    timestamp: datetime
    call_id: str
    agent_id: str
    tool: str
    outcome: str
    reason: str
    charged: int = 0


@dataclass(frozen=True, slots=True)
class ToolResult:
    call_id: str
    outcome: str
    reason: str
    output: str | None = field(default=None, repr=False)


@dataclass
class _Usage:
    spent: int = 0
    starts: deque[float] = field(default_factory=deque)


class ToolGateway:
    """One thread-safe accounting scope. Only the host supplies agent identity."""

    def __init__(
        self,
        registry: ToolRegistry,
        policy: ToolPolicy,
        *,
        sandbox: Sandbox | None = None,
        human_approval: Callable[[ToolCall], bool] | None = None,
        clock: Callable[[], float] = time.monotonic,
        audit_capacity: int = 4096,
    ) -> None:
        _positive(audit_capacity)
        self._registry = ToolRegistry(registry.all())
        self._policy = policy
        self._sandbox = sandbox
        self._approve = human_approval
        self._clock = clock
        self._lock = Lock()
        self._audit: deque[AuditEntry] = deque(maxlen=audit_capacity)
        self._usage: dict[str, _Usage] = {}

    def audit_log(self) -> tuple[AuditEntry, ...]:
        with self._lock:
            return tuple(self._audit)

    def _reserve(self, spec: ToolSpec) -> str | None:
        """Called under the audit lock immediately before dispatch."""
        usage = self._usage.setdefault(spec.name, _Usage())
        if usage.spent + spec.cost > spec.budget:
            return "budget_exceeded"
        try:
            now = self._clock()
            if type(now) not in (float, int) or not math.isfinite(now):
                return "invalid_clock"
        except Exception:
            return "invalid_clock"
        if usage.starts and now < usage.starts[-1]:
            return "invalid_clock"
        while usage.starts and now - usage.starts[0] >= spec.window_seconds:
            usage.starts.popleft()
        if len(usage.starts) >= spec.max_calls:
            return "rate_limited"
        usage.starts.append(now)
        usage.spent += spec.cost
        return None

    def invoke(
        self, agent_id: str, tool: str, arguments: dict[str, object]
    ) -> ToolResult:
        call_id = uuid4().hex

        def record(outcome: str, reason: str, charged: int = 0) -> None:
            self._audit.append(
                AuditEntry(
                    datetime.now(timezone.utc),
                    call_id,
                    agent_id if _valid_id(agent_id) else "<invalid>",
                    tool if _valid_id(tool) else "<invalid>",
                    outcome,
                    reason,
                    charged,
                )
            )

        def finish(outcome: str, reason: str, output: str | None = None) -> ToolResult:
            with self._lock:
                record(outcome, reason)
            return ToolResult(call_id, outcome, reason, output)

        if not _valid_id(agent_id) or not _valid_id(tool):
            return finish("denied", "invalid_identity")
        try:
            spec = self._registry.get(tool)
        except KeyError:
            return finish("denied", "unknown_tool")
        if not self._policy.allows(agent_id, tool):
            return finish("denied", "permission_denied")
        if self._sandbox is None:
            return finish("denied", "sandbox_disabled")
        if type(arguments) is not dict:
            return finish("denied", "invalid_arguments")
        try:
            payload = json.dumps(_snapshot(arguments), allow_nan=False, sort_keys=True)
        except (TypeError, ValueError, RuntimeError):
            return finish("denied", "invalid_arguments")
        call = ToolCall(call_id, agent_id, spec, payload)
        if spec.requires_approval:
            if self._approve is None:
                return finish("denied", "approval_required")
            try:
                approved = self._approve(call)
            except Exception:
                return finish("denied", "approval_error")
            if approved is not True:
                return finish("denied", "approval_denied")

        # Never hold the lock during human interaction or sandbox execution.
        with self._lock:
            reason = self._reserve(spec)
            if reason:
                record("denied", reason)
                return ToolResult(call_id, "denied", reason)
            record(
                "allowed",
                "approved" if spec.requires_approval else "permitted",
                spec.cost,
            )
        try:
            output = self._sandbox.execute(call)
        except Exception:
            return finish("failed", "sandbox_error")
        if type(output) is not str:
            return finish("failed", "invalid_output")
        return finish("succeeded", "ok", output)
