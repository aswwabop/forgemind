# Trusted observer plugins

A Python host can count committed transitions without changing the controller,
CLI or database schema. Plugin discovery is off. An empty `PluginHost(bus)`
creates no workers or subscriptions. The host accepts Python factories directly
and never imports a name supplied by a task, HTTP request or model reply.

**Run only trusted Python.** Factories and callbacks have the privileges of the
host process. The event projection limits the data passed to a callback. It
cannot confine Python code. Registration grants no tool permissions, approvals
or sandbox time. Configure those separately under [tool policy](policy-tools.md).

## Try the terminal counter

From the checkout root, run the [offline example](../examples/terminal_counter.py).
It uses the mock gateway and an in-memory database.

```bash
python3 examples/terminal_counter.py
```

```text
task.cancelled 1
task.completed 1
PluginStats(delivered=2, dropped=0, errors=0)
```

Pass the **same bus** to the controller and the host. This example reads the
counter after the host has finished processing all accepted events.

```python
from forgemind.bootstrap import build_controller
from forgemind.events import EventBus
from forgemind.plugins import PluginHost, TerminalCounter

bus = EventBus()
counter = TerminalCounter()
controller = build_controller(event_bus=bus)
try:
    with PluginHost(bus, [(counter.descriptor, counter)], queue_size=32) as host:
        controller.run(controller.submit("design a buffer").id)
    print(counter.counts())  # {'task.completed': 1}
    print(host.stats()[counter.descriptor.plugin_id])
finally:
    controller.repo.close()
```

`TerminalCounter` counts each delivered completion, failure or cancellation.
It keeps totals in memory, including repeated deliveries of the same event.
Create a fresh counter for a fresh set of totals.

## Register a callback

Supply an iterable of `(descriptor, factory)` pairs at construction. The host
checks the entire batch before calling a factory. Each factory takes no arguments
and returns an `Observer(on_event, close=None)`. Both functions are synchronous.
The callback takes one snapshot. The optional cleanup function takes no arguments.

```python
from collections import Counter
from forgemind.plugins import Observer, PluginDescriptor, PluginHost

failures = Counter()
spec = PluginDescriptor("failure-counts", "1.0.0", 1, ("task.failed",))

def make_observer():
    def record(event):
        failures[event.reason_code] += 1
    return Observer(record)

# Use [(spec, make_observer)] as the second argument to PluginHost above.
```

| Descriptor field | Accepted value |
| --- | --- |
| `plugin_id` | Unique within a host, case-sensitive, 1–128 ASCII letters, digits, underscores, dots or hyphens. Start with a letter, digit or underscore. |
| `version` | Plugin release string with dot-separated numeric components, optionally followed by a prerelease and build label, e.g. `2.1.0-rc.2+build.1`. |
| `api_major` | Integer `1` for this observer contract, independent of the plugin release. |
| `event_types` | Nonempty tuple of distinct exact transition types. Wildcards, custom topics and tool capabilities are rejected. |

Supported types are `task.assigned`, `task.running`, `task.submitted`,
`task.reviewing`, `task.summarizing`, `task.completed`, `task.failed` and
`task.cancelled`. A newly submitted task has no transition yet.

Invalid descriptors and duplicate IDs raise `ValueError`. If initialization
fails, the host removes partial subscriptions, stops workers and closes already
returned observers. Ordinary startup failures raise a generic `RuntimeError`.
A factory that fails before returning owns cleanup of its partial resources.

## Delivery and shutdown

The engine commits a transition before notifying the bus. The bus listener
queues only the frozen `EventSnapshot` used in [read history](sdk.md). It
contains the event `id`, `type`, Unix timestamp `created_at` and `reason_code`.
Failed tasks use the journal's exact failure mapping, with `unknown` for
unrecognized reasons. Other events have `None`. Task IDs, actors, prompts,
raw payloads, drafts and feedback are excluded. Keep event IDs opaque and
free of personal data if publishing your own events.

Each observer has a worker thread and a FIFO queue. `queue_size` is a positive
integer, default 64, for waiting snapshots per observer. One additional callback
can be running. The publisher never waits for queue space or calls plugin code.
A full queue drops the incoming notification for that observer. Different tasks
can interleave. A failed callback leaves other observers and later events running.

`host.stats()` maps plugin IDs to immutable counts. `delivered` counts successful
callbacks. `dropped` counts overflow and invalid event metadata. `errors` counts
callback and cleanup exceptions. The host discards exception text. Each snapshot
covers one observer and excludes any callback still in progress.

Call `shutdown()` or use the context manager. Shutdown unsubscribes, drains
accepted events and calls each cleanup once. Repeated calls are safe. By
default the host waits for workers to finish, so bound any I/O in callbacks
and cleanup. To limit the wait, use `shutdown(timeout=2.0)` with a timeout in
seconds. It returns `True` when all workers have finished. A timeout or a
shutdown request from a callback returns `False`. The workers continue draining
and you can call `shutdown()` again. Python cannot force a stuck callback to stop.

To disable plugins on restart, omit the host or pass an empty batch.

## Recover missed events

Delivery is best effort. Queues and counters disappear on process exit.
There is no automatic retry, replay or deduplication. When a count matters,
keep the task IDs in the host and reconcile against the committed journal.
For each known task, page through `ReadService(repo).get_events(task_id)` using
`next_cursor` or iterate `Client.iter_events(task_id)`. Filter to the declared
types and match by **event ID**. A timestamp can repeat or move backwards.
Apply each ID once across live delivery and history, or rebuild totals from
history after the run. Repeat the read if the task advances during pagination.
