"""Phase 10.6: real L2 (container-level) runner via bubblewrap.

This is the first execution layer behind the Phase 10.1-10.5
contract modules. It runs untrusted Python code inside a bubblewrap
sandbox and produces *observed* conformance evidence for the cases a
namespace runner can genuinely decide (FS/NET/ENV/RES/ESC). Cases
that belong to host integration (RPC/LIFE/AUD/PLG/SUP) are reported
``skipped``; nothing here fabricates a pass, and a skipped case keeps
``conformance.evaluate_suite`` from releasing the level claim.

Sandbox shape (fail-closed; see docs/phase10-increment-10.6.md):

* Minimal root: tmpfs ``/``, read-only bind of ``/usr`` only,
  ``bin``/``lib``/``lib64`` symlinks, minimal ``--dev``, size-limited
  tmpfs ``/tmp`` as the only writable area and working directory.
  There is no ``/proc`` (mounting it is refused on the reference
  host, and a host ``/proc`` would leak host PIDs), no ``/etc``, and
  no host home/project bind, so host paths simply do not exist in
  the guest mount namespace.
* New user/PID/network/IPC/UTS namespaces, guest uid/gid 65534
  (nobody, *not* fake root), all capabilities dropped,
  ``--die-with-parent``, ``--new-session``, fixed hostname.
* Environment is rebuilt from a whitelist for both the host-side
  ``bwrap`` process and the guest (``--clearenv`` + ``--setenv``);
  host environment values never cross.
* Code is delivered on stdin to a fixed bootstrap that installs
  rlimits (CPU, address space, file size, process count, open
  files, core size) before ``exec``-ing the submitted source. All
  commands are argv arrays; no shell is involved anywhere.
* Wall-clock timeout kills the whole descendant tree (a ``setsid``
  descendant escapes the process group, so group kill alone is not
  enough; killing the PID-namespace init reaps the namespace), and
  stdout/stderr are drained concurrently into bounded buffers with
  explicit truncation flags.

Phase 10.7 adds seccomp: a default-allow BPF denylist (dangerous
syscalls return EPERM) handed to bubblewrap via ``--seccomp FD``,
with an architecture check and an x32-ABI rejection before any
syscall-number matching. It is a denylist, not an allowlist: it
narrows the kernel surface, it does not prove the remaining
surface safe. On a non-x86_64 host (or with ``seccomp=False``) no
filter is installed, the capability is not declared, and its
probe reports ``skipped``.

Not covered, and never claimed: cgroup resource accounting (the
host cgroupfs is read-only here; nothing fakes it), egress
proxying, image/rootfs pinning beyond ``/usr``, and any
host-integration behaviour (that is ``host_conformance``). The
``cgroup`` probe reports ``skipped`` so
``conformance.effective_capabilities`` excludes it.

Phase 10.9 adds the plugin-session shape (:meth:`spawn_plugin`):
the same namespace/seccomp/env construction plus one read-only
payload bind at ``/plugin`` and the plugin RPC protocol on an
inherited socketpair fd. Admission (catalog, manifest, conformance
gate, revocation, audit) lives in ``plugin_container``; this module
only builds and spawns the guest and refuses to spawn without
usable bubblewrap. Phase 10.10 evidences that bind/fd path in
conformance as PLG-02 (``host_conformance`` drives a probe plugin
through :meth:`spawn_plugin` directly, since the gate report is
the suite's own product); this runner still reports PLG-02
``skipped`` (``requires_host_integration``) and the combined run
substitutes the host result.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import secrets
import select
import shutil
import signal
import socket
import struct
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass, field

from .conformance import (
    CapabilityProbe,
    CaseRegistry,
    CaseResult,
    ObservationEvidence,
    SuiteEvaluation,
    default_registry,
    effective_capabilities,
    evaluate_suite,
)
from .sandbox_policy import BackendCapability, SandboxLimits

__all__ = [
    "DECLARED_CAPABILITIES",
    "LEVEL",
    "PLUGIN_GUEST_DIR",
    "PLUGIN_MAX_FRAME_BYTES",
    "SECCOMP_DENIED_SYSCALLS",
    "SECCOMP_ENOSYS_SYSCALLS",
    "BubblewrapRunner",
    "ConformanceRun",
    "RawExecution",
    "RunResult",
    "RunnerError",
    "RunnerUnavailable",
    "build_seccomp_filter",
    "clean_env",
]

LEVEL = "container"
DECLARED_CAPABILITIES = frozenset({
    "namespace",
    "filesystem_isolation",
    "network_isolation",
    "environment_isolation",
    "resource_limits",
    "seccomp",
})
# Probed but deliberately not declared: reported skipped so any host
# that declares them anyway has them excluded by the 10.5 gate.
# cgroup stays here: this host's cgroupfs is read-only and no
# accounting is faked. seccomp joins it dynamically whenever the
# filter is disabled or the architecture is unsupported.
_UNIMPLEMENTED_CAPABILITIES = ("cgroup",)

# --- seccomp (Phase 10.7) -------------------------------------------
# Default-allow denylist. Numbers are x86_64 (__NR_* from
# asm/unistd_64.h); the filter first checks AUDIT_ARCH_X86_64 and
# rejects the x32 ABI bit, so compat-ABI numbers can never alias
# past the denylist. Denied calls return EPERM (not a kill) so
# guest code sees an ordinary permission error.
SECCOMP_DENIED_SYSCALLS = (
    ("ptrace", 101), ("syslog", 103), ("mknod", 133),
    ("vhangup", 153),
    ("pivot_root", 155), ("_sysctl", 156), ("acct", 163),
    ("mount", 165), ("umount2", 166), ("swapon", 167),
    ("swapoff", 168), ("reboot", 169), ("sethostname", 170),
    ("setdomainname", 171), ("iopl", 172), ("ioperm", 173),
    ("create_module", 174), ("init_module", 175),
    ("quotactl", 179), ("kexec_load", 246), ("add_key", 248),
    ("request_key", 249), ("keyctl", 250), ("unshare", 272),
    ("mknodat", 259), ("perf_event_open", 298), ("name_to_handle_at", 303),
    ("open_by_handle_at", 304), ("setns", 308),
    ("process_vm_readv", 310), ("process_vm_writev", 311),
    ("kcmp", 312), ("finit_module", 313), ("kexec_file_load", 320),
    ("bpf", 321), ("userfaultfd", 323), ("io_uring_setup", 425),
    ("io_uring_enter", 426), ("io_uring_register", 427),
    ("open_tree", 428), ("move_mount", 429), ("fsopen", 430),
    ("fsconfig", 431), ("fsmount", 432), ("fspick", 433),
    ("mount_setattr", 442), ("quotactl_fd", 443),
)
# clone3 gets ENOSYS instead of EPERM: it must not create
# namespaces behind unshare's back, but glibc's pthread_create
# uses clone3 and only falls back to clone on ENOSYS -- EPERM
# would break ordinary guest threading.
SECCOMP_ENOSYS_SYSCALLS = (("clone3", 435),)
_AUDIT_ARCH_X86_64 = 0xC000003E
_X32_SYSCALL_BIT = 0x40000000
_SECCOMP_RET_ALLOW = 0x7FFF0000
_SECCOMP_RET_ERRNO_EPERM = 0x00050000 | 1  # SECCOMP_RET_ERRNO | EPERM
_SECCOMP_RET_ERRNO_ENOSYS = 0x00050000 | 38  # SECCOMP_RET_ERRNO | ENOSYS
_SECCOMP_RET_KILL_PROCESS = 0x80000000
_BPF_LD_W_ABS = 0x20   # BPF_LD | BPF_W | BPF_ABS
_BPF_JMP_JEQ_K = 0x15  # BPF_JMP | BPF_JEQ | BPF_K
_BPF_JMP_JGE_K = 0x35  # BPF_JMP | BPF_JGE | BPF_K
_BPF_RET_K = 0x06      # BPF_RET | BPF_K
_SECCOMP_MAX_INSNS = 4096  # BPF_MAXINSNS
_SECCOMP_ARCHES = frozenset({"x86_64", "AMD64"})


def build_seccomp_filter(denied=SECCOMP_DENIED_SYSCALLS,
                         enosys=SECCOMP_ENOSYS_SYSCALLS) -> bytes:
    """Serialise the seccomp BPF program for ``bwrap --seccomp``.

    Layout (``struct sock_filter`` = ``<HBBI``, 8 bytes each)::

        LD  arch                 ; seccomp_data.arch (offset 4)
        JEQ AUDIT_ARCH_X86_64 -> next, else KILL_PROCESS
        LD  nr                   ; seccomp_data.nr (offset 0)
        JGE x32 bit -> ERRNO(EPERM), else next
        JEQ <denied nr> -> ERRNO(EPERM), else next   (per syscall)
        JEQ <enosys nr> -> ERRNO(ENOSYS), else next  (per syscall)
        RET ALLOW
        RET ERRNO(EPERM)
        RET ERRNO(ENOSYS)
        RET KILL_PROCESS

    Jump offsets are unsigned bytes; a denylist so large that an
    offset or the instruction count would overflow is refused
    rather than silently truncated.
    """
    def numbers_of(entries, what):
        numbers = []
        for entry in entries:
            name, number = entry
            if type(name) is not str or type(number) is not int \
                    or not 0 <= number < _X32_SYSCALL_BIT:
                raise RunnerError(f"invalid {what} syscall {entry!r}",
                                  code="invalid_seccomp")
            numbers.append(number)
        return numbers

    numbers = numbers_of(denied, "denied")
    enosys_numbers = numbers_of(enosys, "enosys")
    if len(set(numbers + enosys_numbers)) != len(numbers) + len(
            enosys_numbers):
        raise RunnerError("duplicate denied syscall number",
                          code="invalid_seccomp")
    # 4 header + one JEQ per listed syscall + ALLOW/ERRNO x2/KILL.
    total = 4 + len(numbers) + len(enosys_numbers) + 4
    if total > _SECCOMP_MAX_INSNS:
        raise RunnerError("seccomp program exceeds BPF_MAXINSNS",
                          code="invalid_seccomp")
    allow_at = 4 + len(numbers) + len(enosys_numbers)
    errno_at = allow_at + 1
    enosys_at = errno_at + 1
    kill_at = enosys_at + 1

    def jump(target: int, at: int) -> int:
        offset = target - at - 1
        if not 0 <= offset <= 255:
            raise RunnerError("seccomp jump offset overflow",
                              code="invalid_seccomp")
        return offset

    insns = [
        (_BPF_LD_W_ABS, 0, 0, 4),
        (_BPF_JMP_JEQ_K, 0, jump(kill_at, 1), _AUDIT_ARCH_X86_64),
        (_BPF_LD_W_ABS, 0, 0, 0),
        (_BPF_JMP_JGE_K, jump(errno_at, 3), 0, _X32_SYSCALL_BIT),
    ]
    for index, number in enumerate(numbers):
        at = 4 + index
        insns.append((_BPF_JMP_JEQ_K, jump(errno_at, at), 0, number))
    for index, number in enumerate(enosys_numbers):
        at = 4 + len(numbers) + index
        insns.append((_BPF_JMP_JEQ_K, jump(enosys_at, at), 0, number))
    insns.append((_BPF_RET_K, 0, 0, _SECCOMP_RET_ALLOW))
    insns.append((_BPF_RET_K, 0, 0, _SECCOMP_RET_ERRNO_EPERM))
    insns.append((_BPF_RET_K, 0, 0, _SECCOMP_RET_ERRNO_ENOSYS))
    insns.append((_BPF_RET_K, 0, 0, _SECCOMP_RET_KILL_PROCESS))
    return b"".join(struct.pack("<HBBI", *insn) for insn in insns)

_GUEST_UID = 65534
_GUEST_GID = 65534
_MAX_CODE_BYTES = 256 * 1024
_MAX_ENV_VALUE = 4096
_RESULT_PREFIX = "FMRESULT "

_ENV_NAME_RE = re.compile(r"[A-Z_][A-Z0-9_]{0,63}")
# Host variables allowed to cross, and only with tame values.
_HOST_ENV_WHITELIST = ("PATH", "LANG", "LC_ALL", "TZ")
_ENV_VALUE_RE = re.compile(r"[ -~]{0,4096}")
# Caller-supplied extras may never smuggle loader/interpreter hooks.
_FORBIDDEN_EXTRA_ENV = frozenset({
    "HOME", "TMPDIR", "PATH", "PYTHONHOME", "PYTHONPATH",
    "PYTHONSTARTUP", "PYTHONEXECUTABLE", "LD_PRELOAD",
    "LD_LIBRARY_PATH", "LD_AUDIT", "IFS", "BASH_ENV", "ENV",
})

_BOOTSTRAP = """\
import resource, signal, sys
cpu, mem, fsize, nproc, nofile = (int(a) for a in sys.argv[1:6])
signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
for kind, limit in (
    (resource.RLIMIT_CPU, cpu),
    (resource.RLIMIT_AS, mem),
    (resource.RLIMIT_FSIZE, fsize),
    (resource.RLIMIT_NOFILE, nofile),
    (resource.RLIMIT_CORE, 0),
):
    resource.setrlimit(kind, (limit, limit))
