"""Phase 10.8: production wiring of the conformance gate.

Unit tests inject fake (host-asserted) reports bound to a stubbed
runner digest, so gate logic is exercised without bubblewrap.
Real tests run the combined suite through the CLI and execute code
through the gated router; they skip only when bubblewrap is
genuinely unavailable, and such a skip is never gate evidence.
"""

import io
import json
import os
import shutil
import stat
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from forgemind.cli import main
from forgemind.conformance import (
    CapabilityProbe,
    CaseResult,
    ObservationEvidence,
    default_registry,
    evaluate_suite,
)
from forgemind.conformance_gate import (
    DEFAULT_MAX_AGE_SECONDS,
    FUTURE_SKEW_SECONDS,
    BubblewrapSandboxProvider,
    ConformanceGateError,
    ConformanceReport,
    build_untrusted_router,
    host_identity_hash,
    load_report,
    save_report,
    select_untrusted_backend,
    verify_report,
)
from forgemind.l2_runner import BubblewrapRunner, RunResult
from forgemind.sandbox import (
    DaytonaSandbox,
    E2BSandbox,
    LocalSandbox,
    SandboxError,
    SandboxRouter,
)
from forgemind.sandbox_policy import PolicyError
from forgemind.tools import ToolCall, ToolSpec

HAS_BWRAP = shutil.which("bwrap") is not None
IS_LINUX = os.uname().sysname == "Linux"
FAKE_DIGEST = "a" * 64
HOST_HASH = "b" * 64
NOW = 1_800_000_000
REGISTRY = default_registry()


def fake_cases(digest=FAKE_DIGEST, *, skip_case=None):
    cases = []
    for case in REGISTRY.cases:
        evidence = ObservationEvidence(
            runner_digest=digest, suite_digest=REGISTRY.digest,
            sentinel_requests=0, sentinel_reads=0, sentinel_writes=0,
            sentinel_observed=True, positive_control_passed=True,
            exit_code=0, denial_code=case.expected_denial)
        if case.case_id == skip_case:
            cases.append(CaseResult(
                case.case_id, "skipped", "container",
                evidence=ObservationEvidence(
                    runner_digest=digest,
                    suite_digest=REGISTRY.digest),
                reason_code="runner_unavailable"))
        else:
            cases.append(CaseResult(
                case.case_id, "passed", "container",
                evidence=evidence))
    return tuple(cases)


def fake_probes(declared, digest=FAKE_DIGEST, *, fail=None):
    probes = [
        CapabilityProbe(
            name,
            "failed" if name == fail else "passed",
            "passed", digest)
        for name in sorted(declared)
    ]
    probes.append(CapabilityProbe("cgroup", "skipped", "skipped",
                                  digest))
    return tuple(probes)


def fake_report(runner, *, digest=FAKE_DIGEST, created=NOW,
                host=HOST_HASH, skip_case=None, fail_probe=None,
                suite_digest=None, level="container",
                evaluation=None, declared=None):
    declared = runner.declared_capabilities \
        if declared is None else declared
    cases = fake_cases(digest, skip_case=skip_case)
    if evaluation is None:
        evaluation = evaluate_suite(
            cases, "container", REGISTRY,
            expected_runner_digest=digest)
    return ConformanceReport(
        level=level, runner_digest=digest,
        suite_digest=REGISTRY.digest if suite_digest is None
        else suite_digest,
        host_id_hash=host, created_at_epoch=created,
        declared_capabilities=frozenset(declared), cases=cases,
        probes=fake_probes(declared, digest, fail=fail_probe),
        evaluation=evaluation)


def stub_runner(*, digest=FAKE_DIGEST, run_result=None):
    """A real BubblewrapRunner with identity/execution stubbed, so
    unit tests need no bubblewrap. Declared capabilities stay the
    runner's real declaration for this platform."""
    runner = BubblewrapRunner(bwrap_path="/nonexistent/bwrap")
    runner.runner_digest = lambda limits=None: digest
    runner.available = lambda: True
    if run_result is not None:
        runner.run_code = lambda code, **kwargs: run_result
    return runner


