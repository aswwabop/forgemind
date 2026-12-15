# Phase 3 memory self-review

December 15, 2026 · Python 3.12.3 · SQLite 3.45.1 · Ruff 0.11.12

The baseline passed 120 tests. Four cases in the first review pass reproduced
five failures, counting the author and source subtests separately. The final
suite passed 129 tests. Independent approval remains required before merge.

## Findings and changes

| Area | Observation | Resolution |
| --- | --- | --- |
| Verification | Canonically equivalent spellings of one name passed the independent verifier check. | Compare case-folded identities in Unicode NFC. A second pass covered previously accepted records. They remain readable by ID as unverified, cannot be promoted, and are excluded from long-term search. Their original assessment stays write-once. |
| Task provenance | Identical text at a task key could return a draft from another author or source. | Muse requires matching author and versioned source inside the write transaction. A mismatch raises MemoryConflict. Ordinary remember calls retain first attribution by default. |
| Ranking | Adding half the confidence to a keyword count rounded two distinct ratings to the same float. Recency then selected the weaker result. | Rank by keyword points, confidence, recency and ID separately. Keep the public score formula and build Memory and Match objects only for winners. |
| Expired history | Default search scanned the table. Scoped search and replay inspected expired entries under the same layer or key. | Select explicit layers and split indefinite and future expiry into disjoint UNION ALL branches within one SQLite statement. Both branches share the same timestamp and global result limit. |

## Query evidence

EXPLAIN QUERY PLAN showed SCAN memories for default search before the change.
Both branches now seek on memory_expiry(layer, expires_at) for search and
memory_lookup(layer, key, expires_at) for replay. The new index is created on
open, adds write and storage cost, and leaves version 1 rows intact.

The [regression fixture](../../tests/test_phase3_review.py) inserts 5,000
expired working records under one key, then runs default search, working
search and key reuse. SQLite's progress callback ran 1,050 times before the
change and zero times afterward at an interval of 100 VM instructions.
The test allows fewer than 50 callbacks to accommodate planner variation.
This measures database work on expired history. Active content still requires
linear Python tokenization under the repository lock.

## Trust and persistence

The host authenticates identities and checks evidence. Unicode normalization
cannot detect aliases. Keep the database within one trust boundary. Expiry
retains bytes on disk. No records were purged or rewritten by the upgrade.
The [memory guide](../memory.md) describes attribution and legacy behavior.

Tests cover rollback after an injected update failure, a single winning
verification across two connections followed by reopen, mixed finite and
indefinite expiry, and ordinary replay compatibility. All nine new tests
passed under five hash seeds. The demo and memory guide example passed.

## Reproduction

~~~sh
PYTHONPATH=src python3 -m unittest discover -s tests -q
for seed in 1 2 3 4 5; do
    PYTHONHASHSEED=$seed PYTHONPATH=src python3 -m unittest discover -s tests -p test_phase3_review.py -q || exit 1
done
ruff check src tests
ruff format --check src tests
git diff --check
~~~