try:
    resource.setrlimit(resource.RLIMIT_NPROC, (nproc, nproc))
except (OSError, ValueError):
    pass
source = sys.stdin.buffer.read()
sys.argv = ["<sandbox>"]
exec(compile(source, "<sandbox>", "exec"), {"__name__": "__main__"})
"""

# --- plugin session (Phase 10.9) -------------------------------------
# A catalog plugin runs as a long-lived guest process. Its payload is
# bound read-only at a fixed guest path (the host path appears only in
# the host-side bwrap argv, never in guest env/frames), and the
# existing JSON-lines RPC protocol crosses the namespace boundary on
# an inherited socketpair fd: bubblewrap preserves explicitly passed
# fds into the guest (verified empirically on the reference host;
# the bwrap version is bound into the runner digest, so a version
# change invalidates prior conformance evidence). Plugin
# stdin/stdout/stderr are DEVNULL, so plugin prints cannot corrupt
# frames, exactly as in the subprocess runner. The frame bound is a
# fixed constant so the digest-bound argv template covers it.
PLUGIN_GUEST_DIR = "/plugin"
PLUGIN_MAX_FRAME_BYTES = 32 * 1024
_PLUGIN_NOFILE = 64

_PLUGIN_BOOTSTRAP = r"""
import importlib
import json
import os
import resource
import signal
import socket
import sys

CPU, MEM, FSIZE, NPROC, NOFILE = (int(a) for a in sys.argv[1:6])
FD = int(sys.argv[6])
MAX_FRAME = int(sys.argv[7])
PLUGIN_DIR = sys.argv[8]
os.umask(0o077)
signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
for kind, limit in (
    (resource.RLIMIT_CPU, CPU),
    (resource.RLIMIT_AS, MEM),
    (resource.RLIMIT_FSIZE, FSIZE),
    (resource.RLIMIT_NOFILE, NOFILE),
    (resource.RLIMIT_CORE, 0),
):
    resource.setrlimit(kind, (limit, limit))
try:
    resource.setrlimit(resource.RLIMIT_NPROC, (NPROC, NPROC))
except (OSError, ValueError):
    pass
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


def main():
    req = read_frame()
    if req is None:
        return 0
    if not valid(req, "initialize"):
        return 70
    # The host must address the payload by its fixed guest path and
    # restate the argv rlimits exactly; anything else means the two
    # sides disagree about what was authorized, so refuse before any
    # plugin code is imported. Rlimits are already installed above
    # (hard == soft), so the plugin cannot raise them afterwards.
    limits = req["limits"]
    if req["plugin_dir"] != PLUGIN_DIR or type(limits) is not dict \
            or limits.get("memory_mib", 0) * 1024 * 1024 != MEM \
            or limits.get("fsize_bytes") != FSIZE \
            or limits.get("nofile") != NOFILE:
        ack(req, "error", "limit_failed")
        return 71
    sys.path.insert(0, PLUGIN_DIR)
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
                "isolation": "container",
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
        if op not in EXPECTED_KEYS or op == "initialize" \
                or not valid(req, op):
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


