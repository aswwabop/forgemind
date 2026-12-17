"""Phase 9-C: subprocess plugin runner (fault isolation only).

This runner executes a catalog-verified observer plugin in a child
Python process so that a hung or crashing plugin can be killed without
taking the host down. It is **not** malicious-code isolation and not a
container: the child shares the host filesystem, network, and kernel,
runs as the same user, and can read anything that user can read. The
only boundaries are a cleaned environment, a fresh working directory,
best-effort rlimits, bounded protocol frames, deadlines, and
process-group termination. Plugins whose manifest isolation minimum
is ``container`` are refused here and run only through the gated
bubblewrap backend in ``plugin_container`` (Phase 10.9); microVM is
still not released. This runner never downgrades a stronger minimum.

Entry point: :meth:`SubprocessPluginRunner.from_catalog` is the only
way to construct a runner. There is deliberately no arbitrary
module-path API. The plugin must be ``enabled`` in the catalog,
``catalog.verify()`` re-checks artifact/payload digests immediately
before launch (mismatch quarantines in the catalog), disabled or
quarantined plugins are refused, a manifest whose isolation minimum
is above ``subprocess`` (or that does not list ``subprocess`` as
supported) is refused, and non-empty required capabilities are
refused because there is no broker to enforce them. Digest
verification binds the bytes at verify time; a same-user writer who
mutates the read-only payload between verify and import is outside
this layer's threat model (documented TOCTOU residual).

Protocol v1: bounded JSON-lines over a dedicated socketpair fd (the
child's stdin/stdout/stderr are DEVNULL, so plugin prints cannot
corrupt frames). Ops: initialize/start/on_event/health/drain/stop.
Events are the redacted four-field projection (id, type, created_at,
reason_code). Acks carry exactly {v, delivery_id, op, status, code}
with fixed codes; plugin return values and health payloads are
discarded in the child and never reach the host. No pickle anywhere.

Delivery is serial through one worker thread and a bounded queue;
overflow drops with a counter (best-effort observer semantics). Each
event has a deadline covering the whole write+read; timeout, bad
frame, or child exit kills the whole process group, counts a crash,
fails queued/in-flight deliveries, and never restarts or replays.
"""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path

from .events import failure_code
from .plugin_catalog import CatalogError, PluginCatalog
from .plugin_manifest import ISOLATION_LEVELS, canonical_json_bytes
from .plugins import EVENT_TYPES

__all__ = [
    "PROTOCOL_VERSION",
    "DeliveryOutcome",
    "PluginEvent",
    "RunnerError",
    "RunnerHealth",
    "RunnerLimits",
    "RunnerStats",
    "SubprocessPluginRunner",
]

PROTOCOL_VERSION = 1
_LEVEL = "subprocess"
_RANK = {name: rank for rank, name in enumerate(ISOLATION_LEVELS)}
_REASON_CODE_RE = re.compile(r"[a-z][a-z0-9_]{0,63}")
_ACK_CODES = frozenset({"ok", "plugin_error", "invalid_request", "limit_failed"})
_OPS = frozenset({"initialize", "start", "on_event", "health", "drain", "stop"})


class RunnerError(RuntimeError):
    """Runner refused or failed; ``code`` is a fixed error code.

    Codes: not_found, not_enabled, quarantined, digest_mismatch (and
    other catalog codes passed through), capability_unavailable,
    isolation_unsupported, invalid_config, invalid_event,
    invalid_limits, already_started, not_started, startup_failed,
    plugin_error, protocol_error, timeout, child_exited, io_error.
    The container subclass (``plugin_container``) additionally
    surfaces gate codes (conformance_report_missing, report_expired,
    runner_digest_mismatch, level_not_released, limits_mismatch,
    capability_not_declared, audit_unavailable, revoked, ...) with
    the same fixed-code contract.
    """

    def __init__(self, message: str, *, code: str,
                 reasons: tuple = ()) -> None:
        super().__init__(message)
        self.code = code
        # Fixed sub-reason codes when wrapping a gate/policy refusal;
        # empty for this runner's own refusals.
        self.reasons = tuple(reasons)


def _check_timeout(value: object, what: str, high: float = 300.0) -> float:
    if type(value) not in (int, float) or not math.isfinite(value) \
            or not 0 < value <= high:
        raise RunnerError(f"{what} must be a finite number in (0, {high}]",
                          code="invalid_limits")
    return float(value)


