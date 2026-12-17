# Final gate 2 · December 15, 2026

> Historical snapshot. This decision covers the Phase 1–5 checkout reviewed
> below. Later working tree changes, including Phase 6, require their own review.

**GO for public source publication of this working tree.** No known high or
medium findings remain within the offline review. The decision covers the
Phase 1–4 implementation, sandbox extension and Phase 5 evaluation present
in this checkout. Phase 6 remains a proposal. HEAD alone omits the changes.
Nothing was staged, committed or pushed.

## Findings and fixes

- **Medium · Standalone cancellation.** A listener cancelling on running,
  reviewing or summarizing left SQLite cancelled but Muse still made the next
  model call. The three reproductions recorded 1, 2 and 3 calls. With the event
  bus attached, Muse now rechecks the version before dispatch and raises
  ConcurrencyError. The tests confirm 0, 1 and 2 calls and durable cancellation.
  The standalone path without listeners retains its single snapshot read.
- **Medium · Deadline.** A running notification could consume the remaining
  time after the initial budget check. A fake clock reproduced a worker call
  at expiry. Muse now checks time again after the transition and fails without
  calling the worker. Updated two existing clock scripts for the extra check.
- **Documentation.** Added the listener behavior to the interfaces and
  changelog and expanded the contributor test map beyond Phase 1. Checked
  README examples, configuration, roadmap and phase guides against the code.

## Verification

| Check | Result |
| --- | --- |
| CPython 3.12.3 and SQLite 3.45.1 | 182 tests passed on entry. All 184 passed after fixes in the checkout and a temporary copy of all candidate files. |
| Controller, runtime, gateway and storage | Routing, revision, retry, malformed replies, usage, rollback and version checks passed. |
| Scheduler and events | Graph validation, parallel waves, blocked branches, restart, deadlines and listener tests passed. |
| Memory | Attribution, verification, promotion, conflict, expiration and ranking tests passed. |
| Tools and sandbox | Permission, approval, accounting, concurrency, audit and adapter tests passed. |
| Python demo and module CLI | Completed with developer and summary. The cache example completed with architect and 79 estimated tokens. |
| Evaluation | 6/6 cases passed, 375 estimated tokens and 100% review agreement. Repeat comparison reported no regression. |
| Documentation | 168 local Markdown link occurrences resolved. All 13 shell and Python blocks in top-level docs ran offline, including the expected missing-key failure and declining sandbox approval. |
| Static checks | Git diff whitespace check, Ruff E4/E7/E9/F and formatting of all 45 Python files passed. |

The broader local Ruff run reported 62 nonblocking diagnostics, including
style, exception handling and loop closures in tests. The formatter also
suggested layout changes in five Markdown files. No repository lint profile
is specified. These optional checks remain open.

## Privacy and scope

Case-insensitive extended git grep covered tracked and nonignored untracked
files and both reachable commit trees. Checked provider token prefixes,
key blocks, credential assignments, headers, long strings, email, phone and
address patterns and home paths. Reviewed commit identities, messages,
filenames and ignored artifacts. Matches included environment references,
header construction, synthetic fixtures, documentation and test names.
Both commits used a project-local identity. Ignored artifacts were caches.
No apparent real credentials or private personal data surfaced. Patterns
can miss unusual formats.

This gate covers offline source behavior. Live model quality, remote sandbox
operation, external links and other Python versions were untested. A call can
still race with cancellation after the last check. Use one coordinator per
graph. Memory evidence depends on trusted host verification. Tool quotas and
audit logs are process-local. Local execution requires trusted code.

## Reproduce

~~~sh
PYTHONPATH=src python3 -m unittest discover -s tests -v
python3 examples/demo.py
PYTHONPATH=src python3 -m forgemind --db :memory: 'design a cache layer'
PYTHONPATH=src python3 -m forgemind.evaluation
git diff --check
git status --short --untracked-files=all
~~~

## Complete inventory against 68e72e0

Of 74 candidate files, 25 were modified and 46 untracked. Three were unchanged.
This audit edited the controller, test_phase2_events.py, test_controller_edges.py,
test_reliability.py, CONTRIBUTING.md, CHANGELOG.md and docs/interfaces.md and
added this report. The inventory includes earlier work in the same checkout.

~~~text
 M LICENSE
 M README.md
 M docs/architecture.md
 M docs/interfaces.md
 M examples/demo.py
 M src/forgemind/__init__.py
 M src/forgemind/__main__.py
 M src/forgemind/bootstrap.py
 M src/forgemind/cli.py
 M src/forgemind/core/errors.py
 M src/forgemind/core/interfaces.py
 M src/forgemind/core/models.py
 M src/forgemind/gateway/__init__.py
 M src/forgemind/gateway/mock.py
 M src/forgemind/gateway/openai_compat.py
 M src/forgemind/muse/__init__.py
 M src/forgemind/muse/controller.py
 M src/forgemind/runtime/__init__.py
 M src/forgemind/runtime/agent.py
 M src/forgemind/runtime/registry.py
 M src/forgemind/storage/__init__.py
 M src/forgemind/storage/sqlite.py
 M src/forgemind/tasks/__init__.py
 M src/forgemind/tasks/engine.py
 M tests/test_forgemind.py
?? CHANGELOG.md
?? CONTRIBUTING.md
?? docs/configuration.md
?? docs/evaluation.md
?? docs/memory.md
?? docs/phase2-plan.md
?? docs/policy-tools.md
?? docs/quickstart.md
?? docs/research/architecture-comparison.md
?? docs/research/lessons.md
?? docs/research/next-steps.md
?? docs/research/phase2-design.md
?? docs/reviews/final-gate-2.md
?? docs/reviews/final-gate.md
?? docs/reviews/phase2-review.md
?? docs/reviews/phase3-review.md
?? docs/reviews/round1-security.md
?? docs/reviews/round2-tests.md
?? docs/reviews/round5-optimization.md
?? docs/reviews/round5_bench.py
?? docs/reviews/round6-refactor.md
?? docs/roadmap.md
?? docs/sandbox.md
?? docs/security.md
?? src/forgemind/evaluation.py
?? src/forgemind/events.py
?? src/forgemind/memory.py
?? src/forgemind/sandbox.py
?? src/forgemind/scheduler.py
?? src/forgemind/tools.py
?? tests/test_cli_gateway.py
?? tests/test_controller_edges.py
?? tests/test_engine_storage.py
?? tests/test_evaluation.py
?? tests/test_invariants.py
?? tests/test_memory.py
?? tests/test_optimization.py
?? tests/test_phase2_events.py
?? tests/test_phase2_graph.py
?? tests/test_phase2_recovery.py
?? tests/test_phase2_review.py
?? tests/test_phase3_review.py
?? tests/test_reliability.py
?? tests/test_runtime_core.py
?? tests/test_sandbox.py
?? tests/test_tools.py
~~~
