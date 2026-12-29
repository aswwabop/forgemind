import argparse
import json
import sys

from . import __version__
from .bootstrap import build_controller
from .core.models import TaskStatus
from .gateway import OpenAICompatGateway


def _serve(argv: list[str]) -> int:
    import sqlite3
    from contextlib import closing

    from .readmodel import ReadService
    from .service import DEFAULT_PORT, TOKEN_ENV, ConsoleServer
    from .storage import SqliteTaskRepository

    parser = argparse.ArgumentParser(prog="forgemind serve", allow_abbrev=False,
                                     description="Open a read-only console on 127.0.0.1.")
    parser.add_argument("--db", default="forgemind.db", help="existing ForgeMind v1 database")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="local port (0 selects a free port)")
    parser.add_argument("--token-env", default=TOKEN_ENV,
                        help="operator token environment variable name (default: %(default)s)")
    args = parser.parse_args(argv)
    try:
        with closing(SqliteTaskRepository(args.db, read_only=True)) as repo:
            with ConsoleServer(ReadService(repo), port=args.port, token_env=args.token_env) as server:
                print(f"ForgeMind console at {server.origin}/", flush=True)
                server.serve_forever()
    except KeyboardInterrupt:
        pass
    except (OSError, sqlite3.Error, ValueError):
        parser.error("cannot serve, check the v1 database, operator token environment and port")
    return 0


def _conformance(argv: list[str]) -> int:
    """Run/report/verify the container conformance gate (Phase 10.8).

    Exit codes: 0 gate allowed (or report readable), 1 gate refused
    (suite not passed, report expired/tampered/mismatched), 2
    operational error (missing/malformed/unreadable report, cannot
    write). ``run`` really executes the combined suite and writes
    the report even when the gate refuses, so the refusal itself is
    persisted evidence; ``verify`` and ``report`` are read-only.
    """
    from .conformance_gate import (
        DEFAULT_MAX_AGE_SECONDS,
        ConformanceGateError,
        evaluate_gate,
        load_report,
        run_and_build_report,
        save_report,
    )
    from .l2_runner import BubblewrapRunner

    parser = argparse.ArgumentParser(
        prog="forgemind conformance", allow_abbrev=False,
        description="Container conformance gate: run the combined "
                    "suite, inspect a report, or verify it against "
                    "the current runner and host.")
    sub = parser.add_subparsers(dest="command", required=True)
    run_parser = sub.add_parser(
        "run", allow_abbrev=False,
        help="really run the combined suite and write the report")
    run_parser.add_argument(
        "--report", default="forgemind-conformance.json",
        help="report path to write atomically, mode 0600 "
             "(default: %(default)s)")
    run_parser.add_argument(
        "--max-age-seconds", type=int,
        default=DEFAULT_MAX_AGE_SECONDS,
        help="freshness window for the gate decision "
             "(default: %(default)s)")
    report_parser = sub.add_parser(
        "report", allow_abbrev=False,
        help="print a stored report summary (read-only, no gate "
             "decision)")
    report_parser.add_argument("--report", required=True,
                               help="report path to read")
    verify_parser = sub.add_parser(
        "verify", allow_abbrev=False,
        help="verify a report against the current runner, host, "
             "and freshness window (read-only)")
    verify_parser.add_argument("--report", required=True,
                               help="report path to read")
    verify_parser.add_argument(
        "--max-age-seconds", type=int,
        default=DEFAULT_MAX_AGE_SECONDS,
        help="freshness window (default: %(default)s)")
    args = parser.parse_args(argv)
    max_age = getattr(args, "max_age_seconds", None)
    if max_age is not None and not 60 <= max_age <= 7 * 24 * 60 * 60:
        parser.error(
            "--max-age-seconds must be between 60 and 604800")

    def emit(payload: dict) -> None:
        print(json.dumps(payload, ensure_ascii=False, indent=2))

    def summary(report) -> dict:
        passed = sum(1 for case in report.cases
                      if case.status == "passed")
        verified = sum(1 for probe in report.probes if probe.verified)
        return {
            "level": report.level,
            "runner_digest": report.runner_digest,
            "suite_digest": report.suite_digest,
            "created_at": report.to_dict()["created_at"],
            "declared_capabilities":
                sorted(report.declared_capabilities),
            "cases": {"passed": passed, "total": len(report.cases)},
            "probes": {"verified": verified,
                       "total": len(report.probes)},
        }

    try:
        if args.command == "run":
            runner = BubblewrapRunner()
            report = run_and_build_report(runner)
            save_report(args.report, report)
            _, decision = evaluate_gate(
                runner, report,
                max_age_seconds=args.max_age_seconds)
            emit({
                "command": "run",
                "allowed": decision.allowed,
                "reasons": list(decision.reasons),
                "report": args.report,
                **summary(report),
            })
            return 0 if decision.allowed else 1
        report = load_report(args.report)
        if args.command == "report":
            emit({
                "command": "report",
                "report": args.report,
                "stored_evaluation_allowed":
                    report.evaluation.allowed,
                "stored_reasons": list(report.evaluation.reasons),
                **summary(report),
            })
            return 0
        runner = BubblewrapRunner()
        _, decision = evaluate_gate(
            runner, report, max_age_seconds=args.max_age_seconds)
        emit({
            "command": "verify",
            "allowed": decision.allowed,
            "reasons": list(decision.reasons),
            "report": args.report,
            **summary(report),
        })
        return 0 if decision.allowed else 1
    except ConformanceGateError as exc:
        # Gate refusals are returned above as exit 1; reaching here
        # means the report could not be read/written or the request
        # itself was invalid -- an operational error.
        print(json.dumps(
            {"command": args.command, "allowed": False,
             "error": exc.code},
            ensure_ascii=False, indent=2), file=sys.stderr)
        return 2


