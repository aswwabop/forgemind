import time
from collections import deque
from collections.abc import Callable
from copy import deepcopy
from threading import Lock

from ..events import EventBus
from ..core.errors import ConcurrencyError, InvalidTransition
from ..core.interfaces import Mutation, TaskRecord, TaskRepository
from ..core.interfaces import TaskEngine as EngineProtocol
from ..core.models import Task, TaskEvent, TaskStatus

TRANSITIONS: dict[TaskStatus, set[TaskStatus]] = {
    TaskStatus.CREATED: {TaskStatus.ASSIGNED, TaskStatus.FAILED, TaskStatus.CANCELLED},
    TaskStatus.ASSIGNED: {TaskStatus.RUNNING, TaskStatus.FAILED, TaskStatus.CANCELLED},
    TaskStatus.RUNNING: {
        TaskStatus.SUBMITTED,
        TaskStatus.ASSIGNED,
        TaskStatus.FAILED,
        TaskStatus.CANCELLED,
    },
    TaskStatus.SUBMITTED: {
        TaskStatus.REVIEWING,
        TaskStatus.FAILED,
        TaskStatus.CANCELLED,
    },
    TaskStatus.REVIEWING: {
        TaskStatus.ASSIGNED,
        TaskStatus.SUMMARIZING,
        TaskStatus.FAILED,
        TaskStatus.CANCELLED,
    },
    TaskStatus.SUMMARIZING: {
        TaskStatus.COMPLETED,
        TaskStatus.FAILED,
        TaskStatus.CANCELLED,
    },
    TaskStatus.COMPLETED: set(),
    TaskStatus.FAILED: set(),
    TaskStatus.CANCELLED: set(),
}


class TaskEngine:
    """Only component allowed to change task state."""

    def __init__(
        self, repository: TaskRepository, event_bus: EventBus | None = None
    ) -> None:
        self.repo = repository
        self.event_bus = event_bus
        self._commit_lock = Lock()
        self._pending: dict[str, deque[Callable[[], None]]] = {}

    def transition(
        self,
        task_id: str,
        to_status: TaskStatus,
        actor: str = "system",
        payload: dict[str, object] | None = None,
        mutate: Mutation | None = None,
        *,
        expected_version: int | None = None,
        record: TaskRecord | None = None,
    ) -> Task:
        """Check the caller's version before invoking the mutation on a fresh snapshot."""
        task = self.repo.get(task_id)
        if expected_version is not None and (
            type(expected_version) is not int or task.version != expected_version
        ):
            raise ConcurrencyError(
                f"Task {task_id} expected version {expected_version}, found {task.version}"
            )
        return self._transition(
            task, task_id, to_status, actor, payload, mutate, record
        )

    def _transition(
        self,
        task: Task,
        task_id: str,
        to_status: TaskStatus,
        actor: str,
        payload: dict[str, object] | None,
        mutate: Mutation | None,
        record: TaskRecord | None,
    ) -> Task:
        if not isinstance(to_status, TaskStatus):
            raise InvalidTransition(
                f"Task {task_id} requires a TaskStatus destination, got {to_status!r}"
            )
        if to_status not in TRANSITIONS[task.status]:
            raise InvalidTransition(
                f"Task {task_id} cannot move from {task.status.value} to {to_status.value}"
            )
        payload = deepcopy(payload) if payload else {}
        expected = task.version
        graph_id = task.graph_id
        original_status, created_at = task.status, task.created_at
        if mutate is not None:
            mutate(task)
        if task.status is not original_status or task.created_at != created_at:
            raise ValueError("mutation cannot change status or creation time")
        if (
            task.graph_id != graph_id
            or task.id != task_id
            or type(task.version) is not int
            or task.version != expected
        ):
            raise ValueError("mutation cannot change task identity or version")
        if to_status.terminal:
            task.retry_at = None
        task.status = to_status
        task.version += 1
        task.updated_at = time.time()
        event = TaskEvent(
            task_id=task.id,
            type=f"task.{to_status.value}",
            actor=actor,
            payload=payload,
        )
        bus = self.event_bus
        with self._commit_lock:
            # Freeze the listener set at the transition's publication point.
            deliver = bus.prepare_delivery(event) if bus is not None else None
            if record is None:
                self.repo.commit(task, event, expected)
            else:
                self.repo.commit(task, event, expected, record=record)
            if bus is None:
                return task
            # The first publisher drains this task's queue. A nested transition
            # must not overtake its parent for listeners later in the snapshot.
            if task_id in self._pending:
                self._pending[task_id].append(deliver)
                return task
            self._pending[task_id] = deque()
        try:
            while True:
                deliver()
                with self._commit_lock:
                    if not self._pending[task_id]:
                        del self._pending[task_id]
                        return task
                    deliver = self._pending[task_id].popleft()
        except BaseException:
            with self._commit_lock:
                self._pending.pop(task_id, None)
            raise


def _advance_snapshot(
    engine: EngineProtocol,
    task: Task,
    status: TaskStatus,
    actor: str,
    payload: dict[str, object] | None,
    record: TaskRecord | None,
    changes: dict[str, object],
) -> Task:
    """Consume a controller-owned snapshot. Commit checks its version atomically."""

    def apply(current: Task) -> None:
        for field, value in changes.items():
            setattr(current, field, value)

    # Preserve public transition hooks on custom engines and subclasses.
    if (
        type(engine) is TaskEngine
        and getattr(engine.repo, "can_reuse_snapshot", False) is True
    ):
        return engine._transition(task, task.id, status, actor, payload, apply, record)
    return engine.transition(
        task.id,
        status,
        actor=actor,
        payload=payload,
        expected_version=task.version,
        record=record,
        mutate=apply,
    )