@dataclass(frozen=True, slots=True)
class RunnerLimits:
    queue_capacity: int = 64
    startup_timeout: float = 5.0
    event_timeout: float = 5.0
    control_timeout: float = 2.0
    shutdown_timeout: float = 5.0
    max_frame_bytes: int = 32 * 1024

    def __post_init__(self) -> None:
        if type(self.queue_capacity) is not int \
                or not 1 <= self.queue_capacity <= 100_000:
            raise RunnerError("queue_capacity out of range", code="invalid_limits")
        for name in ("startup_timeout", "event_timeout", "control_timeout",
                     "shutdown_timeout"):
            object.__setattr__(self, name, _check_timeout(getattr(self, name), name))
        if type(self.max_frame_bytes) is not int \
                or not 1024 <= self.max_frame_bytes <= 1024 * 1024:
            raise RunnerError("max_frame_bytes out of range", code="invalid_limits")


@dataclass(frozen=True, slots=True)
class PluginEvent:
    """The redacted event projection sent to plugins: exactly 4 fields."""

    id: str
    type: str
    created_at: float
    reason_code: str | None = None

    def __post_init__(self) -> None:
        if type(self.id) is not str or not self.id.strip() \
                or "\x00" in self.id or len(self.id) > 512:
            raise RunnerError("invalid event id", code="invalid_event")
        try:
            self.id.encode("utf-8")
        except UnicodeEncodeError:
            raise RunnerError("invalid event id", code="invalid_event") from None
        if type(self.type) is not str or self.type not in EVENT_TYPES:
            raise RunnerError("unsupported event type", code="invalid_event")
        if type(self.created_at) not in (int, float) \
                or not math.isfinite(self.created_at):
            raise RunnerError("invalid event timestamp", code="invalid_event")
        object.__setattr__(self, "created_at", float(self.created_at))
        if self.reason_code is not None and (
            type(self.reason_code) is not str
            or not _REASON_CODE_RE.fullmatch(self.reason_code)
        ):
            raise RunnerError("invalid reason code", code="invalid_event")

    @classmethod
    def from_task_event(cls, event) -> "PluginEvent":
        """Project a host TaskEvent; payload never leaves the host."""
        reason = failure_code(event.payload) if event.type == "task.failed" else None
        return cls(id=event.id, type=event.type,
                   created_at=event.created_at, reason_code=reason)

    @classmethod
    def from_snapshot(cls, snapshot) -> "PluginEvent":
        return cls(id=snapshot.id, type=snapshot.type,
                   created_at=snapshot.created_at,
                   reason_code=snapshot.reason_code)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "type": self.type,
            "created_at": self.created_at,
            "reason_code": self.reason_code,
        }


@dataclass(frozen=True, slots=True)
class DeliveryOutcome:
    status: str  # delivered | plugin_error | dropped | failed
    code: str
    delivery_id: int | None = None


@dataclass(frozen=True, slots=True)
class RunnerStats:
    delivered: int = 0
    dropped_overflow: int = 0
    dropped_not_ready: int = 0
    dropped_not_subscribed: int = 0
    dropped_revoked: int = 0
    plugin_errors: int = 0
    protocol_errors: int = 0
    timeouts: int = 0
    crashes: int = 0
    failed: int = 0


@dataclass(frozen=True, slots=True)
class RunnerHealth:
    state: str
    child_alive: bool
    stats: RunnerStats
    last_error_code: str | None = None


def _strict_loads(line: bytes) -> object:
    def no_dupes(pairs):
        obj = {}
        for key, value in pairs:
            if key in obj:
                raise ValueError("duplicate key")
            obj[key] = value
        return obj

    def no_constant(name):
        raise ValueError("non-finite constant")

    return json.loads(
        line.decode("utf-8"),
        object_pairs_hook=no_dupes,
        parse_constant=no_constant,
    )


