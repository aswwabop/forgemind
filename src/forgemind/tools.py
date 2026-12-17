"""Host-configured tool authorization, accounting and sandbox dispatch."""

import hashlib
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

MAX_ARGUMENT_BYTES = 256 * 1024
MAX_ARGUMENT_DEPTH = 64
MAX_OUTPUT_BYTES = 256 * 1024


def _valid_id(value: object) -> bool:
    return type(value) is str and bool(
        re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}", value)
    )


def _snapshot(value: object, depth: int = 0) -> tuple[object, int]:
    """Copy bounded JSON data and return its compact encoded size."""
    if depth > MAX_ARGUMENT_DEPTH:
        raise ValueError("arguments are nested too deeply")
    if type(value) is dict:
        result = {}
        size = 2
        for key, item in value.items():
            if type(key) is not str:
                raise ValueError("expected a string key")
            key_copy, key_size = _snapshot(key, depth + 1)
            item_copy, item_size = _snapshot(item, depth + 1)
            size += (1 if result else 0) + key_size + 1 + item_size
            if size > MAX_ARGUMENT_BYTES:
                raise ValueError("arguments are too large")
            result[key_copy] = item_copy
        return result, size
    if type(value) is list:
        result = []
        size = 2
        for item in value:
            item_copy, item_size = _snapshot(item, depth + 1)
            size += (1 if result else 0) + item_size
            if size > MAX_ARGUMENT_BYTES:
                raise ValueError("arguments are too large")
            result.append(item_copy)
        return result, size
    if type(value) is str:
        if len(value) > MAX_ARGUMENT_BYTES:
            raise ValueError("arguments are too large")
        # Reject lone surrogates and count JSON's ASCII escaping expansion.
        value.encode("utf-8")
        size = len(json.dumps(value, ensure_ascii=True, separators=(",", ":")))
        if size > MAX_ARGUMENT_BYTES:
            raise ValueError("arguments are too large")
        return value, size
    if value is None or type(value) in (bool, int, float):
        encoded = json.dumps(value, allow_nan=False, separators=(",", ":"))
        if len(encoded) > MAX_ARGUMENT_BYTES:
            raise ValueError("arguments are too large")
        return value, len(encoded)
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
        ledger=None,
        outbox=None,
        wall_clock: Callable[[], float] = time.time,
    ) -> None:
        # Opt-in durable accounting (Phase 11.5): when ``ledger`` (a
        # coordination.ToolLedger) is supplied it replaces the
        # in-memory budget/rate scope, so quota holds across
        # processes. ``outbox`` optionally receives one durable
        # tool-outcome event per dispatched call. Duck-typed to keep
        # this module importable without the coordination store.
        _positive(audit_capacity)
        self._registry = ToolRegistry(registry.all())
        self._policy = policy
        self._sandbox = sandbox
        self._approve = human_approval
        self._clock = clock
        self._lock = Lock()
        self._audit: deque[AuditEntry] = deque(maxlen=audit_capacity)
        self._usage: dict[str, _Usage] = {}
        self._ledger = ledger
        self._outbox = outbox
        self._wall_clock = wall_clock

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
        self, agent_id: str, tool: str, arguments: dict[str, object],
        *, idempotency_key: str | None = None,
    ) -> ToolResult:
        call_id = uuid4().hex
        ledger_key = None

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
        if idempotency_key is not None and not _valid_id(idempotency_key):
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
            snapshot, _ = _snapshot(arguments)
            payload = json.dumps(
                snapshot, allow_nan=False, sort_keys=True, separators=(",", ":")
            )
            if len(payload) > MAX_ARGUMENT_BYTES:
                raise ValueError("arguments are too large")
        except (TypeError, ValueError, RuntimeError, UnicodeError):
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
        if self._ledger is not None:
            ledger_key = idempotency_key or call_id
            try:
                reservation = self._ledger.reserve(
                    ledger_key, spec.name, spec.cost, spec.budget,
                    request={"agent": agent_id,
                             "args_digest": hashlib.sha256(
                                 payload.encode()).hexdigest()},
                    window_seconds=spec.window_seconds,
                    max_calls=spec.max_calls,
                    now=self._wall_clock())
            except Exception as exc:
                code = getattr(exc, "code", "ledger_error")
                reason = {"quota_exceeded": "budget_exceeded",
                          "rate_limited": "rate_limited",
                          "idempotency_conflict": "idempotency_conflict",
                          "key_retired": "duplicate_call"}.get(code, "ledger_error")
                return finish("denied", reason)
            if reservation.state != "reserved" or not reservation.fresh:
                # Replay of an already-dispatched (or uncertain) call:
                # never execute twice under one key.
                return finish("denied", "duplicate_call")
            with self._lock:
                record("allowed",
                       "approved" if spec.requires_approval else "permitted",
                       spec.cost)
        else:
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
        def settle_ledger(outcome: str) -> None:
            if ledger_key is None:
                return
            try:
                if outcome == "succeeded":
                    self._ledger.settle(ledger_key)
                else:
                    # The tool may have acted; never silently refund.
                    self._ledger.mark_unknown(ledger_key)
            except Exception:
                pass  # reservation still counts; host reconciles
            if self._outbox is not None:
                try:
                    self._outbox.append(
                        "tool-" + hashlib.sha256(ledger_key.encode()).hexdigest()[:32],
                        "tool.outcome",
                        {"tool": spec.name, "agent": agent_id,
                         "outcome": outcome, "cost": spec.cost})
                except Exception:
                    pass  # audit event is best-effort, quota is not

        try:
            output = self._sandbox.execute(call)
        except Exception:
            settle_ledger("failed")
            return finish("failed", "sandbox_error")
        if type(output) is not str or len(output) > MAX_OUTPUT_BYTES:
            settle_ledger("failed")
            return finish("failed", "invalid_output")
        try:
            if len(output.encode("utf-8")) > MAX_OUTPUT_BYTES:
                settle_ledger("failed")
                return finish("failed", "invalid_output")
        except UnicodeError:
            settle_ledger("failed")
            return finish("failed", "invalid_output")
        settle_ledger("succeeded")
        return finish("succeeded", "ok", output)
