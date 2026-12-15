# ForgeMind Phase 1 · Round 1

December 15, 2026

## Scope

I read all 28 baseline files, including source, tests, example, documentation and project metadata. This report covers reliability and interface contracts. I did not perform vulnerability discovery, penetration testing, or security bypass testing. Secret handling, SQL injection, unsafe deserialization, path traversal and broader security exposure remain unassessed. This review provides no security sign-off.

## Pass one — task history and accounting

The eight original tests passed on Python 3.12.3. They established the normal lifecycle and basic optimistic locking. I traced a revision through a fresh repository read at every transition and compared the persisted state with the model replies.

| Impact on reliability | Observation and change | Regression in tests/test_reliability.py |
| --- | --- | --- |
| High | Muse added reviewer tokens to a local task that the engine immediately reloaded. Each decision now writes cumulative usage into the next transition, including failure. A two-draft run with five replies of three tokens each persists 15 tokens after reopening SQLite. | test_revision_history_after_reopen, test_failed_reviews_are_counted |
| High | Run and review inserts committed separately from task history. The repository now commits the versioned update, event and associated record in one transaction. Tests force each record write to fail, check the last durable event and reuse the connection. | test_record_failure_rolls_back_transition |
| High | A controller could lose track of the version it started work on. Muse now supplies the observed version to the engine, which also retains the conditional SQLite update. Cancellation on a second connection wins and the late result raises ConcurrencyError. Only newly created tasks can start. | test_cancellation_during_work, test_running_task_cannot_be_restarted |
| High | Token checks previously covered expert work alone. Muse now checks before starting work and accounts for each successful stage. A summary may exactly consume the allowance. Earlier stages must leave capacity for the next call. | test_usage_at_each_stage |
| Medium | The retry comparison allowed an extra failed attempt. The default now permits one initial expert call and one retry across the task. Each requested revision adds one planned call. | test_retry_count, test_revision_history_after_reopen |

## Pass two — model contracts and limits

| Impact on reliability | Observation and change | Regression |
| --- | --- | --- |
| High | The architecture described time budgets without a controller deadline. Muse now checks elapsed monotonic time before each stage and before accepting a summary. The test advances a simulated clock at four separate points. | test_deadline |
| Medium | Empty model text could reach later stages. ModelResponse now requires nonblank UTF-8 text and valid usage counts. The live adapter requires both token counts and a completed status when status is present. | test_empty_stage_output, test_response_shape |
| Medium | The live adapter read the complete response in one unrestricted read. It now reads up to 2 MiB plus one byte to detect overflow. Submitted prompts and individual model replies have a 256 KiB UTF-8 limit. | test_response_size, test_utf8_size, test_bad_configuration_and_empty_prompt |
| Medium | Provider failures produced inconsistent exceptions. Transport and decoding failures now produce a stable GatewayError message. | test_transport_failure, test_response_shape |
| Medium | The reviewer contract was ambiguous. Muse accepts a case-insensitive verdict alone or followed by a colon and feedback. Unknown labels count as rejected and stop the task. | test_failed_reviews_are_counted, test_revision_history_after_reopen |
| Low | The mock mistook a reference to the reviewer in the summary prompt for a review request. It now matches the reviewer role specifically. | test_mock_summary |

## Operational limits and compatibility

- I chose a 600-second default per run, the byte limits above and a maximum of 2,147,483,647 per reported token count. The controller accepts time_budget in seconds. Byte limits apply separately to user text and responses. Combined prompts can be larger.
- A synchronous call can finish after the deadline or spend more tokens than remain. The controller checks returned usage and elapsed time between stages. It cannot interrupt a call or account for charges when no valid usage is returned. The totals describe accepted replies, so provider billing can differ.
- Custom repositories and engines need the updated keyword arguments in docs/interfaces.md. SQLite uses the existing schema. A failed transaction preserves the previous stage. Automatic recovery of interrupted tasks remains outside this change.
- Verification used offline mocks, simulated HTTP responses and temporary SQLite files. No live provider requests were made. The cancellation test exercises a deterministic interleaving across two connections. It does not measure sustained concurrent load.

## Reproduce

Run from the repository root with Python 3.12.3.

~~~sh
PYTHONPATH=src python3 -m unittest discover -s tests -v
PYTHONPATH=src python3 -m forgemind --db ':memory:' 'implement a hello world CLI'
python3 examples/demo.py
git diff --check
~~~

The final suite passed twice with 23 tests, including 15 new regression tests. Both offline demos completed and the whitespace check passed.
