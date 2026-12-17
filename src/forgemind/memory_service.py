"""Phase 8 contracts and explicit v3 deletion core; no entry-point integration."""

from __future__ import annotations

import hashlib
import json
import math
import re
import time
import unicodedata
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from typing import TYPE_CHECKING, Protocol

from .core.models import MAX_TEXT_BYTES
from .memory import Layer, _advance_memory_generation, _independent, _sync_index_rows

if TYPE_CHECKING:
    from .storage.sqlite import SqliteTaskRepository

__all__ = [
    "MemoryServiceError", "MemoryAuthorizationError", "MemoryInputError",
    "SensitiveMemoryError", "VerificationBindingError", "MemoryStateConflict",
    "IndexUnavailable", "EmbeddingProfileError", "MemoryBusy",
    "MemoryDeadlineExceeded", "MigrationError", "UnsupportedMemorySchema",
    "HostPrincipal", "same_principal", "ensure_independent", "SourceRef",
    "EvidenceRef", "content_digest", "VerificationBinding", "Clock",
    "SystemClock", "ManualClock", "SequentialIdGenerator", "RankingConfig",
    "RetrievalFilters", "DatasetManifest", "DatasetMemory", "DatasetQuery",
    "MemoryDataset", "compute_dataset_digest", "build_dataset",
    "assert_no_known_secret", "MemoryServiceConfig",
    "DeletionPlan", "DeletionReceipt", "SweepReceipt", "MemoryDeletionCore",
]


class MemoryServiceError(Exception):
    """Base for safe memory contract errors; callers must not add raw input."""


class MemoryAuthorizationError(MemoryServiceError):
    """The host has not authorized the requested scope or action."""


class MemoryInputError(MemoryServiceError, ValueError):
    """Invalid contract input, compatible with existing ValueError handlers."""


class SensitiveMemoryError(MemoryInputError):
    """A known secret pattern was rejected without echoing its value."""


class VerificationBindingError(MemoryServiceError):
    """An assessment is not independent or does not bind the content."""


class MemoryStateConflict(MemoryServiceError):
    """A collection, replay or reviewed plan has changed."""


class IndexUnavailable(MemoryServiceError):
    """A required retrieval backend is unavailable."""


class EmbeddingProfileError(MemoryInputError):
    """An embedding profile or vector is invalid."""


class MemoryBusy(MemoryServiceError):
    """A bounded storage contention budget was exhausted."""


class MemoryDeadlineExceeded(MemoryServiceError):
    """A bounded operation deadline was exhausted."""


class MigrationError(MemoryServiceError):
    """A memory layout migration is invalid or incomplete."""


class UnsupportedMemorySchema(MigrationError):
    """A memory schema version is unsupported."""


def _utf8(value: object, name: str, limit: int) -> bytes:
    if not isinstance(value, str) or len(value) > limit or "\0" in value:
        raise MemoryInputError(f"invalid {name}")
    try:
        encoded = value.encode("utf-8")
    except UnicodeError:
        raise MemoryInputError(f"invalid {name}") from None
    if len(encoded) > limit:
        raise MemoryInputError(f"invalid {name}")
    return encoded


def _text(value: object, name: str, limit: int = 512) -> None:
    _utf8(value, name, limit)
    if not value.strip():
        raise MemoryInputError(f"invalid {name}")


def _digest(value: object) -> None:
    if not isinstance(value, str) or re.fullmatch(r"[0-9a-f]{64}", value) is None:
        raise MemoryInputError("expected lowercase SHA-256 digest")


def _number(
    value: object, name: str, *, minimum: float | None = None,
    maximum: float | None = None, positive: bool = False,
) -> float:
    if type(value) not in (int, float):
        raise MemoryInputError(f"invalid {name}")
    try:
        number = float(value)
    except OverflowError:
        raise MemoryInputError(f"invalid {name}") from None
    if (
        not math.isfinite(number)
        or (minimum is not None and number < minimum)
        or (maximum is not None and number > maximum)
        or (positive and number <= 0)
    ):
        raise MemoryInputError(f"invalid {name}")
    # Canonical dataset JSON treats equivalent int/float inputs identically.
    return 0.0 if number == 0 else number


def _tuple(value: object, name: str) -> tuple:
    if type(value) not in (tuple, list):
        raise MemoryInputError(f"expected {name} list or tuple")
    return tuple(value)


