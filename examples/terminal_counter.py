"""Count committed terminal transitions in an offline, in-memory run."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from forgemind.bootstrap import build_controller
from forgemind.core.models import TaskStatus
from forgemind.events import EventBus
from forgemind.plugins import PluginHost, TerminalCounter


def main() -> None:
    bus = EventBus()
    counter = TerminalCounter()
    controller = build_controller(event_bus=bus)
    try:
        with PluginHost(bus, [(counter.descriptor, counter)]) as host:
            controller.run(controller.submit("design a buffer").id)
            pending = controller.submit("test the buffer")
            controller.engine.transition(pending.id, TaskStatus.CANCELLED)
        # Context exit drains accepted notifications before we read the totals.
        for topic, total in sorted(counter.counts().items()):
            print(topic, total)
        print(host.stats()[counter.descriptor.plugin_id])
    finally:
        controller.repo.close()


if __name__ == "__main__":
    main()
