import json
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import FrozenInstanceError
from threading import Barrier
from unittest.mock import Mock

from forgemind.tools import (
    MAX_ARGUMENT_BYTES, MAX_ARGUMENT_DEPTH, MAX_OUTPUT_BYTES, ToolGateway,
    ToolPolicy, ToolRegistry, ToolSpec,
)


class ConfigurationTests(unittest.TestCase):
    def test_registry_snapshot_and_unique_names(self):
        spec = ToolSpec("lookup")
        registry = ToolRegistry([spec])
        gateway = ToolGateway(registry, ToolPolicy())
        with self.assertRaises(ValueError):
            registry.register(ToolSpec("lookup", requires_approval=False))
        with self.assertRaises(FrozenInstanceError):
            spec.cost = 0
        self.assertIs(registry.get("lookup"), spec)
        self.assertEqual(registry.all(), (spec,))
        registry.register(ToolSpec("later"))
        self.assertEqual(gateway.invoke("dev", "later", {}).reason, "unknown_tool")

    def test_invalid_config(self):
        for name in ["", "a b", "*", "../tool", "x" * 129, None]:
            with self.subTest(name=name), self.assertRaises(ValueError):
                ToolSpec(name)
        for key in ["max_calls", "window_seconds", "budget", "cost"]:
            for value in [-1, True, 1.5, float("nan"), "5"] + (
                [] if key == "budget" else [0]
            ):
                with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                    ToolSpec("x", **{key: value})
        with self.assertRaises(ValueError):
            ToolSpec("x", requires_approval=0)
        with self.assertRaises(ValueError):
            ToolGateway(ToolRegistry(), ToolPolicy(), audit_capacity=0)

    def test_exact_rules_and_snapshot(self):
        allow = {"dev": ["lookup", "change"]}
        policy = ToolPolicy(allow=allow, deny={"dev": ["change"]})
        allow["dev"].append("added")
        self.assertTrue(policy.allows("dev", "lookup"))
        for agent, name in [
            ("dev", "change"),
            ("dev", "added"),
            ("Dev", "lookup"),
            ("dev", "Lookup"),
        ]:
            self.assertFalse(policy.allows(agent, name))
        for rules in [{"dev": "lookup"}, {"*": []}, {"dev": ["*"]}]:
            with self.assertRaises(ValueError):
                ToolPolicy(deny=rules)


