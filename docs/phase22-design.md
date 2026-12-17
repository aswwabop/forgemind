# Phase 22 · Attempts/state, ledger window/state, digest groups (unreleased)

Read-only operator increments on the Phase 11 coordination DB,
building on Phases 13–21. All open `mode=ro` in one snapshot
(missing file is `coordination_db_missing` and creates
nothing; malformed or partial-schema is
`coordination_db_unavailable`). Findings never fail these
reports: exit 0 on a successful read, 2 unable/invalid.
Nothing here repairs, prunes, or rewrites. No names, keys,
digests, or payloads are emitted — counts only. Category
counts reconcile to the rows examined in every report.

## 22.1 Attempts by state (`coordination_attempts_state`, CLI `attempts-state-report`)

The flag state (18.1 precedence: acked-and-dead, dead, acked,
pending) crossed with zero vs positive `attempts`; the
attempts distribution alone is 16.3. Writer semantics were
verified against `Outbox` before classifying: `nack`
increments attempts and dead-letters only at
`max_attempts >= 1`, `ack` preserves attempts
(failed-then-succeeded is normal), and `requeue` resets
attempts to 0, after which a nack may raise them again while
`requeued` stays set until ack or dead-letter. Positive
attempts are therefore normal in every state; the one
invariant violation is `dead_zero_attempts`, a dead letter no
writer path produces — a finding to eyeball, not proof of
corruption. `requeued_zero_attempts` /
`requeued_positive_attempts` are an overlapping subset, not a
fifth state. Per-state maxima cover valid rows only. Invalid
rows count as `skipped_deliveries`; a legacy table without
`requeued` reports `legacy` true.

## 22.2 Ledger window by state (`coordination_ledger_window_state`, CLI `ledger-window-state-report`)

Lifetime vs windowed rows crossed with the four writer
states — the cross earlier reports split apart (usage 13.3,
window ages 17.2, row validity 18.3). Lifetime means both
window columns NULL (counts in every quota window); windowed
means both set and valid by the 18.3 rule. Transitions never
rewrite the window, so every state appears on both sides
legitimately and no cell is an anomaly. Rows that cannot
join count once in precedence order: invalid tool
(`skipped_ledger_rows`), unknown state
(`unknown_state_rows`), then partial/invalid window
(`invalid_window_rows`). Keys and digests are never read. A
legacy table without window columns reports `legacy` true
and every joinable row as lifetime.

## 22.3 Event digest groups (`coordination_event_digest_groups`, CLI `event-digest-groups-report`)

Valid events grouped by stored `digest`, counted internally
and never emitted; payloads are never read and digests are
not recomputed (mismatch is 19.2), so this is duplication of
the stored digest — for writer-produced rows, identical
payload bytes, since the digest covers the payload only, not
topic or event_id. Identical payloads under different ids or
topics are legitimate, so duplicate groups (including
multi-topic ones) are descriptive, never an anomaly.
`events_in_duplicate_groups` counts every member;
`excess_duplicate_events` is members past the first. Invalid
rows count as `skipped_events`.

Tests: `tests/test_phase22_reports.py` (attempts/state
matrix and reconciliation, dead-zero invariant, requeued
subset, legacy/empty, ledger lifetime/windowed cells and
precedence, digest duplicate/single/multi-topic groups,
empty/missing/malformed/CLI/no-names-or-digests per
increment).
