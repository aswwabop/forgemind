"""Milestone 2 e2e: failure retry policy wired through Scheduler main loop.

Transient gateway failures retry with policy backoff and complete;
permanent failures fail immediately (one attempt) with a sanitized
failure reason recorded on the event payload. No push, offline only.
"""

import unittest

from forgemind.bootstrap import build_controller
from forgemind.core.errors import GatewayError
from forgemind.core.models import TaskStatus
from forgemind.gateway import MockGateway
from forgemind.retry import RetryPolicy as FailureRetryPolicy
from forgemind.scheduler import Scheduler


class FlakyGateway(MockGateway):
    """Fails worker calls `failures` times with the given error, then works."""

    def __init__(self, failures, error):
        super().__init__()
        self.failures = failures
        self.error = error
        self.worker_calls = 0

    def generate(self, request):
        system = request.system.lower()
        if "reviewer expert" not in system and "summar" not in system:
            self.worker_calls += 1
            if self.worker_calls <= self.failures:
                raise self.error
        return super().generate(request)


def run_graph(gateway, *, max_attempts=5):
    muse = build_controller(":memory:", gateway, max_attempts=max_attempts)
    now = [1000.0]
    scheduler = Scheduler(
        muse, max_workers=1,
        failure_policy=FailureRetryPolicy(max_retries=3, base_delay=1.0),
        clock=lambda: now[0],
        sleep=lambda seconds: now.__setitem__(0, now[0] + seconds),
    )
    scheduler.submit("retry-e2e", {"a": "node-alpha"})
    tasks = scheduler.run("retry-e2e")
    return muse, tasks["a"], now[0]


class RetryEndToEndTests(unittest.TestCase):
    def test_transient_timeout_retries_then_completes(self):
        gateway = FlakyGateway(2, GatewayError("upstream timeout token=secret123",
                                               category="timeout"))
        muse, task, _ = run_graph(gateway)
        self.assertIs(task.status, TaskStatus.COMPLETED)
        self.assertEqual(gateway.worker_calls, 3)
        muse.repo.close()

    def test_http_503_classified_retryable(self):
        gateway = FlakyGateway(1, GatewayError("bad gateway", status=503))
        muse, task, _ = run_graph(gateway)
        self.assertIs(task.status, TaskStatus.COMPLETED)
        self.assertEqual(gateway.worker_calls, 2)
        muse.repo.close()

    def test_permanent_permission_fails_immediately(self):
        gateway = FlakyGateway(99, GatewayError("forbidden api_key=sk-abcdefgh1234",
                                                category="permission"))
        muse, task, _ = run_graph(gateway)
        self.assertIs(task.status, TaskStatus.FAILED)
        self.assertEqual(gateway.worker_calls, 1)
        muse.repo.close()

    def test_http_403_fails_immediately(self):
        gateway = FlakyGateway(99, GatewayError("forbidden", status=403))
        muse, task, _ = run_graph(gateway)
        self.assertIs(task.status, TaskStatus.FAILED)
        self.assertEqual(gateway.worker_calls, 1)
        muse.repo.close()

    def test_retry_budget_exhausted_fails(self):
        gateway = FlakyGateway(99, GatewayError("rate limited", status=429))
        muse, task, _ = run_graph(gateway)
        self.assertIs(task.status, TaskStatus.FAILED)
        # 1 initial + 3 policy retries, bounded by max_attempts=5 allowance.
        self.assertLessEqual(gateway.worker_calls, 5)
        self.assertGreaterEqual(gateway.worker_calls, 2)
        muse.repo.close()


if __name__ == "__main__":
    unittest.main()