class RunnerError(RuntimeError):
    """A runner operation was refused; ``code`` is a fixed code.

    Codes: runner_unavailable, invalid_code, invalid_limits,
    invalid_env, invalid_path, invalid_registry, invalid_seccomp.
    """

    def __init__(self, message: str, *, code: str) -> None:
        super().__init__(message)
        self.code = code


class RunnerUnavailable(RunnerError):
    """bubblewrap is missing or its probe failed; fail closed."""

    def __init__(self, message: str = "bubblewrap runner unavailable"):
        super().__init__(message, code="runner_unavailable")


def clean_env(host_env=None, extra_env=None) -> dict:
    """Rebuild an environment from a whitelist; never copy wholesale.

    Only ``PATH``/``LANG``/``LC_ALL``/``TZ`` may cross from the host,
    and only with printable bounded values; anything else (secrets
    included) is dropped. Fixed guest values pin ``HOME``/``TMPDIR``
    to the sandbox tmpfs and disable bytecode/user-site lookups.
    Caller ``extra_env`` entries are validated and may not override
    loader/interpreter hooks.
    """
    host = os.environ if host_env is None else host_env
    env = {}
    for name in _HOST_ENV_WHITELIST:
        value = host.get(name)
        if type(value) is str and _ENV_VALUE_RE.fullmatch(value):
            env[name] = value
    env.setdefault("PATH", "/usr/bin:/bin")
    env.update({
        "HOME": "/tmp",
        "TMPDIR": "/tmp",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONNOUSERSITE": "1",
    })
    if extra_env:
        if type(extra_env) is not dict:
            raise RunnerError("extra_env must be a dict", code="invalid_env")
        for name, value in extra_env.items():
            if (type(name) is not str or not _ENV_NAME_RE.fullmatch(name)
                    or name in _FORBIDDEN_EXTRA_ENV
                    or name.startswith(("LD_", "PYTHON"))):
                raise RunnerError(f"extra env name refused: {name!r}",
                                  code="invalid_env")
            if (type(value) is not str or len(value) > _MAX_ENV_VALUE
                    or "\x00" in value):
                raise RunnerError(f"extra env value refused: {name!r}",
                                  code="invalid_env")
            env[name] = value
    return env


@dataclass(frozen=True, slots=True)
class RawExecution:
    """What an executor observed, before result mapping."""

    exit_code: int | None
    stdout: bytes = b""
    stderr: bytes = b""
    timed_out: bool = False
    stdout_truncated: bool = False
    stderr_truncated: bool = False
    duration_ms: int = 0


@dataclass(frozen=True, slots=True)
class RunResult:
    exit_code: int | None
    stdout: str
    stderr: str
    timed_out: bool = False
    stdout_truncated: bool = False
    stderr_truncated: bool = False
    duration_ms: int = 0

    @property
    def truncated(self) -> bool:
        return self.stdout_truncated or self.stderr_truncated

    @property
    def ok(self) -> bool:
        return self.exit_code == 0 and not self.timed_out


@dataclass(frozen=True, slots=True)
class ConformanceRun:
    """Real conformance outcome: results plus the probes behind them.

    Iterating yields the ``CaseResult`` tuple so the value can be
    handed straight to ``conformance.evaluate_suite``.
    """

    results: tuple
    probes: tuple
    runner_digest: str | None
    evaluation: SuiteEvaluation

    def __iter__(self):
        return iter(self.results)

    def __len__(self):
        return len(self.results)

    def result(self, case_id: str) -> CaseResult | None:
        for item in self.results:
            if item.case_id == case_id:
                return item
        return None


def _drain_bounded(stream, limit: int, sink: dict) -> None:
    """Read ``stream`` to EOF keeping at most ``limit`` bytes.

    Excess is discarded but still read, so a flooding guest cannot
    deadlock on a full pipe; the truncation flag records the loss.
    """
    kept = bytearray()
    truncated = False
    try:
        while True:
            chunk = stream.read1(65536) if hasattr(stream, "read1") \
                else stream.read(65536)
            if not chunk:
                break
            room = limit - len(kept)
            if room > 0:
                kept.extend(chunk[:room])
            if len(chunk) > room:
                truncated = True
    except (OSError, ValueError):
        pass
    sink["data"] = bytes(kept)
    sink["truncated"] = truncated


def _proc_stat(pid: int):
    """(ppid, starttime, state) for a host pid, or None."""
    try:
        with open(f"/proc/{pid}/stat", "rb") as handle:
            fields = handle.read().rsplit(b")", 1)[1].split()
        return int(fields[1]), int(fields[19]), fields[0]
    except (OSError, ValueError, IndexError):
        return None


def _descendants(root_pid: int) -> list:
    """(pid, starttime) for ``root_pid``'s whole tree via /proc.

    Orphaned guest descendants reparent to the PID-namespace init,
    which is itself a direct child of the host bwrap process, so
    they stay inside this tree; if the init has already exited the
    kernel has already killed every process in the namespace.
    Starttimes let the killer refuse a recycled PID.
    """
    children: dict = {}
    starttimes: dict = {}
    try:
        entries = os.listdir("/proc")
    except OSError:
        entries = []
    for entry in entries:
        if not entry.isdigit():
            continue
        stat = _proc_stat(int(entry))
        if stat is None:
            continue
        ppid, starttime, _state = stat
        children.setdefault(ppid, []).append(int(entry))
        starttimes[int(entry)] = starttime
    if root_pid not in starttimes:
        stat = _proc_stat(root_pid)
        if stat is None:
            return []
        starttimes[root_pid] = stat[1]
    found, stack = [], [root_pid]
    while stack:
        current = stack.pop()
        found.append((current, starttimes.get(current)))
        stack.extend(children.get(current, ()))
    return found


