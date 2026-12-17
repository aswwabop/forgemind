"""Phase 10.4 (P10-D contract): generations, upgrade, release gate."""
import unittest

from forgemind.generation import (
    CapabilityResult,
    DependencyEdge,
    GenerationError,
    GenerationSnapshot,
    MetricResult,
    PluginSnapshot,
    ReleaseReport,
    RequiredMetric,
    TestCounts,
    UpgradeExecution,
    UpgradePlan,
    check_generation_target,
    diff_generations,
    evaluate_release_gate,
    plan_upgrade,
)

A = "a" * 64
B = "b" * 64
C = "c" * 64
D = "d" * 64
E = "e" * 64
F = "f" * 64


def plugin(pid, version="1.0.0", artifact=A, policy=B):
    return PluginSnapshot(pid, version, artifact, policy)


def gen(number, *plugins):
    return GenerationSnapshot(number, tuple(plugins))


def edge(pid, dep):
    return DependencyEdge(pid, dep)


class SnapshotTest(unittest.TestCase):
    def test_digest_stable_regardless_of_input_order(self):
        one = gen(3, plugin("beta"), plugin("alpha"))
        two = gen(3, plugin("alpha"), plugin("beta"))
        self.assertEqual(one, two)
        self.assertEqual(one.digest, two.digest)
        self.assertEqual(one.plugin_ids, ("alpha", "beta"))
        self.assertEqual(len(one.digest), 64)

    def test_digest_changes_with_number_and_fields(self):
        base = gen(1, plugin("alpha"))
        self.assertNotEqual(base.digest, gen(2, plugin("alpha")).digest)
        self.assertNotEqual(
            base.digest, gen(1, plugin("alpha", artifact=C)).digest)
        self.assertNotEqual(
            base.digest, gen(1, plugin("alpha", policy=C)).digest)
        self.assertNotEqual(
            base.digest, gen(1, plugin("alpha", "1.0.1")).digest)

    def test_empty_snapshot_is_legal_and_distinct(self):
        empty = gen(0)
        self.assertEqual(empty.plugin_ids, ())
        self.assertNotEqual(empty.digest, gen(1).digest)
        self.assertNotEqual(empty.digest, gen(0, plugin("alpha")).digest)

    def test_duplicate_plugin_id_rejected(self):
        with self.assertRaises(GenerationError) as ctx:
            gen(1, plugin("alpha"), plugin("alpha", "2.0.0"))
        self.assertEqual(ctx.exception.code, "duplicate_plugin_id")

    def test_invalid_digests_rejected(self):
        for bad in ("A" * 64, "a" * 63, "g" * 64, "", None, 7):
            with self.assertRaises(GenerationError) as ctx:
                plugin("alpha", artifact=bad)
            self.assertEqual(ctx.exception.code, "invalid_digest")
        with self.assertRaises(GenerationError):
            plugin("alpha", policy="xyz")

    def test_invalid_plugin_id_and_version_rejected(self):
        for bad in ("", "has space", "a/b", "-lead", "é", None):
            with self.assertRaises(GenerationError) as ctx:
                plugin(bad)
            self.assertEqual(ctx.exception.code, "invalid_plugin_id")
        for bad in ("1.0", "v1.0.0", "01.0.0", "", None):
            with self.assertRaises(GenerationError) as ctx:
                plugin("alpha", bad)
            self.assertEqual(ctx.exception.code, "invalid_version")

    def test_generation_number_bounds_and_bool(self):
        for bad in (-1, True, 1.5, "3", 2**63):
            with self.assertRaises(GenerationError) as ctx:
                gen(bad)
            self.assertEqual(ctx.exception.code, "invalid_generation_number")

    def test_plugin_limit(self):
        many = tuple(plugin(f"p{i:02d}") for i in range(64))
        self.assertEqual(len(GenerationSnapshot(1, many).plugins), 64)
        with self.assertRaises(GenerationError) as ctx:
            GenerationSnapshot(1, many + (plugin("p64"),))
        self.assertEqual(ctx.exception.code, "plugin_limit_exceeded")

    def test_snapshot_is_frozen_and_copies_input(self):
        source = [plugin("alpha")]
        snapshot = GenerationSnapshot(1, source)
        source.append(plugin("beta"))
        self.assertEqual(snapshot.plugin_ids, ("alpha",))
        with self.assertRaises(Exception):
            snapshot.number = 9
        with self.assertRaises(Exception):
            snapshot.plugins[0].version = "9.9.9"

    def test_get(self):
        snapshot = gen(1, plugin("alpha"))
        self.assertEqual(snapshot.get("alpha").version, "1.0.0")
        self.assertIsNone(snapshot.get("missing"))


