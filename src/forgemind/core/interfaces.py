from __future__ import annotations

from typing import Callable, Protocol

from .models import (
    AgentResult,
    ExpertSpec,
    ModelRequest,
    ModelResponse,
    ReviewDecision,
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


class MuseController(Protocol):
    def submit(self, prompt: str) -> Task: ...
    def run(self, task_id: str) -> Task: ...
