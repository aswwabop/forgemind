import unittest
from typing import Any
from unittest.mock import Mock, patch

from forgemind.bootstrap import build_controller
from forgemind.core.errors import GatewayError, InvalidTransition
from forgemind.core.models import ModelResponse, Task, TaskStatus, Usage
from forgemind.muse import MuseController
from forgemind.storage import SqliteTaskRepository


class ControllerEdgeTests(unittest.TestCase):
    def controller(
        self, *steps: str | GatewayError, **limits: Any
    ) -> MuseController[SqliteTaskRepository]:
        gateway = self.gateway = Mock()
        gateway.generate.side_effect = [
            ModelResponse(s, Usage(1, 2)) if isinstance(s, str) else s for s in steps
        ]
        ctl = build_controller(gateway=gateway, **limits)
        self.addCleanup(ctl.repo.close)
        return ctl

    def check_failure(
        self,
        ctl: MuseController[SqliteTaskRepository],
        reason: str,
        calls: int,
        replies: int,
    ) -> Task:
        task = ctl.run(ctl.submit("code").id)
        self.assertEqual(task.status, TaskStatus.FAILED)
        self.assertEqual(ctl.repo.get(task.id), task)
        self.assertIsNone(task.summary)
        self.assertEqual(task.usage, Usage(replies, 2 * replies))
        history = ctl.repo.events(task.id)
        self.assertEqual(len(history), task.version)
        self.assertEqual(
            history[-1],
            dict(type="task.failed", actor="muse", payload={"reason": reason}),
        )
        with self.assertRaises(InvalidTransition):
            ctl.run(task.id)
        self.assertEqual(self.gateway.generate.call_count, calls)
        return task

    def test_retry_success_and_revision_feedback(self) -> None:
        ctl = self.controller(
            GatewayError(), "v1", " ReViSiOn : fix", "v2", "Approved: ok", "done"
        )
        task = ctl.run(ctl.submit("code").id)
        self.assertEqual(
            (task.status, task.attempts, task.revisions, task.usage),
            (TaskStatus.COMPLETED, 3, 1, Usage(5, 10)),
        )
        requests = [call.args[0] for call in self.gateway.generate.call_args_list]
        self.assertEqual(requests[0], requests[1])
        self.assertIn(" ReViSiOn : fix", requests[3].prompt)
        self.assertIn("v2", requests[-1].prompt)
        self.assertNotIn("v1", requests[-1].prompt)
        self.assertEqual(ctl.repo.events(task.id)[2]["payload"], {"retry": 1})

    def test_revisions_do_not_reset_retry_allowance(self) -> None:
        ctl = self.controller(GatewayError(), "v1", "revision: edit", GatewayError())
        task = self.check_failure(ctl, "expert gateway error", 4, 2)
        self.assertEqual((task.attempts, task.revisions), (3, 1))

    def test_review_and_summary_failures_keep_draft(self) -> None:
        for stage, steps in [("review", ["draft"]), ("summary", ["draft", "approved"])]:
            with self.subTest(stage=stage):
                ctl = self.controller(*steps, GatewayError())
                task = self.check_failure(
                    ctl, stage + " gateway error", len(steps) + 1, len(steps)
                )
                self.assertEqual(task.result, "draft")

    def test_rejection_is_durable_and_never_summarized(self) -> None:
        for label in (" REJECTED: incorrect", "APPROVED maybe", "???", ":approved"):
            with self.subTest(label=label):
                ctl = self.controller("draft", label)
                self.check_failure(ctl, "review rejected", 2, 2)
                row = ctl.repo._conn.execute(
                    "SELECT reviewer_id, verdict, feedback, rationale FROM reviews"
                ).fetchone()
                self.assertEqual(tuple(row), ("reviewer", "rejected", label, label))

    def test_token_exhaustion_during_revision_keeps_last_run(self) -> None:
        ctl = self.controller("draft", "revision: edit", "revised", token_budget=8)
        task = self.check_failure(ctl, "token budget exhausted", 3, 3)
        self.assertEqual(task.revisions, 1)
        rows = ctl.repo._conn.execute("SELECT output FROM agent_runs ORDER BY rowid")
        self.assertEqual([r[0] for r in rows], ["draft", "revised"])

    def test_revision_exhaustion(self) -> None:
        ctl = self.controller("draft", "revision", "v2", "revision", max_revisions=1)
        task = self.check_failure(ctl, "revision budget exhausted", 4, 4)
        self.assertEqual((task.revisions, task.attempts), (1, 2))

    def test_deadline_before_retry(self) -> None:
        ctl = self.controller(GatewayError(), time_budget=1)
        with patch("forgemind.muse.controller.monotonic", side_effect=[0, 0, 0, 1, 1]):
            self.check_failure(ctl, "time budget exhausted", 1, 0)

    def test_invalid_deadlines(self) -> None:
        for seconds in [True, -1, None, float("inf"), float("nan"), "1"]:
            with (
                self.subTest(seconds=seconds),
                self.assertRaisesRegex(ValueError, "time_budget"),
            ):
                self.controller(time_budget=seconds)
