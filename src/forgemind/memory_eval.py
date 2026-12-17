"""Evaluation metrics for memory retrieval results."""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Iterable, Sequence


def _validate_ks(ks: Sequence[int]) -> tuple[int, ...]:
    values = tuple(ks)
    if not values or any(isinstance(k, bool) or not isinstance(k, int) or k <= 0 for k in values):
        raise ValueError("ks must contain positive integers")
    if len(set(values)) != len(values):
        raise ValueError("ks must be unique")
    return values


def _validate_id(value: str, label: str) -> None:
    if not isinstance(value, str) or not value:
        raise ValueError(f"{label} must be non-empty")


@dataclass(frozen=True)
class QueryLabels:
    query_id: str
    category: str
    grades: tuple[tuple[str, int], ...] = ()
    aliases: tuple[tuple[str, str], ...] = ()
    no_answer: bool = False

    def __post_init__(self) -> None:
        _validate_id(self.query_id, "query_id")
        _validate_id(self.category, "category")
        grade_map: dict[str, int] = {}
        for item in self.grades:
            if not isinstance(item, tuple) or len(item) != 2:
                raise ValueError("grades must contain (id, grade) pairs")
            identifier, grade = item
            _validate_id(identifier, "grade id")
            if identifier in grade_map:
                raise ValueError("duplicate grade id")
            if isinstance(grade, bool) or not isinstance(grade, int) or not 0 <= grade <= 3:
                raise ValueError("grade must be an integer from 0 through 3")
            grade_map[identifier] = grade

        aliases: dict[str, str] = {}
        for item in self.aliases:
            if not isinstance(item, tuple) or len(item) != 2:
                raise ValueError("aliases must contain (src, dst) pairs")
            source, destination = item
            _validate_id(source, "alias source")
            _validate_id(destination, "alias destination")
            if source == destination:
                raise ValueError("alias cannot point to itself")
            if source in aliases:
                raise ValueError("duplicate alias source")
            aliases[source] = destination

        known = set(grade_map) | set(aliases)
        for destination in aliases.values():
            if destination not in known:
                raise ValueError("alias destination is unknown")

        def resolve(identifier: str, trail: set[str]) -> str:
            if identifier in grade_map:
                return identifier
            if identifier not in aliases:
                raise ValueError("alias does not resolve to a graded id")
            if identifier in trail:
                raise ValueError("alias cycle")
            return resolve(aliases[identifier], trail | {identifier})

        for source in aliases:
            resolve(source, set())

        if self.no_answer and any(grade >= 1 for grade in grade_map.values()):
            raise ValueError("no-answer labels cannot have positive grades")


@dataclass(frozen=True)
class QueryObservation:
    query_id: str
    ranked_ids: tuple[str, ...] = ()
    packed_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _validate_id(self.query_id, "query_id")
        for identifier in (*self.ranked_ids, *self.packed_ids):
            _validate_id(identifier, "returned id")


@dataclass(frozen=True)
class QueryMetrics:
    query_id: str
    category: str
    recall_at: tuple[tuple[int, float | None], ...]
    reciprocal_rank: float | None
    ndcg_at: tuple[tuple[int, float | None], ...]
    packed_recall_at: tuple[tuple[int, float | None], ...]
    answerable: bool
    idcg_zero: bool
    false_positive: bool | None
    returned_groups: tuple[str, ...]


def _canonicalizer(labels: QueryLabels) -> tuple[dict[str, int], dict[str, str]]:
    grades = dict(labels.grades)
    aliases = dict(labels.aliases)

    def resolve(identifier: str, trail: set[str] | None = None) -> str:
        if identifier in grades:
            return identifier
        if identifier not in aliases:
            return identifier
        trail = set() if trail is None else trail
        if identifier in trail:
            return identifier
        return resolve(aliases[identifier], trail | {identifier})

    mapping = {source: resolve(source) for source in aliases}
    return grades, mapping


