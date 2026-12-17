"""Phase 10.3 (P10-C contract): audit spool, watchdog, unknown, revoke."""
import os
import sqlite3
import tempfile
import threading
import unittest

from forgemind.audit_spool import (
    AuditSpool, Lease, RevocationRegistry, SpoolError, SpoolEvent,
    UnknownRegistry, evaluate_lease,
)
from forgemind.sandbox_policy import (
    ReservationLedger, SandboxJob, SandboxLimits, make_audit,
)

TS = "2026-12-17T00:00:00Z"
DIGEST = "a" * 64


def ev(call_id="c1", event="reserved", **kw):
    kw.setdefault("principal", "p1")
    return SpoolEvent(timestamp=TS, call_id=call_id, event=event, **kw)


def job(call_id="c1"):
    return SandboxJob(
        call_id=call_id, principal="p1", artifact_digest=DIGEST,
        policy_digest=DIGEST, backend_name="b1", level="container",
        limits=SandboxLimits(), deadline_monotonic=1000.0, generation=1)


class SpoolTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.dir.name, "audit.db")
        self.spool = AuditSpool(self.path)

    def tearDown(self):
        self.spool.close()
        self.dir.cleanup()

    def test_append_chain_and_checkpoint(self):
        r1 = self.spool.append(ev())
        r2 = self.spool.append(ev(event="started"))
        self.assertEqual((r1.seq, r2.seq), (1, 2))
        self.assertEqual(r2.prev_hash, r1.record_hash)
        result = self.spool.verify()
        self.assertTrue(result.ok)
        self.assertEqual(self.spool.checkpoint().seq, 2)
        self.assertTrue(self.spool.can_start_new_job())

    def test_reopen_persistence_call_id_not_lost(self):
        self.spool.append(ev())
        self.spool.append(ev(event="unknown"))
        self.spool.close()
        reopened = AuditSpool(self.path)
        try:
            self.assertEqual(
                [r.event.call_id for r in reopened.records()],
                ["c1", "c1"])
            self.assertTrue(reopened.verify().ok)
            registry = UnknownRegistry.restore_from_spool(reopened)
            self.assertEqual([t.call_id for t in registry.open_tickets()],
                             ["c1"])
        finally:
            reopened.close()
        self.spool = AuditSpool(self.path)  # for tearDown

    def test_duplicate_idempotent_vs_conflict(self):
        first = self.spool.append(ev())
        again = self.spool.append(ev())
        self.assertEqual(first, again)
        self.assertEqual(len(self.spool.records()), 1)
        with self.assertRaises(SpoolError) as ctx:
            self.spool.append(ev(generation=9))
        self.assertEqual(ctx.exception.code, "duplicate_conflict")
        self.assertEqual(len(self.spool.records()), 1)

    def test_bounded_fields_reject_free_text_and_controls(self):
        for kwargs in (
            {"call_id": "bad\x00id"}, {"call_id": "x" * 129},
            {"call_id": "has space"}, {"event": "Traceback: boom"},
            {"principal": "p\n1"}, {"generation": True},
            {"generation": -1}, {"artifact_digest": "XYZ"},
            {"level": "vm"}, {"duration_ms": -1},
        ):
            with self.assertRaises(SpoolError, msg=str(kwargs)):
                ev(**kwargs)
        with self.assertRaises(SpoolError):
            SpoolEvent(timestamp="t\x1b[31m", call_id="c1",
                       event="reserved", principal="p1")
        self.assertFalse(hasattr(ev(), "detail"))

    def test_tamper_detected_and_gate_closes(self):
        self.spool.append(ev())
        self.spool.append(ev(event="started"))
        conn = sqlite3.connect(self.path)
        conn.execute("UPDATE records SET canonical="
                     "replace(canonical,'p1','p2') WHERE seq=1")
        conn.commit(); conn.close()
        self.assertFalse(self.spool.verify().ok)
        self.assertFalse(self.spool.can_start_new_job())

    def test_middle_deletion_detected(self):
        for event in ("reserved", "started", "finished"):
            self.spool.append(ev(event=event))
        conn = sqlite3.connect(self.path)
        conn.execute("DELETE FROM records WHERE seq=2")
        conn.commit(); conn.close()
        self.assertFalse(self.spool.verify().ok)

    def test_truncation_detected_only_with_external_checkpoint(self):
        self.spool.append(ev())
        self.spool.append(ev(event="started"))
        checkpoint = self.spool.checkpoint()
        conn = sqlite3.connect(self.path)
        conn.execute("DELETE FROM records WHERE seq=2")
        conn.commit(); conn.close()
        # Internal chain is still self-consistent...
        self.assertTrue(self.spool.verify().ok)
        # ...but the externally kept checkpoint exposes truncation.
        result = self.spool.verify(checkpoint)
        self.assertFalse(result.ok)
        self.assertEqual(result.error_code, "truncated")

    def test_concurrent_append_unique_seqs(self):
        errors = []

        def worker(i):
            try:
                self.spool.append(ev(call_id=f"c{i}"))
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(i,))
                   for i in range(32)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        seqs = [r.seq for r in self.spool.records()]
        self.assertEqual(seqs, list(range(1, 33)))
        self.assertTrue(self.spool.verify().ok)

    def test_full_spool_gate_and_emergency_channel(self):
        spool = AuditSpool(os.path.join(self.dir.name, "small.db"),
                           max_records=1)
        try:
            spool.append(ev())
            self.assertFalse(spool.can_start_new_job())
            with self.assertRaises(SpoolError) as ctx:
                spool.append(ev(event="started"))
            self.assertEqual(ctx.exception.code, "spool_full")
            # Emergency termination still records, gate stays closed.
            spool.append_emergency(ev(event="emergency_terminated"))
            self.assertEqual(len(spool.emergency_records()), 1)
            self.assertFalse(spool.can_start_new_job())
            with self.assertRaises(SpoolError):
                spool.append_emergency(ev(event="started"))
        finally:
            spool.close()

    def test_corrupt_file_fail_closed_emergency_still_writes(self):
        bad = os.path.join(self.dir.name, "bad.db")
        with open(bad, "wb") as fh:
            fh.write(b"not a sqlite database" * 64)
        spool = AuditSpool(bad)
        try:
            self.assertFalse(spool.can_start_new_job())
            with self.assertRaises(SpoolError):
                spool.append(ev())
            spool.append_emergency(ev(event="emergency_terminated"))
            self.assertEqual(len(spool.emergency_records()), 1)
        finally:
            spool.close()

    def test_unwritable_location_fail_closed(self):
        # Parent path is a regular file: creation must fail even
        # when running as root (chmod read-only would not).
        blocker = os.path.join(self.dir.name, "blocker")
        with open(blocker, "w") as fh:
            fh.write("x")
        spool = AuditSpool(os.path.join(blocker, "audit.db"))
        try:
            self.assertFalse(spool.can_start_new_job())
            with self.assertRaises(SpoolError):
                spool.append(ev())
        finally:
            spool.close()

    def test_append_audit_record_bridge(self):
        record = make_audit(job(), "reserved", timestamp=TS)
        stored = self.spool.append_audit(record)
        self.assertEqual(stored.event.call_id, "c1")
        self.assertTrue(self.spool.verify().ok)


