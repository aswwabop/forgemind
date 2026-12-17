"""Terminal-counter example plugin (runner protocol, standalone).

This module intentionally imports nothing from the host package: the
subprocess runner loads it from the catalog payload with only the
standard library available. The factory :func:`build` returns an
object implementing the runner lifecycle -- ``initialize``/``start``/
``on_event``/``health``/``drain``/``stop``/``close``. Events are the
redacted four-field projection (``id``, ``type``, ``created_at``,
``reason_code``); there is no task payload to read, and counts live
only in this process's memory (no state capability is requested).
"""

from collections import Counter
from threading import Lock

TERMINAL_EVENT_TYPES = ("task.completed", "task.failed", "task.cancelled")


class TerminalCounterPlugin:
    """Count delivered terminal transitions by type."""

    def __init__(self):
        self._counts = Counter()
        self._lock = Lock()
        self._closed = False

    # -- runner lifecycle ------------------------------------------------

    def initialize(self, context, config):
        # context/config are plain JSON data from the host. This
        # plugin declares no config schema, so config is empty.
        self._plugin_id = context.get("plugin_id")

    def start(self):
        pass

    def on_event(self, event):
        # Attribute access is the runner protocol; subscript access
        # (event["type"]) works too. Unknown types are ignored rather
        # than raising, so a future host event cannot crash counting.
        event_type = event.type
        if event_type in TERMINAL_EVENT_TYPES:
            with self._lock:
                self._counts[event_type] += 1

    def health(self):
        # The runner discards this payload; it is returned only so
        # in-process tests and future brokers can observe the counts.
        return {"counts": self.counts(), "closed": self._closed}

    def drain(self, deadline_seconds):
        pass

    def stop(self, reason):
        pass

    def close(self):
        self._closed = True

    # -- inspection --------------------------------------------------------

    def counts(self):
        with self._lock:
            return dict(self._counts)


def build():
    """Runner-protocol factory named by forgemind-plugin.json."""
    return TerminalCounterPlugin()