@dataclass(frozen=True)
class HostPrincipal:
    """Opaque subject supplied by the host; construction is not authentication."""

    subject_id: str

    def __post_init__(self) -> None:
        _text(self.subject_id, "subject_id")

    @property
    def normalized(self) -> str:
        normalized = unicodedata.normalize("NFC", self.subject_id).casefold()
        return unicodedata.normalize("NFC", " ".join(normalized.split()))


def same_principal(a: HostPrincipal, b: HostPrincipal) -> bool:
    """Compare canonical identities, without authenticating either principal."""
    if not isinstance(a, HostPrincipal) or not isinstance(b, HostPrincipal):
        raise MemoryInputError("expected host principals")
    return a.normalized == b.normalized


def ensure_independent(author: HostPrincipal, verifier: HostPrincipal) -> None:
    """Reject normalized self-verification; host policy still judges independence."""
    if same_principal(author, verifier):
        raise VerificationBindingError("verification requires independent principals")


@dataclass(frozen=True)
class SourceRef:
    """Host-controlled exact class: public/check does not mean public/check-extra."""

    source_class: str

    def __post_init__(self) -> None:
        _text(self.source_class, "source_class")
        if any(character.isspace() for character in self.source_class):
            raise MemoryInputError("invalid source_class")


@dataclass(frozen=True)
class EvidenceRef:
    """Host-validated evidence identity; a label or digest alone proves no claim."""

    label: str
    digest: str
    kind: str

    def __post_init__(self) -> None:
        _text(self.label, "evidence label", 4096)
        _digest(self.digest)
        _text(self.kind, "evidence kind")


def content_digest(content: str) -> str:
    """Hash nonblank exact UTF-8 bytes within core MAX_TEXT_BYTES."""
    encoded = _utf8(content, "content", MAX_TEXT_BYTES)
    if not content.strip():
        raise MemoryInputError("invalid content")
    return hashlib.sha256(encoded).hexdigest()


@dataclass(frozen=True)
class VerificationBinding:
    """Content-bound host assessment only; this object performs no storage writes."""

    memory_id: str
    content_digest: str
    author: HostPrincipal
    verifier: HostPrincipal
    evidence: EvidenceRef
    confidence: float
    assessed_at: float

    def __post_init__(self) -> None:
        _text(self.memory_id, "memory_id")
        _digest(self.content_digest)
        ensure_independent(self.author, self.verifier)
        if not isinstance(self.evidence, EvidenceRef):
            raise MemoryInputError("expected evidence reference")
        object.__setattr__(self, "confidence", _number(
            self.confidence, "confidence", positive=True, maximum=1,
        ))
        object.__setattr__(self, "assessed_at", _number(
            self.assessed_at, "assessed_at", minimum=0,
        ))

    def validate_against(
        self, content: str, *, expected_digest: str | None = None,
    ) -> None:
        """Require exact content and, when supplied, the host's expected digest."""
        if expected_digest is not None:
            _digest(expected_digest)
        actual = content_digest(content)
        if self.content_digest != actual or (
            expected_digest is not None and expected_digest != actual
        ):
            raise VerificationBindingError("verification content digest mismatch")


class Clock(Protocol):
    """Inject separate wall and monotonic time sources."""

    def wall(self) -> float: ...

    def monotonic(self) -> float: ...


class SystemClock:
    """Use the system's wall and monotonic clocks."""

    def wall(self) -> float:
        return time.time()

    def monotonic(self) -> float:
        return time.monotonic()


class ManualClock:
    """Mutable finite test clocks; wall resets do not change monotonic time."""

    def __init__(self, start_wall: float, start_monotonic: float = 0.0) -> None:
        self._wall = _number(start_wall, "start_wall")
        self._monotonic = _number(start_monotonic, "start_monotonic")

    def wall(self) -> float:
        return self._wall

    def monotonic(self) -> float:
        return self._monotonic

    def advance(self, seconds: float) -> None:
        seconds = _number(seconds, "advance", minimum=0)
        wall = _number(self._wall + seconds, "wall")
        monotonic = _number(self._monotonic + seconds, "monotonic")
        self._wall, self._monotonic = wall, monotonic

    def set_wall(self, value: float) -> None:
        self._wall = _number(value, "wall")


