import unittest
from unittest.mock import create_autospec

from forgemind.bootstrap import build_controller
from forgemind.core import errors
from forgemind.core.interfaces import ModelGateway
from forgemind.core.models import (
    ExpertSpec,
    ModelRequest,
    ModelResponse,
    Task,
    TaskEvent,
    TaskStatus,
    Usage,
)
from forgemind.gateway import MockGateway
from forgemind.runtime import ExpertRegistry, ExpertRuntime


class CoreTests(unittest.TestCase):
    def test_domain_errors(self) -> None:
        for error in (
            errors.InvalidTransition,
            errors.BudgetExhausted,
            errors.ConcurrencyError,
            errors.GatewayError,
        ):
            with (
                self.subTest(error=error),
                self.assertRaisesRegex(errors.ForgeMindError, "detail"),
            ):
                raise error("detail")

    def test_defaults_and_usage_are_independent(self) -> None:
        a, b = Task("x"), Task("x")
        self.assertNotEqual(a.id, b.id)
        a.usage.input_tokens = 7
        total = a.usage + Usage(1, 3)
        self.assertEqual(
            (total.input_tokens, total.output_tokens, total.total), (8, 3, 11)
        )
        self.assertEqual((a.usage.total, b.usage.total), (7, 0))
        event = TaskEvent(a.id, "created")
        event.payload["x"] = 1
        self.assertEqual(TaskEvent(a.id, "created").payload, {})
        self.assertEqual(
            {s for s in TaskStatus if s.terminal},
            {TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED},
        )

    def test_response_boundaries(self) -> None:
        limit = 2**31 - 1
        self.assertEqual(
            ModelResponse("ok", Usage(limit, limit)).usage.total, 2 * limit
        )
        for count in [True, False, -1, 0.5, "1", None, limit + 1]:
            for usage in [Usage(count, 0), Usage(0, count)]:  # type: ignore[arg-type]  # Deliberately invalid input.
                with self.subTest(usage=usage), self.assertRaises(errors.GatewayError):
                    ModelResponse("ok", usage)
        with self.assertRaises(errors.GatewayError):
            ModelResponse("ok", None)  # type: ignore[arg-type]  # Deliberately invalid input.
        with self.assertRaises(errors.GatewayError):
            ModelResponse(chr(0xD800))


class RuntimeTests(unittest.TestCase):
    def test_prompt_and_result_without_task_mutation(self) -> None:
        gw = create_autospec(ModelGateway, instance=True)
        gw.generate.return_value = ModelResponse("result", Usage(4, 2))
        task = Task("original", feedback="add tests")
        expert = ExpertSpec("dev", "Writer", model="custom")
        result = ExpertRuntime(gw).execute(expert, task)
        gw.generate.assert_called_once_with(
            ModelRequest(
                "custom",
                "You are the Writer expert.",
                "original\n\nReviewer feedback to address: add tests",
            )
        )
        self.assertEqual(
            (result.task_id, result.expert_id, result.output, result.usage),
            (task.id, "dev", "result", Usage(4, 2)),
        )
        self.assertEqual(
            (task.prompt, task.feedback, task.result), ("original", "add tests", None)
        )

    def test_mock_script_then_fallback(self) -> None:
        script = ["first", "second"]
        gateway = MockGateway(script)
        req = ModelRequest("custom", "writer", "x" * 130)
        answers = [gateway.generate(req) for _ in range(3)]
        self.assertEqual(
            [r.text for r in answers], script + ["Expert result for: " + "x" * 120]
        )
        self.assertEqual(answers[0], ModelResponse("first", Usage(33, 2), "custom"))
        self.assertEqual(gateway.calls, [req] * 3)

    def test_registry_lookup_ties_and_no_match(self) -> None:
        registry = ExpertRegistry()
        self.assertIn(registry.reviewer(), registry.all())
        with self.assertRaises(KeyError):
            registry.get("unknown")
        self.assertEqual(registry.route("DESIGN code").id, "architect")
        self.assertEqual(registry.route("DESIGN CODE FIX").id, "developer")
        self.assertEqual(registry.route("review quality").id, "developer")
        custom = ExpertSpec("custom", "Writer", ["WRITE"])
        other = ExpertSpec("other", "Other")
        registry = ExpertRegistry([other, custom])
        self.assertIs(registry.route("write"), custom)
        self.assertIs(registry.route("unknown"), other)
        with self.assertRaises(ValueError):
            ExpertRegistry([ExpertSpec("reviewer", "Reviewer")]).route("work")

    def test_default_registries_do_not_share_mutable_experts(self) -> None:
        first, second = ExpertRegistry(), ExpertRegistry()
        caps = first.get("tester").capabilities
        caps.append("custom")
        self.addCleanup(caps.pop)
        self.assertNotIn("custom", second.get("tester").capabilities)

    def test_bootstrap_preserves_falsey_gateway_and_isolates_databases(self) -> None:
        class EmptyGateway(MockGateway):
            def __len__(self) -> int:
                return 0

        gateway = EmptyGateway()
        ctl = build_controller(gateway=gateway)
        other = build_controller()
        self.addCleanup(ctl.repo.close)
        self.addCleanup(other.repo.close)
        task = ctl.run(ctl.submit("code").id)
        self.assertEqual(len(gateway.calls), 3)
        with self.assertRaises(KeyError):
            other.repo.get(task.id)