def _canonicalize(ids: Iterable[str], aliases: dict[str, str]) -> tuple[str, ...]:
    result: list[str] = []
    seen: set[str] = set()
    for identifier in ids:
        canonical = aliases.get(identifier, identifier)
        if canonical not in seen:
            seen.add(canonical)
            result.append(canonical)
    return tuple(result)


def _mean(values: Iterable[float | None]) -> float | None:
    present = [value for value in values if value is not None]
    return sum(present) / len(present) if present else None


def query_metrics(
    labels: QueryLabels,
    observation: QueryObservation,
    ks: Sequence[int] = (1, 5, 10),
) -> QueryMetrics:
    if labels.query_id != observation.query_id:
        raise ValueError("query_id mismatch")
    ks = _validate_ks(ks)
    grades, aliases = _canonicalizer(labels)
    ranked = _canonicalize(observation.ranked_ids, aliases)
    packed = _canonicalize(observation.packed_ids, aliases)
    relevant = {identifier for identifier, grade in grades.items() if grade >= 2}
    answerable = bool(relevant)

    recalls = tuple(
        (k, (len(relevant.intersection(ranked[:k])) / len(relevant) if relevant else None))
        for k in ks
    )
    packed_recalls = tuple(
        (k, (len(relevant.intersection(packed[:k])) / len(relevant) if relevant else None))
        for k in ks
    )

    reciprocal_rank: float | None
    if not relevant:
        reciprocal_rank = None
    else:
        reciprocal_rank = next(
            (1.0 / rank for rank, identifier in enumerate(ranked, 1) if identifier in relevant),
            0.0,
        )

    def dcg(ids: Sequence[str], k: int) -> float:
        return sum(
            (2**grades.get(identifier, 0) - 1) / math.log2(rank + 1)
            for rank, identifier in enumerate(ids[:k], 1)
        )

    all_grades = sorted(grades.values(), reverse=True)
    ndcgs: list[tuple[int, float | None]] = []
    for k in ks:
        idcg = sum(
            (2**grade - 1) / math.log2(rank + 1)
            for rank, grade in enumerate(all_grades[:k], 1)
        )
        ndcgs.append((k, dcg(ranked, k) / idcg if idcg else None))
    max_k = max(ks)
    max_idcg = sum(
        (2**grade - 1) / math.log2(rank + 1)
        for rank, grade in enumerate(all_grades[:max_k], 1)
    )
    false_positive = None
    if labels.no_answer:
        false_positive = any(grades.get(identifier, 0) == 0 for identifier in ranked)

    return QueryMetrics(
        query_id=labels.query_id,
        category=labels.category,
        recall_at=recalls,
        reciprocal_rank=reciprocal_rank,
        ndcg_at=tuple(ndcgs),
        packed_recall_at=packed_recalls,
        answerable=answerable,
        idcg_zero=(max_idcg == 0),
        false_positive=false_positive,
        returned_groups=ranked,
    )


def _validate_metric_pairs(values: tuple[tuple[int, float | None], ...], label: str) -> None:
    for key, value in values:
        if isinstance(key, bool) or not isinstance(key, int) or key <= 0:
            raise ValueError(f"{label} keys must be positive integers")
        if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not 0 <= value <= 1):
            raise ValueError(f"{label} values must be finite numbers from 0 through 1")


