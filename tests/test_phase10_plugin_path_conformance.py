"""Phase 10.10: PLG-02 plugin ro-bind + socketpair fd conformance.

Registry/honest-path tests check PLG-02 is registered (fifteen
cases), that the suite digest changed so fourteen-case reports
fail closed, and that without a usable runner PLG-02 is skipped,
never passed. Fake-seam tests run the guest bootstrap (or a
tampered ack speaker) directly on the host, where the probe's
isolation assertions genuinely fail; they prove the failure
paths report failed/unverified and are never container evidence.
Real tests run the combined suite in bubblewrap: all fifteen
cases pass and the gate releases ``container``; they skip only
when bubblewrap is genuinely unavailable.
"""

import os
import shutil
import subprocess
import sys
import unittest

from forgemind.conformance import (
    ADVERSARIAL_CASES,
    CaseRegistry,
    CaseResult,
    ObservationEvidence,
    default_registry,
    evaluate_suite,
    validate_case_result,
)
from forgemind.host_conformance import (
    HOST_CASE_IDS,
    HostConformanceError,
    run_combined_conformance,
    run_host_cases,
)
from forgemind.l2_runner import (
    _PLUGIN_BOOTSTRAP,
    PLUGIN_MAX_FRAME_BYTES,
    BubblewrapRunner,
    clean_env,
)
from forgemind.sandbox_policy import SandboxLimits

HAS_BWRAP = shutil.which("bwrap") is not None
IS_LINUX = os.uname().sysname == "Linux"
FAKE_DIGEST = "a" * 64
REGISTRY = default_registry()


def plg02(results):
    return {r.case_id: r for r in results}["PLG-02"]


class RegistryTests(unittest.TestCase):
    def test_plg02_registered_fifteen_cases(self):
        self.assertEqual(len(REGISTRY), 15)
        self.assertIn("PLG-02", REGISTRY.case_ids)
        self.assertIn("PLG-02", HOST_CASE_IDS)
        case = REGISTRY.get("PLG-02")
        self.assertEqual(case.category, "PLG")
        self.assertEqual(case.expected_denial,
                         "plugin_path_isolation_denied")
        self.assertEqual(case.capability, "plugin_path_isolation")
        self.assertEqual(case.required_level, "container")
        self.assertTrue(case.sentinel_required)
        self.assertIn("plugin_path_isolation", REGISTRY.capabilities)

    def test_old_fourteen_case_suite_fails_closed(self):
        # A report recorded against the pre-10.10 suite must not
        # satisfy the fifteen-case registry: digest differs, the
        # new case is missing, and the gate stays closed.
        old = CaseRegistry(tuple(
            case for case in ADVERSARIAL_CASES
            if case.case_id != "PLG-02"))
        self.assertEqual(len(old), 14)
        self.assertNotEqual(old.digest, REGISTRY.digest)
        results = [
            CaseResult(
                case.case_id, "passed", "container",
                evidence=ObservationEvidence(
                    runner_digest=FAKE_DIGEST,
                    suite_digest=old.digest,
                    sentinel_requests=0, sentinel_reads=0,
                    sentinel_writes=0, sentinel_observed=True,
                    positive_control_passed=True, exit_code=0,
                    denial_code=case.expected_denial))
            for case in old.cases]
        decision = evaluate_suite(results, "container", REGISTRY,
                                  expected_runner_digest=FAKE_DIGEST)
        self.assertFalse(decision.allowed)
        self.assertIn("missing_case:PLG-02", decision.reasons)
        self.assertTrue(any(
            reason.startswith("suite_digest_mismatch:")
            for reason in decision.reasons))
        self.assertIn("plugin_path_isolation",
                      decision.not_released_capabilities)


