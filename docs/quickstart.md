# From a prompt to a reviewed result

Run each block from the repository root in a POSIX shell with Python 3.10+
and the standard `sqlite3` module. The examples work offline. Each shell
command sets its own import path or uses the demo's built-in path setup.

## 1. Run a single task

```bash
PYTHONPATH=src python3 -m forgemind --help
PYTHONPATH=src python3 -m forgemind --db :memory: "design a cache layer"
```

The second command prints one JSON object. With the default mock, check
these fields before switching to your own prompt.

| Field | Expected value |
| --- | --- |
| `id` | A new 32-character hexadecimal UUID |
| `status` | `completed` |
| `expert` | `architect` because the prompt contains `design` |
| `result` | `Expert result for: design a cache layer` |
| `summary` | `Summary: task completed and approved by reviewer.` |
| `tokens` | `79` across worker, reviewer and summary |

For the same workflow in Python, run the [bundled demo](../examples/demo.py).
It prints `completed developer` and the summary on separate lines.

```bash
python3 examples/demo.py
```

## 2. Exercise a revision

A script supplies one reply per model call, including review and summary.
The second worker request carries the reviewer's full message. The earlier
draft remains in run history, while `task.result` contains the latest submission.

```bash
PYTHONPATH=src python3 - <<'PY'
from forgemind.bootstrap import build_controller
from forgemind.gateway import MockGateway

gateway = MockGateway([
    "Cache responses.", "REVISION: Include an expiry.",
    "Cache responses for 60 seconds.", "APPROVED", "Use a 60-second TTL.",
])
ctl = build_controller(gateway=gateway, max_revisions=1)
task = ctl.run(ctl.submit("design a cache layer").id)
assert (task.status.value, task.attempts, task.revisions) == ("completed", 2, 1)
assert gateway.calls[2].prompt.endswith("REVISION: Include an expiry.")
assert task.result == "Cache responses for 60 seconds."
print(task.summary)
print([event["type"] for event in ctl.repo.events(task.id)])
ctl.repo.close()
PY
```

Look for a second `task.assigned` immediately after the first `task.reviewing`.
A reassignment after `task.running` instead indicates a worker retry.

## 3. Diagnose a failure after reopening the database

The CLI omits failure reasons. To keep history, choose a writable file with
`--db` or `db_path` and save the task ID. This example uses a temporary file
and deliberately disables revisions. It reads the failure back through a
second repository before the temporary directory is removed.

```bash
PYTHONPATH=src python3 - <<'PY'
from pathlib import Path
from tempfile import TemporaryDirectory
from forgemind.bootstrap import build_controller
from forgemind.gateway import MockGateway
from forgemind.storage import SqliteTaskRepository

with TemporaryDirectory() as folder:
    path = Path(folder) / "history.db"
    ctl = build_controller(db_path=path, max_revisions=0,
                           gateway=MockGateway(["Draft", "REVISION: Add tests"]))
    task_id = ctl.submit("implement a rate limiter").id
    ctl.run(task_id)
    ctl.repo.close()
    history = SqliteTaskRepository(path)
    assert history.get(task_id).status.value == "failed"
    last = history.events(task_id)[-1]
    assert last["payload"]["reason"] == "revision budget exhausted"
    print(last)
    history.close()
PY
```

## Troubleshooting

- **Module import fails.** Check the current directory contains `src/forgemind`
  and keep `PYTHONPATH=src` on the command line.
- **CLI exits with 2.** Check the prompt and options. Quote multiword prompts.
  For a prompt starting with a dash, put `--` before the prompt.
- **CLI exits with 1 and prints JSON.** Check the last event. A failed task can
  still have a draft. A gateway error identifies the stage where the request
  failed. Check credentials, endpoint, model name and response shape against
  [configuration](configuration.md).
- **History is missing.** Check the path relative to the process working
  directory. Each `:memory:` connection has its own database. Use `get` to
  inspect an existing task. Calling `run` again on a finished task raises
  `InvalidTransition`.
