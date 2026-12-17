"""Phase 8.8 integration: opt-in worker hook, snapshot trace, perf, live caps.

Everything here is off / inert by default:

* ``MemoryWorkerHook(enabled=False)`` never calls its provider, so the
  disabled worker path is byte-for-byte the pre-8.8 path.
* ``TaskSnapshotTrace`` is an allowlist DTO: counts, citation ids and
  digests only -- never prompt, excerpt or memory body text.
* The live experiment runner requires explicit ``opt_in=True`` plus a
  host-injected transport; there is no default transport and this module
  performs no network I/O.  Caps are reserved before dispatch and a
  missing price prohibits a dollar-budgeted run (design section 7.4).
* Release decisions only admit profiles meeting every gate; a missing
  measurement is a failure, not a pass.

Standard library only.
"""

from __future__ import annotations

import hashlib
import json
import math
import random
import sys
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from time import perf_counter
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover - typing only
    from .core.models import Task

__all__ = [
    "IntegrationError",
    "TaskSnapshotTrace",
    "trace_from_pack",
    "trace_from_citations",
    "WorkerInjection",
    "MemoryWorkerHook",
    "retrieval_pack_provider",
    "percentile",
    "rss_bytes",
    "PerfReport",
    "measure_perf",
    "LiveCaps",
    "ModelPrices",
    "LiveCase",
    "LiveRequest",
    "LiveResponse",
    "LiveOutcome",
    "LiveReport",
    "LiveExperimentRunner",
    "ScriptedTransport",
    "ProfileGate",
    "ProfileMeasurement",
    "ReleaseDecision",
    "evaluate_release",
    "release_profiles",
]


class IntegrationError(ValueError):
    """Safe integration-contract error; messages never echo payload text."""


def _is_int(value: object) -> bool:
    return type(value) is int


def _count(value: object, name: str, minimum: int = 0) -> int:
    if not _is_int(value) or value < minimum:  # type: ignore[operator]
        raise IntegrationError(f"invalid {name}")
    return value  # type: ignore[return-value]


def _digest_text(value: object, name: str = "digest") -> str:
    if (
        not isinstance(value, str)
        or len(value) != 64
        or any(ch not in "0123456789abcdef" for ch in value)
    ):
        raise IntegrationError(f"invalid {name}")
    return value


def _identifier(value: object, name: str) -> str:
    if not isinstance(value, str) or not value.strip() or "\0" in value or len(value) > 256:
        raise IntegrationError(f"invalid {name}")
    return value


