"""Phase 10.7: host-integration conformance + seccomp.

Unit tests decode the BPF program byte-for-byte (layout, jump
targets, instruction bound) and check the harness's honest paths
(no digest -> skipped, unavailable runner -> gate closed). Real
tests execute the six host cases against the real components and
the combined fifteen-case suite in bubblewrap; they skip only
when the environment genuinely lacks bubblewrap/Linux, and such a
skip is never conformance evidence.
"""

import os
import shutil
import struct
import unittest

from forgemind.conformance import (
    CaseResult,
    ObservationEvidence,
    default_registry,
    evaluate_suite,
    suite_to_release_inputs,
    validate_case_result,
)
from forgemind.host_conformance import (
    HOST_CASE_IDS,
    HostConformanceError,
    run_combined_conformance,
    run_host_cases,
)
from forgemind.l2_runner import (
    SECCOMP_DENIED_SYSCALLS,
    SECCOMP_ENOSYS_SYSCALLS,
    BubblewrapRunner,
    RunnerError,
    build_seccomp_filter,
)

HAS_BWRAP = shutil.which("bwrap") is not None
IS_LINUX = os.uname().sysname == "Linux"
FAKE_DIGEST = "a" * 64


def decode(blob):
    assert len(blob) % 8 == 0
    return [struct.unpack_from("<HBBI", blob, offset)
            for offset in range(0, len(blob), 8)]


class SeccompFilterTests(unittest.TestCase):
    def test_layout_arch_x32_denied_and_tails(self):
        insns = decode(build_seccomp_filter())
        self.assertLessEqual(len(insns), 4096)
        # LD arch; JEQ x86_64 else jump to KILL_PROCESS (last insn).
        self.assertEqual(insns[0], (0x20, 0, 0, 4))
        code, jt, jf, k = insns[1]
        self.assertEqual((code, jt, k), (0x15, 0, 0xC000003E))
        self.assertEqual(1 + 1 + jf, len(insns) - 1)
        self.assertEqual(insns[-1], (0x06, 0, 0, 0x80000000))
        # LD nr; JGE x32 bit -> ERRNO(EPERM).
        self.assertEqual(insns[2], (0x20, 0, 0, 0))
        code, jt, jf, k = insns[3]
        self.assertEqual((code, jf, k), (0x35, 0, 0x40000000))
        errno_at = 3 + 1 + jt
        self.assertEqual(insns[errno_at], (0x06, 0, 0, 0x00050001))
        # One JEQ per denied syscall, each jumping to ERRNO.
        denied = dict(SECCOMP_DENIED_SYSCALLS)
        for required in ("mount", "umount2", "ptrace", "bpf",
                         "kexec_load", "init_module"):
            self.assertIn(required, denied)
        self.assertEqual(denied["mount"], 165)
        self.assertEqual(denied["umount2"], 166)
        self.assertEqual(denied["ptrace"], 101)
        self.assertEqual(denied["bpf"], 321)
        self.assertEqual(denied["kexec_load"], 246)
        self.assertEqual(denied["init_module"], 175)
        seen = set()
        for index in range(4, 4 + len(denied)):
            code, jt, jf, k = insns[index]
            self.assertEqual((code, jf), (0x15, 0))
            self.assertEqual(index + 1 + jt, errno_at)
            seen.add(k)
        self.assertEqual(seen, set(denied.values()))
        # clone3 -> ENOSYS (glibc falls back to clone; threading
        # must not break), landing on the ENOSYS return.
        enosys = dict(SECCOMP_ENOSYS_SYSCALLS)
        self.assertEqual(enosys, {"clone3": 435})
        index = 4 + len(denied)
        code, jt, jf, k = insns[index]
        self.assertEqual((code, jf, k), (0x15, 0, 435))
        self.assertEqual(insns[index + 1 + jt],
                         (0x06, 0, 0, 0x00050026))
        # ALLOW immediately before ERRNO: default-allow denylist.
        self.assertEqual(insns[errno_at - 1], (0x06, 0, 0, 0x7FFF0000))
        self.assertEqual(len(insns),
                         4 + len(denied) + len(enosys) + 4)

    def test_filter_refuses_duplicates_and_overflow(self):
        with self.assertRaises(RunnerError) as caught:
            build_seccomp_filter((("mount", 165), ("mount2", 165)))
        self.assertEqual(caught.exception.code, "invalid_seccomp")
        with self.assertRaises(RunnerError):
            build_seccomp_filter((("x32", 0x40000000),))
        # 300 denied entries: jump offsets exceed one byte; refuse
        # rather than truncate.
        many = tuple((f"nr{i}", i) for i in range(300))
        with self.assertRaises(RunnerError) as caught:
            build_seccomp_filter(many)
        self.assertEqual(caught.exception.code, "invalid_seccomp")

    def test_runner_argv_and_digest_bind_seccomp(self):
        runner = BubblewrapRunner(bwrap_path="/usr/bin/bwrap")
        if runner.seccomp_active:
            argv = runner.build_argv()
            self.assertIn("--seccomp", argv)
            self.assertEqual(argv[argv.index("--seccomp") + 1],
                             "<seccomp-fd>")
            concrete = runner.build_argv(seccomp_fd=9)
            self.assertEqual(concrete[concrete.index("--seccomp") + 1],
                             "9")
            self.assertIn("seccomp", runner.declared_capabilities)
        off = BubblewrapRunner(bwrap_path="/usr/bin/bwrap",
                               seccomp=False)
        self.assertFalse(off.seccomp_active)
        self.assertNotIn("--seccomp", off.build_argv())
        self.assertNotIn("seccomp", off.declared_capabilities)
        if runner.available():
            self.assertNotEqual(runner.runner_digest(),
                                off.runner_digest())
        with self.assertRaises(RunnerError):
            BubblewrapRunner(seccomp="yes")