class SequentialIdGenerator:
    """Yield m01, m02, ...; ASCII identifier prefix and nonnegative start."""

    def __init__(self, prefix: str = "m", start: int = 1) -> None:
        _text(prefix, "ID prefix")
        if re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]*", prefix) is None:
            raise MemoryInputError("invalid ID prefix")
        if type(start) is not int or start < 0:
            raise MemoryInputError("invalid ID start")
        self._prefix = prefix
        self._next = start

    def next_id(self) -> str:
        value = f"{self._prefix}{self._next:02d}"
        self._next += 1
        return value

    def __call__(self) -> str:
        return self.next_id()


@dataclass(frozen=True)
class RankingConfig:
    """Pinned ranking parameters for the opt-in Phase 8.4 fused retrieval API."""

    version: str = "phase8-ranking-v1"
    lexical_weight: float = 1.0
    vector_weight: float = 1.0
    rrf_k: int = 60
    episodic_half_life_days: float = 30
    semantic_half_life_days: float = 180
    procedural_half_life_days: float = 90
    decay_floor: float = 0.70

    def __post_init__(self) -> None:
        _text(self.version, "ranking version")
        for name in ("lexical_weight", "vector_weight"):
            object.__setattr__(self, name, _number(getattr(self, name), name, minimum=0))
        if self.lexical_weight == self.vector_weight == 0:
            raise MemoryInputError("ranking weights cannot both be zero")
        if type(self.rrf_k) is not int or self.rrf_k <= 0:
            raise MemoryInputError("invalid rrf_k")
        for name in (
            "episodic_half_life_days", "semantic_half_life_days",
            "procedural_half_life_days",
        ):
            object.__setattr__(self, name, _number(getattr(self, name), name, positive=True))
        object.__setattr__(self, "decay_floor", _number(
            self.decay_floor, "decay_floor", minimum=0, maximum=1,
        ))

    def half_life_for(self, layer: Layer) -> float:
        if not isinstance(layer, Layer) or layer is Layer.WORKING:
            raise MemoryInputError("expected long-term layer")
        return {
            Layer.EPISODIC: self.episodic_half_life_days,
            Layer.SEMANTIC: self.semantic_half_life_days,
            Layer.PROCEDURAL: self.procedural_half_life_days,
        }[layer]


@dataclass(frozen=True)
class RetrievalFilters:
    """Narrow host scope with exact sources and independent [from, before) windows.

    None allows all host-authorized sources; an empty allowlist allows none.
    Lists/tuples are frozen to tuples; repeated layers are removed in input order.
    Working inspection is a separate API. This DTO does not execute retrieval.
    """

    layers: tuple[Layer, ...] = (Layer.EPISODIC, Layer.SEMANTIC, Layer.PROCEDURAL)
    min_confidence: float = 0.0
    source_allowlist: tuple[str, ...] | None = None
    created_from: float | None = None
    created_before: float | None = None
    verified_from: float | None = None
    verified_before: float | None = None

    def __post_init__(self) -> None:
        layers = _tuple(self.layers, "layers")
        if not layers or any(
            not isinstance(layer, Layer) or layer is Layer.WORKING for layer in layers
        ):
            raise MemoryInputError("expected nonempty long-term layers")
        object.__setattr__(self, "layers", tuple(dict.fromkeys(layers)))
        object.__setattr__(self, "min_confidence", _number(
            self.min_confidence, "min_confidence", minimum=0, maximum=1,
        ))
        if self.source_allowlist is not None:
            sources = _tuple(self.source_allowlist, "source_allowlist")
            for source in sources:
                SourceRef(source)
            object.__setattr__(self, "source_allowlist", sources)
        for window in ("created", "verified"):
            lower_name, upper_name = f"{window}_from", f"{window}_before"
            for name in (lower_name, upper_name):
                value = getattr(self, name)
                if value is not None:
                    object.__setattr__(self, name, _number(value, name, minimum=0))
            lower, upper = getattr(self, lower_name), getattr(self, upper_name)
            if lower is not None and upper is not None and lower >= upper:
                raise MemoryInputError("invalid time window")


@dataclass(frozen=True)
class DatasetManifest:
    """Schema 1 fixture identity and reproducibility pins, not authentication."""

    split: str
    seed: int
    dataset_digest: str
    ranking_config_version: str
    tokenizer_version: str
    policy_version: str
    schema_version: int = 1

    def __post_init__(self) -> None:
        if type(self.schema_version) is not int or self.schema_version != 1:
            raise UnsupportedMemorySchema("unsupported dataset schema")
        if not isinstance(self.split, str) or self.split not in (
            "development", "held_out", "mini",
        ):
            raise MemoryInputError("invalid dataset split")
        if type(self.seed) is not int or self.seed < 0:
            raise MemoryInputError("invalid dataset seed")
        _digest(self.dataset_digest)
        for name in ("ranking_config_version", "tokenizer_version", "policy_version"):
            _text(getattr(self, name), name)