# --------------------------------------------------------------------------
# Task snapshot trace (counts / citation ids / digests only)
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class TaskSnapshotTrace:
    """Allowlist trace of one worker-stage memory snapshot.

    Structurally cannot carry prompt/excerpt/body text: every field is an
    identifier, a digest, or a count.
    """

    task_id: str
    stage: str
    citation_ids: tuple[str, ...]
    digests: tuple[str, ...]
    group_count: int
    omission_count: int
    token_count: int
    budget: int
    generation: int
    snapshot_digest: str

    def __post_init__(self) -> None:
        _identifier(self.task_id, "task_id")
        _identifier(self.stage, "stage")
        if not isinstance(self.citation_ids, tuple) or not isinstance(self.digests, tuple):
            raise IntegrationError("citation ids and digests must be tuples")
        for cid in self.citation_ids:
            _identifier(cid, "citation_id")
        for digest in self.digests:
            _digest_text(digest)
        if len(self.citation_ids) != len(self.digests):
            raise IntegrationError("citation ids and digests must align")
        if len(set(self.citation_ids)) != len(self.citation_ids):
            raise IntegrationError("citation ids must be unique")
        for name in ("group_count", "omission_count", "token_count", "budget", "generation"):
            _count(getattr(self, name), name)
        _digest_text(self.snapshot_digest, "snapshot_digest")
        if self.snapshot_digest != self._expected_digest():
            raise IntegrationError("snapshot digest mismatch")

    def _expected_digest(self) -> str:
        payload = {
            "task_id": self.task_id,
            "stage": self.stage,
            "citation_ids": list(self.citation_ids),
            "digests": list(self.digests),
            "group_count": self.group_count,
            "omission_count": self.omission_count,
            "token_count": self.token_count,
            "budget": self.budget,
            "generation": self.generation,
        }
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    @classmethod
    def build(
        cls,
        *,
        task_id: str,
        stage: str = "worker",
        citation_ids: Sequence[str] = (),
        digests: Sequence[str] = (),
        group_count: int = 0,
        omission_count: int = 0,
        token_count: int = 0,
        budget: int = 0,
        generation: int = 0,
    ) -> "TaskSnapshotTrace":
        fields = dict(
            task_id=task_id,
            stage=stage,
            citation_ids=tuple(citation_ids),
            digests=tuple(digests),
            group_count=group_count,
            omission_count=omission_count,
            token_count=token_count,
            budget=budget,
            generation=generation,
        )
        probe = object.__new__(cls)
        for key, value in fields.items():
            object.__setattr__(probe, key, value)
        return cls(**fields, snapshot_digest=probe._expected_digest())  # type: ignore[arg-type]

    def to_dict(self) -> dict[str, object]:
        return {
            "task_id": self.task_id,
            "stage": self.stage,
            "citation_ids": list(self.citation_ids),
            "digests": list(self.digests),
            "group_count": self.group_count,
            "omission_count": self.omission_count,
            "token_count": self.token_count,
            "budget": self.budget,
            "generation": self.generation,
            "snapshot_digest": self.snapshot_digest,
        }


def trace_from_pack(task_id: str, pack: object, *, stage: str = "worker") -> TaskSnapshotTrace:
    """Build a trace from a fusion ``ContextPack`` (duck-typed).

    Only ``pack.trace`` ids/digests plus counts are read; ``pack.text``
    and excerpts are deliberately never touched here.
    """
    trace = getattr(pack, "trace", None)
    ids = tuple(getattr(trace, "ids", ()) or ())
    digests = tuple(getattr(trace, "digests", ()) or ())
    # PackTrace ids may repeat across groups; keep first occurrence aligned
    # with its digest so the trace stays a unique citation set.
    seen: dict[str, str] = {}
    for cid, digest in zip(ids, digests):
        seen.setdefault(cid, digest)
    return TaskSnapshotTrace.build(
        task_id=task_id,
        stage=stage,
        citation_ids=tuple(seen),
        digests=tuple(seen.values()),
        group_count=len(getattr(pack, "groups", ()) or ()),
        omission_count=len(getattr(pack, "omissions", ()) or ()),
        token_count=_count(getattr(pack, "tokens", 0), "token_count"),
        budget=_count(getattr(pack, "budget", 0), "budget"),
        generation=_count(getattr(pack, "generation", 0), "generation"),
    )


def trace_from_citations(
    task_id: str,
    citations: Iterable[object],
    *,
    stage: str = "worker",
    token_count: int = 0,
) -> TaskSnapshotTrace:
    """Trace from ``memory_eval_task.Citation``-shaped objects (id+digest)."""
    seen: dict[str, str] = {}
    for citation in citations:
        seen.setdefault(
            _identifier(getattr(citation, "memory_id", None), "citation_id"),
            _digest_text(getattr(citation, "digest", None)),
        )
    return TaskSnapshotTrace.build(
        task_id=task_id,
        stage=stage,
        citation_ids=tuple(seen),
        digests=tuple(seen.values()),
        group_count=len(seen),
        token_count=token_count,
    )


# --------------------------------------------------------------------------
# Optional worker-stage hook
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class WorkerInjection:
    text: str
    trace: TaskSnapshotTrace

    def __post_init__(self) -> None:
        if not isinstance(self.text, str) or "\0" in self.text:
            raise IntegrationError("invalid injection text")
        if not isinstance(self.trace, TaskSnapshotTrace):
            raise IntegrationError("invalid injection trace")


