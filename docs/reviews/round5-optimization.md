# Round 5 performance and structure

Measured December 15, 2026 with CPython 3.12.3 and SQLite 3.45.1. The
baseline was a copy of the incoming working tree's src directory, including
uncommitted changes on top of 68e72e0. The same [offline harness](round5_bench.py)
ran in separate processes against each source tree. Each time is the median
of seven batches, divided by the operations per batch. Profiling ran separately.

| Operation | Operations per batch | Before | After |
| --- | ---: | ---: | ---: |
| Submit and run through first approval | 500 | 324.32 µs | 229.58 µs |
| Task SELECTs per approval, traced separately | 1 | 7 | 1 |
| Submit and assign via public engine | 1,000 | 51.95 µs | 50.68 µs |
| Fetch six events among 28,006 | 100 | 1,697.33 µs | 13.04 µs |
| Construct default registry | 2,000 | 54.63 µs | 10.84 µs |
| Build and drain 20,000 scripted replies | 1 | 87.22 ms | 28.19 ms |
| HTTP gateway with 256 KiB ASCII reply | 150 | 385.16 µs | 326.12 µs |

The controller used the default mock and an in-memory database that grew
across batches. HTTP used a fresh BytesIO response per call. Timings exclude
network latency, provider processing and disk sync. Small changes such as the
standalone assignment delta are within run-to-run variation. The HTTP fixture
also varied across runs, so its delta is a weak indicator of real gateway gains.

## Findings and tradeoffs

- Baseline cProfile counted 31,507 repository reads across the harness.
  The built-in engine now reuses the controller's snapshot within a run when
  storage supports it. Each edge still commits independently with the prior
  version in the UPDATE. Public transitions reload before invoking mutations.
  Workers receive independent task and usage objects so a retained reference
  cannot observe later transitions. No task or model result survives in a cache.
- SQLite execution took 1.94 s of baseline profile self time. EXPLAIN QUERY PLAN
  showed a table scan and temporary sort for history. The new index on
  (task_id, created_at) supports a search by task and ordered traversal with
  rowid breaking ties. Existing databases build it on first open, adding
  storage and some work per insert. Empty event dictionaries reuse the JSON
  literal while reads still return independent dictionaries.
- Recursive copying took 1.83 s of baseline self time. Registry construction
  now clones each default spec and its mutable capability list. Routing still
  consults current capabilities so edits remain visible.
- Scripted mock calls now use deque.popleft for constant-time consumption.
  The internal script queue is a deque, which matters to code inspecting its
  concrete type. Fallback matching lowercases the system message once.
  Shared text validation avoids encoding ASCII and stripping copies. Non-ASCII
  text still receives the UTF-8 byte check. JSON decoding took 0.35 s of
  baseline self time and remains in the standard library.

## Reproduction and checks

Run from the project root, substituting the saved pre-change source directory
for src in PYTHONPATH to measure the baseline.

```bash
PYTHONPATH=src python3 docs/reviews/round5_bench.py
PYTHONPATH=src python3 -m cProfile -s tottime docs/reviews/round5_bench.py
PYTHONPATH=src python3 -m unittest discover -s tests
```

All 54 baseline tests and all 57 final tests passed. New coverage checks
read counts through a revision, event payload isolation, worker snapshots and
custom engine hooks. Existing tests cover cancellation from another connection,
rollback, tied timestamps, stale mutations and gateway limits.
