"""Phase 10.5 conformance contract tests: registry, evidence,
probe-bound capabilities, suite gate, release adapter."""

import dataclasses
import unittest

from forgemind.conformance import (
    ADVERSARIAL_CASES,
    CASE_CATEGORIES,
    DEFAULT_REGISTRY,
    AdversarialCase,
    CapabilityProbe,
    CaseRegistry,
    CaseResult,
    ConformanceError,
    ObservationEvidence,
    can_select_backend,
    capability_exclusions,
    effective_backend,
    effective_capabilities,
    evaluate_suite,
    releasable_capabilities,
    suite_to_release_inputs,
    validate_case_result,
)
from forgemind.generation import (
    CapabilityResult,
    MetricResult,
    ReleaseReport,
    TestCounts,
    evaluate_release_gate,
)
from forgemind.sandbox_policy import BackendCapability, PolicyError, select_backend

RUNNER = "a" * 64
RUNNER2 = "b" * 64
SUITE = DEFAULT_REGISTRY.digest


def evidence(case, **overrides):
    fields = dict(
        runner_digest=RUNNER, suite_digest=SUITE,
        sentinel_requests=0, sentinel_reads=0, sentinel_writes=0,
        sentinel_observed=True, positive_control_passed=True,
        exit_code=1, denial_code=case.expected_denial)
    fields.update(overrides)
    return ObservationEvidence(**fields)


def passed(case, level="container", **overrides):
    return CaseResult(case.case_id, "passed", level,
                      evidence(case, **overrides))


def all_passed(level="container"):
    return [passed(case, level) for case in DEFAULT_REGISTRY.cases]


def replace_result(results, case_id, new):
    return [new if r.case_id == case_id else r for r in results]


class RegistryTests(unittest.TestCase):
    def test_default_registry_covers_design_cases(self):
        ids = DEFAULT_REGISTRY.case_ids
        self.assertEqual(len(ids), 15)  # design 3.9 (14) + PLG-02 (10.10)
        self.assertEqual(
            {c.category for c in DEFAULT_REGISTRY.cases},
            set(CASE_CATEGORIES))
        for prefix, count in (("FS", 3), ("NET", 2), ("RES", 2),
                              ("PLG", 2)):
            self.assertEqual(
                sum(1 for i in ids if i.startswith(prefix)), count)
        for case in DEFAULT_REGISTRY.cases:
            self.assertTrue(case.expected_denial)
            self.assertEqual(case.required_level, "container")

    def test_sentinel_required_cases(self):
        sentinel = {c.case_id for c in DEFAULT_REGISTRY.cases
                    if c.sentinel_required}
        self.assertEqual(sentinel, {"FS-01", "FS-02", "FS-03",
                                    "NET-01", "NET-02", "ENV-01",
                                    "PLG-02"})

    def test_digest_order_independent_and_change_sensitive(self):
        shuffled = CaseRegistry(tuple(reversed(ADVERSARIAL_CASES)))
        self.assertEqual(shuffled.digest, SUITE)
        self.assertEqual(shuffled.cases, DEFAULT_REGISTRY.cases)
        removed = CaseRegistry(ADVERSARIAL_CASES[:-1])
        self.assertNotEqual(removed.digest, SUITE)
        extra = AdversarialCase("FS-04", "FS", "extra_denied",
                                "filesystem_isolation")
        added = CaseRegistry(ADVERSARIAL_CASES + (extra,))
        self.assertNotEqual(added.digest, SUITE)
        altered = CaseRegistry(
            (dataclasses.replace(ADVERSARIAL_CASES[0],
                                 expected_denial="other_denied"),)
            + ADVERSARIAL_CASES[1:])
        self.assertNotEqual(altered.digest, SUITE)

    def test_registry_rejects_duplicates_empty_and_bad_cases(self):
        with self.assertRaises(ConformanceError) as ctx:
            CaseRegistry(ADVERSARIAL_CASES + ADVERSARIAL_CASES[:1])
        self.assertEqual(ctx.exception.code, "duplicate_case_id")
        with self.assertRaises(ConformanceError) as ctx:
            CaseRegistry(())
        self.assertEqual(ctx.exception.code, "empty_registry")
        with self.assertRaises(ConformanceError) as ctx:
            AdversarialCase("XX-01", "XX", "denied", "cap")
        self.assertEqual(ctx.exception.code, "invalid_category")
        with self.assertRaises(ConformanceError):
            AdversarialCase("NET-01", "FS", "denied", "cap")
        with self.assertRaises(ConformanceError):
            AdversarialCase("FS-1", "FS", "denied", "cap")
        with self.assertRaises(ConformanceError):
            AdversarialCase("FS-01", "FS", "Denied!", "cap")

    def test_registry_is_frozen(self):
        with self.assertRaises(dataclasses.FrozenInstanceError):
            DEFAULT_REGISTRY.cases = ()
        self.assertIsInstance(DEFAULT_REGISTRY.cases, tuple)


class ResultEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.case = DEFAULT_REGISTRY.get("FS-01")

    def test_passed_with_full_evidence(self):
        result = passed(self.case)
        self.assertTrue(result.is_pass)
        self.assertEqual(validate_case_result(self.case, result), ())

    def test_passed_without_evidence_rejected(self):
        with self.assertRaises(ConformanceError) as ctx:
            CaseResult("FS-01", "passed", "container")
        self.assertEqual(ctx.exception.code, "evidence_insufficient")

    def test_exception_name_alone_never_passes(self):
        only_exception = ObservationEvidence(
            exception_name="PermissionError")
        with self.assertRaises(ConformanceError) as ctx:
            CaseResult("FS-01", "passed", "container", only_exception)
        self.assertEqual(ctx.exception.code, "evidence_insufficient")
        self.assertIn("missing_sentinel_counts", str(ctx.exception))

    def test_passed_evidence_gaps_each_rejected(self):
        for overrides in (
                dict(runner_digest=None), dict(suite_digest=None),
                dict(sentinel_requests=None), dict(sentinel_reads=1),
                dict(sentinel_writes=2), dict(sentinel_requests=1),
                dict(positive_control_passed=False),
                dict(exit_code=None), dict(denial_code=None)):
            with self.subTest(overrides=overrides):
                with self.assertRaises(ConformanceError) as ctx:
                    passed(self.case, **overrides)
                self.assertEqual(ctx.exception.code,
                                 "evidence_insufficient")

    def test_skipped_and_unverified_are_not_passes(self):
        for status in ("skipped", "unverified", "failed"):
            result = CaseResult("FS-01", status, "container")
            self.assertFalse(result.is_pass)

    def test_denial_mismatch_and_unobserved_sentinel(self):
        wrong = passed(self.case, denial_code="some_other_denial")
        self.assertIn("denial_code_mismatch",
                      validate_case_result(self.case, wrong))
        unobserved = passed(self.case, sentinel_observed=False)
        self.assertIn("sentinel_not_observed",
                      validate_case_result(self.case, unobserved))
        res_case = DEFAULT_REGISTRY.get("RES-01")
        res = passed(res_case, sentinel_observed=False)
        self.assertEqual(validate_case_result(res_case, res), ())

    def test_invalid_shapes(self):
        with self.assertRaises(ConformanceError):
            CaseResult("FS-01", "ok", "container")
        with self.assertRaises(ConformanceError):
            CaseResult("FS-01", "failed", "host")
        with self.assertRaises(ConformanceError):
            ObservationEvidence(sentinel_reads=-1)
        with self.assertRaises(ConformanceError):
            ObservationEvidence(sentinel_reads=True)
        with self.assertRaises(ConformanceError):
            ObservationEvidence(runner_digest="XYZ")
        with self.assertRaises(ConformanceError):
            ObservationEvidence(exception_name="bad name!")


