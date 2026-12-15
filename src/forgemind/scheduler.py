"""Bounded, deterministic waves of independently reviewed Muse tasks."""

import math
import sys
import time
from collections.abc import Callable, Iterable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from graphlib import TopologicalSorter
from heapq import heappop, heappush

from .core.errors import ConcurrencyError
from .core.models import Task, TaskStatus
from .muse import MuseController
from .storage import SqliteTaskRepository


def _name(value: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("graph and node names must be nonblank strings")
    return value


class TaskGraph:
    """Validate all edges before any task is created or executed."""

    def __init__(self, dependencies: Mapping[str, Iterable[str]]) -> None:
        if not isinstance(dependencies, Mapping) or not dependencies:
            raise ValueError("empty graph")
        self.parents: dict[str, tuple[str, ...]] = {}
        for node in sorted(map(_name, dependencies)):
            raw = dependencies[node]
            if isinstance(
                raw, (str, bytes, bytearray, memoryview, Mapping)
            ) or not isinstance(raw, Iterable):
                raise ValueError(f"invalid dependencies for {node}")
            parents = tuple(sorted(map(_name, raw)))
            if len(set(parents)) != len(parents):
                raise ValueError(f"duplicate prerequisite for {node}")
            if any(parent not in dependencies for parent in parents):
                raise ValueError(f"unknown prerequisite for {node}")
            self.parents[node] = parents
        self.order = tuple(TopologicalSorter(self.parents).static_order())

    def ready(self, tasks: Mapping[str, Task], now: float) -> list[str]:
        return [
            name
            for name, parents in self.parents.items()
            if not tasks[name].status.terminal
            and all(tasks[p].status is TaskStatus.COMPLETED for p in parents)
            and (tasks[name].retry_at is None or _wake_time(tasks[name]) <= now)
        ]


def _wake_time(task: Task) -> float:
    return min(t for t in (task.retry_at, task.deadline_at) if t is not None)


@dataclass(frozen=True)
class RetryPolicy:
    initial: float = 1.0
    cap: float = 60.0

    def __post_init__(self) -> None:
        for value in (self.initial, self.cap):
            if type(value) not in (int, float) or not 0 <= value <= sys.float_info.max:
                raise ValueError("retry delays must be finite and nonnegative")

    def delay(self, failure: int) -> float:
        if type(failure) is not int or failure < 1:
            raise ValueError("failure must be a positive integer")
        if self.initial == 0:
            return 0.0
        try:
            return min(self.cap, math.ldexp(self.initial, failure - 1))
        except OverflowError:
            return self.cap


class Scheduler:
    """Run one graph with one active coordinator and thread-safe adapters."""

    def __init__(
        self,
        muse: MuseController[SqliteTaskRepository],
        *,
        max_workers: int = 4,
        retry: RetryPolicy = RetryPolicy(),
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if type(max_workers) is not int or max_workers < 1:
            raise ValueError("max_workers must be a positive integer")
        self.muse = muse
        self.max_workers = max_workers
        self.retry = retry
        self.clock = clock
        self.sleep = sleep

    def submit(
        self,
        graph_id: str,
        prompts: Mapping[str, str],
        dependencies: Mapping[str, Iterable[str]] | None = None,
    ) -> dict[str, Task]:
        _name(graph_id)
        if dependencies is None:
            dependencies = {}
        if not isinstance(prompts, Mapping) or not isinstance(dependencies, Mapping):
            raise ValueError("prompts and dependencies must be mappings")
        if dependencies.keys() - prompts.keys():
            raise ValueError("unknown dependent node")
        graph = TaskGraph({name: dependencies.get(name, ()) for name in prompts})
        tasks = {
            name: self.muse.new_task(prompts[name], graph_id) for name in graph.parents
        }
        self.muse.repo.create_graph(graph_id, tasks, graph.parents)
        return tasks

    @staticmethod
    def _validate_checkpoint(task: Task) -> None:
        for value in (task.deadline_at, task.retry_at):
            if value is not None and (
                type(value) not in (int, float) or not math.isfinite(value)
            ):
                raise ValueError("invalid persisted timer")
        if task.status.terminal:
            return
        if any(
            type(v) is not int or v < 0
            for v in (
                task.attempts,
                task.revisions,
                task.usage.input_tokens,
                task.usage.output_tokens,
            )
        ):
            raise ValueError("invalid persisted counters")
        if task.status is TaskStatus.CREATED:
            if (
                task.deadline_at is not None
                or task.retry_at is not None
                or task.attempts
                or task.revisions
            ):
                raise ValueError("invalid created task")
            return
        if not task.expert_id or task.deadline_at is None:
            raise ValueError("incomplete assignment")
        if task.status is TaskStatus.ASSIGNED:
            if (
                task.attempts < task.revisions
                or (task.retry_at is not None and task.attempts == task.revisions)
                or (task.retry_at is None and not task.revisions and task.attempts)
            ):
                raise ValueError("invalid retry counters")
        elif task.retry_at is not None or task.attempts <= task.revisions:
            raise ValueError("invalid active attempt")
        if (
            task.status
            in (TaskStatus.SUBMITTED, TaskStatus.REVIEWING, TaskStatus.SUMMARIZING)
            and not task.result
        ):
            raise ValueError("missing persisted draft")

    def _dispatch(self, task: Task) -> None:
        now = self.clock()
        end = task.deadline_at
        if end is None:
            end = now + self.muse.time_budget
        try:
            if end <= now:
                self.muse._fail(task, "time budget exhausted")
                return
            self.muse._drive(
                task,
                time.monotonic() + (end - now),
                deadline_at=end,
                retry_time=lambda k: self.clock() + self.retry.delay(k),
            )
        except ConcurrencyError:
            # Cancellation may have won the version race during a provider call.
            if self.muse.repo.get(task.id).status is not TaskStatus.CANCELLED:
                raise

    def _cancel_blocked(
        self, graph: TaskGraph, tasks: dict[str, Task], names: Iterable[str]
    ) -> None:
        for name in names:
            task = tasks[name]
            if task.status.terminal:
                continue
            for parent in graph.parents[name]:
                if tasks[parent].status in (TaskStatus.FAILED, TaskStatus.CANCELLED):
                    try:
                        tasks[name] = self.muse.engine.transition(
                            task.id,
                            TaskStatus.CANCELLED,
                            actor="scheduler",
                            expected_version=task.version,
                            payload={"blocked_by": parent},
                        )
                    except ConcurrencyError:
                        tasks[name] = self.muse.repo.get(task.id)
                        if tasks[name].status is not TaskStatus.CANCELLED:
                            raise
                    break

    def run_ready(self, graph_id: str) -> dict[str, Task]:
        """Recover and drain runnable work without sleeping for delayed retries."""
        with self.muse.repo.coordinate(_name(graph_id)):
            return self._drain(graph_id)

    def _drain(self, graph_id: str) -> dict[str, Task]:
        repo = self.muse.repo
        tasks, parents = repo.load_graph(graph_id)
        graph = TaskGraph(parents)
        for name, task in tasks.items():
            self._validate_checkpoint(task)
            if task.status not in (TaskStatus.CREATED, TaskStatus.CANCELLED) and any(
                tasks[parent].status is not TaskStatus.COMPLETED
                for parent in graph.parents[name]
            ):
                raise ValueError("task started before its prerequisites completed")
        self._cancel_blocked(graph, tasks, graph.order)
        children: dict[str, list[str]] = {name: [] for name in tasks}
        remaining = dict.fromkeys(tasks, 0)
        for name, prerequisites in graph.parents.items():
            for parent in prerequisites:
                if tasks[parent].status is not TaskStatus.COMPLETED:
                    children[parent].append(name)
                    remaining[name] += 1

        rank = {name: i for i, name in enumerate(graph.order)}
        ready: list[str] = []
        timers: list[tuple[float, str]] = []

        def enqueue(name: str) -> None:
            task = tasks[name]
            if task.status.terminal:
                return
            if task.retry_at is None:
                heappush(ready, name)
            else:
                heappush(timers, (_wake_time(task), name))

        for name, count in remaining.items():
            if count == 0:
                enqueue(name)
        with ThreadPoolExecutor(max_workers=self.max_workers) as pool:
            while True:
                now = self.clock()
                while timers and timers[0][0] <= now:
                    _, name = heappop(timers)
                    heappush(ready, name)
                if not ready:
                    # Other waves can cancel sleeping nodes or their descendants.
                    if timers:
                        tasks, _ = repo.load_graph(graph_id)
                        self._cancel_blocked(graph, tasks, graph.order)
                    return tasks
                wave = [
                    heappop(ready) for _ in range(min(len(ready), self.max_workers))
                ]
                list(pool.map(self._dispatch, (tasks[name] for name in wave)))
                # Refresh only the wave. Completed ancestors are immutable.
                failed = []
                for name in wave:
                    task = tasks[name] = repo.get(tasks[name].id)
                    if task.status is TaskStatus.COMPLETED:
                        for child in children[name]:
                            remaining[child] -= 1
                            if remaining[child] == 0:
                                enqueue(child)
                    elif task.status.terminal:
                        failed.append(name)
                    else:
                        enqueue(name)
                if failed:
                    # Only traverse newly blocked branches on each failed wave.
                    blocked: set[str] = set()
                    while failed:
                        for child in children[failed.pop()]:
                            if (
                                child not in blocked
                                and not tasks[child].status.terminal
                            ):
                                blocked.add(child)
                                failed.append(child)
                    self._cancel_blocked(
                        graph, tasks, sorted(blocked, key=rank.__getitem__)
                    )

    def run(self, graph_id: str) -> dict[str, Task]:
        """Recover and run to completion, waiting only when no work is ready."""
        with self.muse.repo.coordinate(_name(graph_id)):
            while True:
                tasks = self._drain(graph_id)
                pending = [task for task in tasks.values() if not task.status.terminal]
                if not pending:
                    return tasks
                wake = min(
                    _wake_time(task) for task in pending if task.retry_at is not None
                )
                self.sleep(max(0.0, wake - self.clock()))