# Child bootstrap. Stdlib only, no pickle. Reads protocol frames from
# the inherited socket fd given in argv[1]; plugin stdin/stdout/stderr
# are DEVNULL in the parent, so plugin prints cannot corrupt frames.
_BOOTSTRAP = r"""
import importlib
import json
import os
import socket
import sys

FD = int(sys.argv[1])
MAX_FRAME = int(sys.argv[2])
os.umask(0o077)
sock = socket.fromfd(FD, socket.AF_UNIX, socket.SOCK_STREAM)
reader = sock.makefile("rb")


def send(obj):
    line = json.dumps(obj, separators=(",", ":"), ensure_ascii=False)
    sock.sendall(line.encode("utf-8") + b"\n")


def ack(req, status, code):
    send({"v": 1, "delivery_id": req["delivery_id"], "op": req["op"],
          "status": status, "code": code})


def read_frame():
    line = reader.readline(MAX_FRAME + 2)
    if not line:
        return None
    if len(line) > MAX_FRAME + 1 or not line.endswith(b"\n"):
        os._exit(70)

    def no_dupes(pairs):
        obj = {}
        for key, value in pairs:
            if key in obj:
                raise ValueError("duplicate key")
            obj[key] = value
        return obj

    try:
        req = json.loads(line.decode("utf-8"), object_pairs_hook=no_dupes,
                         parse_constant=lambda name: (_ for _ in ()).throw(
                             ValueError("constant")))
    except Exception:
        os._exit(70)
    if type(req) is not dict:
        os._exit(70)
    return req


EXPECTED_KEYS = {
    "initialize": {"v", "delivery_id", "op", "plugin_id", "version",
                   "event_types", "plugin_dir", "entrypoint", "config",
                   "limits"},
    "start": {"v", "delivery_id", "op"},
    "on_event": {"v", "delivery_id", "op", "event"},
    "health": {"v", "delivery_id", "op"},
    "drain": {"v", "delivery_id", "op", "deadline_ms"},
    "stop": {"v", "delivery_id", "op", "reason"},
}


def valid(req, expected_op):
    return (
        set(req) == EXPECTED_KEYS.get(req.get("op"), set())
        and req.get("op") == expected_op
        and type(req.get("v")) is int and req["v"] == 1
        and type(req.get("delivery_id")) is int and req["delivery_id"] >= 1
    )


class Event:
    __slots__ = ("id", "type", "created_at", "reason_code")

    def __init__(self, data):
        self.id = data["id"]
        self.type = data["type"]
        self.created_at = data["created_at"]
        self.reason_code = data["reason_code"]

    def __getitem__(self, key):
        return getattr(self, key)


def apply_limits(limits):
    try:
        import resource
    except ImportError:
        return False
    plan = [
        (resource.RLIMIT_AS, int(limits["memory_mib"]) * 1024 * 1024),
        (resource.RLIMIT_FSIZE, int(limits["fsize_bytes"])),
        (resource.RLIMIT_NOFILE, int(limits["nofile"])),
        (resource.RLIMIT_CORE, 0),
    ]
    try:
        for kind, value in plan:
            resource.setrlimit(kind, (value, value))
    except (ValueError, OSError):
        return False
    return True


def main():
    req = read_frame()
    if req is None:
        return 0
    if not valid(req, "initialize"):
        return 70
    if not apply_limits(req["limits"]):
        ack(req, "error", "limit_failed")
        return 71
    sys.path.insert(0, req["plugin_dir"])
    module_name, _, factory_name = req["entrypoint"].partition(":")
    try:
        module = importlib.import_module(module_name)
        factory = getattr(module, factory_name)
        plugin = factory()
        lifecycle = any(
            callable(getattr(plugin, name, None))
            for name in ("initialize", "start", "health", "drain", "stop")
        )
        if not callable(getattr(plugin, "on_event", None)):
            raise TypeError("plugin has no on_event")
        if lifecycle and callable(getattr(plugin, "initialize", None)):
            context = {
                "plugin_id": req["plugin_id"],
                "version": req["version"],
                "event_types": list(req["event_types"]),
                "api": {"major": 2, "minor": 0},
                "isolation": "subprocess",
            }
            plugin.initialize(context, dict(req["config"]))
    except Exception:
        ack(req, "error", "plugin_error")
        return 72
    ack(req, "ok", "ok")
    closed = False
    while True:
        req = read_frame()
        if req is None:
            return 0
        op = req.get("op")
        if op not in EXPECTED_KEYS or op == "initialize" or not valid(req, op):
            return 70
        try:
            if op == "start":
                if lifecycle and callable(getattr(plugin, "start", None)):
                    plugin.start()
            elif op == "on_event":
                data = req["event"]
                if type(data) is not dict or set(data) != {
                        "id", "type", "created_at", "reason_code"}:
                    ack(req, "error", "invalid_request")
                    continue
                plugin.on_event(Event(data))
            elif op == "health":
                if lifecycle and callable(getattr(plugin, "health", None)):
                    plugin.health()  # return value discarded by design
            elif op == "drain":
                if lifecycle and callable(getattr(plugin, "drain", None)):
                    plugin.drain(max(0, int(req["deadline_ms"])) / 1000.0)
            elif op == "stop":
                try:
                    if lifecycle and callable(getattr(plugin, "stop", None)):
                        plugin.stop(str(req["reason"])[:64])
                    if not closed and callable(getattr(plugin, "close", None)):
                        closed = True
                        plugin.close()
                except Exception:
                    ack(req, "error", "plugin_error")
                    return 0
                ack(req, "ok", "ok")
                return 0
        except Exception:
            ack(req, "error", "plugin_error")
            continue
        ack(req, "ok", "ok")


if __name__ == "__main__":
    sys.exit(main())
"""