class DiffTest(unittest.TestCase):
    def test_added_removed_changed_unchanged(self):
        current = gen(1, plugin("keep"), plugin("drop"),
                      plugin("bump"), plugin("pol"))
        target = gen(2, plugin("keep"), plugin("new"),
                     plugin("bump", "2.0.0", artifact=C),
                     plugin("pol", policy=D))
        diff = diff_generations(current, target)
        self.assertEqual(diff.added, ("new",))
        self.assertEqual(diff.removed, ("drop",))
        self.assertEqual(diff.unchanged, ("keep",))
        self.assertEqual([c.plugin_id for c in diff.changed],
                         ["bump", "pol"])
        bump, pol = diff.changed
        self.assertTrue(bump.version_changed)
        self.assertTrue(bump.artifact_replaced)
        self.assertFalse(bump.same_version_artifact_replacement)
        self.assertFalse(pol.version_changed)
        self.assertFalse(pol.artifact_replaced)
        self.assertTrue(pol.policy_changed)

    def test_same_version_digest_change_marked_as_replacement(self):
        diff = diff_generations(gen(1, plugin("a")),
                                gen(2, plugin("a", artifact=C)))
        self.assertTrue(diff.changed[0].same_version_artifact_replacement)

    def test_build_metadata_is_not_a_new_version(self):
        diff = diff_generations(
            gen(1, plugin("a", "1.0.0+build1")),
            gen(2, plugin("a", "1.0.0+build2", artifact=C)))
        self.assertTrue(diff.changed[0].same_version_artifact_replacement)


