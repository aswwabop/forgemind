# Retry policy and failure reasons

## What retries automatically

| Category | Examples | Auto-retry |
| --- | --- | --- |
| `timeout` | upstream deadline exceeded | yes |
| `connection` | connection reset / dropped | yes |
| `rate_limited` | HTTP 429 | yes |
| `upstream_unavailable` | HTTP 500/502/503/504 | yes |
| `resource_exhausted` | temporary capacity shortage | yes |
| `lock_conflict` | database lock contention | yes |
| `invalid_argument` | HTTP 400/404/422, bad input | no |
| `configuration` | missing or wrong config | no |
| `permission` | HTTP 401/403 | no |
| `dependency_failed` | prerequisite node failed | no |
| `cycle` | dependency cycle | no |
| `cancelled` | operator cancellation | no |
| `non_idempotent` | side effect may have happened | no |

## Backoff

At most 3 retries (4 executions total). Delay before retry *n* is
`min(1s * 2^(n-1), 30s)` with ±20% jitter. An upstream `Retry-After`
overrides the computed delay, still capped at 30s. Only the failed node
retries; successful nodes are kept and downstream nodes wait.

## Failure reason fields

`error_type`, `error_message` (sanitized, secret-free, ≤240 chars),
`attempt`, `max_attempts`, `retryable`, `next_retry_at`, `failed_at`,
`blocked_by`, `suggestion`. The console renders retrying nodes orange,
failed nodes red, and shows the reason section on the task view.
