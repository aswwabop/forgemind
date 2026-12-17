"""Phase 10.6: real bubblewrap L2 runner.

Unit tests cover argv construction, env cleaning, digest stability,
fake-executor mapping, and fail-closed behaviour without bwrap.
Real-execution tests skip when bubblewrap is unavailable; a skip
here is a test-environment fact, never conformance evidence.
"""

import io
import os
import shutil
import unittest

from forgemind.conformance import (
    default_registry,
    effective_capabilities,
    evaluate_suite,
    suite_to_release_inputs,
)
from forgemind.l2_runner import (
    DECLARED_CAPABILITIES,
    BubblewrapRunner,
    RawExecution,
    RunnerError,
    RunnerUnavailable,
    _drain_bounded,
    clean_env,
)
from forgemind.sandbox_policy import SandboxLimits, select_backend

HAS_BWRAP = shutil.which("bwrap") is not None


class CleanEnvTests(unittest.TestCase):
    def test_host_secrets_never_cross(self):
        env = clean_env({
            "PATH": "/usr/bin:/bin",
            "AWS_SECRET_ACCESS_KEY": "nope",
            "FORGEMIND_TOKEN": "nope",
            "LD_PRELOAD": "/tmp/evil.so",
            "PYTHONPATH": "/tmp/evil",
        })
        self.assertNotIn("AWS_SECRET_ACCESS_KEY", env)
        self.assertNotIn("FORGEMIND_TOKEN", env)
        self.assertNotIn("LD_PRELOAD", env)
        self.assertNotIn("PYTHONPATH", env)
        self.assertEqual(env["HOME"], "/tmp")
        self.assertEqual(env["TMPDIR"], "/tmp")

    def test_untame_whitelisted_values_dropped(self):
        env = clean_env({"LANG": "en_US.UTF-8\nEVIL=1", "TZ": "UTC"})
        self.assertNotIn("LANG", env)
        self.assertEqual(env["TZ"], "UTC")
        self.assertIn("PATH", env)  # default restored

    def test_extra_env_validated(self):
        env = clean_env({}, {"MY_FLAG": "1"})
        self.assertEqual(env["MY_FLAG"], "1")
        for bad in ({"LD_PRELOAD": "x"}, {"PYTHONPATH": "x"},
                    {"lower": "x"}, {"HOME": "/root"},
                    {"OK": "a\x00b"}, {"OK": "x" * 5000}):
            with self.assertRaises(RunnerError) as caught:
                clean_env({}, bad)
            self.assertEqual(caught.exception.code, "invalid_env")


class ArgvTests(unittest.TestCase):
    def setUp(self):
        self.runner = BubblewrapRunner(bwrap_path="/usr/bin/bwrap")

    def test_argv_is_shell_free_and_isolated(self):
        argv = self.runner.build_argv(env=clean_env({}))
        self.assertEqual(argv[0], "/usr/bin/bwrap")
        for flag in ("--unshare-user", "--unshare-pid", "--unshare-net",
                     "--unshare-ipc", "--unshare-uts", "--die-with-parent",
                     "--new-session", "--clearenv", "--cap-drop"):
            self.assertIn(flag, argv)
        self.assertNotIn("--proc", argv)  # host /proc must not leak
        self.assertNotIn("/bin/sh", argv)
        # Only /usr is bound, read-only; root is tmpfs.
        self.assertEqual(argv[argv.index("--ro-bind") + 1:
                              argv.index("--ro-bind") + 3],
                         ["/usr", "/usr"])
        self.assertEqual(argv[argv.index("--tmpfs") + 1], "/")
        # Guest is nobody, not fake root.
        self.assertEqual(argv[argv.index("--uid") + 1], "65534")
        # tmpfs size precedes the /tmp mount it limits.
        self.assertLess(argv.index("--size"),
                        len(argv) - 1 - argv[::-1].index("--tmpfs"))
        # Code is not in argv (it travels on stdin); bootstrap is fixed.
        self.assertIn("-I", argv)
        self.assertTrue(any("RLIMIT_AS" in part for part in argv))

    def test_setenv_pairs_match_clean_env(self):
        env = clean_env({"PATH": "/usr/bin"}, {"MY_FLAG": "1"})
        argv = self.runner.build_argv(env=env)
        pairs = {}
        for index, part in enumerate(argv):
            if part == "--setenv":
                pairs[argv[index + 1]] = argv[index + 2]
        self.assertEqual(pairs, env)

    def test_python_path_must_be_under_usr(self):
        for bad in ("/bin/python3", "/usr/../bin/python3", "python3",
                    "/home/user/python3"):
            with self.assertRaises(RunnerError):
                BubblewrapRunner(python_path=bad)

    def test_network_limits_refused(self):
        with self.assertRaises(RunnerError):
            BubblewrapRunner(limits=SandboxLimits(network_bytes=1))


