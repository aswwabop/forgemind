"""Opt-in Python execution for ToolGateway. Local execution requires trusted code."""

import json
import os
import re
import signal
import subprocess
import sys
import tempfile
from collections import deque
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime, timezone
from http.client import HTTPException, HTTPSConnection
from threading import Lock
from typing import Protocol

from .tools import ToolCall

_MAX_BYTES = 65536
_API = "api.e2b.app"


class SandboxError(RuntimeError):
    """Execution failed or was refused."""


class SandboxUnavailable(SandboxError):
    """No configured provider can start this job."""


def _validate_timeout(timeout: int) -> None:
    if type(timeout) is not int or not 1 <= timeout <= 60:
        raise ValueError("timeout must be 1 to 60 seconds")


def _validate_code(code: str) -> None:
    if type(code) is not str or not code.strip() or len(code.encode()) > _MAX_BYTES:
        raise ValueError("expected 1 to 65536 bytes of Python source")


class SandboxProvider(Protocol):
    name: str

    def available(self) -> bool: ...

    def run(self, code: str, *, timeout: int) -> str: ...


# Apply limits after spawning. preexec_fn is unsafe in threaded controllers.
_BOOTSTRAP = """
import resource, sys
for kind, limit in (
    (resource.RLIMIT_CPU, int(sys.argv[1])),
    (resource.RLIMIT_AS, 256 * 1024 * 1024),
    (resource.RLIMIT_FSIZE, int(sys.argv[2]) + 1),
    (resource.RLIMIT_NOFILE, 32),
    (resource.RLIMIT_CORE, 0),
):
    resource.setrlimit(kind, (limit, limit))
exec(compile(sys.stdin.buffer.read(), '<sandbox>', 'exec'), {'__name__': '__main__'})
"""


class LocalSandbox:
    """Resource-limited Linux subprocess. Shares host filesystem and network."""

    name = "local"

    def available(self) -> bool:
        return sys.platform == "linux"

    def run(self, code: str, *, timeout: int = 10) -> str:
        _validate_timeout(timeout)
        _validate_code(code)
        if not self.available():
            raise SandboxUnavailable("requires Linux")
        with tempfile.TemporaryDirectory() as cwd, tempfile.TemporaryFile() as output:
            process = subprocess.Popen(
                [
                    sys.executable,
                    "-I",
                    "-S",
                    "-c",
                    _BOOTSTRAP,
                    str(timeout),
                    str(_MAX_BYTES),
                ],
                cwd=cwd,
                env={"HOME": cwd, "TMPDIR": cwd},
                start_new_session=True,
                stdin=subprocess.PIPE,
                stdout=output,
                stderr=subprocess.STDOUT,
            )
            try:
                process.communicate(code.encode(), timeout=timeout)
            except subprocess.TimeoutExpired:
                raise TimeoutError("local timeout") from None
            finally:
                with suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGKILL)
                process.wait()
                process.stdin.close()
            output.seek(0)
            data = output.read(_MAX_BYTES + 1)
            if process.returncode or len(data) > _MAX_BYTES:
                raise SandboxError("local execution failed or exceeded limits")
            return data.decode(errors="replace")


class DaytonaSandbox:
    name = "daytona"

    def available(self) -> bool:
        return False

    def run(self, code: str, *, timeout: int = 10) -> str:
        raise SandboxUnavailable("Daytona is not implemented")


def _request(host, method, path, headers, payload, timeout) -> bytes:
    # Direct TLS connection. Never follow redirects with credentials.
    conn = HTTPSConnection(host, timeout=timeout)
    try:
        body = None if payload is None else json.dumps(payload).encode()
        conn.request(
            method, path, body, {**headers, "Content-Type": "application/json"}
        )
        with conn.getresponse() as response:
            if not 200 <= response.status < 300:
                raise SandboxError("provider refused request")
            expected = response.length
            data = response.read(_MAX_BYTES + 1)
            if len(data) > _MAX_BYTES:
                raise SandboxError("response too large")
            if expected is not None and len(data) != expected:
                raise SandboxError("incomplete response")
            return data
    finally:
        conn.close()


def _interpret(data: bytes) -> str:
    output = []
    seen = False
    for line in data.splitlines():
        if not line.strip():
            continue
        event = json.loads(line)
        kind = event["type"]
        if kind in ("stdout", "stderr", "result"):
            output.append(event["text"])
        elif kind != "number_of_executions":
            raise SandboxError("interpreter error")
        seen = True
    if not seen:
        raise SandboxError("empty interpreter response")
    return "".join(output)