class _RpcFailure(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class _Item:
    __slots__ = ("op", "event", "done", "outcome", "deadline_ms", "reason")

    def __init__(self, op, event=None, deadline_ms=0, reason="shutdown"):
        self.op = op
        self.event = event
        self.done = threading.Event()
        self.outcome: DeliveryOutcome | None = None
        self.deadline_ms = deadline_ms
        self.reason = reason


_TOKEN = object()


def _validate_config(manifest, config) -> dict:
    provided = {} if config is None else config
    if type(provided) is not dict:
        raise RunnerError("config must be a dict", code="invalid_config")
    schema = dict(manifest.config_schema)
    unknown = set(provided) - set(schema)
    if unknown:
        raise RunnerError(f"unknown config keys {sorted(unknown)}",
                          code="invalid_config")
    result: dict = {}
    for name, field_spec in schema.items():
        if name in provided:
            value = provided[name]
        elif field_spec.has_default:
            value = field_spec.default
        else:
            raise RunnerError(f"missing required config {name!r}",
                              code="invalid_config")
        kind = field_spec.type
        if kind == "string" and (type(value) is not str or len(value) > 4096):
            raise RunnerError(f"config {name!r} must be a short string",
                              code="invalid_config")
        if kind == "number" and (
            type(value) not in (int, float)
            or (type(value) is float and not math.isfinite(value))
        ):
            raise RunnerError(f"config {name!r} must be a finite number",
                              code="invalid_config")
        if kind == "boolean" and type(value) is not bool:
            raise RunnerError(f"config {name!r} must be a boolean",
                              code="invalid_config")
        if kind == "enum" and canonical_json_bytes(value) not in {
            canonical_json_bytes(item) for item in field_spec.enum
        }:
            raise RunnerError(f"config {name!r} is not an enum value",
                              code="invalid_config")
        result[name] = value
    if len(canonical_json_bytes(result)) > 16 * 1024:
        raise RunnerError("config too large", code="invalid_config")
    return result


class SubprocessPluginRunner:
    """One catalog-verified plugin in one child process.

    Construct via :meth:`from_catalog`, then :meth:`start`. A runner
    is single-use: after failure or shutdown it never restarts and
    never replays deliveries; create a new runner to run again.
    """

    def __init__(self, token, *, manifest, payload_dir: Path, config: dict,
                 limits: RunnerLimits) -> None:
        if token is not _TOKEN:
            raise RunnerError(
                "construct via SubprocessPluginRunner.from_catalog()",
                code="invalid_config",
            )
        self._manifest = manifest
        self._payload_dir = payload_dir
        self._config = config
        self._limits = limits
        self._cond = threading.Condition()
        self._queue: deque[_Item] = deque()
        self._queued_events = 0
        self._inflight = 0
        self._state = "created"
        self._proc: subprocess.Popen | None = None
        self._sock: socket.socket | None = None
        self._tmpdir: str | None = None
        self._worker: threading.Thread | None = None
        self._next_delivery_id = 1
        self._recv_buffer = bytearray()
        self._last_error_code: str | None = None
        self._counts = {name: 0 for name in RunnerStats.__dataclass_fields__}

    # -- construction --------------------------------------------------

    @classmethod
    def from_catalog(cls, catalog: PluginCatalog, plugin_id: str, *,
                     config: dict | None = None,
                     limits: RunnerLimits | None = None,
                     host_minimum: str = "subprocess",
                     ) -> "SubprocessPluginRunner":
        """Validate catalog state and digests; does not start the child.

        Refuses unknown/disabled/quarantined plugins, isolation
        minimums this runner cannot meet, and required capabilities
        (no broker). ``catalog.verify`` re-checks digests and
        quarantines the entry on mismatch.
        """
        if not isinstance(catalog, PluginCatalog):
            raise RunnerError("catalog must be PluginCatalog",
                              code="invalid_config")
        if host_minimum not in _RANK:
            raise RunnerError("unknown host_minimum", code="invalid_config")
        if _RANK[host_minimum] > _RANK[_LEVEL]:
            raise RunnerError(
                f"host requires {host_minimum}; this runner is subprocess "
                "fault isolation only and will not downgrade",
                code="isolation_unsupported",
            )
        entry = catalog.get(plugin_id)
        if entry is None:
            raise RunnerError(f"unknown plugin {plugin_id!r}", code="not_found")
        if entry.status == "quarantined":
            raise RunnerError(f"plugin {plugin_id!r} is quarantined",
                              code="quarantined")
        if entry.status != "enabled":
            raise RunnerError(
                f"plugin {plugin_id!r} is {entry.status}, not enabled",
                code="not_enabled",
            )
        try:
            record = catalog.verify(plugin_id)
        except CatalogError as exc:
            raise RunnerError(str(exc), code=exc.code) from None
        manifest = record.manifest
        if manifest.capabilities.required:
            raise RunnerError(
                "required capabilities "
                f"{sorted(manifest.capabilities.required)} cannot be "
                "enforced without a broker; refusing to start",
                code="capability_unavailable",
            )
        if _RANK[manifest.isolation.minimum] > _RANK[_LEVEL] \
                or _LEVEL not in manifest.isolation.supported:
            raise RunnerError(
                f"plugin requires isolation {manifest.isolation.minimum} "
                f"(supported {list(manifest.isolation.supported)}); "
                "subprocess runner cannot satisfy it",
                code="isolation_unsupported",
            )
        payload_dir = record.artifact_path / "payload"
        if payload_dir.is_symlink() or not payload_dir.is_dir():
            raise RunnerError("verified payload directory is missing",
                              code="digest_mismatch")
        validated_config = _validate_config(manifest, config)
        return cls(
            _TOKEN,
            manifest=manifest,
            payload_dir=payload_dir,
            config=validated_config,
            limits=limits if limits is not None else RunnerLimits(),
        )

    @property
    def plugin_id(self) -> str:
        return self._manifest.plugin_id

    @property
    def version(self) -> str:
        return str(self._manifest.version)

    @property
    def state(self) -> str:
        with self._cond:
            return self._state

    def stats(self) -> RunnerStats:
        with self._cond:
            return RunnerStats(**self._counts)

    # -- lifecycle -----------------------------------------------------

    def start(self) -> None:
        """Spawn the child and run initialize/start within deadlines."""
        with self._cond:
            if self._state != "created":
                raise RunnerError(f"cannot start from state {self._state}",
                                  code="already_started")
            self._state = "starting"
        try:
            self._pre_spawn()
            self._spawn()
            manifest = self._manifest
            ack = self._rpc("initialize", {
                "plugin_id": manifest.plugin_id,
                "version": str(manifest.version),
                "event_types": sorted(manifest.event_types),
                "plugin_dir": self._guest_plugin_dir(),
                "entrypoint": str(manifest.entrypoint),
                "config": self._config,
                "limits": self._initialize_limits(),
            }, self._op_timeout("initialize"))
            self._require_ok(ack, "initialize")
            ack = self._rpc("start", {}, self._op_timeout("start"))
            self._require_ok(ack, "start")
            self._post_start()
        except _RpcFailure as failure:
            self._teardown(failure.code, crash=True)
            raise RunnerError(f"plugin startup failed: {failure.code}",
                              code=failure.code) from None
        except RunnerError as exc:
            self._teardown(exc.code, crash=exc.code != "plugin_error")
            raise
        with self._cond:
            self._state = "ready"
            self._worker = threading.Thread(
                target=self._worker_loop,
                name=f"plugin-runner-{self.plugin_id}",
                daemon=True,
            )
            self._worker.start()

    def _spawn(self) -> None:
        tmpdir = tempfile.mkdtemp(prefix="forgemind-plugin-")
        parent_sock, child_sock = socket.socketpair()
        # Environment built from empty: an allowlist, never a filtered
        # copy of the host env. No operator token, provider keys,
        # proxy settings, or host PYTHONPATH can leak through here.
        env = {
            "PATH": "/usr/bin:/bin",
            "LANG": "C.UTF-8",
            "LC_ALL": "C.UTF-8",
            "TZ": "UTC",
            "HOME": tmpdir,
            "TMPDIR": tmpdir,
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        try:
            proc = subprocess.Popen(
                [sys.executable, "-I", "-S", "-B", "-c", _BOOTSTRAP,
                 str(child_sock.fileno()), str(self._limits.max_frame_bytes)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                cwd=tmpdir,
                env=env,
                start_new_session=True,
                close_fds=True,
                pass_fds=(child_sock.fileno(),),
            )
        except OSError as exc:
            parent_sock.close()
            child_sock.close()
            shutil.rmtree(tmpdir, ignore_errors=True)
            raise RunnerError("failed to spawn plugin process",
                              code="io_error") from exc
        child_sock.close()
        self._tmpdir = tmpdir
        self._proc = proc
        self._sock = parent_sock

    # -- subclass hooks (container backend, Phase 10.9) ----------------
    # Defaults preserve the subprocess behaviour exactly. The
    # container subclass overrides spawn/kill and adds gate,
    # revocation, and audit checks at these points; it does not
    # reimplement the queue/worker/protocol machinery.

    def _pre_spawn(self) -> None:
        """Checks that must pass immediately before spawning."""

    def _post_start(self) -> None:
        """Runs after initialize/start ack, before state=ready.
        Raising RunnerError tears the child down and fails start."""

    def _guest_plugin_dir(self) -> str:
        return str(self._payload_dir)

    def _initialize_limits(self) -> dict:
        manifest = self._manifest
        return {
            "memory_mib": max(manifest.resources.memory_mib, 256),
            "fsize_bytes": max(manifest.resources.disk_mib, 1)
            * 1024 * 1024,
            "nofile": 64,
        }

    def _op_timeout(self, op: str) -> float:
        if op in ("initialize", "start"):
            return self._limits.startup_timeout
        if op == "on_event":
            return self._limits.event_timeout
        return self._limits.control_timeout

    def _before_call(self, op: str) -> str | None:
        """Final admission check in the worker, immediately before
        the RPC for ``op`` (never for stop/cleanup). Returning a
        fixed code fails this call and tears the session down."""
        return None

    def _on_teardown(self, code: str) -> None:
        """Notification after a failure teardown completes."""

    def _after_shutdown(self, clean: bool) -> None:
        """Notification at the end of shutdown()."""

    def _require_ok(self, ack: dict, op: str) -> None:
        if ack["status"] != "ok":
            raise RunnerError(f"plugin {op} failed: {ack['code']}",
                              code="plugin_error"
                              if ack["code"] == "plugin_error" else ack["code"])

    # -- delivery ------------------------------------------------------

    def enqueue(self, event: PluginEvent) -> bool:
        """Queue an event without blocking. False means dropped+counted."""
        return isinstance(self._enqueue_item(event), _Item)

    def _enqueue_item(self, event: PluginEvent) -> DeliveryOutcome | None:
        """Return the queued _Item, or a drop DeliveryOutcome."""
        if type(event) is not PluginEvent:
            raise RunnerError("event must be PluginEvent", code="invalid_event")
        with self._cond:
            if event.type not in self._manifest.event_types:
                self._counts["dropped_not_subscribed"] += 1
                return DeliveryOutcome("dropped", "not_subscribed")
            if self._state != "ready":
                self._counts["dropped_not_ready"] += 1
                return DeliveryOutcome("dropped", "not_ready")
            if self._queued_events >= self._limits.queue_capacity:
                self._counts["dropped_overflow"] += 1
                return DeliveryOutcome("dropped", "overflow")
            item = _Item("on_event", event=event)
            self._queue.append(item)
            self._queued_events += 1
            self._cond.notify()
            return item

    def deliver(self, event: PluginEvent,
                timeout: float | None = None) -> DeliveryOutcome:
        """Queue and wait for the ack outcome. Never replays.

        ``timeout`` bounds only the caller's wait; on expiry
        TimeoutError is raised and the delivery continues (its
        per-event deadline still applies in the worker).
        """
        if timeout is not None:
            _check_timeout(timeout, "timeout")
        queued = self._enqueue_item(event)
        if isinstance(queued, DeliveryOutcome):
            return queued
        item = queued
        if not item.done.wait(timeout):
            raise TimeoutError("timed out waiting for plugin delivery")
        assert item.outcome is not None
        return item.outcome

    def _control(self, op: str, timeout: float, **kwargs) -> DeliveryOutcome:
        """Queue a control op; control items bypass queue capacity so a
        full event queue cannot block health/drain/stop."""
        with self._cond:
            if self._state not in ("ready", "draining"):
                return DeliveryOutcome("failed", "not_ready")
            item = _Item(op, **kwargs)
            self._queue.append(item)
            self._cond.notify()
        if not item.done.wait(timeout):
            return DeliveryOutcome("failed", "timeout")
        assert item.outcome is not None
        return item.outcome

    def health(self, timeout: float | None = None) -> RunnerHealth:
        """Serial health probe; payload from the plugin is discarded."""
        wait = self._limits.control_timeout if timeout is None \
            else _check_timeout(timeout, "timeout")
        with self._cond:
            state = self._state
        if state in ("ready", "draining"):
            # The probe itself is deadline-bound in the worker; the
            # caller's wait also covers events queued ahead of it.
            with self._cond:
                ahead = self._queued_events + self._inflight
            outcome = self._control(
                "health", wait + self._limits.event_timeout * (ahead + 1))
            if outcome.status != "delivered":
                with self._cond:
                    self._last_error_code = outcome.code
        return RunnerHealth(
            state=self.state,
            child_alive=self._child_alive(),
            stats=self.stats(),
            last_error_code=self._last_error_code,
        )

    def drain(self, timeout: float | None = None) -> bool:
        """Stop accepting events, process queued ones, send drain.

        Returns True only if the queue emptied and the plugin acked
        drain within the bound. The runner stays usable for
        health/shutdown but accepts no new events.
        """
        wait = self._limits.shutdown_timeout if timeout is None \
            else _check_timeout(timeout, "timeout")
        deadline = time.monotonic() + wait
        with self._cond:
            if self._state == "draining":
                pass
            elif self._state != "ready":
                return False
            else:
                self._state = "draining"
            while (self._queued_events > 0 or self._inflight > 0) \
                    and self._state == "draining":
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._cond.wait(remaining)
            if self._state != "draining":
                return False
        remaining = max(0.01, deadline - time.monotonic())
        outcome = self._control(
            "drain", remaining + self._limits.control_timeout,
            deadline_ms=int(remaining * 1000))
        return outcome.status == "delivered"

    def shutdown(self, timeout: float | None = None) -> bool:
        """Time-bounded stop: graceful stop frame, then kill the group.

        Returns True if the child acked stop and exited on its own.
        Idempotent; safe to call after failure.
        """
        wait = self._limits.shutdown_timeout if timeout is None \
            else _check_timeout(timeout, "timeout")
        deadline = time.monotonic() + wait
        with self._cond:
            if self._state in ("stopped", "failed", "created"):
                state = self._state
                if state == "created":
                    self._state = "stopped"
                worker = self._worker
            else:
                self._state = "stopping"
                item = _Item("stop", reason="shutdown")
                self._queue.append(item)
                self._cond.notify()
                worker = self._worker
                state = "stopping"
        clean = False
        if state == "stopping":
            remaining = max(0.01, deadline - time.monotonic())
            clean = item.done.wait(remaining) and \
                item.outcome is not None and item.outcome.status == "delivered"
            if not clean:
                self._kill_group()
            if worker is not None:
                worker.join(max(0.01, deadline - time.monotonic()) + 1.0)
            self._reap_and_cleanup()
            with self._cond:
                if self._state == "stopping":
                    self._state = "stopped"
                self._fail_queued_locked("shutdown")
        elif worker is not None:
            worker.join(1.0)
        self._after_shutdown(clean)
        return clean

    def __enter__(self) -> "SubprocessPluginRunner":
        self.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.shutdown()

    # -- worker --------------------------------------------------------

    def _worker_loop(self) -> None:
        while True:
            with self._cond:
                while not self._queue:
                    if self._state in ("stopped", "failed"):
                        return
                    self._cond.wait()
                item = self._queue.popleft()
                if item.op == "on_event":
                    self._queued_events -= 1
                    self._inflight += 1
                    self._cond.notify_all()
                state = self._state
            if item.op == "stop":
                self._finish_stop(item)
                return
            if state == "failed":
                self._resolve(item, DeliveryOutcome("failed", "child_exited"))
                self._event_done(item)
                continue
            refusal = self._before_call(item.op)
            if refusal is not None:
                # Admission revoked/expired between enqueue and the
                # actual RPC: the call never reaches the plugin and
                # the session is terminated, not grandfathered.
                # Teardown completes before the outcome is resolved,
                # so a returned failure means the child is dead.
                if item.op == "on_event":
                    with self._cond:
                        self._counts["failed"] += 1
                self._teardown(refusal, crash=False)
                self._resolve(item, DeliveryOutcome("failed", refusal))
                self._event_done(item)
                return
            timeout = self._op_timeout(item.op)
            fields: dict = {}
            if item.op == "on_event":
                fields["event"] = item.event.to_dict()
            elif item.op == "drain":
                fields["deadline_ms"] = item.deadline_ms
            try:
                ack = self._rpc(item.op, fields, timeout)
            except _RpcFailure as failure:
                if item.op == "on_event":
                    with self._cond:
                        self._counts["failed"] += 1
                # Kill/reap before resolving: a timeout outcome is
                # only reported once the process tree is dead.
                self._teardown(failure.code, crash=True)
                self._resolve(item, DeliveryOutcome("failed", failure.code))
                self._event_done(item)
                return
            if ack["status"] == "ok":
                if item.op == "on_event":
                    with self._cond:
                        self._counts["delivered"] += 1
                self._resolve(item, DeliveryOutcome(
                    "delivered", "ok", ack["delivery_id"]))
            else:
                with self._cond:
                    self._counts["plugin_errors"] += 1
                    self._last_error_code = ack["code"]
                self._resolve(item, DeliveryOutcome(
                    "plugin_error", ack["code"], ack["delivery_id"]))
            self._event_done(item)

    def _event_done(self, item: _Item) -> None:
        if item.op == "on_event":
            with self._cond:
                self._inflight -= 1
                self._cond.notify_all()

    def _finish_stop(self, item: _Item) -> None:
        try:
            ack = self._rpc("stop", {"reason": item.reason},
                            self._op_timeout("stop"))
        except _RpcFailure as failure:
            self._resolve(item, DeliveryOutcome("failed", failure.code))
            self._kill_group()
            return
        if ack["status"] == "ok":
            self._resolve(item, DeliveryOutcome(
                "delivered", "ok", ack["delivery_id"]))
        else:
            with self._cond:
                self._counts["plugin_errors"] += 1
            self._resolve(item, DeliveryOutcome(
                "plugin_error", ack["code"], ack["delivery_id"]))
            self._kill_group()

    def _resolve(self, item: _Item, outcome: DeliveryOutcome) -> None:
        if item.outcome is None:
            item.outcome = outcome
            item.done.set()

    def _fail_queued_locked(self, code: str) -> None:
        while self._queue:
            item = self._queue.popleft()
            if item.op == "on_event":
                self._queued_events -= 1
                self._counts["failed"] += 1
            self._resolve(item, DeliveryOutcome("failed", code))
        self._cond.notify_all()

    # -- protocol ------------------------------------------------------

    def _rpc(self, op: str, fields: dict, timeout: float) -> dict:
        """One request/response under a single absolute deadline."""
        assert op in _OPS
        sock = self._sock
        if sock is None:
            raise _RpcFailure("child_exited")
        with self._cond:
            delivery_id = self._next_delivery_id
            self._next_delivery_id += 1
        request = {"v": PROTOCOL_VERSION, "delivery_id": delivery_id,
                   "op": op, **fields}
        line = json.dumps(request, separators=(",", ":"),
                          ensure_ascii=False).encode("utf-8") + b"\n"
        if len(line) - 1 > self._limits.max_frame_bytes:
            raise _RpcFailure("protocol_error")
        deadline = time.monotonic() + timeout
        try:
            sock.settimeout(max(0.001, deadline - time.monotonic()))
            sock.sendall(line)
        except (socket.timeout, TimeoutError):
            raise _RpcFailure("timeout") from None
        except OSError:
            raise _RpcFailure("child_exited") from None
        return self._read_ack(op, delivery_id, deadline)

    def _read_ack(self, op: str, delivery_id: int, deadline: float) -> dict:
        sock = self._sock
        assert sock is not None
        max_frame = self._limits.max_frame_bytes
        while True:
            newline = self._recv_buffer.find(b"\n")
            if newline >= 0:
                line = bytes(self._recv_buffer[:newline])
                del self._recv_buffer[:newline + 1]
                if self._recv_buffer:
                    raise _RpcFailure("protocol_error")  # unsolicited bytes
                break
            if len(self._recv_buffer) > max_frame:
                raise _RpcFailure("protocol_error")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise _RpcFailure("timeout")
            try:
                sock.settimeout(remaining)
                chunk = sock.recv(65536)
            except (socket.timeout, TimeoutError):
                raise _RpcFailure("timeout") from None
            except OSError:
                raise _RpcFailure("child_exited") from None
            if not chunk:
                raise _RpcFailure("child_exited")
            self._recv_buffer += chunk
        if len(line) > max_frame:
            raise _RpcFailure("protocol_error")
        try:
            ack = _strict_loads(line)
        except (ValueError, UnicodeDecodeError, RecursionError):
            raise _RpcFailure("protocol_error") from None
        if type(ack) is not dict \
                or set(ack) != {"v", "delivery_id", "op", "status", "code"} \
                or type(ack["v"]) is not int or ack["v"] != PROTOCOL_VERSION \
                or type(ack["delivery_id"]) is not int \
                or ack["delivery_id"] != delivery_id \
                or ack["op"] != op \
                or ack["status"] not in ("ok", "error") \
                or ack["code"] not in _ACK_CODES \
                or (ack["status"] == "ok") != (ack["code"] == "ok"):
            raise _RpcFailure("protocol_error")
        return ack

    # -- teardown ------------------------------------------------------

    def _child_alive(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def _kill_proc(self, proc: subprocess.Popen) -> None:
        # Child was started in its own session, so its pid is the
        # process-group id; SIGKILL the group so descendants that did
        # not create a new session die too. (A descendant that calls
        # setsid escapes this; that is beyond fault isolation. The
        # container subclass overrides this with a descendant-tree
        # kill, where the PID namespace makes it decisive.)
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError, OSError):
            pass

    def _kill_group(self) -> None:
        proc = self._proc
        if proc is None:
            return
        self._kill_proc(proc)

    def _reap_and_cleanup(self) -> None:
        proc, self._proc = self._proc, None
        if proc is not None:
            try:
                proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                self._kill_proc(proc)
                try:
                    proc.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    pass
        sock, self._sock = self._sock, None
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass
        tmpdir, self._tmpdir = self._tmpdir, None
        if tmpdir is not None:
            shutil.rmtree(tmpdir, ignore_errors=True)

    @staticmethod
    def _kill_group_for(proc: subprocess.Popen) -> None:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError, OSError):
            pass

    def _teardown(self, code: str, *, crash: bool) -> None:
        """Fail the runner: kill group, fail queued, never replay."""
        with self._cond:
            if self._state == "failed":
                return
            self._state = "failed"
            self._last_error_code = code
            if crash:
                self._counts["crashes"] += 1
            if code == "protocol_error":
                self._counts["protocol_errors"] += 1
            if code == "timeout":
                self._counts["timeouts"] += 1
            self._fail_queued_locked(code)
        self._kill_group()
        self._reap_and_cleanup()
        self._on_teardown(code)