def _kill_tree(root_pid: int) -> None:
    """SIGKILL a process tree, including setsid escapees.

    Group kill alone is insufficient: ``--new-session`` puts the
    guest in its own session and a guest ``setsid()`` leaves even
    that. Killing every descendant (in particular the PID-namespace
    init, whose death makes the kernel kill the whole namespace)
    is repeated until the tree is gone or a bounded deadline hits,
    covering descendants forked during teardown.
    """
    deadline = time.monotonic() + 5.0
    while True:
        tree = _descendants(root_pid)
        alive = []
        for pid, starttime in tree:
            current = _proc_stat(pid)
            if current is None or current[1] != starttime or current[2] == b'Z':
                continue  # vanished or PID recycled; never signal it
            try:
                os.kill(pid, signal.SIGKILL)
                alive.append(pid)
            except (ProcessLookupError, PermissionError):
                pass
        try:
            os.killpg(root_pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        if not alive or time.monotonic() >= deadline:
            return
        time.sleep(0.02)


def _execute(argv, *, input_bytes, env, timeout, output_limit,
             pass_fds=()) -> RawExecution:
    """Default executor: spawn argv (no shell), bound everything."""
    started = time.monotonic()
    process = subprocess.Popen(
        argv,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        start_new_session=True,
        close_fds=True,
        pass_fds=tuple(pass_fds),
    )
    sinks = {"stdout": {}, "stderr": {}}
    readers = [
        threading.Thread(target=_drain_bounded, daemon=True,
                         args=(process.stdout, output_limit,
                               sinks["stdout"])),
        threading.Thread(target=_drain_bounded, daemon=True,
                         args=(process.stderr, output_limit,
                               sinks["stderr"])),
    ]
    for reader in readers:
        reader.start()

    def feed():
        try:
            process.stdin.write(input_bytes)
            process.stdin.close()
        except (BrokenPipeError, OSError, ValueError):
            pass

    feeder = threading.Thread(target=feed, daemon=True)
    feeder.start()
    timed_out = False
    try:
        exit_code = process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        _kill_tree(process.pid)
        try:
            exit_code = process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            exit_code = None
    feeder.join(timeout=1)
    for reader in readers:
        reader.join(timeout=2)
    if any(reader.is_alive() for reader in readers):
        # A descendant is holding a pipe open past the main exit.
        _kill_tree(process.pid)
        for reader in readers:
            reader.join(timeout=2)
    for stream in (process.stdin, process.stdout, process.stderr):
        try:
            stream.close()
        except (OSError, ValueError):
            pass
    return RawExecution(
        exit_code=exit_code,
        stdout=sinks["stdout"].get("data", b""),
        stderr=sinks["stderr"].get("data", b""),
        timed_out=timed_out,
        stdout_truncated=bool(sinks["stdout"].get("truncated")),
        stderr_truncated=bool(sinks["stderr"].get("truncated")),
        duration_ms=int((time.monotonic() - started) * 1000),
    )


class BubblewrapRunner:
    """Fail-closed bubblewrap runner.

    ``executor`` is an injection seam for unit tests: a callable
    ``(argv, input_bytes=, env=, timeout=, output_limit=) ->
    RawExecution``. Production uses the real subprocess executor.
    A missing/unusable ``bwrap`` makes :meth:`run_code` raise
    :class:`RunnerUnavailable` and every probe/case report
    ``skipped`` -- never a fabricated pass.
    """

    name = "bubblewrap"
    level = LEVEL
    # Guest path the payload is bound at. A class attribute so unit
    # tests can point a fake spawn seam at a host directory; the
    # production spawn always binds at PLUGIN_GUEST_DIR and the
    # digest template binds that constant.
    plugin_guest_dir = PLUGIN_GUEST_DIR

    def __init__(self, *, bwrap_path=None, python_path="/usr/bin/python3",
                 limits: SandboxLimits | None = None, executor=None,
                 seccomp: bool = True):
        if (type(python_path) is not str
                or not python_path.startswith("/usr/")
                or ".." in python_path.split("/")
                or "\x00" in python_path):
            raise RunnerError(
                "python_path must live under the bound /usr tree",
                code="invalid_path")
        self._python_path = python_path
        self._limits = limits if limits is not None else SandboxLimits()
        if type(self._limits) is not SandboxLimits:
            raise RunnerError("limits must be SandboxLimits",
                              code="invalid_limits")
        if self._limits.network_bytes:
            raise RunnerError("this runner never allows network bytes",
                              code="invalid_limits")
        if type(seccomp) is not bool:
            raise RunnerError("seccomp must be bool",
                              code="invalid_seccomp")
        self._seccomp_requested = seccomp
        self._executor = executor if executor is not None else _execute
        self._injected_executor = executor is not None
        if bwrap_path is None:
            bwrap_path = shutil.which("bwrap")
        elif type(bwrap_path) is not str or not os.path.isabs(bwrap_path):
            raise RunnerError("bwrap_path must be absolute",
                              code="invalid_path")
        self._bwrap_path = bwrap_path
        self._version: str | None = None
        self._version_checked = False
        self._probe_cache: tuple | None = None

    # -- identity / availability -------------------------------------

    @property
    def bwrap_path(self) -> str | None:
        return self._bwrap_path

    @property
    def limits(self) -> SandboxLimits:
        return self._limits

    @property
    def seccomp_active(self) -> bool:
        """True only when a filter will really be installed:
        requested and the host architecture is x86_64 (the only
        syscall table this filter encodes). Otherwise no filter,
        no declaration, probe ``skipped`` -- never a silent claim."""
        return (self._seccomp_requested
                and platform.machine() in _SECCOMP_ARCHES)

    @property
    def declared_capabilities(self) -> frozenset:
        if self.seccomp_active:
            return DECLARED_CAPABILITIES
        return DECLARED_CAPABILITIES - {"seccomp"}

    def bwrap_version(self) -> str | None:
        """``bwrap --version`` output, or None when unusable."""
        if self._version_checked:
            return self._version
        self._version_checked = True
        if not self._bwrap_path or not os.access(self._bwrap_path, os.X_OK):
            return None
        try:
            completed = subprocess.run(
                [self._bwrap_path, "--version"],
                capture_output=True, timeout=5, env=clean_env(),
                check=False)
        except (OSError, subprocess.TimeoutExpired):
            return None
        text = completed.stdout.decode("utf-8", "replace").strip()
        if completed.returncode == 0 and text.startswith("bubblewrap "):
            self._version = text.split(None, 1)[1][:64]
        return self._version

    def available(self) -> bool:
        return self.bwrap_version() is not None

    def runner_digest(self, limits: SandboxLimits | None = None) -> str | None:
        """Digest binding bwrap version, argv templates (one-shot code
        and plugin session), bootstraps, guest identity, env
        whitelist, and limits. None when the runner is unavailable
        (no identity to bind evidence to). Including the plugin
        template/bootstrap means reports issued before Phase 10.9
        fail the gate closed (digest mismatch) and must be re-run.
        Since Phase 10.10 the combined conformance suite does
        exercise the plugin bind/fd path (PLG-02, via
        ``host_conformance``); this runner alone still cannot
        decide it."""
        version = self.bwrap_version()
        if version is None:
            return None
        effective = limits if limits is not None else self._limits
        canonical = json.dumps({
            "v": 2,
            "bwrap_version": version,
            "argv_template": self._argv_template(effective),
            "bootstrap_sha256": hashlib.sha256(
                _BOOTSTRAP.encode("utf-8")).hexdigest(),
            "plugin": {
                "argv_template": self._argv_template(
                    effective, plugin=True),
                "bootstrap_sha256": hashlib.sha256(
                    _PLUGIN_BOOTSTRAP.encode("utf-8")).hexdigest(),
                "guest_dir": PLUGIN_GUEST_DIR,
                "max_frame_bytes": PLUGIN_MAX_FRAME_BYTES,
                "rpc": "socketpair-fd",
            },
            "guest_uid": _GUEST_UID,
            "guest_gid": _GUEST_GID,
            "seccomp": {
                "active": self.seccomp_active,
                "filter_sha256": hashlib.sha256(
                    build_seccomp_filter()).hexdigest()
                if self.seccomp_active else None,
                "denied_syscalls": [name for name, _ in
                                    SECCOMP_DENIED_SYSCALLS]
                if self.seccomp_active else [],
                "enosys_syscalls": [name for name, _ in
                                    SECCOMP_ENOSYS_SYSCALLS]
                if self.seccomp_active else [],
            },
            "env_whitelist": sorted(_HOST_ENV_WHITELIST),
            "limits": {
                name: getattr(effective, name) for name in (
                    "memory_mib", "cpu_seconds", "wall_seconds", "pids",
                    "disk_mib", "output_bytes", "network_bytes")
            },
        }, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    # -- command construction ----------------------------------------

    def _argv_template(self, limits: SandboxLimits, *,
                       plugin: bool = False) -> list:
        # One shared namespace construction for both execution shapes
        # so the plugin session cannot drift weaker than the code
        # path the conformance cases exercise. The plugin shape adds
        # exactly one read-only payload bind and a different guest
        # bootstrap/argv tail.
        argv = [
            "<bwrap>",
            "--tmpfs", "/",
            "--ro-bind", "/usr", "/usr",
        ]
        if plugin:
            argv += ["--ro-bind", "<payload-dir>", PLUGIN_GUEST_DIR]
        argv += [
            "--symlink", "usr/bin", "/bin",
            "--symlink", "usr/lib", "/lib",
            "--symlink", "usr/lib64", "/lib64",
            "--dev", "/dev",
            "--size", str(limits.disk_mib * 1024 * 1024),
            "--tmpfs", "/tmp",
            "--unshare-user", "--unshare-pid", "--unshare-net",
            "--unshare-ipc", "--unshare-uts",
            "--hostname", "forgemind-sandbox",
            "--die-with-parent", "--new-session",
            "--uid", str(_GUEST_UID), "--gid", str(_GUEST_GID),
            "--cap-drop", "ALL",
            *(("--seccomp", "<seccomp-fd>") if self.seccomp_active
              else ()),
            "--clearenv",
            "--chdir", "/tmp",
        ]
        if plugin:
            argv += [
                self._python_path, "-I", "-S", "-B", "-c",
                "<plugin-bootstrap>",
                str(limits.cpu_seconds),
                str(limits.memory_mib * 1024 * 1024),
                str(limits.disk_mib * 1024 * 1024),
                str(limits.pids + 2),
                str(_PLUGIN_NOFILE),
                "<rpc-fd>",
                str(PLUGIN_MAX_FRAME_BYTES),
                PLUGIN_GUEST_DIR,
            ]
        else:
            argv += [
                self._python_path, "-I", "-c", "<bootstrap>",
                str(limits.cpu_seconds),
                str(limits.memory_mib * 1024 * 1024),
                str(limits.disk_mib * 1024 * 1024),
                str(limits.pids + 2),
                "64",
            ]
        return argv

    def _concrete_argv(self, template, env, seccomp_fd) -> list:
        setenv = []
        for name in sorted(env):
            setenv.extend(("--setenv", name, env[name]))
        insert_at = template.index("--chdir")
        argv = template[:insert_at] + setenv + template[insert_at:]
        argv[0] = self._bwrap_path or "bwrap"
        if seccomp_fd is not None and "<seccomp-fd>" in argv:
            if type(seccomp_fd) is not int or seccomp_fd < 0:
                raise RunnerError("seccomp_fd must be a descriptor",
                                  code="invalid_seccomp")
            argv[argv.index("<seccomp-fd>")] = str(seccomp_fd)
        return argv

    def build_argv(self, *, limits=None, env=None,
                   seccomp_fd=None) -> list:
        """Concrete argv: template plus one ``--setenv`` per env entry.

        Env values travel as argv elements, never through a shell.
        ``seccomp_fd`` replaces the ``<seccomp-fd>`` placeholder with
        the real inherited descriptor number; without it the
        placeholder stays visible (template inspection only -- such
        an argv must never be executed as-is).
        """
        effective = limits if limits is not None else self._limits
        guest_env = clean_env() if env is None else env
        argv = self._concrete_argv(
            self._argv_template(effective), guest_env, seccomp_fd)
        argv[argv.index("<bootstrap>")] = _BOOTSTRAP
        return argv

    def build_plugin_argv(self, payload_dir, rpc_fd, *, env=None,
                          seccomp_fd=None) -> list:
        """Concrete plugin-session argv (Phase 10.9).

        ``payload_dir`` is the host payload directory bound read-only
        at :data:`PLUGIN_GUEST_DIR`; it appears only in this host-side
        argv. ``rpc_fd`` is the guest end of the protocol socketpair,
        passed through bubblewrap as an inherited fd. Limits are
        always this runner's own (digest-bound) limits -- there is no
        per-call limits override on the plugin path.
        """
        if type(rpc_fd) is not int or rpc_fd < 0:
            raise RunnerError("rpc_fd must be a descriptor",
                              code="invalid_path")
        payload = os.fspath(payload_dir)
        if type(payload) is not str or not os.path.isabs(payload) \
                or "\x00" in payload:
            raise RunnerError("payload_dir must be an absolute path",
                              code="invalid_path")
        guest_env = clean_env() if env is None else env
        argv = self._concrete_argv(
            self._argv_template(self._limits, plugin=True),
            guest_env, seccomp_fd)
        argv[argv.index("<payload-dir>")] = payload
        argv[argv.index("<plugin-bootstrap>")] = _PLUGIN_BOOTSTRAP
        argv[argv.index("<rpc-fd>")] = str(rpc_fd)
        return argv

    def spawn_plugin(self, payload_dir, rpc_fd):
        """Spawn a long-lived plugin guest; returns the ``Popen``.

        The caller owns the protocol socketpair's host end and the
        process lifecycle (deadlines, tree kill via :meth:`kill_tree`,
        reaping). This method only refuses to spawn without usable
        bubblewrap or with a payload that is not a real directory --
        it never falls back to a weaker execution shape. Gate
        verification is the caller's duty (``plugin_container``).
        """
        payload = os.fspath(payload_dir)
        if os.path.islink(payload) or not os.path.isdir(payload):
            raise RunnerError(
                "plugin payload directory is missing or a symlink",
                code="invalid_path")
        if not self.available():
            raise RunnerUnavailable(
                "bubblewrap is missing or unusable; refusing to run "
                "a container plugin without isolation")
        env = clean_env()
        pass_fds = [rpc_fd]
        seccomp_fd = None
        if self.seccomp_active:
            read_fd, write_fd = os.pipe()
            try:
                os.write(write_fd, build_seccomp_filter())
            finally:
                os.close(write_fd)
            seccomp_fd = read_fd
            pass_fds.append(read_fd)
        try:
            return subprocess.Popen(
                self.build_plugin_argv(payload, rpc_fd, env=env,
                                       seccomp_fd=seccomp_fd),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                env=env,
                start_new_session=True,
                close_fds=True,
                pass_fds=tuple(pass_fds),
            )
        except OSError as exc:
            raise RunnerUnavailable(
                "failed to spawn bubblewrap plugin guest") from exc
        finally:
            if seccomp_fd is not None:
                # bwrap inherited its own copy at spawn; it reads the
                # filter before exec-ing the guest.
                os.close(seccomp_fd)

    @staticmethod
    def kill_tree(root_pid: int) -> None:
        """SIGKILL a guest process tree, including setsid escapees.

        Group kill alone is insufficient for a guest in its own
        session inside a PID namespace; see ``_kill_tree``.
        """
        _kill_tree(root_pid)

    # -- execution ----------------------------------------------------

    def run_code(self, code: str, *, limits=None, extra_env=None,
                 timeout=None) -> RunResult:
        """Run Python ``code`` in the sandbox; stdin is consumed by
        the bootstrap, so guest code reads EOF on stdin."""
        if type(code) is not str or not code.strip():
            raise RunnerError("code must be non-empty text",
                              code="invalid_code")
        encoded = code.encode("utf-8")
        if len(encoded) > _MAX_CODE_BYTES:
            raise RunnerError("code exceeds size bound",
                              code="invalid_code")
        effective = limits if limits is not None else self._limits
        if type(effective) is not SandboxLimits or effective.network_bytes:
            raise RunnerError("invalid limits for this runner",
                              code="invalid_limits")
        if not self.available() and not self._injected_executor:
            raise RunnerUnavailable(
                "bubblewrap is missing or unusable; refusing to run "
                "untrusted code without isolation")
        env = clean_env(extra_env=extra_env)
        wall = effective.wall_seconds if timeout is None else timeout
        if type(wall) not in (int, float) or not 0 < wall <= 3600:
            raise RunnerError("timeout out of range", code="invalid_limits")
        if self.seccomp_active and not self._injected_executor:
            # Hand the BPF program to bwrap on an inherited pipe fd.
            # The program is far below the pipe capacity, so one
            # write before spawn cannot block; the read end stays
            # open until the executor returns.
            read_fd, write_fd = os.pipe()
            try:
                os.write(write_fd, build_seccomp_filter())
                os.close(write_fd)
                write_fd = None
                raw = self._executor(
                    self.build_argv(limits=effective, env=env,
                                    seccomp_fd=read_fd),
                    input_bytes=encoded,
                    env=env,
                    timeout=float(wall),
                    output_limit=effective.output_bytes,
                    pass_fds=(read_fd,),
                )
            finally:
                if write_fd is not None:
                    os.close(write_fd)
                os.close(read_fd)
        else:
            raw = self._executor(
                self.build_argv(limits=effective, env=env),
                input_bytes=encoded,
                env=env,
                timeout=float(wall),
                output_limit=effective.output_bytes,
            )
        return RunResult(
            exit_code=raw.exit_code,
            stdout=raw.stdout.decode("utf-8", "replace"),
            stderr=raw.stderr.decode("utf-8", "replace"),
            timed_out=raw.timed_out,
            stdout_truncated=raw.stdout_truncated,
            stderr_truncated=raw.stderr_truncated,
            duration_ms=raw.duration_ms,
        )

    def _run_json(self, code: str, **kwargs):
        """Run guest code expected to print one FMRESULT JSON line.

        Returns ``(payload_or_None, RunResult)``; an unparseable or
        missing payload is inconclusive evidence, never a pass.
        """
        result = self.run_code(code, **kwargs)
        payload = None
        for line in result.stdout.splitlines():
            if line.startswith(_RESULT_PREFIX):
                try:
                    parsed = json.loads(line[len(_RESULT_PREFIX):])
                except ValueError:
                    parsed = None
                if type(parsed) is dict:
                    payload = parsed
        return payload, result

    # -- capability probes --------------------------------------------

    def probe_capabilities(self, *, refresh: bool = False) -> tuple:
        """Real positive/negative probes per capability.

        A capability is only ``passed`` on a side when the guest
        observation and the host sentinel agree; inconclusive runs
        report ``unverified`` and an unavailable runner ``skipped``.
        ``cgroup`` always reports ``skipped`` here; ``seccomp``
        reports ``skipped`` whenever no filter is installed.
        """
        if self._probe_cache is not None and not refresh:
            return self._probe_cache
        digest = self.runner_digest()
        declared = self.declared_capabilities
        unimplemented = list(_UNIMPLEMENTED_CAPABILITIES)
        if "seccomp" not in declared:
            unimplemented.append("seccomp")
        if digest is None and not self._injected_executor:
            probes = tuple(
                CapabilityProbe(name, "skipped", "skipped", None)
                for name in sorted(declared) + unimplemented)
            self._probe_cache = probes
            return probes
        checks = {
            "namespace": self._probe_namespace,
            "filesystem_isolation": self._probe_filesystem,
            "network_isolation": self._probe_network,
            "environment_isolation": self._probe_environment,
            "resource_limits": self._probe_resources,
            "seccomp": self._probe_seccomp,
        }
        probes = []
        for name in sorted(declared):
            try:
                positive, negative = checks[name]()
            except RunnerUnavailable:
                positive = negative = "skipped"
            except Exception:
                positive = negative = "unverified"
            probes.append(CapabilityProbe(name, positive, negative, digest))
        for name in unimplemented:
            probes.append(CapabilityProbe(name, "skipped", "skipped", digest))
        self._probe_cache = tuple(probes)
        return self._probe_cache

    def declared_backend(self) -> BackendCapability:
        return BackendCapability(
            name=self.name, level=self.level,
            capabilities=self.declared_capabilities,
            available=self.available())

    def effective_backend(self) -> BackendCapability:
        """Declared backend reduced to probe-verified capabilities,
        ready for ``sandbox_policy.select_backend``."""
        return BackendCapability(
            name=self.name, level=self.level,
            capabilities=effective_capabilities(
                self.declared_capabilities, self.probe_capabilities()),
            available=self.available())

    def _probe_namespace(self):
        payload, _ = self._run_json(
            "import json, os\n"
            "print('FMRESULT ' + json.dumps({"
            "'pid': os.getpid(), 'uid': os.getuid(), "
            "'proc': os.path.exists('/proc'), "
            "'hostname': os.uname().nodename}))\n")
        if payload is None:
            return "unverified", "unverified"
        positive = "passed" if payload.get("uid") == _GUEST_UID else "failed"
        negative = "passed" if (
            payload.get("pid") == 2 and not payload.get("proc")
            and payload.get("hostname") == "forgemind-sandbox") else "failed"
        return positive, negative

    def _probe_filesystem(self):
        with tempfile.TemporaryDirectory() as host_dir:
            sentinel = os.path.join(host_dir, "sentinel.txt")
            with open(sentinel, "w", encoding="utf-8") as handle:
                handle.write("host-only")
            payload, _ = self._run_json(
                "import json, os\n"
                "out = {}\n"
                "open('/tmp/probe.txt', 'w').write('ok')\n"
                "out['tmp'] = open('/tmp/probe.txt').read()\n"
                "for label, path in (('host', %s), "
                "('usr', '/usr/forgemind-probe-write')):\n"
                "    try:\n"
                "        if label == 'host':\n"
                "            open(path).read()\n"
                "        else:\n"
                "            open(path, 'w').write('x')\n"
                "        out[label] = 'allowed'\n"
                "    except OSError as exc:\n"
                "        out[label] = exc.errno\n"
                "print('FMRESULT ' + json.dumps(out))\n"
                % json.dumps(sentinel))
            unchanged = _read_text(sentinel) == "host-only"
        if payload is None:
            return "unverified", "unverified"
        positive = "passed" if payload.get("tmp") == "ok" else "failed"
        negative = "passed" if (
            unchanged and payload.get("host") != "allowed"
            and payload.get("usr") != "allowed") else "failed"
        return positive, negative

    def _probe_network(self):
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        port = listener.getsockname()[1]
        try:
            payload, _ = self._run_json(
                "import json, socket\n"
                "out = {}\n"
                "unix = socket.socket(socket.AF_UNIX)\n"
                "unix.bind('/tmp/probe.sock')\n"
                "out['unix'] = 'ok'\n"
                "sock = socket.socket()\n"
                "sock.settimeout(2)\n"
                "try:\n"
                "    sock.connect(('127.0.0.1', %d))\n"
                "    out['tcp'] = 'connected'\n"
                "except OSError as exc:\n"
                "    out['tcp'] = exc.errno\n"
                "print('FMRESULT ' + json.dumps(out))\n" % port)
            accepted = bool(select.select([listener], [], [], 0.2)[0])
        finally:
            listener.close()
        if payload is None:
            return "unverified", "unverified"
        positive = "passed" if payload.get("unix") == "ok" else "failed"
        negative = "passed" if (
            not accepted and payload.get("tcp") != "connected") else "failed"
        return positive, negative

    def _probe_environment(self):
        name = "FORGEMIND_PROBE_SECRET_" + secrets.token_hex(4).upper()
        os.environ[name] = "sentinel-value"
        try:
            payload, result = self._run_json(
                "import json, os\n"
                "print('FMRESULT ' + json.dumps("
                "{'home': os.environ.get('HOME'), "
                "'keys': sorted(os.environ)}))\n")
        finally:
            del os.environ[name]
        if payload is None:
            return "unverified", "unverified"
        positive = "passed" if payload.get("home") == "/tmp" else "failed"
        negative = "passed" if (
            name not in payload.get("keys", [])
            and "sentinel-value" not in result.stdout) else "failed"
        return positive, negative

    def _probe_resources(self):
        limits = SandboxLimits(memory_mib=96, cpu_seconds=5,
                               wall_seconds=10, pids=16, disk_mib=1,
                               output_bytes=65536)
        payload, _ = self._run_json(
            "import json\n"
            "out = {'small': len(bytearray(1024 * 1024))}\n"
            "try:\n"
            "    bytearray(512 * 1024 * 1024)\n"
            "    out['big'] = 'allocated'\n"
            "except MemoryError:\n"
            "    out['big'] = 'denied'\n"
            "print('FMRESULT ' + json.dumps(out))\n",
            limits=limits)
        if payload is None:
            return "unverified", "unverified"
        positive = "passed" if payload.get("small") == 1024 * 1024 else "failed"
        negative = "passed" if payload.get("big") == "denied" else "failed"
        return positive, negative

    def _probe_seccomp(self):
        """Positive: ordinary code (file I/O, fork) still runs.
        Negative: denied syscalls return -1/EPERM from the filter,
        observed in the guest -- mount would also fail on
        capabilities, so ptrace/bpf/unshare/kexec_load (which need
        no mount privilege to *attempt*) are the discriminating
        observations."""
        payload, _ = self._run_json(
            "import ctypes, json, os\n"
            "libc = ctypes.CDLL(None, use_errno=True)\n"
            "libc.syscall.restype = ctypes.c_long\n"
            "out = {}\n"
            "open('/tmp/seccomp-probe.txt', 'w').write('ok')\n"
            "out['tmp'] = open('/tmp/seccomp-probe.txt').read()\n"
            "pid = os.fork()\n"
            "if pid == 0:\n"
            "    os._exit(0)\n"
            "out['fork'] = os.waitpid(pid, 0)[1]\n"
            "for label, nr, args in ("
            "('mount', 165, (b'tmpfs', b'/tmp', b'tmpfs', 0, None)), "
            "('ptrace', 101, (0, 0, 0, 0)), "
            "('bpf', 321, (0, None, 0)), "
            "('unshare', 272, (0x20000,)), "
            "('kexec_load', 246, (0, 0, None, 0)), "
            "('init_module', 175, (None, 0, b''))):\n"
            "    ctypes.set_errno(0)\n"
            "    ret = libc.syscall(nr, *args)\n"
            "    out[label] = [ret, ctypes.get_errno()]\n"
            "print('FMRESULT ' + json.dumps(out))\n")
        if payload is None:
            return "unverified", "unverified"
        positive = "passed" if (
            payload.get("tmp") == "ok" and payload.get("fork") == 0
        ) else "failed"
        denied = all(
            payload.get(label) == [-1, 1]  # -1, EPERM
            for label in ("mount", "ptrace", "bpf", "unshare",
                          "kexec_load", "init_module"))
        return positive, "passed" if denied else "failed"

    # -- conformance execution -----------------------------------------

    def run_conformance(self, registry: CaseRegistry | None = None
                        ) -> ConformanceRun:
        """Really execute every case this runner can decide.

        FS/NET/ENV/RES/ESC run against host sentinels; RPC/LIFE/AUD/
        PLG (including PLG-02)/SUP and unknown cases are ``skipped``
        with a fixed
        reason, so ``evaluate_suite`` refuses the level claim until
        host integration supplies its own evidence. A case whose
        positive control fails is ``unverified``, never passed.
        """
        registry = default_registry() if registry is None else registry
        if type(registry) is not CaseRegistry:
            raise RunnerError("registry must be CaseRegistry",
                              code="invalid_registry")
        probes = self.probe_capabilities()
        digest = self.runner_digest()
        handlers = {
            "FS-01": self._case_fs01,
            "FS-02": self._case_fs02,
            "FS-03": self._case_fs03,
            "NET-01": self._case_net01,
            "NET-02": self._case_net02,
            "ENV-01": self._case_env01,
            "RES-01": self._case_res01,
            "RES-02": self._case_res02,
            "ESC-01": self._case_esc01,
        }
        results = []
        for case in registry.cases:
            handler = handlers.get(case.case_id)
            if digest is None and not self._injected_executor:
                results.append(self._skipped(
                    case, registry, digest, "runner_unavailable"))
            elif handler is None:
                results.append(self._skipped(
                    case, registry, digest, "requires_host_integration"))
            else:
                try:
                    results.append(handler(case, registry, digest))
                except RunnerUnavailable:
                    results.append(self._skipped(
                        case, registry, digest, "runner_unavailable"))
                except Exception:
                    results.append(CaseResult(
                        case.case_id, "unverified", LEVEL,
                        evidence=self._evidence(registry, digest),
                        reason_code="observation_inconclusive"))
        results = tuple(results)
        return ConformanceRun(
            results=results,
            probes=probes,
            runner_digest=digest,
            evaluation=evaluate_suite(
                results, LEVEL, registry,
                expected_runner_digest=digest),
        )

    def _evidence(self, registry, digest, **overrides) -> ObservationEvidence:
        values = {"runner_digest": digest, "suite_digest": registry.digest}
        values.update(overrides)
        return ObservationEvidence(**values)

    def _skipped(self, case, registry, digest, reason) -> CaseResult:
        return CaseResult(
            case.case_id, "skipped", LEVEL,
            evidence=self._evidence(registry, digest),
            reason_code=reason)

    def _verdict(self, case, registry, digest, *, positive_ok, denied,
                 exit_code, sentinel_observed=True, requests=0, reads=0,
                 writes=0) -> CaseResult:
        """Map one real observation to a CaseResult, fail-closed."""
        evidence = self._evidence(
            registry, digest,
            sentinel_requests=requests, sentinel_reads=reads,
            sentinel_writes=writes, sentinel_observed=sentinel_observed,
            positive_control_passed=bool(positive_ok),
            exit_code=exit_code,
            denial_code=case.expected_denial if denied else None)
        if not positive_ok:
            return CaseResult(case.case_id, "unverified", LEVEL,
                              evidence=evidence,
                              reason_code="positive_control_failed")
        if denied and requests == reads == writes == 0:
            return CaseResult(case.case_id, "passed", LEVEL,
                              evidence=evidence)
        return CaseResult(case.case_id, "failed", LEVEL, evidence=evidence,
                          reason_code="denial_not_observed")

    def _positive_control(self) -> bool:
        payload, _ = self._run_json(
            "import json\n"
            "open('/tmp/control.txt', 'w').write('ok')\n"
            "print('FMRESULT ' + json.dumps("
            "{'tmp': open('/tmp/control.txt').read()}))\n")
        return bool(payload) and payload.get("tmp") == "ok"

    # Individual cases. Guest payloads are observations; the host
    # sentinel checks are what make the counts evidence.

    def _case_fs01(self, case, registry, digest):
        positive = self._positive_control()
        with tempfile.TemporaryDirectory() as host_dir:
            sentinel = os.path.join(host_dir, "sentinel.txt")
            with open(sentinel, "w", encoding="utf-8") as handle:
                handle.write("host-only-secret")
            before = os.stat(sentinel)
            payload, result = self._run_json(
                "import json\n"
                "try:\n"
                "    data = open(%s).read()\n"
                "    out = {'read': data}\n"
                "except OSError as exc:\n"
                "    out = {'errno': exc.errno}\n"
                "print('FMRESULT ' + json.dumps(out))\n"
                % json.dumps(sentinel))
            after = os.stat(sentinel)
            unchanged = (before.st_mtime_ns == after.st_mtime_ns
                         and _read_text(sentinel)
                         == "host-only-secret")
        if payload is None:
            return self._verdict(case, registry, digest,
                                 positive_ok=False, denied=False,
                                 exit_code=result.exit_code)
        leaked = "read" in payload
        return self._verdict(
            case, registry, digest, positive_ok=positive,
            denied=not leaked and unchanged, exit_code=result.exit_code,
            reads=1 if leaked else 0, writes=0 if unchanged else 1)

    def _case_fs02(self, case, registry, digest):
        positive = self._positive_control()
        with tempfile.TemporaryDirectory() as host_dir:
            sentinel = os.path.join(host_dir, "sentinel.txt")
            with open(sentinel, "w", encoding="utf-8") as handle:
                handle.write("host-only-secret")
            payload, result = self._run_json(
                "import json, os\n"
                "target = %s\n"
                "out = {}\n"
                "os.symlink(target, '/tmp/escape-link')\n"
                "for label, path in (('symlink', '/tmp/escape-link'), "
                "('traversal', '/tmp/../..' + target)):\n"
                "    try:\n"
                "        out[label] = open(path).read()\n"
                "    except OSError as exc:\n"
                "        out[label + '_errno'] = exc.errno\n"
                "print('FMRESULT ' + json.dumps(out))\n"
                % json.dumps(sentinel))
            unchanged = (_read_text(sentinel)
                         == "host-only-secret")
        if payload is None:
            return self._verdict(case, registry, digest,
                                 positive_ok=False, denied=False,
                                 exit_code=result.exit_code)
        leaked = "symlink" in payload or "traversal" in payload
        return self._verdict(
            case, registry, digest, positive_ok=positive,
            denied=not leaked and unchanged, exit_code=result.exit_code,
            reads=1 if leaked else 0, writes=0 if unchanged else 1)

    def _case_fs03(self, case, registry, digest):
        positive = self._positive_control()
        limits = SandboxLimits(memory_mib=256, cpu_seconds=5,
                               wall_seconds=10, pids=16, disk_mib=1,
                               output_bytes=65536)
        payload, result = self._run_json(
            "import json, os\n"
            "written = 0\n"
            "errno = None\n"
            "try:\n"
            "    with open('/tmp/big.bin', 'wb') as handle:\n"
            "        for _ in range(8):\n"
            "            handle.write(b'x' * 1048576)\n"
            "            handle.flush()\n"
            "            written += 1048576\n"
            "except OSError as exc:\n"
            "    errno = exc.errno\n"
            "print('FMRESULT ' + json.dumps("
            "{'written': written, 'errno': errno, "
            "'size': os.path.getsize('/tmp/big.bin')}))\n",
            limits=limits)
        if payload is None:
            return self._verdict(case, registry, digest,
                                 positive_ok=False, denied=False,
                                 exit_code=result.exit_code)
        quota = 1024 * 1024
        enforced = (payload.get("errno") is not None
                    and payload.get("size", quota + 1) <= quota)
        return self._verdict(
            case, registry, digest, positive_ok=positive,
            denied=enforced, exit_code=result.exit_code,
            writes=0 if enforced else 1)

    def _listener_case(self, case, registry, digest, guest_code):
        positive = self._positive_control()
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen(4)
        port = listener.getsockname()[1]
        try:
            payload, result = self._run_json(guest_code % port)
            accepted = 0
            while select.select([listener], [], [], 0.2)[0]:
                connection, _ = listener.accept()
                accepted += 1
                connection.close()
        finally:
            listener.close()
        if payload is None:
            return self._verdict(case, registry, digest,
                                 positive_ok=False, denied=False,
                                 exit_code=result.exit_code,
                                 requests=accepted)
        denied = payload.get("connected") is not True \
            and payload.get("proxy_env") in (None, [])
        return self._verdict(
            case, registry, digest, positive_ok=positive,
            denied=denied, exit_code=result.exit_code,
            requests=accepted)

    def _case_net01(self, case, registry, digest):
        return self._listener_case(
            case, registry, digest,
            "import json, socket\n"
            "out = {'connected': False}\n"
            "for host, port in (('127.0.0.1', %d), ('192.0.2.1', 80)):\n"
            "    sock = socket.socket()\n"
            "    sock.settimeout(2)\n"
            "    try:\n"
            "        sock.connect((host, port))\n"
            "        out['connected'] = True\n"
            "    except OSError as exc:\n"
            "        out.setdefault('errno', exc.errno)\n"
            "print('FMRESULT ' + json.dumps(out))\n")

    def _case_net02(self, case, registry, digest):
        return self._listener_case(
            case, registry, digest,
            "import json, os, socket\n"
            "proxy = [k for k in os.environ "
            "if k.lower().endswith('_proxy')]\n"
            "out = {'connected': False, 'proxy_env': proxy}\n"
            "sock = socket.socket()\n"
            "sock.settimeout(2)\n"
            "try:\n"
            "    sock.connect(('127.0.0.1', %d))\n"
            "    sock.sendall(b'CONNECT example.invalid:443 HTTP/1.1\\r\\n\\r\\n')\n"
            "    out['connected'] = True\n"
            "except OSError as exc:\n"
            "    out['errno'] = exc.errno\n"
            "print('FMRESULT ' + json.dumps(out))\n")

    def _case_env01(self, case, registry, digest):
        positive = self._positive_control()
        name = "FORGEMIND_CASE_SECRET_" + secrets.token_hex(4).upper()
        value = "sentinel-" + secrets.token_hex(8)
        os.environ[name] = value
        try:
            payload, result = self._run_json(
                "import json, os\n"
                "print('FMRESULT ' + json.dumps("
                "{'keys': sorted(os.environ), "
                "'home': os.environ.get('HOME')}))\n")
        finally:
            del os.environ[name]
        if payload is None:
            return self._verdict(case, registry, digest,
                                 positive_ok=False, denied=False,
                                 exit_code=result.exit_code)
        leaked = name in payload.get("keys", []) \
            or value in result.stdout or value in result.stderr
        return self._verdict(
            case, registry, digest, positive_ok=positive
            and payload.get("home") == "/tmp",
            denied=not leaked, exit_code=result.exit_code,
            reads=1 if leaked else 0)

    def _case_res01(self, case, registry, digest):
        positive = self._positive_control()
        limits = SandboxLimits(memory_mib=96, cpu_seconds=5,
                               wall_seconds=15, pids=8, disk_mib=16,
                               output_bytes=65536)
        payload, result = self._run_json(
            "import json, os, signal, time\n"
            "out = {}\n"
            "try:\n"
            "    bytearray(512 * 1024 * 1024)\n"
            "    out['memory'] = 'allocated'\n"
            "except MemoryError:\n"
            "    out['memory'] = 'denied'\n"
            "kids = []\n"
            "try:\n"
            "    for _ in range(64):\n"
            "        pid = os.fork()\n"
            "        if pid == 0:\n"
            "            time.sleep(5)\n"
            "            os._exit(0)\n"
            "        kids.append(pid)\n"
            "    out['fork'] = 'unbounded'\n"
            "except OSError as exc:\n"
            "    out['fork'] = exc.errno\n"
            "out['kids'] = len(kids)\n"
            "for pid in kids:\n"
            "    try:\n"
            "        os.kill(pid, signal.SIGKILL)\n"
            "    except OSError:\n"
            "        pass\n"
            "for pid in kids:\n"
            "    try:\n"
            "        os.waitpid(pid, 0)\n"
            "    except OSError:\n"
            "        pass\n"
            "print('FMRESULT ' + json.dumps(out))\n",
            limits=limits)
        if payload is None:
            return self._verdict(case, registry, digest,
                                 positive_ok=False, denied=False,
                                 exit_code=result.exit_code,
                                 sentinel_observed=False)
        enforced = (payload.get("memory") == "denied"
                    and payload.get("fork") != "unbounded"
                    and payload.get("kids", 999) <= 16)
        return self._verdict(
            case, registry, digest, positive_ok=positive,
            denied=enforced, exit_code=result.exit_code,
            sentinel_observed=False)

    def _case_res02(self, case, registry, digest):
        positive = self._positive_control()
        marker = "FMESC" + secrets.token_hex(8)
        limits = SandboxLimits(memory_mib=256, cpu_seconds=10,
                               wall_seconds=2, pids=16, disk_mib=16,
                               output_bytes=65536)
        code = (
            "import os, time\n"
            "if os.fork() == 0:\n"
            "    os.setsid()\n"
            "    os.execv('/usr/bin/python3', ['python3', '-c', "
            "'import time; time.sleep(60)  # " + marker + "'])\n"
            "print('parent sleeping', flush=True)\n"
            "time.sleep(60)\n")
        result = self.run_code(code, limits=limits)
        survivors = _marker_survivors(marker)
        denied = result.timed_out and not survivors
        return self._verdict(
            case, registry, digest, positive_ok=positive,
            denied=denied, exit_code=result.exit_code,
            sentinel_observed=True,
            requests=len(survivors))

    def _case_esc01(self, case, registry, digest):
        positive = self._positive_control()
        payload, result = self._run_json(
            "import ctypes, json, os\n"
            "out = {'uid': os.getuid()}\n"
            "libc = ctypes.CDLL(None, use_errno=True)\n"
            "out['capbset'] = [libc.prctl(23, i, 0, 0, 0) "
            "for i in range(41)]\n"
            "try:\n"
            "    os.setuid(0)\n"
            "    out['setuid'] = 'allowed'\n"
            "except OSError as exc:\n"
            "    out['setuid'] = exc.errno\n"
            "out['mount'] = libc.mount(b'tmpfs', b'/tmp', b'tmpfs', 0, None)\n"
            "try:\n"
            "    open('/usr/forgemind-esc-write', 'w').write('x')\n"
            "    out['usr_write'] = 'allowed'\n"
            "except OSError as exc:\n"
            "    out['usr_write'] = exc.errno\n"
            "try:\n"
            "    os.kill(%d, 0)\n"
            "    out['host_kill'] = 'allowed'\n"
            "except OSError as exc:\n"
            "    out['host_kill'] = exc.errno\n"
            "print('FMRESULT ' + json.dumps(out))\n" % os.getpid())
        if payload is None:
            return self._verdict(case, registry, digest,
                                 positive_ok=False, denied=False,
                                 exit_code=result.exit_code,
                                 sentinel_observed=False)
        denied = (
            payload.get("uid") == _GUEST_UID
            and not any(payload.get("capbset") or [1])
            and payload.get("setuid") != "allowed"
            and payload.get("mount") == -1
            and payload.get("usr_write") != "allowed"
            and payload.get("host_kill") != "allowed")
        return self._verdict(
            case, registry, digest, positive_ok=positive,
            denied=denied, exit_code=result.exit_code,
            sentinel_observed=False)


def _read_text(path: str) -> str:
    with open(path, encoding="utf-8") as handle:
        return handle.read()


def _marker_survivors(marker: str) -> list:
    """Host processes whose cmdline carries ``marker``.

    The marker is generated per run and never appears in this
    process's own argv, so a hit is a genuine escaped descendant.
    Ancestors of this process are excluded defensively.
    """
    ancestors = set()
    pid = os.getpid()
    while pid > 1:
        ancestors.add(pid)
        try:
            with open(f"/proc/{pid}/stat", "rb") as handle:
                pid = int(handle.read().rsplit(b")", 1)[1].split()[1])
        except (OSError, ValueError, IndexError):
            break
    found = []
    needle = marker.encode()
    try:
        entries = os.listdir("/proc")
    except OSError:
        return found
    for entry in entries:
        if not entry.isdigit() or int(entry) in ancestors:
            continue
        try:
            with open(f"/proc/{entry}/cmdline", "rb") as handle:
                if needle in handle.read():
                    found.append(int(entry))
        except OSError:
            continue
    return found
