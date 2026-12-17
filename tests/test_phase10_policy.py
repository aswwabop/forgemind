"""Phase 10-A: sandbox policy/ledger contract layer (pure logic).

No backend is executed here; container/microvm are level names in a
selection function, not implemented isolation.
"""

import threading
import unittest

from forgemind.sandbox_policy import (
    AuditRecord,
    BackendCapability,
    PolicyError,
    ReservationLedger,
    SandboxJob,
    SandboxLimits,
    SandboxPolicy,
    freeze_job,
    make_audit,
    select_backend,
)

DIGEST = "a" * 64
DIGEST2 = "b" * 64


def backend(name, level, caps=(), available=True):
    return BackendCapability(name=name, level=level,
                             capabilities=frozenset(caps), available=available)


def job(call_id="call-1", memory=256, level="container", generation=1,
        deadline=1000.0):
    return SandboxJob(
        call_id=call_id,
        principal="plugin:plugin-a",
        artifact_digest=DIGEST,
        policy_digest=DIGEST2,
        backend_name="backend-a",
        level=level,
        limits=SandboxLimits(memory_mib=memory),
        deadline_monotonic=deadline,
        generation=generation,
        plugin_id="plugin-a",
        plugin_version="1.0.0",
    )


class SelectionTests(unittest.TestCase):
    def assert_code(self, code, fn, *args, **kwargs):
        with self.assertRaises(PolicyError) as ctx:
            fn(*args, **kwargs)
        self.assertEqual(ctx.exception.code, code)

    def test_picks_weakest_sufficient(self):
        chosen = select_backend(
            host_minimum="subprocess", plugin_minimum="container",
            backends=[backend("local", "subprocess"),
                      backend("vm", "microvm"),
                      backend("box", "container")])
        self.assertEqual(chosen.name, "box")

    def test_host_minimum_wins_over_plugin(self):
        chosen = select_backend(
            host_minimum="microvm", plugin_minimum="subprocess",
            backends=[backend("box", "container"), backend("vm", "microvm")])
        self.assertEqual(chosen.name, "vm")

    def test_no_downgrade_to_local(self):
        self.assert_code(
            "no_satisfying_backend", select_backend,
            host_minimum="container", plugin_minimum="container",
            backends=[backend("local", "subprocess"),
                      backend("inproc", "trusted_inprocess")])

    def test_unavailable_backend_not_selected(self):
        self.assert_code(
            "no_satisfying_backend", select_backend,
            host_minimum="container", plugin_minimum="subprocess",
            backends=[backend("box", "container", available=False),
                      backend("local", "subprocess")])

    def test_supported_set_restricts(self):
        self.assert_code(
            "no_satisfying_backend", select_backend,
            host_minimum="subprocess", plugin_minimum="subprocess",
            supported_levels=["subprocess"],
            backends=[backend("box", "container")])

    def test_required_capability_missing_refused(self):
        self.assert_code(
            "capability_unavailable", select_backend,
            host_minimum="container", plugin_minimum="container",
            required_capabilities=["network.egress"],
            backends=[backend("box", "container"),
                      backend("local", "subprocess", ["network.egress"])])
        chosen = select_backend(
            host_minimum="container", plugin_minimum="container",
            required_capabilities=["network.egress"],
            backends=[backend("box", "container"),
                      backend("box-net", "container", ["network.egress"])])
        self.assertEqual(chosen.name, "box-net")

    def test_deterministic_tie_break(self):
        chosen = select_backend(
            host_minimum="container", plugin_minimum="container",
            backends=[backend("zeta", "container"),
                      backend("alpha", "container")])
        self.assertEqual(chosen.name, "alpha")

    def test_invalid_level_and_backend(self):
        self.assert_code("invalid_level", select_backend,
                         host_minimum="vm", plugin_minimum="container",
                         backends=[])
        self.assert_code("invalid_backend", backend, "bad name!", "container")
        self.assert_code("invalid_level", backend, "box", "hypervisor")


