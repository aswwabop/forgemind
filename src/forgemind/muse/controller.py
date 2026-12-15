import sys
from collections.abc import Callable
from dataclasses import replace
from time import monotonic
from typing import Generic, TypeVar

from ..core.errors import ConcurrencyError, GatewayError, InvalidTransition
from ..core.interfaces import (
    AgentRuntime,
    ModelGateway,
    Registry,
    TaskEngine,
    TaskRecord,
    TaskRepository,
)
from ..core.models import (
    AgentResult,
    ExpertSpec,
    ModelRequest,
    ReviewDecision,
    Task,
    TaskStatus,
    Usage,
    Verdict,
    exceeds_text_limit,
    validate_reply,
)
from ..memory import Memory, SqliteMemoryStore
from ..tasks.engine import _advance_snapshot

Repository = TypeVar("Repository", bound=TaskRepository)


class MuseController(Generic[Repository]):
    """One controller managing many experts: assign, review, summarize."""

    def __init__(
        self,
        repository: Repository,
        engine: TaskEngine,
        registry: Registry,
        runtime: AgentRuntime,
        gateway: ModelGateway,
        max_attempts: int = 2,
        max_revisions: int = 2,
        token_budget: int = 200000,
        time_budget: float = 600,
        *,
        memory: SqliteMemoryStore | None = None,
    ) -> None:
        for name, value, minimum in (
            ("max_attempts", max_attempts, 1),
            ("max_revisions", max_revisions, 0),
            ("token_budget", token_budget, 0),
        ):
            if type(value) is not int or value < minimum:
                raise ValueError(f"{name} must be an integer >= {minimum}")
        if (
            type(time_budget) not in (int, float)
            or not 0 <= time_budget <= sys.float_info.max
        ):
            raise ValueError("time_budget must be finite and nonnegative")
        self.time_budget = time_budget
        self.repo = repository
        self.memory = memory
        self.engine = engine
        self.registry = registry
        self.runtime = runtime
        self.gateway = gateway
        self.max_attempts = max_attempts
        self.max_revisions = max_revisions
        self.token_budget = token_budget

    @staticmethod
    def new_task(prompt: str, graph_id: str | None = None) -> Task:
        """Build a task after validating its UTF-8 size."""
        if not isinstance(prompt, str) or not prompt or prompt.isspace():
            raise ValueError("a prompt is required")
        if exceeds_text_limit(prompt):
            raise ValueError("prompt exceeds 262144 UTF-8 bytes")
        return Task(prompt=prompt, graph_id=graph_id)

    def submit(self, prompt: str) -> Task:
        task = self.new_task(prompt)
        self.repo.create(task)
        return task

    def remember_result(self, task_id: str) -> Memory:
        """Stage the committed expert output for separate memory verification."""
        if self.memory is None:
            raise RuntimeError("no memory store configured")
        task = self.repo.get(task_id)
        if (
            task.status is not TaskStatus.COMPLETED
            or not task.expert_id
            or not task.result
        ):
            raise InvalidTransition("memory requires a completed task with a result")
        return self.memory.remember(
            f"task/{task.id}/result",
            task.result,
            author=task.expert_id,
            source=f"task/{task.id}/v{task.version}",
            require_attribution=True,
        )

    def _advance(
        self,
        task: Task,
        status: TaskStatus,
        *,
        actor: str = "muse",
        payload: dict[str, object] | None = None,
        record: TaskRecord | None = None,
        **changes: object,
    ) -> Task:
        return _advance_snapshot(
            self.engine, task, status, actor, payload, record, changes
        )

    def _fail(
        self,
        task: Task,
        reason: str,
        *,
        usage: Usage | None = None,
        record: TaskRecord | None = None,
    ) -> Task:
        return self._advance(
            task,
            TaskStatus.FAILED,
            payload={"reason": reason},
            retry_at=None,
            record=record,
            usage=task.usage if usage is None else usage,
        )

    def run(self, task_id: str) -> Task:
        """Start once and follow committed states through retries and revisions."""
        deadline = monotonic() + self.time_budget
        task = self.repo.get(task_id)
        if task.graph_id is not None:
            raise InvalidTransition("graph tasks must run through the scheduler")
        if task.status != TaskStatus.CREATED:
            raise InvalidTransition(
                f"Task {task.id} must be created to start, found {task.status.value}"
            )
        return self._drive(task, deadline)

    def _drive(
        self,
        task: Task,
        deadline: float,
        *,
        deadline_at: float | None = None,
        retry_time: Callable[[int], float] | None = None,
    ) -> Task:
        """Advance a private snapshot until terminal or a scheduled retry."""
        if task.usage.total >= self.token_budget:
            return self._fail(task, "token budget exhausted")
        if task.status is TaskStatus.CREATED:
            expert = self.registry.route(task.prompt)
            task = self._advance(
                task,
                TaskStatus.ASSIGNED,
                expert_id=expert.id,
                deadline_at=deadline_at,
                payload={"expert": expert.id},
            )
        else:
            if task.expert_id is None:
                raise ValueError("missing persisted expert")
            expert = self.registry.get(task.expert_id)
        if task.status is TaskStatus.RUNNING:
            return self._retry(task, retry_time, interrupted=True)
        while not task.status.terminal:
            if task.status is TaskStatus.ASSIGNED:
                task = self._work(task, expert, deadline, retry_time)
                if task.retry_at is not None:
                    return task
            elif task.status in (TaskStatus.SUBMITTED, TaskStatus.REVIEWING):
                task = self._review_draft(task, deadline)
            elif task.status is TaskStatus.SUMMARIZING:
                return self._summarize(task, expert, deadline)
            else:
                raise InvalidTransition(f"Cannot resume {task.status}")
        return task

    def _retry(
        self,
        task: Task,
        retry_time: Callable[[int], float] | None,
        *,
        interrupted: bool = False,
    ) -> Task:
        # Each revision adds one planned call to the task-wide allowance.
        failures = task.attempts - task.revisions
        if failures >= self.max_attempts:
            return self._fail(
                task, "worker interrupted" if interrupted else "expert gateway error"
            )
        payload: dict[str, object] = {"retry": task.attempts}
        if interrupted:
            payload["interrupted"] = True
        when = retry_time(failures) if retry_time else None
        if when is not None:
            payload["retry_at"] = when
        return self._advance(task, TaskStatus.ASSIGNED, payload=payload, retry_at=when)

    def _check_current(self, task: Task) -> None:
        # A post-commit listener can cancel before the next external call.
        if task.graph_id is None and getattr(self.engine, "event_bus", None) is None:
            return
        if self.repo.get(task.id).version != task.version:
            raise ConcurrencyError("task changed before provider call")

    def _work(
        self,
        task: Task,
        expert: ExpertSpec,
        deadline: float,
        retry_time: Callable[[int], float] | None,
    ) -> Task:
        """Attempt one draft. Only gateway failures qualify for a retry."""
        if monotonic() >= deadline:
            return self._fail(task, "time budget exhausted")
        if (
            task.attempts - task.revisions >= self.max_attempts
            or task.revisions > self.max_revisions
        ):
            return self._fail(task, "draft budget exhausted")
        task = self._advance(
            task, TaskStatus.RUNNING, attempts=task.attempts + 1, retry_at=None
        )
        self._check_current(task)
        if monotonic() >= deadline:
            return self._fail(task, "time budget exhausted")
        try:
            # A runtime may retain its input. Keep the versioned snapshot private.
            worker_task = replace(task, usage=replace(task.usage))
            result = self.runtime.execute(
                replace(expert, capabilities=expert.capabilities.copy()), worker_task
            )
        except GatewayError:
            return self._retry(task, retry_time)
        if not self._valid_result(task, result):
            return self._fail(task, "invalid worker result")
        usage = task.usage + result.usage
        if usage.total >= self.token_budget:
            return self._fail(
                task, "token budget exhausted", usage=usage, record=result
            )
        return self._advance(
            task,
            TaskStatus.SUBMITTED,
            actor=expert.id,
            record=result,
            result=result.output,
            usage=usage,
        )

    @staticmethod
    def _valid_result(task: Task, result: AgentResult) -> bool:
        """Custom runtimes can bypass gateway validation."""
        if (
            not isinstance(result, AgentResult)
            or result.task_id != task.id
            or result.expert_id != task.expert_id
        ):
            return False
        try:
            validate_reply(result.output, result.usage)
        except GatewayError:
            return False
        return True

    def _review_draft(self, task: Task, deadline: float) -> Task:
        """Persist the verdict and its usage on every decision path."""
        if task.status is TaskStatus.SUBMITTED:
            task = self._advance(task, TaskStatus.REVIEWING)
        self._check_current(task)
        if monotonic() >= deadline:
            return self._fail(task, "time budget exhausted")
        try:
            review = self._review(task)
        except GatewayError:
            return self._fail(task, "review gateway error")
        usage = task.usage + review.usage
        if usage.total >= self.token_budget:
            return self._fail(
                task, "token budget exhausted", record=review, usage=usage
            )
        if review.verdict is Verdict.APPROVED:
            return self._advance(
                task, TaskStatus.SUMMARIZING, record=review, usage=usage
            )
        if review.verdict is Verdict.REJECTED:
            return self._fail(task, "review rejected", record=review, usage=usage)
        if task.revisions >= self.max_revisions:
            return self._fail(
                task, "revision budget exhausted", record=review, usage=usage
            )
        return self._advance(
            task,
            TaskStatus.ASSIGNED,
            record=review,
            usage=usage,
            payload={"feedback": review.feedback},
            feedback=review.feedback,
            revisions=task.revisions + 1,
        )

    def _summarize(self, task: Task, expert: ExpertSpec, deadline: float) -> Task:
        """Charge late replies and accept an exact token fit only at completion."""
        self._check_current(task)
        if monotonic() >= deadline:
            return self._fail(task, "time budget exhausted")
        try:
            response = self.gateway.generate(
                ModelRequest(
                    model=expert.model,
                    system="You summarize completed work for the user.",
                    prompt=f"Task: {task.prompt}\nResult: {task.result}",
                )
            )
            validate_reply(response.text, response.usage)
        except GatewayError:
            return self._fail(task, "summary gateway error")
        usage = task.usage + response.usage
        if monotonic() >= deadline:
            return self._fail(task, "time budget exhausted", usage=usage)
        if usage.total > self.token_budget:
            return self._fail(task, "token budget exhausted", usage=usage)
        return self._advance(
            task, TaskStatus.COMPLETED, summary=response.text, usage=usage
        )

    def _review(self, task: Task) -> ReviewDecision:
        reviewer = self.registry.reviewer()
        if reviewer.id == task.expert_id:
            raise GatewayError("worker cannot review its own draft")
        response = self.gateway.generate(
            ModelRequest(
                model=reviewer.model,
                system=reviewer.system_prompt,
                prompt=f"Task: {task.prompt}\nExpert output: {task.result}",
            )
        )
        validate_reply(response.text, response.usage)
        label = response.text.partition(":")[0].strip().lower()
        try:
            verdict = Verdict(label)
        except ValueError:
            verdict = Verdict.REJECTED
        return ReviewDecision(
            task_id=task.id,
            reviewer_id=reviewer.id,
            verdict=verdict,
            feedback="" if verdict is Verdict.APPROVED else response.text,
            rationale=response.text,
            usage=response.usage,
        )
