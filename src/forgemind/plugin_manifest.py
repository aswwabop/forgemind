"""Phase 9-A contract layer: plugin manifests, SemVer, API negotiation, resolver.

This module is pure data validation. It never imports, loads, or executes
plugin code: an ``entrypoint`` is only checked as a ``module:factory``
string. There is no discovery, installation, signature verification,
registry, runner, or capability enforcement here; those are later Phase 9
increments. ``forgemind_requires`` / ``python_requires`` and Python
distribution requirements are only checked as bounded requirement strings;
PEP 440 evaluation is deliberately not implemented in this increment.
"""

from __future__ import annotations

import hashlib
import json
import keyword
import math
import re
import time
from dataclasses import dataclass
from typing import Iterable
from urllib.parse import urlsplit

from .plugins import EVENT_TYPES as HOST_EVENT_TYPES

__all__ = [
    "HOST_EVENT_TYPES",
    "KNOWN_CAPABILITIES",
    "ISOLATION_LEVELS",
    "MAX_MANIFEST_BYTES",
    "MAX_JSON_DEPTH",
    "ApiRange",
    "Capabilities",
    "ConfigField",
    "DEFAULT_HOST_API",
    "Entrypoint",
    "Isolation",
    "ManifestError",
    "NegotiatedApi",
    "PluginDependency",
    "PluginManifest",
    "PythonDependency",
    "Resolution",
    "ResolutionError",
    "ResolutionLimits",
    "ResolvedPlugin",
    "Resources",
    "RootRequirement",
    "SemVer",
    "VersionRange",
    "canonical_json_bytes",
    "loads_strict_json",
    "negotiate_api",
    "parse_manifest",
    "resolve_plugins",
    "validate_manifest",
]

MAX_MANIFEST_BYTES = 64 * 1024
MAX_JSON_DEPTH = 16
MAX_JSON_NODES = 4096
MAX_DESCRIPTION_BYTES = 512

KNOWN_CAPABILITIES = frozenset(
    {"state.read", "state.write", "network.egress", "tool.invoke", "secret.use"}
)
ISOLATION_LEVELS = ("trusted_inprocess", "subprocess", "container", "microvm")

