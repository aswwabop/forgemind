"""Synchronous local delivery of task events."""

import logging
from collections.abc import Callable
from copy import deepcopy
from threading import Lock

from .core.models import TaskEvent

Listener = Callable[[TaskEvent], None]
_log = logging.getLogger(__name__)


class EventBus:
    def __init__(self, persist: Listener | None = None) -> None:
        self._persist = persist
        self._lock = Lock()
        self._listeners: dict[object, tuple[str, Listener]] = {}

    def subscribe(self, topic: str, listener: Listener) -> Callable[[], None]:
        """Match an exact type or '*'. Changes apply to subsequent publishes."""
        if not isinstance(topic, str) or not topic.strip() or not callable(listener):
            raise ValueError("a topic and callable listener are required")
        key = object()
        with self._lock:
            self._listeners[key] = (topic, listener)

        def unsubscribe() -> None:
            with self._lock:
                self._listeners.pop(key, None)

        return unsubscribe

    def publish(self, event: TaskEvent) -> None:
        if self._persist is not None:
            self._persist(deepcopy(event))
        self.notify_committed(event)

    def notify_committed(self, event: TaskEvent) -> None:
        """Deliver an already journaled event outside the transaction."""
        self.prepare_delivery(event)()

    def prepare_delivery(self, event: TaskEvent) -> Callable[[], None]:
        """Snapshot subscriptions before a committed notification is queued."""
        with self._lock:
            listeners = tuple(self._listeners.values())

        def deliver() -> None:
            for topic, listener in listeners:
                if topic in ("*", event.type):
                    try:
                        listener(deepcopy(event))
                    except Exception:
                        _log.warning("Event listener failed for event %s", event.id)

        return deliver
