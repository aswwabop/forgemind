# Python read SDK

Use `forgemind.client.Client` to inspect a known task or graph and read its
recorded events. The SDK uses Python 3.10+ and the standard library. Importing
it starts no service, opens no database and makes no model calls.

## Try two pages offline

Run the [example](../examples/read_client.py) from the checkout. It injects
synthetic JSON responses for all three reads and needs no credentials.

```bash
python3 examples/read_client.py
```

```text
demo/雪 plan running 2
e1 task.assigned
e2 task.running
```

## Read from a local service

Start with a host running [ConsoleServer](../src/forgemind/service.py) on
`127.0.0.1:8765` and a process environment containing its
`FORGEMIND_OPERATOR_TOKEN`. Keep the token out of source files, URLs and logs.
Replace the synthetic graph ID below with one the host has saved.

```python
from forgemind.client import Client

client = Client(timeout=2.0)
graph = client.get_graph("demo/雪")
for node in graph.nodes:
    snapshot = node.task
    latest = client.get_task(snapshot.id)
    print(snapshot.version, latest.version, latest.status)
    for event in client.iter_events(snapshot.id):
        print(event.type, event.created_at, event.reason_code)
```

`Client()` constructs a `LocalTransport` that reads the operator token once.
For a different port or environment variable, pass
`Client(LocalTransport(port=9000, token_env="MY_OPERATOR_TOKEN"), timeout=2)`
with `LocalTransport` imported from `forgemind.client`. It connects directly to
loopback, sends the token in the authorization header, follows no redirects
and closes each connection. Pass raw IDs, including Unicode and slashes.
The client encodes the task path segment and the graph query separately.
Treat returned names and IDs as operator data. Render them as text and avoid
logging request targets.

## Snapshots and history

All values use the frozen [read model](../src/forgemind/readmodel.py).

| Method | Result |
| --- | --- |
| `get_task(task_id)` | A `TaskSnapshot` with status, version, expert, attempts, revisions, token counts and timers. Absent timers are `None`. |
| `get_graph(graph_id)` | A `GraphSnapshot` with a tuple of nodes. Each node has a name, parent names and a task from that same graph read. A later task read may be newer. |
| `iter_events(task_id, page_size=50)` | An iterator of `EventSnapshot` values with ID, type, Unix timestamp and optional reason code. Page sizes range from 1 through 200. |

Iteration starts on the first `next()`. The client validates one complete page
before yielding its events in insertion order. It requests the next page only
when needed, stops at a null cursor and remembers previous cursors to detect
cycles. A live journal can change between pages. If iteration fails, events
already yielded remain valid. Start a fresh iterator to refresh history and
use event IDs to reconcile duplicates.

The `/v1/` route selects the API major. The service sends bare JSON objects.
If a response also declares `api_major`, it must be the integer `1`. An optional
`api_version` can be `1` or a v1 string such as `"1.2"` or `"v1"`. The task's
`version` and the event page's `task_version` count changes to the task.
Every projected field must be present, including nullable fields such as
`next_cursor`. The SDK ignores additional fields and preserves unknown status
strings for display. Treat their completion state as unknown.

## Errors and retries

Catch `ClientError` or one of its subclasses from `forgemind.client`. Each
provides a fixed `code` and an optional HTTP `status`. The client discards HTTP
error bodies and never retries automatically.

| Condition | Exception | Caller action |
| --- | --- | --- |
| 400, 413 or invalid argument | `InputError` | Check the ID, timeout, size or page limit. |
| 401, 403 or missing operator credential | `AuthorizationError` | Stop and check local access configuration. |
| 404 | `NotFoundError` | Check the resource ID. |
| 409 | `StaleCursorError` | Refresh history from the beginning. |
| 408, 503, timeout or connection failure | `UnavailableError` | Decide whether and when to retry. A timeout has code `timeout`. |
| Invalid JSON, incompatible version, unexpected status or cursor cycle | `ProtocolError` | Stop and check the service contract. |

## Inject a transport

Pass a callable as `Client(transport=fetch, timeout=2.0)`. The SDK calls
`fetch(target, timeout=seconds)` once per GET. The target starts with `/v1/`
and includes the encoded query. Return an `(int, bytes)` pair containing the
HTTP status and UTF-8 JSON body. The success body limit is 2 MiB. Raise
`TimeoutError` on timeout or `OSError` on a connection failure. An injected
transport handles its own credentials and timeout enforcement.

The default timeout is five seconds. Each page gets the same positive timeout.
For loopback HTTP it applies to blocking socket operations, so a full history
read can take longer than this value.