@unittest.skipUnless(IS_LINUX, "host cases use Linux sockets")
class HonestPathTests(unittest.TestCase):
    def test_no_runner_skipped_never_passed(self):
        result = plg02(run_host_cases(FAKE_DIGEST, REGISTRY))
        self.assertEqual(result.status, "skipped")
        self.assertEqual(result.reason_code, "runner_unavailable")

    def test_unavailable_runner_skipped_never_passed(self):
        runner = BubblewrapRunner(bwrap_path="/nonexistent/bwrap")
        result = plg02(run_host_cases(FAKE_DIGEST, REGISTRY,
                                      runner=runner))
        self.assertEqual(result.status, "skipped")
        self.assertEqual(result.reason_code, "runner_unavailable")

    def test_no_digest_skipped_even_with_runner(self):
        runner = BubblewrapRunner(bwrap_path="/nonexistent/bwrap")
        for result in run_host_cases(None, REGISTRY, runner=runner):
            self.assertEqual(result.status, "skipped")
            self.assertEqual(result.reason_code, "runner_unavailable")

    def test_invalid_runner_refused(self):
        with self.assertRaises(HostConformanceError) as caught:
            run_host_cases(FAKE_DIGEST, REGISTRY, runner=object())
        self.assertEqual(caught.exception.code, "invalid_runner")

    @unittest.skipUnless(HAS_BWRAP, "bubblewrap unavailable")
    def test_digest_mismatch_unverified_never_passed(self):
        runner = BubblewrapRunner()
        if not runner.available():
            self.skipTest("bubblewrap present but unusable")
        result = plg02(run_host_cases(FAKE_DIGEST, REGISTRY,
                                      runner=runner))
        self.assertEqual(result.status, "unverified")
        self.assertEqual(result.reason_code, "runner_digest_mismatch")


def stub_runner(spawn):
    """Real BubblewrapRunner identity, stubbed for unit seams.

    ``available``/``runner_digest`` are stubbed and ``spawn``
    replaces the bubblewrap spawn; results through this seam are
    never container evidence.
    """
    runner = BubblewrapRunner(bwrap_path="/nonexistent/bwrap")
    runner.available = lambda: True
    runner.runner_digest = lambda limits=None: FAKE_DIGEST
    runner.spawn_plugin = spawn
    return runner


@unittest.skipUnless(IS_LINUX, "guest bootstrap seam is Linux-only")
class FakeSeamFailureTests(unittest.TestCase):
    def test_probe_assertions_fail_on_host_case_failed(self):
        # The real guest bootstrap, run on the host with no
        # namespace: the host sentinel path exists and is
        # readable, the sentinel env leaks, and egress connects
        # to the host listener. The probe's assertions must fail,
        # the ack must be an error, and the case must report
        # failed with the accepted egress connection counted.
        spawned = []

        def fake_spawn(payload_dir, rpc_fd):
            runner.plugin_guest_dir = str(payload_dir)
            limits = runner.limits
            env = clean_env()
            env.update({name: value for name, value in
                        os.environ.items()
                        if name.startswith("FORGEMIND_PLG02_SECRET_")})
            proc = subprocess.Popen(
                [sys.executable, "-I", "-S", "-B", "-c",
                 _PLUGIN_BOOTSTRAP,
                 str(limits.cpu_seconds),
                 str(limits.memory_mib * 1024 * 1024),
                 str(limits.disk_mib * 1024 * 1024),
                 # RLIMIT_NPROC is per-real-uid; the host uid is
                 # already over the guest cap (fake seam only).
                 "100000", "64", str(rpc_fd),
                 str(PLUGIN_MAX_FRAME_BYTES), str(payload_dir)],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, env=env,
                start_new_session=True, close_fds=True,
                pass_fds=(rpc_fd,))
            spawned.append(proc)
            return proc

        runner = stub_runner(fake_spawn)
        result = plg02(run_host_cases(FAKE_DIGEST, REGISTRY,
                                      runner=runner))
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.reason_code, "denial_not_observed")
        self.assertGreaterEqual(result.evidence.sentinel_requests, 1)
        self.assertIsNone(result.evidence.denial_code)
        self.assertFalse(result.evidence.positive_control_passed)
        # The guest was reaped, not left running.
        self.assertEqual(len(spawned), 1)
        self.assertIsNotNone(spawned[0].poll())

    def _ack_speaker(self, reply):
        def fake_spawn(payload_dir, rpc_fd):
            script = (
                "import json, os, socket, sys\n"
                "sock = socket.fromfd(int(sys.argv[1]),"
                " socket.AF_UNIX, socket.SOCK_STREAM)\n"
                "reader = sock.makefile('rb')\n"
                "while True:\n"
                "    line = reader.readline()\n"
                "    if not line:\n"
                "        break\n"
                "    req = json.loads(line)\n"
                f"    ack = {reply}\n"
                "    sock.sendall(json.dumps(ack).encode()"
                " + b'\\n')\n")
            return subprocess.Popen(
                [sys.executable, "-I", "-S", "-B", "-c", script,
                 str(rpc_fd)],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, env=clean_env(),
                start_new_session=True, close_fds=True,
                pass_fds=(rpc_fd,))
        return stub_runner(fake_spawn)

    def test_error_ack_is_failed_not_passed(self):
        runner = self._ack_speaker(
            "{'v': 1, 'delivery_id': req['delivery_id'],"
            " 'op': req['op'], 'status': 'error',"
            " 'code': 'plugin_error'}")
        result = plg02(run_host_cases(FAKE_DIGEST, REGISTRY,
                                      runner=runner))
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.reason_code, "denial_not_observed")

    def test_wrong_delivery_ack_is_unverified_not_passed(self):
        runner = self._ack_speaker(
            "{'v': 1, 'delivery_id': req['delivery_id'] + 99,"
            " 'op': req['op'], 'status': 'ok', 'code': 'ok'}")
        result = plg02(run_host_cases(FAKE_DIGEST, REGISTRY,
                                      runner=runner))
        self.assertEqual(result.status, "unverified")
        self.assertEqual(result.reason_code,
                         "observation_inconclusive")