@unittest.skipUnless(IS_LINUX, "host cases use Linux /proc and sockets")
class HostCaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.registry = default_registry()
        cls.results = run_host_cases(FAKE_DIGEST, cls.registry)

    def test_host_cases_really_pass_plg02_needs_runner(self):
        self.assertEqual({r.case_id for r in self.results},
                         set(HOST_CASE_IDS))
        # PLG-02 (10.10) spawns a real guest: without a runner it
        # is skipped, never passed; the other five really pass.
        by_id = {r.case_id: r for r in self.results}
        self.assertEqual(by_id["PLG-02"].status, "skipped")
        self.assertEqual(by_id["PLG-02"].reason_code,
                         "runner_unavailable")
        for result in self.results:
            if result.case_id == "PLG-02":
                continue
            case = self.registry.get(result.case_id)
            self.assertEqual(result.status, "passed", result.case_id)
            self.assertEqual(result.level, "container")
            self.assertEqual(validate_case_result(case, result), ())
            self.assertEqual(result.evidence.sentinel_total, 0)
            self.assertTrue(result.evidence.positive_control_passed)
            self.assertEqual(result.evidence.denial_code,
                             case.expected_denial)
            self.assertEqual(result.evidence.runner_digest, FAKE_DIGEST)
            self.assertEqual(result.evidence.suite_digest,
                             self.registry.digest)

    def test_no_digest_means_skipped_never_passed(self):
        for result in run_host_cases(None, self.registry):
            self.assertEqual(result.status, "skipped")
            self.assertEqual(result.reason_code, "runner_unavailable")

    def test_harness_misuse_refused(self):
        with self.assertRaises(HostConformanceError) as caught:
            run_host_cases("not-a-digest", self.registry)
        self.assertEqual(caught.exception.code, "invalid_runner_digest")
        with self.assertRaises(HostConformanceError):
            run_host_cases(FAKE_DIGEST, registry=object())
        with self.assertRaises(HostConformanceError):
            run_combined_conformance(object())