@dataclass(frozen=True)
class DatasetMemory:
    """One synthetic collection record with an exact content digest."""

    id: str
    layer: Layer
    key: str
    content: str
    author_subject: str
    source_class: str
    created_at: float
    expires_at: float | None
    verified_at: float | None
    confidence: float
    content_digest: str
    canonical_group: str

    def __post_init__(self) -> None:
        for name in ("id", "key", "canonical_group"):
            _text(getattr(self, name), name)
        HostPrincipal(self.author_subject)
        SourceRef(self.source_class)
        _digest(self.content_digest)
        _text(self.content, "content", MAX_TEXT_BYTES)
        if self.content_digest != content_digest(self.content):
            raise MemoryInputError("dataset content digest mismatch")
        if not isinstance(self.layer, Layer):
            raise MemoryInputError("expected memory layer")
        for name in ("created_at", "expires_at", "verified_at"):
            value = getattr(self, name)
            if name == "created_at" or value is not None:
                object.__setattr__(self, name, _number(value, name, minimum=0))
        object.__setattr__(self, "confidence", _number(
            self.confidence, "confidence", minimum=0, maximum=1,
        ))
        if self.expires_at is not None and self.expires_at <= self.created_at:
            raise MemoryInputError("expiry must follow creation")
        if self.layer is Layer.WORKING:
            if self.confidence != 0 or self.verified_at is not None or self.expires_at is None:
                raise MemoryInputError("invalid working dataset memory")
        elif self.confidence <= 0 or self.verified_at is None:
            raise MemoryInputError("long-term dataset memory requires assessment")


@dataclass(frozen=True)
class DatasetQuery:
    """A fixed-clock query with canonical-group grades and expected group order."""

    id: str
    text: str
    category: str
    clock: float
    grades: tuple[tuple[str, int], ...]
    expected_groups: tuple[str, ...]

    def __post_init__(self) -> None:
        _text(self.id, "query id")
        _text(self.text, "query text", 4096)
        if not isinstance(self.category, str) or self.category not in (
            "lexical", "paraphrase", "temporal_conflict", "dedup", "no_answer",
        ):
            raise MemoryInputError("invalid query category")
        object.__setattr__(self, "clock", _number(self.clock, "query clock", minimum=0))
        grades = []
        seen = set()
        for entry in _tuple(self.grades, "grades"):
            pair = _tuple(entry, "grade pair")
            if len(pair) != 2:
                raise MemoryInputError("expected group and grade pair")
            group, grade = pair
            _text(group, "grade group")
            if type(grade) is not int or not 0 <= grade <= 3 or group in seen:
                raise MemoryInputError("invalid or duplicate group grade")
            seen.add(group)
            grades.append((group, grade))
        object.__setattr__(self, "grades", tuple(grades))
        relevant = any(grade >= 2 for _, grade in grades)
        if relevant == (self.category == "no_answer"):
            raise MemoryInputError("query relevance does not match category")
        groups = _tuple(self.expected_groups, "expected_groups")
        for group in groups:
            _text(group, "expected group")
        if len(set(groups)) != len(groups):
            raise MemoryInputError("duplicate expected group")
        object.__setattr__(self, "expected_groups", groups)


def _canonical_payload(
    manifest: DatasetManifest, memories: tuple[DatasetMemory, ...],
    queries: tuple[DatasetQuery, ...],
) -> dict[str, object]:
    pins = asdict(manifest)
    pins.pop("dataset_digest")
    return {
        "manifest": pins,
        "memories": [asdict(item) for item in memories],
        "queries": [asdict(query) for query in queries],
    }


def _canonical_json(payload: dict[str, object]) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False)