def select(runner, report, **kwargs):
    kwargs.setdefault("now", NOW)
    kwargs.setdefault("expected_host_id_hash", HOST_HASH)
    return select_untrusted_backend(runner, report, **kwargs)


class SelectionGateTests(unittest.TestCase):
    def setUp(self):
        self.runner = stub_runner()
        self.report = fake_report(self.runner)

    def assert_gate_code(self, code, runner, report, **kwargs):
        with self.assertRaises(ConformanceGateError) as caught:
            select(runner, report, **kwargs)
        self.assertEqual(caught.exception.code, code)
        return caught.exception

    def test_gate_passing_report_selects_container(self):
        chosen = select(self.runner, self.report)
        self.assertEqual(chosen.name, "bubblewrap")
        self.assertEqual(chosen.level, "container")
        self.assertEqual(
            chosen.capabilities,
            self.runner.declared_capabilities)
        self.assertNotIn("cgroup", chosen.capabilities)

    def test_missing_evidence_refused(self):
        self.assert_gate_code(
            "conformance_report_missing", self.runner, None)

    def test_unpassed_suite_refused(self):
        report = fake_report(self.runner, skip_case="FS-01")
        error = self.assert_gate_code(
            "conformance_not_passed", self.runner, report)
        self.assertIn("case_skipped:FS-01", error.reasons)

    def test_runner_digest_mismatch_refused(self):
        other = stub_runner(digest="c" * 64)
        self.assert_gate_code(
            "runner_digest_mismatch", other, self.report)

    def test_unavailable_runner_refused(self):
        runner = stub_runner(digest=None)
        self.assert_gate_code(
            "runner_unavailable", runner, self.report)

    def test_suite_digest_mismatch_refused(self):
        report = fake_report(self.runner, suite_digest="d" * 64)
        self.assert_gate_code(
            "suite_digest_mismatch", self.runner, report)

    def test_host_mismatch_refused(self):
        self.assert_gate_code(
            "host_mismatch", self.runner, self.report,
            expected_host_id_hash="e" * 64)

    def test_declared_capabilities_mismatch_refused(self):
        declared = set(self.runner.declared_capabilities)
        declared.discard("namespace")
        report = fake_report(self.runner, declared=declared)
        self.assert_gate_code(
            "declared_capabilities_mismatch", self.runner, report)

    def test_failed_probe_refused(self):
        report = fake_report(self.runner, fail_probe="namespace")
        error = self.assert_gate_code(
            "capability_not_verified", self.runner, report)
        self.assertTrue(any(
            reason.startswith("capability_not_verified:namespace:")
            for reason in error.reasons))

    def test_microvm_minimum_not_released(self):
        self.assert_gate_code(
            "level_not_released", self.runner, self.report,
            host_minimum="microvm")
        self.assert_gate_code(
            "level_not_released", self.runner, self.report,
            plugin_minimum="microvm")

    def test_microvm_report_not_released(self):
        report = fake_report(self.runner, level="microvm")
        self.assert_gate_code(
            "level_not_released", self.runner, report)

    def test_required_unverified_capability_refused(self):
        with self.assertRaises(PolicyError) as caught:
            select(self.runner, self.report,
                   required_capabilities={"cgroup"})
        self.assertEqual(caught.exception.code,
                         "capability_unavailable")

    def test_supported_levels_excluding_container_refused(self):
        with self.assertRaises(PolicyError) as caught:
            select(self.runner, self.report,
                   supported_levels={"subprocess"})
        self.assertEqual(caught.exception.code,
                         "no_satisfying_backend")

    def test_freshness_boundaries(self):
        # Age exactly at the window passes; one second more refuses.
        chosen = select(
            self.runner, self.report,
            now=NOW + DEFAULT_MAX_AGE_SECONDS)
        self.assertEqual(chosen.level, "container")
        self.assert_gate_code(
            "report_expired", self.runner, self.report,
            now=NOW + DEFAULT_MAX_AGE_SECONDS + 1)
        # Future creation within skew passes; beyond refuses.
        select(self.runner, self.report,
               now=NOW - FUTURE_SKEW_SECONDS)
        self.assert_gate_code(
            "report_from_future", self.runner, self.report,
            now=NOW - FUTURE_SKEW_SECONDS - 1)

    def _rebuild(self, report, **overrides):
        values = {
            "level": report.level,
            "runner_digest": report.runner_digest,
            "suite_digest": report.suite_digest,
            "host_id_hash": report.host_id_hash,
            "created_at_epoch": report.created_at_epoch,
            "declared_capabilities": report.declared_capabilities,
            "cases": report.cases,
            "probes": report.probes,
            "evaluation": report.evaluation,
        }
        values.update(overrides)
        return ConformanceReport(**values)

    def test_probe_without_runner_digest_refused(self):
        probes = tuple(
            CapabilityProbe(p.capability, p.positive_status,
                            p.negative_status, None)
            if p.capability == "namespace" else p
            for p in self.report.probes)
        report = self._rebuild(self.report, probes=probes)
        error = self.assert_gate_code(
            "capability_not_verified", self.runner, report)
        self.assertIn(
            "capability_not_verified:namespace:"
            "missing_probe_evidence", error.reasons)

    def test_duplicate_case_refused(self):
        cases = self.report.cases + (self.report.cases[0],)
        evaluation = evaluate_suite(
            cases, "container", REGISTRY,
            expected_runner_digest=FAKE_DIGEST)
        report = self._rebuild(
            self.report, cases=cases, evaluation=evaluation)
        error = self.assert_gate_code(
            "conformance_not_passed", self.runner, report)
        self.assertTrue(any(
            reason.startswith("duplicate_result:")
            for reason in error.reasons))

    def test_stored_evaluation_disagreement_is_tampered(self):
        lying = evaluate_suite(
            fake_cases(skip_case="FS-01"), "container", REGISTRY,
            expected_runner_digest=FAKE_DIGEST)
        report = fake_report(self.runner, evaluation=lying)
        self.assert_gate_code(
            "report_tampered", self.runner, report)