class PlannerTest(unittest.TestCase):
    def setUp(self):
        self.current = gen(1, plugin("core"))

    def test_topological_order_same_layer_ascii(self):
        target = gen(2, plugin("app"), plugin("zeta"), plugin("core"),
                     plugin("mid"))
        edges = [edge("app", "mid"), edge("app", "core"),
                 edge("mid", "core")]
        plan = plan_upgrade(self.current, target, edges)
        # Layer 0: core, zeta (ASCII); layer 1: mid; layer 2: app.
        self.assertEqual(plan.start_order,
                         ("core", "zeta", "mid", "app"))
        self.assertEqual(plan.stop_order,
                         ("app", "mid", "zeta", "core"))
        self.assertEqual(plan.stop_order,
                         tuple(reversed(plan.start_order)))

    def test_order_deterministic_under_input_permutation(self):
        target = gen(2, plugin("b"), plugin("a"), plugin("c"))
        edges = [edge("c", "a"), edge("c", "b")]
        first = plan_upgrade(self.current, target, edges)
        second = plan_upgrade(
            self.current,
            gen(2, plugin("c"), plugin("b"), plugin("a")),
            list(reversed(edges)))
        self.assertEqual(first.start_order, second.start_order)
        self.assertEqual(first.start_order, ("a", "b", "c"))

    def test_empty_target_is_disable_all(self):
        plan = plan_upgrade(self.current, gen(2))
        self.assertEqual(plan.start_order, ())
        self.assertEqual(plan.diff.removed, ("core",))

    def test_non_monotonic_number_rejected(self):
        for number in (1, 0):
            with self.assertRaises(GenerationError) as ctx:
                plan_upgrade(self.current, gen(number, plugin("core")))
            self.assertEqual(ctx.exception.code,
                             "generation_not_monotonic")

    def test_same_version_artifact_replacement_rejected(self):
        with self.assertRaises(GenerationError) as ctx:
            plan_upgrade(self.current,
                         gen(2, plugin("core", artifact=C)))
        self.assertEqual(ctx.exception.code,
                         "same_version_artifact_replacement")
        # Explicit new version with new bytes is the legal path.
        plan = plan_upgrade(self.current,
                            gen(2, plugin("core", "1.0.1", artifact=C)))
        self.assertEqual(plan.diff.changed[0].plugin_id, "core")
        # Policy-only change needs no version bump.
        plan = plan_upgrade(self.current,
                            gen(2, plugin("core", policy=D)))
        self.assertTrue(plan.diff.changed[0].policy_changed)

    def test_missing_dependency_rejected(self):
        target = gen(2, plugin("app"))
        with self.assertRaises(GenerationError) as ctx:
            plan_upgrade(self.current, target, [edge("app", "ghost")])
        self.assertEqual(ctx.exception.code, "missing_dependency")
        with self.assertRaises(GenerationError) as ctx:
            plan_upgrade(self.current, target, [edge("ghost", "app")])
        self.assertEqual(ctx.exception.code, "missing_dependency")

    def test_cycle_and_self_dependency_rejected(self):
        target = gen(2, plugin("a"), plugin("b"), plugin("c"))
        with self.assertRaises(GenerationError) as ctx:
            plan_upgrade(self.current, target,
                         [edge("a", "b"), edge("b", "c"), edge("c", "a")])
        self.assertEqual(ctx.exception.code, "dependency_cycle")
        with self.assertRaises(GenerationError) as ctx:
            plan_upgrade(self.current, target, [edge("a", "a")])
        self.assertEqual(ctx.exception.code, "dependency_cycle")

    def test_duplicate_edge_rejected(self):
        target = gen(2, plugin("a"), plugin("b"))
        with self.assertRaises(GenerationError) as ctx:
            plan_upgrade(self.current, target,
                         [edge("a", "b"), edge("a", "b")])
        self.assertEqual(ctx.exception.code, "duplicate_dependency_edge")

    def test_edge_limit(self):
        plugins = tuple(plugin(f"p{i:02d}") for i in range(64))
        pairs = [(f"p{i:02d}", f"p{j:02d}")
                 for i in range(64) for j in range(i)]
        edges = [edge(a, b) for a, b in pairs[:257]]
        with self.assertRaises(GenerationError) as ctx:
            plan_upgrade(gen(1), GenerationSnapshot(2, plugins), edges)
        self.assertEqual(ctx.exception.code, "edge_limit_exceeded")

    def test_depth_limit_boundary(self):
        def chain(n):
            plugins = tuple(plugin(f"p{i}") for i in range(n))
            edges = [edge(f"p{i}", f"p{i-1}") for i in range(1, n)]
            return GenerationSnapshot(2, plugins), edges

        target, edges = chain(9)  # depth 8: allowed
        plan = plan_upgrade(gen(1), target, edges)
        self.assertEqual(len(plan.start_order), 9)
        target, edges = chain(10)  # depth 9: refused
        with self.assertRaises(GenerationError) as ctx:
            plan_upgrade(gen(1), target, edges)
        self.assertEqual(ctx.exception.code, "depth_limit_exceeded")

    def test_rollback_order_only_with_current_edges(self):
        current = gen(1, plugin("a"), plugin("b"))
        target = gen(2, plugin("a"), plugin("b"))
        plan = plan_upgrade(current, target)
        self.assertIsNone(plan.rollback_start_order)
        plan = plan_upgrade(current, target,
                            current_edges=[edge("b", "a")])
        self.assertEqual(plan.rollback_start_order, ("a", "b"))
        self.assertEqual(plan.rollback_stop_order, ("b", "a"))
        with self.assertRaises(GenerationError) as ctx:
            plan_upgrade(current, target,
                         current_edges=[edge("a", "b"), edge("b", "a")])
        self.assertEqual(ctx.exception.code, "dependency_cycle")

    def test_yanked_target_rejected_even_with_override(self):
        target = gen(2, plugin("core", "2.0.0", artifact=C))
        for override in (False, True):
            with self.assertRaises(GenerationError) as ctx:
                plan_upgrade(self.current, target,
                             revoked_generations={2},
                             operator_override=override)
            self.assertEqual(ctx.exception.code, "yanked_generation")
        plan = plan_upgrade(self.current, target, revoked_generations={1})
        self.assertEqual(plan.target.number, 2)


