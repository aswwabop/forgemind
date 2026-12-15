# Round 7 final gate

> Historical snapshot. This decision applies only to the Phase 1 review snapshot. Later working tree changes require their own review.

**GO for a public source push** of the reviewed working tree on December 15, 2026.
No known high or medium findings remain within this review. The verdict covers
all 49 candidate files, including the untracked files below. Pushing the current
commit alone would omit the changes. Nothing was staged, committed or pushed.

## Findings and verification

- **Medium, resolved.** LICENSE contained only a short notice. Replaced it
  with the full system copy of Apache License 2.0, including the appendix.
  Both README languages and project metadata agree. An offline wheel build
  included a byte-identical LICENSE. Installing the wheel into a temporary
  directory and running its console script outside the checkout succeeded.
- **Documentation, resolved.** Updated the changelog for schema compatibility,
  version checks, worker validation, snapshot reuse and licensing. Added the
  missing optimization suite to the contributor test map. Checked the README
  against CLI defaults, Python configuration, routing and storage behavior.
  All 78 local Markdown link occurrences resolved. The graph design is a proposal.
- **Tests passed** on CPython 3.12.3 with SQLite 3.45.1. All 65 passed in the
  checkout and in a temporary copy of tracked and nonignored untracked files.
  Ruff lint and formatting passed for 30 Python files. Git whitespace checks passed.
- **Demos passed.** The module and installed CLI returned completed, architect
  and 79 estimated tokens. The Python demo printed completed developer and a
  summary. All shell blocks in quickstart, configuration and interfaces passed,
  including revision, database reopen and the expected missing-key exit of 1.
- **Privacy review passed.** Used git grep with extended case-insensitive
  patterns across tracked and nonignored untracked files and both reachable
  commit trees. Reviewed commit identities and messages, filenames and ignored
  artifacts. Checked credential prefixes, key blocks, authorization and password
  strings, long tokens, email and phone formats, addresses and home paths.
  Matches included environment variable names, header construction, synthetic
  fixtures, numeric limits and documentation. Both commits use a project-local
  identity. Ignored files were Python and Ruff caches. No apparent real
  credentials or private personal information surfaced.

Pattern matching can miss unusual formats. HTTP coverage used fixtures and the
missing-key path. No external provider was contacted. Other supported Python
versions and external documentation sites were outside this run.

## Reproduce the core checks

~~~sh
PYTHONPATH=src python3 -m unittest discover -s tests -v
python3 examples/demo.py
PYTHONPATH=src python3 -m forgemind --db :memory: 'design a cache layer'
git diff --check
git status --short --untracked-files=all
~~~

## Working tree against master at 68e72e0

Git reported 25 modified files and 21 untracked files. The reasons describe
all rounds combined. Round 7 edited LICENSE, CHANGELOG.md and CONTRIBUTING.md
and added this report.

| Git | Path | Reason |
| --- | --- | --- |
| M | `LICENSE` | Supply the complete Apache 2.0 terms. |
| M | `README.md` | Explain offline setup, model selection and workflow limits in both languages. |
| M | `docs/architecture.md` | Describe routing, transitions and durable history. |
| M | `docs/interfaces.md` | Specify protocol contracts, validation and repository lifetime. |
| M | `examples/demo.py` | Run from source and close the repository on exit. |
| M | `src/forgemind/__init__.py` | Format the unchanged package version. |
| M | `src/forgemind/__main__.py` | Separate the CLI import from invocation. |
| M | `src/forgemind/bootstrap.py` | Expose typed limits, preserve supplied gateways and clean up failed setup. |
| M | `src/forgemind/cli.py` | Handle invalid prompts and close SQLite on exit. |
| M | `src/forgemind/core/errors.py` | Document domain exceptions. |
| M | `src/forgemind/core/interfaces.py` | Type registry, mutation and versioned record contracts. |
| M | `src/forgemind/core/models.py` | Validate reply text and usage counts. |
| M | `src/forgemind/gateway/__init__.py` | Make gateway exports explicit. |
| M | `src/forgemind/gateway/mock.py` | Consume scripted replies in order using a deque. |
| M | `src/forgemind/gateway/openai_compat.py` | Bound response reads, validate replies and normalize errors. |
| M | `src/forgemind/muse/__init__.py` | Declare the controller export. |
| M | `src/forgemind/muse/controller.py` | Enforce budgets, retries, attribution and review decisions across stages. |
| M | `src/forgemind/runtime/__init__.py` | Declare runtime and registry exports. |
| M | `src/forgemind/runtime/agent.py` | Clarify worker request construction and result attribution. |
| M | `src/forgemind/runtime/registry.py` | Isolate defaults and exclude the reviewer from routing. |
| M | `src/forgemind/storage/__init__.py` | Declare the repository export. |
| M | `src/forgemind/storage/sqlite.py` | Enforce versions, commit history atomically and index event reads. |
| M | `src/forgemind/tasks/__init__.py` | Declare the engine export. |
| M | `src/forgemind/tasks/engine.py` | Guard transitions and reuse controller snapshots with version checks. |
| M | `tests/test_forgemind.py` | Maintain baseline workflow, routing and concurrency checks. |
| ?? | `CHANGELOG.md` | Summarize unreleased changes against the baseline. |
| ?? | `CONTRIBUTING.md` | Map change areas to tests and review steps. |
| ?? | `docs/configuration.md` | Explain limits, model selection and HTTP settings. |
| ?? | `docs/quickstart.md` | Demonstrate approval, revision and failure history. |
| ?? | `docs/research/architecture-comparison.md` | Compare approaches for future phases. |
| ?? | `docs/research/phase2-design.md` | Propose scheduling and persistence for task graphs. |
| ?? | `docs/reviews/final-gate.md` | Record the public push decision and inventory. |
| ?? | `docs/reviews/round1-security.md` | Record initial reliability fixes and review limits. |
| ?? | `docs/reviews/round2-tests.md` | Document test expansion and coverage. |
| ?? | `docs/reviews/round5-optimization.md` | Report benchmark results and tradeoffs. |
| ?? | `docs/reviews/round5_bench.py` | Reproduce offline performance measurements. |
| ?? | `docs/reviews/round6-refactor.md` | Record invariant fixes and static checks. |
| ?? | `docs/roadmap.md` | Distinguish implemented features from proposals. |
| ?? | `docs/security.md` | Explain data exposure, retention and private reporting. |
| ?? | `tests/test_cli_gateway.py` | Check CLI output, exit codes and HTTP fixtures. |
| ?? | `tests/test_controller_edges.py` | Check budget boundaries, retries and verdicts. |
| ?? | `tests/test_engine_storage.py` | Cover state pairs and SQLite history. |
| ?? | `tests/test_invariants.py` | Test version steps, invalid adapter results and late cancellation. |
| ?? | `tests/test_optimization.py` | Verify snapshot reuse and custom engine callbacks. |
| ?? | `tests/test_reliability.py` | Check rollback, persisted usage and gateway failures. |
| ?? | `tests/test_runtime_core.py` | Test models, prompts, registry isolation and bootstrap. |
