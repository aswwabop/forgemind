# Round 6 · Readability and state invariants

December 15, 2026 · CPython 3.12.3 · SQLite 3.45.1

## Review method

The second pass covered the 46 incoming files, including uncommitted source,
tests, examples, project metadata, guides, design proposals and prior reviews.
I traced each stage from the caller's snapshot through the engine and SQLite
transaction, then checked what a later reader sees on success, failure and
cancellation. The Phase 2 graph design remains a proposal.

The baseline passed 57 tests. Four initial regression methods reproduced
failures in destination validation, callback ownership, version progression
and worker attribution. The completed suite passes 65 tests.

## Findings and fixes

| Boundary | Observed behavior | Change |
| --- | --- | --- |
| Engine | A string destination could pass enum membership and fail on attribute access. A callback could alter creation time only in memory, change status or substitute a boolean version. | Require a TaskStatus destination. Reject changes to identity, creation time, status or version before writing. Check supplied versions before invoking callbacks. |
| SQLite | Reusing a version left stale snapshots eligible to write. Skipping versions broke the correspondence between transitions and history. | Require an integer increment of exactly one and retain the conditional update. Invalid steps raise ConcurrencyError. |
| Worker | A custom runtime could submit another expert's work, blank output or negative token counts. | Pass isolated task and expert copies. Validate both IDs, text and counts. Invalid results fail once without a record or usage charge. |
| Review and summary | A gateway could mutate a valid response after construction and decrease accumulated usage. | Revalidate at consumption. A malformed reply follows the stage's gateway failure path and preserves prior usage. |
| Initialization | A huge integer duration overflowed during run. Opening a future database overwrote its version marker. | Reject unrepresentable durations at construction. Accept SQLite user versions 0 and 1 only. Close connections on setup errors and CLI exit. |

[Regression tests](../../tests/test_invariants.py) also cancel during review
and summary. The late writer loses the version check. The cancellation stays
last in history, earlier usage survives and no late decision or summary appears.
The existing matrix still checks all 81 state pairs. A first approval takes
six transitions, a retry adds two and a granted revision adds four.

## Readability and compatibility

Muse now separates the worker attempt, decision handling and summary.
SQLite separates the conditional update and event insert under one transaction.
The registry has a structural protocol. The factory exposes typed limit options.
The package, tests, example and benchmark use consistent formatting and annotated
functions. Negative tests mark deliberately invalid arguments locally.

The table layout, CLI JSON and successful workflow remain unchanged. Direct
repository writes still bypass the engine's edge checks. Schema version checks
do not verify every column. Synchronous calls can still finish late and a
cancelled call may incur provider charges outside the recorded usage.

## Verification

Run from the checkout root. Static checks used mypy 1.15.0 and Ruff 0.11.12.
Both are optional development tools. HTTP tests use local fixtures.

~~~bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
python3 examples/demo.py
PYTHONPATH=src python3 -m forgemind --db :memory: 'design a cache layer'
PYTHONPATH=src python3 docs/reviews/round5_bench.py
mypy --strict --python-version 3.10 src tests examples docs/reviews/round5_bench.py
ruff check .
ruff format --check .
git diff --check
~~~

All checks passed. Strict typing and formatting covered 30 Python files.
The offline benchmark still observed one task read per approval. Approval
measured 289.26 µs per operation compared with 229.58 µs in the earlier
[Round 5 report](round5-optimization.md). These separate runs show a slower
sample. They do not isolate the cost of the additional validation and copying.
