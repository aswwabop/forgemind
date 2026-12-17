"""Synchronous local delivery of task events."""

import logging
from collections.abc import Callable
from copy import deepcopy
from threading import Lock
from types import MappingProxyType

from .core.models import TaskEvent

Listener = Callable[[TaskEvent], None]
_log = logging.getLogger(__name__)


# Match the entire reason. Even a known prefix may be followed by private text.
_FAILURE_CODES = MappingProxyType({
    "token budget exhausted": "token_budget_exhausted",
    "time budget exhausted": "time_budget_exhausted",
    "draft budget exhausted": "draft_budget_exhausted",
    "revision budget exhausted": "revision_budget_exhausted",
    "worker interrupted": "worker_interrupted",
    "invalid worker result": "invalid_worker_result",
    "expert gateway error": "expert_gateway_error",
    "review gateway error": "review_gateway_error",
    "summary gateway error": "summary_gateway_error",
    "review rejected": "review_rejected",
})


def failure_code(payload: object) -> str:
    """Use the same safe failure reasons for live and journaled events."""
    reason = payload.get("reason") if type(payload) is dict else None
    return _FAILURE_CODES.get(reason, "unknown") if type(reason) is str else "unknown"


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
        # A subscription added while persistence is in progress applies to the
        # next publish, even when this event is not delivered until later.
        deliver, frozen = self._prepare_delivery(event)
        if self._persist is not None:
            self._persist(deepcopy(frozen))
        deliver()

    def notify_committed(self, event: TaskEvent) -> None:
        """Deliver an already journaled event outside the transaction."""
        self.prepare_delivery(event)()

    def prepare_delivery(self, event: TaskEvent) -> Callable[[], None]:
        """Freeze the event and subscriptions before a notification is queued."""
        return self._prepare_delivery(event)[0]

    def _prepare_delivery(
        self, event: TaskEvent
    ) -> tuple[Callable[[], None], TaskEvent]:
        with self._lock:
            listeners = tuple(self._listeners.values())
        frozen = deepcopy(event)

        def deliver() -> None:
            for topic, listener in listeners:
                if topic in ("*", frozen.type):
                    try:
                        listener(deepcopy(frozen))
                    except Exception:
                        _log.warning("Event listener failed for event %s", frozen.id)

        return deliver, frozen
