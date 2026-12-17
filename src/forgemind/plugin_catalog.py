"""Phase 9-B: local plugin catalog, wheel staging, journal, recovery.

This module manages plugin *artifacts and catalog state only*. It never
imports, loads, or executes plugin code, and there is no runner, broker,
or isolation enforcement in this increment. ``prepare_enable`` (alias
``mark_enabled``) therefore means exactly: the artifact digests, manifest,
observer-API negotiation, and required-dependency state were re-checked
and the catalog generation was marked ``enabled`` for a future runner.
It is not an execution or sandbox claim; see docs/phase9-increment-9.2.md.

Layout under the operator-specified root::

    catalog.json          metadata, atomically replaced (the authority)
    journal.jsonl         append-only operation checkpoints (audit/intent)
    .writer.lock          single-writer flock file
    artifacts/<id>/<version>-<sha256[:16]>/{artifact.whl,payload/...}
    staging/<op-id>/      transient install staging, removed by recovery
    state/<id>/           plugin state, retained across uninstall

Crash model: metadata is committed by atomic rename; the journal records
intent and checkpoints around it. Recovery (on construction and at the
start of every mutating operation, under the writer lock) deletes
residual staging and artifact directories not referenced by committed
metadata, and quarantines entries whose referenced artifact is missing.
A residual staging or published-but-uncommitted artifact is never treated
as an enablement permit: recovery restores exactly the complete old or
the complete new generation recorded in ``catalog.json``.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import stat
import threading
import unicodedata
import uuid
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX fallback
    fcntl = None  # type: ignore[assignment]

from .plugin_manifest import (
    DEFAULT_HOST_API,
    ApiRange,
    ManifestError,
    PluginManifest,
    SemVer,
    canonical_json_bytes,
    negotiate_api,
    parse_manifest,
    validate_manifest,
)

__all__ = [
    "CATALOG_SCHEMA_VERSION",
    "MANIFEST_FILENAME",
    "CatalogEntry",
    "CatalogError",
    "CatalogLimits",
    "PluginCatalog",
    "PluginRecord",
]

CATALOG_SCHEMA_VERSION = 1
MANIFEST_FILENAME = "forgemind-plugin.json"

_STATUSES = ("installed", "disabled", "enabled", "quarantined")
# "installed" is the umbrella term in the design; a freshly installed
# plugin's concrete status is "disabled" (installed but not enabled).
_CONCRETE_STATUSES = ("disabled", "enabled", "quarantined")

_PLUGIN_ID_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}")
_SHA256_RE = re.compile(r"[0-9a-f]{64}")
_REASON_RE = re.compile(r"[a-z][a-z0-9_]{0,63}")
_DRIVE_RE = re.compile(r"[A-Za-z]:")

_MAX_METADATA_BYTES = 32 * 1024 * 1024
_MAX_JOURNAL_BYTES = 64 * 1024 * 1024
_MAX_PLUGINS = 1024
_CHUNK = 64 * 1024

_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_O_DIRECTORY = getattr(os, "O_DIRECTORY", 0)


class CatalogError(ValueError):
    """A catalog operation failed; ``code`` is a fixed error code.

    Codes: invalid_root, symlink_rejected, path_traversal,
    unsupported_artifact, invalid_wheel, unsafe_entry, duplicate_entry,
    pth_rejected, artifact_too_large, too_many_entries, manifest_missing,
    manifest_invalid, entrypoint_missing, source_conflict,
    digest_mismatch, artifact_missing, not_found, invalid_state,
    dependency_in_use, dependency_missing, dependency_not_enabled,
    dependency_version_mismatch, capability_unavailable, api_mismatch,
    lock_conflict, catalog_corrupt, no_rollback_target, invalid_limits,
    io_error.
    """

    def __init__(self, message: str, *, code: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True, slots=True)
class CatalogLimits:
    """Install-time caps. Defaults follow the Phase 9 design (128 MiB
    total unpacked); smaller values are accepted for tests/operators."""

    max_unpacked_bytes: int = 128 * 1024 * 1024
    max_wheel_bytes: int = 144 * 1024 * 1024
    max_file_bytes: int = 128 * 1024 * 1024
    max_entries: int = 4096

    def __post_init__(self) -> None:
        caps = {
            "max_unpacked_bytes": 1024 * 1024 * 1024,
            "max_wheel_bytes": 1024 * 1024 * 1024,
            "max_file_bytes": 1024 * 1024 * 1024,
            "max_entries": 100_000,
        }
        for name, cap in caps.items():
            value = getattr(self, name)
            if type(value) is not int or not 1 <= value <= cap:
                raise CatalogError(
                    f"limits.{name} must be an integer in 1..{cap}",
                    code="invalid_limits",
                )


@dataclass(frozen=True, slots=True)
class PluginRecord:
    """One installed artifact version (immutable once published)."""

    plugin_id: str
    version: str
    sha256: str
    size: int
    manifest_sha256: str
    manifest: PluginManifest
    artifact_path: Path
    active: bool


@dataclass(frozen=True, slots=True)
class CatalogEntry:
    plugin_id: str
    status: str  # disabled | enabled | quarantined
    active_version: str
    versions: tuple[PluginRecord, ...]
    known_good: tuple[tuple[str, str], ...]  # (version, sha256), oldest first
    quarantine_reason: str | None = None

    @property
    def active(self) -> PluginRecord:
        for record in self.versions:
            if record.version == self.active_version:
                return record
        raise KeyError(self.active_version)  # metadata validation prevents this


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        written = os.write(fd, view)
        view = view[written:]


def _fsync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | _O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _remove_tree(path: Path) -> None:
    """Delete a file/dir tree without following symlinks; read-only
    artifact trees are made writable on the way down."""
    info = os.lstat(path)
    if not stat.S_ISDIR(info.st_mode):
        os.unlink(path)
        return
    os.chmod(path, 0o700)
    with os.scandir(path) as entries:
        for entry in entries:
            _remove_tree(Path(entry.path))
    os.rmdir(path)


def _validate_entry_name(name: str) -> tuple[str, ...]:
    """Validate one zip entry name; return its path components.

    Rejects absolute/drive/UNC forms, backslashes, NUL/control characters,
    and empty, ``.`` or ``..`` components. Directory entries (trailing
    ``/``) return the directory components.
    """
    if not name or len(name) > 1024 or "\x00" in name or "\\" in name:
        raise CatalogError(f"unsafe zip entry name {name!r}", code="unsafe_entry")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in name):
        raise CatalogError(f"unsafe zip entry name {name!r}", code="unsafe_entry")
    if name.startswith("/") or _DRIVE_RE.match(name):
        raise CatalogError(
            f"absolute zip entry path {name!r}", code="path_traversal"
        )
    is_dir = name.endswith("/")
    body = name[:-1] if is_dir else name
    parts = tuple(body.split("/"))
    if any(part in ("", ".", "..") for part in parts):
        raise CatalogError(
            f"zip entry path traversal or empty component {name!r}",
            code="path_traversal",
        )
    return parts


class PluginCatalog:
    """A local, single-writer plugin catalog rooted at an operator path.

    Construction validates/creates the layout and runs crash recovery
    under the writer lock; a second live writer therefore makes
    construction (and every mutating operation) fail with
    ``lock_conflict`` rather than racing. Read-only ``get``/``list_plugins``
    read the atomically-replaced metadata snapshot without the lock.
    """

    def __init__(
        self,
        root: str | Path,
        *,
        limits: CatalogLimits | None = None,
        host_api: ApiRange = DEFAULT_HOST_API,
    ) -> None:
        if not isinstance(root, (str, Path)) or not str(root) or "\x00" in str(root):
            raise CatalogError("catalog root must be a nonempty path", code="invalid_root")
        if limits is not None and type(limits) is not CatalogLimits:
            raise CatalogError("limits must be CatalogLimits", code="invalid_limits")
        if type(host_api) is not ApiRange:
            raise CatalogError("host_api must be an ApiRange", code="api_mismatch")
        self.root = Path(root)
        self.limits = limits or CatalogLimits()
        self.host_api = host_api
        self._lock_state = threading.local()
        self._journal_seq = 0
        self._prepare_layout()
        with self.writer_lock():
            self._recover_locked()

    # -- layout / root validation -------------------------------------------

    @property
    def _metadata_path(self) -> Path:
        return self.root / "catalog.json"

    @property
    def _journal_path(self) -> Path:
        return self.root / "journal.jsonl"

    @property
    def _lock_path(self) -> Path:
        return self.root / ".writer.lock"

    def _check_dir(self, path: Path, what: str) -> None:
        info = os.lstat(path)
        if stat.S_ISLNK(info.st_mode):
            raise CatalogError(f"{what} is a symlink: {path}", code="symlink_rejected")
        if not stat.S_ISDIR(info.st_mode):
            raise CatalogError(f"{what} is not a directory: {path}", code="invalid_root")

    def _prepare_layout(self) -> None:
        if os.path.lexists(self.root):
            self._check_dir(self.root, "catalog root")
        else:
            os.makedirs(self.root, mode=0o700)
            self._check_dir(self.root, "catalog root")
        for name in ("artifacts", "staging", "state"):
            sub = self.root / name
            if os.path.lexists(sub):
                self._check_dir(sub, f"catalog {name} directory")
            else:
                os.mkdir(sub, 0o700)
        for path, what in (
            (self._metadata_path, "catalog metadata"),
            (self._journal_path, "catalog journal"),
            (self._lock_path, "catalog writer lock"),
        ):
            if os.path.lexists(path):
                info = os.lstat(path)
                if stat.S_ISLNK(info.st_mode):
                    raise CatalogError(
                        f"{what} is a symlink: {path}", code="symlink_rejected"
                    )
                if not stat.S_ISREG(info.st_mode):
                    raise CatalogError(
                        f"{what} is not a regular file: {path}", code="invalid_root"
                    )

    def _recheck_layout(self) -> None:
        self._check_dir(self.root, "catalog root")
        for name in ("artifacts", "staging", "state"):
            self._check_dir(self.root / name, f"catalog {name} directory")

    # -- single-writer lock ---------------------------------------------------

    @contextlib.contextmanager
    def writer_lock(self):
        """Hold the catalog's single-writer lock (re-entrant per thread).

        Exposed so an operator/test can batch operations or prove lock
        conflicts; every mutating method acquires it internally. The lock
        is advisory (flock): it excludes cooperating writers, and a crashed
        writer's lock is released by the OS.
        """
        depth = getattr(self._lock_state, "depth", 0)
        if depth:
            self._lock_state.depth = depth + 1
            try:
                yield
            finally:
                self._lock_state.depth = depth
            return
        self._recheck_layout()
        if fcntl is None:  # pragma: no cover - non-POSIX fallback
            yield from self._excl_lock()
            return
        try:
            fd = os.open(
                self._lock_path, os.O_RDWR | os.O_CREAT | _O_NOFOLLOW, 0o600
            )
        except OSError as exc:
            code = "symlink_rejected" if exc.errno == 40 else "io_error"  # ELOOP
            raise CatalogError(f"cannot open writer lock: {exc}", code=code) from None
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise CatalogError(
                    "writer lock file is not a plain regular file",
                    code="symlink_rejected",
                )
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                raise CatalogError(
                    "another writer holds the catalog lock", code="lock_conflict"
                ) from None
            self._lock_state.depth = 1
            try:
                yield
            finally:
                self._lock_state.depth = 0
                fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)

    def _excl_lock(self):  # pragma: no cover - non-POSIX fallback
        try:
            fd = os.open(
                self._lock_path,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | _O_NOFOLLOW,
                0o600,
            )
        except FileExistsError:
            raise CatalogError(
                "another writer holds the catalog lock", code="lock_conflict"
            ) from None
        os.close(fd)
        self._lock_state.depth = 1
        try:
            yield
        finally:
            self._lock_state.depth = 0
            with contextlib.suppress(FileNotFoundError):
                os.unlink(self._lock_path)

    # -- journal ---------------------------------------------------------------

    def _journal_append(self, op_id: str, op: str, phase: str, **fields) -> None:
        self._journal_seq += 1
        record = {
            "seq": self._journal_seq,
            "ts": _now(),
            "op_id": op_id,
            "op": op,
            "phase": phase,
        }
        record.update({k: v for k, v in fields.items() if v is not None})
        line = canonical_json_bytes(record) + b"\n"
        fd = os.open(
            self._journal_path,
            os.O_WRONLY | os.O_CREAT | os.O_APPEND | _O_NOFOLLOW,
            0o600,
        )
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise CatalogError("journal is not a regular file", code="catalog_corrupt")
            _write_all(fd, line)
            os.fsync(fd)
        finally:
            os.close(fd)
        _fsync_dir(self.root)

    def _load_journal(self) -> list[dict]:
        """Parse the journal; a torn final line (crash mid-append) is
        truncated, corruption anywhere else fails closed."""
        if not os.path.lexists(self._journal_path):
            self._journal_seq = 0
            return []
        fd = os.open(self._journal_path, os.O_RDONLY | _O_NOFOLLOW)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise CatalogError("journal is not a regular file", code="catalog_corrupt")
            raw = b""
            while True:
                chunk = os.read(fd, _CHUNK)
                if not chunk:
                    break
                raw += chunk
                if len(raw) > _MAX_JOURNAL_BYTES:
                    raise CatalogError("journal exceeds size cap", code="catalog_corrupt")
        finally:
            os.close(fd)
        records: list[dict] = []
        if not raw:
            self._journal_seq = 0
            return records
        lines = raw.split(b"\n")
        torn = lines[-1] != b""
        body = lines[:-1] if not torn else lines
        good_bytes = 0
        for index, line in enumerate(body):
            is_last = index == len(body) - 1
            try:
                record = json.loads(line.decode("utf-8"))
                if type(record) is not dict or type(record.get("seq")) is not int \
                        or type(record.get("op_id")) is not str \
                        or type(record.get("phase")) is not str:
                    raise ValueError("bad journal record")
            except (ValueError, UnicodeDecodeError):
                if is_last and torn:
                    break  # torn tail from a crash mid-append; truncate below
                raise CatalogError(
                    f"journal line {index + 1} is corrupt", code="catalog_corrupt"
                ) from None
            records.append(record)
            good_bytes += len(line) + 1
        if good_bytes < len(raw):
            fd = os.open(self._journal_path, os.O_WRONLY | _O_NOFOLLOW)
            try:
                os.ftruncate(fd, good_bytes)
                os.fsync(fd)
            finally:
                os.close(fd)
        elif torn and records:
            # Final record landed without its newline; terminate it so the
            # next append cannot concatenate onto the same line.
            fd = os.open(
                self._journal_path, os.O_WRONLY | os.O_APPEND | _O_NOFOLLOW)
            try:
                _write_all(fd, b"\n")
                os.fsync(fd)
            finally:
                os.close(fd)
        self._journal_seq = records[-1]["seq"] if records else 0
        return records

    # -- metadata ---------------------------------------------------------------

    def _empty_metadata(self) -> dict:
        return {"schema_version": CATALOG_SCHEMA_VERSION, "generation": 0, "plugins": {}}

    def _write_metadata(self, metadata: dict, op_id: str) -> None:
        tmp = self.root / f"catalog.json.tmp-{op_id}"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _O_NOFOLLOW, 0o600)
        try:
            _write_all(fd, canonical_json_bytes(metadata) + b"\n")
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp, self._metadata_path)
        _fsync_dir(self.root)

    def _load_metadata(self) -> dict | None:
        """Validated metadata, or None if no catalog file exists yet."""
        if not os.path.lexists(self._metadata_path):
            return None
        fd = os.open(self._metadata_path, os.O_RDONLY | _O_NOFOLLOW)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_size > _MAX_METADATA_BYTES:
                raise CatalogError("catalog metadata is not a bounded regular file",
                                   code="catalog_corrupt")
            raw = b""
            while True:
                chunk = os.read(fd, _CHUNK)
                if not chunk:
                    break
                raw += chunk
        finally:
            os.close(fd)
        try:
            metadata = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise CatalogError("catalog metadata is not valid JSON",
                               code="catalog_corrupt") from None
        self._validate_metadata(metadata)
        return metadata

    def _validate_metadata(self, metadata: object) -> None:
        def corrupt(msg: str) -> CatalogError:
            return CatalogError(f"catalog metadata corrupt: {msg}", code="catalog_corrupt")

        if type(metadata) is not dict or set(metadata) != {
            "schema_version", "generation", "plugins",
        }:
            raise corrupt("unexpected top-level shape")
        if metadata["schema_version"] != CATALOG_SCHEMA_VERSION:
            raise corrupt("unsupported schema_version")
        generation = metadata["generation"]
        if type(generation) is not int or generation < 0:
            raise corrupt("bad generation")
        plugins = metadata["plugins"]
        if type(plugins) is not dict or len(plugins) > _MAX_PLUGINS:
            raise corrupt("bad plugins map")
        for plugin_id, entry in plugins.items():
            if type(plugin_id) is not str or not _PLUGIN_ID_RE.fullmatch(plugin_id):
                raise corrupt(f"bad plugin_id {plugin_id!r}")
            if type(entry) is not dict or set(entry) != {
                "status", "active_version", "versions", "known_good",
                "quarantine_reason",
            }:
                raise corrupt(f"bad entry shape for {plugin_id}")
            if entry["status"] not in _CONCRETE_STATUSES:
                raise corrupt(f"bad status for {plugin_id}")
            reason = entry["quarantine_reason"]
            if entry["status"] == "quarantined":
                if type(reason) is not str or not _REASON_RE.fullmatch(reason):
                    raise corrupt(f"bad quarantine_reason for {plugin_id}")
            elif reason is not None:
                raise corrupt(f"quarantine_reason set while not quarantined: {plugin_id}")
            versions = entry["versions"]
            if type(versions) is not dict or not versions:
                raise corrupt(f"no versions for {plugin_id}")
            if entry["active_version"] not in versions:
                raise corrupt(f"active_version not installed for {plugin_id}")
            for version, record in versions.items():
                self._validate_record(plugin_id, version, record)
            known_good = entry["known_good"]
            if type(known_good) is not list or len(known_good) > 1024:
                raise corrupt(f"bad known_good for {plugin_id}")
            for item in known_good:
                if type(item) is not dict or set(item) != {"version", "sha256"} \
                        or item["version"] not in versions \
                        or versions[item["version"]]["sha256"] != item["sha256"]:
                    raise corrupt(f"known_good does not match a version for {plugin_id}")

    def _validate_record(self, plugin_id: str, version: object, record: object) -> None:
        def corrupt(msg: str) -> CatalogError:
            return CatalogError(f"catalog metadata corrupt: {msg}", code="catalog_corrupt")

        if type(record) is not dict or set(record) != {
            "version", "sha256", "size", "manifest_sha256", "manifest",
            "artifact", "files",
        }:
            raise corrupt(f"bad record shape for {plugin_id} {version}")
        if record["version"] != version or type(version) is not str:
            raise corrupt(f"version key mismatch for {plugin_id}")
        try:
            SemVer.parse(version)
        except ManifestError:
            raise corrupt(f"bad version for {plugin_id}") from None
        if type(record["sha256"]) is not str or not _SHA256_RE.fullmatch(record["sha256"]):
            raise corrupt(f"bad sha256 for {plugin_id} {version}")
        if type(record["size"]) is not int or record["size"] <= 0:
            raise corrupt(f"bad size for {plugin_id} {version}")
        expected_artifact = f"artifacts/{plugin_id}/{version}-{record['sha256'][:16]}"
        if record["artifact"] != expected_artifact:
            raise corrupt(f"artifact path mismatch for {plugin_id} {version}")
        try:
            manifest = validate_manifest(record["manifest"])
        except (ManifestError, TypeError, AttributeError):
            raise corrupt(f"stored manifest invalid for {plugin_id} {version}") from None
        if manifest.plugin_id != plugin_id or str(manifest.version) != version:
            raise corrupt(f"stored manifest identity mismatch for {plugin_id} {version}")
        if record["manifest_sha256"] != manifest.manifest_sha256:
            raise corrupt(f"manifest_sha256 mismatch for {plugin_id} {version}")
        files = record["files"]
        if type(files) is not dict or not files or len(files) > 100_000:
            raise corrupt(f"bad files map for {plugin_id} {version}")
        for relpath, digest in files.items():
            if type(relpath) is not str or type(digest) is not str \
                    or not _SHA256_RE.fullmatch(digest):
                raise corrupt(f"bad file digest for {plugin_id} {version}")
            try:
                _validate_entry_name(relpath)
            except CatalogError:
                raise corrupt(f"unsafe stored file path {relpath!r}") from None
            if relpath.endswith("/"):
                raise corrupt(f"stored file path is a directory {relpath!r}")
        if MANIFEST_FILENAME not in files:
            raise corrupt(f"manifest file missing from record for {plugin_id} {version}")

    # -- recovery -----------------------------------------------------------------

    def recover(self) -> dict:
        """Run crash recovery under the writer lock; return a report dict."""
        with self.writer_lock():
            return self._recover_locked()

    def _recover_locked(self) -> dict:
        self._recheck_layout()
        journal = self._load_journal()
        metadata = self._load_metadata()
        if metadata is None:
            # Fresh root only if nothing else claims prior state; artifacts
            # or a journal without metadata is corruption, not emptiness.
            leftovers = []
            for name in ("artifacts", "state"):
                with os.scandir(self.root / name) as entries:
                    leftovers.extend(entry.name for entry in entries)
            if leftovers or journal:
                raise CatalogError(
                    "catalog metadata missing but artifacts/state/journal exist",
                    code="catalog_corrupt",
                )
            metadata = self._empty_metadata()
            self._write_metadata(metadata, uuid.uuid4().hex)
        report = {
            "removed_staging": 0,
            "removed_artifacts": 0,
            "removed_temps": 0,
            "quarantined": [],
            "incomplete_ops": 0,
        }
        # Residual staging is never an enablement permit: delete it all.
        with os.scandir(self.root / "staging") as entries:
            staging = [Path(entry.path) for entry in entries]
        for path in staging:
            _remove_tree(path)
            report["removed_staging"] += 1
        with os.scandir(self.root) as entries:
            temps = [Path(entry.path) for entry in entries
                     if entry.name.startswith("catalog.json.tmp-")]
        for path in temps:
            _remove_tree(path)
            report["removed_temps"] += 1
        # Published-but-uncommitted (or uninstalled-but-not-yet-deleted)
        # artifact dirs are unreferenced by committed metadata: remove.
        referenced = {
            record["artifact"]
            for entry in metadata["plugins"].values()
            for record in entry["versions"].values()
        }
        with os.scandir(self.root / "artifacts") as entries:
            plugin_dirs = [Path(entry.path) for entry in entries]
        for plugin_dir in plugin_dirs:
            info = os.lstat(plugin_dir)
            if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
                _remove_tree(plugin_dir)
                report["removed_artifacts"] += 1
                continue
            with os.scandir(plugin_dir) as entries:
                version_dirs = [Path(entry.path) for entry in entries]
            for version_dir in version_dirs:
                rel = f"artifacts/{plugin_dir.name}/{version_dir.name}"
                if rel not in referenced:
                    _remove_tree(version_dir)
                    report["removed_artifacts"] += 1
            with os.scandir(plugin_dir) as entries:
                if not any(entries):
                    os.rmdir(plugin_dir)
        # Referenced but missing artifact: quarantine, never enable.
        changed = False
        for plugin_id, entry in metadata["plugins"].items():
            active = entry["versions"][entry["active_version"]]
            if entry["status"] != "quarantined" and not os.path.lexists(
                self.root / active["artifact"]
            ):
                entry["status"] = "quarantined"
                entry["quarantine_reason"] = "artifact_missing"
                report["quarantined"].append(plugin_id)
                changed = True
        if changed:
            metadata["generation"] += 1
            self._write_metadata(metadata, uuid.uuid4().hex)
        terminal = {"committed", "aborted", "recovered"}
        phases: dict[str, str] = {}
        ops: dict[str, str] = {}
        for record in journal:
            phases[record["op_id"]] = record["phase"]
            if type(record.get("op")) is str:
                ops[record["op_id"]] = record["op"]
        for op_id, phase in phases.items():
            if phase not in terminal:
                report["incomplete_ops"] += 1
                self._journal_append(
                    op_id, ops.get(op_id, "unknown"), "recovered",
                    generation=metadata["generation"],
                )
        return report

    # -- read views -----------------------------------------------------------------

    def _entry_view(self, plugin_id: str, entry: dict) -> CatalogEntry:
        records = []
        for version in sorted(entry["versions"], key=lambda v: SemVer.parse(v)):
            record = entry["versions"][version]
            records.append(PluginRecord(
                plugin_id=plugin_id,
                version=version,
                sha256=record["sha256"],
                size=record["size"],
                manifest_sha256=record["manifest_sha256"],
                manifest=validate_manifest(record["manifest"]),
                artifact_path=self.root / record["artifact"],
                active=version == entry["active_version"],
            ))
        return CatalogEntry(
            plugin_id=plugin_id,
            status=entry["status"],
            active_version=entry["active_version"],
            versions=tuple(records),
            known_good=tuple(
                (item["version"], item["sha256"]) for item in entry["known_good"]
            ),
            quarantine_reason=entry["quarantine_reason"],
        )

    def get(self, plugin_id: str) -> CatalogEntry | None:
        metadata = self._load_metadata()
        if metadata is None or plugin_id not in metadata["plugins"]:
            return None
        return self._entry_view(plugin_id, metadata["plugins"][plugin_id])

    def list_plugins(self) -> tuple[CatalogEntry, ...]:
        metadata = self._load_metadata()
        if metadata is None:
            return ()
        return tuple(
            self._entry_view(plugin_id, metadata["plugins"][plugin_id])
            for plugin_id in sorted(metadata["plugins"])
        )

    def state_dir(self, plugin_id: str) -> Path:
        """The plugin's retained state directory (created at install).

        State is data only; nothing here executes or interprets it.
        """
        if type(plugin_id) is not str or not _PLUGIN_ID_RE.fullmatch(plugin_id):
            raise CatalogError(f"invalid plugin_id {plugin_id!r}", code="not_found")
        path = self.root / "state" / plugin_id
        if os.path.lexists(path):
            self._check_dir(path, "plugin state directory")
        return path

    # -- wheel staging ---------------------------------------------------------------

    def _stage_wheel(self, source: Path, stage_dir: Path) -> tuple[str, int]:
        """Copy the operator's wheel into staging, hashing the exact bytes
        that will be validated (no hash-then-reopen substitution window)."""
        if source.suffix != ".whl" or source.name == ".whl":
            raise CatalogError(
                "only a local .whl wheel file is accepted "
                "(sdist/VCS/editable installs are refused)",
                code="unsupported_artifact",
            )
        info = os.lstat(source)
        if stat.S_ISLNK(info.st_mode):
            raise CatalogError(f"wheel path is a symlink: {source}",
                               code="symlink_rejected")
        if not stat.S_ISREG(info.st_mode):
            raise CatalogError(f"wheel path is not a regular file: {source}",
                               code="unsupported_artifact")
        if info.st_size <= 0 or info.st_size > self.limits.max_wheel_bytes:
            raise CatalogError("wheel file size out of bounds", code="artifact_too_large")
        staged = stage_dir / "artifact.whl"
        digest = hashlib.sha256()
        total = 0
        src_fd = os.open(source, os.O_RDONLY | _O_NOFOLLOW)
        try:
            if not stat.S_ISREG(os.fstat(src_fd).st_mode):
                raise CatalogError("wheel is not a regular file",
                                   code="unsupported_artifact")
            dst_fd = os.open(
                staged, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _O_NOFOLLOW, 0o600
            )
            try:
                while True:
                    chunk = os.read(src_fd, _CHUNK)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > self.limits.max_wheel_bytes:
                        raise CatalogError("wheel file exceeds size cap",
                                           code="artifact_too_large")
                    digest.update(chunk)
                    _write_all(dst_fd, chunk)
                os.fsync(dst_fd)
            finally:
                os.close(dst_fd)
        finally:
            os.close(src_fd)
        if total <= 0:
            raise CatalogError("wheel file is empty", code="invalid_wheel")
        return digest.hexdigest(), total

    def _extract_wheel(self, staged_wheel: Path, payload: Path) -> dict[str, str]:
        """Validate and extract a staged wheel; return {relpath: sha256}.

        Manual streaming extraction via directory fds with O_EXCL|O_NOFOLLOW:
        declared sizes are never trusted, actual bytes are capped, and no
        entry can create a symlink/hardlink/device or escape the payload.
        Zip has no hardlink entry type; symlink/non-regular unix modes are
        rejected and every extracted file is a fresh regular file.
        """
        try:
            archive = zipfile.ZipFile(staged_wheel)
        except (zipfile.BadZipFile, OSError, EOFError) as exc:
            raise CatalogError(f"not a valid wheel zip: {exc}",
                               code="invalid_wheel") from None
        with archive:
            infos = archive.infolist()
            if len(infos) > self.limits.max_entries:
                raise CatalogError(
                    f"wheel has {len(infos)} entries, cap is {self.limits.max_entries}",
                    code="too_many_entries",
                )
            if not infos:
                raise CatalogError("wheel is empty", code="invalid_wheel")
            seen_raw: set[str] = set()
            seen_folded: set[str] = set()
            declared_total = 0
            manifest_count = 0
            dist_infos: set[str] = set()
            dist_files: set[str] = set()
            plan: list[tuple[zipfile.ZipInfo, tuple[str, ...], bool]] = []
            for info in infos:
                name = info.filename
                parts = _validate_entry_name(name)
                is_dir = name.endswith("/")
                if name in seen_raw:
                    raise CatalogError(f"duplicate zip entry {name!r}",
                                       code="duplicate_entry")
                seen_raw.add(name)
                folded = unicodedata.normalize("NFC", name).casefold()
                if folded in seen_folded:
                    raise CatalogError(
                        f"zip entry collides after normalization {name!r}",
                        code="duplicate_entry",
                    )
                seen_folded.add(folded)
                basename = parts[-1].lower()
                if basename.endswith(".pth") or basename.endswith(".egg-link"):
                    raise CatalogError(
                        f".pth/.egg-link entries are refused: {name!r}",
                        code="pth_rejected",
                    )
                if info.flag_bits & 0x1:
                    raise CatalogError(f"encrypted zip entry {name!r}",
                                       code="unsafe_entry")
                if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                    raise CatalogError(
                        f"unsupported compression for {name!r}", code="unsafe_entry"
                    )
                if info.create_system == 3:  # unix modes present
                    mode = info.external_attr >> 16
                    kind = stat.S_IFMT(mode)
                    if kind and kind not in (stat.S_IFREG, stat.S_IFDIR):
                        raise CatalogError(
                            f"non-regular zip entry {name!r} (symlink/device/fifo)",
                            code="unsafe_entry",
                        )
                    if kind == stat.S_IFDIR and not is_dir:
                        raise CatalogError(f"directory mode on file entry {name!r}",
                                           code="unsafe_entry")
                    if kind == stat.S_IFREG and is_dir:
                        raise CatalogError(f"file mode on directory entry {name!r}",
                                           code="unsafe_entry")
                if is_dir:
                    if info.file_size:
                        raise CatalogError(f"directory entry with data {name!r}",
                                           code="unsafe_entry")
                else:
                    if info.file_size < 0 or info.file_size > self.limits.max_file_bytes:
                        raise CatalogError(f"entry too large {name!r}",
                                           code="artifact_too_large")
                    declared_total += info.file_size
                    if declared_total > self.limits.max_unpacked_bytes:
                        raise CatalogError(
                            "declared unpacked size exceeds cap (zip bomb guard)",
                            code="artifact_too_large",
                        )
                if parts[-1] == MANIFEST_FILENAME:
                    manifest_count += 1
                    if len(parts) != 1:
                        raise CatalogError(
                            "forgemind-plugin.json must be at the wheel root",
                            code="manifest_invalid",
                        )
                if len(parts) >= 2 and parts[0].endswith(".dist-info"):
                    dist_infos.add(parts[0])
                    if len(parts) == 2:
                        dist_files.add(parts[1])
                plan.append((info, parts, is_dir))
            if manifest_count == 0:
                raise CatalogError(
                    "wheel has no root forgemind-plugin.json", code="manifest_missing"
                )
            if len(dist_infos) != 1 or not {"WHEEL", "METADATA", "RECORD"} <= dist_files:
                raise CatalogError(
                    "wheel must contain exactly one .dist-info with "
                    "WHEEL/METADATA/RECORD",
                    code="invalid_wheel",
                )
            files: dict[str, str] = {}
            actual_total = 0
            dir_fds: dict[tuple[str, ...], int] = {(): os.open(
                payload, os.O_RDONLY | _O_DIRECTORY | _O_NOFOLLOW)}

            def dir_fd(parts: tuple[str, ...]) -> int:
                if parts in dir_fds:
                    return dir_fds[parts]
                parent = dir_fd(parts[:-1])
                with contextlib.suppress(FileExistsError):
                    os.mkdir(parts[-1], 0o700, dir_fd=parent)
                try:
                    fd = os.open(
                        parts[-1],
                        os.O_RDONLY | _O_DIRECTORY | _O_NOFOLLOW,
                        dir_fd=parent,
                    )
                except OSError:
                    raise CatalogError(
                        "payload path conflicts with a file entry",
                        code="unsafe_entry",
                    ) from None
                if not stat.S_ISDIR(os.fstat(fd).st_mode):
                    os.close(fd)
                    raise CatalogError("payload path is not a directory",
                                       code="unsafe_entry")
                dir_fds[parts] = fd
                return fd

            try:
                for info, parts, is_dir in plan:
                    if is_dir:
                        dir_fd(parts)
                        continue
                    parent = dir_fd(parts[:-1])
                    try:
                        fd = os.open(
                            parts[-1],
                            os.O_WRONLY | os.O_CREAT | os.O_EXCL | _O_NOFOLLOW,
                            0o600,
                            dir_fd=parent,
                        )
                    except OSError:
                        raise CatalogError(
                            f"payload path conflict for {info.filename!r}",
                            code="unsafe_entry",
                        ) from None
                    digest = hashlib.sha256()
                    count = 0
                    try:
                        try:
                            with archive.open(info) as stream:
                                while True:
                                    chunk = stream.read(_CHUNK)
                                    if not chunk:
                                        break
                                    count += len(chunk)
                                    actual_total += len(chunk)
                                    if count > self.limits.max_file_bytes or \
                                            actual_total > self.limits.max_unpacked_bytes:
                                        raise CatalogError(
                                            "actual unpacked size exceeds cap "
                                            "(zip bomb guard)",
                                            code="artifact_too_large",
                                        )
                                    digest.update(chunk)
                                    _write_all(fd, chunk)
                        except CatalogError:
                            raise
                        except Exception as exc:  # CRC, zlib, truncated data
                            raise CatalogError(
                                f"cannot extract {info.filename!r}: {exc}",
                                code="invalid_wheel",
                            ) from None
                        if count != info.file_size:
                            raise CatalogError(
                                f"entry size mismatch {info.filename!r}",
                                code="invalid_wheel",
                            )
                        os.fsync(fd)
                        os.fchmod(fd, 0o444)
                    finally:
                        os.close(fd)
                    files["/".join(parts)] = digest.hexdigest()
            finally:
                for fd in dir_fds.values():
                    os.close(fd)
            return files

    def _seal_tree_readonly(self, path: Path) -> None:
        """Files 0444 (already), directories 0555, bottom-up, then fsync."""
        info = os.lstat(path)
        if stat.S_ISDIR(info.st_mode):
            with os.scandir(path) as entries:
                children = [Path(entry.path) for entry in entries]
            for child in children:
                self._seal_tree_readonly(child)
            os.chmod(path, 0o555)
            _fsync_dir(path)
        elif stat.S_ISREG(info.st_mode):
            os.chmod(path, 0o444)
        else:
            raise CatalogError(f"unexpected staged node {path}", code="unsafe_entry")

    # -- artifact verification ---------------------------------------------------------

    def _verify_artifact(self, plugin_id: str, record: dict) -> PluginManifest:
        """Recompute wheel + payload digests against the catalog record.

        Raises digest_mismatch/artifact_missing; never imports anything.
        """
        artifact_dir = self.root / record["artifact"]
        if not os.path.lexists(artifact_dir):
            raise CatalogError(f"artifact missing for {plugin_id} {record['version']}",
                               code="artifact_missing")
        for path in (self.root / "artifacts" / plugin_id, artifact_dir,
                     artifact_dir / "payload"):
            if not os.path.lexists(path):
                raise CatalogError(f"artifact incomplete for {plugin_id}",
                                   code="artifact_missing")
            info = os.lstat(path)
            if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
                raise CatalogError(f"artifact path is not a plain directory: {path}",
                                   code="digest_mismatch")
        wheel = artifact_dir / "artifact.whl"
        digest, size = self._hash_regular_file(wheel)
        if digest != record["sha256"] or size != record["size"]:
            raise CatalogError(
                f"wheel digest changed for {plugin_id} {record['version']}",
                code="digest_mismatch",
            )
        payload = artifact_dir / "payload"
        found: dict[str, str] = {}
        stack: list[tuple[Path, str]] = [(payload, "")]
        while stack:
            directory, prefix = stack.pop()
            with os.scandir(directory) as entries:
                for entry in entries:
                    rel = f"{prefix}{entry.name}"
                    info = os.lstat(entry.path)
                    if stat.S_ISLNK(info.st_mode):
                        raise CatalogError(f"symlink in artifact payload: {rel}",
                                           code="digest_mismatch")
                    if stat.S_ISDIR(info.st_mode):
                        stack.append((Path(entry.path), rel + "/"))
                    elif stat.S_ISREG(info.st_mode):
                        found[rel] = self._hash_regular_file(Path(entry.path))[0]
                    else:
                        raise CatalogError(f"non-regular file in payload: {rel}",
                                           code="digest_mismatch")
        if found != record["files"]:
            raise CatalogError(
                f"payload files changed for {plugin_id} {record['version']}",
                code="digest_mismatch",
            )
        manifest_bytes = self._read_bounded(payload / MANIFEST_FILENAME, 64 * 1024)
        try:
            manifest = parse_manifest(manifest_bytes)
        except ManifestError as exc:
            raise CatalogError(f"stored manifest no longer parses: {exc}",
                               code="digest_mismatch") from None
        if manifest.manifest_sha256 != record["manifest_sha256"] \
                or manifest.plugin_id != plugin_id \
                or str(manifest.version) != record["version"]:
            raise CatalogError(f"manifest digest changed for {plugin_id}",
                               code="digest_mismatch")
        return manifest

    def _hash_regular_file(self, path: Path) -> tuple[str, int]:
        if not os.path.lexists(path):
            raise CatalogError(f"file missing: {path}", code="artifact_missing")
        info = os.lstat(path)
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
            raise CatalogError(f"not a plain regular file: {path}",
                               code="digest_mismatch")
        digest = hashlib.sha256()
        total = 0
        fd = os.open(path, os.O_RDONLY | _O_NOFOLLOW)
        try:
            while True:
                chunk = os.read(fd, _CHUNK)
                if not chunk:
                    break
                total += len(chunk)
                digest.update(chunk)
        finally:
            os.close(fd)
        return digest.hexdigest(), total

    def _read_bounded(self, path: Path, cap: int) -> bytes:
        fd = os.open(path, os.O_RDONLY | _O_NOFOLLOW)
        try:
            raw = b""
            while len(raw) <= cap:
                chunk = os.read(fd, min(_CHUNK, cap + 1 - len(raw)))
                if not chunk:
                    break
                raw += chunk
            return raw
        finally:
            os.close(fd)

    # -- operations ---------------------------------------------------------------------

    def _require_entry(self, metadata: dict, plugin_id: str) -> dict:
        if type(plugin_id) is not str or plugin_id not in metadata["plugins"]:
            raise CatalogError(f"plugin not installed: {plugin_id!r}", code="not_found")
        return metadata["plugins"][plugin_id]

    def _enabled_dependents(self, metadata: dict, plugin_id: str) -> list[str]:
        dependents = []
        for other_id, entry in metadata["plugins"].items():
            if other_id == plugin_id or entry["status"] != "enabled":
                continue
            manifest = validate_manifest(
                entry["versions"][entry["active_version"]]["manifest"]
            )
            if any(dep.plugin_id == plugin_id and not dep.optional
                   for dep in manifest.dependencies):
                dependents.append(other_id)
        return sorted(dependents)

    def _quarantine_locked(self, metadata: dict, plugin_id: str, reason: str,
                           op_id: str, op: str) -> None:
        entry = metadata["plugins"][plugin_id]
        entry["status"] = "quarantined"
        entry["quarantine_reason"] = reason
        metadata["generation"] += 1
        self._write_metadata(metadata, op_id)
        self._journal_append(op_id, op, "quarantined", plugin_id=plugin_id,
                             generation=metadata["generation"], detail=reason)

    def install_wheel(
        self, source: str | Path, *, expected_sha256: str | None = None
    ) -> PluginRecord:
        """Stage, validate, and publish a local wheel; ends ``disabled``.

        The same plugin_id+version with different bytes is a
        ``source_conflict`` (published versions are immutable); reinstalling
        identical bytes is idempotent. Installing a new version while the
        plugin is enabled or quarantined is refused. No plugin code is
        imported or executed at any point.
        """
        if expected_sha256 is not None and (
            type(expected_sha256) is not str
            or not _SHA256_RE.fullmatch(expected_sha256)
        ):
            raise CatalogError("expected_sha256 must be a SHA-256 hex digest",
                               code="digest_mismatch")
        source_path = Path(source)
        with self.writer_lock():
            self._recover_locked()
            metadata = self._load_metadata()
            assert metadata is not None  # recovery initializes it
            op_id = uuid.uuid4().hex
            self._journal_append(op_id, "install", "begin",
                                 generation=metadata["generation"])
            stage_dir = self.root / "staging" / op_id
            published: Path | None = None
            try:
                os.mkdir(stage_dir, 0o700)
                payload = stage_dir / "payload"
                os.mkdir(payload, 0o700)
                sha256, size = self._stage_wheel(source_path, stage_dir)
                if expected_sha256 is not None and sha256 != expected_sha256:
                    raise CatalogError(
                        "wheel SHA-256 does not match the operator-pinned digest",
                        code="digest_mismatch",
                    )
                self._journal_append(op_id, "install", "staged", sha256=sha256)
                files = self._extract_wheel(stage_dir / "artifact.whl", payload)
                manifest_bytes = self._read_bounded(
                    payload / MANIFEST_FILENAME, 64 * 1024
                )
                try:
                    manifest = parse_manifest(manifest_bytes)
                except ManifestError as exc:
                    raise CatalogError(
                        f"wheel manifest invalid [{exc.code}]: {exc}",
                        code="manifest_invalid",
                    ) from None
                module_parts = manifest.entrypoint.module.split(".")
                module_file = "/".join(module_parts) + ".py"
                package_file = "/".join(module_parts) + "/__init__.py"
                if module_file not in files and package_file not in files:
                    raise CatalogError(
                        f"entrypoint module {manifest.entrypoint.module!r} "
                        "not present in wheel payload",
                        code="entrypoint_missing",
                    )
                plugin_id = manifest.plugin_id
                version = str(manifest.version)
                self._journal_append(op_id, "install", "verified",
                                     plugin_id=plugin_id, version=version,
                                     sha256=sha256)
                entry = metadata["plugins"].get(plugin_id)
                if entry is not None and version in entry["versions"]:
                    existing = entry["versions"][version]
                    if existing["sha256"] != sha256:
                        raise CatalogError(
                            f"{plugin_id} {version} already installed with "
                            "different bytes; versions are immutable",
                            code="source_conflict",
                        )
                    self._verify_artifact(plugin_id, existing)
                    _remove_tree(stage_dir)
                    self._journal_append(op_id, "install", "committed",
                                         plugin_id=plugin_id, version=version,
                                         sha256=sha256,
                                         generation=metadata["generation"],
                                         detail="idempotent")
                    return self._entry_view(plugin_id, entry).active \
                        if entry["active_version"] == version else next(
                            r for r in self._entry_view(plugin_id, entry).versions
                            if r.version == version
                        )
                if entry is not None and entry["status"] != "disabled":
                    raise CatalogError(
                        f"cannot install a new version while {plugin_id} is "
                        f"{entry['status']}; disable or roll back first",
                        code="invalid_state",
                    )
                if entry is None and len(metadata["plugins"]) >= _MAX_PLUGINS:
                    raise CatalogError("catalog plugin cap reached",
                                       code="catalog_corrupt")
                self._seal_tree_readonly(stage_dir)
                plugin_artifacts = self.root / "artifacts" / plugin_id
                if os.path.lexists(plugin_artifacts):
                    self._check_dir(plugin_artifacts, "plugin artifact directory")
                else:
                    os.mkdir(plugin_artifacts, 0o700)
                target = plugin_artifacts / f"{version}-{sha256[:16]}"
                if os.path.lexists(target):
                    raise CatalogError(
                        "artifact target already exists but is unreferenced; "
                        "run recovery", code="source_conflict",
                    )
                os.rename(stage_dir, target)
                published = target
                _fsync_dir(plugin_artifacts)
                _fsync_dir(self.root / "artifacts")
                self._journal_append(op_id, "install", "published",
                                     plugin_id=plugin_id, version=version,
                                     sha256=sha256)
                record = {
                    "version": version,
                    "sha256": sha256,
                    "size": size,
                    "manifest_sha256": manifest.manifest_sha256,
                    "manifest": manifest.to_dict(),
                    "artifact": f"artifacts/{plugin_id}/{version}-{sha256[:16]}",
                    "files": files,
                }
                if entry is None:
                    entry = {
                        "status": "disabled",
                        "active_version": version,
                        "versions": {},
                        "known_good": [],
                        "quarantine_reason": None,
                    }
                    metadata["plugins"][plugin_id] = entry
                entry["versions"][version] = record
                entry["active_version"] = version
                entry["status"] = "disabled"
                entry["quarantine_reason"] = None
                metadata["generation"] += 1
                self._write_metadata(metadata, op_id)
                state = self.root / "state" / plugin_id
                if os.path.lexists(state):
                    self._check_dir(state, "plugin state directory")
                else:
                    os.mkdir(state, 0o700)
                    _fsync_dir(self.root / "state")
                self._journal_append(op_id, "install", "committed",
                                     plugin_id=plugin_id, version=version,
                                     sha256=sha256,
                                     generation=metadata["generation"])
                return self._entry_view(plugin_id, entry).active
            except CatalogError:
                if published is not None and os.path.lexists(published):
                    # Metadata commit did not complete: complete-old wins.
                    # If the commit actually landed, recovery keeps it
                    # because it is referenced; only remove if unreferenced.
                    current = self._load_metadata()
                    referenced = current is not None and any(
                        rec["artifact"] == str(published.relative_to(self.root))
                        for e in current["plugins"].values()
                        for rec in e["versions"].values()
                    )
                    if not referenced:
                        with contextlib.suppress(OSError):
                            _remove_tree(published)
                if os.path.lexists(stage_dir):
                    with contextlib.suppress(OSError):
                        _remove_tree(stage_dir)
                with contextlib.suppress(Exception):
                    self._journal_append(op_id, "install", "aborted")
                raise
            except OSError as exc:
                if os.path.lexists(stage_dir):
                    with contextlib.suppress(OSError):
                        _remove_tree(stage_dir)
                with contextlib.suppress(Exception):
                    self._journal_append(op_id, "install", "aborted",
                                         detail="io_error")
                raise CatalogError(f"install I/O failed: {exc}",
                                   code="io_error") from None

    def verify(self, plugin_id: str) -> PluginRecord:
        """Re-verify the active artifact's digests; mismatch quarantines."""
        with self.writer_lock():
            self._recover_locked()
            metadata = self._load_metadata()
            assert metadata is not None
            entry = self._require_entry(metadata, plugin_id)
            record = entry["versions"][entry["active_version"]]
            try:
                self._verify_artifact(plugin_id, record)
            except CatalogError as exc:
                if entry["status"] != "quarantined":
                    self._quarantine_locked(
                        metadata, plugin_id, exc.code, uuid.uuid4().hex, "verify"
                    )
                raise
            return self._entry_view(plugin_id, entry).active

    def prepare_enable(self, plugin_id: str) -> CatalogEntry:
        """Contract-check and mark ``enabled``. NO runner exists yet.

        This re-verifies artifact digests, re-parses the manifest,
        negotiates the observer API, requires every required dependency to
        be installed, enabled, and in range, and refuses required
        capabilities (no broker to enforce them). It does not import or
        execute plugin code and provides no isolation. Only after all
        checks pass is the enabled generation committed and recorded as
        last-known-good.
        """
        with self.writer_lock():
            self._recover_locked()
            metadata = self._load_metadata()
            assert metadata is not None
            entry = self._require_entry(metadata, plugin_id)
            if entry["status"] != "disabled":
                raise CatalogError(
                    f"cannot prepare_enable {plugin_id} from status "
                    f"{entry['status']}",
                    code="invalid_state",
                )
            record = entry["versions"][entry["active_version"]]
            op_id = uuid.uuid4().hex
            self._journal_append(op_id, "prepare_enable", "begin",
                                 plugin_id=plugin_id, version=record["version"],
                                 sha256=record["sha256"],
                                 generation=metadata["generation"])
            try:
                manifest = self._verify_artifact(plugin_id, record)
            except CatalogError as exc:
                self._quarantine_locked(metadata, plugin_id, exc.code, op_id,
                                        "prepare_enable")
                raise
            try:
                negotiate_api(manifest.observer_api, self.host_api)
            except ManifestError as exc:
                self._journal_append(op_id, "prepare_enable", "aborted",
                                     plugin_id=plugin_id, detail="api_mismatch")
                raise CatalogError(str(exc), code="api_mismatch") from None
            if manifest.capabilities.required:
                self._journal_append(op_id, "prepare_enable", "aborted",
                                     plugin_id=plugin_id,
                                     detail="capability_unavailable")
                raise CatalogError(
                    "required capabilities "
                    f"{sorted(manifest.capabilities.required)} cannot be "
                    "enforced without a broker/runner (P9-C); refusing",
                    code="capability_unavailable",
                )
            for dep in manifest.dependencies:
                dep_entry = metadata["plugins"].get(dep.plugin_id)
                if dep.optional:
                    if dep_entry is not None and dep_entry["status"] == "enabled" \
                            and not dep.version_range.matches(
                                SemVer.parse(dep_entry["active_version"])):
                        self._journal_append(op_id, "prepare_enable", "aborted",
                                             plugin_id=plugin_id,
                                             detail="dependency_version_mismatch")
                        raise CatalogError(
                            f"enabled optional dependency {dep.plugin_id} "
                            f"{dep_entry['active_version']} outside {dep.version_range}",
                            code="dependency_version_mismatch",
                        )
                    continue
                if dep_entry is None:
                    self._journal_append(op_id, "prepare_enable", "aborted",
                                         plugin_id=plugin_id,
                                         detail="dependency_missing")
                    raise CatalogError(
                        f"required dependency {dep.plugin_id} is not installed",
                        code="dependency_missing",
                    )
                if dep_entry["status"] != "enabled":
                    self._journal_append(op_id, "prepare_enable", "aborted",
                                         plugin_id=plugin_id,
                                         detail="dependency_not_enabled")
                    raise CatalogError(
                        f"required dependency {dep.plugin_id} is "
                        f"{dep_entry['status']}, not enabled",
                        code="dependency_not_enabled",
                    )
                if not dep.version_range.matches(
                        SemVer.parse(dep_entry["active_version"])):
                    self._journal_append(op_id, "prepare_enable", "aborted",
                                         plugin_id=plugin_id,
                                         detail="dependency_version_mismatch")
                    raise CatalogError(
                        f"required dependency {dep.plugin_id} "
                        f"{dep_entry['active_version']} outside {dep.version_range}",
                        code="dependency_version_mismatch",
                    )
            self._journal_append(op_id, "prepare_enable", "verified",
                                 plugin_id=plugin_id, version=record["version"],
                                 sha256=record["sha256"])
            entry["status"] = "enabled"
            known_good = entry["known_good"]
            marker = {"version": record["version"], "sha256": record["sha256"]}
            if not known_good or known_good[-1] != marker:
                known_good.append(marker)
            metadata["generation"] += 1
            self._write_metadata(metadata, op_id)
            self._journal_append(op_id, "prepare_enable", "committed",
                                 plugin_id=plugin_id, version=record["version"],
                                 sha256=record["sha256"],
                                 generation=metadata["generation"])
            return self._entry_view(plugin_id, entry)

    # Explicit alias: the catalog state is "enabled", execution is not.
    mark_enabled = prepare_enable

    def disable(self, plugin_id: str) -> CatalogEntry:
        """enabled -> disabled. Refused while enabled dependents require it."""
        with self.writer_lock():
            self._recover_locked()
            metadata = self._load_metadata()
            assert metadata is not None
            entry = self._require_entry(metadata, plugin_id)
            if entry["status"] != "enabled":
                raise CatalogError(
                    f"cannot disable {plugin_id} from status {entry['status']}",
                    code="invalid_state",
                )
            dependents = self._enabled_dependents(metadata, plugin_id)
            if dependents:
                raise CatalogError(
                    f"enabled plugins depend on {plugin_id}: {dependents}",
                    code="dependency_in_use",
                )
            op_id = uuid.uuid4().hex
            self._journal_append(op_id, "disable", "begin", plugin_id=plugin_id,
                                 generation=metadata["generation"])
            entry["status"] = "disabled"
            metadata["generation"] += 1
            self._write_metadata(metadata, op_id)
            self._journal_append(op_id, "disable", "committed",
                                 plugin_id=plugin_id,
                                 generation=metadata["generation"])
            return self._entry_view(plugin_id, entry)

    def quarantine(self, plugin_id: str, reason: str = "manual") -> CatalogEntry:
        """disabled|enabled -> quarantined (safety action, always allowed)."""
        if type(reason) is not str or not _REASON_RE.fullmatch(reason):
            raise CatalogError("quarantine reason must be a fixed code",
                               code="invalid_state")
        with self.writer_lock():
            self._recover_locked()
            metadata = self._load_metadata()
            assert metadata is not None
            entry = self._require_entry(metadata, plugin_id)
            if entry["status"] == "quarantined":
                raise CatalogError(f"{plugin_id} is already quarantined",
                                   code="invalid_state")
            op_id = uuid.uuid4().hex
            self._journal_append(op_id, "quarantine", "begin", plugin_id=plugin_id,
                                 generation=metadata["generation"], detail=reason)
            self._quarantine_locked(metadata, plugin_id, reason, op_id, "quarantine")
            self._journal_append(op_id, "quarantine", "committed",
                                 plugin_id=plugin_id,
                                 generation=metadata["generation"], detail=reason)
            return self._entry_view(plugin_id, entry)

    def rollback(self, plugin_id: str) -> CatalogEntry:
        """Switch active version to the last-known-good record; ends disabled.

        The target is the most recent version that passed prepare_enable
        and is not the current active version. Its digests are re-verified
        before the switch; rollback never enables anything by itself.
        """
        with self.writer_lock():
            self._recover_locked()
            metadata = self._load_metadata()
            assert metadata is not None
            entry = self._require_entry(metadata, plugin_id)
            if entry["status"] == "enabled":
                raise CatalogError(
                    f"disable {plugin_id} before rollback", code="invalid_state"
                )
            target = None
            for item in reversed(entry["known_good"]):
                if item["version"] != entry["active_version"]:
                    target = item
                    break
            if target is None:
                raise CatalogError(
                    f"no last-known-good version to roll back to for {plugin_id}",
                    code="no_rollback_target",
                )
            record = entry["versions"][target["version"]]
            op_id = uuid.uuid4().hex
            self._journal_append(op_id, "rollback", "begin", plugin_id=plugin_id,
                                 version=target["version"], sha256=target["sha256"],
                                 generation=metadata["generation"])
            try:
                self._verify_artifact(plugin_id, record)
            except CatalogError as exc:
                self._quarantine_locked(metadata, plugin_id, exc.code, op_id,
                                        "rollback")
                raise
            entry["active_version"] = target["version"]
            entry["status"] = "disabled"
            entry["quarantine_reason"] = None
            metadata["generation"] += 1
            self._write_metadata(metadata, op_id)
            self._journal_append(op_id, "rollback", "committed",
                                 plugin_id=plugin_id, version=target["version"],
                                 sha256=target["sha256"],
                                 generation=metadata["generation"])
            return self._entry_view(plugin_id, entry)

    def uninstall(self, plugin_id: str) -> None:
        """Remove all versions/artifacts. State is retained by default.

        Requires the plugin itself not enabled and no enabled plugin with
        a required dependency on it. Metadata removal is committed before
        artifact deletion, so a crash leaves only unreferenced artifacts
        for recovery to clean (complete-new), never a dangling reference.
        """
        with self.writer_lock():
            self._recover_locked()
            metadata = self._load_metadata()
            assert metadata is not None
            entry = self._require_entry(metadata, plugin_id)
            if entry["status"] == "enabled":
                raise CatalogError(
                    f"disable {plugin_id} before uninstall", code="invalid_state"
                )
            dependents = self._enabled_dependents(metadata, plugin_id)
            if dependents:
                raise CatalogError(
                    f"enabled plugins depend on {plugin_id}: {dependents}",
                    code="dependency_in_use",
                )
            op_id = uuid.uuid4().hex
            self._journal_append(op_id, "uninstall", "begin", plugin_id=plugin_id,
                                 generation=metadata["generation"])
            del metadata["plugins"][plugin_id]
            metadata["generation"] += 1
            self._write_metadata(metadata, op_id)
            self._journal_append(op_id, "uninstall", "published",
                                 plugin_id=plugin_id,
                                 generation=metadata["generation"])
            plugin_artifacts = self.root / "artifacts" / plugin_id
            if os.path.lexists(plugin_artifacts):
                _remove_tree(plugin_artifacts)
                _fsync_dir(self.root / "artifacts")
            self._journal_append(op_id, "uninstall", "committed",
                                 plugin_id=plugin_id,
                                 generation=metadata["generation"])

    def purge_state(self, plugin_id: str) -> None:
        """Delete retained state. Separate from uninstall; idempotent.

        Refused while the plugin is enabled. Not atomic: a crash mid-purge
        may leave partial state, and re-running purge completes it.
        """
        if type(plugin_id) is not str or not _PLUGIN_ID_RE.fullmatch(plugin_id):
            raise CatalogError(f"invalid plugin_id {plugin_id!r}", code="not_found")
        with self.writer_lock():
            self._recover_locked()
            metadata = self._load_metadata()
            assert metadata is not None
            entry = metadata["plugins"].get(plugin_id)
            if entry is not None and entry["status"] == "enabled":
                raise CatalogError(
                    f"disable {plugin_id} before purging state",
                    code="invalid_state",
                )
            state = self.root / "state" / plugin_id
            op_id = uuid.uuid4().hex
            self._journal_append(op_id, "purge_state", "begin", plugin_id=plugin_id,
                                 generation=metadata["generation"])
            if os.path.lexists(state):
                info = os.lstat(state)
                if stat.S_ISLNK(info.st_mode):
                    raise CatalogError("plugin state is a symlink",
                                       code="symlink_rejected")
                _remove_tree(state)
                _fsync_dir(self.root / "state")
            self._journal_append(op_id, "purge_state", "committed",
                                 plugin_id=plugin_id,
                                 generation=metadata["generation"])