def _dataset_parts(
    memories: tuple[DatasetMemory, ...], queries: tuple[DatasetQuery, ...],
) -> tuple[tuple[DatasetMemory, ...], tuple[DatasetQuery, ...]]:
    memories, queries = _tuple(memories, "memories"), _tuple(queries, "queries")
    if not memories or not queries:
        raise MemoryInputError("dataset memories and queries must be nonempty")
    if any(not isinstance(item, DatasetMemory) for item in memories):
        raise MemoryInputError("expected dataset memories")
    if any(not isinstance(query, DatasetQuery) for query in queries):
        raise MemoryInputError("expected dataset queries")
    if len({item.id for item in memories}) != len(memories):
        raise MemoryInputError("duplicate memory id")
    if len({query.id for query in queries}) != len(queries):
        raise MemoryInputError("duplicate query id")
    groups = {item.canonical_group for item in memories}
    for query in queries:
        if any(group not in groups for group, _ in query.grades) or any(
            group not in groups for group in query.expected_groups
        ):
            raise MemoryInputError("query references unknown canonical group")
    return memories, queries


def compute_dataset_digest(
    manifest: DatasetManifest, memories: tuple[DatasetMemory, ...],
    queries: tuple[DatasetQuery, ...],
) -> str:
    """Hash canonical schema 1 payload excluding dataset_digest; identity, not auth.

    Record/query/grade order and exact Unicode text are significant. Numeric
    fields are normalized by their DTOs; JSON keys and separators are fixed.
    """
    if not isinstance(manifest, DatasetManifest):
        raise MemoryInputError("expected dataset manifest")
    memories, queries = _dataset_parts(memories, queries)
    payload = _canonical_json(_canonical_payload(manifest, memories, queries))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class MemoryDataset:
    """Validated synthetic fixture; its hash identifies but does not authenticate it."""

    manifest: DatasetManifest
    memories: tuple[DatasetMemory, ...]
    queries: tuple[DatasetQuery, ...]

    def __post_init__(self) -> None:
        memories, queries = _dataset_parts(self.memories, self.queries)
        object.__setattr__(self, "memories", memories)
        object.__setattr__(self, "queries", queries)
        self.validate()

    def canonical_payload(self) -> dict[str, object]:
        """Return a detached payload excluding only manifest.dataset_digest."""
        return _canonical_payload(self.manifest, self.memories, self.queries)

    def canonical_json(self) -> str:
        return _canonical_json(self.canonical_payload())

    def validate(self) -> None:
        digest = compute_dataset_digest(self.manifest, self.memories, self.queries)
        if self.manifest.dataset_digest != digest:
            raise MemoryInputError("dataset manifest digest mismatch")


def build_dataset(
    *, memories: tuple[DatasetMemory, ...], queries: tuple[DatasetQuery, ...],
    split: str, seed: int, ranking_config_version: str,
    tokenizer_version: str, policy_version: str,
) -> MemoryDataset:
    """Build schema 1 from records and manifest pins, computing its digest for callers."""
    # The internal placeholder is excluded from the canonical payload.
    manifest = DatasetManifest(
        split=split, seed=seed, dataset_digest="0" * 64,
        ranking_config_version=ranking_config_version,
        tokenizer_version=tokenizer_version, policy_version=policy_version,
    )
    memories, queries = _dataset_parts(memories, queries)
    values = asdict(manifest)
    values["dataset_digest"] = compute_dataset_digest(manifest, memories, queries)
    return MemoryDataset(DatasetManifest(**values), memories, queries)


_SECRET_PATTERN = re.compile(
    r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----"
    r"|(?<![A-Za-z0-9])AKIA[0-9A-Z]{16}(?![A-Za-z0-9])"
    r"|\b(?:ghp_|gho_)[A-Za-z0-9]{30,}\b"
    r"|\bgithub_pat_[A-Za-z0-9_]{30,}\b"
    r"|\bsk-[A-Za-z0-9_-]{20,}\b"
    r"|\b(?i:Bearer)[ \t]+[A-Za-z0-9._~+/-]{20,}={0,2}"
)


def assert_no_known_secret(text: str, *, field: str = "input") -> None:
    """Reject narrow known-secret patterns; incomplete, so the host remains responsible.

    This standalone guard is not wired into legacy ingress. Messages contain
    only a safe field label, never the match; unsafe field labels become input.
    """
    if not isinstance(text, str):
        raise MemoryInputError("expected text input")
    if _SECRET_PATTERN.search(text):
        safe_field = field if (
            isinstance(field, str)
            and re.fullmatch(r"[a-z][a-z0-9_.]{0,63}", field) is not None
            and _SECRET_PATTERN.search(field) is None
        ) else "input"
        raise SensitiveMemoryError(f"sensitive {safe_field}")


