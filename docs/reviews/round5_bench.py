"""Offline Round 5 benchmarks. Run with the selected src directory on PYTHONPATH."""

import http.client
import io
import json
import platform
import socket
import sqlite3
from collections.abc import Callable
from statistics import median
from timeit import repeat
from unittest.mock import patch

from forgemind.bootstrap import build_controller
from forgemind.core.models import ModelRequest, TaskStatus
from forgemind.gateway import MockGateway, OpenAICompatGateway
from forgemind.gateway.openai_compat import MAX_RESPONSE_BYTES
from forgemind.runtime import ExpertRegistry


REPEATS = 7


def measure(name: str, operation: Callable[[], object], count: int) -> None:
    samples = repeat(operation, number=count, repeat=REPEATS)
    print(f"{name}: {median(samples) * 1e6 / count:.2f} us/op")


def measure_http_fixture(request: ModelRequest) -> dict[str, int]:
    gateway = OpenAICompatGateway("https://fixture.invalid", "fixture")
    raw = json.dumps(
        dict(
            output=[dict(content=[dict(type="output_text", text="x" * 262144)])],
            usage=dict(input_tokens=1, output_tokens=2),
        )
    ).encode()
    calls = dict(open=0, read=0, close=0, network=0)

    class Response:
        def __init__(self) -> None:
            self.stream = io.BytesIO(raw)
            self.closed = False

        def __enter__(self):
            return self

        def __exit__(self, *_):
            self.close()

        def read(self, size: int) -> bytes:
            calls["read"] += 1
            if size != MAX_RESPONSE_BYTES + 1:
                raise RuntimeError("HTTP fixture requires a bounded MAX+1 read")
            return self.stream.read(size)

        def close(self) -> None:
            if not self.closed:
                self.stream.close()
                self.closed = True
                calls["close"] += 1

    class Opener:
        def open(self, req, timeout):
            calls["open"] += 1
            if req.full_url != "https://fixture.invalid/responses":
                raise RuntimeError("HTTP fixture received unexpected URL")
            if req.get_method() != "POST":
                raise RuntimeError("HTTP fixture requires POST")
            if req.get_header("Authorization") != "Bearer fixture":
                raise RuntimeError("HTTP fixture requires synthetic Authorization")
            return Response()

    def reject_network(*args, **kwargs):
        calls["network"] += 1
        raise RuntimeError("HTTP fixture attempted real network access")

    number = 150
    try:
        with (
            patch("urllib.request.build_opener", return_value=Opener()),
            # HTTPSConnection delegates to HTTPConnection before TLS or proxy CONNECT.
            patch.object(http.client.HTTPConnection, "connect", reject_network),
            patch.object(socket, "create_connection", reject_network),
            patch.object(socket, "getaddrinfo", reject_network),
            # urllib also has legacy/proxy hostname resolution paths.
            patch.object(socket, "gethostbyname", reject_network),
            patch.object(socket, "gethostbyname_ex", reject_network),
            patch.object(socket.socket, "connect", reject_network),
            patch.object(socket.socket, "connect_ex", reject_network),
        ):
            measure("HTTP fixture", lambda: gateway.generate(request), number)
    except Exception:
        print("HTTP fixture failed calls:", " ".join(f"{name}={count}" for name, count in calls.items()))
        raise
    expected = dict(
        open=REPEATS * number, read=REPEATS * number, close=REPEATS * number, network=0
    )
    if calls != expected:
        raise RuntimeError(f"HTTP fixture call counts differ: {calls!r}, expected {expected!r}")
    print("HTTP fixture calls:", " ".join(f"{name}={count}" for name, count in calls.items()))
    return calls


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
    measure_http_fixture(request)


if __name__ == "__main__":
    main()