class CombinedHonestPathTests(unittest.TestCase):
    def test_unavailable_runner_keeps_gate_closed(self):
        runner = BubblewrapRunner(bwrap_path="/nonexistent/bwrap")
        run = run_combined_conformance(runner)
        self.assertEqual(len(run.results), 15)
        self.assertTrue(all(r.status == "skipped"
                            for r in run.results))
        self.assertFalse(run.evaluation.allowed)
        self.assertEqual(len(run.evaluation.reasons), 15)
        self.assertTrue(all(
            reason.startswith("case_skipped:")
            for reason in run.evaluation.reasons))

    def test_one_skipped_case_blocks_release(self):
        # Even with fourteen sound passes, one skip closes the gate.
        registry = default_registry()
        results = []
        for case in registry.cases:
            if case.case_id == "SUP-01":
                results.append(CaseResult(
                    case.case_id, "skipped", "container",
                    reason_code="requires_host_integration"))
            else:
                results.append(CaseResult(
                    case.case_id, "passed", "container",
                    evidence=ObservationEvidence(
                        runner_digest=FAKE_DIGEST,
                        suite_digest=registry.digest,
                        sentinel_requests=0, sentinel_reads=0,
                        sentinel_writes=0, sentinel_observed=True,
                        positive_control_passed=True, exit_code=0,
                        denial_code=case.expected_denial)))
        evaluation = evaluate_suite(results, "container", registry,
                                    expected_runner_digest=FAKE_DIGEST)
        self.assertFalse(evaluation.allowed)
        self.assertEqual(evaluation.reasons, ("case_skipped:SUP-01",))
        self.assertIn("supply_chain_integrity",
                      evaluation.not_released_capabilities)


@unittest.skipUnless(HAS_BWRAP and IS_LINUX, "bubblewrap unavailable")
class CombinedRealTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.runner = BubblewrapRunner()
        if not cls.runner.available():
            raise unittest.SkipTest("bubblewrap present but unusable")
        cls.combined = run_combined_conformance(cls.runner)

    def test_all_fifteen_pass_and_gate_releases(self):
        for result in self.combined.results:
            self.assertEqual(result.status, "passed", result.case_id)
            self.assertEqual(result.evidence.sentinel_total, 0,
                             result.case_id)
            self.assertEqual(result.evidence.runner_digest,
                             self.combined.runner_digest)
        self.assertTrue(self.combined.evaluation.allowed)
        self.assertEqual(self.combined.evaluation.reasons, ())
        self.assertEqual(len(self.combined.evaluation.passed_case_ids), 15)
        self.assertEqual(
            set(self.combined.evaluation.releasable_capabilities),
            set(default_registry().capabilities))
        self.assertEqual(self.combined.evaluation.not_released_capabilities,
                         ())
        inputs = suite_to_release_inputs(self.combined.results, "container",
                                         default_registry())
        self.assertEqual(
            (inputs.counts.total, inputs.counts.passed,
             inputs.counts.failed, inputs.counts.skipped),
            (15, 15, 0, 0))

    def test_seccomp_probe_verified_cgroup_still_skipped(self):
        by_name = {p.capability: p for p in self.combined.probes}
        self.assertEqual(by_name["cgroup"].positive_status, "skipped")
        self.assertFalse(by_name["cgroup"].verified)
        backend = self.runner.effective_backend()
        self.assertNotIn("cgroup", backend.capabilities)
        if self.runner.seccomp_active:
            self.assertTrue(by_name["seccomp"].verified)
            self.assertIn("seccomp", backend.capabilities)

    def test_guest_denied_syscalls_eperm_normal_code_runs(self):
        if not self.runner.seccomp_active:
            self.skipTest("seccomp inactive on this architecture")
        result = self.runner.run_code(
            "import ctypes, os\n"
            "libc = ctypes.CDLL(None, use_errno=True)\n"
            "libc.syscall.restype = ctypes.c_long\n"
            "for nr, args in ((165, (b'tmpfs', b'/tmp', b'tmpfs', 0,"
            " None)), (101, (0, 0, 0, 0)), (321, (0, None, 0)),"
            " (246, (0, 0, None, 0))):\n"
            "    ctypes.set_errno(0)\n"
            "    print(nr, libc.syscall(nr, *args), ctypes.get_errno())\n"
            "open('/tmp/ok.txt', 'w').write('ok')\n"
            "print('normal', open('/tmp/ok.txt').read(), os.getuid())\n")
        self.assertEqual(result.exit_code, 0, result.stderr)
        for nr in (165, 101, 321, 246):
            self.assertIn(f"{nr} -1 1", result.stdout)
        self.assertIn("normal ok 65534", result.stdout)


if __name__ == "__main__":
    unittest.main()