class JobFreezeTests(unittest.TestCase):
    def assert_code(self, code, fn, *args, **kwargs):
        with self.assertRaises(PolicyError) as ctx:
            fn(*args, **kwargs)
        self.assertEqual(ctx.exception.code, code)

    def test_freeze_job_happy_path(self):
        policy = SandboxPolicy(host_minimum="container")
        frozen = freeze_job(
            policy, call_id="call-9", principal="host",
            artifact_digest=DIGEST, policy_digest=DIGEST2,
            plugin_minimum="subprocess",
            backends=[backend("local", "subprocess"),
                      backend("box", "container")],
            limits=SandboxLimits(), deadline_monotonic=500.0, generation=3)
        self.assertEqual((frozen.backend_name, frozen.level), ("box", "container"))
        self.assertFalse(frozen.is_expired(499.0))
        self.assertTrue(frozen.is_expired(500.0))
        with self.assertRaises(Exception):
            frozen.call_id = "mutated"  # frozen dataclass

    def test_limits_above_policy_refused_not_clamped(self):
        policy = SandboxPolicy(
            host_minimum="subprocess",
            max_limits=SandboxLimits(memory_mib=512, network_bytes=0))
        self.assert_code(
            "limits_exceeded", freeze_job, policy,
            call_id="c", principal="host", artifact_digest=DIGEST,
            policy_digest=DIGEST2, plugin_minimum="subprocess",
            backends=[backend("local", "subprocess")],
            limits=SandboxLimits(memory_mib=1024),
            deadline_monotonic=1.0, generation=0)

    def test_network_requires_policy_allowance(self):
        limits = SandboxLimits(network_bytes=1024)
        policy = SandboxPolicy(
            host_minimum="subprocess",
            max_limits=SandboxLimits(network_bytes=2048), allow_network=True)
        frozen = freeze_job(
            policy, call_id="c", principal="host", artifact_digest=DIGEST,
            policy_digest=DIGEST2, plugin_minimum="subprocess",
            backends=[backend("local", "subprocess")], limits=limits,
            deadline_monotonic=1.0, generation=0)
        self.assertEqual(frozen.limits.network_bytes, 1024)
        # network ceiling without allow_network is itself invalid policy
        self.assert_code(
            "invalid_policy", SandboxPolicy,
            max_limits=SandboxLimits(network_bytes=1), allow_network=False)

    def test_id_validation_rejects_nul_whitespace_control(self):
        for bad in ("", "a b", "a\x00b", " a", "a ", "a\nb", "a/b", "x" * 129,
                    None, 42, True):
            with self.subTest(bad=bad):
                self.assert_code("invalid_job", job, call_id=bad)
        self.assert_code("invalid_job", lambda: SandboxJob(
            call_id="ok", principal="bad principal", artifact_digest=DIGEST,
            policy_digest=DIGEST2, backend_name="b", level="container",
            limits=SandboxLimits(), deadline_monotonic=1.0, generation=0))

    def test_digest_generation_deadline_validation(self):
        for kwargs in ({"deadline": 0}, {"deadline": -1.0},
                       {"deadline": float("inf")}, {"deadline": float("nan")},
                       {"generation": -1}, {"generation": True},
                       {"generation": 1.5}):
            with self.subTest(kwargs=kwargs):
                self.assert_code("invalid_job", job, **kwargs)
        self.assert_code("invalid_job", lambda: SandboxJob(
            call_id="ok", principal="host", artifact_digest="XYZ",
            policy_digest=DIGEST2, backend_name="b", level="container",
            limits=SandboxLimits(), deadline_monotonic=1.0, generation=0))

    def test_limits_validation_rejects_bool_and_overflow(self):
        for kwargs in ({"memory_mib": True}, {"memory_mib": 0},
                       {"memory_mib": 8193}, {"pids": 0},
                       {"output_bytes": 16 * 1024 * 1024 + 1},
                       {"network_bytes": -1}, {"wall_seconds": 3601}):
            with self.subTest(kwargs=kwargs):
                self.assert_code("invalid_limits", SandboxLimits, **kwargs)


