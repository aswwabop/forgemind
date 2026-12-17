from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Mapping


@dataclass(frozen=True)
class Citation:
    memory_id: str
    digest: str
    start: int
    end: int

    def __post_init__(self) -> None:
        if not isinstance(self.memory_id, str) or not self.memory_id:
            raise ValueError("memory_id must be a non-empty string")
        if (
            not isinstance(self.digest, str)
            or len(self.digest) != 64
            or any(ch not in "0123456789abcdef" for ch in self.digest)
        ):
            raise ValueError("digest must be 64 lowercase hexadecimal characters")
        if (
            isinstance(self.start, bool)
            or not isinstance(self.start, int)
            or isinstance(self.end, bool)
            or not isinstance(self.end, int)
            or self.start < 0
            or self.start >= self.end
        ):
            raise ValueError("citation offsets must satisfy 0 <= start < end")


@dataclass(frozen=True)
class TaskCase:
    case_id: str
    expected_answer: str | None
    required_citation_ids: tuple[str, ...] = ()
    conflict_ids: tuple[str, ...] = ()
    requires_evidence: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.case_id, str) or not self.case_id:
            raise ValueError("case_id must be a non-empty string")
        if self.expected_answer is not None and not isinstance(self.expected_answer, str):
            raise ValueError("expected_answer must be a string or None")
        for name, values in (
            ("required_citation_ids", self.required_citation_ids),
            ("conflict_ids", self.conflict_ids),
        ):
            if not isinstance(values, tuple):
                raise ValueError(f"{name} must be a tuple")
            if any(not isinstance(value, str) or not value for value in values):
                raise ValueError(f"{name} must contain non-empty strings")
            if len(set(values)) != len(values):
                raise ValueError(f"{name} must contain unique identifiers")
        if not isinstance(self.requires_evidence, bool):
            raise ValueError("requires_evidence must be a bool")


@dataclass(frozen=True)
class TaskOutcome:
    case_id: str
    answer: str | None
    citations: tuple[Citation, ...] = ()
    reviewer_approved: bool = False


@dataclass(frozen=True)
class TaskResult:
    case_id: str
    passed: bool
    failures: tuple[str, ...]
    citation_integrity: float | None
    citations_total: int


def evaluate_task(
    case: TaskCase,
    outcome: TaskOutcome,
    valid: Mapping[str, tuple[str, int]],
) -> TaskResult:
    if case.case_id != outcome.case_id:
        raise ValueError("case and outcome identifiers do not match")

    failures: list[str] = []
    if case.expected_answer is None:
        answer_matches = outcome.answer is None or outcome.answer == ""
    else:
        answer_matches = outcome.answer == case.expected_answer
    if not answer_matches:
        failures.append("wrong_answer")

    citations = outcome.citations
    total = len(citations)
    valid_ids: set[str] = set()
    valid_count = 0

    for citation in citations:
        item = valid.get(citation.memory_id)
        is_valid = (
            item is not None
            and isinstance(item, tuple)
            and len(item) == 2
            and citation.digest == item[0]
            and isinstance(item[1], int)
            and not isinstance(item[1], bool)
            and citation.end <= item[1]
        )
        if is_valid:
            valid_ids.add(citation.memory_id)
            valid_count += 1

    if case.requires_evidence and total == 0:
        failures.append("missing_citation")
    if valid_count != total:
        failures.append("invalid_citation")

    if any(identifier not in valid_ids for identifier in case.required_citation_ids):
        failures.append("missing_required_citation")
    if any(identifier not in valid_ids for identifier in case.conflict_ids):
        failures.append("incomplete_conflict")

    integrity = valid_count / total if total else None
    return TaskResult(
        case_id=case.case_id,
        passed=not failures,
        failures=tuple(failures),
        citation_integrity=integrity,
        citations_total=total,
    )


@dataclass(frozen=True)
class CalibrationProfile:
    profile: str
    n: int
    brier: float
    bins: tuple[tuple[int, int], ...]
    calibrator_allowed: bool


def calibration_report(
    samples: list[tuple[str, float, bool | int]] | tuple[tuple[str, float, bool | int], ...],
    *,
    bins: int = 10,
    held_out: bool = False,
) -> tuple[CalibrationProfile, ...]:
    if isinstance(bins, bool) or not isinstance(bins, int) or bins <= 0:
        raise ValueError("bins must be a positive integer")
    if not isinstance(held_out, bool):
        raise ValueError("held_out must be a bool")
    if not samples:
        raise ValueError("samples must not be empty")

    grouped: dict[str, list[tuple[float, int]]] = {}
    for sample in samples:
        if not isinstance(sample, (tuple, list)) or len(sample) != 3:
            raise ValueError("each sample must contain profile, score, and label")
        profile, score, label = sample
        if not isinstance(profile, str) or not profile:
            raise ValueError("profile must be a non-empty string")
        if isinstance(score, bool) or not isinstance(score, (int, float)):
            raise ValueError("score must be a finite number in [0, 1]")
        score = float(score)
        if not math.isfinite(score) or not 0 <= score <= 1:
            raise ValueError("score must be a finite number in [0, 1]")
        if not isinstance(label, (bool, int)) or label not in (0, 1):
            raise ValueError("label must be bool or 0/1")
        grouped.setdefault(profile, []).append((score, int(label)))

    reports: list[CalibrationProfile] = []
    for profile in sorted(grouped):
        rows = grouped[profile]
        n = len(rows)
        brier = sum((score - label) ** 2 for score, label in rows) / n
        counts = [0] * bins
        supported = [0] * bins
        for score, label in rows:
            index = min(int(score * bins), bins - 1)
            counts[index] += 1
            supported[index] += label
        reports.append(
            CalibrationProfile(
                profile=profile,
                n=n,
                brier=brier,
                bins=tuple(zip(counts, supported)),
                calibrator_allowed=held_out and n >= 200,
            )
        )
    return tuple(reports)