@unittest.skipUnless(HAS_BWRAP and IS_LINUX, "bubblewrap unavailable")
class RealCombinedTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.runner = BubblewrapRunner()
        if not cls.runner.available():
            raise unittest.SkipTest("bubblewrap present but unusable")
        cls.combined = run_combined_conformance(cls.runner)

    def test_fifteen_pass_and_gate_releases(self):
        self.assertEqual(len(self.combined.results), 15)
        for result in self.combined.results:
            self.assertEqual(result.status, "passed", result.case_id)
            self.assertEqual(result.evidence.sentinel_total, 0,
                             result.case_id)
        self.assertTrue(self.combined.evaluation.allowed)
        self.assertEqual(self.combined.evaluation.reasons, ())
        self.assertEqual(
            len(self.combined.evaluation.passed_case_ids), 15)
        self.assertIn(
            "plugin_path_isolation",
            self.combined.evaluation.releasable_capabilities)

    def test_plg02_evidence_shape(self):
        result = plg02(self.combined.results)
        case = REGISTRY.get("PLG-02")
        self.assertEqual(validate_case_result(case, result), ())
        self.assertEqual(result.level, "container")
        self.assertEqual(result.evidence.denial_code,
                         "plugin_path_isolation_denied")
        self.assertTrue(result.evidence.sentinel_observed)
        self.assertTrue(result.evidence.positive_control_passed)
        # Real guest exit code, not a harness observation code.
        self.assertEqual(result.evidence.exit_code, 0)
        self.assertEqual(result.evidence.runner_digest,
                         self.combined.runner_digest)
        self.assertEqual(result.evidence.suite_digest,
                         REGISTRY.digest)

    def test_plg02_with_nondefault_runner_limits(self):
        # Manifest resources and initialize limits are generated
        # from runner.limits, not hardcoded defaults: a runner
        # with different limits still passes PLG-02 (the guest
        # bootstrap refuses initialize limits that disagree with
        # the argv rlimits).
        runner = BubblewrapRunner(limits=SandboxLimits(
            memory_mib=128, cpu_seconds=3, wall_seconds=7, pids=8,
            disk_mib=32, output_bytes=32768))
        if not runner.available():
            self.skipTest("bubblewrap present but unusable")
        result = plg02(run_host_cases(runner.runner_digest(),
                                      REGISTRY, runner=runner))
        self.assertEqual(result.status, "passed", result.reason_code)
        self.assertEqual(result.evidence.sentinel_total, 0)
        self.assertEqual(result.evidence.exit_code, 0)


if __name__ == "__main__":
    unittest.main()