def _coordination(argv: list[str]) -> int:
    """Inspect/operate the Phase 11 coordination database.

    ``status``/``lag``/``lease``/``unknown``/``dead`` and
    ``prune --dry-run`` are read-only (SQLite ``mode=ro``; a missing
    file is an error, never created). ``subscribe``/``append``/
    ``reconcile``/``requeue``/``prune`` are explicit writes;
    ``reconcile``/``requeue``/``prune`` also refuse a missing file
    rather than creating an empty database to fail against.
    ``requeue`` redelivers a dead letter and may repeat external
    side effects (not exactly-once). ``backup --to PATH`` (11.12)
    writes a consistent online-backup snapshot to a new file and
    never overwrites; ``restore --from PATH --confirm --quiesced``
    rolls ``--db`` back to a backup (overwriting an existing
    ``--db`` also requires ``--pre-restore-backup PATH``) -- state
    regresses relative to external effects, fencing tokens can be
    reissued, restored leases are invalidated, and every
    coordinator/consumer must be stopped and stay stopped with its
    old tokens. Exit codes: 0 ok, 2 operational error (JSON
    ``error`` code on stderr, payloads and keys never echoed in
    errors).
    """
    import os
    import sqlite3
    import time
    from urllib.parse import quote

    from .coordination import (
        CoordinationError, LeaseStore, Outbox, ToolLedger,
        backup_coordination, coordination_alerts,
        coordination_attempts, coordination_capacity,
        coordination_coverage, coordination_diff,
        coordination_cursor_consistency,
        coordination_delivery_audit,
        coordination_event_delivery_consistency,
        coordination_lease_ledger_consistency,
        coordination_attempts_state,
        coordination_ledger_window_state,
        coordination_event_digest_groups,
        coordination_ledger_cost_state,
        coordination_subscription_delivery_breadth,
        coordination_lease_state_token,
        coordination_ledger_tool_breadth,
        coordination_delivery_seq_breadth,
        coordination_lease_owner_breadth,
        coordination_outbox_topic_breadth,
        coordination_subscription_cursor_breadth,
        coordination_tombstone_breadth,
        coordination_delivery_attempts_breadth,
        coordination_ledger_cost_breadth,
        coordination_lease_token_breadth,
        coordination_delivery_flag_breadth,
        coordination_ledger_window_breadth,
        coordination_outbox_payload_breadth,
        coordination_lease_expiry_breadth,
        coordination_ledger_window_start_breadth,
        coordination_outbox_topic_length_breadth,
        coordination_lease_resource_length_breadth,
        coordination_ledger_key_length_breadth,
        coordination_subscription_name_length_breadth,
        coordination_lease_owner_length_breadth,
        coordination_ledger_tool_length_breadth,
        coordination_delivery_sub_length_breadth,
        coordination_outbox_event_id_length_breadth,
        coordination_ledger_digest_length_breadth,
        coordination_subscription_tombstone_name_length_breadth,
        coordination_outbox_tombstone_event_id_length_breadth,
        coordination_ledger_tombstone_key_length_breadth,
        coordination_delivery_seq_digit_length_breadth,
        coordination_outbox_tombstone_topic_length_breadth,
        coordination_ledger_tombstone_digest_length_breadth,
        coordination_lease_token_digit_length_breadth,
        coordination_outbox_tombstone_digest_length_breadth,
        coordination_outbox_tombstone_seq_digit_length_breadth,
        coordination_subscription_tombstone_cursor_digit_length_breadth,
        coordination_subscription_cursor_digit_length_breadth,
        coordination_outbox_seq_digit_length_breadth,
        coordination_ledger_cost_digit_length_breadth,
        coordination_delivery_attempts_digit_length_breadth,
        coordination_outbox_digest_length_breadth,
        coordination_ledger_state_length_breadth,
        coordination_lease_expiry_digit_length_breadth,
        coordination_ledger_window_seconds_digit_length_breadth,
        coordination_outbox_payload_length_digit_length_breadth,
        coordination_ledger_window_start_digit_length_breadth,
        coordination_outbox_id_topic_combined_length_breadth,
        coordination_ledger_key_tool_combined_length_breadth,
        coordination_outbox_tombstone_id_topic_combined_length_breadth,
        coordination_lease_resource_owner_combined_length_breadth,
        coordination_delivery_sub_seq_combined_length_breadth,
        coordination_lease_resource_token_combined_length_breadth,
        coordination_ledger_key_cost_combined_length_breadth,
        coordination_outbox_tombstone_topic_seq_combined_length_breadth,
        coordination_lease_owner_token_combined_length_breadth,
        coordination_ledger_tool_cost_combined_length_breadth,
        coordination_outbox_topic_seq_combined_length_breadth,
        coordination_subscription_name_cursor_combined_length_breadth,
        coordination_delivery_sub_attempts_combined_length_breadth,
        coordination_outbox_id_seq_combined_length_breadth,
        coordination_lease_owner_expiry_combined_length_breadth,
        coordination_ledger_state_cost_combined_length_breadth,
        coordination_outbox_tombstone_id_seq_combined_length_breadth,
        coordination_lease_resource_expiry_combined_length_breadth,
        coordination_ledger_key_state_combined_length_breadth,
        coordination_subscription_tombstone_name_cursor_combined_length_breadth,
        coordination_lease_token_expiry_combined_length_breadth,
        coordination_ledger_tool_state_combined_length_breadth,
        coordination_delivery_seq_attempts_combined_length_breadth,
        coordination_ledger_key_digest_combined_length_breadth,
        coordination_outbox_topic_payload_length_digit_combined_length_breadth,
        coordination_outbox_tombstone_topic_digest_combined_length_breadth,
        coordination_ledger_tool_digest_combined_length_breadth,
        coordination_outbox_event_id_digest_combined_length_breadth,
        coordination_ledger_tombstone_key_digest_combined_length_breadth,
        coordination_ledger_state_digest_combined_length_breadth,
        coordination_outbox_topic_digest_combined_length_breadth,
        coordination_outbox_tombstone_event_id_digest_combined_length_breadth,
        coordination_ledger_cost_digest_combined_length_breadth,
        coordination_outbox_seq_digest_combined_length_breadth,
        coordination_outbox_tombstone_seq_digest_combined_length_breadth,
        coordination_ledger_cost_window_seconds_combined_length_breadth,
        coordination_outbox_seq_payload_length_digit_combined_length_breadth,
        coordination_outbox_event_id_payload_length_digit_combined_length_breadth,
        coordination_ledger_window_start_window_seconds_combined_length_breadth,
        coordination_outbox_digest_payload_length_digit_combined_length_breadth,
        coordination_ledger_tool_window_seconds_combined_length_breadth,
        coordination_ledger_key_window_seconds_combined_length_breadth,
        coordination_ledger_state_window_seconds_combined_length_breadth,
        coordination_ledger_digest_window_seconds_combined_length_breadth,
        coordination_ledger_key_window_start_combined_length_breadth,
        coordination_ledger_tool_window_start_combined_length_breadth,
        coordination_ledger_digest_window_start_combined_length_breadth,
        coordination_ledger_state_window_start_combined_length_breadth,
        coordination_ledger_cost_window_start_combined_length_breadth,
        coordination_ledger_key_tool_window_start_combined_length_breadth,
        coordination_ledger_key_state_window_start_combined_length_breadth,
        coordination_ledger_tool_state_window_start_combined_length_breadth,
        coordination_ledger_key_cost_window_start_combined_length_breadth,
        coordination_ledger_tool_cost_window_start_combined_length_breadth,
        coordination_ledger_state_cost_window_start_combined_length_breadth,
        coordination_ledger_key_digest_window_start_combined_length_breadth,
        coordination_ledger_tool_digest_window_start_combined_length_breadth,
        coordination_ledger_state_digest_window_start_combined_length_breadth,
        coordination_ledger_cost_digest_window_start_combined_length_breadth,
        coordination_ledger_key_tool_window_seconds_combined_length_breadth,
        coordination_ledger_key_state_window_seconds_combined_length_breadth,
        coordination_ledger_tool_state_window_seconds_combined_length_breadth,
        coordination_ledger_key_cost_window_seconds_combined_length_breadth,
        coordination_ledger_tool_cost_window_seconds_combined_length_breadth,
        coordination_ledger_state_cost_window_seconds_combined_length_breadth,
        coordination_ledger_key_digest_window_seconds_combined_length_breadth,
        coordination_ledger_tool_digest_window_seconds_combined_length_breadth,
        coordination_ledger_state_digest_window_seconds_combined_length_breadth,
        coordination_ledger_cost_digest_window_seconds_combined_length_breadth,
        coordination_ledger_key_window_start_window_seconds_combined_length_breadth,
        coordination_ledger_tool_window_start_window_seconds_combined_length_breadth,
        coordination_ledger_state_window_start_window_seconds_combined_length_breadth,
        coordination_ledger_cost_window_start_window_seconds_combined_length_breadth,
        coordination_ledger_digest_window_start_window_seconds_combined_length_breadth,
        coordination_ledger_key_tool_window_start_window_seconds_combined_length_breadth,
        coordination_ledger_key_state_window_start_window_seconds_combined_length_breadth,
        coordination_ledger_tool_state_window_start_window_seconds_combined_length_breadth,
        coordination_ledger_key_cost_window_start_window_seconds_combined_length_breadth,
        coordination_ledger_tool_cost_window_start_window_seconds_combined_length_breadth,
        coordination_ledger_state_cost_window_start_window_seconds_combined_length_breadth,
        coordination_ledger_key_digest_window_start_window_seconds_combined_length_breadth,
        coordination_ledger_tool_digest_window_start_window_seconds_combined_length_breadth,
        coordination_ledger_state_digest_window_start_window_seconds_combined_length_breadth,
        coordination_ledger_cost_digest_window_start_window_seconds_combined_length_breadth,
        coordination_ledger_key_tool_state_window_start_window_seconds_combined_length_breadth,
        coordination_ledger_key_tool_cost_window_start_window_seconds_combined_length_breadth,
        coordination_ledger_key_state_digest_window_start_window_seconds_combined_length_breadth,
        coordination_ledger_key_state_cost_window_start_window_seconds_combined_length_breadth,
        coordination_ledger_key_tool_digest_window_start_window_seconds_combined_length_breadth,
        coordination_ledger_tool_state_digest_window_start_window_seconds_combined_length_breadth,
        coordination_ledger_tool_state_cost_window_start_window_seconds_combined_length_breadth,
        coordination_ledger_key_cost_digest_window_start_window_seconds_combined_length_breadth,
        coordination_ledger_key_tool_state_cost_window_start_window_seconds_combined_length_breadth,
        coordination_ledger_state_cost_digest_window_start_window_seconds_combined_length_breadth,
        coordination_ledger_tool_cost_digest_window_start_window_seconds_combined_length_breadth,
        coordination_ledger_key_state_cost_digest_window_start_window_seconds_combined_length_breadth,
        coordination_ledger_tool_state_cost_digest_window_start_window_seconds_combined_length_breadth,
        coordination_ledger_key_tool_state_cost_digest_window_start_window_seconds_combined_length_breadth,
        coordination_ledger_key_tool_state_cost_digest_window_start_combined_length_breadth,
        coordination_ledger_key_tool_state_digest_window_start_combined_length_breadth,
        coordination_ledger_tool_state_cost_digest_window_start_combined_length_breadth,
        coordination_ledger_key_state_cost_digest_window_start_combined_length_breadth,
        coordination_ledger_key_tool_cost_digest_window_start_combined_length_breadth,
        coordination_ledger_key_tool_state_cost_window_start_combined_length_breadth,
        coordination_ledger_key_tool_state_cost_digest_window_seconds_combined_length_breadth,
        coordination_ledger_key_tool_state_cost_window_seconds_combined_length_breadth,
        coordination_ledger_key_tool_state_digest_window_seconds_combined_length_breadth,
        coordination_ledger_key_tool_cost_digest_window_seconds_combined_length_breadth,
        coordination_ledger_key_state_cost_digest_window_seconds_combined_length_breadth,
        coordination_ledger_tool_state_cost_digest_window_seconds_combined_length_breadth,
        coordination_ledger_key_tool_state_window_start_combined_length_breadth,
        coordination_ledger_key_state_cost_window_start_combined_length_breadth,
        coordination_ledger_key_tool_digest_window_start_combined_length_breadth,
        coordination_ledger_key_tool_cost_window_start_combined_length_breadth,
        coordination_ledger_key_state_digest_window_start_combined_length_breadth,
        coordination_ledger_key_cost_digest_window_start_combined_length_breadth,
        coordination_ledger_tool_state_cost_window_start_combined_length_breadth,
        coordination_ledger_tool_state_digest_window_start_combined_length_breadth,
        coordination_ledger_tool_cost_digest_window_start_combined_length_breadth,
        coordination_ledger_state_cost_digest_window_start_combined_length_breadth,
        coordination_ledger_key_state_cost_window_seconds_combined_length_breadth,
        coordination_ledger_key_state_digest_window_seconds_combined_length_breadth,
        coordination_ledger_key_cost_digest_window_seconds_combined_length_breadth,
        coordination_ledger_key_tool_state_window_seconds_combined_length_breadth,
        coordination_ledger_key_tool_cost_window_seconds_combined_length_breadth,
        coordination_ledger_key_tool_digest_window_seconds_combined_length_breadth,
        coordination_ledger_tool_state_cost_window_seconds_combined_length_breadth,
        coordination_ledger_tool_state_digest_window_seconds_combined_length_breadth,
        coordination_ledger_tool_cost_digest_window_seconds_combined_length_breadth,
        coordination_ledger_state_cost_digest_window_seconds_combined_length_breadth,
        coordination_ledger_key_tool_state_combined_length_breadth,
        coordination_ledger_key_tool_cost_combined_length_breadth,
        coordination_ledger_key_tool_digest_combined_length_breadth,
        coordination_ledger_key_state_cost_combined_length_breadth,
        coordination_ledger_key_state_digest_combined_length_breadth,
        coordination_ledger_key_cost_digest_combined_length_breadth,
        coordination_ledger_tool_state_cost_combined_length_breadth,
        coordination_ledger_tool_state_digest_combined_length_breadth,
        coordination_ledger_tool_cost_digest_combined_length_breadth,
        coordination_ledger_state_cost_digest_combined_length_breadth,
        coordination_ledger_key_tool_state_cost_combined_length_breadth,
        coordination_ledger_key_tool_state_digest_combined_length_breadth,
        coordination_ledger_key_tool_cost_digest_combined_length_breadth,
        coordination_ledger_key_state_cost_digest_combined_length_breadth,
        coordination_ledger_tool_state_cost_digest_combined_length_breadth,
        coordination_ledger_key_tool_state_cost_digest_combined_length_breadth,
        coordination_ledger_tool_state_cost_digest_max_length_breadth,
        coordination_ledger_key_tool_state_cost_max_length_breadth,
        coordination_ledger_key_tool_state_digest_max_length_breadth,
        coordination_ledger_key_tool_cost_digest_max_length_breadth,
        coordination_ledger_key_state_cost_digest_max_length_breadth,
        coordination_ledger_key_tool_state_cost_digest_max_length_breadth,
        coordination_ledger_key_tool_state_max_length_breadth,
        coordination_ledger_key_tool_cost_max_length_breadth,
        coordination_ledger_key_tool_digest_max_length_breadth,
        coordination_ledger_key_state_cost_max_length_breadth,
        coordination_ledger_key_state_digest_max_length_breadth,
        coordination_ledger_key_cost_digest_max_length_breadth,
        coordination_ledger_tool_state_cost_max_length_breadth,
        coordination_ledger_tool_state_digest_max_length_breadth,
        coordination_ledger_tool_cost_digest_max_length_breadth,
        coordination_ledger_state_cost_digest_max_length_breadth,
        coordination_ledger_key_tool_max_length_breadth,
        coordination_ledger_key_state_max_length_breadth,
        coordination_ledger_key_cost_max_length_breadth,
        coordination_ledger_key_digest_max_length_breadth,
        coordination_ledger_tool_state_max_length_breadth,
        coordination_ledger_tool_cost_max_length_breadth,
        coordination_ledger_tool_digest_max_length_breadth,
        coordination_ledger_state_cost_max_length_breadth,
        coordination_ledger_state_digest_max_length_breadth,
        coordination_ledger_cost_digest_max_length_breadth,
        coordination_ledger_key_max_length_breadth,
        coordination_ledger_tool_max_length_breadth,
        coordination_ledger_state_max_length_breadth,
        coordination_ledger_cost_max_length_breadth,
        coordination_ledger_digest_max_length_breadth,
        coordination_ledger_key_tool_state_cost_digest_window_start_window_seconds_max_length_breadth,
        coordination_ledger_key_tool_state_cost_digest_window_start_max_length_breadth,
        coordination_ledger_key_tool_state_cost_digest_window_seconds_max_length_breadth,
        coordination_ledger_tool_state_cost_digest_window_start_window_seconds_max_length_breadth,
        coordination_ledger_tool_state_cost_digest_window_start_max_length_breadth,
        coordination_ledger_tool_state_cost_digest_window_seconds_max_length_breadth,
        coordination_ledger_key_tool_state_cost_window_start_window_seconds_max_length_breadth,
        coordination_ledger_key_tool_state_cost_window_start_max_length_breadth,
        coordination_ledger_key_tool_state_cost_window_seconds_max_length_breadth,
        coordination_ledger_key_tool_state_digest_window_start_window_seconds_max_length_breadth,
        coordination_ledger_key_tool_state_digest_window_start_max_length_breadth,
        coordination_ledger_key_tool_state_digest_window_seconds_max_length_breadth,
        coordination_ledger_key_tool_cost_digest_window_start_window_seconds_max_length_breadth,
        coordination_ledger_key_tool_cost_digest_window_start_max_length_breadth,
        coordination_ledger_key_tool_cost_digest_window_seconds_max_length_breadth,
        coordination_ledger_key_state_cost_digest_window_start_window_seconds_max_length_breadth,
        coordination_ledger_key_state_cost_digest_window_start_max_length_breadth,
        coordination_ledger_key_state_cost_digest_window_seconds_max_length_breadth,
        coordination_ledger_key_tool_state_window_start_window_seconds_max_length_breadth,
        coordination_ledger_key_tool_state_window_start_max_length_breadth,
        coordination_ledger_key_tool_state_window_seconds_max_length_breadth,
        coordination_ledger_key_tool_cost_window_start_window_seconds_max_length_breadth,
        coordination_ledger_key_tool_cost_window_start_max_length_breadth,
        coordination_ledger_key_tool_cost_window_seconds_max_length_breadth,
        coordination_ledger_key_tool_digest_window_start_window_seconds_max_length_breadth,
        coordination_ledger_key_tool_digest_window_start_max_length_breadth,
        coordination_ledger_key_tool_digest_window_seconds_max_length_breadth,
        coordination_ledger_key_state_cost_window_start_window_seconds_max_length_breadth,
        coordination_ledger_key_state_cost_window_start_max_length_breadth,
        coordination_ledger_key_state_cost_window_seconds_max_length_breadth,
        coordination_ledger_key_state_digest_window_start_window_seconds_max_length_breadth,
        coordination_ledger_key_state_digest_window_start_max_length_breadth,
        coordination_ledger_key_state_digest_window_seconds_max_length_breadth,
        coordination_ledger_key_cost_digest_window_start_window_seconds_max_length_breadth,
        coordination_ledger_key_cost_digest_window_start_max_length_breadth,
        coordination_ledger_key_cost_digest_window_seconds_max_length_breadth,
        coordination_ledger_tool_state_cost_window_start_window_seconds_max_length_breadth,
        coordination_ledger_tool_state_cost_window_start_max_length_breadth,
        coordination_ledger_tool_state_cost_window_seconds_max_length_breadth,
        coordination_ledger_key_tool_cost_digest_window_start_window_seconds_combined_length_breadth,
        coordination_ledger_key_tool_state_digest_window_start_window_seconds_combined_length_breadth,
        coordination_topic_coverage_consistency,
        coordination_delivery_states, coordination_lease_audit,
        coordination_leases, coordination_ledger_audit,
        coordination_outbox_audit, coordination_sequence,
        coordination_subscription_audit,
        coordination_tombstone_audit,
        coordination_tombstones, coordination_windows,
        coordination_health, coordination_lag,
        coordination_retention, coordination_schema,
        coordination_sizes,
        coordination_manifest, coordination_snapshot,
        coordination_topics,
        coordination_usage, coordination_verify,
        restore_coordination)

    parser = argparse.ArgumentParser(
        prog="forgemind coordination", allow_abbrev=False,
        description="Phase 11 coordination DB: read-only status/lag/"
                    "lease/unknown/dead, explicit subscribe/append/"
                    "reconcile/requeue/prune writes, consistent "
                    "backup/restore.")
    parser.add_argument("--db", required=True,
                        help="coordination database path")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("status", allow_abbrev=False,
                   help="counts and subscription cursors (read-only)")
    lag_parser = sub.add_parser("lag", allow_abbrev=False,
                                help="unacked events for a subscription")
    lag_parser.add_argument("--subscription", required=True)
    lease_parser = sub.add_parser("lease", allow_abbrev=False,
                                  help="current holder of a lease resource")
    lease_parser.add_argument("--resource", required=True)
    subscribe_parser = sub.add_parser(
        "subscribe", allow_abbrev=False,
        help="create a subscription if absent (write)")
    subscribe_parser.add_argument("--subscription", required=True)
    subscribe_parser.add_argument("--from-now", action="store_true",
                                  help="start at the current tail")
    append_parser = sub.add_parser(
        "append", allow_abbrev=False,
        help="append one outbox event, idempotent by event id (write)")
    append_parser.add_argument("--event-id", required=True)
    append_parser.add_argument("--topic", required=True)
    append_parser.add_argument("--payload-json", default="null",
                               help="JSON payload (default: null)")
    unknown_parser = sub.add_parser(
        "unknown", allow_abbrev=False,
        help="list unknown ledger rows awaiting reconcile (read-only)")
    unknown_parser.add_argument("--limit", type=int, default=100,
                                help="max rows to list, 1..1000")
    reconcile_parser = sub.add_parser(
        "reconcile", allow_abbrev=False,
        help="resolve one unknown ledger row (write); same outcome "
             "repeat is idempotent, opposite outcome is refused")
    reconcile_parser.add_argument("--key", required=True)
    reconcile_parser.add_argument(
        "--outcome", required=True,
        help="settled (tool acted, charge stands) or released "
             "(tool did not act, charge freed)")
    dead_parser = sub.add_parser(
        "dead", allow_abbrev=False,
        help="list dead-lettered deliveries (read-only, payloads "
             "not shown)")
    dead_parser.add_argument("--subscription",
                             help="only this subscription")
    dead_parser.add_argument("--limit", type=int, default=100,
                             help="max rows to list, 1..1000")
    requeue_parser = sub.add_parser(
        "requeue", allow_abbrev=False,
        help="make one dead letter deliverable again (write); may "
             "repeat external side effects, not exactly-once")
    requeue_parser.add_argument("--subscription", required=True)
    requeue_parser.add_argument("--seq", type=int, required=True)
    prune_parser = sub.add_parser(
        "prune", allow_abbrev=False,
        help="delete events every subscription cursor has passed "
             "with no unacked delivery (write); pruned event ids "
             "are tombstoned and cannot be re-appended")
    prune_parser.add_argument("--dry-run", action="store_true",
                              help="count eligible events, delete "
                                   "nothing (read-only)")
    prune_parser.add_argument("--limit", type=int, default=1000,
                              help="max events per call, 1..100000")
    backup_parser = sub.add_parser(
        "backup", allow_abbrev=False,
        help="consistent online backup of --db to a new file "
             "(write); the destination must not exist and is never "
             "overwritten")
    backup_parser.add_argument("--to", required=True, dest="backup_to",
                               help="new backup file path")
    restore_parser = sub.add_parser(
        "restore", allow_abbrev=False,
        help="restore --db from a backup (write); rolls state back "
             "relative to external effects and fencing tokens, so "
             "--confirm and --quiesced (all coordinators/consumers "
             "stopped, old tokens never resume) are required, and "
             "overwriting an existing --db requires "
             "--pre-restore-backup")
    restore_parser.add_argument("--from", required=True,
                                dest="restore_from",
                                help="backup file to restore from")
    restore_parser.add_argument(
        "--confirm", action="store_true",
        help="confirm the restore/overwrite")
    restore_parser.add_argument(
        "--quiesced", action="store_true",
        help="attest all coordinators/consumers/tool executors "
             "are stopped and no pre-restore owner/token/connection "
             "will resume")
    restore_parser.add_argument(
        "--pre-restore-backup",
        help="new file to back up the current --db into before "
             "overwriting it (required if --db exists)")
    leases_parser = sub.add_parser(
        "leases", allow_abbrev=False,
        help="list lease rows incl. inactive fencing floors "
             "(read-only)")
    leases_parser.add_argument("--limit", type=int, default=100,
                               help="max rows to list, 1..1000")
    force_parser = sub.add_parser(
        "force-expire", allow_abbrev=False,
        help="invalidate one lease and advance its fencing token "
             "(write); requires --expected-token from a leases "
             "listing and --confirm; does not stop a running "
             "holder, only fences its next guarded write")
    force_parser.add_argument("--resource", required=True)
    force_parser.add_argument("--expected-token", type=int,
                              required=True)
    force_parser.add_argument("--confirm", action="store_true",
                              help="confirm the force-expire")
    sub.add_parser(
        "health", allow_abbrev=False,
        help="point-in-time aggregate snapshot (read-only); exit "
             "0 clean, 1 attention (dead letters or unknown "
             "ledger rows), 2 unable to check")
    ledger_prune_parser = sub.add_parser(
        "ledger-prune", allow_abbrev=False,
        help="delete settled/released ledger rows from buckets "
             "before --before, leaving key tombstones (write); "
             "reserved/unknown/lifetime rows are never pruned")
    ledger_prune_parser.add_argument(
        "--before", type=float, required=True,
        help="bucket-start cutoff, epoch seconds")
    ledger_prune_parser.add_argument(
        "--dry-run", action="store_true",
        help="count eligible rows, delete nothing (read-only)")
    ledger_prune_parser.add_argument(
        "--limit", type=int, default=1000,
        help="max rows per call, 1..100000")
    sub.add_parser(
        "verify", allow_abbrev=False,
        help="read-only integrity + invariant check; exit 0 ok, "
             "1 problems found, 2 unable to check; repairs nothing")
    subscriptions_parser = sub.add_parser(
        "subscriptions", allow_abbrev=False,
        help="list subscriptions with cursor/lag/dead letters "
             "(read-only)")
    subscriptions_parser.add_argument(
        "--limit", type=int, default=100,
        help="max rows to list, 1..1000")
    drop_parser = sub.add_parser(
        "drop-subscription", allow_abbrev=False,
        help="retire one subscription and its name forever "
             "(write); requires --expected-cursor from a "
             "subscriptions listing and --confirm; owed "
             "deliveries are abandoned and events may become "
             "prune-eligible for remaining subscriptions; "
             "dead letters block the drop")
    drop_parser.add_argument("--subscription", required=True)
    drop_parser.add_argument("--expected-cursor", type=int,
                             required=True)
    drop_parser.add_argument("--confirm", action="store_true",
                             help="confirm the drop")
    ledger_parser = sub.add_parser(
        "ledger", allow_abbrev=False,
        help="list ledger rows by state/tool (read-only); "
             "reserved is charged-unresolved, not proof of "
             "active execution")
    ledger_parser.add_argument(
        "--state",
        help="reserved, settled, released, or unknown")
    ledger_parser.add_argument("--tool", help="only this tool")
    ledger_parser.add_argument("--limit", type=int, default=100,
                               help="max rows to list, 1..1000")
    sub.add_parser(
        "manifest", allow_abbrev=False,
        help="redacted snapshot manifest: per-table row counts "
             "and digests only, no ids/payloads/keys (read-only); "
             "digests prove equality, they are not anonymization")
    topics_parser = sub.add_parser(
        "topics", allow_abbrev=False,
        help="per-topic outbox aggregates (read-only); counts "
             "reveal activity, truncation is explicit")
    topics_parser.add_argument(
        "--limit", type=int, default=100,
        help="max topics to list, 1..1000")
    usage_parser = sub.add_parser(
        "usage", allow_abbrev=False,
        help="ledger usage by tool/state/window (read-only); "
             "no keys, reserved is charged-unresolved")
    usage_parser.add_argument(
        "--limit", type=int, default=100,
        help="max groups to list, 1..1000")
    snapshot_parser = sub.add_parser(
        "snapshot", allow_abbrev=False,
        help="manifest+topics+usage from one snapshot instant "
             "(read-only); any section failing fails the report")
    snapshot_parser.add_argument(
        "--limit", type=int, default=100,
        help="max topics/groups to list, 1..1000")
    diff_parser = sub.add_parser(
        "diff", allow_abbrev=False,
        help="table-level manifest diff of --db vs --other "
             "(read-only); exit 0 identical, 1 different, "
             "2 unable to check; no row-level detail")
    diff_parser.add_argument("--other", required=True,
                             help="second coordination database")
    lag_report_parser = sub.add_parser(
        "lag-report", allow_abbrev=False,
        help="per-subscription lag breakdown (read-only); "
             "totals cover all subscriptions")
    lag_report_parser.add_argument(
        "--limit", type=int, default=100,
        help="max subscriptions to list, 1..1000")
    alerts_parser = sub.add_parser(
        "alerts", allow_abbrev=False,
        help="threshold alerts over health metrics (read-only); "
             "exit 0 no violations, 1 violations, 2 unable; "
             "a metric violates when value > threshold")
    alerts_parser.add_argument("--max-dead", type=int, default=0,
                               help="max dead letters (default 0)")
    alerts_parser.add_argument("--max-unknown", type=int,
                               default=0,
                               help="max unknown ledger rows "
                                    "(default 0)")
    alerts_parser.add_argument("--max-lag", type=int,
                               help="max total lag (unchecked "
                                    "if omitted)")
    alerts_parser.add_argument("--max-reserved", type=int,
                               help="max reserved ledger rows "
                                    "(unchecked if omitted)")
    sub.add_parser(
        "schema-report", allow_abbrev=False,
        help="schema compatibility vs the structural contract "
             "(read-only); exit 0 compatible, 1 incompatible/"
             "unknown, 2 unable to check")
    retention_parser = sub.add_parser(
        "retention-report", allow_abbrev=False,
        help="retention prune dry-run candidates (read-only, "
             "deletes nothing); ledger candidates only with "
             "--ledger-before, no horizon is invented")
    retention_parser.add_argument(
        "--ledger-before", type=float,
        help="ledger bucket-start cutoff, epoch seconds")
    coverage_parser = sub.add_parser(
        "coverage-report", allow_abbrev=False,
        help="subscription coverage / orphan deliveries "
             "(read-only); exit 0 covered and no orphans, "
             "1 findings, 2 unable to check")
    coverage_parser.add_argument(
        "--limit", type=int, default=100,
        help="max topics/idle subscriptions to list, 1..1000")
    capacity_parser = sub.add_parser(
        "capacity-report", allow_abbrev=False,
        help="page/freelist/per-table allocated capacity "
             "(read-only); exit 0 ok, 1 free ratio above "
             "--max-free-ratio, 2 unable to check")
    capacity_parser.add_argument(
        "--max-free-ratio", type=float,
        help="max freelist/allocated ratio 0..1 "
             "(unchecked if omitted)")
    sizes_parser = sub.add_parser(
        "sizes-report", allow_abbrev=False,
        help="retained outbox payload-size distribution "
             "(read-only, no payloads)")
    sizes_parser.add_argument(
        "--limit", type=int, default=100,
        help="max topics to list, 1..1000")
    attempts_parser = sub.add_parser(
        "attempts-report", allow_abbrev=False,
        help="retained delivery attempt distribution "
             "(read-only)")
    attempts_parser.add_argument(
        "--limit", type=int, default=100,
        help="max attempt buckets to list, 1..1000")
    sub.add_parser(
        "leases-report", allow_abbrev=False,
        help="lease expiry distribution (read-only, no owner "
             "names); findings exit 0, unable exits 2")
    sub.add_parser(
        "windows-report", allow_abbrev=False,
        help="ledger window-age distribution (read-only); "
             "findings exit 0, unable exits 2")
    sub.add_parser(
        "sequence-report", allow_abbrev=False,
        help="outbox sequence span/density (read-only; "
             "missing-in-span is pruning-aware, not loss)")
    sub.add_parser(
        "delivery-states-report", allow_abbrev=False,
        help="delivery flag-state matrix (read-only, no "
             "names); findings exit 0, unable exits 2")
    sub.add_parser(
        "tombstones-report", allow_abbrev=False,
        help="tombstone/live reconciliation (read-only, no "
             "identities); findings exit 0, unable exits 2")
    sub.add_parser(
        "ledger-audit-report", allow_abbrev=False,
        help="ledger row validity audit (read-only, no "
             "keys); findings exit 0, unable exits 2")
    sub.add_parser(
        "subscriptions-audit-report", allow_abbrev=False,
        help="subscription cursor audit (read-only, no "
             "names); findings exit 0, unable exits 2")
    sub.add_parser(
        "outbox-audit-report", allow_abbrev=False,
        help="outbox event audit (read-only, no payloads); "
             "findings exit 0, unable exits 2")
    sub.add_parser(
        "leases-audit-report", allow_abbrev=False,
        help="lease identity/token audit (read-only, no "
             "names); findings exit 0, unable exits 2")
    sub.add_parser(
        "cursor-consistency-report", allow_abbrev=False,
        help="cursor/delivery consistency (read-only, no "
             "names); findings exit 0, unable exits 2")
    sub.add_parser(
        "deliveries-audit-report", allow_abbrev=False,
        help="delivery identity audit (read-only, no "
             "names); findings exit 0, unable exits 2")
    sub.add_parser(
        "tombstones-audit-report", allow_abbrev=False,
        help="tombstone identity audit (read-only, no "
             "names); findings exit 0, unable exits 2")
    sub.add_parser(
        "event-delivery-consistency-report", allow_abbrev=False,
        help="delivery/event consistency (read-only, no "
             "names); findings exit 0, unable exits 2")
    sub.add_parser(
        "topic-coverage-report", allow_abbrev=False,
        help="topic coverage consistency (read-only, no "
             "names); findings exit 0, unable exits 2")
    sub.add_parser(
        "lease-ledger-consistency-report", allow_abbrev=False,
        help="lease/ledger namespace overlap (read-only, no "
             "names/keys); findings exit 0, unable exits 2")
    sub.add_parser(
        "attempts-state-report", allow_abbrev=False,
        help="delivery attempts by state (read-only, no "
             "names); findings exit 0, unable exits 2")
    sub.add_parser(
        "ledger-window-state-report", allow_abbrev=False,
        help="ledger lifetime/windowed by state (read-only, "
             "no keys); findings exit 0, unable exits 2")
    sub.add_parser(
        "event-digest-groups-report", allow_abbrev=False,
        help="event stored-digest duplication groups "
             "(read-only, no digests); findings exit 0, "
             "unable exits 2")
    sub.add_parser(
        "ledger-cost-state-report", allow_abbrev=False,
        help="ledger zero/positive cost by state "
             "(read-only, no keys); findings exit 0, "
             "unable exits 2")
    sub.add_parser(
        "subscription-breadth-report", allow_abbrev=False,
        help="subscription delivery breadth (read-only, no "
             "names); findings exit 0, unable exits 2")
    sub.add_parser(
        "lease-state-token-report", allow_abbrev=False,
        help="lease state by token validity (read-only, no "
             "names); findings exit 0, unable exits 2")
    sub.add_parser(
        "ledger-tool-breadth-report", allow_abbrev=False,
        help="ledger tool breadth (read-only, no names); "
             "findings exit 0, unable exits 2")
    sub.add_parser(
        "delivery-seq-breadth-report", allow_abbrev=False,
        help="delivery seq breadth (read-only, no names); "
             "findings exit 0, unable exits 2")
    sub.add_parser(
        "lease-owner-breadth-report", allow_abbrev=False,
        help="lease owner breadth (read-only, no names); "
             "findings exit 0, unable exits 2")
    sub.add_parser(
        "outbox-topic-breadth-report", allow_abbrev=False,
        help="outbox topic breadth (read-only, no names); "
             "findings exit 0, unable exits 2")
    sub.add_parser(
        "subscription-cursor-breadth-report",
        allow_abbrev=False,
        help="subscription cursor breadth (read-only, no "
             "names or cursor values); findings exit 0, "
             "unable exits 2")
    sub.add_parser(
        "tombstone-breadth-report", allow_abbrev=False,
        help="tombstone breadth across tables (read-only, "
             "no identities); findings exit 0, unable "
             "exits 2")
    sub.add_parser(
        "delivery-attempts-breadth-report",
        allow_abbrev=False,
        help="delivery attempts breadth (read-only, no "
             "names or attempt values); findings exit 0, "
             "unable exits 2")
    sub.add_parser(
        "ledger-cost-breadth-report", allow_abbrev=False,
        help="ledger cost breadth (read-only, no names "
             "or cost values); findings exit 0, unable "
             "exits 2")
    sub.add_parser(
        "lease-token-breadth-report", allow_abbrev=False,
        help="lease token breadth (read-only, no names "
             "or token values); findings exit 0, unable "
             "exits 2")
    sub.add_parser(
        "delivery-flag-breadth-report", allow_abbrev=False,
        help="delivery flag-combination breadth (read-only, "
             "no names or tuples); findings exit 0, "
             "unable exits 2")
    sub.add_parser(
        "ledger-window-breadth-report", allow_abbrev=False,
        help="ledger window-duration breadth (read-only, "
             "no names or durations); findings exit 0, "
             "unable exits 2")
    sub.add_parser(
        "outbox-payload-breadth-report", allow_abbrev=False,
        help="outbox payload-length breadth (read-only, "
             "no payloads or lengths); findings exit 0, "
             "unable exits 2")
    sub.add_parser(
        "lease-expiry-breadth-report", allow_abbrev=False,
        help="lease expiry-instant breadth (read-only, "
             "no names or instants); findings exit 0, "
             "unable exits 2")
    sub.add_parser(
        "ledger-window-start-breadth-report",
        allow_abbrev=False,
        help="ledger window-start breadth (read-only, "
             "no names or instants); findings exit 0, "
             "unable exits 2")
    sub.add_parser(
        "outbox-topic-length-breadth-report",
        allow_abbrev=False,
        help="outbox topic-length breadth (read-only, "
             "no topics or lengths); findings exit 0, "
             "unable exits 2")
    sub.add_parser(
        "lease-resource-length-breadth-report",
        allow_abbrev=False,
        help="lease resource-length breadth (read-only, "
             "no names or lengths); findings exit 0, "
             "unable exits 2")
    sub.add_parser(
        "ledger-key-length-breadth-report",
        allow_abbrev=False,
        help="ledger key-length breadth (read-only, "
             "no keys or lengths); findings exit 0, "
             "unable exits 2")
    sub.add_parser(
        "subscription-name-length-breadth-report",
        allow_abbrev=False,
        help="subscription name-length breadth "
             "(read-only, no names or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "lease-owner-length-breadth-report",
        allow_abbrev=False,
        help="lease owner-length breadth (read-only, "
             "no names or lengths); findings exit 0, "
             "unable exits 2")
    sub.add_parser(
        "ledger-tool-length-breadth-report",
        allow_abbrev=False,
        help="ledger tool-length breadth (read-only, "
             "no tools or lengths); findings exit 0, "
             "unable exits 2")
    sub.add_parser(
        "delivery-sub-length-breadth-report",
        allow_abbrev=False,
        help="delivery sub-length breadth (read-only, "
             "no names or lengths); findings exit 0, "
             "unable exits 2")
    sub.add_parser(
        "outbox-event-id-length-breadth-report",
        allow_abbrev=False,
        help="outbox event-id-length breadth (read-only, "
             "no ids or lengths); findings exit 0, "
             "unable exits 2")
    sub.add_parser(
        "ledger-digest-length-breadth-report",
        allow_abbrev=False,
        help="ledger digest-length breadth (read-only, "
             "no digests or lengths); findings exit 0, "
             "unable exits 2")
    sub.add_parser(
        "subscription-tombstone-name-length-breadth-report",
        allow_abbrev=False,
        help="subscription tombstone name-length breadth "
             "(read-only, no names or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "outbox-tombstone-event-id-length-breadth-report",
        allow_abbrev=False,
        help="outbox tombstone event-id-length breadth "
             "(read-only, no ids or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-tombstone-key-length-breadth-report",
        allow_abbrev=False,
        help="ledger tombstone key-length breadth "
             "(read-only, no keys or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "delivery-seq-digit-length-breadth-report",
        allow_abbrev=False,
        help="delivery seq-digit-length breadth "
             "(read-only, no seqs or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "outbox-tombstone-topic-length-breadth-report",
        allow_abbrev=False,
        help="outbox tombstone topic-length breadth "
             "(read-only, no topics or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-tombstone-digest-length-breadth-report",
        allow_abbrev=False,
        help="ledger tombstone digest-length breadth "
             "(read-only, no digests or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "lease-token-digit-length-breadth-report",
        allow_abbrev=False,
        help="lease token-digit-length breadth "
             "(read-only, no tokens or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "subscription-tombstone-cursor-digit-length-breadth-report",
        allow_abbrev=False,
        help="subscription tombstone cursor-digit-length "
             "breadth (read-only, no names or lengths); "
             "findings exit 0, unable exits 2")
    sub.add_parser(
        "outbox-tombstone-seq-digit-length-breadth-report",
        allow_abbrev=False,
        help="outbox tombstone seq-digit-length breadth "
             "(read-only, no ids or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "outbox-tombstone-digest-length-breadth-report",
        allow_abbrev=False,
        help="outbox tombstone digest-length breadth "
             "(read-only, no digests or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "subscription-cursor-digit-length-breadth-report",
        allow_abbrev=False,
        help="subscription cursor-digit-length breadth "
             "(read-only, no names or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "outbox-seq-digit-length-breadth-report",
        allow_abbrev=False,
        help="outbox seq-digit-length breadth "
             "(read-only, no topics or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-cost-digit-length-breadth-report",
        allow_abbrev=False,
        help="ledger cost-digit-length breadth "
             "(read-only, no tools or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "delivery-attempts-digit-length-breadth-report",
        allow_abbrev=False,
        help="delivery attempts-digit-length breadth "
             "(read-only, no subs or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "outbox-digest-length-breadth-report",
        allow_abbrev=False,
        help="outbox digest-length breadth "
             "(read-only, no topics or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-state-length-breadth-report",
        allow_abbrev=False,
        help="ledger state-length breadth "
             "(read-only, no tools or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "outbox-payload-length-digit-length-breadth-report",
        allow_abbrev=False,
        help="outbox payload-length digit-length breadth (read-only, no topics or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-window-seconds-digit-length-breadth-report",
        allow_abbrev=False,
        help="ledger window-seconds digit-length breadth (read-only, no tools or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "lease-expiry-digit-length-breadth-report",
        allow_abbrev=False,
        help="lease expiry digit-length breadth (read-only, no owners or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-window-start-digit-length-breadth-report",
        allow_abbrev=False,
        help="ledger window-start digit-length breadth (read-only, no tools or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "outbox-id-topic-combined-length-breadth-report",
        allow_abbrev=False,
        help="outbox id+topic combined-length breadth (read-only, no ids or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-tool-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+tool combined-length breadth (read-only, no keys or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "outbox-tombstone-id-topic-combined-length-breadth-report",
        allow_abbrev=False,
        help="outbox tombstone id+topic combined-length breadth (read-only, no ids or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "lease-resource-owner-combined-length-breadth-report",
        allow_abbrev=False,
        help="lease resource+owner combined-length breadth (read-only, no owners or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "delivery-sub-seq-combined-length-breadth-report",
        allow_abbrev=False,
        help="delivery sub+seq combined-length breadth (read-only, no subs or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "lease-resource-token-combined-length-breadth-report",
        allow_abbrev=False,
        help="lease resource+token combined-length breadth (read-only, no resources or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-cost-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+cost combined-length breadth (read-only, no keys or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "outbox-tombstone-topic-seq-combined-length-breadth-report",
        allow_abbrev=False,
        help="outbox tombstone topic+seq combined-length breadth (read-only, no topics or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "lease-owner-token-combined-length-breadth-report",
        allow_abbrev=False,
        help="lease owner+token combined-length breadth (read-only, no owners or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-tool-cost-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger tool+cost combined-length breadth (read-only, no tools or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "outbox-topic-seq-combined-length-breadth-report",
        allow_abbrev=False,
        help="outbox topic+seq combined-length breadth (read-only, no topics or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "subscription-name-cursor-combined-length-breadth-report",
        allow_abbrev=False,
        help="subscription name+cursor combined-length breadth (read-only, no names or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "delivery-sub-attempts-combined-length-breadth-report",
        allow_abbrev=False,
        help="delivery sub+attempts combined-length breadth (read-only, no subs or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "outbox-id-seq-combined-length-breadth-report",
        allow_abbrev=False,
        help="outbox id+seq combined-length breadth (read-only, no ids or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "lease-owner-expiry-combined-length-breadth-report",
        allow_abbrev=False,
        help="lease owner+expiry combined-length breadth (read-only, no owners or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-state-cost-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger state+cost combined-length breadth (read-only, no states or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "outbox-tombstone-id-seq-combined-length-breadth-report",
        allow_abbrev=False,
        help="outbox tombstone id+seq combined-length breadth (read-only, no ids or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "lease-resource-expiry-combined-length-breadth-report",
        allow_abbrev=False,
        help="lease resource+expiry combined-length breadth (read-only, no resources or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-state-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+state combined-length breadth (read-only, no keys or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "subscription-tombstone-name-cursor-combined-length-breadth-report",
        allow_abbrev=False,
        help="subscription tombstone name+cursor combined-length breadth (read-only, no names or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "lease-token-expiry-combined-length-breadth-report",
        allow_abbrev=False,
        help="lease token+expiry combined-length breadth (read-only, no tokens or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-tool-state-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger tool+state combined-length breadth (read-only, no tools or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "delivery-seq-attempts-combined-length-breadth-report",
        allow_abbrev=False,
        help="delivery seq+attempts combined-length breadth (read-only, no seqs or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-digest-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+digest combined-length breadth (read-only, no keys, digests or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "outbox-topic-payload-length-digit-combined-length-breadth-report",
        allow_abbrev=False,
        help="outbox topic+payload-length-digit combined-length breadth (read-only, no topics, payloads or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "outbox-tombstone-topic-digest-combined-length-breadth-report",
        allow_abbrev=False,
        help="outbox tombstone topic+digest combined-length breadth (read-only, no topics, digests or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-tool-digest-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger tool+digest combined-length breadth (read-only, no tools, digests or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "outbox-event-id-digest-combined-length-breadth-report",
        allow_abbrev=False,
        help="outbox event-id+digest combined-length breadth (read-only, no event ids, digests or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-tombstone-key-digest-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger tombstone key+digest combined-length breadth (read-only, no keys, digests or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-state-digest-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger state+digest combined-length breadth (read-only, no states, digests or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "outbox-topic-digest-combined-length-breadth-report",
        allow_abbrev=False,
        help="outbox topic+digest combined-length breadth (read-only, no topics, digests or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "outbox-tombstone-event-id-digest-combined-length-breadth-report",
        allow_abbrev=False,
        help="outbox tombstone event-id+digest combined-length breadth (read-only, no event ids, digests or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-cost-digest-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger cost+digest combined-length breadth (read-only, no costs, digests or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "outbox-seq-digest-combined-length-breadth-report",
        allow_abbrev=False,
        help="outbox seq+digest combined-length breadth (read-only, no seqs, digests or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "outbox-tombstone-seq-digest-combined-length-breadth-report",
        allow_abbrev=False,
        help="outbox tombstone seq+digest combined-length breadth (read-only, no seqs, digests or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-cost-window-seconds-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger cost+window-seconds combined-length breadth (read-only, no costs, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "outbox-seq-payload-length-digit-combined-length-breadth-report",
        allow_abbrev=False,
        help="outbox seq+payload-length-digit combined-length breadth (read-only, no seqs, payloads or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "outbox-event-id-payload-length-digit-combined-length-breadth-report",
        allow_abbrev=False,
        help="outbox event-id+payload-length-digit combined-length breadth (read-only, no event ids, payloads or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-window-start-window-seconds-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger window-start+window-seconds combined-length breadth (read-only, no windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "outbox-digest-payload-length-digit-combined-length-breadth-report",
        allow_abbrev=False,
        help="outbox digest+payload-length-digit combined-length breadth (read-only, no digests, payloads or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-tool-window-seconds-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger tool+window-seconds combined-length breadth (read-only, no tools, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-window-seconds-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+window-seconds combined-length breadth (read-only, no keys, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-state-window-seconds-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger state+window-seconds combined-length breadth (read-only, no states, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-digest-window-seconds-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger digest+window-seconds combined-length breadth (read-only, no digests, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-window-start-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+window-start combined-length breadth (read-only, no keys, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-tool-window-start-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger tool+window-start combined-length breadth (read-only, no tools, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-digest-window-start-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger digest+window-start combined-length breadth (read-only, no digests, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-state-window-start-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger state+window-start combined-length breadth (read-only, no states, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-cost-window-start-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger cost+window-start combined-length breadth (read-only, no costs, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-tool-window-start-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+tool+window-start combined-length breadth (read-only, no keys, tools, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-state-window-start-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+state+window-start combined-length breadth (read-only, no keys, states, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-tool-state-window-start-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger tool+state+window-start combined-length breadth (read-only, no tools, states, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-cost-window-start-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+cost+window-start combined-length breadth (read-only, no keys, costs, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-tool-cost-window-start-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger tool+cost+window-start combined-length breadth (read-only, no tools, costs, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-state-cost-window-start-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger state+cost+window-start combined-length breadth (read-only, no states, costs, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-digest-window-start-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+digest+window-start combined-length breadth (read-only, no keys, digests, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-tool-digest-window-start-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger tool+digest+window-start combined-length breadth (read-only, no tools, digests, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-state-digest-window-start-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger state+digest+window-start combined-length breadth (read-only, no states, digests, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-cost-digest-window-start-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger cost+digest+window-start combined-length breadth (read-only, no costs, digests, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-tool-window-seconds-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+tool+window-seconds combined-length breadth (read-only, no keys, tools, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-state-window-seconds-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+state+window-seconds combined-length breadth (read-only, no keys, states, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-tool-state-window-seconds-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger tool+state+window-seconds combined-length breadth (read-only, no tools, states, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-cost-window-seconds-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+cost+window-seconds combined-length breadth (read-only, no keys, costs, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-tool-cost-window-seconds-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger tool+cost+window-seconds combined-length breadth (read-only, no tools, costs, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-state-cost-window-seconds-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger state+cost+window-seconds combined-length breadth (read-only, no states, costs, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-digest-window-seconds-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+digest+window-seconds combined-length breadth (read-only, no keys, digests, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-tool-digest-window-seconds-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger tool+digest+window-seconds combined-length breadth (read-only, no tools, digests, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-state-digest-window-seconds-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger state+digest+window-seconds combined-length breadth (read-only, no states, digests, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-cost-digest-window-seconds-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger cost+digest+window-seconds combined-length breadth (read-only, no costs, digests, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-window-start-window-seconds-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+window-start+window-seconds combined-length breadth (read-only, no keys, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-tool-window-start-window-seconds-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger tool+window-start+window-seconds combined-length breadth (read-only, no tools, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-state-window-start-window-seconds-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger state+window-start+window-seconds combined-length breadth (read-only, no states, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-cost-window-start-window-seconds-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger cost+window-start+window-seconds combined-length breadth (read-only, no costs, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-digest-window-start-window-seconds-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger digest+window-start+window-seconds combined-length breadth (read-only, no digests, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-tool-window-start-window-seconds-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+tool+window-start+window-seconds combined-length breadth (read-only, no keys, tools, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-state-window-start-window-seconds-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+state+window-start+window-seconds combined-length breadth (read-only, no keys, states, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-tool-state-window-start-window-seconds-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger tool+state+window-start+window-seconds combined-length breadth (read-only, no tools, states, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-cost-window-start-window-seconds-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+cost+window-start+window-seconds combined-length breadth (read-only, no keys, costs, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-tool-cost-window-start-window-seconds-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger tool+cost+window-start+window-seconds combined-length breadth (read-only, no tools, costs, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-state-cost-window-start-window-seconds-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger state+cost+window-start+window-seconds combined-length breadth (read-only, no states, costs, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-digest-window-start-window-seconds-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+digest+window-start+window-seconds combined-length breadth (read-only, no keys, digests, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-tool-digest-window-start-window-seconds-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger tool+digest+window-start+window-seconds combined-length breadth (read-only, no tools, digests, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-state-digest-window-start-window-seconds-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger state+digest+window-start+window-seconds combined-length breadth (read-only, no states, digests, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-cost-digest-window-start-window-seconds-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger cost+digest+window-start+window-seconds combined-length breadth (read-only, no costs, digests, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-tool-state-window-start-window-seconds-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+tool+state+window-start+window-seconds combined-length breadth (read-only, no keys, tools, states, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-tool-cost-window-start-window-seconds-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+tool+cost+window-start+window-seconds combined-length breadth (read-only, no keys, tools, costs, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-tool-digest-window-start-window-seconds-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+tool+digest+window-start+window-seconds combined-length breadth (read-only, no keys, tools, digests, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-state-cost-window-start-window-seconds-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+state+cost+window-start+window-seconds combined-length breadth (read-only, no keys, states, costs, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-state-digest-window-start-window-seconds-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+state+digest+window-start+window-seconds combined-length breadth (read-only, no keys, states, digests, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-cost-digest-window-start-window-seconds-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+cost+digest+window-start+window-seconds combined-length breadth (read-only, no keys, costs, digests, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-tool-state-cost-window-start-window-seconds-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger tool+state+cost+window-start+window-seconds combined-length breadth (read-only, no tools, states, costs, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-tool-state-digest-window-start-window-seconds-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger tool+state+digest+window-start+window-seconds combined-length breadth (read-only, no tools, states, digests, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-tool-state-cost-window-start-window-seconds-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+tool+state+cost+window-start+window-seconds combined-length breadth (read-only, no keys, tools, states, costs, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-state-cost-digest-window-start-window-seconds-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger state+cost+digest+window-start+window-seconds combined-length breadth (read-only, no states, costs, digests, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-tool-cost-digest-window-start-window-seconds-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger tool+cost+digest+window-start+window-seconds combined-length breadth (read-only, no tools, costs, digests, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-state-cost-digest-window-start-window-seconds-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+state+cost+digest+window-start+window-seconds combined-length breadth (read-only, no keys, states, costs, digests, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-tool-cost-digest-window-start-window-seconds-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+tool+cost+digest+window-start+window-seconds combined-length breadth (read-only, no keys, tools, costs, digests, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-tool-state-digest-window-start-window-seconds-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+tool+state+digest+window-start+window-seconds combined-length breadth (read-only, no keys, tools, states, digests, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-tool-state-cost-digest-window-start-window-seconds-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger tool+state+cost+digest+window-start+window-seconds combined-length breadth (read-only, no tools, states, costs, digests, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-tool-state-cost-digest-window-start-window-seconds-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+tool+state+cost+digest+window-start+window-seconds combined-length breadth (read-only, no keys, tools, states, costs, digests, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-tool-state-cost-digest-window-start-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+tool+state+cost+digest+window-start combined-length breadth (read-only, no keys, tools, states, costs, digests, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-tool-state-digest-window-start-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+tool+state+digest+window-start combined-length breadth (read-only, no keys, tools, states, digests, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-tool-cost-digest-window-start-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+tool+cost+digest+window-start combined-length breadth (read-only, no keys, tools, costs, digests, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-state-cost-digest-window-start-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+state+cost+digest+window-start combined-length breadth (read-only, no keys, states, costs, digests, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-tool-state-cost-window-seconds-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+tool+state+cost+window-seconds combined-length breadth (read-only, no keys, tools, states, costs, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-tool-state-digest-window-seconds-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+tool+state+digest+window-seconds combined-length breadth (read-only, no keys, tools, states, digests, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-tool-cost-digest-window-seconds-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+tool+cost+digest+window-seconds combined-length breadth (read-only, no keys, tools, costs, digests, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-state-cost-digest-window-seconds-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+state+cost+digest+window-seconds combined-length breadth (read-only, no keys, states, costs, digests, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-tool-state-cost-digest-window-seconds-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger tool+state+cost+digest+window-seconds combined-length breadth (read-only, no tools, states, costs, digests, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-tool-state-window-start-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+tool+state+window-start combined-length breadth (read-only, no keys, tools, states, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-state-cost-window-start-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+state+cost+window-start combined-length breadth (read-only, no key, state, cost, windows, lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-tool-digest-window-start-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+tool+digest+window-start combined-length breadth (read-only, no key, tool, digest, windows, lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-tool-cost-window-start-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+tool+cost+window-start combined-length breadth (read-only, no key, tool, cost, windows, lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-state-digest-window-start-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+state+digest+window-start combined-length breadth (read-only, no key, state, digest, windows, lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-cost-digest-window-start-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+cost+digest+window-start combined-length breadth (read-only, no key, cost, digest, windows, lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-tool-state-cost-window-start-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger tool+state+cost+window-start combined-length breadth (read-only, no tool, state, cost, windows, lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-tool-state-digest-window-start-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger tool+state+digest+window-start combined-length breadth (read-only, no tool, state, digest, windows, lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-tool-cost-digest-window-start-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger tool+cost+digest+window-start combined-length breadth (read-only, no tool, cost, digest, windows, lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-state-cost-digest-window-start-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger state+cost+digest+window-start combined-length breadth (read-only, no state, cost, digest, windows, lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-state-cost-window-seconds-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+state+cost+window-seconds combined-length breadth (read-only, no key, state, cost, tool, windows, lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-state-digest-window-seconds-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+state+digest+window-seconds combined-length breadth (read-only, no key, state, digest, tool, windows, lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-cost-digest-window-seconds-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+cost+digest+window-seconds combined-length breadth (read-only, no key, cost, digest, tool, windows, lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-tool-state-window-seconds-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+tool+state+window-seconds combined-length breadth (read-only, no key, tool, state, cost, windows, lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-tool-cost-window-seconds-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+tool+cost+window-seconds combined-length breadth (read-only, no key, tool, cost, state, windows, lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-tool-digest-window-seconds-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+tool+digest+window-seconds combined-length breadth (read-only, no key, tool, digest, state, windows, lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-tool-state-cost-window-seconds-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger tool+state+cost+window-seconds combined-length breadth (read-only, no tool, state, cost, key, windows, lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-tool-state-digest-window-seconds-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger tool+state+digest+window-seconds combined-length breadth (read-only, no tool, state, digest, key, windows, lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-tool-cost-digest-window-seconds-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger tool+cost+digest+window-seconds combined-length breadth (read-only, no tool, cost, digest, key, windows, lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-state-cost-digest-window-seconds-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger state+cost+digest+window-seconds combined-length breadth (read-only, no state, cost, digest, tool, windows, lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-tool-state-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+tool+state combined-length breadth (read-only, no key, tool, state, cost, lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-tool-cost-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+tool+cost combined-length breadth (read-only, no key, tool, cost, state, lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-tool-digest-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+tool+digest combined-length breadth (read-only, no key, tool, digest, cost, lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-state-cost-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+state+cost combined-length breadth (read-only, no key, state, cost, tool, lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-state-digest-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+state+digest combined-length breadth (read-only, no key, state, digest, tool, lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-cost-digest-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+cost+digest combined-length breadth (read-only, no key, cost, digest, tool, lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-tool-state-cost-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger tool+state+cost combined-length breadth (read-only, no tool, state, cost, key, lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-tool-state-digest-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger tool+state+digest combined-length breadth (read-only, no tool, state, digest, cost, lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-tool-cost-digest-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger tool+cost+digest combined-length breadth (read-only, no tool, cost, digest, state, lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-state-cost-digest-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger state+cost+digest combined-length breadth (read-only, no state, cost, digest, tool, lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-tool-state-cost-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+tool+state+cost combined-length breadth (read-only, no key, tool, state, cost, digest, lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-tool-state-digest-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+tool+state+digest combined-length breadth (read-only, no key, tool, state, digest, cost, lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-tool-cost-digest-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+tool+cost+digest combined-length breadth (read-only, no key, tool, cost, digest, state, lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-state-cost-digest-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+state+cost+digest combined-length breadth (read-only, no key, state, cost, digest, tool, lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-tool-state-cost-digest-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger tool+state+cost+digest combined-length breadth (read-only, no tool, state, cost, digest, key, lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-tool-state-cost-digest-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+tool+state+cost+digest combined-length breadth (read-only, no key, tool, state, cost, digest, lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-tool-state-cost-digest-max-length-breadth-report",
        allow_abbrev=False,
        help="ledger tool+state+cost+digest max-length breadth (read-only, no tool, state, cost, digest, key, lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-tool-state-cost-max-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+tool+state+cost max-length breadth (read-only, no key, tool, state, cost, digest, lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-tool-state-digest-max-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+tool+state+digest max-length breadth (read-only, no key, tool, state, digest, cost, lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-tool-cost-digest-max-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+tool+cost+digest max-length breadth (read-only, no key, tool, cost, digest, state, lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-state-cost-digest-max-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+state+cost+digest max-length breadth (read-only, no key, state, cost, digest, tool, lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-tool-state-cost-digest-max-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+tool+state+cost+digest max-length breadth (read-only, no key, tool, state, cost, digest, lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-tool-state-max-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+tool+state max-length breadth (read-only, no key, tool, state, cost, lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-tool-cost-max-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+tool+cost max-length breadth (read-only, no key, tool, cost, state, lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-tool-digest-max-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+tool+digest max-length breadth (read-only, no key, tool, digest, cost, lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-state-cost-max-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+state+cost max-length breadth (read-only, no key, state, cost, tool, lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-state-digest-max-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+state+digest max-length breadth (read-only, no key, state, digest, tool, lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-cost-digest-max-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+cost+digest max-length breadth (read-only, no key, cost, digest, tool, lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-tool-state-cost-max-length-breadth-report",
        allow_abbrev=False,
        help="ledger tool+state+cost max-length breadth (read-only, no tool, state, cost, key, lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-tool-state-digest-max-length-breadth-report",
        allow_abbrev=False,
        help="ledger tool+state+digest max-length breadth (read-only, no tool, state, digest, key, lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-tool-cost-digest-max-length-breadth-report",
        allow_abbrev=False,
        help="ledger tool+cost+digest max-length breadth (read-only, no tool, cost, digest, key, lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-state-cost-digest-max-length-breadth-report",
        allow_abbrev=False,
        help="ledger state+cost+digest max-length breadth (read-only, no state, cost, digest, tool, lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-tool-max-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+tool max-length breadth (read-only, no key, tool, state, lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-state-max-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+state max-length breadth (read-only, no key, state, tool, lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-cost-max-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+cost max-length breadth (read-only, no key, cost, state, lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-digest-max-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+digest max-length breadth (read-only, no key, digest, tool, lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-tool-state-max-length-breadth-report",
        allow_abbrev=False,
        help="ledger tool+state max-length breadth (read-only, no tool, state, key, lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-tool-cost-max-length-breadth-report",
        allow_abbrev=False,
        help="ledger tool+cost max-length breadth (read-only, no tool, cost, state, lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-tool-digest-max-length-breadth-report",
        allow_abbrev=False,
        help="ledger tool+digest max-length breadth (read-only, no tool, digest, key, lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-state-cost-max-length-breadth-report",
        allow_abbrev=False,
        help="ledger state+cost max-length breadth (read-only, no state, cost, tool, lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-state-digest-max-length-breadth-report",
        allow_abbrev=False,
        help="ledger state+digest max-length breadth (read-only, no state, digest, key, lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-cost-digest-max-length-breadth-report",
        allow_abbrev=False,
        help="ledger cost+digest max-length breadth (read-only, no cost, digest, key, lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-max-length-breadth-report",
        allow_abbrev=False,
        help="ledger key max-length breadth (read-only, no key, tool, lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-tool-max-length-breadth-report",
        allow_abbrev=False,
        help="ledger tool max-length breadth (read-only, no tool, key, lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-state-max-length-breadth-report",
        allow_abbrev=False,
        help="ledger state max-length breadth (read-only, no state, key, lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-cost-max-length-breadth-report",
        allow_abbrev=False,
        help="ledger cost max-length breadth (read-only, no cost, key, lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-digest-max-length-breadth-report",
        allow_abbrev=False,
        help="ledger digest max-length breadth (read-only, no digest, tool, lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-tool-state-cost-digest-window-start-window-seconds-max-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+tool+state+cost+digest+window-start+window-seconds max-length breadth (read-only, no keys, tools, states, costs, digests, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-tool-state-cost-digest-window-start-max-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+tool+state+cost+digest+window-start max-length breadth (read-only, no keys, tools, states, costs, digests, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-tool-state-cost-digest-window-seconds-max-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+tool+state+cost+digest+window-seconds max-length breadth (read-only, no keys, tools, states, costs, digests, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-tool-state-cost-digest-window-start-window-seconds-max-length-breadth-report",
        allow_abbrev=False,
        help="ledger tool+state+cost+digest+window-start+window-seconds max-length breadth (read-only, no tools, states, costs, digests, keys, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-tool-state-cost-digest-window-start-max-length-breadth-report",
        allow_abbrev=False,
        help="ledger tool+state+cost+digest+window-start max-length breadth (read-only, no tools, states, costs, digests, keys, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-tool-state-cost-digest-window-seconds-max-length-breadth-report",
        allow_abbrev=False,
        help="ledger tool+state+cost+digest+window-seconds max-length breadth (read-only, no tools, states, costs, digests, keys, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-tool-state-cost-window-start-window-seconds-max-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+tool+state+cost+window-start+window-seconds max-length breadth (read-only, no keys, tools, states, costs, digests, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-tool-state-cost-window-start-max-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+tool+state+cost+window-start max-length breadth (read-only, no keys, tools, states, costs, digests, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-tool-state-cost-window-seconds-max-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+tool+state+cost+window-seconds max-length breadth (read-only, no keys, tools, states, costs, digests, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-tool-state-digest-window-start-window-seconds-max-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+tool+state+digest+window-start+window-seconds max-length breadth (read-only, no keys, tools, states, digests, costs, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-tool-state-digest-window-start-max-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+tool+state+digest+window-start max-length breadth (read-only, no keys, tools, states, digests, costs, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-tool-state-digest-window-seconds-max-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+tool+state+digest+window-seconds max-length breadth (read-only, no keys, tools, states, digests, costs, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-tool-cost-digest-window-start-window-seconds-max-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+tool+cost+digest+window-start+window-seconds max-length breadth (read-only, no keys, tools, costs, digests, states, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-tool-cost-digest-window-start-max-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+tool+cost+digest+window-start max-length breadth (read-only, no keys, tools, costs, digests, states, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-tool-cost-digest-window-seconds-max-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+tool+cost+digest+window-seconds max-length breadth (read-only, no keys, tools, costs, digests, states, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-state-cost-digest-window-start-window-seconds-max-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+state+cost+digest+window-start+window-seconds max-length breadth (read-only, no keys, states, costs, digests, tools, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-state-cost-digest-window-start-max-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+state+cost+digest+window-start max-length breadth (read-only, no keys, states, costs, digests, tools, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-state-cost-digest-window-seconds-max-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+state+cost+digest+window-seconds max-length breadth (read-only, no keys, states, costs, digests, tools, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-tool-state-window-start-window-seconds-max-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+tool+state+window-start+window-seconds max-length breadth (read-only, no keys, tools, states, costs, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-tool-state-window-start-max-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+tool+state+window-start max-length breadth (read-only, no keys, tools, states, costs, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-tool-state-window-seconds-max-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+tool+state+window-seconds max-length breadth (read-only, no keys, tools, states, costs, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-tool-cost-window-start-window-seconds-max-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+tool+cost+window-start+window-seconds max-length breadth (read-only, no keys, tools, costs, states, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-tool-cost-window-start-max-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+tool+cost+window-start max-length breadth (read-only, no keys, tools, costs, states, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-tool-cost-window-seconds-max-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+tool+cost+window-seconds max-length breadth (read-only, no keys, tools, costs, states, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-tool-digest-window-start-window-seconds-max-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+tool+digest+window-start+window-seconds max-length breadth (read-only, no keys, tools, digests, costs, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-tool-digest-window-start-max-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+tool+digest+window-start max-length breadth (read-only, no keys, tools, digests, costs, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-tool-digest-window-seconds-max-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+tool+digest+window-seconds max-length breadth (read-only, no keys, tools, digests, costs, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-state-cost-window-start-window-seconds-max-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+state+cost+window-start+window-seconds max-length breadth (read-only, no keys, states, costs, tools, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-state-cost-window-start-max-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+state+cost+window-start max-length breadth (read-only, no keys, states, costs, tools, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-state-cost-window-seconds-max-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+state+cost+window-seconds max-length breadth (read-only, no keys, states, costs, tools, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-state-digest-window-start-window-seconds-max-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+state+digest+window-start+window-seconds max-length breadth (read-only, no keys, states, digests, tools, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-state-digest-window-start-max-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+state+digest+window-start max-length breadth (read-only, no keys, states, digests, tools, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-state-digest-window-seconds-max-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+state+digest+window-seconds max-length breadth (read-only, no keys, states, digests, tools, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-cost-digest-window-start-window-seconds-max-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+cost+digest+window-start+window-seconds max-length breadth (read-only, no keys, costs, digests, tools, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-cost-digest-window-start-max-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+cost+digest+window-start max-length breadth (read-only, no keys, costs, digests, tools, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-cost-digest-window-seconds-max-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+cost+digest+window-seconds max-length breadth (read-only, no keys, costs, digests, tools, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-tool-state-cost-window-start-window-seconds-max-length-breadth-report",
        allow_abbrev=False,
        help="ledger tool+state+cost+window-start+window-seconds max-length breadth (read-only, no tools, states, costs, keys, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-tool-state-cost-window-start-max-length-breadth-report",
        allow_abbrev=False,
        help="ledger tool+state+cost+window-start max-length breadth (read-only, no tools, states, costs, keys, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-tool-state-cost-window-seconds-max-length-breadth-report",
        allow_abbrev=False,
        help="ledger tool+state+cost+window-seconds max-length breadth (read-only, no tools, states, costs, keys, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-tool-state-cost-digest-window-start-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger tool+state+cost+digest+window-start combined-length breadth (read-only, no tools, states, costs, digests, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-tool-state-cost-window-start-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+tool+state+cost+window-start combined-length breadth (read-only, no keys, tools, states, costs, windows or lengths); findings "
             "exit 0, unable exits 2")
    sub.add_parser(
        "ledger-key-tool-state-cost-digest-window-seconds-combined-length-breadth-report",
        allow_abbrev=False,
        help="ledger key+tool+state+cost+digest+window-seconds combined-length breadth (read-only, no keys, tools, states, costs, digests, windows or lengths); findings "
             "exit 0, unable exits 2")
    args = parser.parse_args(argv)
    args = parser.parse_args(argv)

    def emit(payload: dict) -> None:
        print(json.dumps(payload, ensure_ascii=False, indent=2))

    def fail(code: str) -> int:
        print(json.dumps({"command": args.command, "error": code},
                         ensure_ascii=False, indent=2), file=sys.stderr)
        return 2

    if args.command in ("backup", "restore"):
        # Flag/missing-file hygiene lives in the API: a missing
        # source creates nothing, an unconfirmed/unquiesced restore
        # touches nothing, errors are fixed codes only.
        try:
            if args.command == "backup":
                result = backup_coordination(args.db, args.backup_to)
                emit({"command": "backup", "db": args.db,
                      "backup": result.destination,
                      "tables": list(result.tables),
                      "size_bytes": result.size_bytes})
            else:
                result = restore_coordination(
                    args.restore_from, args.db,
                    confirm=args.confirm, quiesced=args.quiesced,
                    pre_restore_backup=args.pre_restore_backup)
                emit({"command": "restore", "db": args.db,
                      "restored_from": result.source,
                      "pre_restore_backup":
                          result.pre_restore_backup,
                      "tables": list(result.tables),
                      "leases_invalidated":
                          result.leases_invalidated,
                      "size_bytes": result.size_bytes})
            return 0
        except CoordinationError as exc:
            return fail(exc.code)
        except (OSError, sqlite3.Error):
            return fail("coordination_db_unavailable")

    if args.command in ("leases",) and not (1 <= args.limit <= 1000):
        return fail("invalid_limit")
    if args.command == "ledger-prune" \
            and not (1 <= args.limit <= 100000):
        return fail("invalid_limit")
    if args.command in ("subscriptions", "ledger", "topics",
                            "usage", "snapshot", "lag-report",
                            "coverage-report", "sizes-report",
                            "attempts-report") \
            and not (1 <= args.limit <= 1000):
        return fail("invalid_limit")

    if args.command in ("manifest", "topics", "usage",
                            "snapshot"):
        try:
            if args.command == "manifest":
                m = coordination_manifest(args.db)
                emit({"command": "manifest", "db": args.db,
                      "digest": m.digest,
                      "size_bytes": m.size_bytes,
                      "tables": [{"table": t.table, "rows": t.rows,
                                  "digest": t.digest}
                                 for t in m.tables],
                      "snapshot": True})
            elif args.command == "topics":
                r = coordination_topics(args.db, limit=args.limit)
                emit({"command": "topics", "db": args.db,
                      "total_topics": r.total_topics,
                      "total_events": r.total_events,
                      "truncated": r.truncated,
                      "topics": [{"topic": t.topic,
                                  "events": t.events,
                                  "dead_letters": t.dead_letters,
                                  "acked_deliveries":
                                      t.acked_deliveries}
                                 for t in r.topics],
                      "snapshot": True})
            elif args.command == "snapshot":
                snap = coordination_snapshot(
                    args.db, limit=args.limit)
                m, t, u = snap.manifest, snap.topics, snap.usage
                emit({"command": "snapshot", "db": args.db,
                      "manifest": {
                          "digest": m.digest,
                          "size_bytes": m.size_bytes,
                          "tables": [{"table": x.table,
                                      "rows": x.rows,
                                      "digest": x.digest}
                                     for x in m.tables]},
                      "topics": {
                          "total_topics": t.total_topics,
                          "total_events": t.total_events,
                          "truncated": t.truncated,
                          "topics": [{"topic": x.topic,
                                      "events": x.events,
                                      "dead_letters":
                                          x.dead_letters,
                                      "acked_deliveries":
                                          x.acked_deliveries}
                                     for x in t.topics]},
                      "usage": {
                          "total_rows": u.total_rows,
                          "total_cost": u.total_cost,
                          "truncated": u.truncated,
                          "groups": [{"tool": x.tool,
                                      "state": x.state,
                                      "window_seconds":
                                          x.window_seconds,
                                      "rows": x.rows,
                                      "total_cost": x.total_cost,
                                      "buckets": x.buckets}
                                     for x in u.groups]},
                      "snapshot": True})
            else:
                r = coordination_usage(args.db, limit=args.limit)
                emit({"command": "usage", "db": args.db,
                      "total_rows": r.total_rows,
                      "total_cost": r.total_cost,
                      "truncated": r.truncated,
                      "groups": [{"tool": g.tool, "state": g.state,
                                  "window_seconds":
                                      g.window_seconds,
                                  "rows": g.rows,
                                  "total_cost": g.total_cost,
                                  "buckets": g.buckets}
                                 for g in r.groups],
                      "snapshot": True})
            return 0
        except CoordinationError as exc:
            return fail(exc.code)
        except (OSError, sqlite3.Error):
            return fail("coordination_db_unavailable")
    if args.command in ("diff", "lag-report", "alerts"):
        try:
            if args.command == "diff":
                d = coordination_diff(args.db, args.other)
                emit({"command": "diff", "db": args.db,
                      "other": args.other,
                      "identical": d.identical,
                      "changed_tables": list(d.changed_tables),
                      "digest_before": d.digest_before,
                      "digest_after": d.digest_after,
                      "tables": [{"table": t.table,
                                  "status": t.status,
                                  "rows_before": t.rows_before,
                                  "rows_after": t.rows_after,
                                  "row_delta": t.row_delta}
                                 for t in d.tables],
                      "snapshot": True})
                return 0 if d.identical else 1
            if args.command == "lag-report":
                r = coordination_lag(args.db, limit=args.limit)
                emit({"command": "lag-report", "db": args.db,
                      "total_subscriptions":
                          r.total_subscriptions,
                      "total_lag": r.total_lag,
                      "total_unacked": r.total_unacked,
                      "truncated": r.truncated,
                      "subscriptions": [
                          {"name": e.name, "cursor": e.cursor,
                           "tail": e.tail, "behind": e.behind,
                           "past_cursor": e.past_cursor,
                           "acked_ahead": e.acked_ahead,
                           "requeued": e.requeued,
                           "dead_letters": e.dead_letters,
                           "lag": e.lag, "unacked": e.unacked}
                          for e in r.subscriptions],
                      "snapshot": True})
                return 0
            a = coordination_alerts(
                args.db, max_dead_letters=args.max_dead,
                max_unknown=args.max_unknown,
                max_total_lag=args.max_lag,
                max_reserved=args.max_reserved)
            h = a.health
            emit({"command": "alerts", "db": args.db,
                  "ok": a.ok,
                  "violations": [{"metric": v.metric,
                                  "value": v.value,
                                  "threshold": v.threshold}
                                 for v in a.violations],
                  "health": {
                      "leases_active": h.leases_active,
                      "leases_inactive": h.leases_inactive,
                      "events": h.events,
                      "dead_letters": h.dead_letters,
                      "subscriptions": h.subscriptions,
                      "total_lag": h.total_lag,
                      "ledger_reserved": h.ledger_reserved,
                      "ledger_unknown": h.ledger_unknown},
                  "snapshot": True})
            return 0 if a.ok else 1
        except CoordinationError as exc:
            return fail(exc.code)
        except (OSError, sqlite3.Error):
            return fail("coordination_db_unavailable")
    if args.command in ("schema-report", "retention-report",
                        "coverage-report"):
        try:
            if args.command == "schema-report":
                r = coordination_schema(args.db)
                emit({"command": "schema-report", "db": args.db,
                      "status": r.status, "ok": r.ok,
                      "unknown_tables": list(r.unknown_tables),
                      "tables": [
                          {"table": t.table, "status": t.status,
                           "compatible": t.compatible,
                           "missing_columns":
                               list(t.missing_columns),
                           "mismatched_columns":
                               list(t.mismatched_columns),
                           "extra_columns":
                               list(t.extra_columns),
                           "legacy_absent":
                               list(t.legacy_absent),
                           "missing_indexes":
                               list(t.missing_indexes),
                           "extra_indexes":
                               list(t.extra_indexes)}
                          for t in r.tables],
                      "snapshot": True})
                return 0 if r.ok else 1
            if args.command == "retention-report":
                r = coordination_retention(
                    args.db, ledger_before=args.ledger_before)
                emit({"command": "retention-report",
                      "db": args.db,
                      "outbox_eligible": r.outbox_eligible,
                      "outbox_blocked": r.outbox_blocked,
                      "ledger_eligible": r.ledger_eligible,
                      "ledger_before": r.ledger_before,
                      "expired_leases": r.expired_leases,
                      "inactive_leases": r.inactive_leases,
                      "outbox_tombstones": r.outbox_tombstones,
                      "ledger_tombstones": r.ledger_tombstones,
                      "subscription_tombstones":
                          r.subscription_tombstones,
                      "dry_run": True, "snapshot": True})
                return 0
            r = coordination_coverage(args.db, limit=args.limit)
            emit({"command": "coverage-report", "db": args.db,
                  "ok": r.ok, "subscriptions": r.subscriptions,
                  "total_topics": r.total_topics,
                  "uncovered_topics": r.uncovered_topics,
                  "topics": [{"topic": t.topic,
                              "events": t.events,
                              "covered": t.covered}
                             for t in r.topics],
                  "idle_subscriptions":
                      list(r.idle_subscriptions),
                  "total_idle": r.total_idle,
                  "orphan_deliveries": r.orphan_deliveries,
                  "orphan_subscriptions":
                      r.orphan_subscriptions,
                  "orphan_seqs": r.orphan_seqs,
                  "truncated": r.truncated,
                  "snapshot": True})
            return 0 if r.ok else 1
        except CoordinationError as exc:
            return fail(exc.code)
        except (OSError, sqlite3.Error):
            return fail("coordination_db_unavailable")
    if args.command in ("capacity-report", "sizes-report",
                        "attempts-report", "leases-report",
                        "windows-report", "sequence-report",
                        "delivery-states-report",
                        "tombstones-report",
                        "ledger-audit-report",
                        "subscriptions-audit-report",
                        "outbox-audit-report",
                        "leases-audit-report",
                        "cursor-consistency-report",
                        "deliveries-audit-report",
                        "tombstones-audit-report",
                        "event-delivery-consistency-report",
                        "topic-coverage-report",
                        "lease-ledger-consistency-report",
                        "attempts-state-report",
                        "ledger-window-state-report",
                        "event-digest-groups-report",
                        "ledger-cost-state-report",
                        "subscription-breadth-report",
                        "lease-state-token-report",
                        "ledger-tool-breadth-report",
                        "delivery-seq-breadth-report",
                        "lease-owner-breadth-report",
                        "outbox-topic-breadth-report",
                        "subscription-cursor-breadth-report",
                        "tombstone-breadth-report",
                        "delivery-attempts-breadth-report",
                        "ledger-cost-breadth-report",
                        "lease-token-breadth-report",
                        "delivery-flag-breadth-report",
                        "ledger-window-breadth-report",
                        "outbox-payload-breadth-report",
                        "lease-expiry-breadth-report",
                        "ledger-window-start-breadth-report",
                        "outbox-topic-length-breadth-report",
                        "lease-resource-length-breadth-report",
                        "ledger-key-length-breadth-report",
                        "subscription-name-length-breadth-report",
                        "lease-owner-length-breadth-report",
                        "ledger-tool-length-breadth-report",
                        "delivery-sub-length-breadth-report",
                        "outbox-event-id-length-breadth-report",
                        "ledger-digest-length-breadth-report",
                        "subscription-tombstone-name-length-breadth-report",
                        "outbox-tombstone-event-id-length-breadth-report",
                        "ledger-tombstone-key-length-breadth-report",
                        "delivery-seq-digit-length-breadth-report",
                        "outbox-tombstone-topic-length-breadth-report",
                        "ledger-tombstone-digest-length-breadth-report",
                        "lease-token-digit-length-breadth-report",
                        "subscription-tombstone-cursor-digit-length-breadth-report",
                        "outbox-tombstone-seq-digit-length-breadth-report",
                        "outbox-tombstone-digest-length-breadth-report",
                        "subscription-cursor-digit-length-breadth-report",
                        "outbox-seq-digit-length-breadth-report",
                        "ledger-cost-digit-length-breadth-report",
                        "delivery-attempts-digit-length-breadth-report",
                        "outbox-digest-length-breadth-report",
                        "ledger-state-length-breadth-report",
                        "lease-expiry-digit-length-breadth-report",
                        "ledger-window-seconds-digit-length-breadth-report",
                        "outbox-payload-length-digit-length-breadth-report",
                        "ledger-window-start-digit-length-breadth-report",
                        "outbox-id-topic-combined-length-breadth-report",
                        "ledger-key-tool-combined-length-breadth-report",
                        "outbox-tombstone-id-topic-combined-length-breadth-report",
                        "lease-resource-owner-combined-length-breadth-report",
                        "delivery-sub-seq-combined-length-breadth-report",
                        "lease-resource-token-combined-length-breadth-report",
                        "ledger-key-cost-combined-length-breadth-report",
                        "outbox-tombstone-topic-seq-combined-length-breadth-report",
                        "lease-owner-token-combined-length-breadth-report",
                        "ledger-tool-cost-combined-length-breadth-report",
                        "outbox-topic-seq-combined-length-breadth-report",
                        "subscription-name-cursor-combined-length-breadth-report",
                        "delivery-sub-attempts-combined-length-breadth-report",
                        "outbox-id-seq-combined-length-breadth-report",
                        "lease-owner-expiry-combined-length-breadth-report",
                        "ledger-state-cost-combined-length-breadth-report",
                        "outbox-tombstone-id-seq-combined-length-breadth-report",
                        "lease-resource-expiry-combined-length-breadth-report",
                        "ledger-key-state-combined-length-breadth-report",
                        "subscription-tombstone-name-cursor-combined-length-breadth-report",
                        "lease-token-expiry-combined-length-breadth-report",
                        "ledger-tool-state-combined-length-breadth-report",
                        "delivery-seq-attempts-combined-length-breadth-report",
                        "ledger-key-digest-combined-length-breadth-report",
                        "outbox-topic-payload-length-digit-combined-length-breadth-report",
                        "outbox-tombstone-topic-digest-combined-length-breadth-report",
                        "ledger-tool-digest-combined-length-breadth-report",
                        "outbox-event-id-digest-combined-length-breadth-report",
                        "ledger-tombstone-key-digest-combined-length-breadth-report",
                        "ledger-state-digest-combined-length-breadth-report",
                        "outbox-topic-digest-combined-length-breadth-report",
                        "outbox-tombstone-event-id-digest-combined-length-breadth-report",
                        "ledger-cost-digest-combined-length-breadth-report",
                        "outbox-seq-digest-combined-length-breadth-report",
                        "outbox-tombstone-seq-digest-combined-length-breadth-report",
                        "ledger-cost-window-seconds-combined-length-breadth-report",
                        "outbox-seq-payload-length-digit-combined-length-breadth-report",
                        "outbox-event-id-payload-length-digit-combined-length-breadth-report",
                        "ledger-window-start-window-seconds-combined-length-breadth-report",
                        "outbox-digest-payload-length-digit-combined-length-breadth-report",
                        "ledger-tool-window-seconds-combined-length-breadth-report",
                        "ledger-key-window-seconds-combined-length-breadth-report",
                        "ledger-state-window-seconds-combined-length-breadth-report",
                        "ledger-digest-window-seconds-combined-length-breadth-report",
                        "ledger-key-window-start-combined-length-breadth-report",
                        "ledger-tool-window-start-combined-length-breadth-report",
                        "ledger-digest-window-start-combined-length-breadth-report",
                        "ledger-state-window-start-combined-length-breadth-report",
                        "ledger-cost-window-start-combined-length-breadth-report",
                        "ledger-key-tool-window-start-combined-length-breadth-report",
                        "ledger-key-state-window-start-combined-length-breadth-report",
                        "ledger-tool-state-window-start-combined-length-breadth-report",
                        "ledger-key-cost-window-start-combined-length-breadth-report",
                        "ledger-tool-cost-window-start-combined-length-breadth-report",
                        "ledger-state-cost-window-start-combined-length-breadth-report",
                        "ledger-key-digest-window-start-combined-length-breadth-report",
                        "ledger-tool-digest-window-start-combined-length-breadth-report",
                        "ledger-state-digest-window-start-combined-length-breadth-report",
                        "ledger-cost-digest-window-start-combined-length-breadth-report",
                        "ledger-key-tool-window-seconds-combined-length-breadth-report",
                        "ledger-key-state-window-seconds-combined-length-breadth-report",
                        "ledger-tool-state-window-seconds-combined-length-breadth-report",
                        "ledger-key-cost-window-seconds-combined-length-breadth-report",
                        "ledger-tool-cost-window-seconds-combined-length-breadth-report",
                        "ledger-state-cost-window-seconds-combined-length-breadth-report",
                        "ledger-key-digest-window-seconds-combined-length-breadth-report",
                        "ledger-tool-digest-window-seconds-combined-length-breadth-report",
                        "ledger-state-digest-window-seconds-combined-length-breadth-report",
                        "ledger-cost-digest-window-seconds-combined-length-breadth-report",
                        "ledger-key-window-start-window-seconds-combined-length-breadth-report",
                        "ledger-tool-window-start-window-seconds-combined-length-breadth-report",
                        "ledger-state-window-start-window-seconds-combined-length-breadth-report",
                        "ledger-cost-window-start-window-seconds-combined-length-breadth-report",
                        "ledger-digest-window-start-window-seconds-combined-length-breadth-report",
                        "ledger-key-tool-window-start-window-seconds-combined-length-breadth-report",
                        "ledger-key-state-window-start-window-seconds-combined-length-breadth-report",
                        "ledger-tool-state-window-start-window-seconds-combined-length-breadth-report",
                        "ledger-key-cost-window-start-window-seconds-combined-length-breadth-report",
                        "ledger-tool-cost-window-start-window-seconds-combined-length-breadth-report",
                        "ledger-state-cost-window-start-window-seconds-combined-length-breadth-report",
                        "ledger-key-digest-window-start-window-seconds-combined-length-breadth-report",
                        "ledger-tool-digest-window-start-window-seconds-combined-length-breadth-report",
                        "ledger-state-digest-window-start-window-seconds-combined-length-breadth-report",
                        "ledger-cost-digest-window-start-window-seconds-combined-length-breadth-report",
                        "ledger-key-tool-state-window-start-window-seconds-combined-length-breadth-report",
                        "ledger-key-tool-cost-window-start-window-seconds-combined-length-breadth-report",
                        "ledger-key-tool-digest-window-start-window-seconds-combined-length-breadth-report",
                        "ledger-key-state-cost-window-start-window-seconds-combined-length-breadth-report",
                        "ledger-key-state-digest-window-start-window-seconds-combined-length-breadth-report",
                        "ledger-key-cost-digest-window-start-window-seconds-combined-length-breadth-report",
                        "ledger-tool-state-cost-window-start-window-seconds-combined-length-breadth-report",
                        "ledger-tool-state-digest-window-start-window-seconds-combined-length-breadth-report",
                        "ledger-key-tool-state-cost-window-start-window-seconds-combined-length-breadth-report",
                        "ledger-state-cost-digest-window-start-window-seconds-combined-length-breadth-report",
                        "ledger-tool-cost-digest-window-start-window-seconds-combined-length-breadth-report",
                        "ledger-key-tool-state-digest-window-start-window-seconds-combined-length-breadth-report",
                        "ledger-key-tool-cost-digest-window-start-window-seconds-combined-length-breadth-report",
                        "ledger-key-state-cost-digest-window-start-window-seconds-combined-length-breadth-report",
                        "ledger-tool-state-cost-digest-window-start-window-seconds-combined-length-breadth-report",
                        "ledger-key-tool-state-cost-digest-window-start-window-seconds-combined-length-breadth-report",
                        "ledger-key-tool-state-cost-digest-window-start-combined-length-breadth-report",
                        "ledger-key-tool-state-cost-digest-window-seconds-combined-length-breadth-report",
                        "ledger-key-tool-state-cost-window-start-combined-length-breadth-report",
                        "ledger-key-tool-state-digest-window-start-combined-length-breadth-report",
                        "ledger-key-tool-cost-digest-window-start-combined-length-breadth-report",
                        "ledger-key-state-cost-digest-window-start-combined-length-breadth-report",
                        "ledger-key-tool-state-cost-window-seconds-combined-length-breadth-report",
                        "ledger-key-tool-state-digest-window-seconds-combined-length-breadth-report",
                        "ledger-key-tool-cost-digest-window-seconds-combined-length-breadth-report",
                        "ledger-key-state-cost-digest-window-seconds-combined-length-breadth-report",
                        "ledger-tool-state-cost-digest-window-seconds-combined-length-breadth-report",
                        "ledger-key-tool-state-window-start-combined-length-breadth-report",
                    "ledger-key-state-cost-window-start-combined-length-breadth-report",
                    "ledger-key-state-digest-window-start-combined-length-breadth-report",
                    "ledger-key-cost-digest-window-start-combined-length-breadth-report",
                    "ledger-tool-state-cost-window-start-combined-length-breadth-report",
                    "ledger-tool-state-digest-window-start-combined-length-breadth-report",
                    "ledger-tool-cost-digest-window-start-combined-length-breadth-report",
                    "ledger-state-cost-digest-window-start-combined-length-breadth-report",
                    "ledger-key-state-cost-window-seconds-combined-length-breadth-report",
                    "ledger-key-state-digest-window-seconds-combined-length-breadth-report",
                    "ledger-key-cost-digest-window-seconds-combined-length-breadth-report",
                    "ledger-key-tool-state-window-seconds-combined-length-breadth-report",
                    "ledger-key-tool-cost-window-seconds-combined-length-breadth-report",
                    "ledger-key-tool-digest-window-seconds-combined-length-breadth-report",
                    "ledger-tool-state-cost-window-seconds-combined-length-breadth-report",
                    "ledger-tool-state-digest-window-seconds-combined-length-breadth-report",
                    "ledger-tool-cost-digest-window-seconds-combined-length-breadth-report",
                    "ledger-state-cost-digest-window-seconds-combined-length-breadth-report",
                    "ledger-key-tool-state-combined-length-breadth-report",
                    "ledger-key-tool-cost-combined-length-breadth-report",
                    "ledger-key-tool-digest-combined-length-breadth-report",
                    "ledger-key-state-cost-combined-length-breadth-report",
                    "ledger-key-state-digest-combined-length-breadth-report",
                    "ledger-key-cost-digest-combined-length-breadth-report",
                    "ledger-tool-state-cost-combined-length-breadth-report",
                    "ledger-tool-state-digest-combined-length-breadth-report",
                    "ledger-tool-cost-digest-combined-length-breadth-report",
                    "ledger-state-cost-digest-combined-length-breadth-report",
                    "ledger-key-tool-state-cost-combined-length-breadth-report",
                    "ledger-key-tool-state-digest-combined-length-breadth-report",
                    "ledger-key-tool-cost-digest-combined-length-breadth-report",
                    "ledger-key-state-cost-digest-combined-length-breadth-report",
                    "ledger-tool-state-cost-digest-combined-length-breadth-report",
                    "ledger-key-tool-state-cost-digest-combined-length-breadth-report",
                    "ledger-tool-state-cost-digest-max-length-breadth-report",
                    "ledger-key-tool-state-cost-max-length-breadth-report",
                    "ledger-key-tool-state-digest-max-length-breadth-report",
                    "ledger-key-tool-cost-digest-max-length-breadth-report",
                    "ledger-key-state-cost-digest-max-length-breadth-report",
                    "ledger-key-tool-state-cost-digest-max-length-breadth-report",
                    "ledger-key-tool-state-max-length-breadth-report",
                    "ledger-key-tool-cost-max-length-breadth-report",
                    "ledger-key-tool-digest-max-length-breadth-report",
                    "ledger-key-state-cost-max-length-breadth-report",
                    "ledger-key-state-digest-max-length-breadth-report",
                    "ledger-key-cost-digest-max-length-breadth-report",
                    "ledger-tool-state-cost-max-length-breadth-report",
                    "ledger-tool-state-digest-max-length-breadth-report",
                    "ledger-tool-cost-digest-max-length-breadth-report",
                    "ledger-state-cost-digest-max-length-breadth-report",
                    "ledger-key-tool-max-length-breadth-report",
                    "ledger-key-state-max-length-breadth-report",
                    "ledger-key-cost-max-length-breadth-report",
                    "ledger-key-digest-max-length-breadth-report",
                    "ledger-tool-state-max-length-breadth-report",
                    "ledger-tool-cost-max-length-breadth-report",
                    "ledger-tool-digest-max-length-breadth-report",
                    "ledger-state-cost-max-length-breadth-report",
                    "ledger-state-digest-max-length-breadth-report",
                    "ledger-cost-digest-max-length-breadth-report",
                    "ledger-key-max-length-breadth-report",
                    "ledger-tool-max-length-breadth-report",
                    "ledger-state-max-length-breadth-report",
                    "ledger-cost-max-length-breadth-report",
                    "ledger-digest-max-length-breadth-report",
                    "ledger-key-tool-state-cost-digest-window-start-window-seconds-max-length-breadth-report",
                    "ledger-key-tool-state-cost-digest-window-start-max-length-breadth-report",
                    "ledger-key-tool-state-cost-digest-window-seconds-max-length-breadth-report",
                    "ledger-tool-state-cost-digest-window-start-window-seconds-max-length-breadth-report",
                    "ledger-tool-state-cost-digest-window-start-max-length-breadth-report",
                    "ledger-tool-state-cost-digest-window-seconds-max-length-breadth-report",
                    "ledger-key-tool-state-cost-window-start-window-seconds-max-length-breadth-report",
                    "ledger-key-tool-state-cost-window-start-max-length-breadth-report",
                    "ledger-key-tool-state-cost-window-seconds-max-length-breadth-report",
                    "ledger-key-tool-state-digest-window-start-window-seconds-max-length-breadth-report",
                    "ledger-key-tool-state-digest-window-start-max-length-breadth-report",
                    "ledger-key-tool-state-digest-window-seconds-max-length-breadth-report",
                    "ledger-key-tool-cost-digest-window-start-window-seconds-max-length-breadth-report",
                    "ledger-key-tool-cost-digest-window-start-max-length-breadth-report",
                    "ledger-key-tool-cost-digest-window-seconds-max-length-breadth-report",
                    "ledger-key-state-cost-digest-window-start-window-seconds-max-length-breadth-report",
                    "ledger-key-state-cost-digest-window-start-max-length-breadth-report",
                    "ledger-key-state-cost-digest-window-seconds-max-length-breadth-report",
                    "ledger-key-tool-state-window-start-window-seconds-max-length-breadth-report",
                    "ledger-key-tool-state-window-start-max-length-breadth-report",
                    "ledger-key-tool-state-window-seconds-max-length-breadth-report",
                    "ledger-key-tool-cost-window-start-window-seconds-max-length-breadth-report",
                    "ledger-key-tool-cost-window-start-max-length-breadth-report",
                    "ledger-key-tool-cost-window-seconds-max-length-breadth-report",
                    "ledger-key-tool-digest-window-start-window-seconds-max-length-breadth-report",
                    "ledger-key-tool-digest-window-start-max-length-breadth-report",
                    "ledger-key-tool-digest-window-seconds-max-length-breadth-report",
                    "ledger-key-state-cost-window-start-window-seconds-max-length-breadth-report",
                    "ledger-key-state-cost-window-start-max-length-breadth-report",
                    "ledger-key-state-cost-window-seconds-max-length-breadth-report",
                    "ledger-key-state-digest-window-start-window-seconds-max-length-breadth-report",
                    "ledger-key-state-digest-window-start-max-length-breadth-report",
                    "ledger-key-state-digest-window-seconds-max-length-breadth-report",
                    "ledger-key-cost-digest-window-start-window-seconds-max-length-breadth-report",
                    "ledger-key-cost-digest-window-start-max-length-breadth-report",
                    "ledger-key-cost-digest-window-seconds-max-length-breadth-report",
                    "ledger-tool-state-cost-window-start-window-seconds-max-length-breadth-report",
                    "ledger-tool-state-cost-window-start-max-length-breadth-report",
                    "ledger-tool-state-cost-window-seconds-max-length-breadth-report",
                        "ledger-key-state-cost-window-start-combined-length-breadth-report",
                        "ledger-key-state-digest-window-start-combined-length-breadth-report",
                        "ledger-key-cost-digest-window-start-combined-length-breadth-report",
                        "ledger-tool-state-cost-window-start-combined-length-breadth-report",
                        "ledger-tool-state-digest-window-start-combined-length-breadth-report",
                        "ledger-tool-cost-digest-window-start-combined-length-breadth-report",
                        "ledger-state-cost-digest-window-start-combined-length-breadth-report",
                        "ledger-key-state-cost-window-seconds-combined-length-breadth-report",
                        "ledger-key-state-digest-window-seconds-combined-length-breadth-report",
                        "ledger-key-cost-digest-window-seconds-combined-length-breadth-report",
                        "ledger-key-tool-state-window-seconds-combined-length-breadth-report",
                        "ledger-key-tool-cost-window-seconds-combined-length-breadth-report",
                        "ledger-key-tool-digest-window-seconds-combined-length-breadth-report",
                        "ledger-tool-state-cost-window-seconds-combined-length-breadth-report",
                        "ledger-tool-state-digest-window-seconds-combined-length-breadth-report",
                        "ledger-tool-cost-digest-window-seconds-combined-length-breadth-report",
                        "ledger-state-cost-digest-window-seconds-combined-length-breadth-report",
                        "ledger-key-tool-state-combined-length-breadth-report",
                        "ledger-key-tool-cost-combined-length-breadth-report",
                        "ledger-key-tool-digest-combined-length-breadth-report",
                        "ledger-key-state-cost-combined-length-breadth-report",
                        "ledger-key-state-digest-combined-length-breadth-report",
                        "ledger-key-cost-digest-combined-length-breadth-report",
                        "ledger-tool-state-cost-combined-length-breadth-report",
                        "ledger-tool-state-digest-combined-length-breadth-report",
                        "ledger-tool-cost-digest-combined-length-breadth-report",
                        "ledger-state-cost-digest-combined-length-breadth-report",
                        "ledger-key-tool-state-cost-combined-length-breadth-report",
                        "ledger-key-tool-state-digest-combined-length-breadth-report",
                        "ledger-key-tool-cost-digest-combined-length-breadth-report",
                        "ledger-key-state-cost-digest-combined-length-breadth-report",
                        "ledger-tool-state-cost-digest-combined-length-breadth-report",
                        "ledger-key-tool-state-cost-digest-combined-length-breadth-report",
                        "ledger-tool-state-cost-digest-max-length-breadth-report",
                        "ledger-key-tool-state-cost-max-length-breadth-report",
                        "ledger-key-tool-state-digest-max-length-breadth-report",
                        "ledger-key-tool-cost-digest-max-length-breadth-report",
                        "ledger-key-state-cost-digest-max-length-breadth-report",
                        "ledger-key-tool-state-cost-digest-max-length-breadth-report",
                        "ledger-key-tool-state-max-length-breadth-report",
                        "ledger-key-tool-cost-max-length-breadth-report",
                        "ledger-key-tool-digest-max-length-breadth-report",
                        "ledger-key-state-cost-max-length-breadth-report",
                        "ledger-key-state-digest-max-length-breadth-report",
                        "ledger-key-cost-digest-max-length-breadth-report",
                        "ledger-tool-state-cost-max-length-breadth-report",
                        "ledger-tool-state-digest-max-length-breadth-report",
                        "ledger-tool-cost-digest-max-length-breadth-report",
                        "ledger-state-cost-digest-max-length-breadth-report",
                        "ledger-key-tool-max-length-breadth-report",
                        "ledger-key-state-max-length-breadth-report",
                        "ledger-key-cost-max-length-breadth-report",
                        "ledger-key-digest-max-length-breadth-report",
                        "ledger-tool-state-max-length-breadth-report",
                        "ledger-tool-cost-max-length-breadth-report",
                        "ledger-tool-digest-max-length-breadth-report",
                        "ledger-state-cost-max-length-breadth-report",
                        "ledger-state-digest-max-length-breadth-report",
                        "ledger-cost-digest-max-length-breadth-report",
                        "ledger-key-max-length-breadth-report",
                        "ledger-tool-max-length-breadth-report",
                        "ledger-state-max-length-breadth-report",
                        "ledger-cost-max-length-breadth-report",
                        "ledger-digest-max-length-breadth-report",
                        "ledger-key-tool-state-cost-digest-window-start-window-seconds-max-length-breadth-report",
                        "ledger-key-tool-state-cost-digest-window-start-max-length-breadth-report",
                        "ledger-key-tool-state-cost-digest-window-seconds-max-length-breadth-report",
                        "ledger-tool-state-cost-digest-window-start-window-seconds-max-length-breadth-report",
                        "ledger-tool-state-cost-digest-window-start-max-length-breadth-report",
                        "ledger-tool-state-cost-digest-window-seconds-max-length-breadth-report",
                        "ledger-key-tool-state-cost-window-start-window-seconds-max-length-breadth-report",
                        "ledger-key-tool-state-cost-window-start-max-length-breadth-report",
                        "ledger-key-tool-state-cost-window-seconds-max-length-breadth-report",
                        "ledger-key-tool-state-digest-window-start-window-seconds-max-length-breadth-report",
                        "ledger-key-tool-state-digest-window-start-max-length-breadth-report",
                        "ledger-key-tool-state-digest-window-seconds-max-length-breadth-report",
                        "ledger-key-tool-cost-digest-window-start-window-seconds-max-length-breadth-report",
                        "ledger-key-tool-cost-digest-window-start-max-length-breadth-report",
                        "ledger-key-tool-cost-digest-window-seconds-max-length-breadth-report",
                        "ledger-key-state-cost-digest-window-start-window-seconds-max-length-breadth-report",
                        "ledger-key-state-cost-digest-window-start-max-length-breadth-report",
                        "ledger-key-state-cost-digest-window-seconds-max-length-breadth-report",
                        "ledger-key-tool-state-window-start-window-seconds-max-length-breadth-report",
                        "ledger-key-tool-state-window-start-max-length-breadth-report",
                        "ledger-key-tool-state-window-seconds-max-length-breadth-report",
                        "ledger-key-tool-cost-window-start-window-seconds-max-length-breadth-report",
                        "ledger-key-tool-cost-window-start-max-length-breadth-report",
                        "ledger-key-tool-cost-window-seconds-max-length-breadth-report",
                        "ledger-key-tool-digest-window-start-window-seconds-max-length-breadth-report",
                        "ledger-key-tool-digest-window-start-max-length-breadth-report",
                        "ledger-key-tool-digest-window-seconds-max-length-breadth-report",
                        "ledger-key-state-cost-window-start-window-seconds-max-length-breadth-report",
                        "ledger-key-state-cost-window-start-max-length-breadth-report",
                        "ledger-key-state-cost-window-seconds-max-length-breadth-report",
                        "ledger-key-state-digest-window-start-window-seconds-max-length-breadth-report",
                        "ledger-key-state-digest-window-start-max-length-breadth-report",
                        "ledger-key-state-digest-window-seconds-max-length-breadth-report",
                        "ledger-key-cost-digest-window-start-window-seconds-max-length-breadth-report",
                        "ledger-key-cost-digest-window-start-max-length-breadth-report",
                        "ledger-key-cost-digest-window-seconds-max-length-breadth-report",
                        "ledger-tool-state-cost-window-start-window-seconds-max-length-breadth-report",
                        "ledger-tool-state-cost-window-start-max-length-breadth-report",
                        "ledger-tool-state-cost-window-seconds-max-length-breadth-report",
                    "ledger-key-state-cost-window-seconds-combined-length-breadth-report",
                    "ledger-key-state-digest-window-seconds-combined-length-breadth-report",
                    "ledger-key-cost-digest-window-seconds-combined-length-breadth-report",
                    "ledger-key-tool-state-window-seconds-combined-length-breadth-report",
                    "ledger-key-tool-cost-window-seconds-combined-length-breadth-report",
                    "ledger-key-tool-digest-window-seconds-combined-length-breadth-report",
                    "ledger-tool-state-cost-window-seconds-combined-length-breadth-report",
                    "ledger-tool-state-digest-window-seconds-combined-length-breadth-report",
                    "ledger-tool-cost-digest-window-seconds-combined-length-breadth-report",
                    "ledger-state-cost-digest-window-seconds-combined-length-breadth-report",
                    "ledger-key-tool-state-combined-length-breadth-report",
                    "ledger-key-tool-cost-combined-length-breadth-report",
                    "ledger-key-tool-digest-combined-length-breadth-report",
                    "ledger-key-state-cost-combined-length-breadth-report",
                    "ledger-key-state-digest-combined-length-breadth-report",
                    "ledger-key-cost-digest-combined-length-breadth-report",
                    "ledger-tool-state-cost-combined-length-breadth-report",
                    "ledger-tool-state-digest-combined-length-breadth-report",
                    "ledger-tool-cost-digest-combined-length-breadth-report",
                    "ledger-state-cost-digest-combined-length-breadth-report",
                    "ledger-key-tool-state-cost-combined-length-breadth-report",
                    "ledger-key-tool-state-digest-combined-length-breadth-report",
                    "ledger-key-tool-cost-digest-combined-length-breadth-report",
                    "ledger-key-state-cost-digest-combined-length-breadth-report",
                    "ledger-tool-state-cost-digest-combined-length-breadth-report",
                    "ledger-key-tool-state-cost-digest-combined-length-breadth-report",
                    "ledger-tool-state-cost-digest-max-length-breadth-report",
                    "ledger-key-tool-state-cost-max-length-breadth-report",
                    "ledger-key-tool-state-digest-max-length-breadth-report",
                    "ledger-key-tool-cost-digest-max-length-breadth-report",
                    "ledger-key-state-cost-digest-max-length-breadth-report",
                    "ledger-key-tool-state-cost-digest-max-length-breadth-report",
                    "ledger-key-tool-state-max-length-breadth-report",
                    "ledger-key-tool-cost-max-length-breadth-report",
                    "ledger-key-tool-digest-max-length-breadth-report",
                    "ledger-key-state-cost-max-length-breadth-report",
                    "ledger-key-state-digest-max-length-breadth-report",
                    "ledger-key-cost-digest-max-length-breadth-report",
                    "ledger-tool-state-cost-max-length-breadth-report",
                    "ledger-tool-state-digest-max-length-breadth-report",
                    "ledger-tool-cost-digest-max-length-breadth-report",
                    "ledger-state-cost-digest-max-length-breadth-report",
                    "ledger-key-tool-max-length-breadth-report",
                    "ledger-key-state-max-length-breadth-report",
                    "ledger-key-cost-max-length-breadth-report",
                    "ledger-key-digest-max-length-breadth-report",
                    "ledger-tool-state-max-length-breadth-report",
                    "ledger-tool-cost-max-length-breadth-report",
                    "ledger-tool-digest-max-length-breadth-report",
                    "ledger-state-cost-max-length-breadth-report",
                    "ledger-state-digest-max-length-breadth-report",
                    "ledger-cost-digest-max-length-breadth-report",
                    "ledger-key-max-length-breadth-report",
                    "ledger-tool-max-length-breadth-report",
                    "ledger-state-max-length-breadth-report",
                    "ledger-cost-max-length-breadth-report",
                    "ledger-digest-max-length-breadth-report",
                    "ledger-key-tool-state-cost-digest-window-start-window-seconds-max-length-breadth-report",
                    "ledger-key-tool-state-cost-digest-window-start-max-length-breadth-report",
                    "ledger-key-tool-state-cost-digest-window-seconds-max-length-breadth-report",
                    "ledger-tool-state-cost-digest-window-start-window-seconds-max-length-breadth-report",
                    "ledger-tool-state-cost-digest-window-start-max-length-breadth-report",
                    "ledger-tool-state-cost-digest-window-seconds-max-length-breadth-report",
                    "ledger-key-tool-state-cost-window-start-window-seconds-max-length-breadth-report",
                    "ledger-key-tool-state-cost-window-start-max-length-breadth-report",
                    "ledger-key-tool-state-cost-window-seconds-max-length-breadth-report",
                    "ledger-key-tool-state-digest-window-start-window-seconds-max-length-breadth-report",
                    "ledger-key-tool-state-digest-window-start-max-length-breadth-report",
                    "ledger-key-tool-state-digest-window-seconds-max-length-breadth-report",
                    "ledger-key-tool-cost-digest-window-start-window-seconds-max-length-breadth-report",
                    "ledger-key-tool-cost-digest-window-start-max-length-breadth-report",
                    "ledger-key-tool-cost-digest-window-seconds-max-length-breadth-report",
                    "ledger-key-state-cost-digest-window-start-window-seconds-max-length-breadth-report",
                    "ledger-key-state-cost-digest-window-start-max-length-breadth-report",
                    "ledger-key-state-cost-digest-window-seconds-max-length-breadth-report",
                    "ledger-key-tool-state-window-start-window-seconds-max-length-breadth-report",
                    "ledger-key-tool-state-window-start-max-length-breadth-report",
                    "ledger-key-tool-state-window-seconds-max-length-breadth-report",
                    "ledger-key-tool-cost-window-start-window-seconds-max-length-breadth-report",
                    "ledger-key-tool-cost-window-start-max-length-breadth-report",
                    "ledger-key-tool-cost-window-seconds-max-length-breadth-report",
                    "ledger-key-tool-digest-window-start-window-seconds-max-length-breadth-report",
                    "ledger-key-tool-digest-window-start-max-length-breadth-report",
                    "ledger-key-tool-digest-window-seconds-max-length-breadth-report",
                    "ledger-key-state-cost-window-start-window-seconds-max-length-breadth-report",
                    "ledger-key-state-cost-window-start-max-length-breadth-report",
                    "ledger-key-state-cost-window-seconds-max-length-breadth-report",
                    "ledger-key-state-digest-window-start-window-seconds-max-length-breadth-report",
                    "ledger-key-state-digest-window-start-max-length-breadth-report",
                    "ledger-key-state-digest-window-seconds-max-length-breadth-report",
                    "ledger-key-cost-digest-window-start-window-seconds-max-length-breadth-report",
                    "ledger-key-cost-digest-window-start-max-length-breadth-report",
                    "ledger-key-cost-digest-window-seconds-max-length-breadth-report",
                    "ledger-tool-state-cost-window-start-window-seconds-max-length-breadth-report",
                    "ledger-tool-state-cost-window-start-max-length-breadth-report",
                    "ledger-tool-state-cost-window-seconds-max-length-breadth-report",
                    "ledger-key-tool-digest-window-start-combined-length-breadth-report",
                        "ledger-key-tool-digest-window-start-combined-length-breadth-report",
                    "ledger-key-tool-cost-window-start-combined-length-breadth-report",
                        "ledger-key-tool-cost-window-start-combined-length-breadth-report",
                        "ledger-tool-state-cost-digest-window-start-combined-length-breadth-report"):
        try:
            if args.command == "capacity-report":
                r = coordination_capacity(
                    args.db,
                    max_free_ratio=args.max_free_ratio)
                emit({"command": "capacity-report",
                      "db": args.db, "ok": r.ok,
                      "page_size": r.page_size,
                      "page_count": r.page_count,
                      "freelist_pages": r.freelist_pages,
                      "allocated_bytes": r.allocated_bytes,
                      "free_bytes": r.free_bytes,
                      "used_bytes": r.used_bytes,
                      "free_ratio": r.free_ratio,
                      "max_free_ratio": r.max_free_ratio,
                      "journal_mode": r.journal_mode,
                      "auto_vacuum": r.auto_vacuum,
                      "encoding": r.encoding,
                      "user_version": r.user_version,
                      "file_bytes": r.file_bytes,
                      "wal_bytes": r.wal_bytes,
                      "shm_bytes": r.shm_bytes,
                      "journal_bytes": r.journal_bytes,
                      "dbstat_available": r.dbstat_available,
                      "other_allocated_bytes":
                          r.other_allocated_bytes,
                      "tables": [
                          {"table": t.table, "rows": t.rows,
                           "allocated_bytes":
                               t.allocated_bytes}
                          for t in r.tables],
                      "snapshot": True})
                return 0 if r.ok else 1
            if args.command == "sizes-report":
                r = coordination_sizes(args.db,
                                       limit=args.limit)
                emit({"command": "sizes-report",
                      "db": args.db, "events": r.events,
                      "payload_bytes": r.payload_bytes,
                      "min_payload_bytes":
                          r.min_payload_bytes,
                      "max_payload_bytes":
                          r.max_payload_bytes,
                      "mean_payload_bytes":
                          r.mean_payload_bytes,
                      "buckets": [
                          {"lower": b.lower,
                           "upper": b.upper,
                           "events": b.events}
                          for b in r.buckets],
                      "topics": [
                          {"topic": t.topic,
                           "events": t.events,
                           "payload_bytes": t.payload_bytes,
                           "max_payload_bytes":
                               t.max_payload_bytes}
                          for t in r.topics],
                      "total_topics": r.total_topics,
                      "truncated": r.truncated,
                      "snapshot": True})
                return 0
            if args.command == "leases-report":
                r = coordination_leases(args.db)
                emit({"command": "leases-report", "db": args.db,
                      "now": r.now, "leases": r.leases,
                      "active": r.active, "expired": r.expired,
                      "released": r.released,
                      "invalid": r.invalid,
                      "distinct_owners": r.distinct_owners,
                      "min_token": r.min_token,
                      "max_token": r.max_token,
                      "invalid_tokens": r.invalid_tokens,
                      "next_expiry_at": r.next_expiry_at,
                      "last_expired_at": r.last_expired_at,
                      "remaining_buckets": [
                          {"label": b.label, "leases": b.leases}
                          for b in r.remaining_buckets],
                      "expired_buckets": [
                          {"label": b.label, "leases": b.leases}
                          for b in r.expired_buckets],
                      "snapshot": True})
                return 0
            if args.command == "windows-report":
                r = coordination_windows(args.db)
                emit({"command": "windows-report", "db": args.db,
                      "now": r.now, "rows": r.rows,
                      "windowed_rows": r.windowed_rows,
                      "lifetime_rows": r.lifetime_rows,
                      "invalid_rows": r.invalid_rows,
                      "legacy": r.legacy,
                      "total_cost": r.total_cost,
                      "invalid_costs": r.invalid_costs,
                      "distinct_window_starts":
                          r.distinct_window_starts,
                      "distinct_window_seconds":
                          r.distinct_window_seconds,
                      "min_window_start": r.min_window_start,
                      "max_window_start": r.max_window_start,
                      "age_buckets": [
                          {"label": b.label, "rows": b.rows,
                           "cost": b.cost}
                          for b in r.age_buckets],
                      "states": [
                          {"state": x.state, "rows": x.rows,
                           "cost": x.cost,
                           "windowed_rows": x.windowed_rows,
                           "lifetime_rows": x.lifetime_rows}
                          for x in r.states],
                      "snapshot": True})
                return 0
            if args.command == "sequence-report":
                r = coordination_sequence(args.db)
                emit({"command": "sequence-report",
                      "db": args.db, "events": r.events,
                      "min_seq": r.min_seq,
                      "max_seq": r.max_seq, "span": r.span,
                      "missing_in_span": r.missing_in_span,
                      "density": r.density,
                      "invalid_seqs": r.invalid_seqs,
                      "tombstones": r.tombstones,
                      "tombstone_min_seq":
                          r.tombstone_min_seq,
                      "tombstone_max_seq":
                          r.tombstone_max_seq,
                      "tombstones_in_span":
                          r.tombstones_in_span,
                      "subscriptions": r.subscriptions,
                      "min_cursor": r.min_cursor,
                      "max_cursor": r.max_cursor,
                      "cursors_before_min":
                          r.cursors_before_min,
                      "cursors_within": r.cursors_within,
                      "cursors_at_or_after_max":
                          r.cursors_at_or_after_max,
                      "invalid_cursors": r.invalid_cursors,
                      "snapshot": True})
                return 0
            if args.command == "delivery-states-report":
                r = coordination_delivery_states(args.db)
                emit({"command": "delivery-states-report",
                      "db": args.db,
                      "deliveries": r.deliveries,
                      "pending": r.pending, "acked": r.acked,
                      "dead": r.dead,
                      "acked_and_dead": r.acked_and_dead,
                      "invalid": r.invalid,
                      "requeued": r.requeued,
                      "requeued_pending": r.requeued_pending,
                      "requeued_acked": r.requeued_acked,
                      "requeued_dead": r.requeued_dead,
                      "legacy": r.legacy, "snapshot": True})
                return 0
            if args.command == "tombstones-report":
                r = coordination_tombstones(args.db)
                emit({"command": "tombstones-report",
                      "db": args.db,
                      "outbox_tombstones": r.outbox_tombstones,
                      "subscription_tombstones":
                          r.subscription_tombstones,
                      "ledger_tombstones": r.ledger_tombstones,
                      "event_overlaps": r.event_overlaps,
                      "event_topic_mismatches":
                          r.event_topic_mismatches,
                      "event_digest_mismatches":
                          r.event_digest_mismatches,
                      "event_seq_mismatches":
                          r.event_seq_mismatches,
                      "subscription_overlaps":
                          r.subscription_overlaps,
                      "subscription_cursor_mismatches":
                          r.subscription_cursor_mismatches,
                      "ledger_overlaps": r.ledger_overlaps,
                      "ledger_digest_mismatches":
                          r.ledger_digest_mismatches,
                      "invalid_digests": r.invalid_digests,
                      "invalid_values": r.invalid_values,
                      "snapshot": True})
                return 0
            if args.command == "ledger-audit-report":
                r = coordination_ledger_audit(args.db)
                emit({"command": "ledger-audit-report",
                      "db": args.db, "rows": r.rows,
                      "reserved": r.reserved,
                      "settled": r.settled,
                      "released": r.released,
                      "unknown": r.unknown,
                      "unknown_states": r.unknown_states,
                      "invalid_costs": r.invalid_costs,
                      "invalid_digests": r.invalid_digests,
                      "invalid_windows": r.invalid_windows,
                      "legacy": r.legacy, "snapshot": True})
                return 0
            if args.command == "subscriptions-audit-report":
                r = coordination_subscription_audit(args.db)
                emit({"command": "subscriptions-audit-report",
                      "db": args.db,
                      "subscriptions": r.subscriptions,
                      "invalid_names": r.invalid_names,
                      "invalid_cursors": r.invalid_cursors,
                      "zero_cursors": r.zero_cursors,
                      "positive_cursors": r.positive_cursors,
                      "min_cursor": r.min_cursor,
                      "max_cursor": r.max_cursor,
                      "distinct_cursors": r.distinct_cursors,
                      "shared_cursor_groups":
                          r.shared_cursor_groups,
                      "subscriptions_sharing_cursor":
                          r.subscriptions_sharing_cursor,
                      "snapshot": True})
                return 0
            if args.command == "outbox-audit-report":
                r = coordination_outbox_audit(args.db)
                emit({"command": "outbox-audit-report",
                      "db": args.db, "events": r.events,
                      "invalid_event_ids":
                          r.invalid_event_ids,
                      "invalid_topics": r.invalid_topics,
                      "invalid_seqs": r.invalid_seqs,
                      "invalid_digests": r.invalid_digests,
                      "invalid_payloads": r.invalid_payloads,
                      "digest_mismatches":
                          r.digest_mismatches,
                      "distinct_topics": r.distinct_topics,
                      "snapshot": True})
                return 0
            if args.command == "leases-audit-report":
                r = coordination_lease_audit(args.db)
                emit({"command": "leases-audit-report",
                      "db": args.db, "leases": r.leases,
                      "owned": r.owned,
                      "ownerless": r.ownerless,
                      "invalid_resources":
                          r.invalid_resources,
                      "invalid_owners": r.invalid_owners,
                      "invalid_tokens": r.invalid_tokens,
                      "distinct_tokens": r.distinct_tokens,
                      "shared_token_groups":
                          r.shared_token_groups,
                      "leases_sharing_token":
                          r.leases_sharing_token,
                      "invalid_expiries": r.invalid_expiries,
                      "owned_without_expiry":
                          r.owned_without_expiry,
                      "snapshot": True})
                return 0
            if args.command == "cursor-consistency-report":
                r = coordination_cursor_consistency(args.db)
                emit({"command": "cursor-consistency-report",
                      "db": args.db,
                      "subscriptions": r.subscriptions,
                      "deliveries": r.deliveries,
                      "acked_at_or_below_cursor":
                          r.acked_at_or_below_cursor,
                      "pending_at_or_below_cursor":
                          r.pending_at_or_below_cursor,
                      "requeued_at_or_below_cursor":
                          r.requeued_at_or_below_cursor,
                      "dead_at_or_below_cursor":
                          r.dead_at_or_below_cursor,
                      "acked_beyond_cursor":
                          r.acked_beyond_cursor,
                      "unknown_subscription":
                          r.unknown_subscription,
                      "skipped_subscriptions":
                          r.skipped_subscriptions,
                      "skipped_deliveries":
                          r.skipped_deliveries,
                      "snapshot": True})
                return 0
            if args.command == "deliveries-audit-report":
                r = coordination_delivery_audit(args.db)
                emit({"command": "deliveries-audit-report",
                      "db": args.db,
                      "deliveries": r.deliveries,
                      "invalid_subs": r.invalid_subs,
                      "invalid_seqs": r.invalid_seqs,
                      "distinct_subs": r.distinct_subs,
                      "distinct_seqs": r.distinct_seqs,
                      "shared_seq_groups":
                          r.shared_seq_groups,
                      "deliveries_sharing_seq":
                          r.deliveries_sharing_seq,
                      "duplicate_pair_groups":
                          r.duplicate_pair_groups,
                      "duplicate_pair_rows":
                          r.duplicate_pair_rows,
                      "snapshot": True})
                return 0
            if args.command == "tombstones-audit-report":
                r = coordination_tombstone_audit(args.db)
                emit({"command": "tombstones-audit-report",
                      "db": args.db,
                      "outbox_tombstones":
                          r.outbox_tombstones,
                      "invalid_event_ids":
                          r.invalid_event_ids,
                      "invalid_topics": r.invalid_topics,
                      "invalid_seqs": r.invalid_seqs,
                      "distinct_event_ids":
                          r.distinct_event_ids,
                      "subscription_tombstones":
                          r.subscription_tombstones,
                      "invalid_names": r.invalid_names,
                      "invalid_cursors": r.invalid_cursors,
                      "distinct_names": r.distinct_names,
                      "ledger_tombstones":
                          r.ledger_tombstones,
                      "invalid_keys": r.invalid_keys,
                      "distinct_keys": r.distinct_keys,
                      "snapshot": True})
                return 0
            if args.command == "event-delivery-consistency-report":
                r = coordination_event_delivery_consistency(args.db)
                emit({"command": "event-delivery-consistency-report",
                      "db": args.db,
                      "deliveries": r.deliveries,
                      "events": r.events,
                      "present": r.present,
                      "missing_event_pending": r.missing_event_pending,
                      "missing_event_acked": r.missing_event_acked,
                      "missing_event_dead": r.missing_event_dead,
                      "missing_event_requeued":
                          r.missing_event_requeued,
                      "seq_beyond_max_event": r.seq_beyond_max_event,
                      "skipped_deliveries": r.skipped_deliveries,
                      "skipped_events": r.skipped_events,
                      "snapshot": True})
                return 0
            if args.command == "topic-coverage-report":
                r = coordination_topic_coverage_consistency(args.db)
                emit({"command": "topic-coverage-report",
                      "db": args.db,
                      "subscriptions": r.subscriptions,
                      "events": r.events,
                      "topics": r.topics,
                      "topics_with_subscribers":
                          r.topics_with_subscribers,
                      "topics_without_subscribers":
                          r.topics_without_subscribers,
                      "subscriptions_with_no_topics":
                          r.subscriptions_with_no_topics,
                      "subscription_topic_pairs":
                          r.subscription_topic_pairs,
                      "cursor_beyond_topic_max":
                          r.cursor_beyond_topic_max,
                      "cursor_at_topic_max": r.cursor_at_topic_max,
                      "cursor_behind_topic_max":
                          r.cursor_behind_topic_max,
                      "topics_passed_by_all_subscriptions":
                          r.topics_passed_by_all_subscriptions,
                      "skipped_subscriptions": r.skipped_subscriptions,
                      "skipped_events": r.skipped_events,
                      "snapshot": True})
                return 0
            if args.command == "lease-ledger-consistency-report":
                r = coordination_lease_ledger_consistency(args.db)
                emit({"command": "lease-ledger-consistency-report",
                      "db": args.db,
                      "leases": r.leases,
                      "ledger_rows": r.ledger_rows,
                      "distinct_lease_resources":
                          r.distinct_lease_resources,
                      "distinct_ledger_tools": r.distinct_ledger_tools,
                      "shared_names": r.shared_names,
                      "lease_only_names": r.lease_only_names,
                      "ledger_only_names": r.ledger_only_names,
                      "owned_leases": r.owned_leases,
                      "ownerless_leases": r.ownerless_leases,
                      "owned_leases_with_shared_name":
                          r.owned_leases_with_shared_name,
                      "owned_leases_with_lease_only_name":
                          r.owned_leases_with_lease_only_name,
                      "ledger_rows_on_shared_tools":
                          r.ledger_rows_on_shared_tools,
                      "ledger_rows_on_ledger_only_tools":
                          r.ledger_rows_on_ledger_only_tools,
                      "shared_tool_reserved": r.shared_tool_reserved,
                      "shared_tool_settled": r.shared_tool_settled,
                      "shared_tool_released": r.shared_tool_released,
                      "shared_tool_unknown": r.shared_tool_unknown,
                      "ledger_only_tool_reserved":
                          r.ledger_only_tool_reserved,
                      "ledger_only_tool_settled":
                          r.ledger_only_tool_settled,
                      "ledger_only_tool_released":
                          r.ledger_only_tool_released,
                      "ledger_only_tool_unknown":
                          r.ledger_only_tool_unknown,
                      "skipped_leases": r.skipped_leases,
                      "skipped_ledger_rows": r.skipped_ledger_rows,
                      "snapshot": True})
                return 0
            if args.command == "attempts-state-report":
                r = coordination_attempts_state(args.db)
                emit({"command": "attempts-state-report",
                      "db": args.db,
                      "deliveries": r.deliveries,
                      "pending_zero_attempts":
                          r.pending_zero_attempts,
                      "pending_positive_attempts":
                          r.pending_positive_attempts,
                      "acked_zero_attempts":
                          r.acked_zero_attempts,
                      "acked_positive_attempts":
                          r.acked_positive_attempts,
                      "dead_zero_attempts": r.dead_zero_attempts,
                      "dead_positive_attempts":
                          r.dead_positive_attempts,
                      "acked_and_dead_zero_attempts":
                          r.acked_and_dead_zero_attempts,
                      "acked_and_dead_positive_attempts":
                          r.acked_and_dead_positive_attempts,
                      "requeued_zero_attempts":
                          r.requeued_zero_attempts,
                      "requeued_positive_attempts":
                          r.requeued_positive_attempts,
                      "max_attempts_pending":
                          r.max_attempts_pending,
                      "max_attempts_acked": r.max_attempts_acked,
                      "max_attempts_dead": r.max_attempts_dead,
                      "skipped_deliveries": r.skipped_deliveries,
                      "legacy": r.legacy,
                      "snapshot": True})
                return 0
            if args.command == "ledger-window-state-report":
                r = coordination_ledger_window_state(args.db)
                emit({"command": "ledger-window-state-report",
                      "db": args.db,
                      "ledger_rows": r.ledger_rows,
                      "lifetime_reserved": r.lifetime_reserved,
                      "lifetime_settled": r.lifetime_settled,
                      "lifetime_released": r.lifetime_released,
                      "lifetime_unknown": r.lifetime_unknown,
                      "windowed_reserved": r.windowed_reserved,
                      "windowed_settled": r.windowed_settled,
                      "windowed_released": r.windowed_released,
                      "windowed_unknown": r.windowed_unknown,
                      "invalid_window_rows":
                          r.invalid_window_rows,
                      "unknown_state_rows": r.unknown_state_rows,
                      "skipped_ledger_rows":
                          r.skipped_ledger_rows,
                      "legacy": r.legacy,
                      "snapshot": True})
                return 0
            if args.command == "event-digest-groups-report":
                r = coordination_event_digest_groups(args.db)
                emit({"command": "event-digest-groups-report",
                      "db": args.db,
                      "events": r.events,
                      "distinct_digests": r.distinct_digests,
                      "singleton_groups": r.singleton_groups,
                      "duplicate_groups": r.duplicate_groups,
                      "events_in_duplicate_groups":
                          r.events_in_duplicate_groups,
                      "excess_duplicate_events":
                          r.excess_duplicate_events,
                      "duplicate_groups_single_topic":
                          r.duplicate_groups_single_topic,
                      "duplicate_groups_multi_topic":
                          r.duplicate_groups_multi_topic,
                      "max_group_size": r.max_group_size,
                      "skipped_events": r.skipped_events,
                      "snapshot": True})
                return 0
            if args.command == "ledger-cost-state-report":
                r = coordination_ledger_cost_state(args.db)
                emit({"command": "ledger-cost-state-report",
                      "db": args.db,
                      "ledger_rows": r.ledger_rows,
                      "zero_reserved": r.zero_reserved,
                      "zero_settled": r.zero_settled,
                      "zero_released": r.zero_released,
                      "zero_unknown": r.zero_unknown,
                      "positive_reserved": r.positive_reserved,
                      "positive_settled": r.positive_settled,
                      "positive_released": r.positive_released,
                      "positive_unknown": r.positive_unknown,
                      "cost_reserved": r.cost_reserved,
                      "cost_settled": r.cost_settled,
                      "cost_released": r.cost_released,
                      "cost_unknown": r.cost_unknown,
                      "max_cost_reserved": r.max_cost_reserved,
                      "max_cost_settled": r.max_cost_settled,
                      "max_cost_released": r.max_cost_released,
                      "max_cost_unknown": r.max_cost_unknown,
                      "invalid_cost_rows": r.invalid_cost_rows,
                      "unknown_state_rows": r.unknown_state_rows,
                      "skipped_ledger_rows":
                          r.skipped_ledger_rows,
                      "snapshot": True})
                return 0
            if args.command == "subscription-breadth-report":
                r = coordination_subscription_delivery_breadth(
                    args.db)
                emit({"command": "subscription-breadth-report",
                      "db": args.db,
                      "subscriptions": r.subscriptions,
                      "valid_subscriptions":
                          r.valid_subscriptions,
                      "skipped_subscriptions":
                          r.skipped_subscriptions,
                      "duplicate_subscription_rows":
                          r.duplicate_subscription_rows,
                      "deliveries": r.deliveries,
                      "joined_deliveries": r.joined_deliveries,
                      "unknown_subscription_deliveries":
                          r.unknown_subscription_deliveries,
                      "skipped_deliveries": r.skipped_deliveries,
                      "subscriptions_with_deliveries":
                          r.subscriptions_with_deliveries,
                      "subscriptions_without_deliveries":
                          r.subscriptions_without_deliveries,
                      "subscriptions_with_pending":
                          r.subscriptions_with_pending,
                      "subscriptions_with_acked":
                          r.subscriptions_with_acked,
                      "subscriptions_with_dead":
                          r.subscriptions_with_dead,
                      "subscriptions_with_acked_and_dead":
                          r.subscriptions_with_acked_and_dead,
                      "subscriptions_with_requeued":
                          r.subscriptions_with_requeued,
                      "max_deliveries_per_subscription":
                          r.max_deliveries_per_subscription,
                      "max_pending_per_subscription":
                          r.max_pending_per_subscription,
                      "legacy": r.legacy,
                      "snapshot": True})
                return 0
            if args.command == "lease-state-token-report":
                r = coordination_lease_state_token(args.db)
                emit({"command": "lease-state-token-report",
                      "db": args.db, "now": r.now,
                      "leases": r.leases,
                      "active_valid_token":
                          r.active_valid_token,
                      "active_invalid_token":
                          r.active_invalid_token,
                      "expired_valid_token":
                          r.expired_valid_token,
                      "expired_invalid_token":
                          r.expired_invalid_token,
                      "released_valid_token":
                          r.released_valid_token,
                      "released_invalid_token":
                          r.released_invalid_token,
                      "invalid_expiry_valid_token":
                          r.invalid_expiry_valid_token,
                      "invalid_expiry_invalid_token":
                          r.invalid_expiry_invalid_token,
                      "snapshot": True})
                return 0
            if args.command == "ledger-tool-breadth-report":
                r = coordination_ledger_tool_breadth(args.db)
                emit({"command": "ledger-tool-breadth-report",
                      "db": args.db,
                      "ledger_rows": r.ledger_rows,
                      "joined_rows": r.joined_rows,
                      "distinct_tools": r.distinct_tools,
                      "singleton_tools": r.singleton_tools,
                      "multi_row_tools": r.multi_row_tools,
                      "rows_in_multi_row_tools":
                          r.rows_in_multi_row_tools,
                      "max_rows_per_tool": r.max_rows_per_tool,
                      "tools_with_reserved":
                          r.tools_with_reserved,
                      "tools_with_settled":
                          r.tools_with_settled,
                      "tools_with_released":
                          r.tools_with_released,
                      "tools_with_unknown":
                          r.tools_with_unknown,
                      "tools_with_multiple_states":
                          r.tools_with_multiple_states,
                      "unknown_state_rows":
                          r.unknown_state_rows,
                      "skipped_ledger_rows":
                          r.skipped_ledger_rows,
                      "snapshot": True})
                return 0
            if args.command == "delivery-seq-breadth-report":
                r = coordination_delivery_seq_breadth(args.db)
                emit({"command": "delivery-seq-breadth-report",
                      "db": args.db,
                      "subscriptions": r.subscriptions,
                      "valid_subscriptions":
                          r.valid_subscriptions,
                      "skipped_subscriptions":
                          r.skipped_subscriptions,
                      "duplicate_subscription_rows":
                          r.duplicate_subscription_rows,
                      "deliveries": r.deliveries,
                      "joined_deliveries": r.joined_deliveries,
                      "unknown_subscription_deliveries":
                          r.unknown_subscription_deliveries,
                      "skipped_deliveries":
                          r.skipped_deliveries,
                      "distinct_seqs": r.distinct_seqs,
                      "singleton_seqs": r.singleton_seqs,
                      "multi_delivery_seqs":
                          r.multi_delivery_seqs,
                      "deliveries_in_multi_delivery_seqs":
                          r.deliveries_in_multi_delivery_seqs,
                      "max_deliveries_per_seq":
                          r.max_deliveries_per_seq,
                      "max_pending_per_seq":
                          r.max_pending_per_seq,
                      "seqs_with_pending":
                          r.seqs_with_pending,
                      "seqs_with_acked": r.seqs_with_acked,
                      "seqs_with_dead": r.seqs_with_dead,
                      "seqs_with_acked_and_dead":
                          r.seqs_with_acked_and_dead,
                      "seqs_with_requeued":
                          r.seqs_with_requeued,
                      "legacy": r.legacy,
                      "snapshot": True})
                return 0
            if args.command == "lease-owner-breadth-report":
                r = coordination_lease_owner_breadth(args.db)
                emit({"command": "lease-owner-breadth-report",
                      "db": args.db, "now": r.now,
                      "leases": r.leases,
                      "owned_leases": r.owned_leases,
                      "released_leases": r.released_leases,
                      "invalid_owner_leases":
                          r.invalid_owner_leases,
                      "distinct_owners": r.distinct_owners,
                      "singleton_owners": r.singleton_owners,
                      "multi_lease_owners":
                          r.multi_lease_owners,
                      "leases_in_multi_lease_owners":
                          r.leases_in_multi_lease_owners,
                      "max_leases_per_owner":
                          r.max_leases_per_owner,
                      "owners_with_active":
                          r.owners_with_active,
                      "owners_with_expired":
                          r.owners_with_expired,
                      "owners_with_invalid_expiry":
                          r.owners_with_invalid_expiry,
                      "owners_with_multiple_states":
                          r.owners_with_multiple_states,
                      "snapshot": True})
                return 0
            if args.command == "outbox-topic-breadth-report":
                r = coordination_outbox_topic_breadth(args.db)
                emit({"command": "outbox-topic-breadth-report",
                      "db": args.db,
                      "events": r.events,
                      "joined_events": r.joined_events,
                      "invalid_topic_events":
                          r.invalid_topic_events,
                      "distinct_topics": r.distinct_topics,
                      "singleton_topics": r.singleton_topics,
                      "multi_event_topics":
                          r.multi_event_topics,
                      "events_in_multi_event_topics":
                          r.events_in_multi_event_topics,
                      "max_events_per_topic":
                          r.max_events_per_topic,
                      "snapshot": True})
                return 0
            if args.command == \
                    "subscription-cursor-breadth-report":
                r = coordination_subscription_cursor_breadth(
                    args.db)
                emit({"command":
                          "subscription-cursor-breadth-report",
                      "db": args.db,
                      "subscriptions": r.subscriptions,
                      "valid_subscriptions":
                          r.valid_subscriptions,
                      "invalid_name_subscriptions":
                          r.invalid_name_subscriptions,
                      "invalid_cursor_subscriptions":
                          r.invalid_cursor_subscriptions,
                      "duplicate_subscription_rows":
                          r.duplicate_subscription_rows,
                      "distinct_cursors": r.distinct_cursors,
                      "singleton_cursors":
                          r.singleton_cursors,
                      "multi_subscription_cursors":
                          r.multi_subscription_cursors,
                      "subscriptions_in_multi_subscription_"
                      "cursors":
                          r.subscriptions_in_multi_subscription_cursors,
                      "max_subscriptions_per_cursor":
                          r.max_subscriptions_per_cursor,
                      "zero_cursor_subscriptions":
                          r.zero_cursor_subscriptions,
                      "snapshot": True})
                return 0
            if args.command == "tombstone-breadth-report":
                r = coordination_tombstone_breadth(args.db)
                emit({"command": "tombstone-breadth-report",
                      "db": args.db,
                      "outbox_tombstones":
                          r.outbox_tombstones,
                      "invalid_outbox_identities":
                          r.invalid_outbox_identities,
                      "distinct_outbox_identities":
                          r.distinct_outbox_identities,
                      "subscription_tombstones":
                          r.subscription_tombstones,
                      "invalid_subscription_identities":
                          r.invalid_subscription_identities,
                      "distinct_subscription_identities":
                          r.distinct_subscription_identities,
                      "ledger_tombstones":
                          r.ledger_tombstones,
                      "invalid_ledger_identities":
                          r.invalid_ledger_identities,
                      "distinct_ledger_identities":
                          r.distinct_ledger_identities,
                      "tombstones": r.tombstones,
                      "valid_identity_rows":
                          r.valid_identity_rows,
                      "invalid_identity_rows":
                          r.invalid_identity_rows,
                      "duplicate_identity_rows":
                          r.duplicate_identity_rows,
                      "distinct_identities":
                          r.distinct_identities,
                      "identities_in_one_table":
                          r.identities_in_one_table,
                      "identities_in_two_tables":
                          r.identities_in_two_tables,
                      "identities_in_three_tables":
                          r.identities_in_three_tables,
                      "identity_table_memberships":
                          r.identity_table_memberships,
                      "snapshot": True})
                return 0
            if args.command == \
                    "delivery-attempts-breadth-report":
                r = coordination_delivery_attempts_breadth(
                    args.db)
                emit({"command":
                          "delivery-attempts-breadth-report",
                      "db": args.db,
                      "deliveries": r.deliveries,
                      "joined_deliveries": r.joined_deliveries,
                      "skipped_deliveries":
                          r.skipped_deliveries,
                      "distinct_attempt_values":
                          r.distinct_attempt_values,
                      "singleton_attempt_values":
                          r.singleton_attempt_values,
                      "multi_delivery_attempt_values":
                          r.multi_delivery_attempt_values,
                      "deliveries_in_multi_delivery_"
                      "attempt_values":
                          r.deliveries_in_multi_delivery_attempt_values,
                      "max_deliveries_per_attempt_value":
                          r.max_deliveries_per_attempt_value,
                      "zero_attempt_deliveries":
                          r.zero_attempt_deliveries,
                      "values_with_pending":
                          r.values_with_pending,
                      "values_with_acked": r.values_with_acked,
                      "values_with_dead": r.values_with_dead,
                      "values_with_acked_and_dead":
                          r.values_with_acked_and_dead,
                      "values_with_requeued":
                          r.values_with_requeued,
                      "values_with_multiple_states":
                          r.values_with_multiple_states,
                      "legacy": r.legacy, "snapshot": True})
                return 0
            if args.command == "ledger-cost-breadth-report":
                r = coordination_ledger_cost_breadth(args.db)
                emit({"command": "ledger-cost-breadth-report",
                      "db": args.db,
                      "ledger_rows": r.ledger_rows,
                      "joined_rows": r.joined_rows,
                      "skipped_ledger_rows":
                          r.skipped_ledger_rows,
                      "unknown_state_rows":
                          r.unknown_state_rows,
                      "invalid_cost_rows": r.invalid_cost_rows,
                      "distinct_costs": r.distinct_costs,
                      "singleton_costs": r.singleton_costs,
                      "multi_row_costs": r.multi_row_costs,
                      "rows_in_multi_row_costs":
                          r.rows_in_multi_row_costs,
                      "max_rows_per_cost":
                          r.max_rows_per_cost,
                      "zero_cost_rows": r.zero_cost_rows,
                      "costs_with_reserved":
                          r.costs_with_reserved,
                      "costs_with_settled":
                          r.costs_with_settled,
                      "costs_with_released":
                          r.costs_with_released,
                      "costs_with_unknown":
                          r.costs_with_unknown,
                      "costs_with_multiple_states":
                          r.costs_with_multiple_states,
                      "snapshot": True})
                return 0
            if args.command == "lease-token-breadth-report":
                r = coordination_lease_token_breadth(args.db)
                emit({"command": "lease-token-breadth-report",
                      "db": args.db,
                      "leases": r.leases,
                      "joined_leases": r.joined_leases,
                      "invalid_token_leases":
                          r.invalid_token_leases,
                      "distinct_tokens": r.distinct_tokens,
                      "singleton_tokens": r.singleton_tokens,
                      "multi_lease_tokens":
                          r.multi_lease_tokens,
                      "leases_in_multi_lease_tokens":
                          r.leases_in_multi_lease_tokens,
                      "max_leases_per_token":
                          r.max_leases_per_token,
                      "tokens_with_owned":
                          r.tokens_with_owned,
                      "tokens_with_released":
                          r.tokens_with_released,
                      "tokens_with_invalid_owner":
                          r.tokens_with_invalid_owner,
                      "tokens_with_multiple_owner_states":
                          r.tokens_with_multiple_owner_states,
                      "snapshot": True})
                return 0
            if args.command in (
                    "delivery-flag-breadth-report",
                    "ledger-window-breadth-report",
                    "outbox-payload-breadth-report",
                    "lease-expiry-breadth-report",
                    "ledger-window-start-breadth-report",
                    "outbox-topic-length-breadth-report",
                    "lease-resource-length-breadth-report",
                    "ledger-key-length-breadth-report",
                    "subscription-name-length-breadth-report",
                    "lease-owner-length-breadth-report",
                    "ledger-tool-length-breadth-report",
                    "delivery-sub-length-breadth-report",
                        "outbox-event-id-length-breadth-report",
                        "ledger-digest-length-breadth-report",
                        "subscription-tombstone-name-length-breadth-report",
                        "outbox-tombstone-event-id-length-breadth-report",
                        "ledger-tombstone-key-length-breadth-report",
                        "delivery-seq-digit-length-breadth-report",
                        "outbox-tombstone-topic-length-breadth-report",
                        "ledger-tombstone-digest-length-breadth-report",
                        "lease-token-digit-length-breadth-report",
                        "subscription-tombstone-cursor-digit-length-breadth-report",
                        "outbox-tombstone-seq-digit-length-breadth-report",
                        "outbox-tombstone-digest-length-breadth-report",
                        "subscription-cursor-digit-length-breadth-report",
                        "outbox-seq-digit-length-breadth-report",
                        "ledger-cost-digit-length-breadth-report",
                        "delivery-attempts-digit-length-breadth-report",
                        "outbox-digest-length-breadth-report",
                        "ledger-state-length-breadth-report",
                        "lease-expiry-digit-length-breadth-report",
                        "ledger-window-seconds-digit-length-breadth-report",
                        "outbox-payload-length-digit-length-breadth-report",
                        "ledger-window-start-digit-length-breadth-report",
                        "outbox-id-topic-combined-length-breadth-report",
                        "ledger-key-tool-combined-length-breadth-report",
                        "outbox-tombstone-id-topic-combined-length-breadth-report",
                        "lease-resource-owner-combined-length-breadth-report",
                        "delivery-sub-seq-combined-length-breadth-report",
                        "lease-resource-token-combined-length-breadth-report",
                        "ledger-key-cost-combined-length-breadth-report",
                        "outbox-tombstone-topic-seq-combined-length-breadth-report",
                        "lease-owner-token-combined-length-breadth-report",
                        "ledger-tool-cost-combined-length-breadth-report",
                        "outbox-topic-seq-combined-length-breadth-report",
                        "subscription-name-cursor-combined-length-breadth-report",
                        "delivery-sub-attempts-combined-length-breadth-report",
                        "outbox-id-seq-combined-length-breadth-report",
                        "lease-owner-expiry-combined-length-breadth-report",
                        "ledger-state-cost-combined-length-breadth-report",
                        "outbox-tombstone-id-seq-combined-length-breadth-report",
                        "lease-resource-expiry-combined-length-breadth-report",
                        "ledger-key-state-combined-length-breadth-report",
                        "subscription-tombstone-name-cursor-combined-length-breadth-report",
                        "lease-token-expiry-combined-length-breadth-report",
                        "ledger-tool-state-combined-length-breadth-report",
                        "delivery-seq-attempts-combined-length-breadth-report",
                        "ledger-key-digest-combined-length-breadth-report",
                        "outbox-topic-payload-length-digit-combined-length-breadth-report",
                        "outbox-tombstone-topic-digest-combined-length-breadth-report",
                        "ledger-tool-digest-combined-length-breadth-report",
                        "outbox-event-id-digest-combined-length-breadth-report",
                        "ledger-tombstone-key-digest-combined-length-breadth-report",
                        "ledger-state-digest-combined-length-breadth-report",
                        "outbox-topic-digest-combined-length-breadth-report",
                        "outbox-tombstone-event-id-digest-combined-length-breadth-report",
                        "ledger-cost-digest-combined-length-breadth-report",
                        "outbox-seq-digest-combined-length-breadth-report",
                        "outbox-tombstone-seq-digest-combined-length-breadth-report",
                        "ledger-cost-window-seconds-combined-length-breadth-report",
                        "outbox-seq-payload-length-digit-combined-length-breadth-report",
                        "outbox-event-id-payload-length-digit-combined-length-breadth-report",
                        "ledger-window-start-window-seconds-combined-length-breadth-report",
                        "outbox-digest-payload-length-digit-combined-length-breadth-report",
                        "ledger-tool-window-seconds-combined-length-breadth-report",
                        "ledger-key-window-seconds-combined-length-breadth-report",
                        "ledger-state-window-seconds-combined-length-breadth-report",
                        "ledger-digest-window-seconds-combined-length-breadth-report",
                        "ledger-key-window-start-combined-length-breadth-report",
                        "ledger-tool-window-start-combined-length-breadth-report",
                        "ledger-digest-window-start-combined-length-breadth-report",
                        "ledger-state-window-start-combined-length-breadth-report",
                        "ledger-cost-window-start-combined-length-breadth-report",
                        "ledger-key-tool-window-start-combined-length-breadth-report",
                        "ledger-key-state-window-start-combined-length-breadth-report",
                        "ledger-tool-state-window-start-combined-length-breadth-report",
                        "ledger-key-cost-window-start-combined-length-breadth-report",
                        "ledger-tool-cost-window-start-combined-length-breadth-report",
                        "ledger-state-cost-window-start-combined-length-breadth-report",
                        "ledger-key-digest-window-start-combined-length-breadth-report",
                        "ledger-tool-digest-window-start-combined-length-breadth-report",
                        "ledger-state-digest-window-start-combined-length-breadth-report",
                        "ledger-cost-digest-window-start-combined-length-breadth-report",
                        "ledger-key-tool-window-seconds-combined-length-breadth-report",
                        "ledger-key-state-window-seconds-combined-length-breadth-report",
                        "ledger-tool-state-window-seconds-combined-length-breadth-report",
                        "ledger-key-cost-window-seconds-combined-length-breadth-report",
                        "ledger-tool-cost-window-seconds-combined-length-breadth-report",
                        "ledger-state-cost-window-seconds-combined-length-breadth-report",
                        "ledger-key-digest-window-seconds-combined-length-breadth-report",
                        "ledger-tool-digest-window-seconds-combined-length-breadth-report",
                        "ledger-state-digest-window-seconds-combined-length-breadth-report",
                        "ledger-cost-digest-window-seconds-combined-length-breadth-report",
                        "ledger-key-window-start-window-seconds-combined-length-breadth-report",
                        "ledger-tool-window-start-window-seconds-combined-length-breadth-report",
                        "ledger-state-window-start-window-seconds-combined-length-breadth-report",
                        "ledger-cost-window-start-window-seconds-combined-length-breadth-report",
                        "ledger-digest-window-start-window-seconds-combined-length-breadth-report",
                        "ledger-key-tool-window-start-window-seconds-combined-length-breadth-report",
                        "ledger-key-state-window-start-window-seconds-combined-length-breadth-report",
                        "ledger-tool-state-window-start-window-seconds-combined-length-breadth-report",
                        "ledger-key-cost-window-start-window-seconds-combined-length-breadth-report",
                        "ledger-tool-cost-window-start-window-seconds-combined-length-breadth-report",
                        "ledger-state-cost-window-start-window-seconds-combined-length-breadth-report",
                        "ledger-key-digest-window-start-window-seconds-combined-length-breadth-report",
                        "ledger-tool-digest-window-start-window-seconds-combined-length-breadth-report",
                        "ledger-state-digest-window-start-window-seconds-combined-length-breadth-report",
                        "ledger-cost-digest-window-start-window-seconds-combined-length-breadth-report",
                        "ledger-key-tool-state-window-start-window-seconds-combined-length-breadth-report",
                        "ledger-key-tool-cost-window-start-window-seconds-combined-length-breadth-report",
                        "ledger-key-tool-digest-window-start-window-seconds-combined-length-breadth-report",
                        "ledger-key-state-cost-window-start-window-seconds-combined-length-breadth-report",
                        "ledger-key-state-digest-window-start-window-seconds-combined-length-breadth-report",
                        "ledger-key-cost-digest-window-start-window-seconds-combined-length-breadth-report",
                        "ledger-tool-state-cost-window-start-window-seconds-combined-length-breadth-report",
                        "ledger-tool-state-digest-window-start-window-seconds-combined-length-breadth-report",
                        "ledger-key-tool-state-cost-window-start-window-seconds-combined-length-breadth-report",
                        "ledger-state-cost-digest-window-start-window-seconds-combined-length-breadth-report",
                        "ledger-tool-cost-digest-window-start-window-seconds-combined-length-breadth-report",
                        "ledger-key-tool-state-digest-window-start-window-seconds-combined-length-breadth-report",
                        "ledger-key-tool-cost-digest-window-start-window-seconds-combined-length-breadth-report",
                        "ledger-key-state-cost-digest-window-start-window-seconds-combined-length-breadth-report",
                        "ledger-tool-state-cost-digest-window-start-window-seconds-combined-length-breadth-report",
                        "ledger-key-tool-state-cost-digest-window-start-window-seconds-combined-length-breadth-report",
                        "ledger-key-tool-state-cost-digest-window-start-combined-length-breadth-report",
                        "ledger-key-tool-state-cost-digest-window-seconds-combined-length-breadth-report",
                        "ledger-key-tool-state-cost-window-start-combined-length-breadth-report",
                        "ledger-key-tool-state-digest-window-start-combined-length-breadth-report",
                        "ledger-key-tool-cost-digest-window-start-combined-length-breadth-report",
                        "ledger-key-state-cost-digest-window-start-combined-length-breadth-report",
                        "ledger-key-tool-state-cost-window-seconds-combined-length-breadth-report",
                    "ledger-key-tool-state-digest-window-seconds-combined-length-breadth-report",
                    "ledger-key-tool-cost-digest-window-seconds-combined-length-breadth-report",
                    "ledger-key-state-cost-digest-window-seconds-combined-length-breadth-report",
                    "ledger-tool-state-cost-digest-window-seconds-combined-length-breadth-report",
                    "ledger-key-tool-state-window-start-combined-length-breadth-report",
                    "ledger-key-tool-cost-window-start-combined-length-breadth-report",
                    "ledger-key-tool-digest-window-start-combined-length-breadth-report",
                    "ledger-key-state-cost-window-start-combined-length-breadth-report",
                    "ledger-key-state-digest-window-start-combined-length-breadth-report",
                    "ledger-key-cost-digest-window-start-combined-length-breadth-report",
                    "ledger-tool-state-cost-window-start-combined-length-breadth-report",
                    "ledger-tool-state-digest-window-start-combined-length-breadth-report",
                    "ledger-tool-cost-digest-window-start-combined-length-breadth-report",
                    "ledger-state-cost-digest-window-start-combined-length-breadth-report",
                    "ledger-key-state-cost-window-seconds-combined-length-breadth-report",
                    "ledger-key-state-digest-window-seconds-combined-length-breadth-report",
                    "ledger-key-cost-digest-window-seconds-combined-length-breadth-report",
                    "ledger-key-tool-state-window-seconds-combined-length-breadth-report",
                    "ledger-key-tool-cost-window-seconds-combined-length-breadth-report",
                    "ledger-key-tool-digest-window-seconds-combined-length-breadth-report",
                    "ledger-tool-state-cost-window-seconds-combined-length-breadth-report",
                    "ledger-tool-state-digest-window-seconds-combined-length-breadth-report",
                    "ledger-tool-cost-digest-window-seconds-combined-length-breadth-report",
                    "ledger-state-cost-digest-window-seconds-combined-length-breadth-report",
                    "ledger-key-tool-state-combined-length-breadth-report",
                    "ledger-key-tool-cost-combined-length-breadth-report",
                    "ledger-key-tool-digest-combined-length-breadth-report",
                    "ledger-key-state-cost-combined-length-breadth-report",
                    "ledger-key-state-digest-combined-length-breadth-report",
                    "ledger-key-cost-digest-combined-length-breadth-report",
                    "ledger-tool-state-cost-combined-length-breadth-report",
                    "ledger-tool-state-digest-combined-length-breadth-report",
                    "ledger-tool-cost-digest-combined-length-breadth-report",
                    "ledger-state-cost-digest-combined-length-breadth-report",
                    "ledger-key-tool-state-cost-combined-length-breadth-report",
                    "ledger-key-tool-state-digest-combined-length-breadth-report",
                    "ledger-key-tool-cost-digest-combined-length-breadth-report",
                    "ledger-key-state-cost-digest-combined-length-breadth-report",
                    "ledger-tool-state-cost-digest-combined-length-breadth-report",
                    "ledger-key-tool-state-cost-digest-combined-length-breadth-report",
                    "ledger-tool-state-cost-digest-max-length-breadth-report",
                    "ledger-key-tool-state-cost-max-length-breadth-report",
                    "ledger-key-tool-state-digest-max-length-breadth-report",
                    "ledger-key-tool-cost-digest-max-length-breadth-report",
                    "ledger-key-state-cost-digest-max-length-breadth-report",
                    "ledger-key-tool-state-cost-digest-max-length-breadth-report",
                    "ledger-key-tool-state-max-length-breadth-report",
                    "ledger-key-tool-cost-max-length-breadth-report",
                    "ledger-key-tool-digest-max-length-breadth-report",
                    "ledger-key-state-cost-max-length-breadth-report",
                    "ledger-key-state-digest-max-length-breadth-report",
                    "ledger-key-cost-digest-max-length-breadth-report",
                    "ledger-tool-state-cost-max-length-breadth-report",
                    "ledger-tool-state-digest-max-length-breadth-report",
                    "ledger-tool-cost-digest-max-length-breadth-report",
                    "ledger-state-cost-digest-max-length-breadth-report",
                    "ledger-key-tool-max-length-breadth-report",
                    "ledger-key-state-max-length-breadth-report",
                    "ledger-key-cost-max-length-breadth-report",
                    "ledger-key-digest-max-length-breadth-report",
                    "ledger-tool-state-max-length-breadth-report",
                    "ledger-tool-cost-max-length-breadth-report",
                    "ledger-tool-digest-max-length-breadth-report",
                    "ledger-state-cost-max-length-breadth-report",
                    "ledger-state-digest-max-length-breadth-report",
                    "ledger-cost-digest-max-length-breadth-report",
                    "ledger-key-max-length-breadth-report",
                    "ledger-tool-max-length-breadth-report",
                    "ledger-state-max-length-breadth-report",
                    "ledger-cost-max-length-breadth-report",
                    "ledger-digest-max-length-breadth-report",
                    "ledger-key-tool-state-cost-digest-window-start-window-seconds-max-length-breadth-report",
                    "ledger-key-tool-state-cost-digest-window-start-max-length-breadth-report",
                    "ledger-key-tool-state-cost-digest-window-seconds-max-length-breadth-report",
                    "ledger-tool-state-cost-digest-window-start-window-seconds-max-length-breadth-report",
                    "ledger-tool-state-cost-digest-window-start-max-length-breadth-report",
                    "ledger-tool-state-cost-digest-window-seconds-max-length-breadth-report",
                    "ledger-key-tool-state-cost-window-start-window-seconds-max-length-breadth-report",
                    "ledger-key-tool-state-cost-window-start-max-length-breadth-report",
                    "ledger-key-tool-state-cost-window-seconds-max-length-breadth-report",
                    "ledger-key-tool-state-digest-window-start-window-seconds-max-length-breadth-report",
                    "ledger-key-tool-state-digest-window-start-max-length-breadth-report",
                    "ledger-key-tool-state-digest-window-seconds-max-length-breadth-report",
                    "ledger-key-tool-cost-digest-window-start-window-seconds-max-length-breadth-report",
                    "ledger-key-tool-cost-digest-window-start-max-length-breadth-report",
                    "ledger-key-tool-cost-digest-window-seconds-max-length-breadth-report",
                    "ledger-key-state-cost-digest-window-start-window-seconds-max-length-breadth-report",
                    "ledger-key-state-cost-digest-window-start-max-length-breadth-report",
                    "ledger-key-state-cost-digest-window-seconds-max-length-breadth-report",
                    "ledger-key-tool-state-window-start-window-seconds-max-length-breadth-report",
                    "ledger-key-tool-state-window-start-max-length-breadth-report",
                    "ledger-key-tool-state-window-seconds-max-length-breadth-report",
                    "ledger-key-tool-cost-window-start-window-seconds-max-length-breadth-report",
                    "ledger-key-tool-cost-window-start-max-length-breadth-report",
                    "ledger-key-tool-cost-window-seconds-max-length-breadth-report",
                    "ledger-key-tool-digest-window-start-window-seconds-max-length-breadth-report",
                    "ledger-key-tool-digest-window-start-max-length-breadth-report",
                    "ledger-key-tool-digest-window-seconds-max-length-breadth-report",
                    "ledger-key-state-cost-window-start-window-seconds-max-length-breadth-report",
                    "ledger-key-state-cost-window-start-max-length-breadth-report",
                    "ledger-key-state-cost-window-seconds-max-length-breadth-report",
                    "ledger-key-state-digest-window-start-window-seconds-max-length-breadth-report",
                    "ledger-key-state-digest-window-start-max-length-breadth-report",
                    "ledger-key-state-digest-window-seconds-max-length-breadth-report",
                    "ledger-key-cost-digest-window-start-window-seconds-max-length-breadth-report",
                    "ledger-key-cost-digest-window-start-max-length-breadth-report",
                    "ledger-key-cost-digest-window-seconds-max-length-breadth-report",
                    "ledger-tool-state-cost-window-start-window-seconds-max-length-breadth-report",
                    "ledger-tool-state-cost-window-start-max-length-breadth-report",
                    "ledger-tool-state-cost-window-seconds-max-length-breadth-report",
                    "ledger-tool-state-cost-digest-window-start-combined-length-breadth-report"):
                fn = {
                    "delivery-flag-breadth-report":
                        coordination_delivery_flag_breadth,
                    "ledger-window-breadth-report":
                        coordination_ledger_window_breadth,
                    "outbox-payload-breadth-report":
                        coordination_outbox_payload_breadth,
                    "lease-expiry-breadth-report":
                        coordination_lease_expiry_breadth,
                    "ledger-window-start-breadth-report":
                        coordination_ledger_window_start_breadth,
                    "outbox-topic-length-breadth-report":
                        coordination_outbox_topic_length_breadth,
                    "lease-resource-length-breadth-report":
                        coordination_lease_resource_length_breadth,
                    "ledger-key-length-breadth-report":
                        coordination_ledger_key_length_breadth,
                    "subscription-name-length-breadth-report":
                        coordination_subscription_name_length_breadth,
                    "lease-owner-length-breadth-report":
                        coordination_lease_owner_length_breadth,
                    "ledger-tool-length-breadth-report":
                        coordination_ledger_tool_length_breadth,
                    "delivery-sub-length-breadth-report":
                        coordination_delivery_sub_length_breadth,
                    "outbox-event-id-length-breadth-report":
                        coordination_outbox_event_id_length_breadth,
                    "ledger-digest-length-breadth-report":
                        coordination_ledger_digest_length_breadth,
                    "subscription-tombstone-name-length-breadth-report":
                        coordination_subscription_tombstone_name_length_breadth,
                    "outbox-tombstone-event-id-length-breadth-report":
                        coordination_outbox_tombstone_event_id_length_breadth,
                    "ledger-tombstone-key-length-breadth-report":
                        coordination_ledger_tombstone_key_length_breadth,
                    "delivery-seq-digit-length-breadth-report":
                        coordination_delivery_seq_digit_length_breadth,
                    "outbox-tombstone-topic-length-breadth-report":
                        coordination_outbox_tombstone_topic_length_breadth,
                    "ledger-tombstone-digest-length-breadth-report":
                        coordination_ledger_tombstone_digest_length_breadth,
                    "lease-token-digit-length-breadth-report":
                        coordination_lease_token_digit_length_breadth,
                    "subscription-tombstone-cursor-digit-length-breadth-report":
                        coordination_subscription_tombstone_cursor_digit_length_breadth,
                    "outbox-tombstone-seq-digit-length-breadth-report":
                        coordination_outbox_tombstone_seq_digit_length_breadth,
                    "outbox-tombstone-digest-length-breadth-report":
                        coordination_outbox_tombstone_digest_length_breadth,
                    "subscription-cursor-digit-length-breadth-report":
                        coordination_subscription_cursor_digit_length_breadth,
                    "outbox-seq-digit-length-breadth-report":
                        coordination_outbox_seq_digit_length_breadth,
                    "ledger-cost-digit-length-breadth-report":
                        coordination_ledger_cost_digit_length_breadth,
                    "delivery-attempts-digit-length-breadth-report":
                        coordination_delivery_attempts_digit_length_breadth,
                    "outbox-digest-length-breadth-report":
                        coordination_outbox_digest_length_breadth,
                    "ledger-state-length-breadth-report":
                        coordination_ledger_state_length_breadth,
                    "lease-expiry-digit-length-breadth-report":
                        coordination_lease_expiry_digit_length_breadth,
                    "ledger-window-seconds-digit-length-breadth-report":
                        coordination_ledger_window_seconds_digit_length_breadth,
                    "outbox-payload-length-digit-length-breadth-report":
                        coordination_outbox_payload_length_digit_length_breadth,
                    "ledger-window-start-digit-length-breadth-report":
                        coordination_ledger_window_start_digit_length_breadth,
                    "outbox-id-topic-combined-length-breadth-report":
                        coordination_outbox_id_topic_combined_length_breadth,
                    "ledger-key-tool-combined-length-breadth-report":
                        coordination_ledger_key_tool_combined_length_breadth,
                    "outbox-tombstone-id-topic-combined-length-breadth-report":
                        coordination_outbox_tombstone_id_topic_combined_length_breadth,
                    "lease-resource-owner-combined-length-breadth-report":
                        coordination_lease_resource_owner_combined_length_breadth,
                    "delivery-sub-seq-combined-length-breadth-report":
                        coordination_delivery_sub_seq_combined_length_breadth,
                    "lease-resource-token-combined-length-breadth-report":
                        coordination_lease_resource_token_combined_length_breadth,
                    "ledger-key-cost-combined-length-breadth-report":
                        coordination_ledger_key_cost_combined_length_breadth,
                    "outbox-tombstone-topic-seq-combined-length-breadth-report":
                        coordination_outbox_tombstone_topic_seq_combined_length_breadth,
                    "lease-owner-token-combined-length-breadth-report":
                        coordination_lease_owner_token_combined_length_breadth,
                    "ledger-tool-cost-combined-length-breadth-report":
                        coordination_ledger_tool_cost_combined_length_breadth,
                    "outbox-topic-seq-combined-length-breadth-report":
                        coordination_outbox_topic_seq_combined_length_breadth,
                    "subscription-name-cursor-combined-length-breadth-report":
                        coordination_subscription_name_cursor_combined_length_breadth,
                    "delivery-sub-attempts-combined-length-breadth-report":
                        coordination_delivery_sub_attempts_combined_length_breadth,
                    "outbox-id-seq-combined-length-breadth-report":
                        coordination_outbox_id_seq_combined_length_breadth,
                    "lease-owner-expiry-combined-length-breadth-report":
                        coordination_lease_owner_expiry_combined_length_breadth,
                    "ledger-state-cost-combined-length-breadth-report":
                        coordination_ledger_state_cost_combined_length_breadth,
                    "outbox-tombstone-id-seq-combined-length-breadth-report":
                        coordination_outbox_tombstone_id_seq_combined_length_breadth,
                    "lease-resource-expiry-combined-length-breadth-report":
                        coordination_lease_resource_expiry_combined_length_breadth,
                    "ledger-key-state-combined-length-breadth-report":
                        coordination_ledger_key_state_combined_length_breadth,
                    "subscription-tombstone-name-cursor-combined-length-breadth-report":
                        coordination_subscription_tombstone_name_cursor_combined_length_breadth,
                    "lease-token-expiry-combined-length-breadth-report":
                        coordination_lease_token_expiry_combined_length_breadth,
                    "ledger-tool-state-combined-length-breadth-report":
                        coordination_ledger_tool_state_combined_length_breadth,
                    "delivery-seq-attempts-combined-length-breadth-report":
                        coordination_delivery_seq_attempts_combined_length_breadth,
                    "ledger-key-digest-combined-length-breadth-report":
                        coordination_ledger_key_digest_combined_length_breadth,
                    "outbox-topic-payload-length-digit-combined-length-breadth-report":
                        coordination_outbox_topic_payload_length_digit_combined_length_breadth,
                    "outbox-tombstone-topic-digest-combined-length-breadth-report":
                        coordination_outbox_tombstone_topic_digest_combined_length_breadth,
                    "ledger-tool-digest-combined-length-breadth-report":
                        coordination_ledger_tool_digest_combined_length_breadth,
                    "outbox-event-id-digest-combined-length-breadth-report":
                        coordination_outbox_event_id_digest_combined_length_breadth,
                    "ledger-tombstone-key-digest-combined-length-breadth-report":
                        coordination_ledger_tombstone_key_digest_combined_length_breadth,
                    "ledger-state-digest-combined-length-breadth-report":
                        coordination_ledger_state_digest_combined_length_breadth,
                    "outbox-topic-digest-combined-length-breadth-report":
                        coordination_outbox_topic_digest_combined_length_breadth,
                    "outbox-tombstone-event-id-digest-combined-length-breadth-report":
                        coordination_outbox_tombstone_event_id_digest_combined_length_breadth,
                    "ledger-cost-digest-combined-length-breadth-report":
                        coordination_ledger_cost_digest_combined_length_breadth,
                    "outbox-seq-digest-combined-length-breadth-report":
                        coordination_outbox_seq_digest_combined_length_breadth,
                    "outbox-tombstone-seq-digest-combined-length-breadth-report":
                        coordination_outbox_tombstone_seq_digest_combined_length_breadth,
                    "ledger-cost-window-seconds-combined-length-breadth-report":
                        coordination_ledger_cost_window_seconds_combined_length_breadth,
                    "outbox-seq-payload-length-digit-combined-length-breadth-report":
                        coordination_outbox_seq_payload_length_digit_combined_length_breadth,
                    "outbox-event-id-payload-length-digit-combined-length-breadth-report":
                        coordination_outbox_event_id_payload_length_digit_combined_length_breadth,
                    "ledger-window-start-window-seconds-combined-length-breadth-report":
                        coordination_ledger_window_start_window_seconds_combined_length_breadth,
                    "outbox-digest-payload-length-digit-combined-length-breadth-report":
                        coordination_outbox_digest_payload_length_digit_combined_length_breadth,
                    "ledger-tool-window-seconds-combined-length-breadth-report":
                        coordination_ledger_tool_window_seconds_combined_length_breadth,
                    "ledger-key-window-seconds-combined-length-breadth-report":
                        coordination_ledger_key_window_seconds_combined_length_breadth,
                    "ledger-state-window-seconds-combined-length-breadth-report":
                        coordination_ledger_state_window_seconds_combined_length_breadth,
                    "ledger-digest-window-seconds-combined-length-breadth-report":
                        coordination_ledger_digest_window_seconds_combined_length_breadth,
                    "ledger-key-window-start-combined-length-breadth-report":
                        coordination_ledger_key_window_start_combined_length_breadth,
                    "ledger-tool-window-start-combined-length-breadth-report":
                        coordination_ledger_tool_window_start_combined_length_breadth,
                    "ledger-digest-window-start-combined-length-breadth-report":
                        coordination_ledger_digest_window_start_combined_length_breadth,
                    "ledger-state-window-start-combined-length-breadth-report":
                        coordination_ledger_state_window_start_combined_length_breadth,
                    "ledger-cost-window-start-combined-length-breadth-report":
                        coordination_ledger_cost_window_start_combined_length_breadth,
                    "ledger-key-tool-window-start-combined-length-breadth-report":
                        coordination_ledger_key_tool_window_start_combined_length_breadth,
                    "ledger-key-state-window-start-combined-length-breadth-report":
                        coordination_ledger_key_state_window_start_combined_length_breadth,
                    "ledger-tool-state-window-start-combined-length-breadth-report":
                        coordination_ledger_tool_state_window_start_combined_length_breadth,
                    "ledger-key-cost-window-start-combined-length-breadth-report":
                        coordination_ledger_key_cost_window_start_combined_length_breadth,
                    "ledger-tool-cost-window-start-combined-length-breadth-report":
                        coordination_ledger_tool_cost_window_start_combined_length_breadth,
                    "ledger-state-cost-window-start-combined-length-breadth-report":
                        coordination_ledger_state_cost_window_start_combined_length_breadth,
                    "ledger-key-digest-window-start-combined-length-breadth-report":
                        coordination_ledger_key_digest_window_start_combined_length_breadth,
                    "ledger-tool-digest-window-start-combined-length-breadth-report":
                        coordination_ledger_tool_digest_window_start_combined_length_breadth,
                    "ledger-state-digest-window-start-combined-length-breadth-report":
                        coordination_ledger_state_digest_window_start_combined_length_breadth,
                    "ledger-cost-digest-window-start-combined-length-breadth-report":
                        coordination_ledger_cost_digest_window_start_combined_length_breadth,
                    "ledger-key-tool-window-seconds-combined-length-breadth-report":
                        coordination_ledger_key_tool_window_seconds_combined_length_breadth,
                    "ledger-key-state-window-seconds-combined-length-breadth-report":
                        coordination_ledger_key_state_window_seconds_combined_length_breadth,
                    "ledger-tool-state-window-seconds-combined-length-breadth-report":
                        coordination_ledger_tool_state_window_seconds_combined_length_breadth,
                    "ledger-key-cost-window-seconds-combined-length-breadth-report":
                        coordination_ledger_key_cost_window_seconds_combined_length_breadth,
                    "ledger-tool-cost-window-seconds-combined-length-breadth-report":
                        coordination_ledger_tool_cost_window_seconds_combined_length_breadth,
                    "ledger-state-cost-window-seconds-combined-length-breadth-report":
                        coordination_ledger_state_cost_window_seconds_combined_length_breadth,
                    "ledger-key-digest-window-seconds-combined-length-breadth-report":
                        coordination_ledger_key_digest_window_seconds_combined_length_breadth,
                    "ledger-tool-digest-window-seconds-combined-length-breadth-report":
                        coordination_ledger_tool_digest_window_seconds_combined_length_breadth,
                    "ledger-state-digest-window-seconds-combined-length-breadth-report":
                        coordination_ledger_state_digest_window_seconds_combined_length_breadth,
                    "ledger-cost-digest-window-seconds-combined-length-breadth-report":
                        coordination_ledger_cost_digest_window_seconds_combined_length_breadth,
                    "ledger-key-window-start-window-seconds-combined-length-breadth-report":
                        coordination_ledger_key_window_start_window_seconds_combined_length_breadth,
                    "ledger-tool-window-start-window-seconds-combined-length-breadth-report":
                        coordination_ledger_tool_window_start_window_seconds_combined_length_breadth,
                    "ledger-state-window-start-window-seconds-combined-length-breadth-report":
                        coordination_ledger_state_window_start_window_seconds_combined_length_breadth,
                    "ledger-cost-window-start-window-seconds-combined-length-breadth-report":
                        coordination_ledger_cost_window_start_window_seconds_combined_length_breadth,
                    "ledger-digest-window-start-window-seconds-combined-length-breadth-report":
                        coordination_ledger_digest_window_start_window_seconds_combined_length_breadth,
                    "ledger-key-tool-window-start-window-seconds-combined-length-breadth-report":
                        coordination_ledger_key_tool_window_start_window_seconds_combined_length_breadth,
                    "ledger-key-state-window-start-window-seconds-combined-length-breadth-report":
                        coordination_ledger_key_state_window_start_window_seconds_combined_length_breadth,
                    "ledger-tool-state-window-start-window-seconds-combined-length-breadth-report":
                        coordination_ledger_tool_state_window_start_window_seconds_combined_length_breadth,
                    "ledger-key-cost-window-start-window-seconds-combined-length-breadth-report":
                        coordination_ledger_key_cost_window_start_window_seconds_combined_length_breadth,
                    "ledger-tool-cost-window-start-window-seconds-combined-length-breadth-report":
                        coordination_ledger_tool_cost_window_start_window_seconds_combined_length_breadth,
                    "ledger-state-cost-window-start-window-seconds-combined-length-breadth-report":
                        coordination_ledger_state_cost_window_start_window_seconds_combined_length_breadth,
                    "ledger-key-digest-window-start-window-seconds-combined-length-breadth-report":
                        coordination_ledger_key_digest_window_start_window_seconds_combined_length_breadth,
                    "ledger-tool-digest-window-start-window-seconds-combined-length-breadth-report":
                        coordination_ledger_tool_digest_window_start_window_seconds_combined_length_breadth,
                    "ledger-state-digest-window-start-window-seconds-combined-length-breadth-report":
                        coordination_ledger_state_digest_window_start_window_seconds_combined_length_breadth,
                    "ledger-cost-digest-window-start-window-seconds-combined-length-breadth-report":
                        coordination_ledger_cost_digest_window_start_window_seconds_combined_length_breadth,
                    "ledger-key-tool-state-window-start-window-seconds-combined-length-breadth-report":
                        coordination_ledger_key_tool_state_window_start_window_seconds_combined_length_breadth,
                    "ledger-key-tool-cost-window-start-window-seconds-combined-length-breadth-report":
                        coordination_ledger_key_tool_cost_window_start_window_seconds_combined_length_breadth,
                    "ledger-key-state-digest-window-start-window-seconds-combined-length-breadth-report":
                        coordination_ledger_key_state_digest_window_start_window_seconds_combined_length_breadth,
                    "ledger-key-state-cost-window-start-window-seconds-combined-length-breadth-report":
                        coordination_ledger_key_state_cost_window_start_window_seconds_combined_length_breadth,
                    "ledger-key-tool-digest-window-start-window-seconds-combined-length-breadth-report":
                        coordination_ledger_key_tool_digest_window_start_window_seconds_combined_length_breadth,
                    "ledger-tool-state-digest-window-start-window-seconds-combined-length-breadth-report":
                        coordination_ledger_tool_state_digest_window_start_window_seconds_combined_length_breadth,
                    "ledger-tool-state-cost-window-start-window-seconds-combined-length-breadth-report":
                        coordination_ledger_tool_state_cost_window_start_window_seconds_combined_length_breadth,
                    "ledger-key-cost-digest-window-start-window-seconds-combined-length-breadth-report":
                        coordination_ledger_key_cost_digest_window_start_window_seconds_combined_length_breadth,
                    "ledger-key-tool-state-cost-window-start-window-seconds-combined-length-breadth-report":
                        coordination_ledger_key_tool_state_cost_window_start_window_seconds_combined_length_breadth,
                    "ledger-state-cost-digest-window-start-window-seconds-combined-length-breadth-report":
                        coordination_ledger_state_cost_digest_window_start_window_seconds_combined_length_breadth,
                    "ledger-tool-cost-digest-window-start-window-seconds-combined-length-breadth-report":
                        coordination_ledger_tool_cost_digest_window_start_window_seconds_combined_length_breadth,
                    "ledger-key-state-cost-digest-window-start-window-seconds-combined-length-breadth-report":
                        coordination_ledger_key_state_cost_digest_window_start_window_seconds_combined_length_breadth,
                    "ledger-tool-state-cost-digest-window-start-window-seconds-combined-length-breadth-report":
                        coordination_ledger_tool_state_cost_digest_window_start_window_seconds_combined_length_breadth,
                    "ledger-key-tool-state-cost-digest-window-start-window-seconds-combined-length-breadth-report":
                        coordination_ledger_key_tool_state_cost_digest_window_start_window_seconds_combined_length_breadth,
                    "ledger-key-tool-state-cost-digest-window-start-combined-length-breadth-report":
                        coordination_ledger_key_tool_state_cost_digest_window_start_combined_length_breadth,
                    "ledger-key-tool-state-digest-window-start-combined-length-breadth-report":
                        coordination_ledger_key_tool_state_digest_window_start_combined_length_breadth,
                    "ledger-tool-state-cost-digest-window-start-combined-length-breadth-report":
                        coordination_ledger_tool_state_cost_digest_window_start_combined_length_breadth,
                    "ledger-key-state-cost-digest-window-start-combined-length-breadth-report":
                        coordination_ledger_key_state_cost_digest_window_start_combined_length_breadth,
                    "ledger-key-tool-cost-digest-window-start-combined-length-breadth-report":
                        coordination_ledger_key_tool_cost_digest_window_start_combined_length_breadth,
                    "ledger-key-tool-state-cost-window-start-combined-length-breadth-report":
                        coordination_ledger_key_tool_state_cost_window_start_combined_length_breadth,
                    "ledger-key-tool-state-cost-digest-window-seconds-combined-length-breadth-report":
                        coordination_ledger_key_tool_state_cost_digest_window_seconds_combined_length_breadth,
                    "ledger-key-tool-cost-digest-window-start-window-seconds-combined-length-breadth-report":
                        coordination_ledger_key_tool_cost_digest_window_start_window_seconds_combined_length_breadth,
                    "ledger-key-tool-state-digest-window-start-window-seconds-combined-length-breadth-report":
                        coordination_ledger_key_tool_state_digest_window_start_window_seconds_combined_length_breadth,
                    "ledger-key-tool-state-cost-window-seconds-combined-length-breadth-report":
                        coordination_ledger_key_tool_state_cost_window_seconds_combined_length_breadth,
                    "ledger-key-tool-state-digest-window-seconds-combined-length-breadth-report":
                        coordination_ledger_key_tool_state_digest_window_seconds_combined_length_breadth,
                    "ledger-key-tool-cost-digest-window-seconds-combined-length-breadth-report":
                        coordination_ledger_key_tool_cost_digest_window_seconds_combined_length_breadth,
                    "ledger-key-state-cost-digest-window-seconds-combined-length-breadth-report":
                        coordination_ledger_key_state_cost_digest_window_seconds_combined_length_breadth,
                    "ledger-tool-state-cost-digest-window-seconds-combined-length-breadth-report":
                        coordination_ledger_tool_state_cost_digest_window_seconds_combined_length_breadth,
                    "ledger-key-tool-state-window-start-combined-length-breadth-report":
                        coordination_ledger_key_tool_state_window_start_combined_length_breadth,
                    "ledger-key-state-cost-window-start-combined-length-breadth-report":
                        coordination_ledger_key_state_cost_window_start_combined_length_breadth,
                    "ledger-key-tool-digest-window-start-combined-length-breadth-report":
                        coordination_ledger_key_tool_digest_window_start_combined_length_breadth,
                    "ledger-key-tool-cost-window-start-combined-length-breadth-report":
                        coordination_ledger_key_tool_cost_window_start_combined_length_breadth,
                    "ledger-key-state-digest-window-start-combined-length-breadth-report":
                        coordination_ledger_key_state_digest_window_start_combined_length_breadth,
                    "ledger-key-cost-digest-window-start-combined-length-breadth-report":
                        coordination_ledger_key_cost_digest_window_start_combined_length_breadth,
                    "ledger-tool-state-cost-window-start-combined-length-breadth-report":
                        coordination_ledger_tool_state_cost_window_start_combined_length_breadth,
                    "ledger-tool-state-digest-window-start-combined-length-breadth-report":
                        coordination_ledger_tool_state_digest_window_start_combined_length_breadth,
                    "ledger-tool-cost-digest-window-start-combined-length-breadth-report":
                        coordination_ledger_tool_cost_digest_window_start_combined_length_breadth,
                    "ledger-state-cost-digest-window-start-combined-length-breadth-report":
                        coordination_ledger_state_cost_digest_window_start_combined_length_breadth,
                    "ledger-key-state-cost-window-seconds-combined-length-breadth-report":
                        coordination_ledger_key_state_cost_window_seconds_combined_length_breadth,
                    "ledger-key-state-digest-window-seconds-combined-length-breadth-report":
                        coordination_ledger_key_state_digest_window_seconds_combined_length_breadth,
                    "ledger-key-cost-digest-window-seconds-combined-length-breadth-report":
                        coordination_ledger_key_cost_digest_window_seconds_combined_length_breadth,
                    "ledger-key-tool-state-window-seconds-combined-length-breadth-report":
                        coordination_ledger_key_tool_state_window_seconds_combined_length_breadth,
                    "ledger-key-tool-cost-window-seconds-combined-length-breadth-report":
                        coordination_ledger_key_tool_cost_window_seconds_combined_length_breadth,
                    "ledger-key-tool-digest-window-seconds-combined-length-breadth-report":
                        coordination_ledger_key_tool_digest_window_seconds_combined_length_breadth,
                    "ledger-tool-state-cost-window-seconds-combined-length-breadth-report":
                        coordination_ledger_tool_state_cost_window_seconds_combined_length_breadth,
                    "ledger-tool-state-digest-window-seconds-combined-length-breadth-report":
                        coordination_ledger_tool_state_digest_window_seconds_combined_length_breadth,
                    "ledger-tool-cost-digest-window-seconds-combined-length-breadth-report":
                        coordination_ledger_tool_cost_digest_window_seconds_combined_length_breadth,
                    "ledger-state-cost-digest-window-seconds-combined-length-breadth-report":
                        coordination_ledger_state_cost_digest_window_seconds_combined_length_breadth,
                    "ledger-key-tool-state-combined-length-breadth-report":
                        coordination_ledger_key_tool_state_combined_length_breadth,
                    "ledger-key-tool-cost-combined-length-breadth-report":
                        coordination_ledger_key_tool_cost_combined_length_breadth,
                    "ledger-key-tool-digest-combined-length-breadth-report":
                        coordination_ledger_key_tool_digest_combined_length_breadth,
                    "ledger-key-state-cost-combined-length-breadth-report":
                        coordination_ledger_key_state_cost_combined_length_breadth,
                    "ledger-key-state-digest-combined-length-breadth-report":
                        coordination_ledger_key_state_digest_combined_length_breadth,
                    "ledger-key-cost-digest-combined-length-breadth-report":
                        coordination_ledger_key_cost_digest_combined_length_breadth,
                    "ledger-tool-state-cost-combined-length-breadth-report":
                        coordination_ledger_tool_state_cost_combined_length_breadth,
                    "ledger-tool-state-digest-combined-length-breadth-report":
                        coordination_ledger_tool_state_digest_combined_length_breadth,
                    "ledger-tool-cost-digest-combined-length-breadth-report":
                        coordination_ledger_tool_cost_digest_combined_length_breadth,
                    "ledger-state-cost-digest-combined-length-breadth-report":
                        coordination_ledger_state_cost_digest_combined_length_breadth,
                    "ledger-key-tool-state-cost-combined-length-breadth-report":
                        coordination_ledger_key_tool_state_cost_combined_length_breadth,
                    "ledger-key-tool-state-digest-combined-length-breadth-report":
                        coordination_ledger_key_tool_state_digest_combined_length_breadth,
                    "ledger-key-tool-cost-digest-combined-length-breadth-report":
                        coordination_ledger_key_tool_cost_digest_combined_length_breadth,
                    "ledger-key-state-cost-digest-combined-length-breadth-report":
                        coordination_ledger_key_state_cost_digest_combined_length_breadth,
                    "ledger-tool-state-cost-digest-combined-length-breadth-report":
                        coordination_ledger_tool_state_cost_digest_combined_length_breadth,
                    "ledger-key-tool-state-cost-digest-combined-length-breadth-report":
                        coordination_ledger_key_tool_state_cost_digest_combined_length_breadth,
                    "ledger-tool-state-cost-digest-max-length-breadth-report":
                        coordination_ledger_tool_state_cost_digest_max_length_breadth,
                    "ledger-key-tool-state-cost-max-length-breadth-report":
                        coordination_ledger_key_tool_state_cost_max_length_breadth,
                    "ledger-key-tool-state-digest-max-length-breadth-report":
                        coordination_ledger_key_tool_state_digest_max_length_breadth,
                    "ledger-key-tool-cost-digest-max-length-breadth-report":
                        coordination_ledger_key_tool_cost_digest_max_length_breadth,
                    "ledger-key-state-cost-digest-max-length-breadth-report":
                        coordination_ledger_key_state_cost_digest_max_length_breadth,
                    "ledger-key-tool-state-cost-digest-max-length-breadth-report":
                        coordination_ledger_key_tool_state_cost_digest_max_length_breadth,
                    "ledger-key-tool-state-max-length-breadth-report":
                        coordination_ledger_key_tool_state_max_length_breadth,
                    "ledger-key-tool-cost-max-length-breadth-report":
                        coordination_ledger_key_tool_cost_max_length_breadth,
                    "ledger-key-tool-digest-max-length-breadth-report":
                        coordination_ledger_key_tool_digest_max_length_breadth,
                    "ledger-key-state-cost-max-length-breadth-report":
                        coordination_ledger_key_state_cost_max_length_breadth,
                    "ledger-key-state-digest-max-length-breadth-report":
                        coordination_ledger_key_state_digest_max_length_breadth,
                    "ledger-key-cost-digest-max-length-breadth-report":
                        coordination_ledger_key_cost_digest_max_length_breadth,
                    "ledger-tool-state-cost-max-length-breadth-report":
                        coordination_ledger_tool_state_cost_max_length_breadth,
                    "ledger-tool-state-digest-max-length-breadth-report":
                        coordination_ledger_tool_state_digest_max_length_breadth,
                    "ledger-tool-cost-digest-max-length-breadth-report":
                        coordination_ledger_tool_cost_digest_max_length_breadth,
                    "ledger-state-cost-digest-max-length-breadth-report":
                        coordination_ledger_state_cost_digest_max_length_breadth,
                    "ledger-key-tool-max-length-breadth-report":
                        coordination_ledger_key_tool_max_length_breadth,
                    "ledger-key-state-max-length-breadth-report":
                        coordination_ledger_key_state_max_length_breadth,
                    "ledger-key-cost-max-length-breadth-report":
                        coordination_ledger_key_cost_max_length_breadth,
                    "ledger-key-digest-max-length-breadth-report":
                        coordination_ledger_key_digest_max_length_breadth,
                    "ledger-tool-state-max-length-breadth-report":
                        coordination_ledger_tool_state_max_length_breadth,
                    "ledger-tool-cost-max-length-breadth-report":
                        coordination_ledger_tool_cost_max_length_breadth,
                    "ledger-tool-digest-max-length-breadth-report":
                        coordination_ledger_tool_digest_max_length_breadth,
                    "ledger-state-cost-max-length-breadth-report":
                        coordination_ledger_state_cost_max_length_breadth,
                    "ledger-state-digest-max-length-breadth-report":
                        coordination_ledger_state_digest_max_length_breadth,
                    "ledger-cost-digest-max-length-breadth-report":
                        coordination_ledger_cost_digest_max_length_breadth,
                    "ledger-key-max-length-breadth-report":
                        coordination_ledger_key_max_length_breadth,
                    "ledger-tool-max-length-breadth-report":
                        coordination_ledger_tool_max_length_breadth,
                    "ledger-state-max-length-breadth-report":
                        coordination_ledger_state_max_length_breadth,
                    "ledger-cost-max-length-breadth-report":
                        coordination_ledger_cost_max_length_breadth,
                    "ledger-digest-max-length-breadth-report":
                        coordination_ledger_digest_max_length_breadth,
                    "ledger-key-tool-state-cost-digest-window-start-window-seconds-max-length-breadth-report":
                        coordination_ledger_key_tool_state_cost_digest_window_start_window_seconds_max_length_breadth,
                    "ledger-key-tool-state-cost-digest-window-start-max-length-breadth-report":
                        coordination_ledger_key_tool_state_cost_digest_window_start_max_length_breadth,
                    "ledger-key-tool-state-cost-digest-window-seconds-max-length-breadth-report":
                        coordination_ledger_key_tool_state_cost_digest_window_seconds_max_length_breadth,
                    "ledger-tool-state-cost-digest-window-start-window-seconds-max-length-breadth-report":
                        coordination_ledger_tool_state_cost_digest_window_start_window_seconds_max_length_breadth,
                    "ledger-tool-state-cost-digest-window-start-max-length-breadth-report":
                        coordination_ledger_tool_state_cost_digest_window_start_max_length_breadth,
                    "ledger-tool-state-cost-digest-window-seconds-max-length-breadth-report":
                        coordination_ledger_tool_state_cost_digest_window_seconds_max_length_breadth,
                    "ledger-key-tool-state-cost-window-start-window-seconds-max-length-breadth-report":
                        coordination_ledger_key_tool_state_cost_window_start_window_seconds_max_length_breadth,
                    "ledger-key-tool-state-cost-window-start-max-length-breadth-report":
                        coordination_ledger_key_tool_state_cost_window_start_max_length_breadth,
                    "ledger-key-tool-state-cost-window-seconds-max-length-breadth-report":
                        coordination_ledger_key_tool_state_cost_window_seconds_max_length_breadth,
                    "ledger-key-tool-state-digest-window-start-window-seconds-max-length-breadth-report":
                        coordination_ledger_key_tool_state_digest_window_start_window_seconds_max_length_breadth,
                    "ledger-key-tool-state-digest-window-start-max-length-breadth-report":
                        coordination_ledger_key_tool_state_digest_window_start_max_length_breadth,
                    "ledger-key-tool-state-digest-window-seconds-max-length-breadth-report":
                        coordination_ledger_key_tool_state_digest_window_seconds_max_length_breadth,
                    "ledger-key-tool-cost-digest-window-start-window-seconds-max-length-breadth-report":
                        coordination_ledger_key_tool_cost_digest_window_start_window_seconds_max_length_breadth,
                    "ledger-key-tool-cost-digest-window-start-max-length-breadth-report":
                        coordination_ledger_key_tool_cost_digest_window_start_max_length_breadth,
                    "ledger-key-tool-cost-digest-window-seconds-max-length-breadth-report":
                        coordination_ledger_key_tool_cost_digest_window_seconds_max_length_breadth,
                    "ledger-key-state-cost-digest-window-start-window-seconds-max-length-breadth-report":
                        coordination_ledger_key_state_cost_digest_window_start_window_seconds_max_length_breadth,
                    "ledger-key-state-cost-digest-window-start-max-length-breadth-report":
                        coordination_ledger_key_state_cost_digest_window_start_max_length_breadth,
                    "ledger-key-state-cost-digest-window-seconds-max-length-breadth-report":
                        coordination_ledger_key_state_cost_digest_window_seconds_max_length_breadth,
                    "ledger-key-tool-state-window-start-window-seconds-max-length-breadth-report":
                        coordination_ledger_key_tool_state_window_start_window_seconds_max_length_breadth,
                    "ledger-key-tool-state-window-start-max-length-breadth-report":
                        coordination_ledger_key_tool_state_window_start_max_length_breadth,
                    "ledger-key-tool-state-window-seconds-max-length-breadth-report":
                        coordination_ledger_key_tool_state_window_seconds_max_length_breadth,
                    "ledger-key-tool-cost-window-start-window-seconds-max-length-breadth-report":
                        coordination_ledger_key_tool_cost_window_start_window_seconds_max_length_breadth,
                    "ledger-key-tool-cost-window-start-max-length-breadth-report":
                        coordination_ledger_key_tool_cost_window_start_max_length_breadth,
                    "ledger-key-tool-cost-window-seconds-max-length-breadth-report":
                        coordination_ledger_key_tool_cost_window_seconds_max_length_breadth,
                    "ledger-key-tool-digest-window-start-window-seconds-max-length-breadth-report":
                        coordination_ledger_key_tool_digest_window_start_window_seconds_max_length_breadth,
                    "ledger-key-tool-digest-window-start-max-length-breadth-report":
                        coordination_ledger_key_tool_digest_window_start_max_length_breadth,
                    "ledger-key-tool-digest-window-seconds-max-length-breadth-report":
                        coordination_ledger_key_tool_digest_window_seconds_max_length_breadth,
                    "ledger-key-state-cost-window-start-window-seconds-max-length-breadth-report":
                        coordination_ledger_key_state_cost_window_start_window_seconds_max_length_breadth,
                    "ledger-key-state-cost-window-start-max-length-breadth-report":
                        coordination_ledger_key_state_cost_window_start_max_length_breadth,
                    "ledger-key-state-cost-window-seconds-max-length-breadth-report":
                        coordination_ledger_key_state_cost_window_seconds_max_length_breadth,
                    "ledger-key-state-digest-window-start-window-seconds-max-length-breadth-report":
                        coordination_ledger_key_state_digest_window_start_window_seconds_max_length_breadth,
                    "ledger-key-state-digest-window-start-max-length-breadth-report":
                        coordination_ledger_key_state_digest_window_start_max_length_breadth,
                    "ledger-key-state-digest-window-seconds-max-length-breadth-report":
                        coordination_ledger_key_state_digest_window_seconds_max_length_breadth,
                    "ledger-key-cost-digest-window-start-window-seconds-max-length-breadth-report":
                        coordination_ledger_key_cost_digest_window_start_window_seconds_max_length_breadth,
                    "ledger-key-cost-digest-window-start-max-length-breadth-report":
                        coordination_ledger_key_cost_digest_window_start_max_length_breadth,
                    "ledger-key-cost-digest-window-seconds-max-length-breadth-report":
                        coordination_ledger_key_cost_digest_window_seconds_max_length_breadth,
                    "ledger-tool-state-cost-window-start-window-seconds-max-length-breadth-report":
                        coordination_ledger_tool_state_cost_window_start_window_seconds_max_length_breadth,
                    "ledger-tool-state-cost-window-start-max-length-breadth-report":
                        coordination_ledger_tool_state_cost_window_start_max_length_breadth,
                    "ledger-tool-state-cost-window-seconds-max-length-breadth-report":
                        coordination_ledger_tool_state_cost_window_seconds_max_length_breadth,
                }[args.command]
                r = fn(args.db)
                emit({"command": args.command,
                      "db": args.db, **vars(r),
                      "snapshot": True})
                return 0
            r = coordination_attempts(args.db,
                                      limit=args.limit)
            emit({"command": "attempts-report",
                  "db": args.db,
                  "deliveries": r.deliveries,
                  "dead": r.dead, "acked": r.acked,
                  "requeued": r.requeued,
                  "pending": r.pending,
                  "max_attempts": r.max_attempts,
                  "buckets": [
                      {"attempts": b.attempts,
                       "deliveries": b.deliveries,
                       "dead": b.dead, "acked": b.acked,
                       "requeued": b.requeued}
                      for b in r.buckets],
                  "total_buckets": r.total_buckets,
                  "truncated": r.truncated,
                  "snapshot": True})
            return 0
        except CoordinationError as exc:
            return fail(exc.code)
        except (OSError, sqlite3.Error):
            return fail("coordination_db_unavailable")
    if args.command == "verify":
        try:
            v = coordination_verify(args.db)
        except CoordinationError as exc:
            return fail(exc.code)
        emit({"command": "verify", "db": args.db, "ok": v.ok,
              "tables": list(v.tables),
              "problems": [{"code": code, "count": count}
                           for code, count in v.problems],
              "snapshot": True})
        return 0 if v.ok else 1
    if args.command == "drop-subscription":
        if not args.confirm:
            return fail("drop_subscription_not_confirmed")
        if not os.path.isfile(args.db):
            return fail("coordination_db_missing")
        outbox = None
        try:
            outbox = Outbox(args.db)
            info = outbox.drop_subscription(
                args.subscription,
                expected_cursor=args.expected_cursor)
            emit({"command": "drop-subscription",
                  "subscription": info.name,
                  "cursor": info.cursor,
                  "lag_discarded": info.lag,
                  "dead_letters": info.dead_letters,
                  "name_retired": True})
            return 0
        except CoordinationError as exc:
            return fail(exc.code)
        except (OSError, sqlite3.Error):
            return fail("coordination_db_unavailable")
        finally:
            if outbox is not None:
                outbox.close()
    if args.command == "health":
        try:
            h = coordination_health(args.db)
        except CoordinationError as exc:
            return fail(exc.code)
        emit({"command": "health", "db": args.db,
              "attention": h.attention,
              "leases_active": h.leases_active,
              "leases_inactive": h.leases_inactive,
              "events": h.events, "dead_letters": h.dead_letters,
              "subscriptions": h.subscriptions,
              "total_lag": h.total_lag,
              "ledger_reserved": h.ledger_reserved,
              "ledger_unknown": h.ledger_unknown,
              "ledger_tombstones": h.ledger_tombstones,
              "outbox_tombstones": h.outbox_tombstones,
              "snapshot": True})
        return 1 if h.attention else 0
    if args.command == "force-expire":
        if not args.confirm:
            return fail("force_expire_not_confirmed")
        if not os.path.isfile(args.db):
            return fail("coordination_db_missing")
        store = None
        try:
            store = LeaseStore(args.db)
            info = store.force_expire(
                args.resource, expected_token=args.expected_token)
            emit({"command": "force-expire", "resource": info.resource,
                  "owner": info.owner,
                  "fencing_token": info.fencing_token,
                  "expires_at": info.expires_at,
                  "active": info.active})
            return 0
        except CoordinationError as exc:
            return fail(exc.code)
        except (OSError, sqlite3.Error):
            return fail("coordination_db_unavailable")
        finally:
            if store is not None:
                store.close()
    if args.command == "ledger-prune":
        if not os.path.isfile(args.db):
            return fail("coordination_db_missing")
        if args.dry_run:
            # Read-only mirror of ToolLedger.prune eligibility.
            try:
                conn = sqlite3.connect(
                    f"file:{quote(os.path.abspath(args.db))}?mode=ro",
                    uri=True)
                try:
                    tables = {r[0] for r in conn.execute(
                        "SELECT name FROM sqlite_master"
                        " WHERE type='table'")}
                    count = 0
                    tombstones = 0
                    if "tool_ledger" in tables:
                        count = conn.execute(
                            "SELECT COUNT(*) FROM (SELECT key"
                            " FROM tool_ledger WHERE state IN"
                            " ('settled','released')"
                            " AND window_start IS NOT NULL"
                            " AND window_start<?"
                            " ORDER BY window_start, key LIMIT ?)",
                            (args.before, args.limit)).fetchone()[0]
                    if "tool_ledger_tombstones" in tables:
                        tombstones = conn.execute(
                            "SELECT COUNT(*) FROM"
                            " tool_ledger_tombstones").fetchone()[0]
                    emit({"command": "ledger-prune", "dry_run": True,
                          "count": count, "limit": args.limit,
                          "before": args.before,
                          "tombstones": tombstones})
                    return 0
                finally:
                    conn.close()
            except sqlite3.Error:
                return fail("coordination_db_unavailable")
        ledger = None
        try:
            ledger = ToolLedger(args.db)
            count = ledger.prune(before=args.before, limit=args.limit)
            emit({"command": "ledger-prune", "dry_run": False,
                  "count": count, "limit": args.limit,
                  "before": args.before,
                  "tombstones": ledger.tombstone_count()})
            return 0
        except CoordinationError as exc:
            return fail(exc.code)
        except (OSError, sqlite3.Error):
            return fail("coordination_db_unavailable")
        finally:
            if ledger is not None:
                ledger.close()

    if args.command == "reconcile":
        # Input validation precedes the missing-file check, so a
        # mistyped outcome is reported as itself either way.
        if args.outcome not in ("settled", "released"):
            return fail("invalid_outcome")
        if not os.path.isfile(args.db):
            return fail("coordination_db_missing")
        ledger = None
        try:
            ledger = ToolLedger(args.db)
            row = ledger.reconcile(args.key, args.outcome)
            emit({"command": "reconcile", "key": row.key,
                  "tool": row.tool, "cost": row.cost,
                  "state": row.state, "window_start": row.window_start})
            return 0
        except CoordinationError as exc:
            return fail(exc.code)
        except (OSError, sqlite3.Error):
            return fail("coordination_db_unavailable")
        finally:
            if ledger is not None:
                ledger.close()

    if args.command in ("unknown", "dead") \
            and not (1 <= args.limit <= 1000):
        return fail("invalid_limit")
    if args.command == "prune" and not (1 <= args.limit <= 100000):
        return fail("invalid_limit")

    if args.command == "requeue" or (
            args.command == "prune" and not args.dry_run):
        if not os.path.isfile(args.db):
            return fail("coordination_db_missing")
        outbox = None
        try:
            outbox = Outbox(args.db)
            if args.command == "requeue":
                event = outbox.requeue(args.subscription, args.seq)
                emit({"command": "requeue",
                      "subscription": args.subscription,
                      "seq": event.seq, "event_id": event.event_id,
                      "topic": event.topic, "attempts": event.attempts})
            else:
                emit({"command": "prune", "dry_run": False,
                      "count": outbox.prune(limit=args.limit),
                      "limit": args.limit})
            return 0
        except CoordinationError as exc:
            return fail(exc.code)
        except (OSError, sqlite3.Error):
            return fail("coordination_db_unavailable")
        finally:
            if outbox is not None:
                outbox.close()

    if args.command in ("subscribe", "append"):
        payload = None
        if args.command == "append":
            try:
                payload = json.loads(args.payload_json)
            except ValueError:
                return fail("invalid_payload_json")
        outbox = None
        try:
            outbox = Outbox(args.db)
            if args.command == "subscribe":
                cursor = outbox.subscribe(
                    args.subscription, from_beginning=not args.from_now)
                emit({"command": "subscribe",
                      "subscription": args.subscription, "cursor": cursor})
            else:
                seq = outbox.append(args.event_id, args.topic, payload)
                emit({"command": "append", "event_id": args.event_id,
                      "topic": args.topic, "seq": seq})
            return 0
        except CoordinationError as exc:
            return fail(exc.code)
        except (OSError, sqlite3.Error):
            return fail("coordination_db_unavailable")
        finally:
            if outbox is not None:
                outbox.close()

    if not os.path.isfile(args.db):
        return fail("coordination_db_missing")
    try:
        conn = sqlite3.connect(
            f"file:{quote(os.path.abspath(args.db))}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        try:
            tables = {r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
            if args.command == "status":
                def count(table):
                    return conn.execute(
                        f"SELECT COUNT(*) FROM {table}").fetchone()[0] \
                        if table in tables else 0
                subscriptions = []
                if "subscriptions" in tables:
                    subscriptions = [
                        {"name": r["name"], "cursor": r["cursor"]}
                        for r in conn.execute(
                            "SELECT name,cursor FROM subscriptions"
                            " ORDER BY name")]
                dead_letters = conn.execute(
                    "SELECT COUNT(*) FROM deliveries WHERE dead=1"
                ).fetchone()[0] if "deliveries" in tables else 0
                emit({"command": "status", "db": args.db,
                      "events": count("outbox"),
                      "dead_letters": dead_letters,
                      "subscriptions": subscriptions,
                      "leases": count("leases"),
                      "ledger_rows": count("tool_ledger")})
                return 0
            if args.command == "lag":
                if "subscriptions" not in tables:
                    return fail("unknown_subscription")
                row = conn.execute(
                    "SELECT cursor FROM subscriptions WHERE name=?",
                    (args.subscription,)).fetchone()
                if row is None:
                    return fail("unknown_subscription")
                lag = 0
                if "outbox" in tables:
                    # Requeued dead letters (11.11) sit at/below the
                    # cursor but still await redelivery; pre-11.11
                    # deliveries have no requeued column.
                    requeued = ""
                    if "deliveries" in tables and "requeued" in {
                            r[1] for r in conn.execute(
                                "PRAGMA table_info(deliveries)")}:
                        requeued = (
                            " OR EXISTS (SELECT 1 FROM deliveries d"
                            " WHERE d.sub=? AND d.seq=outbox.seq"
                            " AND d.requeued=1 AND d.dead=0)")
                    lag = conn.execute(
                        "SELECT COUNT(*) FROM outbox WHERE seq>?"
                        + requeued,
                        (row["cursor"], args.subscription)
                        if requeued else (row["cursor"],)).fetchone()[0]
                emit({"command": "lag", "subscription": args.subscription,
                      "cursor": row["cursor"], "lag": lag})
                return 0
            if args.command == "unknown":
                # A DB without a ledger yet lists empty (like status
                # counts 0); a malformed ledger table raises and is
                # coordination_db_unavailable, never silently empty.
                entries = []
                truncated = False
                if "tool_ledger" in tables:
                    rows = conn.execute(
                        "SELECT key,tool,cost,state,window_start"
                        " FROM tool_ledger WHERE state='unknown'"
                        " ORDER BY key LIMIT ?",
                        (args.limit + 1,)).fetchall()
                    truncated = len(rows) > args.limit
                    entries = [
                        {"key": r["key"], "tool": r["tool"],
                         "cost": r["cost"], "state": r["state"],
                         "window_start": r["window_start"]}
                        for r in rows[:args.limit]]
                # count is rows returned, not the total unknown.
                emit({"command": "unknown", "count": len(entries),
                      "truncated": truncated, "unknown": entries})
                return 0
            if args.command == "dead":
                if args.subscription is not None:
                    known = "subscriptions" in tables and conn.execute(
                        "SELECT 1 FROM subscriptions WHERE name=?",
                        (args.subscription,)).fetchone()
                    if not known:
                        return fail("unknown_subscription")
                entries = []
                truncated = False
                if "deliveries" in tables and "outbox" in tables:
                    rows = conn.execute(
                        "SELECT d.sub, o.seq, o.event_id, o.topic,"
                        " d.attempts FROM deliveries d"
                        " JOIN outbox o ON o.seq=d.seq WHERE d.dead=1"
                        " AND (? IS NULL OR d.sub=?)"
                        " ORDER BY d.sub, o.seq LIMIT ?",
                        (args.subscription, args.subscription,
                         args.limit + 1)).fetchall()
                    truncated = len(rows) > args.limit
                    # Payloads are not shown; requeue preserves them.
                    entries = [
                        {"subscription": r["sub"], "seq": r["seq"],
                         "event_id": r["event_id"], "topic": r["topic"],
                         "attempts": r["attempts"]}
                        for r in rows[:args.limit]]
                emit({"command": "dead", "count": len(entries),
                      "truncated": truncated, "dead": entries})
                return 0
            if args.command == "prune":  # --dry-run only (ro)
                count = 0
                if {"outbox", "subscriptions", "deliveries"} <= tables:
                    # Mirrors Outbox.prune eligibility; a DB missing
                    # any of the three tables prunes nothing.
                    count = conn.execute(
                        "SELECT COUNT(*) FROM (SELECT o.seq FROM outbox o"
                        " WHERE EXISTS (SELECT 1 FROM subscriptions)"
                        " AND o.seq <= (SELECT MIN(cursor)"
                        "               FROM subscriptions)"
                        " AND NOT EXISTS (SELECT 1 FROM deliveries d"
                        "                 WHERE d.seq=o.seq"
                        "                 AND d.acked=0)"
                        " ORDER BY o.seq LIMIT ?)",
                        (args.limit,)).fetchone()[0]
                emit({"command": "prune", "dry_run": True,
                      "count": count, "limit": args.limit})
                return 0
            if args.command == "subscriptions":
                entries = []
                truncated = False
                retired = 0
                if "subscription_tombstones" in tables:
                    retired = conn.execute(
                        "SELECT COUNT(*) FROM"
                        " subscription_tombstones").fetchone()[0]
                if "subscriptions" in tables:
                    rows = conn.execute(
                        "SELECT name,cursor FROM subscriptions"
                        " ORDER BY name LIMIT ?",
                        (args.limit + 1,)).fetchall()
                    truncated = len(rows) > args.limit
                    for r in rows[:args.limit]:
                        lag = 0
                        if "outbox" in tables:
                            requeued = ""
                            params = (r["cursor"],)
                            if "deliveries" in tables and "requeued" in {
                                    x[1] for x in conn.execute(
                                        "PRAGMA table_info"
                                        "(deliveries)")}:
                                requeued = (
                                    " OR EXISTS (SELECT 1 FROM"
                                    " deliveries d WHERE d.sub=?"
                                    " AND d.seq=outbox.seq"
                                    " AND d.requeued=1"
                                    " AND d.dead=0)")
                                params = (r["cursor"], r["name"])
                            lag = conn.execute(
                                "SELECT COUNT(*) FROM outbox"
                                " WHERE seq>?" + requeued,
                                params).fetchone()[0]
                        dead = conn.execute(
                            "SELECT COUNT(*) FROM deliveries"
                            " WHERE sub=? AND dead=1",
                            (r["name"],)).fetchone()[0] \
                            if "deliveries" in tables else 0
                        entries.append({
                            "name": r["name"],
                            "cursor": r["cursor"], "lag": lag,
                            "dead_letters": dead})
                emit({"command": "subscriptions",
                      "count": len(entries),
                      "truncated": truncated,
                      "retired_names": retired,
                      "subscriptions": entries})
                return 0
            if args.command == "ledger":
                if args.state is not None and args.state not in (
                        "reserved", "settled", "released",
                        "unknown"):
                    return fail("invalid_state")
                entries = []
                truncated = False
                if "tool_ledger" in tables:
                    rows = conn.execute(
                        "SELECT key,tool,cost,state,window_start"
                        " FROM tool_ledger"
                        " WHERE (? IS NULL OR state=?)"
                        " AND (? IS NULL OR tool=?)"
                        " ORDER BY key LIMIT ?",
                        (args.state, args.state, args.tool,
                         args.tool, args.limit + 1)).fetchall()
                    truncated = len(rows) > args.limit
                    entries = [
                        {"key": r["key"], "tool": r["tool"],
                         "cost": r["cost"], "state": r["state"],
                         "window_start": r["window_start"]}
                        for r in rows[:args.limit]]
                emit({"command": "ledger", "count": len(entries),
                      "truncated": truncated, "ledger": entries})
                return 0
            if args.command == "leases":
                entries = []
                truncated = False
                if "leases" in tables:
                    now = time.time()
                    rows = conn.execute(
                        "SELECT resource,owner,token,expires_at"
                        " FROM leases ORDER BY resource LIMIT ?",
                        (args.limit + 1,)).fetchall()
                    truncated = len(rows) > args.limit
                    entries = [
                        {"resource": r["resource"],
                         "owner": r["owner"],
                         "fencing_token": r["token"],
                         "expires_at": r["expires_at"],
                         "active": r["owner"] is not None
                         and r["expires_at"] > now}
                        for r in rows[:args.limit]]
                emit({"command": "leases", "count": len(entries),
                      "truncated": truncated, "leases": entries})
                return 0
            # lease
            holder = None
            if "leases" in tables:
                row = conn.execute(
                    "SELECT owner,token,expires_at FROM leases"
                    " WHERE resource=?", (args.resource,)).fetchone()
                if row is not None and row["owner"] is not None \
                        and row["expires_at"] > time.time():
                    holder = {"owner": row["owner"],
                              "fencing_token": row["token"],
                              "expires_at": row["expires_at"]}
            emit({"command": "lease", "resource": args.resource,
                  "holder": holder})
            return 0
        finally:
            conn.close()
    except sqlite3.Error:
        return fail("coordination_db_unavailable")


def _agents(argv: list[str]) -> int:
    """List providers, or assign one task under Muse supervision."""
    import os

    from . import agents

    parser = argparse.ArgumentParser(
        prog="forgemind agents", allow_abbrev=False,
        description="Official-API agent providers; keys come from the "
                    "environment and are never stored or printed.")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list", allow_abbrev=False, help="provider status (no secrets)")
    ask_parser = sub.add_parser("ask", allow_abbrev=False,
                                help="assign one task to a provider")
    ask_parser.add_argument("provider", help="openai|anthropic|gemini|ollama|relay")
    ask_parser.add_argument("prompt", nargs="+")
    ask_parser.add_argument("--db", default="forgemind.db",
                            help="supervision ledger database")
    ask_parser.add_argument("--label", default="")
    args = parser.parse_args(argv)
    if args.command == "list":
        print(json.dumps({"providers": agents.status()}, indent=2))
        return 0
    # Interactive fallback: prompt for the key without echo, keep it only
    # in this process. Never accept a key as a command-line argument.
    env = dict(os.environ)
    info = agents.provider(args.provider)
    if info.key_env and not env.get(info.key_env) and sys.stdin.isatty():
        import getpass

        env[info.key_env] = getpass.getpass(f"{info.name} API key (not stored): ")
    try:
        with agents.Supervisor(args.db) as supervisor:
            result = supervisor.assign(args.provider, " ".join(args.prompt),
                                       label=args.label, env=env)
    except agents.AgentError as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0



def main(argv: list[str] | None = None) -> int:
    """Serve the local console or run one task and print its snapshot."""
    if argv is None:
        argv = sys.argv[1:]
    if argv[:1] == ["serve"]:
        return _serve(argv[1:])
    if argv[:1] == ["desktop"]:
        from .desktop import main as _desktop

        return _desktop(argv[1:])
    if argv[:1] == ["agents"]:
        return _agents(argv[1:])
    if argv[:1] == ["conformance"]:
        return _conformance(argv[1:])
    if argv[:1] == ["coordination"]:
        return _coordination(argv[1:])
    parser = argparse.ArgumentParser(
        prog="forgemind",
        epilog="Desktop app: forgemind desktop --help; agents: forgemind agents --help; "
               "local console: forgemind serve --help; "
               "conformance gate: forgemind conformance --help; "
               "coordination DB: forgemind coordination --help")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("prompt", nargs="+")
    parser.add_argument("--db", default="forgemind.db")
    parser.add_argument(
        "--live", action="store_true", help="use OpenAI-compatible gateway from env"
    )
    args = parser.parse_args(argv)
    controller = build_controller(
        args.db, gateway=OpenAICompatGateway() if args.live else None
    )
    try:
        try:
            submitted = controller.submit(" ".join(args.prompt))
        except ValueError:
            parser.error("provide a nonblank UTF-8 prompt of at most 262144 bytes")
        task = controller.run(submitted.id)
    finally:
        controller.repo.close()
    print(
        json.dumps(
            {
                "id": task.id,
                "status": task.status.value,
                "expert": task.expert_id,
                "result": task.result,
                "summary": task.summary,
                "tokens": task.usage.total,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0 if task.status is TaskStatus.COMPLETED else 1


if __name__ == "__main__":
    raise SystemExit(main())