def _nonnegative_number(value: object, name: str) -> None:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value < 0
    ):
        raise ValueError(f"{name} must be a finite non-negative number")


def _nonnegative_int(value: object, name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} must be a non-negative integer")


@dataclass(frozen=True)
class CallAccounting:
    retrieval_ms: float = 0
    packing_ms: float = 0
    provider_ms: float = 0
    base_input_tokens: int = 0
    pack_tokens: int = 0
    output_tokens: int = 0
    returned_input_tokens: int | None = None
    failed_calls: int = 0
    unresolved_reservation_usd: float = 0.0

    def __post_init__(self) -> None:
        for name in ("retrieval_ms", "packing_ms", "provider_ms", "unresolved_reservation_usd"):
            _nonnegative_number(getattr(self, name), name)
        for name in ("base_input_tokens", "pack_tokens", "output_tokens", "failed_calls"):
            _nonnegative_int(getattr(self, name), name)
        if self.returned_input_tokens is not None:
            _nonnegative_int(self.returned_input_tokens, "returned_input_tokens")

    @property
    def total_input_tokens(self) -> int:
        if self.returned_input_tokens is not None:
            return self.returned_input_tokens
        return self.base_input_tokens + self.pack_tokens

    @property
    def total_tokens(self) -> int:
        return self.total_input_tokens + self.output_tokens

    def cost_usd(self, input_price_per_million: float, output_price_per_million: float) -> float:
        _nonnegative_number(input_price_per_million, "input_price_per_million")
        _nonnegative_number(output_price_per_million, "output_price_per_million")
        return (
            self.total_input_tokens * input_price_per_million
            + self.output_tokens * output_price_per_million
        ) / 1_000_000


class CapExceeded(RuntimeError):
    """Raised when a live-call reservation would exceed a configured cap."""


class LiveCapPlanner:
    def __init__(
        self,
        max_tasks: int = 20,
        arms: int = 2,
        max_calls_per_task_arm: int = 4,
        max_tokens: int = 100_000,
        max_usd: float | None = 2.0,
        input_price_per_million: float | None = None,
        output_price_per_million: float | None = None,
    ) -> None:
        for name, value in (
            ("max_tasks", max_tasks),
            ("arms", arms),
            ("max_calls_per_task_arm", max_calls_per_task_arm),
            ("max_tokens", max_tokens),
        ):
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise ValueError(f"{name} must be a positive integer")
        if max_usd is not None:
            _nonnegative_number(max_usd, "max_usd")
            if input_price_per_million is None or output_price_per_million is None:
                raise ValueError("prices are required when max_usd is configured")
        if input_price_per_million is not None:
            _nonnegative_number(input_price_per_million, "input_price_per_million")
        if output_price_per_million is not None:
            _nonnegative_number(output_price_per_million, "output_price_per_million")

        self._max_calls = max_tasks * arms * max_calls_per_task_arm
        self._max_tokens = max_tokens
        self._max_usd = max_usd
        self._input_price = input_price_per_million
        self._output_price = output_price_per_million
        self._calls = 0
        self._reserved_tokens = 0
        self._reserved_usd = 0.0
        self._stopped = False

    @property
    def calls(self) -> int:
        return self._calls

    @property
    def reserved_tokens(self) -> int:
        return self._reserved_tokens

    @property
    def reserved_usd(self) -> float:
        return self._reserved_usd

    @property
    def stopped(self) -> bool:
        return self._stopped

    @property
    def max_calls(self) -> int:
        return self._max_calls

    def reserve(self, est_in: int, est_out: int) -> float:
        _nonnegative_int(est_in, "est_in")
        _nonnegative_int(est_out, "est_out")
        if self._stopped:
            raise CapExceeded("planner is stopped")

        tokens = est_in + est_out
        if self._calls + 1 > self._max_calls:
            raise CapExceeded("call cap exceeded")
        if self._reserved_tokens + tokens > self._max_tokens:
            raise CapExceeded("token cap exceeded")

        cost = 0.0
        if self._max_usd is not None:
            cost = (
                est_in * self._input_price + est_out * self._output_price
            ) / 1_000_000
            if self._reserved_usd + cost > self._max_usd:
                raise CapExceeded("USD cap exceeded")

        self._calls += 1
        self._reserved_tokens += tokens
        self._reserved_usd += cost
        return cost

    def record_failure(self, bounded: bool) -> None:
        if not isinstance(bounded, bool):
            raise ValueError("bounded must be a bool")
        if not bounded:
            self._stopped = True