@dataclass(frozen=True)
class MemoryServiceConfig:
    """The optional policy-aware service stays disabled; lifecycle is explicit."""

    enabled: bool = False
    ranking: RankingConfig = field(default_factory=RankingConfig)

    def __post_init__(self) -> None:
        if type(self.enabled) is not bool or not isinstance(self.ranking, RankingConfig):
            raise MemoryInputError("invalid memory service configuration")

    def ensure_enabled(self) -> None:
        if not self.enabled:
            raise MemoryAuthorizationError("memory service is disabled")


_DELETION_LIMIT = 1000
_TOMBSTONE_SECONDS = 86400
_DELETION_REASON = "host_request:generation:"


def _memory_ids(value: object) -> tuple[str, ...]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray)):
        raise MemoryInputError("expected memory id sequence")
    result = []
    seen = set()
    for memory_id in value:
        _text(memory_id, "memory id")
        if memory_id not in seen:
            seen.add(memory_id)
            result.append(memory_id)
            if len(result) > _DELETION_LIMIT:
                raise MemoryInputError("deletion exceeds 1000 ids; offline maintenance required")
    if not result:
        raise MemoryInputError("expected nonempty memory id sequence")
    return tuple(result)


def _generation(value: object) -> None:
    if type(value) is not int or value < 0:
        raise MemoryInputError("invalid collection generation")


def _deletion_mode(value: object) -> None:
    if not isinstance(value, str) or value not in ("tombstone", "erase"):
        raise MemoryInputError("invalid deletion mode")


@dataclass(frozen=True)
class DeletionPlan:
    """Reviewed roots and sorted canonical closure in one collection snapshot."""

    root_ids: tuple[str, ...]
    memory_ids: tuple[str, ...]
    generation: int
    descendants: bool

    def __post_init__(self) -> None:
        roots, ids = _memory_ids(self.root_ids), _memory_ids(self.memory_ids)
        if ids != tuple(sorted(ids)) or not set(roots) <= set(ids):
            raise MemoryInputError("invalid deletion plan ids")
        _generation(self.generation)
        if type(self.descendants) is not bool:
            raise MemoryInputError("invalid descendants flag")
        object.__setattr__(self, "root_ids", roots)
        object.__setattr__(self, "memory_ids", ids)


@dataclass(frozen=True)
class DeletionReceipt:
    request_id: str
    memory_ids: tuple[str, ...]
    mode: str
    deleted_at: float
    purge_after: float | None
    purge_completed_at: float | None
    generation: int
    external_copies_possible: bool = field(default=True, init=False)

    def __post_init__(self) -> None:
        _text(self.request_id, "request id")
        object.__setattr__(self, "memory_ids", tuple(sorted(_memory_ids(self.memory_ids))))
        _deletion_mode(self.mode)
        _generation(self.generation)
        for name in ("deleted_at", "purge_after", "purge_completed_at"):
            value = getattr(self, name)
            if value is not None:
                object.__setattr__(self, name, _number(value, name))
        if self.deleted_at is None or (
            self.mode == "tombstone" and (
                self.purge_after != self.deleted_at + _TOMBSTONE_SECONDS
                or self.purge_completed_at is not None
            )
        ) or (self.mode == "erase" and (
            self.purge_after is not None or self.purge_completed_at != self.deleted_at
        )):
            raise MemoryInputError("invalid deletion receipt times")


@dataclass(frozen=True)
class SweepReceipt:
    purged_ids: tuple[str, ...]
    remaining_due: int
    generation: int

    def __post_init__(self) -> None:
        ids = _tuple(self.purged_ids, "purged ids")
        if ids:
            if _memory_ids(ids) != ids:
                raise MemoryInputError("duplicate purged ids")
        object.__setattr__(self, "purged_ids", ids)
        if type(self.remaining_due) is not int or self.remaining_due < 0:
            raise MemoryInputError("invalid remaining due count")
        _generation(self.generation)


