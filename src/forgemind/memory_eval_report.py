"""Reproducible, side-effect-free reports for memory evaluations."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, fields, is_dataclass
import json
import math
from pathlib import Path
import random
import re
from typing import Any

from .memory_eval import (
    EvalReportMetrics,
    GateResult,
    MemoryGates,
    QueryLabels,
    QueryMetrics,
    QueryObservation,
    RetrievalMetrics,
    SafetyCounts,
    aggregate_metrics,
    category_metrics,
    evaluate_gates,
    query_metrics,
)
from .memory_eval_dataset import (
    DatasetQuery,
    MemoryEvalDataset,
    dataset_digest,
)

_SPLITS = ("all", "development", "held_out")
_DIGEST_RE = re.compile(r"[0-9a-f]{64}")


@dataclass(frozen=True)
class MemoryEvalReport:
    arm: str
    dataset_sha256: str
    split: str
    observations: tuple[QueryObservation, ...]
    per_query: tuple[QueryMetrics, ...]
    report_metrics: EvalReportMetrics
    schema: int = 1

    def __post_init__(self) -> None:
        if not isinstance(self.arm, str) or not self.arm:
            raise ValueError("arm must be a non-empty string")
        if not isinstance(self.dataset_sha256, str) or _DIGEST_RE.fullmatch(self.dataset_sha256) is None:
            raise ValueError("dataset_sha256 must be 64 lowercase hexadecimal characters")
        if self.split not in _SPLITS:
            raise ValueError("split must be all, development, or held_out")
        if isinstance(self.schema, bool) or not isinstance(self.schema, int) or self.schema != 1:
            raise ValueError("schema must be integer 1")
        if not isinstance(self.observations, tuple) or any(
            not isinstance(observation, QueryObservation) for observation in self.observations
        ):
            raise ValueError("observations must be a tuple of QueryObservation values")
        if not isinstance(self.per_query, tuple) or any(
            not isinstance(metrics, QueryMetrics) for metrics in self.per_query
        ):
            raise ValueError("per_query must be a tuple of QueryMetrics values")
        observation_ids = tuple(item.query_id for item in self.observations)
        metric_ids = tuple(item.query_id for item in self.per_query)
        if len(set(observation_ids)) != len(observation_ids):
            raise ValueError("observation query_ids must be unique")
        if len(self.observations) != len(self.per_query) or observation_ids != metric_ids:
            raise ValueError("observations and per_query must have matching query_ids and order")
        if not isinstance(self.report_metrics, EvalReportMetrics):
            raise ValueError("report_metrics must be EvalReportMetrics")


def run_memory_eval(
    dataset: MemoryEvalDataset,
    observations: Mapping[str, QueryObservation] | Callable[[DatasetQuery], QueryObservation],
    *,
    arm: str = "candidate",
    split: str | None = None,
    safety: SafetyCounts = SafetyCounts(),
    packed_fixture_max_tokens: int | None = None,
    citations_required: bool = False,
) -> MemoryEvalReport:
    """Compute a report from dataset labels and caller-supplied retrieval results."""
    if not isinstance(dataset, MemoryEvalDataset):
        raise ValueError("dataset must be MemoryEvalDataset")
    selected_split = "all" if split is None else split
    if selected_split not in _SPLITS:
        raise ValueError("split must be None, all, development, or held_out")
    selected = tuple(
        query for query in dataset.queries
        if selected_split == "all" or query.split == selected_split
    )
    if not selected:
        raise ValueError("selected split must contain at least one query")

    selected_ids = tuple(query.query_id for query in selected)
    if isinstance(observations, Mapping):
        provided_ids = set(observations)
        expected_ids = set(selected_ids)
        if provided_ids != expected_ids:
            missing = expected_ids - provided_ids
            extra = provided_ids - expected_ids
            raise ValueError(f"observations query_ids mismatch (missing={missing}, extra={extra})")
        ordered_observations = tuple(observations[query_id] for query_id in selected_ids)
    elif callable(observations):
        produced: list[QueryObservation] = []
        for query in selected:
            observation = observations(query)
            if not isinstance(observation, QueryObservation):
                raise ValueError("observation callable must return QueryObservation values")
            if observation.query_id != query.query_id:
                raise ValueError("observation callable returned a mismatched query_id")
            produced.append(observation)
        ordered_observations = tuple(produced)
    else:
        raise ValueError("observations must be a mapping or callable")

    pairs: list[tuple[QueryLabels, QueryObservation]] = []
    per_query: list[QueryMetrics] = []
    for query, observation in zip(selected, ordered_observations):
        if not isinstance(observation, QueryObservation):
            raise ValueError("observations must contain QueryObservation values")
        if observation.query_id != query.query_id:
            raise ValueError("observation query_id does not match dataset query")
        pairs.append((query.labels, observation))
        per_query.append(query_metrics(query.labels, observation))

    pairs_tuple = tuple(pairs)
    report_metrics = EvalReportMetrics(
        retrieval=aggregate_metrics(pairs_tuple),
        safety=safety,
        categories=category_metrics(pairs_tuple),
        packed_fixture_max_tokens=packed_fixture_max_tokens,
        citations_required=citations_required,
    )
    return MemoryEvalReport(
        arm=arm,
        dataset_sha256=dataset_digest(dataset),
        split=selected_split,
        observations=ordered_observations,
        per_query=tuple(per_query),
        report_metrics=report_metrics,
    )


def _json_value(value: Any) -> Any:
    if is_dataclass(value) and not isinstance(value, type):
        return {field.name: _json_value(getattr(value, field.name)) for field in fields(value)}
    if isinstance(value, tuple):
        return [_json_value(item) for item in value]
    if isinstance(value, list):
        return [_json_value(item) for item in value]
    if isinstance(value, dict):
        return {key: _json_value(item) for key, item in value.items()}
    return value


def report_to_dict(report: MemoryEvalReport) -> dict[str, Any]:
    if not isinstance(report, MemoryEvalReport):
        raise ValueError("report must be MemoryEvalReport")
    result = {
        "schema": report.schema,
        "arm": report.arm,
        "dataset_sha256": report.dataset_sha256,
        "split": report.split,
        "observations": [_json_value(item) for item in report.observations],
        "per_query": [_json_value(item) for item in report.per_query],
        "metrics": _json_value(report.report_metrics),
    }
    _canonical_json(result)
    return result


def _canonical_json(value: Any) -> str:
    try:
        return json.dumps(
            value, sort_keys=True, separators=(",", ":"),
            ensure_ascii=False, allow_nan=False,
        )
    except (TypeError, ValueError, OverflowError) as error:
        raise ValueError("report data must be finite and JSON-safe") from error


def _require_mapping(value: Any, field: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping) or any(not isinstance(key, str) for key in value):
        raise ValueError(f"{field} must be an object with string keys")
    return value


def _require_keys(value: Mapping[str, Any], expected: set[str], field: str) -> None:
    if set(value) != expected:
        raise ValueError(f"{field} must contain exactly {sorted(expected)}")


def _parse_observations(value: Any) -> tuple[QueryObservation, ...]:
    if not isinstance(value, list):
        raise ValueError("observations must be an array")
    result: list[QueryObservation] = []
    for index, item in enumerate(value):
        item = _require_mapping(item, f"observations[{index}]")
        _require_keys(item, {"query_id", "ranked_ids", "packed_ids"}, f"observations[{index}]")
        for key in ("query_id",):
            if not isinstance(item[key], str):
                raise ValueError(f"observations[{index}].{key} must be a string")
        for key in ("ranked_ids", "packed_ids"):
            if not isinstance(item[key], list) or any(not isinstance(entry, str) for entry in item[key]):
                raise ValueError(f"observations[{index}].{key} must be an array of strings")
        result.append(QueryObservation(item["query_id"], tuple(item["ranked_ids"]), tuple(item["packed_ids"])))
    return tuple(result)


def _parse_safety(value: Any) -> SafetyCounts:
    value = _require_mapping(value, "metrics.safety")
    count_fields = {
        "promotions_supported", "promotions_total", "valid_promoted", "valid_eligible",
        "stale_returned", "contradictory_returned", "total_returned", "conflict_shown",
        "conflict_touched", "isolation_violations", "expiry_violations",
        "deletion_violations", "citations_valid", "citations_total",
    }
    _require_keys(value, count_fields | {"safety_cases"}, "metrics.safety")
    cases_value = value["safety_cases"]
    if not isinstance(cases_value, list):
        raise ValueError("metrics.safety.safety_cases must be an array")
    cases: list[tuple[str, bool]] = []
    for index, case in enumerate(cases_value):
        if (not isinstance(case, list) or len(case) != 2
                or not isinstance(case[0], str) or not isinstance(case[1], bool)):
            raise ValueError(f"metrics.safety.safety_cases[{index}] must be [string, bool]")
        cases.append((case[0], case[1]))
    return SafetyCounts(
        **{key: value[key] for key in count_fields},
        safety_cases=tuple(cases),
    )


def report_from_dict(dataset: MemoryEvalDataset, data: Mapping[str, Any]) -> MemoryEvalReport:
    """Recompute a report from its inputs and reject altered derived metrics."""
    if not isinstance(dataset, MemoryEvalDataset):
        raise ValueError("dataset must be MemoryEvalDataset")
    data = _require_mapping(data, "report")
    _require_keys(
        data,
        {"schema", "arm", "dataset_sha256", "split", "observations", "per_query", "metrics"},
        "report",
    )
    schema = data["schema"]
    if isinstance(schema, bool) or not isinstance(schema, int) or schema != 1:
        raise ValueError("schema must be integer 1")
    arm = data["arm"]
    if not isinstance(arm, str) or not arm:
        raise ValueError("arm must be a non-empty string")
    digest = data["dataset_sha256"]
    if not isinstance(digest, str) or _DIGEST_RE.fullmatch(digest) is None:
        raise ValueError("dataset_sha256 must be 64 lowercase hexadecimal characters")
    split = data["split"]
    if not isinstance(split, str) or split not in _SPLITS:
        raise ValueError("split must be all, development, or held_out")

    observations = _parse_observations(data["observations"])
    metrics_data = _require_mapping(data["metrics"], "metrics")
    _require_keys(
        metrics_data,
        {"retrieval", "safety", "categories", "packed_fixture_max_tokens", "citations_required"},
        "metrics",
    )
    safety = _parse_safety(metrics_data["safety"])
    packed_limit = metrics_data["packed_fixture_max_tokens"]
    citations_required = metrics_data["citations_required"]
    if packed_limit is not None and (isinstance(packed_limit, bool) or not isinstance(packed_limit, int)):
        raise ValueError("metrics.packed_fixture_max_tokens must be an integer or None")
    if not isinstance(citations_required, bool):
        raise ValueError("metrics.citations_required must be bool")

    observation_map = {item.query_id: item for item in observations}
    if len(observation_map) != len(observations):
        raise ValueError("observation query_ids must be unique")
    recomputed = run_memory_eval(
        dataset, observation_map, arm=arm, split=split, safety=safety,
        packed_fixture_max_tokens=packed_limit, citations_required=citations_required,
    )
    if recomputed.dataset_sha256 != digest:
        raise ValueError("dataset_sha256 does not match dataset")

    expected_data = report_to_dict(recomputed)
    if _canonical_json(data["per_query"]) != _canonical_json(expected_data["per_query"]):
        raise ValueError("per_query metrics do not match recomputed observations")
    if _canonical_json(metrics_data) != _canonical_json(expected_data["metrics"]):
        raise ValueError("metrics do not match recomputed report")
    return recomputed


def compare_memory(
    baseline: MemoryEvalReport,
    candidate: MemoryEvalReport,
    *,
    gates: MemoryGates | None = None,
    profile: str = "lexical",
) -> GateResult:
    if not isinstance(baseline, MemoryEvalReport) or not isinstance(candidate, MemoryEvalReport):
        raise ValueError("baseline and candidate must be MemoryEvalReport values")
    if baseline.dataset_sha256 != candidate.dataset_sha256:
        raise ValueError("reports must use the same dataset digest")
    if baseline.split != candidate.split:
        raise ValueError("reports must use the same split")
    baseline_ids = {observation.query_id for observation in baseline.observations}
    candidate_ids = {observation.query_id for observation in candidate.observations}
    if baseline_ids != candidate_ids:
        raise ValueError("reports must contain the same observation query_ids")
    return evaluate_gates(
        candidate.report_metrics, baseline.report_metrics, gates=gates, profile=profile
    )


@dataclass(frozen=True)
class BootstrapResult:
    metric: str
    mean_diff: float
    ci_low: float
    ci_high: float
    resamples: int
    seed: int
    n: int


_BOOTSTRAP_METRICS = {
    **{f"recall_at_{k}": ("recall_at", k) for k in (1, 5, 10)},
    **{f"ndcg_at_{k}": ("ndcg_at", k) for k in (1, 5, 10)},
    "mrr": ("mrr", None),
}


def _query_metric_value(metrics: QueryMetrics, metric: str) -> float | None:
    field, cutoff = _BOOTSTRAP_METRICS[metric]
    if field == "mrr":
        return metrics.reciprocal_rank
    values = getattr(metrics, field)
    return next((value for k, value in values if k == cutoff), None)


def paired_bootstrap(
    baseline: MemoryEvalReport,
    candidate: MemoryEvalReport,
    *,
    metric: str = "recall_at_5",
    resamples: int = 1000,
    seed: int = 808,
) -> BootstrapResult:
    """Estimate the paired candidate-minus-baseline difference by bootstrap."""
    if not isinstance(baseline, MemoryEvalReport) or not isinstance(candidate, MemoryEvalReport):
        raise ValueError("baseline and candidate must be MemoryEvalReport values")
    if not isinstance(metric, str) or metric not in _BOOTSTRAP_METRICS:
        raise ValueError(f"unsupported metric: {metric!r}")
    if isinstance(resamples, bool) or not isinstance(resamples, int) or not 10 <= resamples <= 100000:
        raise ValueError("resamples must be an integer from 10 through 100000")
    if isinstance(seed, bool) or not isinstance(seed, int):
        raise ValueError("seed must be an integer")
    if baseline.dataset_sha256 != candidate.dataset_sha256:
        raise ValueError("reports must use the same dataset digest")
    if baseline.split != candidate.split:
        raise ValueError("reports must use the same split")

    baseline_ids = {observation.query_id for observation in baseline.observations}
    candidate_ids = {observation.query_id for observation in candidate.observations}
    if baseline_ids != candidate_ids:
        raise ValueError("reports must contain the same observation query_ids")

    baseline_metrics = {item.query_id: item for item in baseline.per_query}
    candidate_metrics = {item.query_id: item for item in candidate.per_query}
    differences: list[float] = []
    for query_id in sorted(baseline_ids):
        baseline_value = _query_metric_value(baseline_metrics[query_id], metric)
        candidate_value = _query_metric_value(candidate_metrics[query_id], metric)
        if baseline_value is not None and candidate_value is not None:
            differences.append(candidate_value - baseline_value)
    if not differences:
        raise ValueError("at least one paired query must have a value for the selected metric")

    n = len(differences)
    mean_diff = sum(differences) / n
    rng = random.Random(seed)
    means = sorted(
        sum(rng.choice(differences) for _ in range(n)) / n
        for _ in range(resamples)
    )
    ci_low = means[math.ceil(0.025 * resamples) - 1]
    ci_high = means[math.ceil(0.975 * resamples) - 1]
    return BootstrapResult(metric, mean_diff, ci_low, ci_high, resamples, seed, n)


def _dashboard_number(value: float | int | None) -> str:
    if value is None:
        return "N/A"
    if isinstance(value, int):
        return str(value)
    return f"{value:.4f}"


def _retrieval_dashboard_values(metrics: RetrievalMetrics) -> tuple[tuple[str, float | int | None], ...]:
    return (
        ("Recall@1", next((value for k, value in metrics.recall_at if k == 1), None)),
        ("Recall@5", next((value for k, value in metrics.recall_at if k == 5), None)),
        ("Recall@10", next((value for k, value in metrics.recall_at if k == 10), None)),
        ("MRR", metrics.mrr),
        ("NDCG@10", next((value for k, value in metrics.ndcg_at if k == 10), None)),
        ("Packed recall@5", next((value for k, value in metrics.packed_recall_at if k == 5), None)),
        ("No-answer FPR", metrics.no_answer_fpr),
        ("Queries", metrics.query_count),
        ("Answerable queries", metrics.answerable_count),
        ("NDCG queries", metrics.ndcg_count),
        ("No-answer queries", metrics.no_answer_count),
        ("False positives", metrics.false_positive_count),
    )


def render_dashboard(
    report: MemoryEvalReport, gate_result: GateResult | None = None
) -> str:
    """Render report metadata and aggregate metrics without query content."""
    if not isinstance(report, MemoryEvalReport):
        raise ValueError("report must be MemoryEvalReport")
    if gate_result is not None and not isinstance(gate_result, GateResult):
        raise ValueError("gate_result must be GateResult or None")

    lines = [
        "# Memory Evaluation Dashboard",
        "",
        f"- Arm: {report.arm}",
        f"- Dataset SHA-256: `{report.dataset_sha256}`",
        f"- Split: {report.split}",
        f"- Schema: {report.schema}",
        "",
        "## Overall",
        "",
        "| Metric | Value |",
        "| --- | ---: |",
    ]
    lines.extend(
        f"| {name} | {_dashboard_number(value)} |"
        for name, value in _retrieval_dashboard_values(report.report_metrics.retrieval)
    )
    lines.extend((
        "",
        "## Categories",
        "",
        "| Category | Recall@1 | Recall@5 | Recall@10 | MRR | NDCG@10 | Packed recall@5 | No-answer FPR | Queries |",
    ))
    lines.append("| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
    for category, metrics in report.report_metrics.categories:
        values = _retrieval_dashboard_values(metrics)
        selected_values = tuple(value for _, value in values[:7]) + (metrics.query_count,)
        lines.append(
            "| " + category + " | " + " | ".join(_dashboard_number(value) for value in selected_values) + " |"
        )
    if gate_result is not None:
        lines.extend(("", "## Gates", "", f"- Passed: {str(gate_result.passed).lower()}", "- Failures:"))
        if gate_result.failures:
            lines.extend(f"  - {failure}" for failure in gate_result.failures)
        else:
            lines.append("  - None")
    return "\n".join(lines) + "\n"


def write_dashboard(
    report: MemoryEvalReport, path: str | Path, gate_result: GateResult | None = None
) -> Path:
    """Write a Markdown dashboard, creating parent directories as needed."""
    content = render_dashboard(report, gate_result)
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(content, encoding="utf-8")
    return destination