class ReportPersistenceTests(unittest.TestCase):
    def setUp(self):
        self.runner = stub_runner()
        self.report = fake_report(self.runner)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "report.json"

    def test_roundtrip_mode_600_and_verify(self):
        save_report(self.path, self.report)
        self.assertEqual(
            stat.S_IMODE(os.stat(self.path).st_mode), 0o600)
        loaded = load_report(self.path)
        self.assertEqual(loaded, self.report)
        decision = verify_report(
            loaded, expected_runner_digest=FAKE_DIGEST,
            expected_declared_capabilities=(
                self.runner.declared_capabilities),
            now=NOW, expected_host_id_hash=HOST_HASH)
        self.assertTrue(decision.allowed, decision.reasons)

    def test_atomic_replace_and_no_temp_leftovers(self):
        self.path.write_text("old", encoding="utf-8")
        os.chmod(self.path, 0o600)
        save_report(self.path, self.report)
        self.assertEqual(load_report(self.path), self.report)
        leftovers = [name for name in os.listdir(self.tmp.name)
                     if name.startswith(".forgemind-conformance-")]
        self.assertEqual(leftovers, [])

    def test_tampered_field_refused(self):
        save_report(self.path, self.report)
        doc = json.loads(self.path.read_text(encoding="utf-8"))
        doc["cases"][0]["status"] = "skipped"
        self.path.write_text(json.dumps(doc), encoding="utf-8")
        os.chmod(self.path, 0o600)
        loaded = load_report(self.path)
        decision = verify_report(
            loaded, expected_runner_digest=FAKE_DIGEST, now=NOW,
            expected_host_id_hash=HOST_HASH)
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.reasons, ("report_tampered",))

    def test_tampered_timestamp_refused(self):
        save_report(self.path, self.report)
        doc = json.loads(self.path.read_text(encoding="utf-8"))
        doc["created_at_epoch"] += 3600
        from datetime import datetime, timezone
        doc["created_at"] = datetime.fromtimestamp(
            doc["created_at_epoch"], timezone.utc).strftime(
                "%Y-%m-%dT%H:%M:%SZ")
        self.path.write_text(json.dumps(doc), encoding="utf-8")
        os.chmod(self.path, 0o600)
        decision = verify_report(
            load_report(self.path),
            expected_runner_digest=FAKE_DIGEST, now=NOW,
            expected_host_id_hash=HOST_HASH)
        self.assertEqual(decision.reasons, ("report_tampered",))

    def test_missing_malformed_and_shape_refused(self):
        with self.assertRaises(ConformanceGateError) as caught:
            load_report(Path(self.tmp.name) / "absent.json")
        self.assertEqual(caught.exception.code, "report_missing")
        for payload in ("{", "[]", '{"kind": "x"}'):
            self.path.write_text(payload, encoding="utf-8")
            os.chmod(self.path, 0o600)
            with self.assertRaises(ConformanceGateError) as caught:
                load_report(self.path)
            self.assertEqual(caught.exception.code, "report_invalid")

    def test_duplicate_keys_and_unknown_key_refused(self):
        save_report(self.path, self.report)
        text = self.path.read_text(encoding="utf-8")
        self.path.write_text(
            text.replace('"kind":', '"kind": "x", "kind":', 1),
            encoding="utf-8")
        os.chmod(self.path, 0o600)
        with self.assertRaises(ConformanceGateError) as caught:
            load_report(self.path)
        self.assertEqual(caught.exception.code, "report_invalid")
        doc = json.loads(text)
        doc["extra"] = True
        self.path.write_text(json.dumps(doc), encoding="utf-8")
        os.chmod(self.path, 0o600)
        with self.assertRaises(ConformanceGateError) as caught:
            load_report(self.path)
        self.assertEqual(caught.exception.code, "report_invalid")

    def test_symlink_and_loose_permissions_refused(self):
        save_report(self.path, self.report)
        link = Path(self.tmp.name) / "link.json"
        link.symlink_to(self.path)
        with self.assertRaises(ConformanceGateError) as caught:
            load_report(link)
        self.assertEqual(caught.exception.code, "report_invalid")
        os.chmod(self.path, 0o644)
        with self.assertRaises(ConformanceGateError) as caught:
            load_report(self.path)
        self.assertEqual(caught.exception.code,
                         "report_permissions")