class WatchdogTest(unittest.TestCase):
    def lease(self):
        return Lease(call_id="c1", deadline_monotonic=100.0,
                     heartbeat_timeout_seconds=10.0,
                     issued_monotonic=0.0, issued_wall=1000.0)

    def decide(self, **kw):
        kw.setdefault("now_monotonic", 50.0)
        kw.setdefault("now_wall", 1050.0)
        kw.setdefault("last_heartbeat_monotonic", 45.0)
        return evaluate_lease(self.lease(), **kw)

    def test_continue(self):
        self.assertEqual(self.decide().action, "continue")

    def test_deadline_terminates(self):
        d = self.decide(now_monotonic=100.0, now_wall=1100.0,
                        last_heartbeat_monotonic=99.0)
        self.assertEqual((d.action, d.reason_code),
                         ("terminate", "deadline_exceeded"))

    def test_heartbeat_loss_terminates_unknown_quarantines(self):
        self.assertEqual(
            self.decide(last_heartbeat_monotonic=30.0).action,
            "terminate")
        self.assertEqual(
            self.decide(last_heartbeat_monotonic=30.0,
                        job_state="unknown").action, "quarantine")

    def test_wall_clock_rollback_and_jump_quarantine(self):
        self.assertEqual(self.decide(now_wall=900.0).action, "quarantine")
        self.assertEqual(self.decide(now_wall=1200.0).action, "quarantine")
        # Within skew tolerance still continues.
        self.assertEqual(self.decide(now_wall=1054.0).action, "continue")

    def test_monotonic_anomaly_quarantine(self):
        self.assertEqual(
            self.decide(now_monotonic=-1.0, now_wall=999.0,
                        last_heartbeat_monotonic=-1.0).action,
            "quarantine")
        self.assertEqual(
            self.decide(last_heartbeat_monotonic=60.0).action,
            "quarantine")

    def test_invalid_lease_rejected(self):
        with self.assertRaises(SpoolError):
            Lease(call_id="c1", deadline_monotonic=0.0,
                  heartbeat_timeout_seconds=10.0, issued_monotonic=0.0,
                  issued_wall=1000.0)


