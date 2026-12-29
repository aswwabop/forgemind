"""Bounded, deterministic waves of independently reviewed Muse tasks."""

import hashlib
import json
import math
import sys
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from copy import copy
from dataclasses import dataclass, replace
from graphlib import TopologicalSorter
from heapq import heappop, heappush
from contextlib import contextmanager
from threading import Event, Thread
from types import MappingProxyType
from uuid import uuid4

from .context import (
    ContextBundle, ContextDenied, ContextPolicy, ParentBinding, ParentSummary,
    context_text, render_parent_context, validate_bindings, validate_context_policy,
)
from .core.errors import ConcurrencyError
from .core.models import (
    ExecutionPolicy, FrozenExpert, RunReport, SchedulingSnapshot, Task, TaskStatus, canonical_json,
)
from .muse import MuseController
from .retry import RetryPolicy as FailureRetryPolicy
from .runtime.registry import FrozenRegistry
from .storage import SqliteTaskRepository


def _name(value: str) -> str:
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        raise ValueError("graph and node names must be nonblank strings")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError("graph and node names must be nonblank strings") from None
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
    """Run one graph with one active coordinator and thread-safe adapters.

    Host context policies may export the same parent concurrently for different
    children in a wave. No export lock changes the FIFO wave or request quantum.
    """

    def __init__(
        self,
        muse: MuseController[SqliteTaskRepository],
        *,
        max_workers: int = 4,
        retry: RetryPolicy = RetryPolicy(),
        failure_policy: FailureRetryPolicy | None = None,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], None] = time.sleep,
        execution: ExecutionPolicy | None = None,
        context_policy: ContextPolicy | None = None,
        lease_store=None,
        lease_owner: str | None = None,
        lease_ttl: float = 30.0,
    ) -> None:
        # Opt-in cross-process coordination (Phase 11.6): with a
        # coordination.LeaseStore, run/poll/run_ready hold a per-graph
        # lease (heartbeat-renewed, fencing-guarded before each wave)
        # in addition to the repository's in-process coordinate().
        # Duck-typed; default None keeps prior behaviour exactly.
        if type(max_workers) is not int or max_workers < 1:
            raise ValueError("max_workers must be a positive integer")
        if execution is not None and type(execution) is not ExecutionPolicy:
            raise ValueError("execution must be ExecutionPolicy or None")
        if execution is None and context_policy is not None:
            raise ValueError("context_policy requires managed execution")
        self.muse = muse
        self.max_workers = max_workers
        self.retry = retry
        self.failure_policy = failure_policy
        self.clock = clock
        self.sleep = sleep
        self.execution = execution
        self.context_policy = context_policy
        if lease_store is not None and (
                type(lease_ttl) not in (int, float) or not 0 < lease_ttl <= 86400):
            raise ValueError("lease_ttl must be in (0, 86400]")
        self.lease_store = lease_store
        self.lease_owner = lease_owner or f"scheduler-{uuid4().hex}"
        self.lease_ttl = float(lease_ttl)
        self._lease = None
        self._lease_lost = False

    def submit(
        self,
        graph_id: str,
        prompts: Mapping[str, str],
        dependencies: Mapping[str, Iterable[str]] | None = None,
        *,
        context_bindings: Mapping[str, Sequence[ParentBinding]] | None = None,
    ) -> dict[str, Task]:
        _name(graph_id)
        if self.execution is None and context_bindings:
            raise ValueError("context_bindings require managed execution")
        if dependencies is None:
            dependencies = {}
        if not isinstance(prompts, Mapping) or not isinstance(dependencies, Mapping):
            raise ValueError("prompts and dependencies must be mappings")
        if dependencies.keys() - prompts.keys():
            raise ValueError("unknown dependent node")
        if self.execution is not None and len(prompts) > self.execution.limits.nodes:
            raise ValueError("managed graph node limit exceeded")
        graph = TaskGraph({name: dependencies.get(name, ()) for name in prompts})
        tasks = {
            name: self.muse.new_task(prompts[name], graph_id) for name in graph.parents
        }
        if self.execution is None:
            self.muse.repo.create_graph(graph_id, tasks, graph.parents)
        else:
            bindings = validate_bindings(context_bindings, graph.parents,
                max_parents=self.execution.limits.context_parents,
                policy_id=self.execution.context_policy_id)
            if bindings:
                validate_context_policy(self.context_policy, self.execution.context_policy_id)
            profiles = tuple(FrozenExpert.from_spec(expert) for expert in self.muse.registry.all())
            self.muse.repo.preflight_managed_graph(
                graph_id, tasks, graph.parents, policy=self.execution, profiles=profiles,
                bindings=bindings,
            )
            planned = {name: self.muse.registry.route(prompts[name]).id for name in tasks}
            self.muse.repo.create_managed_graph(
                graph_id, tasks, graph.parents, policy=self.execution,
                profiles=profiles, planned=planned,
                bindings=bindings,
            )
        return tasks

    def inspect(self, graph_id: str) -> SchedulingSnapshot:
        return self.muse.repo.scheduling_snapshot(_name(graph_id))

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

    def _dispatch(
        self, task: Task, *, muse: MuseController[SqliteTaskRepository] | None = None,
        single_request: bool = False,
        context: ContextBundle | None = None,
    ) -> None:
        muse = self.muse if muse is None else muse
        now = self.clock()
        end = task.deadline_at
        if end is None:
            end = now + muse.time_budget
        try:
            if end <= now:
                muse._fail(task, "time budget exhausted")
                return
            muse._drive(
                task,
                time.monotonic() + (end - now),
                deadline_at=end,
                retry_time=lambda k: self.clock() + (
                    self.failure_policy.delay_for(k)
                    if self.failure_policy is not None
                    else self.retry.delay(k)),
                failure_policy=self.failure_policy,
                **({"single_request": True} if single_request else {}),
                **({"context": context} if context is not None else {}),
            )
        except ConcurrencyError:
            # Cancellation may have won the version race during a provider call.
            if muse.repo.get(task.id).status is not TaskStatus.CANCELLED:
                raise

    def _context_for_dispatch(
        self, graph_id: str, name: str, task: Task, bindings: tuple[ParentBinding, ...],
        policy: ExecutionPolicy,
    ) -> ContextBundle:
        digest = validate_context_policy(self.context_policy, policy.context_policy_id)
        bundle = self.muse.repo.get_task_context(graph_id, name,
            policy_id=policy.context_policy_id, policy_digest=digest)
        if bundle is not None:
            return bundle
        if task.status is not TaskStatus.CREATED:
            raise ValueError("missing_context")
        tasks, parents = self.muse.repo.load_graph(graph_id)
        exports = []
        for binding in bindings:
            parent = tasks[binding.parent_name]
            if (binding.parent_name not in parents[name] or parent.graph_id != graph_id
                    or parent.status is not TaskStatus.COMPLETED):
                raise ValueError("invalid_context_parent")
            try:
                summary = context_text(parent.summary)
                # The exporter receives detached snapshots; mutation cannot alter
                # the original prompt, workflow state, usage or routing input.
                exported = self.context_policy.export_summary(summary,
                    parent=replace(parent, usage=replace(parent.usage)),
                    child=replace(task, usage=replace(task.usage)))
                exports.append(ParentSummary(binding, parent.id, parent.version, exported))
            except Exception:
                raise ContextDenied() from None
        if validate_context_policy(self.context_policy, policy.context_policy_id) != digest:
            raise ValueError("context_policy_mismatch")
        bundle = render_parent_context(tuple(exports), policy_id=policy.context_policy_id,
                                       policy_digest=digest)
        return self.muse.repo.freeze_task_context(graph_id, name, bundle,
                                                  expected_version=task.version)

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

    @contextmanager
    def _graph_lease(self, graph_id: str):
        if self.lease_store is None:
            yield
            return
        resource = "graph-" + hashlib.sha256(graph_id.encode()).hexdigest()[:32]
        lease = self.lease_store.acquire(
            resource, self.lease_owner, self.lease_ttl, now=self.clock())
        if lease is None:
            raise ConcurrencyError("graph lease held by another coordinator")
        self._lease = lease
        self._lease_lost = False
        stop = Event()

        def heartbeat() -> None:
            while not stop.wait(max(0.05, self.lease_ttl / 3)):
                try:
                    renewed = self.lease_store.renew(
                        self._lease, self.lease_ttl, now=self.clock())
                except Exception:
                    renewed = None
                if renewed is None:
                    self._lease_lost = True
                    return
                self._lease = renewed

        thread = Thread(target=heartbeat, daemon=True,
                        name="forgemind-lease-heartbeat")
        thread.start()
        try:
            yield
        finally:
            stop.set()
            thread.join(timeout=2)
            try:
                self.lease_store.release(self._lease)
            except Exception:
                pass
            self._lease = None

    def _guard_lease(self) -> None:
        """Fencing check before dispatching a wave. A lease can still
        expire mid-wave; heartbeat renewal plus version-checked task
        commits bound the harm, and a successor's higher token makes
        this coordinator refuse its next wave."""
        if self.lease_store is None:
            return
        if self._lease_lost or self._lease is None:
            raise ConcurrencyError("graph lease lost")
        self.lease_store.guard(self._lease.resource,
                               self._lease.fencing_token, now=self.clock())

    def run_ready(self, graph_id: str) -> dict[str, Task]:
        """Recover and drain runnable work without sleeping for delayed retries."""
        with self._graph_lease(_name(graph_id)), \
                self.muse.repo.coordinate(graph_id):
            return self._drain(graph_id)

    def poll(self, graph_id: str) -> RunReport:
        """Drain managed work and report blockers without waiting for timers."""
        if self.execution is None:
            raise ValueError("poll requires Scheduler(execution=ExecutionPolicy(...))")
        with self._graph_lease(_name(graph_id)), \
                self.muse.repo.coordinate(graph_id):
            while True:
                tasks = self._drain(graph_id)
                snapshot = self.muse.repo.scheduling_snapshot(graph_id)
                pending = {name: task for name, task in tasks.items() if not task.status.terminal}
                wake = min((_wake_time(task) for task in pending.values()
                            if task.retry_at is not None), default=None)
                # coordinate excludes other drivers, but trusted cancellation
                # can still reduce the pending set during/after the last wave.
                # Re-drain to refresh tasks and propagate cancelled ancestors.
                if (len(pending) != snapshot.ready_count + snapshot.waiting_count
                        or wake != snapshot.next_wake_at):
                    continue
                # The clock may have advanced since _drain's idle check.
                if wake is not None and wake <= self.clock():
                    continue
                # Both fields use the same task checkpoints, never stored wait
                # text. _drain enqueues every eligible nonretry node, leaving
                # only retries or nodes with incomplete prerequisites here.
                blocked = {name: "retry" if task.retry_at is not None else "dependencies"
                           for name, task in pending.items()}
                return RunReport(MappingProxyType(tasks), MappingProxyType(blocked), wake)

    def _drain(self, graph_id: str) -> dict[str, Task]:
        repo = self.muse.repo
        managed = repo.is_managed_graph(graph_id)
        schedules = {}
        profiles = ()
        bindings = {}
        if managed:
            if self.execution is None:
                raise ValueError("managed graph requires Scheduler(execution=ExecutionPolicy(...))")
            policy, profiles, rows = repo.load_managed_graph(graph_id)
            if self.execution != policy:
                raise ValueError("execution differs from persisted policy")
            schedules = {row.name: row for row in rows}
            bindings = repo.get_context_bindings(graph_id)
        elif self.execution is not None:
            raise ValueError("execution requires a managed graph")
        tasks, parents = repo.load_graph(graph_id)
        graph = TaskGraph(parents)
        if managed and (bindings or any(s.bound_context_id is not None for s in schedules.values())):
            digest = validate_context_policy(self.context_policy, policy.context_policy_id)
            for name, task in tasks.items():
                bundle = repo.get_task_context(graph_id, name,
                    policy_id=policy.context_policy_id, policy_digest=digest)
                entries = bindings.get(name, ())
                if bundle is not None:
                    if (not entries or tuple(p.parent_name for p in bundle.provenance)
                            != tuple(b.parent_name for b in entries)
                            or any(p.task_id != tasks[p.parent_name].id
                                   or p.version != tasks[p.parent_name].version
                                   or tasks[p.parent_name].status is not TaskStatus.COMPLETED
                                   for p in bundle.provenance)
                            or any(len(canonical_json(row["summary"]).encode("utf-8")) - 2 > b.max_bytes
                                   for row, b in zip(json.loads(bundle.content), entries))):
                        raise ValueError("invalid_context")
                elif entries and (not task.status.terminal and task.status is not TaskStatus.CREATED
                                  or task.status is TaskStatus.COMPLETED
                                  or task.expert_id is not None or task.attempts):
                    raise ValueError("missing_context")
        for name, task in tasks.items():
            self._validate_checkpoint(task)
            if managed and task.expert_id is not None and task.expert_id != schedules[name].planned_expert_id:
                raise ValueError("persisted expert differs from planned expert")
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
        ready = []
        timers: list[tuple[float, str]] = []

        def enqueue(name: str) -> None:
            task = tasks[name]
            if task.status.terminal:
                return
            if task.retry_at is None:
                push_ready(name)
            elif managed and _wake_time(task) <= self.clock():
                # A due retry may already have a durable ticket from before a
                # restart. Preserve it rather than assigning a later position.
                push_ready(name)
            else:
                if managed:
                    repo.queue_nodes(graph_id, clear=(name,), wait_reason="retry")
                heappush(timers, (_wake_time(task), name))

        def push_ready(name: str) -> None:
            if managed:
                ticket = repo.queue_nodes(graph_id, enqueue=(name,))[0]
                heappush(ready, (ticket.ready_seq, name))
            else:
                heappush(ready, name)

        def dispatch(name: str) -> None:
            # The controller copy shares the engine/runtime, but its registry is
            # local to this dispatch and never changes the host's live registry.
            controller = copy(self.muse)
            controller.registry = FrozenRegistry(profiles, schedules[name].planned_expert_id)
            context = None
            try:
                if name in bindings:
                    try:
                        context = self._context_for_dispatch(graph_id, name, tasks[name], bindings[name], policy)
                    except ContextDenied:
                        controller._fail(tasks[name], "context_denied")
                        return
                self._dispatch(tasks[name], muse=controller, single_request=True,
                               **({"context": context} if context is not None else {}))
            except ConcurrencyError:
                if repo.get(tasks[name].id).status is not TaskStatus.CANCELLED:
                    raise

        def clear_terminal() -> None:
            if managed:
                repo.queue_nodes(graph_id, clear=(name for name, task in tasks.items()
                                                 if task.status.terminal))

        clear_terminal()

        for name, count in remaining.items():
            if count == 0:
                enqueue(name)
        with ThreadPoolExecutor(max_workers=self.max_workers) as pool:
            while True:
                now = self.clock()
                while timers and timers[0][0] <= now:
                    _, name = heappop(timers)
                    push_ready(name)
                if not ready:
                    # Other waves can cancel sleeping nodes or their descendants.
                    if timers:
                        tasks, _ = repo.load_graph(graph_id)
                        self._cancel_blocked(graph, tasks, graph.order)
                    clear_terminal()
                    return tasks
                wave = [
                    (heappop(ready)[1] if managed else heappop(ready))
                    for _ in range(min(len(ready), self.max_workers))
                ]
                self._guard_lease()
                if managed:
                    list(pool.map(dispatch, wave))
                else:
                    list(pool.map(self._dispatch, (tasks[name] for name in wave)))
                # Refresh only the wave. Completed ancestors are immutable.
                failed = []
                unlocked = []
                requeued = []
                for name in wave:
                    task = tasks[name] = repo.get(tasks[name].id)
                    if task.status is TaskStatus.COMPLETED:
                        for child in children[name]:
                            remaining[child] -= 1
                            if remaining[child] == 0:
                                if managed:
                                    unlocked.append(child)
                                else:
                                    enqueue(child)
                    elif task.status.terminal:
                        failed.append(name)
                    elif managed:
                        requeued.append(name)
                    else:
                        enqueue(name)
                if managed:
                    # Continuations retain wave/ticket order; newly unlocked
                    # children follow them, with names breaking the batch tie.
                    now = self.clock()
                    immediate = []
                    delayed = set()
                    for name in requeued + sorted(unlocked):
                        task = tasks[name]
                        if task.retry_at is None or _wake_time(task) <= now:
                            immediate.append(name)
                        else:
                            delayed.add(name)
                    if delayed:
                        # Retry commits already clear their tickets. Preserve
                        # their wait reason even if the next transaction fails.
                        repo.queue_nodes(
                            graph_id, clear=delayed, wait_reason="retry", consumed=True,
                        )
                    # Retire and replace tickets in one transaction. A crash
                    # between separate commits would lose the wave's FIFO order.
                    tickets = repo.queue_nodes(
                        graph_id, clear=(name for name in wave if name not in delayed),
                        enqueue=immediate, consumed=True,
                    )
                    for ticket in tickets:
                        heappush(ready, (ticket.ready_seq, ticket.name))
                    for name in delayed:
                        heappush(timers, (_wake_time(tasks[name]), name))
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
                    clear_terminal()

    def run(self, graph_id: str) -> dict[str, Task]:
        """Recover and run to completion, waiting only when no work is ready."""
        with self._graph_lease(_name(graph_id)), \
                self.muse.repo.coordinate(graph_id):
            while True:
                tasks = self._drain(graph_id)
                pending = [task for task in tasks.values() if not task.status.terminal]
                if not pending:
                    return tasks
                timers = [_wake_time(task) for task in pending if task.retry_at is not None]
                if not timers:
                    raise ValueError("pending graph has no runnable work or retry timer")
                wake = min(timers)
                self.sleep(max(0.0, wake - self.clock()))