class MemoryWorkerHook:
    """Opt-in worker-stage memory injection.

    Disabled (the default): ``prepare`` returns ``None`` without calling
    the provider, so controller behavior is unchanged.  Enabled: the
    provider returns a ContextPack-shaped object (or ``None`` for an
    empty snapshot); its rendered text is injected into the detached
    worker snapshot only, and a body-free trace is produced.
    """

    def __init__(
        self,
        provider: Callable[["Task"], object | None] | None = None,
        *,
        enabled: bool = False,
        stage: str = "worker",
    ) -> None:
        if type(enabled) is not bool:
            raise IntegrationError("enabled must be a bool")
        if provider is not None and not callable(provider):
            raise IntegrationError("provider must be callable")
        _identifier(stage, "stage")
        self.provider = provider
        self.enabled = enabled
        self.stage = stage

    def prepare(self, task: "Task") -> WorkerInjection | None:
        if not self.enabled:
            return None
        if self.provider is None:
            raise IntegrationError("enabled hook requires a provider")
        pack = self.provider(task)
        if pack is None:
            return WorkerInjection(
                "", TaskSnapshotTrace.build(task_id=task.id, stage=self.stage)
            )
        text = getattr(pack, "text", None)
        if not isinstance(text, str) or "\0" in text:
            raise IntegrationError("provider returned an invalid pack")
        return WorkerInjection(text, trace_from_pack(task.id, pack, stage=self.stage))


def retrieval_pack_provider(
    retriever: object,
    packer: object,
    *,
    limit: int = 10,
    context_window: int = 8192,
    base_prompt_tokens: int = 0,
    output_reserve: int = 0,
) -> Callable[["Task"], object]:
    """Adapt a ``MemoryRetriever`` + ``MemoryContextPacker`` to a provider.

    Duck-typed so hosts/tests can substitute fakes; the query is the task
    prompt and eligibility/packing policy stay with the host-bound
    retriever/packer objects constructed earlier.
    """
    _count(limit, "limit", 1)
    _count(context_window, "context_window", 1)
    _count(base_prompt_tokens, "base_prompt_tokens")
    _count(output_reserve, "output_reserve")
    retrieve = getattr(retriever, "retrieve_fused", None)
    pack = getattr(packer, "pack", None)
    if not callable(retrieve) or not callable(pack):
        raise IntegrationError("retriever/packer do not expose the fused pack path")

    def provider(task: "Task") -> object:
        result = retrieve(task.prompt, limit=limit)
        return pack(
            result,
            context_window=context_window,
            base_prompt_tokens=base_prompt_tokens,
            output_reserve=output_reserve,
        )

    return provider


# --------------------------------------------------------------------------
# Performance measurement (p50/p95 + RSS)
# --------------------------------------------------------------------------


def percentile(values: Sequence[float], q: float = 95.0) -> float:
    """Nearest-rank percentile; deterministic and documented for gates."""
    if not values:
        raise IntegrationError("percentile requires at least one sample")
    if type(q) not in (int, float) or not math.isfinite(float(q)) or not 0 < q <= 100:
        raise IntegrationError("invalid percentile")
    ordered = sorted(float(v) for v in values)
    if any(not math.isfinite(v) or v < 0 for v in ordered):
        raise IntegrationError("samples must be finite and nonnegative")
    rank = max(1, math.ceil(q / 100.0 * len(ordered)))
    return ordered[rank - 1]


def rss_bytes() -> int | None:
    """Current RSS in bytes where available, else peak, else ``None``.

    Linux prefers current ``VmRSS`` from /proc (so before/after deltas are
    run-local); the ``ru_maxrss`` fallback is process peak (KiB on Linux,
    bytes on macOS) and is labeled as such in reports.  Never fabricates.
    """
    try:
        with open("/proc/self/status", encoding="utf-8") as handle:
            for line in handle:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) * 1024
    except Exception:
        pass
    try:
        import resource

        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    except Exception:
        peak = 0
    if peak and peak > 0:
        return int(peak) if sys.platform == "darwin" else int(peak) * 1024
    return None


