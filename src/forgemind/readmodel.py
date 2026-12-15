"""Immutable, operator-visible snapshots from a host-supplied repository.

Only the explicitly projected fields are public. Names and IDs are operator
data and must be rendered as text. Timers are Unix seconds or None.
"""

import base64
import binascii
from collections.abc import Callable
from dataclasses import dataclass
from typing import TypeVar

from .core.models import Task
from .storage.sqlite import MAX_EVENT_PAGE_SIZE, GraphLimits, GraphTooLarge, SqliteTaskRepository

DEFAULT_EVENT_PAGE_SIZE = 50
# Bound the opaque continuation before decoding. The HTTP wrapper adds a tag.
MAX_CURSOR_BYTES = 4096


@dataclass(frozen=True, slots=True)
class TaskSnapshot:
    id: str
    status: str
    version: int
    expert_id: str | None
    attempts: int
    revisions: int
    input_tokens: int
    output_tokens: int
    deadline_at: float | None
    retry_at: float | None


@dataclass(frozen=True, slots=True)
class EventSnapshot:
    id: str
    type: str
    created_at: float
    reason_code: str | None


@dataclass(frozen=True, slots=True)
class EventPage:
    """One snapshot of a live journal. A later page may observe a newer version."""

    task_version: int
    events: tuple[EventSnapshot, ...]
    next_cursor: str | None


@dataclass(frozen=True, slots=True)
class GraphNode:
    name: str
    parents: tuple[str, ...]
    task: TaskSnapshot


@dataclass(frozen=True, slots=True)
class GraphSnapshot:
    graph_id: str
    nodes: tuple[GraphNode, ...]


class InvalidCursor(ValueError):
    """Malformed token or a missing anchor in the requested task's history."""

    def __init__(self) -> None:
        super().__init__("invalid_cursor")


class ReadError(RuntimeError):
    """A repository read failed. Never expose storage or decoder diagnostics."""

    def __init__(self) -> None:
        super().__init__("read_failed")


_T = TypeVar("_T")


def _read(query: Callable[[], _T]) -> _T:
    """Keep exceptions from the host repository out of the public contract."""
    try:
        return query()
    except KeyError:
        error: Exception = KeyError("not_found")
    except GraphTooLarge:
        error = GraphTooLarge("graph_too_large")
    except Exception:
        error = ReadError()
    # Raise outside the handler so even __context__ omits the original error.
    raise error


def _task(task: Task) -> TaskSnapshot:
    return TaskSnapshot(
        id=task.id,
        status=task.status.value,
        version=task.version,
        expert_id=task.expert_id,
        attempts=task.attempts,
        revisions=task.revisions,
        input_tokens=task.usage.input_tokens,
        output_tokens=task.usage.output_tokens,
        deadline_at=task.deadline_at,
        retry_at=task.retry_at,
    )


def _encode_cursor(event_id: str) -> str:
    if len(event_id) > MAX_CURSOR_BYTES:
        raise ReadError()
    token = base64.urlsafe_b64encode(event_id.encode("utf-8")).rstrip(b"=")
    if len(token) + 3 > MAX_CURSOR_BYTES:
        raise ReadError()
    return "v1." + token.decode("ascii")


def _decode_cursor(cursor: str) -> str:
    if (type(cursor) is not str or len(cursor) > MAX_CURSOR_BYTES
            or not cursor.startswith("v1.") or not cursor.isascii()):
        raise InvalidCursor()
    token = cursor[3:]
    try:
        padded = token + "=" * (-len(token) % 4)
        event_id = base64.b64decode(padded, altchars=b"-_", validate=True).decode("utf-8")
    except (binascii.Error, ValueError):
        event_id = ""
    # Require one spelling, including the URL-safe alphabet and zero pad bits.
    if not event_id or _encode_cursor(event_id) != cursor:
        raise InvalidCursor()
    return event_id


class ReadService:
    """Query existing tasks without executing work or opening a database."""

    def __init__(self, repository: SqliteTaskRepository) -> None:
        self._repo = repository

    def get_task(self, task_id: str) -> TaskSnapshot:
        """Return only the public fields of the last committed task."""
        return _read(lambda: _task(self._repo.get(task_id, redacted=True)))

    def get_events(
        self,
        task_id: str,
        *,
        cursor: str | None = None,
        limit: int = DEFAULT_EVENT_PAGE_SIZE,
    ) -> EventPage:
        """Read one insertion-ordered page and the task version at that read."""
        if type(limit) is not int or not 1 <= limit <= MAX_EVENT_PAGE_SIZE:
            raise ValueError("invalid_limit")
        after_id = None if cursor is None else _decode_cursor(cursor)
        window = _read(lambda: self._repo.event_window(task_id, after_id, limit))
        if window is None:
            raise InvalidCursor()

        def project() -> EventPage:
            version, rows, more = window
            events = tuple(EventSnapshot(*row) for row in rows)
            return EventPage(version, events, _encode_cursor(events[-1].id) if more else None)

        return _read(project)

    def get_graph(self, graph_id: str, *, limits: GraphLimits | None = None) -> GraphSnapshot:
        """Project the tasks and edges from a single graph snapshot."""
        def project() -> GraphSnapshot:
            tasks, parents = self._repo.load_graph(graph_id, redacted=True, limits=limits)
            return GraphSnapshot(
                graph_id,
                tuple(
                    GraphNode(name, tuple(parents[name]), _task(task))
                    for name, task in tasks.items()
                ),
            )

        return _read(project)
