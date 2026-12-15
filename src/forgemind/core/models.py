from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from enum import Enum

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