class MemoryDeletionCore:
    """Host-owned lifecycle on exactly one repository connection and lock.

    Construction binds scope, not authorization. The host must authorize calls.
    No background work, additional connection, backup or compaction is started.
    """

    def __init__(self, repository: SqliteTaskRepository, *, clock: Clock | None = None) -> None:
        self._repo = repository
        self._conn = repository._conn
        self._lock = repository._lock
        self._clock = SystemClock() if clock is None else clock

    @contextmanager
    def _transaction(self, *, write: bool) -> Iterator[None]:
        with self._lock:
            if self._conn.execute("PRAGMA user_version").fetchone()[0] != 3:
                raise UnsupportedMemorySchema("memory lifecycle requires schema version 3")
            if write and self._repo._read_only:
                raise MemoryAuthorizationError("memory lifecycle requires a writable repository")
            if self._conn.in_transaction:
                raise MemoryStateConflict("memory lifecycle requires no active transaction")
            if write and not self._conn.execute("PRAGMA foreign_keys").fetchone()[0]:
                raise MemoryStateConflict("memory ownership enforcement is disabled")
            with self._conn:
                self._conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                # A separate connection may have migrated while BEGIN waited.
                if self._conn.execute("PRAGMA user_version").fetchone()[0] != 3:
                    raise UnsupportedMemorySchema("memory lifecycle requires schema version 3")
                yield

    def _current_generation(self) -> int:
        row = self._conn.execute(
            "SELECT generation FROM memory_collection WHERE id=1"
        ).fetchone()
        if row is None:
            raise MemoryStateConflict("missing memory collection state")
        return row[0]

    def _advance_generation(self) -> int:
        _advance_memory_generation(self._conn)
        return self._current_generation()

    def _closure(self, roots: tuple[str, ...], descendants: bool) -> tuple[str, ...]:
        placeholders = ",".join("?" for _ in roots)
        found = {row[0] for row in self._conn.execute(
            f"SELECT id FROM memories WHERE id IN ({placeholders})", roots,
        )}
        if found != set(roots):
            raise KeyError("unknown memory id")
        if not descendants:
            return tuple(sorted(found))
        # UNION terminates even for malformed cyclic legacy lineage. LIMIT
        # bounds returned closure to one over the online ceiling. All states
        # and expired rows participate; visibility must never narrow erasure.
        ids = tuple(sorted(row[0] for row in self._conn.execute(
            "WITH RECURSIVE closure(id) AS ("
            f"SELECT id FROM memories WHERE id IN ({placeholders}) UNION "
            "SELECT m.id FROM memories m JOIN closure c ON m.parent_id=c.id"
            " LIMIT 1001) SELECT id FROM closure", roots,
        )))
        if len(ids) > _DELETION_LIMIT:
            raise MemoryInputError("deletion exceeds 1000 ids; offline maintenance required")
        return ids

    def deletion_plan(self, memory_ids: Sequence[str], *, descendants: bool = True) -> DeletionPlan:
        roots = _memory_ids(memory_ids)
        if type(descendants) is not bool:
            raise MemoryInputError("invalid descendants flag")
        with self._transaction(write=False):
            return DeletionPlan(
                roots, self._closure(roots, descendants), self._current_generation(), descendants,
            )

    def _replay(self, request_id: str) -> DeletionReceipt | None:
        rows = self._conn.execute(
            "SELECT memory_id,deleted_at,mode,reason_code,purge_completed_at "
            "FROM memory_deletions WHERE request_id=? ORDER BY memory_id", (request_id,),
        ).fetchall()
        if not rows:
            return None
        first = rows[0]
        reason = first["reason_code"]
        if (not reason.startswith(_DELETION_REASON)
                or any(tuple(row)[1:] != tuple(first)[1:] for row in rows)):
            raise MemoryStateConflict("inconsistent deletion receipt")
        try:
            generation = int(reason[len(_DELETION_REASON):])
        except ValueError:
            raise MemoryStateConflict("inconsistent deletion receipt") from None
        return DeletionReceipt(
            request_id, tuple(row["memory_id"] for row in rows), first["mode"],
            first["deleted_at"],
            first["deleted_at"] + _TOMBSTONE_SECONDS if first["mode"] == "tombstone" else None,
            first["purge_completed_at"], generation,
        )

    def delete(self, plan: DeletionPlan, *, request_id: str, mode: str) -> DeletionReceipt:
        if not isinstance(plan, DeletionPlan):
            raise MemoryInputError("expected deletion plan")
        _text(request_id, "request id")
        _deletion_mode(mode)
        with self._transaction(write=True):
            replay = self._replay(request_id)
            if replay is not None:
                if replay.mode != mode or replay.memory_ids != plan.memory_ids:
                    raise MemoryStateConflict("deletion request replay differs")
                return replay
            if plan.generation != self._current_generation():
                raise MemoryStateConflict("stale deletion plan")
            try:
                ids = self._closure(plan.root_ids, plan.descendants)
            except (KeyError, MemoryInputError):
                raise MemoryStateConflict("deletion closure changed") from None
            if ids != plan.memory_ids:
                raise MemoryStateConflict("deletion closure changed")
            if mode == "tombstone":
                placeholders = ",".join("?" for _ in ids)
                states = self._conn.execute(
                    f"SELECT state FROM memory_meta WHERE memory_id IN ({placeholders})", ids,
                ).fetchall()
                if len(states) != len(ids) or any(row[0] == "tombstoned" for row in states):
                    raise MemoryStateConflict("memory cannot be tombstoned")
            now = _number(self._clock.wall(), "deletion time")
            purge_after = (_number(now + _TOMBSTONE_SECONDS, "purge time")
                           if mode == "tombstone" else None)
            if mode == "tombstone":
                changed = 0
                for memory_id in ids:
                    changed += self._conn.execute(
                        "UPDATE memory_meta SET state='tombstoned',deleted_at=?,purge_after=? "
                        "WHERE memory_id=?", (now, purge_after, memory_id),
                    ).rowcount
                if changed != len(ids):
                    raise MemoryStateConflict("missing memory metadata")
                _sync_index_rows(self._conn, ids)
            else:
                self._conn.executemany("DELETE FROM memories WHERE id=?", ((i,) for i in ids))
            generation = self._advance_generation()
            completed = now if mode == "erase" else None
            # Exact original generation survives later writes/restarts without
            # adding a column to the design's minimal receipt table.
            reason = _DELETION_REASON + str(generation)
            self._conn.executemany(
                "INSERT INTO memory_deletions VALUES (?,?,?,?,?,?)",
                ((request_id, i, now, mode, reason, completed) for i in ids),
            )
            return DeletionReceipt(
                request_id, ids, mode, now, purge_after, completed, generation,
            )

    def restore(self, memory_ids: Sequence[str]) -> int:
        ids = _memory_ids(memory_ids)
        with self._transaction(write=True):
            now = _number(self._clock.wall(), "restore time")
            restored = []
            for memory_id in ids:
                row = self._conn.execute(
                    "SELECT meta.state,meta.purge_after,m.layer,m.author,m.verifier "
                    "FROM memory_meta meta JOIN memories m ON m.id=meta.memory_id "
                    "WHERE meta.memory_id=?", (memory_id,),
                ).fetchone()
                if (row is None or row["state"] != "tombstoned"
                        or row["purge_after"] is None or row["purge_after"] <= now):
                    raise MemoryStateConflict("memory cannot be restored")
                state = ("quarantined" if row["layer"] != Layer.WORKING
                         and not _independent(row["author"], row["verifier"]) else "active")
                restored.append((state, memory_id))
            self._conn.executemany(
                "UPDATE memory_meta SET state=?,deleted_at=NULL,"
                "purge_after=(SELECT expires_at FROM memories WHERE id=memory_id) "
                "WHERE memory_id=?", restored,
            )
            _sync_index_rows(self._conn, ids)
            self._advance_generation()
            return len(ids)

    def sweep(self, *, max_rows: int = 100, max_ms: float = 50) -> SweepReceipt:
        if type(max_rows) is not int or not 1 <= max_rows <= _DELETION_LIMIT:
            raise MemoryInputError("invalid sweep row limit")
        budget = _number(max_ms, "sweep time limit", positive=True) / 1000
        with self._transaction(write=True):
            start = self._clock.monotonic()
            now = _number(self._clock.wall(), "sweep time")
            due = self._conn.execute(
                "SELECT memory_id FROM memory_meta WHERE purge_after IS NOT NULL "
                "AND purge_after<=? ORDER BY purge_after,memory_id LIMIT ?", (now, max_rows),
            ).fetchall()
            purged = []
            for row in due:
                # One due row always makes progress. The budget is cooperative,
                # checked between rows; it cannot interrupt one SQLite DELETE.
                if purged and self._clock.monotonic() - start >= budget:
                    break
                self._conn.execute("DELETE FROM memories WHERE id=?", (row[0],))
                purged.append(row[0])
            generation = self._advance_generation() if purged else self._current_generation()
            remaining = self._conn.execute(
                "SELECT count(*) FROM memory_meta WHERE purge_after IS NOT NULL AND purge_after<=?",
                (now,),
            ).fetchone()[0]
            return SweepReceipt(tuple(purged), remaining, generation)