_PLUGIN_ID_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}")
_IDENTIFIER_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_SEMVER_RE = re.compile(
    r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)"
    r"(?:-((?:0|[1-9][0-9]*|[0-9]*[A-Za-z-][0-9A-Za-z-]*)"
    r"(?:\.(?:0|[1-9][0-9]*|[0-9]*[A-Za-z-][0-9A-Za-z-]*))*))?"
    r"(?:\+([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?"
)
_REQUIREMENT_CHARS_RE = re.compile(r"[A-Za-z0-9 <>=!~.,*+()_-]+")
_LICENSE_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9.-]*\+?")
_LICENSE_REF_RE = re.compile(r"LicenseRef-[A-Za-z0-9][A-Za-z0-9.-]*")
_HOST_LABEL_RE = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?")
_EXTENSION_KEY_RE = re.compile(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+")
_CONFIG_NAME_RE = re.compile(r"[A-Za-z][A-Za-z0-9_.-]{0,63}")
_PYTHON_NAME_RE = re.compile(
    r"[A-Za-z0-9]|[A-Za-z0-9][A-Za-z0-9._-]*[A-Za-z0-9]"
)
_SECRET_NAME_RE = re.compile(
    r"secret|token|password|passwd|api[_-]?key|private[_-]?key", re.IGNORECASE
)

_RESOURCE_CAPS = {
    "memory_mib": 8192,
    "cpu_seconds": 3600,
    "wall_seconds": 3600,
    "pids": 1024,
    "disk_mib": 16384,
    "output_bytes": 16 * 1024 * 1024,
}


class ManifestError(ValueError):
    """A manifest, version, range, or API contract violation."""

    def __init__(self, message: str, *, code: str = "invalid_manifest") -> None:
        super().__init__(message)
        self.code = code


class ResolutionError(ManifestError):
    """Offline dependency resolution failed; ``chain`` is the dependency path."""

    def __init__(
        self, message: str, *, code: str, chain: tuple[str, ...] = ()
    ) -> None:
        super().__init__(message, code=code)
        self.chain = chain


def _fail(path: str, message: str, code: str = "invalid_manifest") -> ManifestError:
    return ManifestError(f"{path}: {message}", code=code)


# --------------------------------------------------------------------------
# Strict JSON
# --------------------------------------------------------------------------


def _scan_depth(text: str) -> None:
    """Reject nesting deeper than MAX_JSON_DEPTH (root container is depth 1).

    Brackets inside strings do not count. Unbalanced input is left for the
    JSON parser to reject.
    """
    depth = 0
    in_string = False
    escaped = False
    for ch in text:
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch in "{[":
            depth += 1
            if depth > MAX_JSON_DEPTH:
                raise ManifestError(
                    f"JSON nesting exceeds {MAX_JSON_DEPTH} levels",
                    code="invalid_json",
                )
        elif ch in "}]":
            depth = max(0, depth - 1)


def _strict_object(pairs: list) -> dict:
    obj: dict = {}
    for key, value in pairs:
        if key in obj:
            raise ManifestError(
                f"duplicate JSON object key {key!r}", code="duplicate_key"
            )
        obj[key] = value
    return obj


def _strict_constant(name: str) -> object:
    raise ManifestError(f"non-JSON constant {name} is not allowed", code="invalid_json")


def _strict_int(text: str) -> int:
    if text == "-0" or len(text.lstrip("-")) > 19:
        raise ManifestError(f"integer literal out of range: {text}", code="invalid_json")
    return int(text)


def _strict_float(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):
        raise ManifestError(f"non-finite number literal: {text}", code="invalid_json")
    if value == 0.0 and any(ch in "123456789" for ch in text.split("e")[0].split("E")[0]):
        raise ManifestError(f"number literal underflows to zero: {text}", code="invalid_json")
    return 0.0 if value == 0.0 else value


def _check_json_value(value: object, counter: list[int]) -> None:
    counter[0] += 1
    if counter[0] > MAX_JSON_NODES:
        raise ManifestError(
            f"JSON document exceeds {MAX_JSON_NODES} nodes", code="invalid_json"
        )
    if type(value) is str:
        if len(value) > 16384:
            raise ManifestError("JSON string too long", code="invalid_json")
        try:
            value.encode("utf-8")
        except UnicodeEncodeError:
            raise ManifestError(
                "JSON string contains a lone surrogate", code="invalid_json"
            ) from None
    elif type(value) is dict:
        for key, item in value.items():
            _check_json_value(key, counter)
            _check_json_value(item, counter)
    elif type(value) is list:
        for item in value:
            _check_json_value(item, counter)


def loads_strict_json(data: bytes | str) -> object:
    """Parse JSON with size, depth, duplicate-key, and constant checks."""
    if type(data) is str:
        if data.startswith("\ufeff"):
            raise ManifestError("UTF-8 BOM is not allowed", code="invalid_json")
        try:
            raw = data.encode("utf-8")
        except UnicodeEncodeError:
            raise ManifestError("input contains a lone surrogate", code="invalid_json") from None
        text = data
    elif type(data) in (bytes, bytearray):
        raw = bytes(data)
        if raw.startswith(b"\xef\xbb\xbf"):
            raise ManifestError("UTF-8 BOM is not allowed", code="invalid_json")
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            raise ManifestError("input is not valid UTF-8", code="invalid_json") from None
    else:
        raise ManifestError("expected bytes or str input", code="invalid_json")
    if len(raw) > MAX_MANIFEST_BYTES:
        raise ManifestError(
            f"input exceeds {MAX_MANIFEST_BYTES} bytes", code="manifest_too_large"
        )
    _scan_depth(text)
    try:
        value = json.loads(
            text,
            object_pairs_hook=_strict_object,
            parse_constant=_strict_constant,
            parse_int=_strict_int,
            parse_float=_strict_float,
        )
    except ManifestError:
        raise
    except (ValueError, RecursionError) as exc:
        raise ManifestError(f"invalid JSON: {exc}", code="invalid_json") from None
    _check_json_value(value, [0])
    return value


def canonical_json_bytes(value: object) -> bytes:
    """Canonical JSON: sorted keys, no spaces, UTF-8, NaN rejected.

    Numbers use Python's shortest round-trip representation; ``-0.0`` is
    normalized to ``0.0`` at parse time. This byte string is what lock and
    manifest SHA-256 digests are computed over.
    """
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


# --------------------------------------------------------------------------
# SemVer and version ranges
# --------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SemVer:
    """Strict Semantic Versioning 2.0.0. Build metadata is preserved in
    ``str()`` but ignored for precedence, equality, and hashing."""

    major: int
    minor: int
    patch: int
    prerelease: tuple[str, ...] = ()
    build: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        for name in ("major", "minor", "patch"):
            value = getattr(self, name)
            if type(value) is not int or value < 0:
                raise ManifestError(f"SemVer {name} must be a non-negative integer")
        # Round-trip through the parser so direct construction cannot
        # smuggle in identifiers the string form would reject.
        parsed = SemVer.parse(str(self))
        if parsed != self or parsed.build != self.build:
            raise ManifestError("invalid SemVer components")

    @classmethod
    def parse(cls, text: object) -> "SemVer":
        if type(text) is not str or len(text) > 128:
            raise ManifestError(f"invalid SemVer version: {text!r}", code="invalid_version")
        match = _SEMVER_RE.fullmatch(text)
        if match is None:
            raise ManifestError(f"invalid SemVer version: {text!r}", code="invalid_version")
        major, minor, patch, prerelease, build = match.groups()
        return _semver_unchecked(
            int(major), int(minor), int(patch),
            tuple(prerelease.split(".")) if prerelease else (),
            tuple(build.split(".")) if build else (),
        )

    @property
    def is_prerelease(self) -> bool:
        return bool(self.prerelease)

    def _precedence_key(self) -> tuple:
        if not self.prerelease:
            pre: tuple = (1,)
        else:
            pre = (0, tuple(
                (0, int(ident), "") if ident.isdigit() else (1, 0, ident)
                for ident in self.prerelease
            ))
        return (self.major, self.minor, self.patch, pre)

    def __str__(self) -> str:
        text = f"{self.major}.{self.minor}.{self.patch}"
        if self.prerelease:
            text += "-" + ".".join(self.prerelease)
        if self.build:
            text += "+" + ".".join(self.build)
        return text

    def __eq__(self, other: object) -> bool:
        if type(other) is not SemVer:
            return NotImplemented
        return self._precedence_key() == other._precedence_key()

    def __hash__(self) -> int:
        return hash(self._precedence_key())

    def __lt__(self, other: object) -> bool:
        if type(other) is not SemVer:
            return NotImplemented
        return self._precedence_key() < other._precedence_key()

    def __le__(self, other: object) -> bool:
        if type(other) is not SemVer:
            return NotImplemented
        return self._precedence_key() <= other._precedence_key()

    def __gt__(self, other: object) -> bool:
        if type(other) is not SemVer:
            return NotImplemented
        return self._precedence_key() > other._precedence_key()

    def __ge__(self, other: object) -> bool:
        if type(other) is not SemVer:
            return NotImplemented
        return self._precedence_key() >= other._precedence_key()


def _semver_unchecked(major, minor, patch, prerelease, build) -> SemVer:
    obj = object.__new__(SemVer)
    object.__setattr__(obj, "major", major)
    object.__setattr__(obj, "minor", minor)
    object.__setattr__(obj, "patch", patch)
    object.__setattr__(obj, "prerelease", prerelease)
    object.__setattr__(obj, "build", build)
    return obj


@dataclass(frozen=True, slots=True)
class _Comparator:
    op: str  # one of "", "==", ">=", ">", "<=", "<"
    version: SemVer

    def __str__(self) -> str:
        return f"{self.op}{self.version}"

    @property
    def is_exact(self) -> bool:
        return self.op in ("", "==")

    def matches(self, version: SemVer) -> bool:
        if self.is_exact:
            # An exact pin that names build metadata pins that build; a pin
            # without build matches any build of the same precedence.
            if version != self.version:
                return False
            return not self.version.build or version.build == self.version.build
        if self.op == ">=":
            return version >= self.version
        if self.op == ">":
            return version > self.version
        if self.op == "<=":
            return version <= self.version
        return version < self.version


@dataclass(frozen=True, slots=True)
class VersionRange:
    """Exact version, or comma-joined ``>=``/``>``/``<=``/``<``/``==``.

    ``^``, ``~``, ``*``, ``!=``, ``||`` and implicit ranges are rejected.
    A prerelease version matches only when an exact comparator pins it
    (or the resolver passes ``allow_prerelease`` because another constraint
    on the same plugin exact-pins it).
    """

    comparators: tuple[_Comparator, ...]

    @classmethod
    def parse(cls, text: object) -> "VersionRange":
        if type(text) is not str or not text.strip() or len(text) > 512:
            raise ManifestError(f"invalid version range: {text!r}", code="invalid_range")
        if any(ch in text for ch in "^~*!|;()"):
            raise ManifestError(
                f"unsupported version range syntax: {text!r}", code="invalid_range"
            )
        parts = text.split(",")
        if len(parts) > 16:
            raise ManifestError("too many version comparators", code="invalid_range")
        comparators: list[_Comparator] = []
        seen: set[str] = set()
        for part in parts:
            part = part.strip()
            match = re.fullmatch(r"(>=|<=|==|>|<)?\s*(\S+)", part)
            if match is None:
                raise ManifestError(
                    f"invalid version comparator: {part!r}", code="invalid_range"
                )
            op = match.group(1) or ""
            if op == "" and len(parts) > 1:
                raise ManifestError(
                    "a bare exact version cannot be combined with other comparators; "
                    "use ==",
                    code="invalid_range",
                )
            try:
                version = SemVer.parse(match.group(2))
            except ManifestError:
                raise ManifestError(
                    f"invalid version in range: {part!r}", code="invalid_range"
                ) from None
            comparator = _Comparator(op, version)
            if str(comparator) in seen:
                raise ManifestError(
                    f"duplicate version comparator: {comparator}", code="invalid_range"
                )
            seen.add(str(comparator))
            comparators.append(comparator)
        return cls(tuple(comparators))

    def __str__(self) -> str:
        return ",".join(str(c) for c in self.comparators)

    @property
    def exact_pins(self) -> tuple[SemVer, ...]:
        return tuple(c.version for c in self.comparators if c.is_exact)

    def pins_exactly(self, version: SemVer) -> bool:
        return any(c.is_exact and c.matches(version) for c in self.comparators)

    def matches(self, version: SemVer | str, *, allow_prerelease: bool = False) -> bool:
        if type(version) is str:
            version = SemVer.parse(version)
        if type(version) is not SemVer:
            raise ManifestError("expected a SemVer version", code="invalid_version")
        if version.is_prerelease and not allow_prerelease and not self.pins_exactly(version):
            return False
        return all(c.matches(version) for c in self.comparators)


# --------------------------------------------------------------------------
# Observer API negotiation
# --------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ApiRange:
    major: int
    min_minor: int
    max_minor: int

    def __post_init__(self) -> None:
        for name in ("major", "min_minor", "max_minor"):
            value = getattr(self, name)
            if type(value) is not int or not 0 <= value <= 1_000_000:
                raise ManifestError(f"observer_api.{name} must be an integer in 0..1000000")
        if self.major < 1:
            raise ManifestError("observer_api.major must be at least 1")
        if self.min_minor > self.max_minor:
            raise ManifestError("observer_api minor range is inverted")

    def to_dict(self) -> dict:
        return {
            "major": self.major,
            "min_minor": self.min_minor,
            "max_minor": self.max_minor,
        }


@dataclass(frozen=True, slots=True)
class NegotiatedApi:
    major: int
    minor: int

    def to_dict(self) -> dict:
        return {"major": self.major, "minor": self.minor}


#: The current host implements observer API 1.0 only.
DEFAULT_HOST_API = ApiRange(1, 0, 0)


def negotiate_api(plugin_api: ApiRange, host_api: ApiRange) -> NegotiatedApi:
    """Major must match; the negotiated minor is the intersection maximum."""
    if type(plugin_api) is not ApiRange or type(host_api) is not ApiRange:
        raise ManifestError("expected ApiRange values", code="api_mismatch")
    if plugin_api.major != host_api.major:
        raise ManifestError(
            f"observer API major {plugin_api.major} does not match host major "
            f"{host_api.major}",
            code="api_mismatch",
        )
    low = max(plugin_api.min_minor, host_api.min_minor)
    high = min(plugin_api.max_minor, host_api.max_minor)
    if low > high:
        raise ManifestError(
            f"observer API minor ranges [{plugin_api.min_minor}, {plugin_api.max_minor}] "
            f"and host [{host_api.min_minor}, {host_api.max_minor}] do not intersect",
            code="api_mismatch",
        )
    return NegotiatedApi(plugin_api.major, high)


# --------------------------------------------------------------------------
# Manifest model
# --------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Entrypoint:
    module: str
    factory: str

    def __str__(self) -> str:
        return f"{self.module}:{self.factory}"


@dataclass(frozen=True, slots=True)
class PluginDependency:
    plugin_id: str
    version_range: VersionRange
    optional: bool = False


@dataclass(frozen=True, slots=True)
class PythonDependency:
    """Structural only: the PEP 440 requirement is not evaluated here."""

    name: str
    requirement: str


@dataclass(frozen=True, slots=True)
class Capabilities:
    requested: tuple[str, ...] = ()
    required: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Isolation:
    minimum: str
    supported: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Resources:
    memory_mib: int
    cpu_seconds: int
    wall_seconds: int
    pids: int
    disk_mib: int
    output_bytes: int

    def to_dict(self) -> dict:
        return {name: getattr(self, name) for name in _RESOURCE_CAPS}


@dataclass(frozen=True, slots=True)
class ConfigField:
    type: str  # string | number | boolean | enum
    enum: tuple = ()
    default: object = None
    has_default: bool = False


@dataclass(frozen=True, slots=True)
class PluginManifest:
    """A validated manifest. Construct via parse_manifest/validate_manifest."""

    schema_version: int
    plugin_id: str
    version: SemVer
    kind: str
    entrypoint: Entrypoint
    observer_api: ApiRange
    forgemind_requires: str
    python_requires: str
    event_types: tuple[str, ...]
    capabilities: Capabilities
    isolation: Isolation
    resources: Resources
    license: str
    description: str
    dependencies: tuple[PluginDependency, ...] = ()
    python_dependencies: tuple[PythonDependency, ...] = ()
    config_schema: tuple[tuple[str, ConfigField], ...] = ()
    state_schema_version: int = 0
    homepage: str | None = None
    repository: str | None = None
    # (namespaced key, canonical JSON of the value); non-security metadata.
    extensions: tuple[tuple[str, str], ...] = ()

    def to_dict(self) -> dict:
        """Normalized manifest dict: defaults filled, sets sorted."""
        doc: dict = {
            "schema_version": self.schema_version,
            "plugin_id": self.plugin_id,
            "version": str(self.version),
            "kind": self.kind,
            "entrypoint": str(self.entrypoint),
            "observer_api": self.observer_api.to_dict(),
            "forgemind_requires": self.forgemind_requires,
            "python_requires": self.python_requires,
            "event_types": sorted(self.event_types),
            "dependencies": [
                {
                    "plugin_id": dep.plugin_id,
                    "version_range": str(dep.version_range),
                    "optional": dep.optional,
                }
                for dep in sorted(self.dependencies, key=lambda d: d.plugin_id)
            ],
            "python_dependencies": [
                {"name": dep.name, "version_range": dep.requirement}
                for dep in sorted(
                    self.python_dependencies, key=lambda d: d.name.lower()
                )
            ],
            "capabilities": {
                "requested": sorted(self.capabilities.requested),
                "required": sorted(self.capabilities.required),
            },
            "isolation": {
                "minimum": self.isolation.minimum,
                "supported": sorted(
                    self.isolation.supported, key=ISOLATION_LEVELS.index
                ),
            },
            "resources": self.resources.to_dict(),
            "state_schema_version": self.state_schema_version,
            "license": self.license,
            "description": self.description,
        }
        if self.config_schema:
            schema: dict = {}
            for name, field in sorted(self.config_schema):
                spec: dict = {"type": field.type}
                if field.type == "enum":
                    spec["enum"] = list(field.enum)
                if field.has_default:
                    spec["default"] = field.default
                schema[name] = spec
            doc["config_schema"] = schema
        if self.homepage is not None:
            doc["homepage"] = self.homepage
        if self.repository is not None:
            doc["repository"] = self.repository
        if self.extensions:
            doc["extensions"] = {
                key: json.loads(value) for key, value in sorted(self.extensions)
            }
        return doc

    @property
    def manifest_sha256(self) -> str:
        return hashlib.sha256(canonical_json_bytes(self.to_dict())).hexdigest()


# --------------------------------------------------------------------------
# Manifest validation helpers
# --------------------------------------------------------------------------

_REQUIRED_FIELDS = {
    "schema_version", "plugin_id", "version", "kind", "entrypoint",
    "observer_api", "forgemind_requires", "python_requires", "event_types",
    "capabilities", "isolation", "resources", "license", "description",
}
_OPTIONAL_FIELDS = {
    "dependencies", "python_dependencies", "config_schema",
    "state_schema_version", "homepage", "repository", "extensions",
}


def _check_keys(obj: object, required: set, optional: set, path: str) -> dict:
    if type(obj) is not dict:
        raise _fail(path, "expected an object")
    if any(type(key) is not str for key in obj):
        raise _fail(path, "object keys must be strings")
    keys = set(obj)
    unknown = keys - required - optional
    if unknown:
        raise _fail(path, f"unknown field(s): {', '.join(sorted(unknown))}")
    missing = required - keys
    if missing:
        raise _fail(path, f"missing required field(s): {', '.join(sorted(missing))}")
    return obj


def _string(value: object, path: str, *, max_len: int = 1024) -> str:
    if type(value) is not str:
        raise _fail(path, "expected a string")
    if len(value) > max_len or "\x00" in value:
        raise _fail(path, "string is too long or contains NUL")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise _fail(path, "string contains a lone surrogate") from None
    return value


def _int_in(value: object, path: str, low: int, high: int) -> int:
    if type(value) is not int or not low <= value <= high:
        raise _fail(path, f"expected an integer in {low}..{high}")
    return value


def _list(value: object, path: str, *, max_items: int) -> list:
    if type(value) is not list:
        raise _fail(path, "expected an array")
    if len(value) > max_items:
        raise _fail(path, f"array exceeds {max_items} items")
    return value


def _plugin_id(value: object, path: str) -> str:
    text = _string(value, path, max_len=128)
    if _PLUGIN_ID_RE.fullmatch(text) is None:
        raise _fail(path, "invalid plugin_id (1-128 ASCII, existing host rule)")
    return text


def _requirement_string(value: object, path: str) -> str:
    text = _string(value, path, max_len=256)
    if (
        not text
        or text != text.strip()
        or _REQUIREMENT_CHARS_RE.fullmatch(text) is None
    ):
        raise _fail(path, "invalid requirement string (PEP 440 is not evaluated here)")
    return text


def _entrypoint(value: object) -> Entrypoint:
    text = _string(value, "entrypoint", max_len=256)
    module, sep, factory = text.partition(":")
    if not sep or ":" in factory or not module or not factory:
        raise _fail("entrypoint", "expected module:factory")
    segments = module.split(".")
    if len(segments) > 8 or any(
        _IDENTIFIER_RE.fullmatch(seg) is None or keyword.iskeyword(seg)
        for seg in segments
    ):
        raise _fail("entrypoint", "invalid module path")
    if segments[0] == "forgemind":
        raise _fail("entrypoint", "plugin module must not shadow the host package")
    if _IDENTIFIER_RE.fullmatch(factory) is None or keyword.iskeyword(factory):
        raise _fail("entrypoint", "invalid factory name")
    return Entrypoint(module, factory)


def _https_url(value: object, path: str) -> str:
    text = _string(value, path, max_len=2048)
    if any(ord(ch) <= 0x20 or ord(ch) == 0x7F for ch in text) or "\\" in text:
        raise _fail(path, "URL contains whitespace, control characters, or backslash")
    try:
        parts = urlsplit(text)
        port = parts.port
    except ValueError:
        raise _fail(path, "invalid URL") from None
    if not text.startswith("https://") or parts.scheme != "https" or not parts.hostname:
        raise _fail(path, "only https URLs with a host are allowed")
    if parts.username is not None or parts.password is not None:
        raise _fail(path, "URL must not contain credentials")
    if port is not None and not 1 <= port <= 65535:
        raise _fail(path, "invalid URL port")
    host = parts.hostname
    if ":" not in host and any(
        _HOST_LABEL_RE.fullmatch(label) is None for label in host.split(".")
    ):
        raise _fail(path, "invalid URL host")
    return text


def _license(value: object) -> str:
    text = _string(value, "license", max_len=128)
    if not text or text != text.strip():
        raise _fail("license", "expected an SPDX identifier or LicenseRef-*")
    # SPDX expression syntax only; identifier existence is not verified
    # against the SPDX list in this increment.
    tokens = text.replace("(", " ( ").replace(")", " ) ").split()
    depth = 0
    expect_operand = True
    for token in tokens:
        if token == "(":
            if not expect_operand:
                raise _fail("license", "invalid SPDX expression")
            depth += 1
        elif token == ")":
            if expect_operand or depth == 0:
                raise _fail("license", "invalid SPDX expression")
            depth -= 1
        elif token in ("AND", "OR", "WITH"):
            if expect_operand:
                raise _fail("license", "invalid SPDX expression")
            expect_operand = True
        elif token.upper() in ("AND", "OR", "WITH"):
            raise _fail("license", "SPDX operators must be uppercase AND/OR/WITH")
        else:
            if not expect_operand:
                raise _fail("license", "invalid SPDX expression")
            if token.startswith("LicenseRef"):
                valid = _LICENSE_REF_RE.fullmatch(token) is not None
            else:
                valid = _LICENSE_ID_RE.fullmatch(token) is not None and not token.endswith((".", "-"))
            if not valid:
                raise _fail("license", f"invalid SPDX identifier {token!r}")
            expect_operand = False
    if depth != 0 or expect_operand:
        raise _fail("license", "invalid SPDX expression")
    return text


def _string_set(
    value: object, path: str, *, max_items: int, allowed: frozenset | None = None
) -> tuple[str, ...]:
    items = _list(value, path, max_items=max_items)
    result: list[str] = []
    for item in items:
        text = _string(item, path, max_len=128)
        if allowed is not None and text not in allowed:
            raise _fail(path, f"unsupported value {text!r}")
        result.append(text)
    if len(set(result)) != len(result):
        raise _fail(path, "duplicate values are not allowed")
    return tuple(sorted(result))


def _dependencies(value: object) -> tuple[PluginDependency, ...]:
    items = _list(value, "dependencies", max_items=64)
    deps: list[PluginDependency] = []
    seen: set[str] = set()
    for index, item in enumerate(items):
        path = f"dependencies[{index}]"
        obj = _check_keys(item, {"plugin_id", "version_range"}, {"optional"}, path)
        plugin_id = _plugin_id(obj["plugin_id"], f"{path}.plugin_id")
        if plugin_id in seen:
            raise _fail(path, f"duplicate dependency on {plugin_id!r}")
        seen.add(plugin_id)
        raw_range = _string(obj["version_range"], f"{path}.version_range", max_len=512)
        try:
            version_range = VersionRange.parse(raw_range)
        except ManifestError as exc:
            raise _fail(f"{path}.version_range", str(exc)) from None
        optional = obj.get("optional", False)
        if type(optional) is not bool:
            raise _fail(f"{path}.optional", "expected a boolean")
        deps.append(PluginDependency(plugin_id, version_range, optional))
    return tuple(sorted(deps, key=lambda d: d.plugin_id))


def _python_dependencies(value: object) -> tuple[PythonDependency, ...]:
    items = _list(value, "python_dependencies", max_items=64)
    deps: list[PythonDependency] = []
    seen: set[str] = set()
    for index, item in enumerate(items):
        path = f"python_dependencies[{index}]"
        obj = _check_keys(item, {"name", "version_range"}, set(), path)
        name = _string(obj["name"], f"{path}.name", max_len=128)
        if _PYTHON_NAME_RE.fullmatch(name) is None:
            raise _fail(f"{path}.name", "invalid distribution name")
        normalized = re.sub(r"[-_.]+", "-", name).lower()
        if normalized in seen:
            raise _fail(path, f"duplicate Python dependency {name!r}")
        seen.add(normalized)
        requirement = _requirement_string(
            obj["version_range"], f"{path}.version_range"
        )
        deps.append(PythonDependency(name, requirement))
    return tuple(sorted(deps, key=lambda d: d.name.lower()))


def _config_schema(value: object) -> tuple[tuple[str, ConfigField], ...]:
    if type(value) is not dict:
        raise _fail("config_schema", "expected an object")
    if len(value) > 64:
        raise _fail("config_schema", "too many config fields")
    if any(type(key) is not str for key in value):
        raise _fail("config_schema", "field names must be strings")
    fields: list[tuple[str, ConfigField]] = []
    for name in sorted(value):
        path = f"config_schema.{name}"
        if _CONFIG_NAME_RE.fullmatch(name) is None:
            raise _fail("config_schema", f"invalid config field name {name!r}")
        spec = _check_keys(value[name], {"type"}, {"enum", "default"}, path)
        field_type = spec["type"]
        if field_type not in ("string", "number", "boolean", "enum"):
            raise _fail(f"{path}.type", "only string/number/boolean/enum are supported")
        enum: tuple = ()
        if field_type == "enum":
            if "enum" not in spec:
                raise _fail(path, "enum field requires an enum list")
            raw_enum = _list(spec["enum"], f"{path}.enum", max_items=64)
            if not raw_enum:
                raise _fail(f"{path}.enum", "enum must not be empty")
            for item in raw_enum:
                if type(item) not in (str, int, float, bool) and item is not None:
                    raise _fail(f"{path}.enum", "enum values must be scalars")
                if type(item) is str and len(item) > 256:
                    raise _fail(f"{path}.enum", "enum string too long")
                if type(item) is float and not math.isfinite(item):
                    raise _fail(f"{path}.enum", "enum number must be finite")
            canonical = [canonical_json_bytes(item) for item in raw_enum]
            if len(set(canonical)) != len(canonical):
                raise _fail(f"{path}.enum", "duplicate enum values")
            enum = tuple(raw_enum)
        elif "enum" in spec:
            raise _fail(path, "enum list is only allowed for enum fields")
        has_default = "default" in spec
        default = spec.get("default")
        if has_default:
            if _SECRET_NAME_RE.search(name):
                raise _fail(path, "secret-like config fields must not carry defaults")
            if field_type == "string" and (
                type(default) is not str or len(default) > 1024
            ):
                raise _fail(f"{path}.default", "expected a string default")
            if field_type == "number" and (
                type(default) not in (int, float)
                or (type(default) is float and not math.isfinite(default))
            ):
                raise _fail(f"{path}.default", "expected a number default")
            if field_type == "boolean" and type(default) is not bool:
                raise _fail(f"{path}.default", "expected a boolean default")
            if field_type == "enum" and canonical_json_bytes(default) not in {
                canonical_json_bytes(item) for item in enum
            }:
                raise _fail(f"{path}.default", "default must be one of the enum values")
        fields.append((name, ConfigField(field_type, enum, default, has_default)))
    return tuple(fields)


def _extensions(value: object) -> tuple[tuple[str, str], ...]:
    if type(value) is not dict:
        raise _fail("extensions", "expected an object")
    if len(value) > 32:
        raise _fail("extensions", "too many extension keys")
    if any(type(key) is not str for key in value):
        raise _fail("extensions", "extension keys must be strings")
    result: list[tuple[str, str]] = []
    for key in sorted(value):
        if _EXTENSION_KEY_RE.fullmatch(key) is None:
            raise _fail(
                "extensions",
                f"extension key {key!r} must be namespaced like 'vendor.name'",
            )
        try:
            encoded = canonical_json_bytes(value[key]).decode("utf-8")
        except (ValueError, TypeError, RecursionError):
            raise _fail(
                "extensions", f"extension {key!r} is not valid JSON data"
            ) from None
        if len(encoded.encode("utf-8")) > 8192:
            raise _fail("extensions", f"extension {key!r} value too large")
        result.append((key, encoded))
    return tuple(result)


def validate_manifest(
    doc: object, *, host_event_types: Iterable[str] = HOST_EVENT_TYPES
) -> PluginManifest:
    """Validate a decoded manifest object. Unknown fields are rejected."""
    allowed_events = frozenset(host_event_types)
    if not allowed_events or any(type(t) is not str for t in allowed_events):
        raise ManifestError("host_event_types must be a nonempty set of strings")
    obj = _check_keys(doc, _REQUIRED_FIELDS, _OPTIONAL_FIELDS, "manifest")

    if type(obj["schema_version"]) is not int or obj["schema_version"] != 1:
        raise _fail(
            "schema_version", "only schema_version 1 is supported",
            code="unsupported_schema",
        )
    plugin_id = _plugin_id(obj["plugin_id"], "plugin_id")
    raw_version = _string(obj["version"], "version", max_len=128)
    try:
        version = SemVer.parse(raw_version)
    except ManifestError as exc:
        raise _fail("version", str(exc)) from None
    if obj["kind"] != "observer":
        raise _fail("kind", "only kind 'observer' is supported")
    entrypoint = _entrypoint(obj["entrypoint"])

    api_obj = _check_keys(
        obj["observer_api"], {"major", "min_minor", "max_minor"}, set(), "observer_api"
    )
    try:
        observer_api = ApiRange(
            api_obj["major"], api_obj["min_minor"], api_obj["max_minor"]
        )
    except ManifestError as exc:
        raise _fail("observer_api", str(exc)) from None

    event_types = _string_set(
        obj["event_types"], "event_types", max_items=64, allowed=allowed_events
    )
    if not event_types:
        raise _fail("event_types", "must not be empty")

    cap_obj = _check_keys(
        obj["capabilities"], {"requested", "required"}, set(), "capabilities"
    )
    requested = _string_set(
        cap_obj["requested"], "capabilities.requested",
        max_items=16, allowed=KNOWN_CAPABILITIES,
    )
    required = _string_set(
        cap_obj["required"], "capabilities.required",
        max_items=16, allowed=KNOWN_CAPABILITIES,
    )
    if not set(required) <= set(requested):
        raise _fail("capabilities.required", "must be a subset of requested")

    iso_obj = _check_keys(
        obj["isolation"], {"minimum", "supported"}, set(), "isolation"
    )
    supported = _string_set(
        iso_obj["supported"], "isolation.supported",
        max_items=len(ISOLATION_LEVELS), allowed=frozenset(ISOLATION_LEVELS),
    )
    if not supported:
        raise _fail("isolation.supported", "must not be empty")
    minimum = iso_obj["minimum"]
    if type(minimum) is not str or minimum not in ISOLATION_LEVELS:
        raise _fail("isolation.minimum", "unknown isolation level")
    if minimum not in supported:
        raise _fail("isolation.minimum", "must be one of isolation.supported")
    supported = tuple(sorted(supported, key=ISOLATION_LEVELS.index))

    res_obj = _check_keys(obj["resources"], set(_RESOURCE_CAPS), set(), "resources")
    resources = Resources(**{
        name: _int_in(res_obj[name], f"resources.{name}", 1, cap)
        for name, cap in _RESOURCE_CAPS.items()
    })

    description = _string(obj["description"], "description", max_len=4096)
    if not description.strip():
        raise _fail("description", "must not be empty")
    if any((ord(ch) < 0x20 and ch != "\n") or ord(ch) == 0x7F for ch in description):
        raise _fail("description", "control characters are not allowed")
    if len(description.encode("utf-8")) > MAX_DESCRIPTION_BYTES:
        raise _fail(
            "description", f"exceeds {MAX_DESCRIPTION_BYTES} UTF-8 bytes"
        )

    return PluginManifest(
        schema_version=1,
        plugin_id=plugin_id,
        version=version,
        kind="observer",
        entrypoint=entrypoint,
        observer_api=observer_api,
        forgemind_requires=_requirement_string(
            obj["forgemind_requires"], "forgemind_requires"
        ),
        python_requires=_requirement_string(obj["python_requires"], "python_requires"),
        event_types=event_types,
        capabilities=Capabilities(requested, required),
        isolation=Isolation(minimum, supported),
        resources=resources,
        license=_license(obj["license"]),
        description=description,
        dependencies=_dependencies(obj.get("dependencies", [])),
        python_dependencies=_python_dependencies(obj.get("python_dependencies", [])),
        config_schema=_config_schema(obj.get("config_schema", {})),
        state_schema_version=_int_in(
            obj.get("state_schema_version", 0), "state_schema_version", 0, 2**31 - 1
        ),
        homepage=(
            _https_url(obj["homepage"], "homepage") if "homepage" in obj else None
        ),
        repository=(
            _https_url(obj["repository"], "repository")
            if "repository" in obj else None
        ),
        extensions=_extensions(obj.get("extensions", {})),
    )


def parse_manifest(
    data: bytes | str, *, host_event_types: Iterable[str] = HOST_EVENT_TYPES
) -> PluginManifest:
    """Strictly parse and validate manifest JSON bytes/text.

    No plugin code is imported; the entrypoint remains a string.
    """
    doc = loads_strict_json(data)
    if type(doc) is not dict:
        raise _fail("manifest", "top-level value must be an object")
    return validate_manifest(doc, host_event_types=host_event_types)


# --------------------------------------------------------------------------
# Offline resolver
# --------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class RootRequirement:
    plugin_id: str
    version_range: VersionRange | str | None = None

    def __post_init__(self) -> None:
        _plugin_id(self.plugin_id, "root.plugin_id")
        if type(self.version_range) is str:
            object.__setattr__(
                self, "version_range", VersionRange.parse(self.version_range)
            )
        elif self.version_range is not None and type(self.version_range) is not VersionRange:
            raise ManifestError("root version_range must be a VersionRange, str, or None")


@dataclass(frozen=True, slots=True)
class ResolutionLimits:
    """Defaults from the Phase 9 design. Depth counts plugin layers: a root
    is layer 1, its dependency layer 2, and so on."""

    max_plugins: int = 64
    max_edges: int = 256
    max_depth: int = 8
    max_seconds: float = 2.0
    max_search_nodes: int = 10_000
    max_candidates: int = 1024

    def __post_init__(self) -> None:
        caps = {
            "max_plugins": 256, "max_edges": 65536, "max_depth": 256,
            "max_search_nodes": 1_000_000, "max_candidates": 4096,
        }
        for name, cap in caps.items():
            value = getattr(self, name)
            if type(value) is not int or not 1 <= value <= cap:
                raise ManifestError(
                    f"limits.{name} must be an integer in 1..{cap}"
                )
        if (
            type(self.max_seconds) not in (int, float)
            or not math.isfinite(self.max_seconds)
            or not 0 < self.max_seconds <= 60
        ):
            raise ManifestError("limits.max_seconds must be in (0, 60]")


@dataclass(frozen=True, slots=True)
class ResolvedPlugin:
    manifest: PluginManifest
    negotiated_api: NegotiatedApi
    dependencies: tuple[str, ...]  # resolved dependency plugin_ids, sorted


@dataclass(frozen=True, slots=True)
class Resolution:
    plugins: tuple[ResolvedPlugin, ...]  # sorted by plugin_id
    order: tuple[str, ...]  # topological: dependencies before dependents
    canonical_lock: bytes
    lock_sha256: str

    def lock_dict(self) -> dict:
        return json.loads(self.canonical_lock.decode("utf-8"))

    def selected(self, plugin_id: str) -> ResolvedPlugin:
        for plugin in self.plugins:
            if plugin.manifest.plugin_id == plugin_id:
                return plugin
        raise KeyError(plugin_id)


@dataclass(frozen=True, slots=True)
class _Requirement:
    version_range: VersionRange | None
    chain: tuple[str, ...]  # path from a root to the requirer, inclusive
    source: str  # "root" or the requiring plugin_id


@dataclass(frozen=True, slots=True)
class _Failure:
    code: str
    message: str
    chain: tuple[str, ...]


_FAILURE_PRIORITY = {
    "dependency_cycle": 0,
    "missing_dependency": 1,
    "resolution_conflict": 2,
    "api_mismatch": 3,
    "resolution_limit": 4,
}


def _satisfies_all(version: SemVer, requirements: list[_Requirement]) -> bool:
    pinned = any(
        req.version_range is not None and req.version_range.pins_exactly(version)
        for req in requirements
    )
    if version.is_prerelease and not pinned:
        return False
    return all(
        req.version_range is None
        or req.version_range.matches(version, allow_prerelease=pinned)
        for req in requirements
    )


def _describe_requirements(requirements: list[_Requirement]) -> str:
    parts = []
    for req in requirements:
        rng = str(req.version_range) if req.version_range is not None else "(any stable)"
        via = " -> ".join(req.chain) if req.chain else "root"
        parts.append(f"{rng} (via {via})")
    return "; ".join(parts)


def resolve_plugins(
    candidates: Iterable[PluginManifest],
    roots: Iterable[RootRequirement | str],
    host_api: ApiRange = DEFAULT_HOST_API,
    *,
    enabled_optional: Iterable[tuple[str, str]] = (),
    limits: ResolutionLimits = ResolutionLimits(),
    host_event_types: Iterable[str] = HOST_EVENT_TYPES,
) -> Resolution:
    """Resolve a fixed candidate set offline. No network, no imports.

    Each plugin_id selects exactly one version: the highest feasible one,
    backtracking when a choice makes a dependency unsatisfiable. Optional
    dependencies are ignored unless their ``(plugin_id, dependency_id)``
    pair is in ``enabled_optional``. The lock is canonical JSON (see
    ``canonical_json_bytes``) and its SHA-256 is deterministic for the same
    candidate set, roots, host API, and enabled optionals, regardless of
    input ordering.
    """
    if type(host_api) is not ApiRange:
        raise ResolutionError("host_api must be an ApiRange", code="api_mismatch")
    if type(limits) is not ResolutionLimits:
        raise ResolutionError("limits must be ResolutionLimits", code="resolution_limit")

    enabled: set[tuple[str, str]] = set()
    for pair in enabled_optional:
        if (
            type(pair) is not tuple or len(pair) != 2
            or type(pair[0]) is not str or type(pair[1]) is not str
            or _PLUGIN_ID_RE.fullmatch(pair[0]) is None
            or _PLUGIN_ID_RE.fullmatch(pair[1]) is None
        ):
            raise ResolutionError(
                "enabled_optional entries must be (plugin_id, dependency_id) pairs",
                code="invalid_manifest",
            )
        enabled.add((pair[0], pair[1]))

    # Revalidate every candidate through its normalized dict so manually
    # constructed manifests cannot bypass the contract.
    by_id: dict[str, list[PluginManifest]] = {}
    seen_versions: set[tuple[str, str]] = set()
    count = 0
    for candidate in candidates:
        count += 1
        if count > limits.max_candidates:
            raise ResolutionError(
                f"candidate set exceeds {limits.max_candidates} manifests",
                code="resolution_limit",
            )
        if type(candidate) is not PluginManifest:
            raise ResolutionError(
                "candidates must be PluginManifest values", code="invalid_manifest"
            )
        try:
            manifest = validate_manifest(
                candidate.to_dict(), host_event_types=host_event_types
            )
        except (ManifestError, AttributeError, TypeError, KeyError) as exc:
            raise ResolutionError(
                f"invalid candidate manifest: {exc}", code="invalid_manifest"
            ) from None
        identity = (manifest.plugin_id, str(manifest.version))
        if identity in seen_versions:
            raise ResolutionError(
                f"source_conflict: duplicate candidate {identity[0]} {identity[1]}",
                code="source_conflict",
                chain=(identity[0],),
            )
        seen_versions.add(identity)
        by_id.setdefault(manifest.plugin_id, []).append(manifest)
    for versions in by_id.values():
        # Highest precedence first; build-metadata ties break by version
        # string so ordering never depends on input order.
        versions.sort(key=lambda m: (m.version._precedence_key(), str(m.version)),
                      reverse=True)

    root_list: list[RootRequirement] = []
    for root in roots:
        if type(root) is str:
            root = RootRequirement(root)
        if type(root) is not RootRequirement:
            raise ResolutionError(
                "roots must be RootRequirement values or plugin_id strings",
                code="invalid_manifest",
            )
        root_list.append(root)
    root_list.sort(key=lambda r: (r.plugin_id, str(r.version_range or "")))

    initial: dict[str, list[_Requirement]] = {}
    for root in root_list:
        initial.setdefault(root.plugin_id, []).append(
            _Requirement(root.version_range, (), "root")
        )

    failures: list[_Failure] = []
    failed_states: set[tuple] = set()
    deadline = time.monotonic() + float(limits.max_seconds)
    nodes = [0]

    def record(failure: _Failure) -> None:
        if len(failures) < 1000:
            failures.append(failure)

    def enabled_deps(manifest: PluginManifest) -> list[PluginDependency]:
        return [
            dep for dep in manifest.dependencies
            if not dep.optional or (manifest.plugin_id, dep.plugin_id) in enabled
        ]

    def api_ok(manifest: PluginManifest) -> bool:
        try:
            negotiate_api(manifest.observer_api, host_api)
        except ManifestError:
            return False
        return True

    def infeasibility(
        plugin_id: str, requirements: list[_Requirement]
    ) -> _Failure | None:
        """None if some candidate can satisfy, else the failure to record."""
        chain = min(
            (req.chain + (plugin_id,) for req in requirements),
            key=lambda c: (len(c), c),
        )
        versions = by_id.get(plugin_id)
        if not versions:
            return _Failure(
                "missing_dependency",
                f"missing dependency {' -> '.join(chain)}: "
                f"no candidate for {plugin_id!r}",
                chain,
            )
        satisfying = [
            m for m in versions if _satisfies_all(m.version, requirements)
        ]
        if not satisfying:
            available = ", ".join(str(m.version) for m in versions)
            return _Failure(
                "resolution_conflict",
                f"conflict on {' -> '.join(chain)}: no version of {plugin_id!r} "
                f"satisfies {_describe_requirements(requirements)}; "
                f"candidates: {available}",
                chain,
            )
        if not any(api_ok(m) for m in satisfying):
            return _Failure(
                "api_mismatch",
                f"observer API mismatch on {' -> '.join(chain)}: no satisfying "
                f"version of {plugin_id!r} negotiates with host API "
                f"{host_api.major}.{host_api.min_minor}-{host_api.max_minor}",
                chain,
            )
        return None

    def find_cycle(selected: dict[str, PluginManifest]) -> tuple[str, ...] | None:
        graph = {
            plugin_id: sorted(
                dep.plugin_id for dep in enabled_deps(manifest)
                if dep.plugin_id in selected
            )
            for plugin_id, manifest in selected.items()
        }
        visiting: list[str] = []
        done: set[str] = set()

        def visit(node: str) -> tuple[str, ...] | None:
            visiting.append(node)
            for nxt in graph[node]:
                if nxt in visiting:
                    return tuple(visiting[visiting.index(nxt):]) + (nxt,)
                if nxt not in done:
                    found = visit(nxt)
                    if found is not None:
                        return found
            visiting.pop()
            done.add(node)
            return None

        for node in sorted(graph):
            if node not in done:
                found = visit(node)
                if found is not None:
                    return found
        return None

    def search(
        selected: dict[str, PluginManifest],
        constraints: dict[str, list[_Requirement]],
    ) -> dict[str, PluginManifest] | None:
        nodes[0] += 1
        if nodes[0] > limits.max_search_nodes or time.monotonic() > deadline:
            raise ResolutionError(
                "resolution_limit: search budget exhausted "
                f"({limits.max_search_nodes} nodes / {limits.max_seconds}s)",
                code="resolution_limit",
            )
        pending = [pid for pid in constraints if pid not in selected]
        if not pending:
            return selected
        # Chains are part of the key: depth failures depend on chain length,
        # so the same selection reached by a shorter path must not be pruned
        # by a failure recorded for a longer one.
        state_key = (
            tuple(sorted((pid, str(m.version)) for pid, m in selected.items())),
            tuple(sorted(
                (pid, tuple(sorted(
                    (str(r.version_range), r.chain) for r in reqs
                )))
                for pid, reqs in constraints.items()
            )),
        )
        if state_key in failed_states:
            return None
        plugin_id = pending[0]
        requirements = constraints[plugin_id]
        failure = infeasibility(plugin_id, requirements)
        if failure is not None:
            record(failure)
            failed_states.add(state_key)
            return None
        chain = min(
            (req.chain for req in requirements), key=lambda c: (len(c), c)
        ) + (plugin_id,)
        for manifest in by_id[plugin_id]:
            if not _satisfies_all(manifest.version, requirements) or not api_ok(manifest):
                continue
            branch = _try_candidate(
                selected, constraints, manifest, chain, enabled_deps,
                infeasibility, find_cycle, record, limits,
            )
            if branch is None:
                continue
            next_selected, next_constraints = branch
            result = search(next_selected, next_constraints)
            if result is not None:
                return result
        failed_states.add(state_key)
        return None

    selected = search({}, {pid: list(reqs) for pid, reqs in initial.items()})
    if selected is None:
        if failures:
            # Deterministic attribution: deepest chain first, then failure
            # kind, then message text. Never depends on input ordering.
            best = min(
                failures,
                key=lambda f: (
                    -len(f.chain),
                    _FAILURE_PRIORITY.get(f.code, 9),
                    f.message,
                ),
            )
            raise ResolutionError(best.message, code=best.code, chain=best.chain)
        raise ResolutionError("no feasible resolution", code="resolution_conflict")

    return _build_resolution(
        selected, root_list, enabled, host_api, enabled_deps
    )


def _try_candidate(
    selected, constraints, manifest, chain, enabled_deps, infeasibility,
    find_cycle, record, limits,
):
    """Check one candidate choice; return the next state or None."""
    plugin_id = manifest.plugin_id
    if len(selected) + 1 > limits.max_plugins:
        record(_Failure(
            "resolution_limit",
            f"resolution_limit: more than {limits.max_plugins} plugins "
            f"(via {' -> '.join(chain)})",
            chain,
        ))
        return None
    if len(chain) > limits.max_depth:
        record(_Failure(
            "resolution_limit",
            f"resolution_limit: dependency depth exceeds {limits.max_depth} "
            f"layers at {' -> '.join(chain)}",
            chain,
        ))
        return None
    next_selected = dict(selected)
    next_selected[plugin_id] = manifest
    deps = enabled_deps(manifest)
    edge_count = sum(len(enabled_deps(m)) for m in next_selected.values())
    if edge_count > limits.max_edges:
        record(_Failure(
            "resolution_limit",
            f"resolution_limit: more than {limits.max_edges} dependency edges "
            f"(via {' -> '.join(chain)})",
            chain,
        ))
        return None
    cycle = find_cycle(next_selected)
    if cycle is not None:
        record(_Failure(
            "dependency_cycle",
            f"dependency cycle: {' -> '.join(cycle)}",
            cycle,
        ))
        return None
    next_constraints = {pid: list(reqs) for pid, reqs in constraints.items()}
    for dep in deps:
        requirement = _Requirement(dep.version_range, chain, plugin_id)
        dep_chain = chain + (dep.plugin_id,)
        if len(dep_chain) > limits.max_depth:
            record(_Failure(
                "resolution_limit",
                f"resolution_limit: dependency depth exceeds {limits.max_depth} "
                f"layers at {' -> '.join(dep_chain)}",
                dep_chain,
            ))
            return None
        merged = next_constraints.get(dep.plugin_id, []) + [requirement]
        if dep.plugin_id in next_selected:
            chosen = next_selected[dep.plugin_id]
            if not _satisfies_all(chosen.version, merged):
                record(_Failure(
                    "resolution_conflict",
                    f"conflict on {' -> '.join(dep_chain)}: selected "
                    f"{dep.plugin_id} {chosen.version} does not satisfy "
                    f"{_describe_requirements(merged)}",
                    dep_chain,
                ))
                return None
        else:
            failure = infeasibility(dep.plugin_id, merged)
            if failure is not None:
                record(failure)
                return None
        next_constraints[dep.plugin_id] = merged
    return next_selected, next_constraints


def _build_resolution(selected, root_list, enabled, host_api, enabled_deps) -> Resolution:
    # Topological order: dependencies before dependents, ASCII tie-break.
    indegree = {pid: 0 for pid in selected}
    dependents: dict[str, list[str]] = {pid: [] for pid in selected}
    resolved_deps: dict[str, tuple[str, ...]] = {}
    for plugin_id, manifest in selected.items():
        deps = tuple(sorted(dep.plugin_id for dep in enabled_deps(manifest)))
        resolved_deps[plugin_id] = deps
        for dep_id in deps:
            dependents[dep_id].append(plugin_id)
            indegree[plugin_id] += 1
    ready = sorted(pid for pid, degree in indegree.items() if degree == 0)
    order: list[str] = []
    while ready:
        node = ready.pop(0)
        order.append(node)
        for dependent in sorted(dependents[node]):
            indegree[dependent] -= 1
            if indegree[dependent] == 0:
                ready.append(dependent)
        ready.sort()
    if len(order) != len(selected):  # pragma: no cover - search rejects cycles
        raise ResolutionError("dependency cycle", code="dependency_cycle")

    plugins = tuple(
        ResolvedPlugin(
            manifest=selected[plugin_id],
            negotiated_api=negotiate_api(selected[plugin_id].observer_api, host_api),
            dependencies=resolved_deps[plugin_id],
        )
        for plugin_id in sorted(selected)
    )
    lock = {
        "lock_version": 1,
        "host_observer_api": host_api.to_dict(),
        "roots": [
            {
                "plugin_id": root.plugin_id,
                "version_range": (
                    str(root.version_range) if root.version_range is not None else None
                ),
            }
            for root in root_list
        ],
        "enabled_optional": [list(pair) for pair in sorted(enabled)],
        "plugins": [
            {
                "plugin_id": plugin.manifest.plugin_id,
                "version": str(plugin.manifest.version),
                "manifest_sha256": plugin.manifest.manifest_sha256,
                "manifest": plugin.manifest.to_dict(),
                "negotiated_observer_api": plugin.negotiated_api.to_dict(),
                "dependencies": list(plugin.dependencies),
            }
            for plugin in plugins
        ],
        "order": order,
    }
    canonical = canonical_json_bytes(lock)
    return Resolution(
        plugins=plugins,
        order=tuple(order),
        canonical_lock=canonical,
        lock_sha256=hashlib.sha256(canonical).hexdigest(),
    )
