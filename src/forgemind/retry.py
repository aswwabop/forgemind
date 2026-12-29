"""Failure classification, bounded retry backoff and operator-facing reasons.

Milestone 2: only transient failures retry automatically. Permanent failures
(bad parameters, configuration, permissions, dependency problems, user
cancellation, non-idempotent side effects) fail immediately with a reason the
console can display. Reason text is sanitized: it never echoes credentials,
tokens or raw exception payloads.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass

# Error categories that are worth retrying: the same request may succeed later
# without any operator or code change.
RETRYABLE_CATEGORIES = frozenset({
    "timeout",
    "connection",
    "rate_limited",
    "upstream_unavailable",
    "resource_exhausted",
    "lock_conflict",
})

# Categories that must never auto-retry: retrying cannot fix them, or a repeat
# could duplicate a side effect.
PERMANENT_CATEGORIES = frozenset({
    "invalid_argument",
    "configuration",
    "permission",
    "dependency_failed",
    "cycle",
    "cancelled",
    "non_idempotent",
    "unknown",
})

_SUGGESTIONS = {
    "timeout": "Upstream timed out; automatic retry with backoff.",
    "connection": "Connection dropped; automatic retry with backoff.",
    "rate_limited": "Rate limited upstream; wait for the retry window.",
    "upstream_unavailable": "Upstream unavailable (5xx); automatic retry.",
    "resource_exhausted": "Temporary resource shortage; automatic retry.",
    "lock_conflict": "Lock conflict; automatic retry after backoff.",
    "invalid_argument": "Fix the task input, then resubmit.",
    "configuration": "Fix the configuration, then resubmit.",
    "permission": "Grant the missing permission, then resubmit.",
    "dependency_failed": "Fix the failed prerequisite first.",
    "cycle": "Break the dependency cycle, then resubmit.",
    "cancelled": "Cancelled by the operator; resubmit to run again.",
    "non_idempotent": "Side effect may have happened; verify before rerun.",
    "unknown": "Inspect the task events before deciding to rerun.",
}

_HTTP_RETRYABLE = frozenset({408, 425, 429, 500, 502, 503, 504})
_SECRET_RE = re.compile(
    r"(?i)(bearer\s+\S+|api[_-]?key\s*[:=]\s*\S+|token\s*[:=]\s*\S+|"
    r"password\s*[:=]\s*\S+|sk-[A-Za-z0-9_-]{8,})"
)
_MAX_REASON_CHARS = 240


def classify_http_status(status: int) -> str:
    """Map an HTTP status to a failure category."""
    if status in _HTTP_RETRYABLE:
        return "rate_limited" if status == 429 else "upstream_unavailable"
    if status in (401, 403):
        return "permission"
    if status in (400, 404, 409, 422):
        return "invalid_argument"
    return "unknown"


def sanitize_reason(message: object) -> str:
    """Return a short, secret-free reason summary for display."""
    text = " ".join(str(message or "").split())
    text = _SECRET_RE.sub("[redacted]", text)
    if len(text) > _MAX_REASON_CHARS:
        text = text[: _MAX_REASON_CHARS - 1].rstrip() + "…"
    return text or "No reason recorded."


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    """Bounded exponential backoff. Defaults: 3 retries, 1s→2s→4s, cap 30s."""

    max_retries: int = 3
    base_delay: float = 1.0
    max_delay: float = 30.0
    jitter_ratio: float = 0.2

    def __post_init__(self) -> None:
        if type(self.max_retries) is not int or not 0 <= self.max_retries <= 10:
            raise ValueError("max_retries must be an int in [0, 10]")
        for name in ("base_delay", "max_delay"):
            value = getattr(self, name)
            if not math.isfinite(value) or value < 0:
                raise ValueError(f"{name} must be finite and nonnegative")
        if self.max_delay < self.base_delay:
            raise ValueError("max_delay must be >= base_delay")
        if not 0.0 <= self.jitter_ratio <= 1.0:
            raise ValueError("jitter_ratio must be in [0, 1]")

    def is_retryable(self, category: str) -> bool:
        return category in RETRYABLE_CATEGORIES

    def should_retry(self, category: str, attempt: int) -> bool:
        """attempt is the 1-based count of the execution that just failed."""
        return self.is_retryable(category) and 1 <= attempt <= self.max_retries

    def delay_for(self, attempt: int, *, retry_after: float | None = None,
                  jitter: float = 0.0) -> float:
        """Seconds to wait before retry number `attempt` (1-based).

        Honors an upstream Retry-After when present; jitter is a caller
        supplied fraction in [-1, 1] scaled by jitter_ratio, so tests stay
        deterministic and production callers pass random.uniform(-1, 1).
        """
        if attempt < 1:
            raise ValueError("attempt must be >= 1")
        if retry_after is not None:
            if not math.isfinite(retry_after) or retry_after < 0:
                raise ValueError("retry_after must be finite and nonnegative")
            return min(retry_after, self.max_delay)
        delay = min(self.base_delay * (2 ** (attempt - 1)), self.max_delay)
        if not -1.0 <= jitter <= 1.0:
            raise ValueError("jitter must be in [-1, 1]")
        return max(0.0, delay * (1.0 + self.jitter_ratio * jitter))


@dataclass(frozen=True, slots=True)
class FailureReason:
    """Operator-facing failure summary, safe to render as text."""

    error_type: str
    error_message: str
    attempt: int
    max_attempts: int
    retryable: bool
    next_retry_at: float | None = None
    failed_at: float | None = None
    blocked_by: str | None = None
    suggestion: str = ""

    def as_dict(self) -> dict[str, object]:
        return {
            "error_type": self.error_type,
            "error_message": self.error_message,
            "attempt": self.attempt,
            "max_attempts": self.max_attempts,
            "retryable": self.retryable,
            "next_retry_at": self.next_retry_at,
            "failed_at": self.failed_at,
            "blocked_by": self.blocked_by,
            "suggestion": self.suggestion,
        }


def failure_reason(category: str, message: object, *, attempt: int,
                   policy: RetryPolicy = RetryPolicy(),
                   failed_at: float | None = None,
                   blocked_by: str | None = None) -> FailureReason:
    """Build the display reason for one failed execution."""
    if category not in RETRYABLE_CATEGORIES | PERMANENT_CATEGORIES:
        category = "unknown"
    retryable = policy.should_retry(category, attempt)
    next_retry_at = None
    if retryable and failed_at is not None:
        next_retry_at = failed_at + policy.delay_for(attempt)
    return FailureReason(
        error_type=category,
        error_message=sanitize_reason(message),
        attempt=attempt,
        max_attempts=policy.max_retries + 1,
        retryable=retryable,
        next_retry_at=next_retry_at,
        failed_at=failed_at,
        blocked_by=blocked_by,
        suggestion=_SUGGESTIONS[category],
    )