class _LocalSpy:
    name = "local"

    def __init__(self):
        self.calls = 0

    def available(self):
        return True

    def run(self, code, *, timeout):
        self.calls += 1
        return "local-executed"


def python_call(code="print(1)"):
    return ToolCall(
        "call-1", "tester", ToolSpec("python"),
        json.dumps({"code": code}))


class ProviderRouterTests(unittest.TestCase):
    def setUp(self):
        self.clock = [float(NOW)]
        self.runner = stub_runner(run_result=RunResult(
            exit_code=0, stdout="42\n", stderr=""))
        self.report = fake_report(self.runner)

    def provider(self, **kwargs):
        kwargs.setdefault("expected_host_id_hash", HOST_HASH)
        kwargs.setdefault("clock", lambda: self.clock[0])
        return BubblewrapSandboxProvider(
            self.runner, self.report, **kwargs)

    def test_provider_executes_through_runner(self):
        self.assertEqual(
            self.provider().run("print(42)"), "42\n")

    def test_router_executes_only_gated_provider(self):
        router = build_untrusted_router(
            self.runner, self.report, budget_seconds=60,
            expected_host_id_hash=HOST_HASH,
            clock=lambda: self.clock[0])
        self.assertEqual(router.execute(python_call()), "42\n")
        outcomes = [entry.outcome for entry in router.audit_log()]
        self.assertIn("succeeded", outcomes)

    def test_gate_expiry_after_construction_refuses_no_downgrade(self):
        provider = self.provider()
        spy = _LocalSpy()
        # Even composed ahead of a weaker provider by a hostile or
        # mistaken host, refusal surfaces from run() instead of the
        # router falling through to local execution.
        router = SandboxRouter(
            (provider, spy),
            timeout=self.runner.limits.wall_seconds,
            budget_seconds=60)
        self.clock[0] = NOW + DEFAULT_MAX_AGE_SECONDS + 1
        with self.assertRaises(ConformanceGateError) as caught:
            router.execute(python_call())
        self.assertEqual(caught.exception.code, "report_expired")
        self.assertEqual(spy.calls, 0)

    def test_construction_refuses_closed_gate(self):
        report = fake_report(self.runner, skip_case="NET-01")
        with self.assertRaises(ConformanceGateError) as caught:
            BubblewrapSandboxProvider(
                self.runner, report,
                expected_host_id_hash=HOST_HASH,
                clock=lambda: float(NOW))
        self.assertEqual(caught.exception.code,
                         "conformance_not_passed")
        with self.assertRaises(ConformanceGateError):
            build_untrusted_router(
                self.runner, None, budget_seconds=60,
                expected_host_id_hash=HOST_HASH,
                clock=lambda: float(NOW))

    def test_timeout_must_match_digest_bound_limits(self):
        provider = self.provider()
        with self.assertRaises(ConformanceGateError) as caught:
            provider.run("print(1)", timeout=(
                self.runner.limits.wall_seconds + 1))
        self.assertEqual(caught.exception.code, "limits_mismatch")
        with self.assertRaises(ConformanceGateError) as caught:
            build_untrusted_router(
                self.runner, self.report, budget_seconds=60,
                timeout=self.runner.limits.wall_seconds + 1,
                expected_host_id_hash=HOST_HASH,
                clock=lambda: float(NOW))
        self.assertEqual(caught.exception.code, "limits_mismatch")

    def test_failure_and_timeout_mapping(self):
        failing = stub_runner(run_result=RunResult(
            exit_code=1, stdout="", stderr="boom"))
        provider = BubblewrapSandboxProvider(
            failing, fake_report(failing),
            expected_host_id_hash=HOST_HASH,
            clock=lambda: float(NOW))
        with self.assertRaises(SandboxError):
            provider.run("raise SystemExit(1)")
        slow = stub_runner(run_result=RunResult(
            exit_code=None, stdout="", stderr="", timed_out=True))
        provider = BubblewrapSandboxProvider(
            slow, fake_report(slow),
            expected_host_id_hash=HOST_HASH,
            clock=lambda: float(NOW))
        with self.assertRaises(TimeoutError):
            provider.run("import time; time.sleep(99)")

    def test_trusted_path_unchanged(self):
        router = SandboxRouter(budget_seconds=60)
        names = [provider.name for provider in router._providers]
        self.assertEqual(names, ["e2b", "daytona"])
        self.assertIsInstance(router._providers[0], E2BSandbox)
        self.assertIsInstance(router._providers[1], DaytonaSandbox)
        self.assertNotIn("local", names)
        if IS_LINUX:
            self.assertEqual(
                LocalSandbox().run("print(7)", timeout=5), "7\n")


