from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Callable, Protocol

from ..context import ContextBundle, ContextPolicy, ParentBinding
from .models import (
    AgentResult,
    ExpertSpec,
    ExecutionPolicy,
    FrozenExpert,
    ModelRequest,
    ModelResponse,
    NodeSchedule,
    ReviewDecision,
    SchedulingSnapshot,
    Task,
    TaskEvent,
    TaskStatus,
)

TaskRecord = AgentResult | ReviewDecision
Mutation = Callable[[Task], None]


class Registry(Protocol):
    def get(self, expert_id: str) -> ExpertSpec: ...
    def route(self, prompt: str) -> ExpertSpec: ...
    def reviewer(self) -> ExpertSpec: ...
    def all(self) -> list[ExpertSpec]: ...


class ModelGateway(Protocol):
    def generate(self, request: ModelRequest) -> ModelResponse: ...


class AgentRuntime(Protocol):
    def execute(self, expert: ExpertSpec, task: Task) -> AgentResult: ...


class TaskRepository(Protocol):
    def create(self, task: Task) -> None: ...
    def get(self, task_id: str) -> Task: ...
    def commit(
        self,
        task: Task,
        event: TaskEvent,
        expected_version: int,
        *,
        record: TaskRecord | None = None,
    ) -> None: ...


class TaskEngine(Protocol):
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
    ) -> Task: ...


class ManagedGraphRepository(TaskRepository, Protocol):
    """Optional managed DAG storage; no shared-call accounting is implied."""

    def migrate(self, target_version: int = 2) -> None: ...
    def preflight_managed_graph(
        self, graph_id: str, tasks: dict[str, Task],
        parents: dict[str, tuple[str, ...]], *, policy: ExecutionPolicy,
        profiles: tuple[FrozenExpert, ...],
        bindings: Mapping[str, Sequence[ParentBinding]] | None = None,
    ) -> tuple[dict[str, str], str, int]: ...
    def create_managed_graph(
        self, graph_id: str, tasks: dict[str, Task],
        parents: dict[str, tuple[str, ...]], *, policy: ExecutionPolicy,
        profiles: tuple[FrozenExpert, ...], planned: Mapping[str, str],
        bindings: Mapping[str, Sequence[ParentBinding]] | None = None,
    ) -> None: ...
    def load_managed_graph(
        self, graph_id: str,
    ) -> tuple[ExecutionPolicy, tuple[FrozenExpert, ...], list[NodeSchedule]]: ...
    def get_node_schedules(self, graph_id: str) -> list[NodeSchedule]: ...
    def get_context_bindings(self, graph_id: str) -> dict[str, tuple[ParentBinding, ...]]: ...
    def get_task_context(
        self, graph_id: str, name: str, *, policy_id: str, policy_digest: str,
    ) -> ContextBundle | None: ...
    def freeze_task_context(
        self, graph_id: str, name: str, bundle: ContextBundle, *, expected_version: int,
    ) -> ContextBundle: ...
    def is_managed_graph(self, graph_id: str) -> bool: ...
    def queue_nodes(
        self, graph_id: str, *, enqueue: Iterable[str] = (), clear: Iterable[str] = (),
        wait_reason: str | None = None, consumed: bool = False,
    ) -> list[NodeSchedule]: ...
    def scheduling_snapshot(self, graph_id: str) -> SchedulingSnapshot: ...


class MuseController(Protocol):
    def submit(self, prompt: str) -> Task: ...
    def run(self, task_id: str) -> Task: ...
