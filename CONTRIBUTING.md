# Contributing to ForgeMind

Use Python 3.10+ with SQLite support and a POSIX shell at the checkout root.
The test suite uses the standard library and runs offline. No provider key
or package installation is needed for the commands below.

## Establish a baseline

```bash
python3 --version
python3 examples/demo.py
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

The demo should print `completed developer` followed by a summary. The
suite should finish with `OK`. For a focused run, select one test file.

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -p 'test_controller_edges.py' -v
```

## Choose the right test

| Change | Start with |
| --- | --- |
| End-to-end flow | [Baseline workflows](tests/test_forgemind.py) |
| Deadlines, retries, verdicts and usage | [Controller edges](tests/test_controller_edges.py) |
| Routing, prompts and data models | [Runtime and core](tests/test_runtime_core.py) |
| Argument parsing and HTTP fixtures | [CLI and gateway](tests/test_cli_gateway.py) |
| Transition matrix and SQLite writes | [Engine and storage](tests/test_engine_storage.py) |
| Version steps, adapter results and late cancellation | [Invariants](tests/test_invariants.py) |
| Rollback and persisted usage | [Reliability](tests/test_reliability.py) |
| Snapshot reuse and custom engine calls | [Optimization](tests/test_optimization.py) |
| Scheduling, events and restart | [Graphs](tests/test_phase2_graph.py), [events](tests/test_phase2_events.py), [recovery](tests/test_phase2_recovery.py), [regressions](tests/test_phase2_review.py) |
| Verification, promotion and retrieval | [Memory](tests/test_memory.py), [regressions](tests/test_phase3_review.py) |
| Permissions, quotas and execution | [Tools](tests/test_tools.py), [sandbox](tests/test_sandbox.py) |
| Offline benchmarks and comparisons | [Evaluation](tests/test_evaluation.py) |

For a bug fix, reproduce the observed result with a small regression test.
Use a scripted mock for ordered replies. Include reviewer and summary
responses explicitly so fallback approval cannot mask a missing fixture.
For persistence changes, use a temporary database, reopen it and check the
snapshot and history after success and failure. For an HTTP change, use a
local fixture or patch the transport as the gateway tests do.

## Prepare a change for review

- Keep lifecycle changes in the engine and workflow decisions in Muse.
  Check [architecture](docs/architecture.md) and [protocols](docs/interfaces.md)
  when changing module boundaries.
- Explain the observed behavior, the expected result and how to reproduce it.
  Flag any changes to stored data, CLI output or adapter compatibility.
- Update both README languages for user-facing changes. Run changed examples
  from the checkout root and rerun the full suite. Record the Python version
  and test result in the review description.
- Inspect the diff and new files for accidental databases, keys and captured
  model output. Follow [security guidance](docs/security.md) for private reports.

```bash
git diff --check
git status --short
```