class CliTests(unittest.TestCase):
    def run_cli(self, argv):
        with redirect_stdout(io.StringIO()) as out, \
                redirect_stderr(io.StringIO()) as err:
            code = main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_cli_missing_report_is_error_exit_2(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, _, err = self.run_cli([
                "conformance", "verify", "--report",
                str(Path(tmp) / "absent.json")])
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(err)["error"], "report_missing")

    def test_cli_run_without_bwrap_refuses_and_persists(self):
        # No bubblewrap on PATH: combined evidence is all skipped,
        # the report is still written, and the gate refuses (exit
        # 1) instead of falling back to local execution.
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "report.json"
            with patch.dict(os.environ, {"PATH": tmp}):
                code, out, _ = self.run_cli(
                    ["conformance", "run", "--report", str(path)])
            self.assertEqual(code, 1, out)
            payload = json.loads(out)
            self.assertFalse(payload["allowed"])
            self.assertIsNone(payload["runner_digest"])
            self.assertIn("runner_unavailable", payload["reasons"])
            self.assertTrue(path.exists())
            self.assertEqual(
                stat.S_IMODE(os.stat(path).st_mode), 0o600)

    def test_cli_bad_max_age_is_usage_error(self):
        with redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as caught:
                main(["conformance", "verify", "--report", "x",
                      "--max-age-seconds", "10"])
        self.assertEqual(caught.exception.code, 2)

    @unittest.skipUnless(HAS_BWRAP, "bubblewrap unavailable")
    def test_cli_verify_and_report_with_injected_report(self):
        # Report bound to the real runner digest/host but with
        # host-asserted case evidence: exercises CLI verify/report
        # without re-running the suite.
        runner = BubblewrapRunner()
        import time
        report = fake_report(
            runner, digest=runner.runner_digest(),
            created=int(time.time()), host=host_identity_hash())
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "report.json"
            save_report(path, report)
            code, out, _ = self.run_cli(
                ["conformance", "verify", "--report", str(path)])
            self.assertEqual(code, 0, out)
            payload = json.loads(out)
            self.assertTrue(payload["allowed"])
            self.assertEqual(payload["reasons"], [])
            self.assertEqual(payload["cases"]["passed"], 15)
            code, out, _ = self.run_cli(
                ["conformance", "report", "--report", str(path)])
            self.assertEqual(code, 0, out)
            self.assertTrue(
                json.loads(out)["stored_evaluation_allowed"])
            # Expired: well-formed but refused -> exit 1.
            stale = fake_report(
                runner, digest=runner.runner_digest(),
                created=int(time.time())
                - DEFAULT_MAX_AGE_SECONDS - 60,
                host=host_identity_hash())
            save_report(path, stale)
            code, out, _ = self.run_cli(
                ["conformance", "verify", "--report", str(path)])
            self.assertEqual(code, 1, out)
            self.assertIn("report_expired",
                          json.loads(out)["reasons"])
            # Tampered: refused -> exit 1, not an operational error.
            save_report(path, report)
            doc = json.loads(path.read_text(encoding="utf-8"))
            doc["cases"][0]["reason_code"] = "forged"
            path.write_text(json.dumps(doc), encoding="utf-8")
            os.chmod(path, 0o600)
            code, out, _ = self.run_cli(
                ["conformance", "verify", "--report", str(path)])
            self.assertEqual(code, 1, out)
            self.assertEqual(json.loads(out)["reasons"],
                             ["report_tampered"])