@dataclass(frozen=True)
class PerfReport:
    iterations: int
    samples_ms: tuple[float, ...]
    p50_ms: float
    p95_ms: float
    max_ms: float
    rss_before_bytes: int | None
    rss_after_bytes: int | None

    @property
    def rss_delta_bytes(self) -> int | None:
        if self.rss_before_bytes is None or self.rss_after_bytes is None:
            return None
        return self.rss_after_bytes - self.rss_before_bytes

    def to_dict(self) -> dict[str, object]:
        return {
            "iterations": self.iterations,
            "p50_ms": self.p50_ms,
            "p95_ms": self.p95_ms,
            "max_ms": self.max_ms,
            "rss_before_bytes": self.rss_before_bytes,
            "rss_after_bytes": self.rss_after_bytes,
            "rss_delta_bytes": self.rss_delta_bytes,
        }


def measure_perf(
    fn: Callable[[], object],
    *,
    iterations: int = 20,
    clock: Callable[[], float] = perf_counter,
    rss: Callable[[], int | None] = rss_bytes,
) -> PerfReport:
    """Time ``fn`` repeatedly; results are discarded, exceptions propagate."""
    if not callable(fn):
        raise IntegrationError("fn must be callable")
    _count(iterations, "iterations", 1)
    if iterations > 10_000:
        raise IntegrationError("iterations exceeds the measurement bound")
    before = rss()
    samples: list[float] = []
    for _ in range(iterations):
        start = clock()
        fn()
        samples.append(max(0.0, (clock() - start) * 1000.0))
    after = rss()
    return PerfReport(
        iterations=iterations,
        samples_ms=tuple(samples),
        p50_ms=percentile(samples, 50),
        p95_ms=percentile(samples, 95),
        max_ms=max(samples),
        rss_before_bytes=before,
        rss_after_bytes=after,
    )


# --------------------------------------------------------------------------
# Opt-in live experiment runner (mocked transport in tests; no network here)
# --------------------------------------------------------------------------

# Design 7.4 default ceilings: hosts may lower caps, never raise them here.
_CEILING_CASES = 20
_CEILING_ARMS = 2
_CEILING_CALLS_PER_CASE_ARM = 4
_CEILING_TOTAL_CALLS = 160
_CEILING_TOKENS = 100_000
_CEILING_COST_USD = 2.0


@dataclass(frozen=True)
class LiveCaps:
    max_cases: int = _CEILING_CASES
    arms: int = _CEILING_ARMS
    max_calls_per_case_arm: int = _CEILING_CALLS_PER_CASE_ARM
    max_total_calls: int = _CEILING_TOTAL_CALLS
    max_tokens: int = _CEILING_TOKENS
    max_cost_usd: float | None = _CEILING_COST_USD

    def __post_init__(self) -> None:
        for name, ceiling in (
            ("max_cases", _CEILING_CASES),
            ("arms", _CEILING_ARMS),
            ("max_calls_per_case_arm", _CEILING_CALLS_PER_CASE_ARM),
            ("max_total_calls", _CEILING_TOTAL_CALLS),
            ("max_tokens", _CEILING_TOKENS),
        ):
            value = _count(getattr(self, name), name, 1)
            if value > ceiling:
                raise IntegrationError(f"{name} exceeds the live ceiling")
        if self.max_total_calls > self.max_cases * self.arms * self.max_calls_per_case_arm:
            raise IntegrationError("max_total_calls exceeds cases x arms x calls")
        if self.max_cost_usd is not None:
            if (
                type(self.max_cost_usd) not in (int, float)
                or not math.isfinite(float(self.max_cost_usd))
                or not 0 < float(self.max_cost_usd) <= _CEILING_COST_USD
            ):
                raise IntegrationError("max_cost_usd exceeds the live ceiling")