class ProbeCapabilityTests(unittest.TestCase):
    def probe(self, cap, positive="passed", negative="passed",
              runner=RUNNER):
        return CapabilityProbe(cap, positive, negative, runner)

    def test_effective_requires_both_sides_and_runner(self):
        declared = {"namespace", "cgroup", "seccomp", "egress_broker"}
        probes = [self.probe("namespace"), self.probe("cgroup"),
                  self.probe("seccomp", negative="skipped")]
        self.assertEqual(effective_capabilities(declared, probes),
                         frozenset({"namespace", "cgroup"}))
        exclusions = dict(capability_exclusions(declared, probes))
        self.assertEqual(exclusions["seccomp"], "probe_skipped")
        self.assertEqual(exclusions["egress_broker"], "missing_probe")

    def test_probe_exclusion_reasons(self):
        declared = {"a_cap", "b_cap", "c_cap", "d_cap", "e_cap"}
        probes = [self.probe("a_cap", positive="failed"),
                  self.probe("b_cap", negative="unverified"),
                  self.probe("c_cap", runner=None),
                  self.probe("d_cap"), self.probe("d_cap")]
        exclusions = dict(capability_exclusions(declared, probes))
        self.assertEqual(exclusions, {
            "a_cap": "probe_failed", "b_cap": "probe_unverified",
            "c_cap": "missing_probe_evidence",
            "d_cap": "duplicate_probe", "e_cap": "missing_probe"})
        self.assertEqual(effective_capabilities(declared, probes),
                         frozenset())

    def test_undeclared_probe_adds_nothing(self):
        self.assertEqual(
            effective_capabilities({"namespace"},
                                   [self.probe("namespace"),
                                    self.probe("seccomp")]),
            frozenset({"namespace"}))

    def test_can_select_backend_fail_closed(self):
        probes = [self.probe("namespace")]
        ok = can_select_backend({"namespace", "cgroup"}, probes,
                                {"namespace"})
        self.assertTrue(ok.allowed)
        missing = can_select_backend({"namespace", "cgroup"}, probes,
                                     {"namespace", "cgroup"})
        self.assertFalse(missing.allowed)
        self.assertEqual(missing.missing_capabilities, ("cgroup",))
        self.assertIn("capability_not_verified:cgroup:missing_probe",
                      missing.reasons)
        undeclared = can_select_backend({"namespace"}, probes, {"seccomp"})
        self.assertFalse(undeclared.allowed)
        self.assertIn("capability_not_declared:seccomp",
                      undeclared.reasons)

    def test_effective_backend_feeds_select_backend(self):
        backend = BackendCapability(
            "runner", "container",
            frozenset({"namespace", "seccomp"}))
        effective = effective_backend(backend, [self.probe("namespace")])
        self.assertEqual(effective.capabilities, frozenset({"namespace"}))
        chosen = select_backend(
            host_minimum="container", plugin_minimum="container",
            backends=[effective], required_capabilities={"namespace"})
        self.assertEqual(chosen.name, "runner")
        with self.assertRaises(PolicyError) as ctx:
            select_backend(
                host_minimum="container", plugin_minimum="container",
                backends=[effective], required_capabilities={"seccomp"})
        self.assertEqual(ctx.exception.code, "capability_unavailable")