@unittest.skipUnless(HAS_BWRAP and IS_LINUX,
                     "bubblewrap/Linux unavailable")
class RealWiringTests(unittest.TestCase):
    def test_cli_run_real_combined_then_verify_and_execute(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "report.json"
            with redirect_stdout(io.StringIO()) as out:
                code = main(["conformance", "run",
                             "--report", str(path)])
            self.assertEqual(code, 0, out.getvalue())
            payload = json.loads(out.getvalue())
            self.assertTrue(payload["allowed"], payload)
            self.assertEqual(payload["cases"],
                             {"passed": 15, "total": 15})
            self.assertEqual(
                stat.S_IMODE(os.stat(path).st_mode), 0o600)
            with redirect_stdout(io.StringIO()) as out:
                code = main(["conformance", "verify",
                             "--report", str(path)])
            self.assertEqual(code, 0, out.getvalue())
            # The persisted report really gates execution.
            runner = BubblewrapRunner()
            chosen = select_untrusted_backend(
                runner, load_report(path))
            self.assertEqual(chosen.level, "container")
            router = build_untrusted_router(
                runner, load_report(path), budget_seconds=60)
            self.assertEqual(
                router.execute(python_call("print(6 * 7)")), "42\n")


if __name__ == "__main__":
    unittest.main()