class RevocationTest(unittest.TestCase):
    def test_not_revoked_allowed(self):
        decision = check_generation_target(5, {1, 2})
        self.assertTrue(decision.allowed)
        self.assertEqual(decision.reason_code, "ok")

    def test_yanked_upgrade_never_allowed(self):
        for override in (False, True):
            decision = check_generation_target(
                5, {5}, purpose="upgrade", operator_override=override)
            self.assertFalse(decision.allowed)
            self.assertEqual(decision.reason_code, "yanked_generation")

    def test_yanked_rollback_needs_explicit_override(self):
        decision = check_generation_target(5, {5}, purpose="rollback")
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.reason_code, "yanked_rollback_target")
        decision = check_generation_target(
            5, {5}, purpose="rollback", operator_override=True)
        self.assertTrue(decision.allowed)
        self.assertEqual(decision.reason_code,
                         "emergency_rollback_override")
        self.assertTrue(decision.operator_override)

    def test_invalid_inputs(self):
        with self.assertRaises(GenerationError) as ctx:
            check_generation_target(5, {5}, purpose="sideways")
        self.assertEqual(ctx.exception.code, "invalid_purpose")
        with self.assertRaises(GenerationError) as ctx:
            check_generation_target(5, {"5"})
        self.assertEqual(ctx.exception.code, "invalid_revoked_set")
        with self.assertRaises(GenerationError) as ctx:
            check_generation_target(5, {True})
        self.assertEqual(ctx.exception.code, "invalid_revoked_set")
        with self.assertRaises(GenerationError) as ctx:
            check_generation_target(5, {5}, purpose="rollback",
                                    operator_override="yes")
        self.assertEqual(ctx.exception.code, "operator_override_required")


def make_execution():
    current = gen(1, plugin("core"))
    target = gen(2, plugin("core", "2.0.0", artifact=C),
                 plugin("extra"))
    plan = plan_upgrade(current, target, [edge("extra", "core")])
    return UpgradeExecution(plan)


