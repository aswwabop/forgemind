"""Opt-in, in-process observers supplied by trusted host code."""

import inspect
import math
import re
from collections import Counter, deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from threading import TIMEOUT_MAX, Condition, Event, Lock, Thread, current_thread
from time import monotonic

from .core.models import TaskEvent, TaskStatus
from .events import EventBus, failure_code
from .readmodel import EventSnapshot

PLUGIN_API_MAJOR = 1
EVENT_TYPES = frozenset(
    f"task.{status.value}" for status in TaskStatus if status is not TaskStatus.CREATED
)


@dataclass(frozen=True, slots=True)
class PluginDescriptor:
    """The complete set of event subscriptions requested by an observer."""

    plugin_id: str
    version: str
    api_major: int
    event_types: tuple[str, ...]

    def validate(self) -> None:
        if type(self.plugin_id) is not str or not re.fullmatch(
            r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}", self.plugin_id
        ):
            raise ValueError("invalid plugin ID")
        if type(self.version) is not str or not re.fullmatch(
            r"[0-9]+(?:\.[0-9]+)*(?:-[A-Za-z0-9]+(?:[.-][A-Za-z0-9]+)*)?"
            r"(?:\+[A-Za-z0-9]+(?:[.-][A-Za-z0-9]+)*)?", self.version
        ):
            raise ValueError("invalid plugin version")
        if type(self.api_major) is not int or self.api_major != PLUGIN_API_MAJOR:
            raise ValueError("unsupported plugin API major")
        if type(self.event_types) is not tuple or not self.event_types:
            raise ValueError("expected a nonempty tuple of event types")
        if any(
            type(topic) is not str or topic not in EVENT_TYPES for topic in self.event_types
        ):
            raise ValueError("unsupported observer event type")
        if len(set(self.event_types)) != len(self.event_types):
            raise ValueError("duplicate observer event type")


@dataclass(frozen=True, slots=True)
class Observer:
    """A factory returns one synchronous callback and optional cleanup."""

    on_event: Callable[[EventSnapshot], None]
    close: Callable[[], None] | None = None


@dataclass(frozen=True, slots=True)
class PluginStats:
    delivered: int
    dropped: int
    errors: int


def _synchronous(callback: object) -> bool:
    """Reject callables whose body would never execute on a normal call."""
    if not callable(callback):
        return False
    return not any(
        inspect.iscoroutinefunction(fn)
        or inspect.isasyncgenfunction(fn)
        or inspect.isgeneratorfunction(fn)
        for fn in (callback, type(callback).__call__)
    )


def _snapshot(event: TaskEvent) -> EventSnapshot:
    # Keep IDs usable for reconciliation through the read SDK, including Unicode.
    if type(event.id) is not str or not event.id.strip() or "\x00" in event.id:
        raise ValueError("invalid event ID")
    event.id.encode("utf-8")
    if type(event.created_at) not in (float, int) or not math.isfinite(event.created_at):
        raise ValueError("invalid event timestamp")
    reason = failure_code(event.payload) if event.type == "task.failed" else None
    return EventSnapshot(event.id, event.type, float(event.created_at), reason)


class _Worker:
    """One bounded FIFO and one consumer per plugin. Never call out under the lock."""

    def __init__(
        self, descriptor: PluginDescriptor, observer: Observer, capacity: int, active: Event
    ) -> None:
        self.descriptor = descriptor
        self._observer: Observer | None = observer
        self._capacity = capacity
        self._active = active
        self._pending: deque[EventSnapshot] = deque()
        self._changed = Condition()
        self._stopping = False
        self._delivered = self._dropped = self._errors = 0
        self.thread: Thread | None = None

    def start(self) -> None:
        self.thread = Thread(
            target=self._run, name=f"observer-{self.descriptor.plugin_id}", daemon=True
        )
        self.thread.start()

    def enqueue(self, event: TaskEvent) -> None:
        # EventBus can still deliver a listener snapshot taken before unsubscribe.
        if not self._active.is_set():
            return
        try:
            if type(event.type) is not str or event.type not in self.descriptor.event_types:
                raise ValueError("undeclared event type")
            snapshot = _snapshot(event)
        except (ValueError, OverflowError):
            snapshot = None
        with self._changed:
            if self._stopping:
                return
            if snapshot is None or len(self._pending) >= self._capacity:
                self._dropped += 1
                return
            self._pending.append(snapshot)
            self._changed.notify()

    def stop(self) -> None:
        with self._changed:
            self._stopping = True
            self._changed.notify()

    def stats(self) -> PluginStats:
        with self._changed:
            return PluginStats(self._delivered, self._dropped, self._errors)

    def _run(self) -> None:
        observer = self._observer
        assert observer is not None
        while True:
            with self._changed:
                self._changed.wait_for(lambda: self._pending or self._stopping)
                if not self._pending:
                    break
                event = self._pending.popleft()
            try:
                observer.on_event(event)
            except BaseException:
                # Even SystemExit in a callback must not silently kill this worker.
                with self._changed:
                    self._errors += 1
            else:
                with self._changed:
                    self._delivered += 1
        self.close()

    def close(self) -> None:
        # Retain counters after shutdown without keeping bound callbacks alive.
        observer, self._observer = self._observer, None
        if observer is None or observer.close is None:
            return
        try:
            if _synchronous(observer.close):
                observer.close()
        except BaseException:
            with self._changed:
                self._errors += 1


