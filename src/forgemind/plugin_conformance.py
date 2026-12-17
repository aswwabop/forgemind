"""Phase 9-D (local): offline plugin conformance suite.

:func:`run_conformance` runs a fixed, versioned set of contract cases
against one local wheel artifact: manifest parsing/API negotiation/
offline resolution, catalog staging rejections, catalog install and
``prepare_enable``, the subprocess runner lifecycle, event redaction,
and permission negative cases (required capabilities refused, no
isolation downgrade). It is fully offline and programmable::

    report = run_conformance("terminal_counter-1.0.0.whl")
    report.passed, report.digest, report.canonical_bytes()

Every case is recorded, in fixed order, with a fixed result code --
an initialization failure (bad manifest, failed install, plugin
``initialize`` raising) fails its own cases but never skips the rest
of the suite (the m-3 lesson from the evaluation harness). Exception
text, paths, timestamps, and durations are kept out of the report, so
the same artifact on the same environment produces byte-identical
canonical JSON and digest.

**A passing report is not a security certification.** The runner
cases exercise ``subprocess`` fault isolation only (same user, shared
filesystem/network/kernel); host-side probes are local contract
checks, not isolation proof. Signature verification, TUF metadata,
a registry, and container/microVM backends are not implemented, and
the report says so in machine-readable fields.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import stat
import tempfile
import warnings
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace

from .plugin_catalog import MANIFEST_FILENAME, CatalogError, PluginCatalog
from .plugin_manifest import (
    DEFAULT_HOST_API,
    MAX_MANIFEST_BYTES,
    ApiRange,
    ManifestError,
    PluginManifest,
    RootRequirement,
    SemVer,
    VersionRange,
    canonical_json_bytes,
    loads_strict_json,
    negotiate_api,
    parse_manifest,
    resolve_plugins,
)
from .plugin_runner import (
    PluginEvent,
    RunnerError,
    RunnerLimits,
    SubprocessPluginRunner,
)

__all__ = [
    "CONFORMANCE_SUITE_VERSION",
    "CaseResult",
    "ConformanceError",
    "ConformanceReport",
    "run_conformance",
]

#: Fixed suite version. Bump when cases or pass criteria change;
#: reports from different suite versions are not comparable.
CONFORMANCE_SUITE_VERSION = "1.0.0"

_NOT_IMPLEMENTED = ("signature", "tuf", "registry", "container", "microvm")
_NOTICE = (
    "Local offline conformance result only; not a security "
    "certification. Runner cases use subprocess fault isolation. "
    "Signature/TUF/registry/container/microVM are not implemented."
)
_CODE_RE = re.compile(r"[a-z][a-z0-9_]{0,63}")
_MAX_WHEEL_BYTES = 144 * 1024 * 1024


class ConformanceError(ValueError):
    """The suite itself was called incorrectly (not a plugin failure)."""

    def __init__(self, message: str, *, code: str = "invalid_argument") -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True, slots=True)
class CaseResult:
    case_id: str
    category: str
    status: str  # "passed" | "failed"
    code: str  # fixed result code, never exception text

    def to_dict(self) -> dict:
        return {
            "id": self.case_id,
            "category": self.category,
            "status": self.status,
            "code": self.code,
        }


@dataclass(frozen=True, slots=True)
class ConformanceReport:
    """Deterministic suite report bound to suite/artifact/manifest."""

    suite_version: str
    artifact_sha256: str | None
    manifest_sha256: str | None
    plugin_id: str | None
    plugin_version: str | None
    environment: tuple[tuple[str, str], ...]
    cases: tuple[CaseResult, ...]

    @property
    def passed(self) -> bool:
        return all(case.status == "passed" for case in self.cases)

    @property
    def passed_count(self) -> int:
        return sum(1 for case in self.cases if case.status == "passed")

    def case(self, case_id: str) -> CaseResult:
        for result in self.cases:
            if result.case_id == case_id:
                return result
        raise KeyError(case_id)

    def _body(self) -> dict:
        return {
            "suite_version": self.suite_version,
            "artifact": {
                "sha256": self.artifact_sha256,
                "manifest_sha256": self.manifest_sha256,
                "plugin_id": self.plugin_id,
                "plugin_version": self.plugin_version,
            },
            "environment": dict(self.environment),
            "isolation_level_tested": "subprocess",
            "security_certification": False,
            "not_implemented": list(_NOT_IMPLEMENTED),
            "notice": _NOTICE,
            "cases": [case.to_dict() for case in self.cases],
            "summary": {
                "total": len(self.cases),
                "passed": self.passed_count,
                "failed": len(self.cases) - self.passed_count,
            },
        }

    @property
    def digest(self) -> str:
        """SHA-256 of the canonical JSON report body (without digest)."""
        return hashlib.sha256(canonical_json_bytes(self._body())).hexdigest()

    def to_dict(self) -> dict:
        body = self._body()
        body["report_sha256"] = self.digest
        return body

    def canonical_bytes(self) -> bytes:
        """Canonical JSON of the full report, digest included."""
        return canonical_json_bytes(self.to_dict())


class _CaseFail(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass
class _Context:
    wheel_path: Path
    work: Path
    host_api: ApiRange
    config: dict | None
    limits: RunnerLimits
    candidates: tuple[PluginManifest, ...]
    artifact_sha256: str | None = None
    manifest: PluginManifest | None = None
    manifest_code: str = "manifest_missing"
    catalog: PluginCatalog | None = None
    install_code: str | None = None
    enable_code: str | None = None
    runner: SubprocessPluginRunner | None = None
    runner_code: str | None = None
    started: bool = False
    probe_seq: int = field(default=0)


def _environment() -> tuple[tuple[str, str], ...]:
    return (
        ("python", platform.python_version()),
        ("python_implementation", platform.python_implementation()),
        ("system", platform.system()),
        ("release", platform.release()),
        ("machine", platform.machine()),
    )


# ---------------------------------------------------------------------------
# Synthetic probe wheels (host-side staging/permission negatives)
# ---------------------------------------------------------------------------

def _probe_manifest_doc(**overrides) -> dict:
    doc = {
        "schema_version": 1,
        "plugin_id": "conformance-probe",
        "version": "1.0.0",
        "kind": "observer",
        "entrypoint": "conformance_probe.plugin:build",
        "observer_api": {"major": 1, "min_minor": 0, "max_minor": 0},
        "forgemind_requires": ">=0.2.0,<1.0.0",
        "python_requires": ">=3.10",
        "event_types": ["task.completed"],
        "capabilities": {"requested": [], "required": []},
        "isolation": {"minimum": "subprocess", "supported": ["subprocess"]},
        "resources": {
            "memory_mib": 256, "cpu_seconds": 2, "wall_seconds": 5,
            "pids": 16, "disk_mib": 64, "output_bytes": 65536,
        },
        "license": "Apache-2.0",
        "description": "Conformance staging probe (never executed)",
    }
    doc.update(overrides)
    return doc


def _write_wheel(path: Path, entries: list[tuple[str, object]]) -> Path:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # duplicate-entry probe
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
            for name, data in entries:
                archive.writestr(name, data)
    return path


def _probe_entries(doc: dict | None = None) -> list[tuple[str, object]]:
    manifest = doc if doc is not None else _probe_manifest_doc()
    module = manifest["entrypoint"].split(":", 1)[0].replace(".", "/") + ".py"
    dist = "conformance_probe-1.0.0.dist-info"
    return [
        (MANIFEST_FILENAME, json.dumps(manifest)),
        (module, "def build():\n    raise AssertionError('probe')\n"),
        (f"{dist}/METADATA", "Name: conformance-probe\nVersion: 1.0.0\n"),
        (f"{dist}/WHEEL", "Wheel-Version: 1.0\n"),
        (f"{dist}/RECORD", ""),
    ]


def _fresh_catalog(ctx: _Context, label: str) -> PluginCatalog:
    ctx.probe_seq += 1
    return PluginCatalog(ctx.work / f"{label}-{ctx.probe_seq}")


def _expect_catalog_rejection(ctx: _Context, label: str, wheel: Path,
                              expected_code: str, **install_kwargs) -> str:
    catalog = _fresh_catalog(ctx, label)
    try:
        catalog.install_wheel(wheel, **install_kwargs)
    except CatalogError as exc:
        if exc.code != expected_code:
            raise _CaseFail(exc.code) from None
        return "ok"
    raise _CaseFail("staging_accepted")


# ---------------------------------------------------------------------------
# Cases. Each returns "ok" on pass, raises _CaseFail / coded errors else.
# ---------------------------------------------------------------------------

def _case_manifest_parse(ctx: _Context) -> str:
    path = ctx.wheel_path
    try:
        info = os.lstat(path)
    except OSError:
        ctx.manifest_code = "artifact_missing"
        raise _CaseFail("artifact_missing") from None
    if stat.S_ISLNK(info.st_mode):
        ctx.manifest_code = "symlink_rejected"
        raise _CaseFail("symlink_rejected")
    if not stat.S_ISREG(info.st_mode) or path.suffix != ".whl" \
            or path.name == ".whl":
        ctx.manifest_code = "unsupported_artifact"
        raise _CaseFail("unsupported_artifact")
    if info.st_size <= 0 or info.st_size > _MAX_WHEEL_BYTES:
        ctx.manifest_code = "artifact_too_large"
        raise _CaseFail("artifact_too_large")
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(64 * 1024), b""):
            digest.update(chunk)
    ctx.artifact_sha256 = digest.hexdigest()
    try:
        with zipfile.ZipFile(path) as archive:
            manifests = [item for item in archive.infolist()
                         if item.filename == MANIFEST_FILENAME]
            if not manifests:
                ctx.manifest_code = "manifest_missing"
                raise _CaseFail("manifest_missing")
            if len(manifests) > 1:
                ctx.manifest_code = "duplicate_entry"
                raise _CaseFail("duplicate_entry")
            if manifests[0].file_size > MAX_MANIFEST_BYTES:
                ctx.manifest_code = "manifest_too_large"
                raise _CaseFail("manifest_too_large")
            raw = archive.read(manifests[0])
    except _CaseFail:
        raise
    except (zipfile.BadZipFile, OSError, EOFError, RuntimeError):
        ctx.manifest_code = "invalid_wheel"
        raise _CaseFail("invalid_wheel") from None
    try:
        ctx.manifest = parse_manifest(raw)
    except ManifestError as exc:
        ctx.manifest_code = exc.code
        raise _CaseFail(exc.code) from None
    return "ok"


def _require_manifest(ctx: _Context) -> PluginManifest:
    if ctx.manifest is None:
        raise _CaseFail(ctx.manifest_code)
    return ctx.manifest


def _case_api_negotiation(ctx: _Context) -> str:
    manifest = _require_manifest(ctx)
    negotiate_api(manifest.observer_api, ctx.host_api)
    return "ok"


def _case_resolver(ctx: _Context) -> str:
    manifest = _require_manifest(ctx)
    candidates = [manifest, *ctx.candidates]
    first = resolve_plugins(
        candidates, [RootRequirement(manifest.plugin_id)], ctx.host_api)
    second = resolve_plugins(
        list(reversed(candidates)),
        [RootRequirement(manifest.plugin_id)], ctx.host_api)
    if first.lock_sha256 != second.lock_sha256:
        raise _CaseFail("resolver_nondeterministic")
    if first.selected(manifest.plugin_id).manifest.plugin_id \
            != manifest.plugin_id:
        raise _CaseFail("resolver_mismatch")
    return "ok"


def _case_strict_json_negatives(ctx: _Context) -> str:
    # Host contract probes: duplicate keys, non-canonical SemVer, and
    # unsupported range syntax must be refused without importing code.
    for probe in (
        lambda: loads_strict_json('{"a": 1, "a": 2}'),
        lambda: SemVer.parse("01.0.0"),
        lambda: VersionRange.parse("^1.0.0"),
    ):
        try:
            probe()
        except ManifestError:
            continue
        raise _CaseFail("negative_accepted")
    return "ok"


def _case_catalog_install(ctx: _Context) -> str:
    manifest = _require_manifest(ctx)
    ctx.catalog = PluginCatalog(ctx.work / "catalog")
    try:
        record = ctx.catalog.install_wheel(
            ctx.wheel_path, expected_sha256=ctx.artifact_sha256)
    except CatalogError as exc:
        ctx.install_code = exc.code
        raise _CaseFail(exc.code) from None
    if record.plugin_id != manifest.plugin_id \
            or record.sha256 != ctx.artifact_sha256 \
            or record.manifest_sha256 != manifest.manifest_sha256:
        ctx.install_code = "digest_mismatch"
        raise _CaseFail("digest_mismatch")
    return "ok"


def _case_catalog_prepare_enable(ctx: _Context) -> str:
    manifest = _require_manifest(ctx)
    if ctx.catalog is None:
        ctx.enable_code = ctx.install_code or "not_installed"
        raise _CaseFail(ctx.enable_code)
    try:
        entry = ctx.catalog.prepare_enable(manifest.plugin_id)
    except CatalogError as exc:
        ctx.enable_code = exc.code
        raise _CaseFail(exc.code) from None
    if entry.status != "enabled":
        ctx.enable_code = "invalid_state"
        raise _CaseFail("invalid_state")
    return "ok"


def _staging_case(label: str, mutate, expected_code: str):
    def run(ctx: _Context) -> str:
        entries = _probe_entries()
        entries = mutate(entries)
        wheel = _write_wheel(ctx.work / f"probe-{label}.whl", entries)
        return _expect_catalog_rejection(ctx, label, wheel, expected_code)
    return run


def _case_staging_unsupported(ctx: _Context) -> str:
    wheel = _write_wheel(ctx.work / "probe-sdist.tar.gz", _probe_entries())
    return _expect_catalog_rejection(
        ctx, "sdist", wheel, "unsupported_artifact")


def _case_staging_digest_pin(ctx: _Context) -> str:
    wheel = _write_wheel(ctx.work / "probe-pin.whl", _probe_entries())
    return _expect_catalog_rejection(
        ctx, "pin", wheel, "digest_mismatch", expected_sha256="0" * 64)


def _case_runner_start(ctx: _Context) -> str:
    manifest = _require_manifest(ctx)
    if ctx.catalog is None or ctx.enable_code is not None:
        ctx.runner_code = ctx.enable_code or ctx.install_code \
            or "not_enabled"
        raise _CaseFail(ctx.runner_code)
    try:
        ctx.runner = SubprocessPluginRunner.from_catalog(
            ctx.catalog, manifest.plugin_id,
            config=ctx.config, limits=ctx.limits)
        ctx.runner.start()
    except RunnerError as exc:
        ctx.runner_code = exc.code
        raise _CaseFail(exc.code) from None
    ctx.started = True
    return "ok"


def _require_started(ctx: _Context) -> SubprocessPluginRunner:
    if not ctx.started or ctx.runner is None:
        raise _CaseFail(ctx.runner_code or "runner_not_started")
    return ctx.runner


def _case_runner_deliver(ctx: _Context) -> str:
    manifest = _require_manifest(ctx)
    runner = _require_started(ctx)
    event_type = sorted(manifest.event_types)[0]
    try:
        outcome = runner.deliver(
            PluginEvent(id="conformance-event-1", type=event_type,
                        created_at=1700000000.0,
                        reason_code="unknown" if event_type == "task.failed"
                        else None),
            timeout=ctx.limits.event_timeout + ctx.limits.control_timeout,
        )
    except TimeoutError:
        raise _CaseFail("timeout") from None
    if outcome.status != "delivered":
        raise _CaseFail(outcome.code)
    return "ok"


def _case_runner_health(ctx: _Context) -> str:
    runner = _require_started(ctx)
    health = runner.health()
    if health.state not in ("ready", "draining") or not health.child_alive:
        raise _CaseFail(health.last_error_code or "unhealthy")
    return "ok"


def _case_runner_drain_shutdown(ctx: _Context) -> str:
    if ctx.runner is None:
        raise _CaseFail(ctx.runner_code or "runner_not_started")
    drained = ctx.runner.drain() if ctx.started else False
    clean = ctx.runner.shutdown()
    ctx.started = False
    if not clean or not drained:
        raise _CaseFail(ctx.runner_code or "shutdown_unclean")
    return "ok"


def _case_event_redaction(ctx: _Context) -> str:
    sentinel = "conformance-secret-sentinel"
    event = SimpleNamespace(
        id="conformance-event-2", type="task.failed",
        created_at=1700000000.0,
        payload={"reason": "token budget exhausted", "secret": sentinel,
                 "prompt": sentinel},
    )
    projected = PluginEvent.from_task_event(event)
    body = projected.to_dict()
    if set(body) != {"id", "type", "created_at", "reason_code"} \
            or body["reason_code"] != "token_budget_exhausted" \
            or sentinel.encode() in canonical_json_bytes(body):
        raise _CaseFail("redaction_failed")
    for probe in (
        lambda: PluginEvent(id="x", type="task.unknown", created_at=1.0),
        lambda: PluginEvent(id="x", type="task.completed",
                            created_at=float("nan")),
    ):
        try:
            probe()
        except RunnerError:
            continue
        raise _CaseFail("negative_accepted")
    return "ok"


def _case_required_capability_refused(ctx: _Context) -> str:
    # Variant of the artifact manifest (or the probe manifest when the
    # artifact did not parse) demanding a broker capability: enable
    # must refuse, because no broker exists to enforce it.
    if ctx.manifest is not None:
        doc = ctx.manifest.to_dict()
    else:
        doc = _probe_manifest_doc()
    doc["capabilities"] = {
        "requested": ["network.egress"], "required": ["network.egress"],
    }
    wheel = _write_wheel(ctx.work / "probe-capability.whl",
                         _probe_entries(doc))
    catalog = _fresh_catalog(ctx, "capability")
    record = catalog.install_wheel(wheel)
    try:
        catalog.prepare_enable(record.plugin_id)
    except CatalogError as exc:
        if exc.code != "capability_unavailable":
            raise _CaseFail(exc.code) from None
        return "ok"
    raise _CaseFail("capability_accepted")


def _case_isolation_no_downgrade(ctx: _Context) -> str:
    wheel = _write_wheel(ctx.work / "probe-isolation.whl", _probe_entries())
    catalog = _fresh_catalog(ctx, "isolation")
    record = catalog.install_wheel(wheel)
    catalog.prepare_enable(record.plugin_id)
    try:
        SubprocessPluginRunner.from_catalog(
            catalog, record.plugin_id, host_minimum="container")
    except RunnerError as exc:
        if exc.code != "isolation_unsupported":
            raise _CaseFail(exc.code) from None
        return "ok"
    raise _CaseFail("downgrade_accepted")


_CASES = (
    ("manifest.parse", "manifest", _case_manifest_parse),
    ("manifest.api_negotiation", "manifest", _case_api_negotiation),
    ("manifest.resolver", "manifest", _case_resolver),
    ("manifest.strict_json_negatives", "manifest",
     _case_strict_json_negatives),
    ("catalog.install", "catalog", _case_catalog_install),
    ("catalog.prepare_enable", "catalog", _case_catalog_prepare_enable),
    ("catalog.staging_traversal", "catalog", _staging_case(
        "traversal", lambda e: [*e, ("../evil.py", "x")], "path_traversal")),
    ("catalog.staging_pth", "catalog", _staging_case(
        "pth", lambda e: [*e, ("evil.pth", "x")], "pth_rejected")),
    ("catalog.staging_duplicate_entry", "catalog", _staging_case(
        "duplicate", lambda e: [*e, e[1]], "duplicate_entry")),
    ("catalog.staging_manifest_missing", "catalog", _staging_case(
        "missing", lambda e: e[1:], "manifest_missing")),
    ("catalog.staging_unsupported_artifact", "catalog",
     _case_staging_unsupported),
    ("catalog.staging_digest_pin", "catalog", _case_staging_digest_pin),
    ("runner.start", "runner", _case_runner_start),
    ("runner.deliver_event", "runner", _case_runner_deliver),
    ("runner.health", "runner", _case_runner_health),
    ("runner.drain_shutdown", "runner", _case_runner_drain_shutdown),
    ("event.redaction", "event", _case_event_redaction),
    ("permission.required_capability_refused", "permission",
     _case_required_capability_refused),
    ("permission.isolation_no_downgrade", "permission",
     _case_isolation_no_downgrade),
)


def run_conformance(
    wheel_path: str | Path,
    *,
    work_dir: str | Path | None = None,
    host_api: ApiRange = DEFAULT_HOST_API,
    config: dict | None = None,
    limits: RunnerLimits | None = None,
    candidates: tuple[PluginManifest, ...] = (),
) -> ConformanceReport:
    """Run the fixed offline suite against one local wheel.

    ``candidates`` supplies dependency manifests for the resolver case
    (the artifact alone is resolved by default). ``work_dir``, when
    given, is a caller-owned directory the suite creates a unique
    subdirectory in and leaves behind; otherwise a temporary
    directory is used and removed. Plugin failures are reported as
    failed cases, never raised; only API misuse raises
    :class:`ConformanceError`.
    """
    if not isinstance(wheel_path, (str, Path)) or not str(wheel_path) \
            or "\x00" in str(wheel_path):
        raise ConformanceError("wheel_path must be a nonempty path")
    if type(host_api) is not ApiRange:
        raise ConformanceError("host_api must be an ApiRange")
    if config is not None and type(config) is not dict:
        raise ConformanceError("config must be a dict or None")
    if limits is not None and type(limits) is not RunnerLimits:
        raise ConformanceError("limits must be RunnerLimits or None")
    if type(candidates) is not tuple or any(
            type(item) is not PluginManifest for item in candidates):
        raise ConformanceError("candidates must be PluginManifest tuple")

    temporary: tempfile.TemporaryDirectory | None = None
    if work_dir is None:
        temporary = tempfile.TemporaryDirectory(
            prefix="forgemind-conformance-")
        work = Path(temporary.name)
    else:
        if not isinstance(work_dir, (str, Path)) or not str(work_dir):
            raise ConformanceError("work_dir must be a nonempty path")
        base = Path(work_dir)
        base.mkdir(parents=True, exist_ok=True)
        work = Path(tempfile.mkdtemp(prefix="conformance-", dir=base))

    ctx = _Context(
        wheel_path=Path(wheel_path), work=work, host_api=host_api,
        config=config, limits=limits or RunnerLimits(),
        candidates=candidates,
    )
    results: list[CaseResult] = []
    try:
        for case_id, category, run in _CASES:
            try:
                code = run(ctx)
                status = "passed" if code == "ok" else "failed"
                if not _CODE_RE.fullmatch(code or ""):
                    code, status = "unexpected_result", "failed"
            except _CaseFail as failure:
                code, status = failure.code, "failed"
            except Exception as exc:  # per-case isolation (m-3)
                code = getattr(exc, "code", None)
                if type(code) is not str or not _CODE_RE.fullmatch(code):
                    code = "unexpected_error"
                status = "failed"
            results.append(CaseResult(case_id, category, status, code))
    finally:
        if ctx.runner is not None:
            try:
                ctx.runner.shutdown(timeout=2.0)
            except Exception:
                pass
        if temporary is not None:
            temporary.cleanup()

    manifest = ctx.manifest
    return ConformanceReport(
        suite_version=CONFORMANCE_SUITE_VERSION,
        artifact_sha256=ctx.artifact_sha256,
        manifest_sha256=manifest.manifest_sha256 if manifest else None,
        plugin_id=manifest.plugin_id if manifest else None,
        plugin_version=str(manifest.version) if manifest else None,
        environment=_environment(),
        cases=tuple(results),
    )