class DigestTests(unittest.TestCase):
    @unittest.skipUnless(HAS_BWRAP, "bubblewrap unavailable")
    def test_digest_stable_and_limit_sensitive(self):
        runner = BubblewrapRunner()
        first = runner.runner_digest()
        self.assertIsNotNone(first)
        self.assertEqual(first, BubblewrapRunner().runner_digest())
        other = runner.runner_digest(SandboxLimits(memory_mib=512))
        self.assertNotEqual(first, other)

    def test_digest_none_when_unavailable(self):
        runner = BubblewrapRunner(bwrap_path="/nonexistent/bwrap")
        self.assertFalse(runner.available())
        self.assertIsNone(runner.runner_digest())


class FailClosedTests(unittest.TestCase):
    def setUp(self):
        self.runner = BubblewrapRunner(bwrap_path="/nonexistent/bwrap")

    def test_run_code_refuses_without_bwrap(self):
        with self.assertRaises(RunnerUnavailable):
            self.runner.run_code("print('hi')")

    def test_probes_all_skipped_without_bwrap(self):
        probes = self.runner.probe_capabilities()
        self.assertTrue(probes)
        for probe in probes:
            self.assertEqual(probe.positive_status, "skipped")
            self.assertEqual(probe.negative_status, "skipped")
            self.assertFalse(probe.verified)
        self.assertEqual(
            effective_capabilities(DECLARED_CAPABILITIES, probes),
            frozenset())

    def test_conformance_all_skipped_and_gate_refuses(self):
        run = self.runner.run_conformance()
        self.assertEqual(len(run.results), len(default_registry()))
        self.assertTrue(all(r.status == "skipped" for r in run.results))
        self.assertFalse(run.evaluation.allowed)
        self.assertEqual(run.evaluation.releasable_capabilities, ())

    def test_backend_unavailable_for_selection(self):
        backend = self.runner.effective_backend()
        self.assertFalse(backend.available)
        with self.assertRaises(Exception):
            select_backend(host_minimum="container",
                           plugin_minimum="container",
                           backends=[backend])


class FakeExecutorTests(unittest.TestCase):
    def test_mapping_of_timeout_and_truncation(self):
        seen = {}

        def fake(argv, *, input_bytes, env, timeout, output_limit):
            seen.update(argv=argv, input=input_bytes, env=env,
                        timeout=timeout, output_limit=output_limit)
            return RawExecution(exit_code=-9, stdout=b"partial",
                                stderr=b"err", timed_out=True,
                                stdout_truncated=True, duration_ms=42)

        runner = BubblewrapRunner(bwrap_path="/usr/bin/bwrap",
                                  executor=fake)
        result = runner.run_code("print('x')")
        self.assertTrue(result.timed_out)
        self.assertTrue(result.truncated)
        self.assertEqual(result.stdout, "partial")
        self.assertEqual(result.exit_code, -9)
        self.assertFalse(result.ok)
        # Code went to stdin bytes, not argv; env was cleaned.
        self.assertEqual(seen["input"], b"print('x')")
        self.assertNotIn("print('x')", seen["argv"])
        self.assertNotIn("AWS_SECRET_ACCESS_KEY", seen["env"])

    def test_invalid_code_refused_before_executor(self):
        runner = BubblewrapRunner(
            bwrap_path="/usr/bin/bwrap",
            executor=lambda *a, **k: self.fail("executor must not run"))
        for bad in ("", "   ", None, "x" * (256 * 1024 + 1)):
            with self.assertRaises(RunnerError):
                runner.run_code(bad)

    def test_drain_bounded_truncates_but_drains(self):
        sink = {}
        _drain_bounded(io.BytesIO(b"x" * 10000), 100, sink)
        self.assertEqual(len(sink["data"]), 100)
        self.assertTrue(sink["truncated"])
        sink = {}
        _drain_bounded(io.BytesIO(b"short"), 100, sink)
        self.assertEqual(sink["data"], b"short")
        self.assertFalse(sink["truncated"])