class StateMachineTest(unittest.TestCase):
    def test_happy_path_commit(self):
        execution = make_execution()
        self.assertEqual(execution.active_generation.number, 1)
        self.assertFalse(execution.allows_new_enablement)
        execution = execution.begin()
        self.assertEqual(execution.state, "starting")
        self.assertEqual(execution.active_generation.number, 1)
        execution = execution.begin_health_check()
        self.assertEqual(execution.active_generation.number, 1)
        execution = execution.commit()
        self.assertEqual(execution.state, "committed")
        self.assertEqual(execution.active_generation.number, 2)
        self.assertTrue(execution.allows_new_enablement)

    def test_transitions_are_immutable(self):
        planned = make_execution()
        starting = planned.begin()
        self.assertEqual(planned.state, "planned")
        self.assertEqual(starting.state, "starting")

    def test_illegal_transitions_rejected(self):
        execution = make_execution()
        with self.assertRaises(GenerationError) as ctx:
            execution.commit(expected="planned")
        self.assertEqual(ctx.exception.code, "invalid_transition")
        with self.assertRaises(GenerationError) as ctx:
            execution.begin_health_check(expected="planned")
        self.assertEqual(ctx.exception.code, "invalid_transition")
        committed = execution.begin().begin_health_check().commit()
        with self.assertRaises(GenerationError) as ctx:
            committed.begin(expected="committed")
        self.assertEqual(ctx.exception.code, "invalid_transition")

    def test_cas_stale_expected_rejected(self):
        execution = make_execution().begin()
        with self.assertRaises(GenerationError) as ctx:
            execution.begin_health_check(expected="planned")
        self.assertEqual(ctx.exception.code, "stale_expected_state")
        with self.assertRaises(GenerationError) as ctx:
            execution.begin(expected="bogus")
        self.assertEqual(ctx.exception.code, "invalid_transition")

    def test_failure_reasons_are_phase_bound(self):
        starting = make_execution().begin()
        failed = starting.fail("dependency_start_failed",
                               expected="starting")
        self.assertEqual(failed.state, "failed")
        self.assertEqual(failed.failure_reason, "dependency_start_failed")
        self.assertEqual(failed.active_generation.number, 1)
        with self.assertRaises(GenerationError) as ctx:
            starting.fail("health_check_failed", expected="starting")
        self.assertEqual(ctx.exception.code, "invalid_failure_reason")
        health = starting.begin_health_check()
        with self.assertRaises(GenerationError) as ctx:
            health.fail("dependency_start_failed",
                        expected="health_check")
        self.assertEqual(ctx.exception.code, "invalid_failure_reason")
        failed = health.fail("health_check_failed",
                             expected="health_check")
        self.assertEqual(failed.failure_reason, "health_check_failed")
        timed_out = health.fail("upgrade_timeout",
                                expected="health_check")
        self.assertEqual(timed_out.failure_reason, "upgrade_timeout")
        with self.assertRaises(GenerationError) as ctx:
            health.fail("exploded", expected="health_check")
        self.assertEqual(ctx.exception.code, "invalid_failure_reason")

    def test_late_health_result_cannot_commit_after_failure(self):
        health = make_execution().begin().begin_health_check()
        failed = health.fail("upgrade_timeout", expected="health_check")
        with self.assertRaises(GenerationError) as ctx:
            failed.commit(expected="health_check")
        self.assertEqual(ctx.exception.code, "stale_expected_state")
        self.assertEqual(failed.active_generation.number, 1)

    def test_rollback_restores_only_complete_old_generation(self):
        execution = make_execution()
        old_digest = execution.plan.current.digest
        target_digest = execution.plan.target.digest
        rolling = (execution.begin()
                   .fail("dependency_start_failed", expected="starting")
                   .begin_rollback())
        self.assertEqual(rolling.state, "rolling_back")
        # Mixed/partial restoration (here: the target digest, or any
        # other digest) is refused and the state does not advance.
        for wrong in (target_digest, F):
            with self.assertRaises(GenerationError) as ctx:
                rolling.complete_rollback(wrong)
            self.assertEqual(ctx.exception.code, "rollback_incomplete")
            self.assertEqual(rolling.state, "rolling_back")
        rolled = rolling.complete_rollback(old_digest)
        self.assertEqual(rolled.state, "rolled_back")
        self.assertEqual(rolled.active_generation.digest, old_digest)
        self.assertTrue(rolled.allows_new_enablement)

    def test_rollback_failure_quarantines(self):
        rolling = (make_execution().begin().begin_health_check()
                   .fail("health_check_failed", expected="health_check")
                   .begin_rollback())
        quarantined = rolling.fail_rollback()
        self.assertEqual(quarantined.state, "quarantined")
        self.assertEqual(quarantined.failure_reason, "rollback_failed")
        self.assertIsNone(quarantined.active_generation)
        self.assertFalse(quarantined.allows_new_enablement)
        with self.assertRaises(GenerationError) as ctx:
            quarantined.begin(expected="quarantined")
        self.assertEqual(ctx.exception.code, "quarantined")
        with self.assertRaises(GenerationError) as ctx:
            quarantined.complete_rollback(
                quarantined.plan.current.digest, expected="quarantined")
        self.assertEqual(ctx.exception.code, "quarantined")

    def test_non_planned_state_cannot_be_constructed_directly(self):
        plan = make_execution().plan
        for state in ("starting", "committed", "rolled_back",
                      "quarantined"):
            with self.assertRaises(GenerationError) as ctx:
                UpgradeExecution(plan, state=state)
            self.assertEqual(ctx.exception.code, "invalid_transition")
        with self.assertRaises(GenerationError) as ctx:
            UpgradeExecution(plan, failure_reason="upgrade_timeout")
        self.assertEqual(ctx.exception.code, "invalid_failure_reason")

    def test_plan_value_must_be_internally_consistent(self):
        plan = make_execution().plan
        with self.assertRaises(GenerationError):
            UpgradePlan(plan.current, plan.target,
                        ("core",), ("core",), plan.diff)
        with self.assertRaises(GenerationError):
            UpgradePlan(plan.current, plan.target,
                        plan.start_order, plan.start_order, plan.diff)
        with self.assertRaises(GenerationError):
            UpgradePlan(plan.target, plan.current,
                        plan.start_order, plan.stop_order, plan.diff)

    def test_rollback_to_yanked_old_generation(self):
        failed = (make_execution().begin()
                  .fail("upgrade_timeout", expected="starting"))
        with self.assertRaises(GenerationError) as ctx:
            failed.begin_rollback(revoked_generations={1})
        self.assertEqual(ctx.exception.code, "yanked_rollback_target")
        self.assertEqual(failed.state, "failed")
        rolling = failed.begin_rollback(revoked_generations={1},
                                        operator_override=True)
        self.assertEqual(rolling.rollback_override_reason,
                         "emergency_rollback_override")
        rolled = rolling.complete_rollback(rolling.plan.current.digest)
        self.assertEqual(rolled.rollback_override_reason,
                         "emergency_rollback_override")