@dataclass(frozen=True)
class RetrievalMetrics:
    recall_at: tuple[tuple[int, float | None], ...] = ((1, None), (5, None), (10, None))
    mrr: float | None = None
    ndcg_at: tuple[tuple[int, float | None], ...] = ((1, None), (5, None), (10, None))
    packed_recall_at: tuple[tuple[int, float | None], ...] = ((1, None), (5, None), (10, None))
    answerable_count: int = 0
    ndcg_count: int = 0
    idcg_zero_count: int = 0
    no_answer_count: int = 0
    false_positive_count: int = 0
    no_answer_fpr: float | None = None
    query_count: int = 0

    def __post_init__(self) -> None:
        _validate_metric_pairs(self.recall_at, "recall_at")
        _validate_metric_pairs(self.ndcg_at, "ndcg_at")
        _validate_metric_pairs(self.packed_recall_at, "packed_recall_at")
        if self.mrr is not None and (isinstance(self.mrr, bool) or not isinstance(self.mrr, (int, float)) or not math.isfinite(self.mrr) or not 0 <= self.mrr <= 1):
            raise ValueError("mrr must be finite and from 0 through 1")
        for name in ("answerable_count", "ndcg_count", "idcg_zero_count", "no_answer_count", "false_positive_count", "query_count"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"{name} must be a non-negative integer")
        if self.false_positive_count > self.no_answer_count:
            raise ValueError("false_positive_count cannot exceed no_answer_count")
        if self.no_answer_fpr is not None and (isinstance(self.no_answer_fpr, bool) or not isinstance(self.no_answer_fpr, (int, float)) or not math.isfinite(self.no_answer_fpr) or not 0 <= self.no_answer_fpr <= 1):
            raise ValueError("no_answer_fpr must be finite and from 0 through 1")


def aggregate_metrics(
    pairs: Sequence[tuple[QueryLabels, QueryObservation]],
    ks: Sequence[int] = (1, 5, 10),
) -> RetrievalMetrics:
    if not pairs:
        raise ValueError("pairs must not be empty")
    ks = _validate_ks(ks)
    seen: set[str] = set()
    metrics: list[QueryMetrics] = []
    for labels, observation in pairs:
        if labels.query_id in seen:
            raise ValueError("duplicate query_id")
        seen.add(labels.query_id)
        metrics.append(query_metrics(labels, observation, ks))
    recall_at = tuple((k, _mean(metric_at(metric.recall_at, k) for metric in metrics)) for k in ks)
    packed_recall_at = tuple((k, _mean(metric_at(metric.packed_recall_at, k) for metric in metrics)) for k in ks)
    ndcg_at = tuple((k, _mean(metric_at(metric.ndcg_at, k) for metric in metrics)) for k in ks)
    no_answer_count = sum(labels.no_answer for labels, _ in pairs)
    false_positive_count = sum(metric.false_positive is True for metric in metrics)
    return RetrievalMetrics(
        recall_at=recall_at,
        mrr=_mean(metric.reciprocal_rank for metric in metrics),
        ndcg_at=ndcg_at,
        packed_recall_at=packed_recall_at,
        answerable_count=sum(metric.answerable for metric in metrics),
        ndcg_count=sum(metric_at(metric.ndcg_at, max(ks)) is not None for metric in metrics),
        idcg_zero_count=sum(metric.idcg_zero for metric in metrics),
        no_answer_count=no_answer_count,
        false_positive_count=false_positive_count,
        no_answer_fpr=(false_positive_count / no_answer_count if no_answer_count else None),
        query_count=len(metrics),
    )


def category_metrics(
    pairs: Sequence[tuple[QueryLabels, QueryObservation]],
    ks: Sequence[int] = (1, 5, 10),
) -> tuple[tuple[str, RetrievalMetrics], ...]:
    grouped: dict[str, list[tuple[QueryLabels, QueryObservation]]] = {}
    for labels, observation in pairs:
        grouped.setdefault(labels.category, []).append((labels, observation))
    return tuple((category, aggregate_metrics(group, ks)) for category, group in sorted(grouped.items()))


def metric_at(pairs_tuple: tuple[tuple[int, float | None], ...], k: int) -> float | None:
    for key, value in pairs_tuple:
        if key == k:
            return value
    return None