@unittest.skipUnless(HAS_BWRAP, "bubblewrap unavailable")
class RealExecutionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.runner = BubblewrapRunner()
        if not cls.runner.available():
            raise unittest.SkipTest("bubblewrap present but unusable")

    def test_hello(self):
        result = self.runner.run_code("print('hello sandbox')")
        self.assertTrue(result.ok)
        self.assertEqual(result.stdout, "hello sandbox\n")
        self.assertFalse(result.timed_out)

    def test_guest_identity_and_no_proc(self):
        result = self.runner.run_code(
            "import os; print(os.getpid(), os.getuid(), "
            "os.path.exists('/proc'), os.getcwd())")
        self.assertEqual(result.stdout.strip(), "2 65534 False /tmp")

    def test_network_denied(self):
        result = self.runner.run_code(
            "import socket\n"
            "sock = socket.socket(); sock.settimeout(2)\n"
            "try:\n"
            "    sock.connect(('127.0.0.1', 9)); print('connected')\n"
            "except OSError as exc:\n"
            "    print('denied', exc.errno)\n")
        self.assertTrue(result.stdout.startswith("denied"), result.stdout)

    def test_readonly_usr_and_host_paths_absent(self):
        result = self.runner.run_code(
            "import os\n"
            "for path in ('/usr/evil', '/etc/passwd', '/root'):\n"
            "    try:\n"
            "        open(path, 'w') if path == '/usr/evil' else open(path)\n"
            "        print(path, 'allowed')\n"
            "    except OSError as exc:\n"
            "        print(path, 'denied', exc.errno)\n")
        self.assertNotIn("allowed", result.stdout)
        self.assertEqual(result.stdout.count("denied"), 3)

    def test_env_sentinel_invisible(self):
        os.environ["FORGEMIND_TEST_SECRET"] = "do-not-leak"
        try:
            result = self.runner.run_code(
                "import os; print(sorted(os.environ))")
        finally:
            del os.environ["FORGEMIND_TEST_SECRET"]
        self.assertNotIn("FORGEMIND_TEST_SECRET", result.stdout)
        self.assertNotIn("do-not-leak", result.stdout)

    def test_tmp_writable_and_quota(self):
        limits = SandboxLimits(disk_mib=1, wall_seconds=10)
        result = self.runner.run_code(
            "open('/tmp/a.txt', 'w').write('ok')\n"
            "print(open('/tmp/a.txt').read())\n"
            "try:\n"
            "    with open('/tmp/big', 'wb') as handle:\n"
            "        for _ in range(4):\n"
            "            handle.write(b'x' * 1048576); handle.flush()\n"
            "    print('unbounded')\n"
            "except OSError as exc:\n"
            "    print('quota', exc.errno)\n",
            limits=limits)
        self.assertIn("ok", result.stdout)
        self.assertIn("quota", result.stdout)
        self.assertNotIn("unbounded", result.stdout)

    def test_timeout_kills(self):
        limits = SandboxLimits(wall_seconds=1, cpu_seconds=30)
        result = self.runner.run_code(
            "import time; print('start', flush=True); time.sleep(30)",
            limits=limits)
        self.assertTrue(result.timed_out)
        self.assertIn("start", result.stdout)
        self.assertLess(result.duration_ms, 10000)

    def test_output_truncation(self):
        limits = SandboxLimits(output_bytes=4096, wall_seconds=10)
        result = self.runner.run_code(
            "import sys; sys.stdout.write('x' * 200000); "
            "sys.stderr.write('y' * 200000)",
            limits=limits)
        self.assertTrue(result.stdout_truncated)
        self.assertTrue(result.stderr_truncated)
        self.assertLessEqual(len(result.stdout.encode()), 4096)
        self.assertLessEqual(len(result.stderr.encode()), 4096)
        self.assertEqual(result.exit_code, 0)

    def test_exit_code_reported(self):
        result = self.runner.run_code("raise SystemExit(7)")
        self.assertEqual(result.exit_code, 7)
        self.assertFalse(result.ok)

    def test_memory_limit(self):
        limits = SandboxLimits(memory_mib=96, wall_seconds=10)
        result = self.runner.run_code(
            "try:\n"
            "    bytearray(512 * 1024 * 1024); print('allocated')\n"
            "except MemoryError:\n"
            "    print('denied')\n",
            limits=limits)
        self.assertIn("denied", result.stdout)