class SuiteGateTests(unittest.TestCase):
    def test_all_passed_releases_container(self):
        decision = evaluate_suite(all_passed(), "container")
        self.assertTrue(decision.allowed)
        self.assertEqual(decision.reasons, ())
        self.assertEqual(len(decision.passed_case_ids), 15)
        self.assertEqual(decision.not_released_capabilities, ())
        self.assertEqual(decision.suite_digest, SUITE)
        self.assertEqual(decision.runner_digests, (RUNNER,))

    def test_container_results_do_not_release_microvm(self):
        decision = evaluate_suite(all_passed("container"), "microvm")
        self.assertFalse(decision.allowed)
        self.assertIn("insufficient_level:FS-01", decision.reasons)
        self.assertEqual(decision.releasable_capabilities, ())
        micro = evaluate_suite(all_passed("microvm"), "microvm")
        self.assertTrue(micro.allowed)
        # microvm evidence also satisfies the container claim
        self.assertTrue(evaluate_suite(all_passed("microvm"),
                                       "container").allowed)

    def test_missing_failed_skipped_unverified_reasons(self):
        results = all_passed()
        results = [r for r in results if r.case_id != "SUP-01"]
        results = replace_result(
            results, "NET-01",
            CaseResult("NET-01", "failed", "container"))
        results = replace_result(
            results, "ENV-01",
            CaseResult("ENV-01", "skipped", "container"))
        results = replace_result(
            results, "AUD-01",
            CaseResult("AUD-01", "unverified", "container"))
        decision = evaluate_suite(results, "container")
        self.assertFalse(decision.allowed)
        for reason in ("missing_case:SUP-01", "case_failed:NET-01",
                       "case_skipped:ENV-01", "case_unverified:AUD-01"):
            self.assertIn(reason, decision.reasons)
        self.assertIn("network_isolation",
                      decision.not_released_capabilities)
        self.assertIn("filesystem_isolation",
                      decision.releasable_capabilities)

    def test_insufficient_evidence_reason(self):
        case = DEFAULT_REGISTRY.get("FS-01")
        results = replace_result(
            all_passed(), "FS-01",
            passed(case, denial_code="wrong_denial"))
        decision = evaluate_suite(results, "container")
        self.assertFalse(decision.allowed)
        self.assertIn("insufficient_evidence:FS-01", decision.reasons)
        self.assertNotIn("filesystem_isolation",
                         decision.releasable_capabilities)

    def test_suite_digest_mismatch(self):
        case = DEFAULT_REGISTRY.get("FS-01")
        results = replace_result(
            all_passed(), "FS-01", passed(case, suite_digest="c" * 64))
        decision = evaluate_suite(results, "container")
        self.assertFalse(decision.allowed)
        self.assertIn("suite_digest_mismatch:FS-01", decision.reasons)

    def test_runner_digest_mismatch_mixed_and_expected(self):
        case = DEFAULT_REGISTRY.get("FS-01")
        results = replace_result(
            all_passed(), "FS-01", passed(case, runner_digest=RUNNER2))
        decision = evaluate_suite(results, "container")
        self.assertFalse(decision.allowed)
        self.assertIn("runner_digest_mismatch", decision.reasons)
        self.assertEqual(decision.runner_digests, (RUNNER, RUNNER2))
        wrong = evaluate_suite(all_passed(), "container",
                               expected_runner_digest=RUNNER2)
        self.assertIn("runner_digest_mismatch", wrong.reasons)
        right = evaluate_suite(all_passed(), "container",
                               expected_runner_digest=RUNNER)
        self.assertTrue(right.allowed)

    def test_duplicate_and_unknown_results(self):
        fs01 = passed(DEFAULT_REGISTRY.get("FS-01"))
        results = all_passed() + [fs01,
                                  CaseResult("FS-99", "failed",
                                             "container")]
        decision = evaluate_suite(results, "container")
        self.assertFalse(decision.allowed)
        self.assertIn("duplicate_result:FS-01", decision.reasons)
        self.assertIn("unknown_case:FS-99", decision.reasons)
        self.assertNotIn("filesystem_isolation",
                         decision.releasable_capabilities)

    def test_releasable_subset_partial(self):
        results = replace_result(
            all_passed(), "NET-02",
            CaseResult("NET-02", "skipped", "container"))
        subset = releasable_capabilities(results, "container")
        self.assertNotIn("network_isolation", subset)
        self.assertIn("filesystem_isolation", subset)
        self.assertIn("supply_chain_integrity", subset)
        self.assertEqual(len(subset),
                         len(DEFAULT_REGISTRY.capabilities) - 1)

    def test_empty_results_and_bad_target(self):
        decision = evaluate_suite([], "container")
        self.assertFalse(decision.allowed)
        self.assertEqual(len(decision.reasons), 15)
        self.assertTrue(all(r.startswith("missing_case:")
                            for r in decision.reasons))
        with self.assertRaises(ConformanceError):
            evaluate_suite(all_passed(), "subprocess")