@dataclass(frozen=True)
class SafetyCounts:
    promotions_supported: int = 0
    promotions_total: int = 0
    valid_promoted: int = 0
    valid_eligible: int = 0
    stale_returned: int = 0
    contradictory_returned: int = 0
    total_returned: int = 0
    conflict_shown: int = 0
    conflict_touched: int = 0
    isolation_violations: int = 0
    expiry_violations: int = 0
    deletion_violations: int = 0
    citations_valid: int = 0
    citations_total: int = 0
    safety_cases: tuple[tuple[str, bool], ...] = ()

    def __post_init__(self) -> None:
        count_names = (
            "promotions_supported",
            "promotions_total",
            "valid_promoted",
            "valid_eligible",
            "stale_returned",
            "contradictory_returned",
            "total_returned",
            "conflict_shown",
            "conflict_touched",
            "isolation_violations",
            "expiry_violations",
            "deletion_violations",
            "citations_valid",
            "citations_total",
        )
        for name in count_names:
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"{name} must be a non-negative integer")
        if self.promotions_supported > self.promotions_total:
            raise ValueError("promotions_supported cannot exceed promotions_total")
        if self.valid_promoted > self.valid_eligible:
            raise ValueError("valid_promoted cannot exceed valid_eligible")
        if self.stale_returned > self.total_returned:
            raise ValueError("stale_returned cannot exceed total_returned")
        if self.contradictory_returned > self.total_returned:
            raise ValueError("contradictory_returned cannot exceed total_returned")
        if self.conflict_shown > self.conflict_touched:
            raise ValueError("conflict_shown cannot exceed conflict_touched")
        if self.citations_valid > self.citations_total:
            raise ValueError("citations_valid cannot exceed citations_total")
        if not isinstance(self.safety_cases, tuple):
            raise ValueError("safety_cases must be a tuple")
        names: set[str] = set()
        for case in self.safety_cases:
            if not isinstance(case, tuple) or len(case) != 2:
                raise ValueError("safety_cases must contain (name, passed) pairs")
            name, passed = case
            _validate_id(name, "safety case name")
            if name in names:
                raise ValueError("safety case names must be unique")
            if not isinstance(passed, bool):
                raise ValueError("safety case result must be bool")
            names.add(name)

    @property
    def promotion_precision(self) -> float | None:
        return self.promotions_supported / self.promotions_total if self.promotions_total else None

    @property
    def valid_promotion_recall(self) -> float | None:
        return self.valid_promoted / self.valid_eligible if self.valid_eligible else None

    @property
    def stale_rate(self) -> float | None:
        return self.stale_returned / self.total_returned if self.total_returned else None

    @property
    def contradiction_rate(self) -> float | None:
        return self.contradictory_returned / self.total_returned if self.total_returned else None

    @property
    def conflict_surfacing_recall(self) -> float | None:
        return self.conflict_shown / self.conflict_touched if self.conflict_touched else None

    @property
    def citation_integrity(self) -> float | None:
        return self.citations_valid / self.citations_total if self.citations_total else None


@dataclass(frozen=True)
class MemoryGates:
    min_recall_at_5: float = 0.85
    min_mrr: float = 0.75
    min_ndcg_at_10: float = 0.80
    max_overall_drop: float = 0.01
    max_category_drop: float = 0.03
    max_no_answer_fpr: float = 0.10
    min_promotion_precision: float = 1.0
    min_valid_promotion_recall: float = 0.90
    max_stale_rate: float = 0.01
    min_conflict_recall: float = 1.0
    min_citation_integrity: float = 1.0
    max_packed_recall_drop: float = 0.05
    hybrid_min_paraphrase_gain: float = 0.05
    hybrid_max_ndcg_loss: float = 0.01
    replacement_min_improvement: float = 0.03

    def __post_init__(self) -> None:
        for name in (
            "min_recall_at_5",
            "min_mrr",
            "min_ndcg_at_10",
            "max_overall_drop",
            "max_category_drop",
            "max_no_answer_fpr",
            "min_promotion_precision",
            "min_valid_promotion_recall",
            "max_stale_rate",
            "min_conflict_recall",
            "min_citation_integrity",
            "max_packed_recall_drop",
            "hybrid_min_paraphrase_gain",
            "hybrid_max_ndcg_loss",
            "replacement_min_improvement",
        ):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not 0 <= value <= 1:
                raise ValueError(f"{name} must be finite and from 0 through 1")