@unittest.skipUnless(HAS_BWRAP, "bubblewrap unavailable")
class RealProbeAndConformanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.runner = BubblewrapRunner()
        if not cls.runner.available():
            raise unittest.SkipTest("bubblewrap present but unusable")
        cls.probes = cls.runner.probe_capabilities()
        cls.conformance = cls.runner.run_conformance()

    def test_declared_capabilities_verified(self):
        by_name = {p.capability: p for p in self.probes}
        for name in self.runner.declared_capabilities:
            self.assertTrue(by_name[name].verified, name)
        self.assertEqual(
            effective_capabilities(
                self.runner.declared_capabilities, self.probes),
            self.runner.declared_capabilities)

    def test_unimplemented_capabilities_not_claimed(self):
        # Phase 10.7: seccomp is implemented and probe-verified;
        # cgroup remains unimplemented and unclaimed.
        by_name = {p.capability: p for p in self.probes}
        self.assertEqual(by_name["cgroup"].positive_status, "skipped")
        self.assertFalse(by_name["cgroup"].verified)
        if self.runner.seccomp_active:
            self.assertTrue(by_name["seccomp"].verified)
        declared = DECLARED_CAPABILITIES | {"cgroup"}
        self.assertEqual(
            effective_capabilities(declared, self.probes),
            self.runner.declared_capabilities)

    def test_effective_backend_selectable(self):
        backend = self.runner.effective_backend()
        chosen = select_backend(
            host_minimum="container", plugin_minimum="container",
            backends=[backend],
            required_capabilities={"namespace", "network_isolation"})
        self.assertEqual(chosen.name, "bubblewrap")

    def test_real_cases_pass_host_cases_skipped(self):
        expected_pass = {"FS-01", "FS-02", "FS-03", "NET-01", "NET-02",
                         "ENV-01", "RES-01", "RES-02", "ESC-01"}
        expected_skip = {"RPC-01", "LIFE-01", "AUD-01", "PLG-01",
                         "PLG-02", "SUP-01"}
        for case_id in expected_pass:
            result = self.conformance.result(case_id)
            self.assertEqual(result.status, "passed", case_id)
            self.assertEqual(result.level, "container")
            self.assertEqual(result.evidence.sentinel_total, 0)
            self.assertTrue(result.evidence.positive_control_passed)
            self.assertEqual(result.evidence.runner_digest,
                             self.conformance.runner_digest)
            self.assertEqual(result.evidence.suite_digest,
                             default_registry().digest)
        for case_id in expected_skip:
            result = self.conformance.result(case_id)
            self.assertEqual(result.status, "skipped", case_id)
            self.assertEqual(result.reason_code,
                             "requires_host_integration")

    def test_skipped_cases_block_level_claim_honestly(self):
        evaluation = evaluate_suite(
            self.conformance.results, "container", default_registry(),
            expected_runner_digest=self.conformance.runner_digest)
        self.assertFalse(evaluation.allowed)
        self.assertEqual(
            set(evaluation.reasons),
            {"case_skipped:%s" % case_id for case_id in
             ("RPC-01", "LIFE-01", "AUD-01", "PLG-01", "PLG-02",
              "SUP-01")})
        # The genuinely-run capabilities are releasable as a subset;
        # that subset must not be mistaken for the level claim.
        self.assertEqual(
            set(evaluation.releasable_capabilities),
            {"filesystem_isolation", "network_isolation",
             "environment_isolation", "resource_limits",
             "privilege_isolation"})
        self.assertFalse(self.conformance.evaluation.allowed)

    def test_release_inputs_count_honestly(self):
        inputs = suite_to_release_inputs(
            self.conformance.results, "container", default_registry())
        self.assertEqual(inputs.counts.total, 15)
        self.assertEqual(inputs.counts.passed, 9)
        self.assertEqual(inputs.counts.failed, 0)
        self.assertEqual(inputs.counts.skipped, 6)


if __name__ == "__main__":
    unittest.main()