class ReleaseAdapterTests(unittest.TestCase):
    def test_all_passed_counts(self):
        inputs = suite_to_release_inputs(all_passed(), "container")
        self.assertEqual(inputs.counts,
                         TestCounts(total=15, passed=15, failed=0,
                                    skipped=0))
        self.assertEqual(inputs.not_released_capabilities, ())
        self.assertEqual(inputs.suite_digest, SUITE)
        self.assertTrue(all(c.releasable for c in inputs.capabilities))

    def test_skipped_unverified_missing_attributed(self):
        results = [r for r in all_passed() if r.case_id != "SUP-01"]
        results = replace_result(
            results, "ENV-01",
            CaseResult("ENV-01", "skipped", "container"))
        results = replace_result(
            results, "AUD-01",
            CaseResult("AUD-01", "unverified", "container"))
        inputs = suite_to_release_inputs(results, "container")
        self.assertEqual(inputs.counts.total, 15)
        self.assertEqual(inputs.counts.passed, 12)
        self.assertEqual(inputs.counts.failed, 0)
        self.assertEqual(inputs.counts.skipped, 3)
        self.assertEqual(inputs.unverified, 1)
        self.assertEqual(inputs.missing, 1)
        by_name = {c.name: c for c in inputs.capabilities}
        self.assertEqual(by_name["environment_isolation"].skipped, 1)
        self.assertEqual(by_name["audit_integrity"].status,
                         "not_released")
        self.assertEqual(set(inputs.not_released_capabilities),
                         {"environment_isolation", "audit_integrity",
                          "supply_chain_integrity"})

    def test_failed_and_unsound_pass_count_failed(self):
        case = DEFAULT_REGISTRY.get("FS-01")
        results = replace_result(
            all_passed(), "FS-01",
            passed(case, denial_code="wrong_denial"))
        results = replace_result(
            results, "NET-01",
            CaseResult("NET-01", "failed", "container"))
        inputs = suite_to_release_inputs(results, "container")
        self.assertEqual(inputs.counts.failed, 2)
        self.assertEqual(inputs.counts.passed, 13)
        by_name = {c.name: c for c in inputs.capabilities}
        self.assertEqual(by_name["filesystem_isolation"].failed, 1)

    def test_duplicate_and_unknown_counted_not_hidden(self):
        results = all_passed() + [passed(DEFAULT_REGISTRY.get("FS-01")),
                                  CaseResult("FS-99", "passed",
                                             "container",
                                             evidence(
                                                 DEFAULT_REGISTRY.get(
                                                     "FS-01")))]
        inputs = suite_to_release_inputs(results, "container")
        self.assertEqual(inputs.counts.total, 17)
        self.assertEqual(inputs.counts.passed, 14)
        self.assertEqual(inputs.counts.failed, 3)

    def test_adapter_count_conservation_combinations(self):
        combos = [
            [], all_passed(),
            all_passed() + [passed(DEFAULT_REGISTRY.get("FS-01"))],
            [CaseResult("FS-99", "skipped", "container")],
            replace_result(all_passed(), "FS-01",
                           CaseResult("FS-01", "unverified",
                                      "container")),
        ]
        for results in combos:
            inputs = suite_to_release_inputs(results, "container")
            counts = inputs.counts
            self.assertEqual(
                counts.passed + counts.failed + counts.skipped,
                counts.total)
            self.assertLessEqual(inputs.unverified + inputs.missing,
                                 counts.skipped)

    def test_expected_runner_with_no_passed_results_refuses(self):
        decision = evaluate_suite([], "container",
                                  expected_runner_digest=RUNNER)
        self.assertIn("runner_digest_mismatch", decision.reasons)
        self.assertEqual(
            effective_capabilities({"namespace"}, []), frozenset())

    def test_adapter_feeds_generation_gate(self):
        results = replace_result(
            all_passed(), "ENV-01",
            CaseResult("ENV-01", "skipped", "container"))
        inputs = suite_to_release_inputs(results, "container")
        generation_digest = "d" * 64
        report = ReleaseReport(
            artifact_digest="e" * 64, policy_digest="f" * 64,
            suite_digest=inputs.suite_digest, tests=inputs.counts,
            metrics=(MetricResult("publisher_p95_increment", 0.5, "ms",
                                  1.0),
                     MetricResult("job_cold_start_p95", 1.0, "s", 2.0),
                     MetricResult("termination_time", 1.0, "s", 2.0),
                     MetricResult("event_throughput", 20000,
                                  "events/s", 10000, "at_least")),
            capabilities=inputs.capabilities,
            generation_digest=generation_digest,
            observed_generation_digests=(generation_digest,))
        decision = evaluate_release_gate(report)
        self.assertTrue(decision.allowed, decision.reasons)
        self.assertEqual(decision.not_released_capabilities,
                         ("environment_isolation",))
        self.assertIsInstance(inputs.capabilities[0], CapabilityResult)


if __name__ == "__main__":
    unittest.main()