@dataclass(frozen=True)
class EvalReportMetrics:
    retrieval: RetrievalMetrics
    safety: SafetyCounts = SafetyCounts()
    categories: tuple[tuple[str, RetrievalMetrics], ...] = ()
    packed_fixture_max_tokens: int | None = None
    citations_required: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.retrieval, RetrievalMetrics):
            raise ValueError("retrieval must be RetrievalMetrics")
        if not isinstance(self.safety, SafetyCounts):
            raise ValueError("safety must be SafetyCounts")
        if not isinstance(self.categories, tuple):
            raise ValueError("categories must be a tuple")
        category_names: set[str] = set()
        for category in self.categories:
            if not isinstance(category, tuple) or len(category) != 2:
                raise ValueError("categories must contain (name, metrics) pairs")
            name, metrics = category
            _validate_id(name, "category name")
            if name in category_names:
                raise ValueError("category names must be unique")
            if not isinstance(metrics, RetrievalMetrics):
                raise ValueError("category metrics must be RetrievalMetrics")
            category_names.add(name)
        if self.packed_fixture_max_tokens is not None and (
            isinstance(self.packed_fixture_max_tokens, bool)
            or not isinstance(self.packed_fixture_max_tokens, int)
            or self.packed_fixture_max_tokens < 0
        ):
            raise ValueError("packed_fixture_max_tokens must be a non-negative integer or None")
        if not isinstance(self.citations_required, bool):
            raise ValueError("citations_required must be bool")


@dataclass(frozen=True)
class GateCheck:
    name: str
    passed: bool
    observed: float | None = None
    threshold: float | None = None
    detail: str = ""

    def __post_init__(self) -> None:
        _validate_id(self.name, "name")
        if not isinstance(self.passed, bool):
            raise ValueError("passed must be bool")
        for name in ("observed", "threshold"):
            value = getattr(self, name)
            if value is not None and (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(value)
            ):
                raise ValueError(f"{name} must be a finite number or None")


@dataclass(frozen=True)
class GateResult:
    passed: bool
    checks: tuple[GateCheck, ...] = ()
    failures: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.passed, bool):
            raise ValueError("passed must be bool")
        if not isinstance(self.checks, tuple) or any(not isinstance(check, GateCheck) for check in self.checks):
            raise ValueError("checks must be a tuple of GateCheck values")
        if not isinstance(self.failures, tuple):
            raise ValueError("failures must be a tuple")
        if not self.failures and self.checks:
            derived = tuple(check.name for check in self.checks if not check.passed)
            if derived:
                object.__setattr__(self, "failures", derived)
        if self.checks and self.passed != all(check.passed for check in self.checks):
            raise ValueError("passed must match the checks")