@dataclass(frozen=True)
class ModelPrices:
    """Host-supplied prices; missing prices prohibit a dollar-budgeted run."""

    input_per_1k_usd: float
    output_per_1k_usd: float

    def __post_init__(self) -> None:
        for name in ("input_per_1k_usd", "output_per_1k_usd"):
            value = getattr(self, name)
            if type(value) not in (int, float) or not math.isfinite(float(value)) or value < 0:
                raise IntegrationError(f"invalid {name}")

    def cost(self, input_tokens: int, output_tokens: int) -> float:
        return (
            input_tokens / 1000.0 * float(self.input_per_1k_usd)
            + output_tokens / 1000.0 * float(self.output_per_1k_usd)
        )


@dataclass(frozen=True)
class LiveCase:
    case_id: str
    prompt: str

    def __post_init__(self) -> None:
        _identifier(self.case_id, "case_id")
        if not isinstance(self.prompt, str) or not self.prompt.strip() or "\0" in self.prompt:
            raise IntegrationError("invalid case prompt")


@dataclass(frozen=True)
class LiveRequest:
    case_id: str
    arm: str
    prompt: str
    call_index: int


@dataclass(frozen=True)
class LiveResponse:
    text: str
    input_tokens: int
    output_tokens: int

    def __post_init__(self) -> None:
        if not isinstance(self.text, str):
            raise IntegrationError("invalid response text")
        _count(self.input_tokens, "input_tokens")
        _count(self.output_tokens, "output_tokens")


@dataclass(frozen=True)
class LiveOutcome:
    """Body-free outcome: answer digest + counts only."""

    case_id: str
    arm: str
    status: str  # ok | failed | cap_stopped
    passed: bool | None
    input_tokens: int
    output_tokens: int
    cost_usd: float
    answer_digest: str | None


@dataclass(frozen=True)
class LiveReport:
    outcomes: tuple[LiveOutcome, ...]
    calls_dispatched: int
    total_tokens: int
    total_cost_usd: float
    stopped_reason: str | None
    unresolved_reserved_tokens: int

    @property
    def passed(self) -> int:
        return sum(1 for o in self.outcomes if o.passed)

    def to_dict(self) -> dict[str, object]:
        return {
            "calls_dispatched": self.calls_dispatched,
            "total_tokens": self.total_tokens,
            "total_cost_usd": self.total_cost_usd,
            "stopped_reason": self.stopped_reason,
            "unresolved_reserved_tokens": self.unresolved_reserved_tokens,
            "outcomes": [
                {
                    "case_id": o.case_id,
                    "arm": o.arm,
                    "status": o.status,
                    "passed": o.passed,
                    "input_tokens": o.input_tokens,
                    "output_tokens": o.output_tokens,
                    "cost_usd": o.cost_usd,
                    "answer_digest": o.answer_digest,
                }
                for o in self.outcomes
            ],
        }