Registration = tuple[PluginDescriptor, Callable[[], Observer]]


class PluginHost:
    """Start one explicit batch of trusted observers. An empty batch is inert."""

    def __init__(
        self, bus: EventBus, plugins: Iterable[Registration] = (), *, queue_size: int = 64
    ) -> None:
        if type(queue_size) is not int or queue_size <= 0:
            raise ValueError("queue_size must be a positive integer")
        # Snapshot each pair as we validate it. A factory can mutate the input list.
        batch: list[Registration] = []
        ids: set[str] = set()
        for descriptor, factory in plugins:
            if type(descriptor) is not PluginDescriptor or not _synchronous(factory):
                raise ValueError("expected a plugin descriptor and factory")
            descriptor.validate()
            if descriptor.plugin_id in ids:
                raise ValueError("duplicate plugin ID")
            ids.add(descriptor.plugin_id)
            batch.append((descriptor, factory))

        self._active = Event()
        self._lock = Lock()
        self._workers: dict[str, _Worker] = {}
        self._unsubscribe: list[Callable[[], None]] = []
        try:
            for descriptor, factory in batch:
                observer = factory()
                if type(observer) is not Observer:
                    raise TypeError("expected an Observer")
                worker = _Worker(descriptor, observer, queue_size, self._active)
                self._workers[descriptor.plugin_id] = worker
                if not _synchronous(observer.on_event) or (
                    observer.close is not None and not _synchronous(observer.close)
                ):
                    raise TypeError("invalid observer callback")
            for worker in self._workers.values():
                worker.start()
                for topic in worker.descriptor.event_types:
                    self._unsubscribe.append(bus.subscribe(topic, worker.enqueue))
            self._active.set()
            return
        except BaseException as exc:
            self.shutdown()
            if not isinstance(exc, Exception):
                raise
        raise RuntimeError("observer initialization failed")

    def stats(self) -> dict[str, PluginStats]:
        """Return independent per-observer snapshots, also available after shutdown."""
        return {name: worker.stats() for name, worker in self._workers.items()}

    def shutdown(self, *, timeout: float | None = None) -> bool:
        """Detach and drain. Return False if any worker still needs to finish."""
        if timeout is not None and (
            type(timeout) not in (float, int) or not 0 <= timeout <= TIMEOUT_MAX
        ):
            raise ValueError("invalid shutdown timeout")
        deadline = None if timeout is None else monotonic() + timeout
        with self._lock:
            self._active.clear()
            for unsubscribe in self._unsubscribe:
                unsubscribe()
            self._unsubscribe.clear()
            for worker in self._workers.values():
                worker.stop()
        # A callback can request shutdown. Only a host thread waits for the drain.
        if any(current_thread() is w.thread for w in self._workers.values()):
            return False
        finished = True
        for worker in self._workers.values():
            if worker.thread is None or worker.thread.ident is None:
                # Initialization failed before this worker started.
                worker.close()
            else:
                remaining = None if deadline is None else max(0.0, deadline - monotonic())
                worker.thread.join(remaining)
                if worker.thread.is_alive():
                    finished = False
        return finished

    def __enter__(self) -> "PluginHost":
        return self

    def __exit__(self, *exc: object) -> None:
        self.shutdown()


class TerminalCounter:
    """Example factory counting delivered terminal transitions by type."""

    descriptor = PluginDescriptor(
        "terminal-counter", "1.0.0", PLUGIN_API_MAJOR,
        tuple(f"task.{s.value}" for s in TaskStatus if s.terminal),
    )

    def __init__(self) -> None:
        self._counts: Counter[str] = Counter()
        self._lock = Lock()

    def __call__(self) -> Observer:
        return Observer(self._record)

    def _record(self, event: EventSnapshot) -> None:
        with self._lock:
            self._counts[event.type] += 1

    def counts(self) -> dict[str, int]:
        with self._lock:
            return dict(self._counts)