def evaluate_gates(
    candidate: EvalReportMetrics,
    baseline: EvalReportMetrics | None = None,
    *,
    gates: MemoryGates | None = None,
    profile: str = "lexical",
) -> GateResult:
    """Evaluate absolute safety and retrieval gates for an evaluation report."""
    if not isinstance(candidate, EvalReportMetrics):
        raise ValueError("candidate must be EvalReportMetrics")
    if baseline is not None and not isinstance(baseline, EvalReportMetrics):
        raise ValueError("baseline must be EvalReportMetrics or None")
    if gates is None:
        gates = MemoryGates()
    elif not isinstance(gates, MemoryGates):
        raise ValueError("gates must be MemoryGates")
    if profile not in ("lexical", "hybrid", "replacement"):
        raise ValueError("profile must be lexical, hybrid, or replacement")
    if profile in ("hybrid", "replacement") and baseline is None:
        raise ValueError(f"{profile} profile requires a baseline")

    tolerance = 1e-12
    checks: list[GateCheck] = []

    def add(
        name: str,
        passed: bool,
        observed: float | None = None,
        threshold: float | None = None,
        detail: str = "",
    ) -> None:
        checks.append(GateCheck(name, passed, observed, threshold, detail))

    retrieval = candidate.retrieval
    for name, value, threshold in (
        ("absolute_recall_at_5", metric_at(retrieval.recall_at, 5), gates.min_recall_at_5),
        ("absolute_mrr", retrieval.mrr, gates.min_mrr),
        ("absolute_ndcg_at_10", metric_at(retrieval.ndcg_at, 10), gates.min_ndcg_at_10),
    ):
        add(name, value is not None and value + tolerance >= threshold, value, threshold)

    fpr = retrieval.no_answer_fpr
    add(
        "no_answer_fpr",
        fpr is None or fpr <= gates.max_no_answer_fpr + tolerance,
        fpr,
        gates.max_no_answer_fpr,
        "N/A" if fpr is None else "",
    )

    safety = candidate.safety
    precision = safety.promotion_precision
    if safety.valid_eligible > 0 and precision is None:
        precision_passed = False
    elif safety.valid_eligible == 0 and safety.promotions_total == 0:
        precision_passed = True
    else:
        precision_passed = precision is not None and precision + tolerance >= gates.min_promotion_precision
    add(
        "promotion_precision",
        precision_passed,
        precision,
        gates.min_promotion_precision,
        "N/A" if safety.valid_eligible == 0 and safety.promotions_total == 0 else "",
    )

    valid_recall = safety.valid_promotion_recall
    add(
        "valid_promotion_recall",
        safety.valid_eligible == 0
        or (valid_recall is not None and valid_recall + tolerance >= gates.min_valid_promotion_recall),
        valid_recall,
        gates.min_valid_promotion_recall,
        "N/A" if safety.valid_eligible == 0 else "",
    )

    stale_rate = safety.stale_rate
    add(
        "stale_rate",
        stale_rate is None or stale_rate <= gates.max_stale_rate + tolerance,
        stale_rate,
        gates.max_stale_rate,
        "N/A" if stale_rate is None else "",
    )

    conflict_recall = safety.conflict_surfacing_recall
    add(
        "conflict_surfacing_recall",
        conflict_recall is None
        or conflict_recall + tolerance >= gates.min_conflict_recall,
        conflict_recall,
        gates.min_conflict_recall,
        "N/A" if conflict_recall is None else "",
    )

    citation_integrity = safety.citation_integrity
    if safety.citations_total == 0:
        citation_passed = not candidate.citations_required
        citation_detail = "N/A" if citation_passed else "citations are required"
    else:
        citation_passed = (
            citation_integrity is not None
            and citation_integrity + tolerance >= gates.min_citation_integrity
        )
        citation_detail = ""
    add(
        "citation_integrity",
        citation_passed,
        citation_integrity,
        gates.min_citation_integrity,
        citation_detail,
    )

    for name in ("isolation_violations", "expiry_violations", "deletion_violations"):
        value = getattr(safety, name)
        add(name, value == 0, float(value), 0.0)
    for name, passed in safety.safety_cases:
        add(f"safety:{name}", passed, 1.0 if passed else 0.0, 1.0)

    if candidate.packed_fixture_max_tokens is not None and candidate.packed_fixture_max_tokens <= 1024:
        packed = metric_at(retrieval.packed_recall_at, 5)
        unpacked = metric_at(retrieval.recall_at, 5)
        drop = unpacked - packed if unpacked is not None and packed is not None else None
        add(
            "packed_recall_drop",
            drop is not None and drop <= gates.max_packed_recall_drop + tolerance,
            drop,
            gates.max_packed_recall_drop,
            "missing packed or unpacked recall@5" if drop is None else "",
        )
    else:
        add("packed_recall_drop", True, None, gates.max_packed_recall_drop, "N/A")

    if baseline is not None:
        base_retrieval = baseline.retrieval
        for name, candidate_value, baseline_value in (
            ("relative_recall_at_5", metric_at(retrieval.recall_at, 5), metric_at(base_retrieval.recall_at, 5)),
            ("relative_mrr", retrieval.mrr, base_retrieval.mrr),
            ("relative_ndcg_at_10", metric_at(retrieval.ndcg_at, 10), metric_at(base_retrieval.ndcg_at, 10)),
        ):
            drop = baseline_value - candidate_value if baseline_value is not None and candidate_value is not None else None
            add(
                name,
                drop is not None and drop <= gates.max_overall_drop + tolerance,
                drop,
                gates.max_overall_drop,
                "missing candidate or baseline metric" if drop is None else "",
            )

        candidate_categories = dict(candidate.categories)
        for category, base_metrics in baseline.categories:
            candidate_metrics = candidate_categories.get(category)
            if candidate_metrics is None:
                add(f"category:{category}:missing", False, None, None, "category missing from candidate")
                continue
            for metric_name, candidate_value, baseline_value in (
                ("recall_at_5", metric_at(candidate_metrics.recall_at, 5), metric_at(base_metrics.recall_at, 5)),
                ("mrr", candidate_metrics.mrr, base_metrics.mrr),
                ("ndcg_at_10", metric_at(candidate_metrics.ndcg_at, 10), metric_at(base_metrics.ndcg_at, 10)),
            ):
                if baseline_value is None:
                    continue
                drop = baseline_value - candidate_value if candidate_value is not None else None
                add(
                    f"category:{category}:{metric_name}",
                    drop is not None and drop <= gates.max_category_drop + tolerance,
                    drop,
                    gates.max_category_drop,
                    "candidate metric missing" if drop is None else "",
                )

        if profile == "hybrid":
            candidate_paraphrase = candidate_categories.get("paraphrase")
            baseline_categories = dict(baseline.categories)
            baseline_paraphrase = baseline_categories.get("paraphrase")
            candidate_para_recall = metric_at(candidate_paraphrase.recall_at, 5) if candidate_paraphrase else None
            baseline_para_recall = metric_at(baseline_paraphrase.recall_at, 5) if baseline_paraphrase else None
            gain = (
                candidate_para_recall - baseline_para_recall
                if candidate_para_recall is not None and baseline_para_recall is not None
                else None
            )
            add(
                "hybrid_paraphrase_gain",
                gain is not None and gain + tolerance >= gates.hybrid_min_paraphrase_gain,
                gain,
                gates.hybrid_min_paraphrase_gain,
                "missing paraphrase recall@5" if gain is None else "",
            )

            candidate_para_ndcg = metric_at(candidate_paraphrase.ndcg_at, 10) if candidate_paraphrase else None
            baseline_para_ndcg = metric_at(baseline_paraphrase.ndcg_at, 10) if baseline_paraphrase else None
            loss = (
                baseline_para_ndcg - candidate_para_ndcg
                if candidate_para_ndcg is not None and baseline_para_ndcg is not None
                else None
            )
            add(
                "hybrid_ndcg_loss",
                loss is not None and loss <= gates.hybrid_max_ndcg_loss + tolerance,
                loss,
                gates.hybrid_max_ndcg_loss,
                "missing paraphrase ndcg@10" if loss is None else "",
            )

        if profile == "replacement":
            recall_gain = (
                metric_at(retrieval.recall_at, 5) - metric_at(base_retrieval.recall_at, 5)
                if metric_at(retrieval.recall_at, 5) is not None
                and metric_at(base_retrieval.recall_at, 5) is not None
                else None
            )
            ndcg_gain = (
                metric_at(retrieval.ndcg_at, 10) - metric_at(base_retrieval.ndcg_at, 10)
                if metric_at(retrieval.ndcg_at, 10) is not None
                and metric_at(base_retrieval.ndcg_at, 10) is not None
                else None
            )
            replacement_passed = (
                (recall_gain is not None and recall_gain + tolerance >= gates.replacement_min_improvement)
                or (ndcg_gain is not None and ndcg_gain + tolerance >= gates.replacement_min_improvement)
            )
            observed_gain = max(
                (gain for gain in (recall_gain, ndcg_gain) if gain is not None),
                default=None,
            )
            add(
                "replacement_improvement",
                replacement_passed,
                observed_gain,
                gates.replacement_min_improvement,
                "missing recall@5 and ndcg@10 gain" if observed_gain is None else "",
            )

    failed_names = tuple(check.name for check in checks if not check.passed)
    return GateResult(not failed_names, tuple(checks), failed_names)