class ScriptedTransport:
    """Deterministic mocked transport for cap checks; never networks."""

    def __init__(self, responses: Iterable[LiveResponse | Exception]) -> None:
        self._responses = list(responses)
        self.requests: list[LiveRequest] = []

    def __call__(self, request: LiveRequest) -> LiveResponse:
        self.requests.append(request)
        if not self._responses:
            raise IntegrationError("scripted transport exhausted")
        item = self._responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class LiveExperimentRunner:
    """Paired-arm live runner with reserve-before-dispatch caps.

    One dispatch per case/arm (no automatic retries).  Before each
    dispatch the conservative reservation must fit the call, token and
    dollar caps or dispatch stops.  A failed call's spend is charged at
    its reservation (never treated as zero) and stops further dispatch.
    Actual usage above the reservation is charged as-is and stops the
    run if it breaches a cap.
    """

    def __init__(
        self,
        transport: Callable[[LiveRequest], LiveResponse] | None = None,
        *,
        opt_in: bool = False,
        caps: LiveCaps = LiveCaps(),
        prices: ModelPrices | None = None,
        reserve_input_tokens: int = 1000,
        reserve_output_tokens: int = 1000,
        seed: int = 0,
    ) -> None:
        if type(opt_in) is not bool or not opt_in:
            raise IntegrationError("live experiment requires explicit opt_in=True")
        if transport is None or not callable(transport):
            raise IntegrationError("live experiment requires a host transport")
        if not isinstance(caps, LiveCaps):
            raise IntegrationError("invalid caps")
        if caps.max_cost_usd is not None and prices is None:
            raise IntegrationError("missing prices prohibit a dollar-budgeted run")
        if prices is not None and not isinstance(prices, ModelPrices):
            raise IntegrationError("invalid prices")
        _count(reserve_input_tokens, "reserve_input_tokens")
        _count(reserve_output_tokens, "reserve_output_tokens")
        if reserve_input_tokens + reserve_output_tokens == 0:
            raise IntegrationError("reservation must be positive")
        if not _is_int(seed):
            raise IntegrationError("invalid seed")
        self.transport = transport
        self.caps = caps
        self.prices = prices
        self.reserve_input_tokens = reserve_input_tokens
        self.reserve_output_tokens = reserve_output_tokens
        self.seed = seed

    def run(
        self,
        cases: Sequence[LiveCase],
        *,
        arms: Sequence[str] = ("disabled", "enabled"),
        check: Callable[[LiveCase, str, str], bool] | None = None,
    ) -> LiveReport:
        cases = tuple(cases)
        arms = tuple(arms)
        if len(cases) > self.caps.max_cases:
            raise IntegrationError("case count exceeds cap")
        if not arms or len(arms) > self.caps.arms or len(set(arms)) != len(arms):
            raise IntegrationError("invalid arms")
        for arm in arms:
            _identifier(arm, "arm")
        if len({c.case_id for c in cases}) != len(cases):
            raise IntegrationError("case ids must be unique")
        if check is not None and not callable(check):
            raise IntegrationError("check must be callable")

        reserve_tokens = self.reserve_input_tokens + self.reserve_output_tokens
        reserve_cost = (
            self.prices.cost(self.reserve_input_tokens, self.reserve_output_tokens)
            if self.prices is not None
            else 0.0
        )
        outcomes: list[LiveOutcome] = []
        calls = tokens = unresolved = 0
        cost = 0.0
        stopped: str | None = None

        for case in cases:
            if stopped is not None:
                break
            ordered_arms = list(arms)
            # Paired arm order randomized deterministically per case.
            random.Random(f"{self.seed}:{case.case_id}").shuffle(ordered_arms)
            for arm in ordered_arms:
                if calls + 1 > self.caps.max_total_calls:
                    stopped = "call_cap"
                    break
                if tokens + reserve_tokens > self.caps.max_tokens:
                    stopped = "token_cap"
                    break
                if (
                    self.caps.max_cost_usd is not None
                    and cost + reserve_cost > float(self.caps.max_cost_usd)
                ):
                    stopped = "cost_cap"
                    break
                request = LiveRequest(case.case_id, arm, case.prompt, calls)
                calls += 1
                try:
                    response = self.transport(request)
                    if not isinstance(response, LiveResponse):
                        raise IntegrationError("transport returned an invalid response")
                except Exception:
                    # Failed-call spend is bounded by, and charged at, its
                    # reservation -- a missing charge is not zero cost.
                    tokens += reserve_tokens
                    cost += reserve_cost
                    unresolved += reserve_tokens
                    outcomes.append(
                        LiveOutcome(case.case_id, arm, "failed", None, 0, 0, reserve_cost, None)
                    )
                    stopped = "failed_call_unresolved_spend"
                    break
                actual_tokens = response.input_tokens + response.output_tokens
                actual_cost = (
                    self.prices.cost(response.input_tokens, response.output_tokens)
                    if self.prices is not None
                    else 0.0
                )
                tokens += actual_tokens
                cost += actual_cost
                passed = bool(check(case, arm, response.text)) if check else None
                outcomes.append(
                    LiveOutcome(
                        case.case_id,
                        arm,
                        "ok",
                        passed,
                        response.input_tokens,
                        response.output_tokens,
                        actual_cost,
                        hashlib.sha256(response.text.encode("utf-8")).hexdigest(),
                    )
                )
                if tokens > self.caps.max_tokens:
                    stopped = "token_cap_exceeded"
                    break
                if self.caps.max_cost_usd is not None and cost > float(self.caps.max_cost_usd):
                    stopped = "cost_cap_exceeded"
                    break
        return LiveReport(tuple(outcomes), calls, tokens, cost, stopped, unresolved)