class GatewayTests(unittest.TestCase):
    def setUp(self):
        self.sandbox = Mock()
        self.sandbox.execute.return_value = "private-output"
        self.now = 0.0
        self.registry = ToolRegistry(
            [ToolSpec("lookup", requires_approval=False), ToolSpec("publish")]
        )
        self.policy = ToolPolicy(
            allow={"dev": ["lookup", "publish"], "tester": ["lookup", "publish"]},
            deny={"tester": ["publish"]},
        )

    def gateway(self, *specs, **kwargs):
        return ToolGateway(
            ToolRegistry(specs) if specs else self.registry,
            self.policy,
            sandbox=self.sandbox,
            clock=lambda: self.now,
            **kwargs,
        )

    def test_disabled_without_adapter(self):
        gateway = ToolGateway(self.registry, self.policy)
        self.assertEqual(gateway.invoke("dev", "lookup", {}).reason, "sandbox_disabled")

    def test_denials_audited_before_callbacks(self):
        approve = Mock(return_value=True)
        gateway = self.gateway(human_approval=approve)
        for agent, tool, reason in [
            ("other", "lookup", "permission_denied"),
            ("tester", "publish", "permission_denied"),
            ("dev", "missing", "unknown_tool"),
            ([], "lookup", "invalid_identity"),
            ("dev", "bad\nname", "invalid_identity"),
        ]:
            result = gateway.invoke(agent, tool, {"agent": "dev", "approved": True})
            self.assertEqual((result.outcome, result.reason), ("denied", reason))
            self.assertEqual(gateway.audit_log()[-1].call_id, result.call_id)
        self.assertEqual(len(gateway.audit_log()), 5)
        self.assertEqual(gateway.audit_log()[-1].tool, "<invalid>")
        approve.assert_not_called()
        self.sandbox.execute.assert_not_called()

    def test_only_explicit_human_approval(self):
        self.assertEqual(
            self.gateway().invoke("dev", "publish", {"approved": True}).reason,
            "approval_required",
        )
        approve = Mock(
            side_effect=[False, 1, "yes", RuntimeError("private"), True, False]
        )
        gateway = self.gateway(ToolSpec("publish", budget=1), human_approval=approve)
        reasons = [gateway.invoke("dev", "publish", {}).reason for _ in range(6)]
        self.assertEqual(
            reasons,
            ["approval_denied"] * 3 + ["approval_error", "ok", "approval_denied"],
        )
        self.sandbox.execute.assert_called_once()
        self.assertNotIn("private", repr(gateway.audit_log()))

    def test_approved_arguments_are_frozen(self):
        args = {"items": ["private-input"]}

        def approve(call):
            args["items"].clear()
            self.assertNotIn("private-input", repr(call))
            return True

        callback = Mock(side_effect=approve)
        result = self.gateway(human_approval=callback).invoke("dev", "publish", args)
        call = self.sandbox.execute.call_args.args[0]
        self.assertIs(call, callback.call_args.args[0])
        self.assertEqual(json.loads(call.arguments_json), {"items": ["private-input"]})
        self.assertEqual(result.output, "private-output")
        self.assertNotIn("private", repr(result))

    def test_invalid_arguments_never_dispatched(self):
        circular = {}
        circular["cycle"] = circular
        approve = Mock(return_value=True)
        gateway = self.gateway(human_approval=approve)
        for args in [
            None,
            [],
            circular,
            {"x": object()},
            {"x": float("inf")},
            {"nested": [{1: 2}]},
        ]:
            self.assertEqual(
                gateway.invoke("dev", "publish", args).reason, "invalid_arguments"
            )
        approve.assert_not_called()
        self.sandbox.execute.assert_not_called()

    def test_argument_size_and_depth_are_bounded_before_approval(self):
        approve = Mock(return_value=True)
        gateway = self.gateway(human_approval=approve)
        deep = {}
        for _ in range(MAX_ARGUMENT_DEPTH + 2):
            deep = {"nested": deep}
        invalid = [
            {"text": "x" * MAX_ARGUMENT_BYTES},
            {"text": "雪" * (MAX_ARGUMENT_BYTES // 6 + 1)},
            deep,
        ]
        for arguments in invalid:
            result = gateway.invoke("dev", "publish", arguments)
            self.assertEqual((result.outcome, result.reason), ("denied", "invalid_arguments"))
        approve.assert_not_called()
        self.sandbox.execute.assert_not_called()

    def test_tool_output_is_bounded_and_malformed_unicode_is_rejected(self):
        gateway = self.gateway(ToolSpec("lookup", requires_approval=False))
        for output in ("x" * (MAX_OUTPUT_BYTES + 1), "\ud800"):
            self.sandbox.execute.return_value = output
            result = gateway.invoke("dev", "lookup", {})
            self.assertEqual((result.outcome, result.reason, result.output),
                             ("failed", "invalid_output", None))

    def test_audit_order_charges_and_privacy(self):
        gateway = self.gateway(audit_capacity=2)
        gateway.invoke("other", "lookup", {})
        snapshot = gateway.audit_log()
        result = gateway.invoke("dev", "lookup", {"text": "private-input"})
        entries = gateway.audit_log()
        self.assertEqual(len(snapshot), 1)
        self.assertEqual(
            [(e.outcome, e.charged) for e in entries],
            [("allowed", 1), ("succeeded", 0)],
        )
        for entry in entries:
            self.assertEqual(
                (entry.call_id, entry.agent_id, entry.tool),
                (result.call_id, "dev", "lookup"),
            )
            self.assertIsNotNone(entry.timestamp.tzinfo)
            with self.assertRaises(FrozenInstanceError):
                entry.reason = "changed"
        self.assertNotIn("private", repr(entries))

    def test_failed_calls_still_charged(self):
        self.sandbox.execute.side_effect = [ValueError("private"), None]
        gateway = self.gateway(
            ToolSpec("lookup", cost=3, budget=8, requires_approval=False)
        )
        results = [gateway.invoke("dev", "lookup", {}) for _ in range(3)]
        self.assertEqual(
            [r.reason for r in results],
            ["sandbox_error", "invalid_output", "budget_exceeded"],
        )
        self.assertEqual([r.outcome for r in results], ["failed", "failed", "denied"])
        self.assertNotIn("private", repr(gateway.audit_log()))
        self.assertEqual(sum(e.charged for e in gateway.audit_log()), 6)

    def test_sliding_window_shared_across_agents(self):
        gateway = self.gateway(
            ToolSpec(
                "lookup",
                max_calls=2,
                window_seconds=10,
                budget=3,
                requires_approval=False,
            )
        )
        for now, agent, reason in [
            (0, "dev", "ok"),
            (7, "dev", "ok"),
            (9.99, "tester", "rate_limited"),
            (10, "tester", "ok"),
            (100, "dev", "budget_exceeded"),
        ]:
            self.now = now
            self.assertEqual(gateway.invoke(agent, "lookup", {}).reason, reason)

    def test_tools_have_independent_limits(self):
        gateway = self.gateway(
            ToolSpec("lookup", budget=0, requires_approval=False),
            ToolSpec("publish"),
            human_approval=lambda call: True,
        )
        self.assertEqual(gateway.invoke("dev", "lookup", {}).reason, "budget_exceeded")
        self.assertEqual(gateway.invoke("dev", "publish", {}).reason, "ok")

    def test_clock_errors_fail_closed(self):
        gateway = self.gateway()
        for now in [5, -1, float("nan"), float("inf"), None, 6]:
            self.now = now
            self.assertEqual(
                gateway.invoke("dev", "lookup", {}).reason,
                "ok" if now in (5, 6) else "invalid_clock",
            )

    def test_concurrent_approvals_reserve_atomically(self):
        for limits, reason in [
            ({"budget": 3}, "budget_exceeded"),
            ({"max_calls": 3}, "rate_limited"),
        ]:
            barrier = Barrier(8, timeout=5)

            def approve(call):
                barrier.wait()
                return True

            gateway = self.gateway(
                ToolSpec("publish", **limits), human_approval=approve
            )
            with ThreadPoolExecutor(8) as pool:
                results = list(
                    pool.map(lambda _: gateway.invoke("dev", "publish", {}), range(8))
                )
            self.assertCountEqual(
                [r.reason for r in results], ["ok"] * 3 + [reason] * 5
            )
            self.assertEqual(len({r.call_id for r in results}), 8)
            self.assertEqual(sum(e.charged for e in gateway.audit_log()), 3)

    def test_empty_policy_denies_registered_tool(self):
        gateway = ToolGateway(self.registry, ToolPolicy(), sandbox=self.sandbox)
        self.assertEqual(
            gateway.invoke("dev", "lookup", {}).reason, "permission_denied"
        )
        self.sandbox.execute.assert_not_called()

    def test_failure_counts_toward_window(self):
        gateway = self.gateway(ToolSpec("lookup", max_calls=1, requires_approval=False))
        self.sandbox.execute.side_effect = RuntimeError()
        self.assertEqual(gateway.invoke("dev", "lookup", {}).reason, "sandbox_error")
        self.assertEqual(gateway.invoke("dev", "lookup", {}).reason, "rate_limited")
        self.sandbox.execute.assert_called_once()

    def test_dispatch_is_audited_before_parallel_execution(self):
        barrier = Barrier(2, timeout=5)
        gateway = self.gateway()

        def execute(call):
            barrier.wait()
            return next(
                e.outcome for e in gateway.audit_log() if e.call_id == call.call_id
            )

        self.sandbox.execute.side_effect = execute
        with ThreadPoolExecutor(2) as pool:
            results = list(
                pool.map(
                    lambda agent: gateway.invoke(agent, "lookup", {}), ["dev", "tester"]
                )
            )
        self.assertEqual([r.output for r in results], ["allowed", "allowed"])