class E2BSandbox:
    name = "e2b"

    def available(self) -> bool:
        return bool(os.getenv("E2B_API_KEY", "").strip())

    def run(self, code: str, *, timeout: int = 10) -> str:
        _validate_timeout(timeout)
        _validate_code(code)
        key = os.getenv("E2B_API_KEY", "").strip()
        if not key:
            raise SandboxUnavailable("missing E2B_API_KEY")
        try:
            return self._execute(code, timeout, {"X-API-Key": key})
        except TimeoutError:
            raise TimeoutError("E2B timeout") from None
        except (
            OSError,
            HTTPException,
            SandboxError,
            ValueError,
            TypeError,
            KeyError,
            AttributeError,
            RecursionError,
        ):
            # Transport exceptions may include sensitive headers or response text.
            raise SandboxError("E2B execution or cleanup failed") from None

    def _execute(self, code: str, timeout: int, auth: dict[str, str]) -> str:
        created = json.loads(
            _request(
                _API,
                "POST",
                "/sandboxes",
                auth,
                {
                    "templateID": "code-interpreter-v1",
                    "timeout": timeout,
                    "secure": True,
                    "allow_internet_access": False,
                    "network": {"allowPublicTraffic": False},
                },
                timeout,
            )
        )
        sid = created["sandboxID"]
        if not re.fullmatch(r"[a-zA-Z0-9-]{1,128}", sid):
            raise SandboxError("invalid sandbox ID")
        try:
            domain = created.get("domain") or "e2b.app"
            if domain not in ("e2b.app", "e2b.dev", "e2b.pro"):
                raise SandboxError("unsupported domain")
            headers = {
                "E2b-Sandbox-Id": sid,
                "E2b-Sandbox-Port": "49999",
                "X-Access-Token": created["envdAccessToken"],
                "E2B-Traffic-Access-Token": created["trafficAccessToken"],
            }
            if not all(type(v) is str and v.strip() for v in headers.values()):
                raise SandboxError("missing sandbox credentials")
            return _interpret(
                _request(
                    f"sandbox.{domain}",
                    "POST",
                    "/execute",
                    headers,
                    {"code": code, "language": "python"},
                    timeout,
                )
            )
        finally:
            _request(_API, "DELETE", f"/sandboxes/{sid}", auth, None, min(timeout, 5))


@dataclass(frozen=True, slots=True)
class SandboxAudit:
    timestamp: datetime
    call_id: str
    provider: str
    outcome: str
    charged_seconds: int = 0


class SandboxRouter:
    """One shared reservation pool for a host-defined ordered provider list."""

    def __init__(
        self,
        providers: tuple[SandboxProvider, ...] | None = None,
        *,
        timeout: int = 10,
        budget_seconds: int = 0,
    ):
        _validate_timeout(timeout)
        if type(budget_seconds) is not int or budget_seconds < 0:
            raise ValueError("expected nonnegative integer budget")
        self._providers = (
            (E2BSandbox(), DaytonaSandbox()) if providers is None else tuple(providers)
        )
        if not self._providers:
            raise ValueError("expected at least one provider")
        self._timeout = timeout
        self._remaining = budget_seconds
        self._lock = Lock()
        self._audit: deque[SandboxAudit] = deque(maxlen=4096)

    def audit_log(self) -> tuple[SandboxAudit, ...]:
        with self._lock:
            return tuple(self._audit)

    def execute(self, call: ToolCall) -> str:
        def record(provider: str, outcome: str, charge: int = 0) -> None:
            self._audit.append(
                SandboxAudit(
                    datetime.now(timezone.utc), call.call_id, provider, outcome, charge
                )
            )

        try:
            args = json.loads(call.arguments_json)
            if (
                call.tool.name != "python"
                or type(args) is not dict
                or args.keys() != {"code"}
            ):
                raise ValueError
            code = args["code"]
            _validate_code(code)
        except (TypeError, ValueError, RecursionError):
            with self._lock:
                record("-", "invalid_request")
            raise SandboxError("invalid python request") from None

        for provider in self._providers:
            if provider.available():
                break
            with self._lock:
                record(provider.name, "unavailable")
        else:
            raise SandboxUnavailable("no available provider")

        with self._lock:
            if self._remaining < self._timeout:
                record(provider.name, "budget_exceeded")
                raise SandboxError("sandbox budget exceeded")
            self._remaining -= self._timeout
            record(provider.name, "started", self._timeout)

        outcome = "failed"
        try:
            result = provider.run(code, timeout=self._timeout)
            if type(result) is not str or len(result.encode()) > _MAX_BYTES:
                raise SandboxError("invalid output")
            outcome = "succeeded"
            return result
        except TimeoutError:
            outcome = "timeout"
            raise
        finally:
            with self._lock:
                record(provider.name, outcome)