# --------------------------------------------------------------------------
# Release gate: only profiles meeting every gate
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class ProfileGate:
    profile: str
    min_success_rate: float = 1.0
    max_p95_ms: float | None = None
    max_rss_bytes: int | None = None
    min_citation_integrity: float = 1.0
    max_safety_failures: int = 0

    def __post_init__(self) -> None:
        _identifier(self.profile, "profile")
        for name in ("min_success_rate", "min_citation_integrity"):
            value = getattr(self, name)
            if type(value) not in (int, float) or not math.isfinite(float(value)) or not 0 <= value <= 1:
                raise IntegrationError(f"invalid {name}")
        if self.max_p95_ms is not None and (
            type(self.max_p95_ms) not in (int, float)
            or not math.isfinite(float(self.max_p95_ms))
            or self.max_p95_ms < 0
        ):
            raise IntegrationError("invalid max_p95_ms")
        if self.max_rss_bytes is not None:
            _count(self.max_rss_bytes, "max_rss_bytes")
        _count(self.max_safety_failures, "max_safety_failures")


@dataclass(frozen=True)
class ProfileMeasurement:
    profile: str
    success_rate: float | None
    p95_ms: float | None
    rss_bytes: int | None
    citation_integrity: float | None
    safety_failures: int | None


@dataclass(frozen=True)
class ReleaseDecision:
    profile: str
    released: bool
    reasons: tuple[str, ...]  # failure codes; empty when released


def evaluate_release(
    measurements: Iterable[ProfileMeasurement],
    gates: Iterable[ProfileGate],
) -> tuple[ReleaseDecision, ...]:
    """Fail-closed: missing measurement/metric or any gate miss blocks."""
    by_profile = {m.profile: m for m in measurements}
    decisions: list[ReleaseDecision] = []
    for gate in gates:
        measurement = by_profile.get(gate.profile)
        if measurement is None:
            decisions.append(ReleaseDecision(gate.profile, False, ("missing_measurement",)))
            continue
        reasons: list[str] = []
        if measurement.success_rate is None or measurement.success_rate < gate.min_success_rate:
            reasons.append("success_rate")
        if gate.max_p95_ms is not None and (
            measurement.p95_ms is None or measurement.p95_ms > gate.max_p95_ms
        ):
            reasons.append("p95_ms")
        if gate.max_rss_bytes is not None and (
            measurement.rss_bytes is None or measurement.rss_bytes > gate.max_rss_bytes
        ):
            reasons.append("rss_bytes")
        if (
            measurement.citation_integrity is None
            or measurement.citation_integrity < gate.min_citation_integrity
        ):
            reasons.append("citation_integrity")
        if (
            measurement.safety_failures is None
            or measurement.safety_failures > gate.max_safety_failures
        ):
            reasons.append("safety_failures")
        decisions.append(ReleaseDecision(gate.profile, not reasons, tuple(reasons)))
    return tuple(decisions)


def release_profiles(
    measurements: Iterable[ProfileMeasurement],
    gates: Iterable[ProfileGate],
) -> tuple[str, ...]:
    return tuple(d.profile for d in evaluate_release(measurements, gates) if d.released)
