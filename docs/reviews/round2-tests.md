# Round 2 test coverage

December 15, 2026 · Python 3.12.3 · coverage.py 7.18.0

The starting working tree included the Round 1 changes and tests. All 23 baseline tests passed. Round 2 adds 31 test methods across four files. **All 54 tests pass**, including subtests for every pair of task states.

Combined statement and branch coverage rose from **89% to 99.59%**. The baseline executed 315 of 355 statements. The final suite executes 366 of 366 statements and 122 of 124 branch destinations. The table uses the default whole percentages from coverage.py. No exclusions were added.

## Module findings

| Module | Before | After | Gap addressed |
| --- | ---: | ---: | --- |
| muse/controller | 99% | 100% | Invalid deadlines, timeout before retry, retry allowance across revisions, feedback propagation, rejection, stage failures, usage and failure history after budget exhaustion |
| runtime/agent | 100% | 100% | Exact fallback system prompt, feedback placement, model selection, result attribution and unchanged input task |
| runtime/registry | 92% | 100% | Lookup, default isolation, positive ties, no matches, mixed-case capabilities and reviewer-only configuration |
| gateway/mock | 100% | 100% | Script consumption, fallback truncation, call log, model and token estimates |
| gateway/openai_compat | 94% | 100% | Request body and timeout, missing configuration, invalid endpoint, interrupted reads, byte limit equality, malformed JSON and output parts, ordered text assembly |
| tasks/engine | 100% | 100% | All 81 state pairs checked independently of the implementation table, stale callback suppression, identity and version integrity |
| storage/sqlite | 86% | 100% | Reopened Unicode records, equal timestamp ordering, duplicate and missing IDs, standalone inserts, event ownership and rollback after invalid payloads or records |
| cli and package entry point | 0% | 100% | Help, parsing failures, multiword Unicode prompt, database selection, JSON fields, exit codes 0/1/2 and simulated live retry through the full stack |
| bootstrap | 100% | 100% | Injected gateway with zero length and independent in-memory databases |
| core/models | 97% | 100% | Terminal flags, independent defaults, token addition, invalid Unicode, token types and exact integer bounds |
| core/errors | 100% | 100% | All four domain exceptions remain catchable through ForgeMindError and retain their messages |
| core/interfaces | 0% | 86% | Runtime tests use the gateway protocol as a mock specification. Two unexecuted exits remain in the commit and transition protocol declarations. Concrete implementations are exercised directly. |

## Fixes verified by regression tests

- **Task history** — A mutation callback could change the destination task ID or skip versions. The engine rejects both before commit. SQLite now rejects events whose task ID differs from the updated task. Invalid records and serialization failures leave the previous task and event history intact.
- **Routing** — A zero score previously selected the first expert and made the developer fallback unreachable. Unmatched prompts now use the developer when present, then the first available worker. Positive ties retain registration order. An explicit empty or reviewer-only registry has no eligible worker and raises ValueError on routing. Capability matching now ignores case on both sides. Default registries have independent mutable specifications.
- **Bootstrap** — An injected gateway whose truth value was false silently switched to the mock. Only an omitted gateway or None now selects the mock.
- **Gateway** — Request construction for an invalid endpoint raised ValueError outside the adapter's exception handler. It now produces GatewayError through the same path as transport failures.

## Reproduction and limits

Run from the repository root. The first command needs only the standard library. The coverage commands require coverage.py in the Python environment.

~~~sh
PYTHONPATH=src python3 -m unittest discover -s tests -v
PYTHONPATH=src python3 -m coverage run --branch --source=forgemind -m unittest discover -s tests
python3 -m coverage report -m --precision=2
~~~

The four new files are tests/test_controller_edges.py, tests/test_engine_storage.py, tests/test_runtime_core.py and tests/test_cli_gateway.py. HTTP responses and deadlines are simulated. SQLite tests use real in-memory and temporary file databases. The suite does not establish provider compatibility against a live endpoint, sustained concurrent throughput or recovery after process termination. Review usage is checked through task totals because the existing reviews table stores verdict and rationale without individual token counts.
