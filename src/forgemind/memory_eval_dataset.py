"""Validated data structures for synthetic memory retrieval evaluations."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import re

from .memory_eval import QueryLabels


CATEGORIES = ("lexical", "paraphrase", "temporal_conflict", "dedup", "no_answer")
SPLITS = ("development", "held_out")


def _non_empty_string(value: object, field: str) -> None:
    if not isinstance(value, str) or not value:
        raise ValueError(f"{field} must be a non-empty string")


@dataclass(frozen=True)
class SyntheticMemory:
    memory_id: str
    key: str
    content: str
    family: str
    source_class: str = "public/check"

    def __post_init__(self) -> None:
        for field in ("memory_id", "key", "content", "family", "source_class"):
            _non_empty_string(getattr(self, field), field)


@dataclass(frozen=True)
class DatasetQuery:
    query_id: str
    category: str
    split: str
    family: str
    text: str
    labels: QueryLabels
    expected_exclusions: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _non_empty_string(self.query_id, "query_id")
        _non_empty_string(self.category, "category")
        _non_empty_string(self.split, "split")
        _non_empty_string(self.family, "family")
        _non_empty_string(self.text, "text")
        if self.category not in CATEGORIES:
            raise ValueError("category is not recognized")
        if self.split not in SPLITS:
            raise ValueError("split is not recognized")
        if not isinstance(self.labels, QueryLabels):
            raise ValueError("labels must be QueryLabels")
        if self.labels.query_id != self.query_id or self.labels.category != self.category:
            raise ValueError("labels query_id/category must match query")
        if (self.category == "no_answer") != self.labels.no_answer:
            raise ValueError("no_answer label must match category")
        if not isinstance(self.expected_exclusions, tuple):
            raise ValueError("expected_exclusions must be a tuple")
        for identifier in self.expected_exclusions:
            _non_empty_string(identifier, "expected exclusion")
        if len(set(self.expected_exclusions)) != len(self.expected_exclusions):
            raise ValueError("expected_exclusions must be unique")


@dataclass(frozen=True)
class MemoryEvalDataset:
    name: str
    memories: tuple[SyntheticMemory, ...]
    queries: tuple[DatasetQuery, ...]
    schema: int = 1
    seed: int = 808
    ranking_version: str = "phase8-ranking-v1"
    chunker_version: str = "phase8-chunker-v1"
    tokenizer_version: str = "phase8-tokenizer-v1"
    config_digest: str = ""

    def __post_init__(self) -> None:
        if isinstance(self.schema, bool) or not isinstance(self.schema, int) or self.schema != 1:
            raise ValueError("schema must be integer 1")
        if isinstance(self.seed, bool) or not isinstance(self.seed, int):
            raise ValueError("seed must be an integer")
        for field in ("name", "ranking_version", "chunker_version", "tokenizer_version"):
            _non_empty_string(getattr(self, field), field)
        if not isinstance(self.config_digest, str) or (
            self.config_digest and re.fullmatch(r"[0-9a-f]{64}", self.config_digest) is None
        ):
            raise ValueError("config_digest must be empty or 64 lowercase hexadecimal characters")
        if not isinstance(self.memories, tuple):
            raise ValueError("memories must be a tuple")
        if not isinstance(self.queries, tuple) or not self.queries:
            raise ValueError("queries must be a non-empty tuple")
        if any(not isinstance(memory, SyntheticMemory) for memory in self.memories):
            raise ValueError("memories must contain SyntheticMemory values")
        if any(not isinstance(query, DatasetQuery) for query in self.queries):
            raise ValueError("queries must contain DatasetQuery values")

        memory_by_id = {memory.memory_id: memory for memory in self.memories}
        if len(memory_by_id) != len(self.memories):
            raise ValueError("memory ids must be unique")
        query_ids = [query.query_id for query in self.queries]
        if len(set(query_ids)) != len(query_ids):
            raise ValueError("query ids must be unique")

        family_splits: dict[str, set[str]] = {}
        for query in self.queries:
            family_splits.setdefault(query.family, set()).add(query.split)
            grades = dict(query.labels.grades)
            for identifier in grades:
                memory = memory_by_id.get(identifier)
                if memory is None:
                    raise ValueError(f"grade id {identifier!r} does not exist in memories")
                if memory.family != query.family:
                    raise ValueError("graded memory family must match query family")
            for identifier in query.expected_exclusions:
                if identifier not in memory_by_id:
                    raise ValueError(f"expected exclusion {identifier!r} does not exist in memories")

            relevant_count = sum(grade >= 2 for grade in grades.values())
            if query.category == "temporal_conflict" and relevant_count < 2:
                raise ValueError("temporal_conflict queries require at least two grade-2-or-higher memories")
            if query.category == "dedup" and not query.labels.aliases:
                raise ValueError("dedup queries require at least one alias")
            if query.category != "no_answer" and relevant_count < 1:
                raise ValueError("answerable queries require at least one grade-2-or-higher memory")

        if any(len(splits) > 1 for splits in family_splits.values()):
            raise ValueError("a query family cannot appear in both splits")


def _memory_data(memory: SyntheticMemory) -> dict[str, str]:
    return {
        "memory_id": memory.memory_id,
        "key": memory.key,
        "content": memory.content,
        "family": memory.family,
        "source_class": memory.source_class,
    }


def _query_data(query: DatasetQuery) -> dict[str, object]:
    return {
        "query_id": query.query_id,
        "category": query.category,
        "split": query.split,
        "family": query.family,
        "text": query.text,
        "labels": {
            "query_id": query.labels.query_id,
            "category": query.labels.category,
            "grades": [list(pair) for pair in query.labels.grades],
            "aliases": [list(pair) for pair in query.labels.aliases],
            "no_answer": query.labels.no_answer,
        },
        "expected_exclusions": list(query.expected_exclusions),
    }


def _canonical_payload(dataset: MemoryEvalDataset) -> dict[str, object]:
    return {
        "schema": dataset.schema,
        "name": dataset.name,
        "seed": dataset.seed,
        "ranking_version": dataset.ranking_version,
        "chunker_version": dataset.chunker_version,
        "tokenizer_version": dataset.tokenizer_version,
        "config_digest": dataset.config_digest,
        "memories": [_memory_data(memory) for memory in sorted(dataset.memories, key=lambda item: item.memory_id)],
        "queries": [_query_data(query) for query in sorted(dataset.queries, key=lambda item: item.query_id)],
    }


def dataset_digest(ds: MemoryEvalDataset) -> str:
    canonical = json.dumps(
        _canonical_payload(ds), sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def manifest(ds: MemoryEvalDataset) -> dict[str, object]:
    counts = {
        split: {
            category: sum(
                query.split == split and query.category == category for query in ds.queries
            )
            for category in CATEGORIES
        }
        for split in SPLITS
    }
    return {
        "schema": ds.schema,
        "name": ds.name,
        "seed": ds.seed,
        "ranking_version": ds.ranking_version,
        "chunker_version": ds.chunker_version,
        "tokenizer_version": ds.tokenizer_version,
        "config_digest": ds.config_digest,
        "dataset_sha256": dataset_digest(ds),
        "memory_count": len(ds.memories),
        "query_count": len(ds.queries),
        "counts": counts,
        "authenticity": "not_authenticated",
    }


def generate_synthetic_dataset(
    seed: int = 808,
    per_split: dict[str, int] | None = None,
    name: str = "phase8-synthetic",
) -> MemoryEvalDataset:
    """Build a deterministic, secret-free Phase 8 retrieval fixture.

    When supplied, ``per_split`` sets counts for both splits and omitted
    categories default to zero. Without it, the standard category counts are
    used.
    """
    counts = (
        {
            "lexical": 60,
            "paraphrase": 20,
            "temporal_conflict": 15,
            "dedup": 15,
            "no_answer": 10,
        }
        if per_split is None
        else dict.fromkeys(CATEGORIES, 0)
    )
    if per_split is not None:
        if not isinstance(per_split, dict):
            raise ValueError("per_split must be a dict of category counts")
        unknown = set(per_split) - set(CATEGORIES)
        if unknown:
            raise ValueError("per_split contains an unknown category")
        for category, count in per_split.items():
            if isinstance(count, bool) or not isinstance(count, int) or count < 0:
                raise ValueError("per_split counts must be non-negative integers")
            counts[category] = count
    if sum(counts.values()) <= 0:
        raise ValueError("per_split must produce at least one query per split")

    memories: list[SyntheticMemory] = []
    queries: list[DatasetQuery] = []
    for split in SPLITS:
        split_prefix = split[:3]
        for category in CATEGORIES:
            for index in range(counts[category]):
                family = f"{split}-{category}-{index}"
                query_id = f"q-{split_prefix}-{category}-{index}"
                a_id = f"m-{split_prefix}-{category}-{index}-a"
                b_id = f"m-{split_prefix}-{category}-{index}-b"
                text = f"Synthetic {category} query for {family} with seed {seed}."
                grades: tuple[tuple[str, int], ...]
                aliases: tuple[tuple[str, str], ...] = ()

                if category == "no_answer":
                    grades = ()
                    no_answer = True
                else:
                    no_answer = False
                    memories.append(SyntheticMemory(
                        memory_id=a_id,
                        key=f"synthetic-{family}-seed-{seed}-a",
                        content=f"Synthetic memory A for {family}, seed {seed}.",
                        family=family,
                    ))
                    if category == "lexical":
                        grades = ((a_id, 3),)
                    else:
                        memories.append(SyntheticMemory(
                            memory_id=b_id,
                            key=f"synthetic-{family}-seed-{seed}-b",
                            content=f"Synthetic memory B for {family}, seed {seed}.",
                            family=family,
                        ))
                        if category == "paraphrase":
                            grades = ((a_id, 3), (b_id, 1))
                        elif category == "temporal_conflict":
                            grades = ((a_id, 2), (b_id, 2))
                        else:
                            grades = ((a_id, 3),)
                            aliases = ((b_id, a_id),)

                labels = QueryLabels(
                    query_id=query_id,
                    category=category,
                    grades=grades,
                    aliases=aliases,
                    no_answer=no_answer,
                )
                queries.append(DatasetQuery(
                    query_id=query_id,
                    category=category,
                    split=split,
                    family=family,
                    text=text,
                    labels=labels,
                ))

    return MemoryEvalDataset(
        name=name,
        memories=tuple(memories),
        queries=tuple(queries),
        seed=seed,
    )