class UnknownTest(unittest.TestCase):
    def setUp(self):
        self.ledger = ReservationLedger(max_jobs=1)
        self.ledger.reserve(job())
        self.ledger.mark_started("c1")
        self.ledger.mark_unknown("c1", expected="started")
        self.registry = UnknownRegistry(escalation_after_seconds=100.0)
        self.registry.register("c1", ticket_id="t1",
                               since_monotonic=0.0, ledger=self.ledger)

    def test_unknown_keeps_slot(self):
        snap = self.ledger.snapshot()
        self.assertEqual(snap.active_jobs, 1)
        self.assertEqual(snap.available_jobs, 0)

    def test_register_requires_unknown_ledger_state(self):
        ledger = ReservationLedger()
        ledger.reserve(job("c2"))
        with self.assertRaises(SpoolError):
            self.registry.register("c2", ticket_id="t2",
                                   since_monotonic=0.0, ledger=ledger)

    def test_still_unknown_keeps_ticket_and_slot(self):
        ticket = self.registry.reconcile("c1", "still_unknown",
                                         ledger=self.ledger)
        self.assertIsNone(ticket.conclusion)
        self.assertEqual(ticket.attempts, 1)
        self.assertEqual(self.ledger.get("c1").state, "unknown")

    def test_terminated_attested_finishes(self):
        ticket = self.registry.reconcile("c1", "terminated_attested",
                                         ledger=self.ledger)
        self.assertEqual(ticket.conclusion, "terminated_attested")
        self.assertEqual(self.ledger.get("c1").state, "finished")
        self.assertEqual(self.ledger.snapshot().active_jobs, 0)

    def test_no_side_effect_releases(self):
        self.registry.reconcile("c1", "no_side_effect",
                                ledger=self.ledger)
        self.assertEqual(self.ledger.get("c1").state, "released")

    def test_invalid_conclusion_and_double_reconcile(self):
        with self.assertRaises(SpoolError):
            self.registry.reconcile("c1", "probably_fine")
        self.registry.reconcile("c1", "terminated_attested",
                                ledger=self.ledger)
        with self.assertRaises(SpoolError):
            self.registry.reconcile("c1", "still_unknown")

    def test_replay_always_refused_and_recorded(self):
        with tempfile.TemporaryDirectory() as tmp:
            spool = AuditSpool(os.path.join(tmp, "a.db"))
            registry = UnknownRegistry(spool=spool)
            for _ in range(2):
                with self.assertRaises(SpoolError) as ctx:
                    registry.request_replay("c1", timestamp=TS,
                                            principal="p1")
                self.assertEqual(ctx.exception.code, "replay_refused")
            self.assertEqual(registry.replay_refusals(), ("c1", "c1"))
            events = [r.event.event for r in spool.records()]
            self.assertEqual(events, ["replay_refused"])
            spool.close()

    def test_escalation_marks_but_keeps_slot(self):
        self.assertEqual(self.registry.check_escalations(50.0), ())
        newly = self.registry.check_escalations(100.0)
        self.assertEqual(len(newly), 1)
        self.assertTrue(newly[0].escalated)
        self.assertEqual(self.registry.check_escalations(200.0), ())
        self.assertEqual(self.ledger.get("c1").state, "unknown")


class RevocationTest(unittest.TestCase):
    def setUp(self):
        self.registry = RevocationRegistry()

    def check(self, action="rpc", **kw):
        kw.setdefault("session_id", "s1")
        kw.setdefault("principal", "p1")
        kw.setdefault("generation", 3)
        return self.registry.check(action=action, **kw)

    def test_not_revoked_allows_rpc(self):
        self.assertTrue(self.check())

    def test_session_principal_generation_revocation(self):
        self.registry.revoke_session("s1")
        self.assertFalse(self.check())
        self.assertTrue(self.check(session_id="s2"))
        self.registry.revoke_principal("p1")
        self.assertFalse(self.check(session_id="s2"))
        self.registry.revoke_generation(5)
        self.assertFalse(self.check(session_id="s9", principal="p9",
                                    generation=5))
        self.assertFalse(self.check(session_id="s9", principal="p9",
                                    generation=4))
        self.assertTrue(self.check(session_id="s9", principal="p9",
                                   generation=6))

    def test_cleanup_allowed_after_yank_new_calls_refused(self):
        self.registry.yank_generation(3)
        for action in ("rpc", "new_call", "egress", "file_broker"):
            self.assertFalse(self.check(action), action)
        for action in ("cleanup", "terminate", "audit_read",
                       "reconcile"):
            self.assertTrue(self.check(action), action)

    def test_unknown_action_fail_closed(self):
        self.assertFalse(self.check("teleport"))
        with self.assertRaises(SpoolError):
            self.registry.require(session_id="s1", principal="p1",
                                  generation=3, action="teleport")
        self.registry.revoke_session("s1")
        with self.assertRaises(SpoolError) as ctx:
            self.registry.require(session_id="s1", principal="p1",
                                  generation=3, action="rpc")
        self.assertEqual(ctx.exception.code, "revoked")

    def test_revocation_does_not_touch_audit(self):
        with tempfile.TemporaryDirectory() as tmp:
            spool = AuditSpool(os.path.join(tmp, "a.db"))
            spool.append(ev())
            self.registry.revoke_principal("p1")
            self.assertTrue(spool.verify().ok)
            self.assertEqual(len(spool.records()), 1)
            spool.close()


if __name__ == "__main__":
    unittest.main()