class LedgerTests(unittest.TestCase):
    def assert_code(self, code, fn, *args, **kwargs):
        with self.assertRaises(PolicyError) as ctx:
            fn(*args, **kwargs)
        self.assertEqual(ctx.exception.code, code)

    def test_reserve_start_finish_frees_capacity(self):
        ledger = ReservationLedger(max_jobs=1, max_memory_mib=256)
        ledger.reserve(job("a"))
        self.assert_code("capacity_exceeded", ledger.reserve, job("b"))
        ledger.mark_started("a")
        self.assert_code("capacity_exceeded", ledger.reserve, job("b"))
        ledger.mark_finished("a")
        ledger.reserve(job("b"))
        snap = ledger.snapshot()
        self.assertEqual((snap.active_jobs, snap.active_memory_mib), (1, 256))
        self.assertEqual(dict(snap.counts)["finished"], 1)

    def test_memory_total_enforced(self):
        ledger = ReservationLedger(max_jobs=10, max_memory_mib=512)
        ledger.reserve(job("a", memory=256))
        ledger.reserve(job("b", memory=256))
        self.assert_code("capacity_exceeded", ledger.reserve,
                         job("c", memory=1))

    def test_duplicate_call_id_rejected_even_after_finish(self):
        ledger = ReservationLedger()
        ledger.reserve(job("a"))
        self.assert_code("duplicate_call_id", ledger.reserve, job("a"))
        ledger.mark_started("a")
        ledger.mark_finished("a")
        self.assert_code("duplicate_call_id", ledger.reserve, job("a"))

    def test_unknown_retains_slot_and_memory(self):
        ledger = ReservationLedger(max_jobs=1, max_memory_mib=256)
        ledger.reserve(job("a"))
        ledger.mark_started("a")
        ledger.mark_unknown("a", expected="started")
        snap = ledger.snapshot()
        self.assertEqual((snap.active_jobs, snap.available_jobs), (1, 0))
        self.assert_code("capacity_exceeded", ledger.reserve, job("b"))
        # A timeout alone never frees unknown: proofs are required.
        self.assert_code("proof_required", ledger.mark_finished, "a",
                         expected="unknown")
        self.assert_code("proof_required", ledger.release, "a",
                         expected="unknown",
                         host_attested_no_side_effect=True)
        self.assertEqual(ledger.get("a").state, "unknown")
        ledger.mark_finished("a", expected="unknown",
                             host_attested_terminated=True)
        ledger.reserve(job("b"))

    def test_release_requires_no_side_effect_attestation(self):
        ledger = ReservationLedger(max_jobs=1, max_memory_mib=256)
        ledger.reserve(job("a"))
        self.assert_code("proof_required", ledger.release, "a")
        self.assertEqual(ledger.get("a").state, "reserved")
        ledger.release("a", host_attested_no_side_effect=True)
        self.assertEqual(ledger.get("a").state, "released")
        ledger.reserve(job("b"))  # capacity refunded

    def test_illegal_transitions_change_nothing(self):
        ledger = ReservationLedger()
        ledger.reserve(job("a"))
        illegal = [
            ("reserved", "finished"), ("reserved", "reserved"),
            ("started", "started"), ("finished", "started"),
        ]
        for expected, new in illegal:
            with self.subTest(expected=expected, new=new):
                self.assert_code("invalid_transition", ledger.transition, "a",
                                 expected=expected, new=new)
                self.assertEqual(ledger.get("a").state, "reserved")
        ledger.mark_started("a")
        ledger.mark_finished("a")
        for new in ("started", "unknown", "released", "finished"):
            with self.subTest(new=new):
                self.assert_code(
                    "invalid_transition", ledger.transition, "a",
                    expected="finished", new=new,
                    host_attested_no_side_effect=True,
                    host_attested_terminated=True)
        self.assert_code("unknown_call_id", ledger.mark_started, "ghost")
        # CAS mismatch: expected state is stale.
        ledger.reserve(job("b"))
        self.assert_code("invalid_transition", ledger.transition, "b",
                         expected="started", new="finished")

    def test_ledger_full_fails_closed(self):
        ledger = ReservationLedger(max_jobs=10, max_memory_mib=8192,
                                   max_entries=2)
        ledger.reserve(job("a"))
        ledger.mark_started("a")
        ledger.mark_finished("a")
        ledger.reserve(job("b"))
        self.assert_code("ledger_full", ledger.reserve, job("c"))

    def test_concurrent_reservations_never_exceed_totals(self):
        # Design 3.10 P10-A shape: many concurrent requests, at most
        # max_jobs admitted and memory total never exceeded.
        ledger = ReservationLedger(max_jobs=4, max_memory_mib=1024)
        results = []
        lock = threading.Lock()

        def attempt(index):
            try:
                ledger.reserve(job(f"call-{index}", memory=256))
                outcome = "reserved"
            except PolicyError as exc:
                outcome = exc.code
            with lock:
                results.append(outcome)

        threads = [threading.Thread(target=attempt, args=(i,))
                   for i in range(64)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(results.count("reserved"), 4)
        self.assertEqual(results.count("capacity_exceeded"), 60)
        snap = ledger.snapshot()
        self.assertEqual((snap.active_jobs, snap.active_memory_mib), (4, 1024))

    def test_concurrent_duplicate_call_id_only_one_wins(self):
        ledger = ReservationLedger()
        outcomes = []
        lock = threading.Lock()

        def attempt():
            try:
                ledger.reserve(job("same"))
                outcome = "reserved"
            except PolicyError as exc:
                outcome = exc.code
            with lock:
                outcomes.append(outcome)

        threads = [threading.Thread(target=attempt) for _ in range(16)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(outcomes.count("reserved"), 1)
        self.assertEqual(outcomes.count("duplicate_call_id"), 15)


class AuditTests(unittest.TestCase):
    def assert_code(self, code, fn, *args, **kwargs):
        with self.assertRaises(PolicyError) as ctx:
            fn(*args, **kwargs)
        self.assertEqual(ctx.exception.code, code)

    def test_audit_record_bounded_fields_only(self):
        record = make_audit(job("a"), "reserved",
                            timestamp="2026-12-17T00:00:00Z", duration_ms=12)
        data = record.to_dict()
        self.assertEqual(
            set(data),
            {"timestamp", "call_id", "principal", "generation", "level",
             "reason_code", "artifact_digest", "policy_digest",
             "reserved_memory_mib", "duration_ms", "plugin_id",
             "plugin_version"})
        for forbidden in ("code", "stdout", "stderr", "secret", "config"):
            self.assertNotIn(forbidden, data)
        self.assertFalse(hasattr(record, "stdout"))

    def test_audit_rejects_free_form_reason_and_control_chars(self):
        self.assert_code("invalid_audit", make_audit, job("a"),
                         "plugin printed something", timestamp="t")
        self.assert_code("invalid_audit", make_audit, job("a"), "reserved",
                         timestamp="2026\ninjected")
        self.assert_code("invalid_audit", make_audit, job("a"), "reserved",
                         timestamp="t", duration_ms=-1)
        with self.assertRaises(TypeError):
            AuditRecord(timestamp="t", call_id="a", principal="host",
                        generation=0, level="container", reason_code="reserved",
                        artifact_digest=DIGEST, policy_digest=DIGEST2,
                        reserved_memory_mib=1, stdout="nope")


if __name__ == "__main__":
    unittest.main()
