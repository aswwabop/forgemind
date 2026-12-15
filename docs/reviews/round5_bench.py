"""Offline Round 5 benchmarks. Run with the selected src directory on PYTHONPATH."""

import io
import json
import platform
import sqlite3
from collections.abc import Callable
from statistics import median
from timeit import repeat
from unittest.mock import patch

from forgemind.bootstrap import build_controller
from forgemind.core.models import ModelRequest, TaskStatus
from forgemind.gateway import MockGateway, OpenAICompatGateway
from forgemind.runtime import ExpertRegistry


def measure(name: str, operation: Callable[[], object], count: int) -> None:
    samples = repeat(operation, number=count, repeat=7)
    print(f"{name}: {median(samples) * 1e6 / count:.2f} us/op")


def main() -> None:
    print(platform.python_version(), sqlite3.sqlite_version)
    ctl = build_controller()
    db = ctl.repo._conn
    statements: list[str] = []
    db.set_trace_callback(statements.append)
    task = ctl.run(ctl.submit("fix code").id)
    db.set_trace_callback(None)
    print("task reads", sum(s.startswith("SELECT") for s in statements))
    measure("approval", lambda: ctl.run(ctl.submit("fix code").id), 500)
    measure(
        "create and assign",
        lambda: ctl.engine.transition(ctl.submit("fix code").id, TaskStatus.ASSIGNED),
        1000,
    )
    print("events", db.execute("SELECT count(*) FROM task_events").fetchone()[0])
    measure("history", lambda: ctl.repo.events(task.id), 100)
    db.close()
    measure("default registry", ExpertRegistry, 2000)
    request = ModelRequest("mock", "worker", "fix code")

    def drain() -> None:
        gateway = MockGateway(["draft"] * 20000)
        for _ in range(20000):
            gateway.generate(request)

    measure("script batch", drain, 1)
    gateway = OpenAICompatGateway("https://fixture.invalid", "fixture")
    raw = json.dumps(
        dict(
            output=[dict(content=[dict(type="output_text", text="x" * 262144)])],
            usage=dict(input_tokens=1, output_tokens=2),
        )
    ).encode()
    with patch("urllib.request.urlopen", lambda req, timeout: io.BytesIO(raw)):
        measure("HTTP fixture", lambda: gateway.generate(request), 150)


if __name__ == "__main__":
    main()