def good_report(**overrides):
    values = dict(
        artifact_digest=A,
        policy_digest=B,
        suite_digest=C,
        tests=TestCounts(total=100, passed=100, failed=0, skipped=0),
        metrics=(
            MetricResult("publisher_p95_increment", 0.5, "ms", 1.0),
            MetricResult("job_cold_start_p95", 1.5, "s", 2.0),
            MetricResult("termination_time", 2.0, "s", 2.0),
            MetricResult("event_throughput", 12000, "events/s", 10000,
                         direction="at_least"),
        ),
        generation_digest=D,
        observed_generation_digests=(D,),
    )
    values.update(overrides)
    return ReleaseReport(**values)


class ReleaseGateTest(unittest.TestCase):
    def test_complete_evidence_passes(self):
        decision = evaluate_release_gate(good_report())
        self.assertTrue(decision.allowed)
        self.assertEqual(decision.reasons, ())
        self.assertEqual(decision.not_released_capabilities, ())

    def test_missing_or_invalid_digests_refused(self):
        for field_name, label in (
                ("artifact_digest", "artifact"),
                ("policy_digest", "policy"),
                ("suite_digest", "suite")):
            decision = evaluate_release_gate(
                good_report(**{field_name: None}))
            self.assertFalse(decision.allowed)
            self.assertIn(f"missing_{label}_digest", decision.reasons)
            decision = evaluate_release_gate(
                good_report(**{field_name: "not-a-digest"}))
            self.assertIn(f"invalid_{label}_digest", decision.reasons)

    def test_failed_tests_and_no_evidence_refused(self):
        decision = evaluate_release_gate(good_report(
            tests=TestCounts(total=10, passed=9, failed=1, skipped=0)))
        self.assertIn("failed_tests", decision.reasons)
        decision = evaluate_release_gate(good_report(
            tests=TestCounts(total=0, passed=0, failed=0, skipped=0)))
        self.assertIn("no_test_evidence", decision.reasons)

    def test_inconsistent_counts_rejected_at_construction(self):
        with self.assertRaises(GenerationError) as ctx:
            TestCounts(total=10, passed=9, failed=0, skipped=0)
        self.assertEqual(ctx.exception.code, "invalid_test_counts")
        with self.assertRaises(GenerationError):
            TestCounts(total=1, passed=True, failed=0, skipped=0)
        with self.assertRaises(GenerationError):
            TestCounts(total=-1, passed=0, failed=0, skipped=0)

    def test_skipped_capability_not_released_but_rest_may(self):
        decision = evaluate_release_gate(good_report(
            tests=TestCounts(total=100, passed=97, failed=0, skipped=3),
            capabilities=(CapabilityResult("l2_runner", skipped=3),
                          CapabilityResult("core"))))
        self.assertTrue(decision.allowed)
        self.assertEqual(decision.not_released_capabilities,
                         ("l2_runner",))

    def test_unattributed_skips_refused(self):
        decision = evaluate_release_gate(good_report(
            tests=TestCounts(total=100, passed=97, failed=0, skipped=3)))
        self.assertFalse(decision.allowed)
        self.assertIn("unattributed_skipped_tests", decision.reasons)
        decision = evaluate_release_gate(good_report(
            tests=TestCounts(total=100, passed=97, failed=0, skipped=3),
            capabilities=(CapabilityResult("l2_runner", skipped=1),)))
        self.assertIn("unattributed_skipped_tests", decision.reasons)

    def test_capability_counts_contradicting_totals_refused(self):
        decision = evaluate_release_gate(good_report(
            capabilities=(CapabilityResult("l2_runner", skipped=1),)))
        self.assertIn("invalid_capability_counts", decision.reasons)

    def test_unmeasured_required_metric_refused(self):
        metrics = good_report().metrics[:3]  # throughput missing
        decision = evaluate_release_gate(good_report(metrics=metrics))
        self.assertIn("metric_unmeasured:event_throughput",
                      decision.reasons)
        metrics = (MetricResult("publisher_p95_increment", None,
                                "ms", 1.0),) + good_report().metrics[1:]
        decision = evaluate_release_gate(good_report(metrics=metrics))
        self.assertIn("metric_unmeasured:publisher_p95_increment",
                      decision.reasons)
        self.assertEqual(metrics[0].status, "unmeasured")

    def test_metric_target_missed_and_boundary(self):
        metrics = (MetricResult("publisher_p95_increment", 1.01,
                                "ms", 1.0),) + good_report().metrics[1:]
        decision = evaluate_release_gate(good_report(metrics=metrics))
        self.assertIn("metric_target_missed:publisher_p95_increment",
                      decision.reasons)
        at_target = MetricResult("publisher_p95_increment", 1.0,
                                 "ms", 1.0)
        self.assertEqual(at_target.status, "passed")
        below = MetricResult("event_throughput", 9999, "events/s",
                             10000, direction="at_least")
        self.assertEqual(below.status, "failed")

    def test_metric_unit_mismatch_and_duplicates_refused(self):
        metrics = (MetricResult("publisher_p95_increment", 0.5,
                                "s", 1.0),) + good_report().metrics[1:]
        decision = evaluate_release_gate(good_report(metrics=metrics))
        self.assertIn("metric_unit_mismatch:publisher_p95_increment",
                      decision.reasons)
        metrics = good_report().metrics + (
            MetricResult("termination_time", 1.0, "s", 2.0),)
        decision = evaluate_release_gate(good_report(metrics=metrics))
        self.assertIn("duplicate_metric", decision.reasons)

    def test_custom_required_metrics(self):
        decision = evaluate_release_gate(good_report(
            metrics=(),
            required_metrics=(RequiredMetric("rss_peak", "MiB"),)))
        self.assertEqual(decision.reasons, ("metric_unmeasured:rss_peak",))

    def test_mixed_generation_refused(self):
        decision = evaluate_release_gate(good_report(
            observed_generation_digests=(D, E)))
        self.assertIn("mixed_generation", decision.reasons)
        decision = evaluate_release_gate(good_report(
            observed_generation_digests=(E,)))
        self.assertIn("generation_mismatch", decision.reasons)
        decision = evaluate_release_gate(good_report(
            observed_generation_digests=()))
        self.assertIn("missing_generation_evidence", decision.reasons)
        decision = evaluate_release_gate(good_report(
            generation_digest=None))
        self.assertIn("missing_generation_digest", decision.reasons)
        decision = evaluate_release_gate(good_report(
            observed_generation_digests=("junk",)))
        self.assertIn("invalid_observed_generation_digest",
                      decision.reasons)
        # Same generation observed twice is not mixed.
        decision = evaluate_release_gate(good_report(
            observed_generation_digests=(D, D)))
        self.assertTrue(decision.allowed)

    def test_reasons_collected_in_fixed_order(self):
        decision = evaluate_release_gate(good_report(
            artifact_digest=None,
            tests=TestCounts(total=2, passed=1, failed=1, skipped=0),
            metrics=(),
            observed_generation_digests=(D, E)))
        self.assertEqual(
            decision.reasons,
            ("missing_artifact_digest", "mixed_generation",
             "failed_tests",
             "metric_unmeasured:publisher_p95_increment",
             "metric_unmeasured:job_cold_start_p95",
             "metric_unmeasured:termination_time",
             "metric_unmeasured:event_throughput"))

    def test_no_required_metrics_is_missing_evidence(self):
        decision = evaluate_release_gate(good_report(
            metrics=(), required_metrics=()))
        self.assertFalse(decision.allowed)
        self.assertIn("no_required_metrics", decision.reasons)

    def test_metric_value_validation(self):
        for bad in (float("nan"), float("inf"), "fast", True):
            with self.assertRaises(GenerationError) as ctx:
                MetricResult("m", bad, "ms", 1.0)
            self.assertEqual(ctx.exception.code, "invalid_metric")
        with self.assertRaises(GenerationError):
            MetricResult("Bad Name", 1.0, "ms", 1.0)
        with self.assertRaises(GenerationError):
            MetricResult("m", 1.0, "ms", 1.0, direction="sideways")


if __name__ == "__main__":
    unittest.main()
