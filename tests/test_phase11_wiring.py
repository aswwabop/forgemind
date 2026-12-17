import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from forgemind.bootstrap import build_controller  # noqa: E402
from forgemind.coordination import (  # noqa: E402
    CoordinationError, LeaseStore, Outbox, ToolLedger)
from forgemind.core.errors import ConcurrencyError  # noqa: E402
from forgemind.core.models import ExecutionPolicy, TaskStatus  # noqa: E402
from forgemind.scheduler import Scheduler  # noqa: E402
from forgemind.tools import ToolGateway, ToolPolicy, ToolRegistry, ToolSpec  # noqa: E402


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.path = os.path.join(self.dir.name, "coord.db")


class WindowTests(Base):
    def test_window_rollover_no_double_charge(self):
        led = ToolLedger(self.path)
        a = led.reserve("k1", "search", 6, 10, window_seconds=60, now=100)
        self.assertTrue(a.fresh)
        self.assertEqual(a.window_start, 60.0)
        with self.assertRaises(CoordinationError) as cm:
            led.reserve("k2", "search", 6, 10, window_seconds=60, now=110)
        self.assertEqual(cm.exception.code, "quota_exceeded")
        # Replay after rollover returns original, charges nothing new.
        replay = led.reserve("k1", "search", 6, 10, window_seconds=60, now=1000)
        self.assertFalse(replay.fresh)
        self.assertEqual(replay.window_start, 60.0)
        # New bucket has full quota again.
        led.reserve("k3", "search", 10, 10, window_seconds=60, now=1000)
        self.assertEqual(led.usage("search", window_seconds=60, now=1000), 10)
        self.assertEqual(led.usage("search"), 16)  # lifetime view sums all

    def test_max_calls_per_window(self):
        led = ToolLedger(self.path)
        for i in range(2):
            led.reserve(f"k{i}", "t", 1, 100, window_seconds=60,
                        max_calls=2, now=10)
        with self.assertRaises(CoordinationError) as cm:
            led.reserve("k9", "t", 1, 100, window_seconds=60,
                        max_calls=2, now=20)
        self.assertEqual(cm.exception.code, "rate_limited")
        led.reserve("k9", "t", 1, 100, window_seconds=60, max_calls=2, now=70)

    def test_released_re_reserve_and_prune_tombstone(self):
        led = ToolLedger(self.path)
        led.reserve("k1", "t", 5, 5, window_seconds=60, now=10)
        led.release("k1")
        again = led.reserve("k1", "t", 5, 5, window_seconds=60, now=70)
        self.assertTrue(again.fresh)
        self.assertEqual(again.window_start, 60.0)
        led.settle("k1")
        # Reserved/unknown never pruned; settled old bucket pruned.
        led.reserve("k2", "t", 1, 100, window_seconds=60, now=70)
        self.assertEqual(led.prune(before=120), 1)
        with self.assertRaises(CoordinationError) as cm:
            led.reserve("k1", "t", 5, 5, window_seconds=60, now=1000)
        self.assertEqual(cm.exception.code, "key_retired")
        self.assertEqual(led.usage("t", window_seconds=60, now=70), 1)

    def test_lifetime_rows_count_in_window(self):
        led = ToolLedger(self.path)
        led.reserve("old", "t", 4, 10)  # lifetime row
        with self.assertRaises(CoordinationError):
            led.reserve("new", "t", 7, 10, window_seconds=60, now=10)
        led.reserve("new", "t", 6, 10, window_seconds=60, now=10)


class Sandbox:
    def __init__(self, fail=False):
        self.calls = 0
        self.fail = fail

    def execute(self, call):
        self.calls += 1
        if self.fail:
            raise RuntimeError("boom")
        return "ok"


def gateway(path, sandbox, now, **kw):
    spec = ToolSpec("search", max_calls=2, window_seconds=60, budget=10,
                    cost=6, requires_approval=False)
    return ToolGateway(ToolRegistry([spec]),
                       ToolPolicy(allow={"agent1": ["search"]}),
                       sandbox=sandbox, wall_clock=lambda: now[0], **kw)


class GatewayWiringTests(Base):
    def test_durable_quota_across_gateways_and_rollover(self):
        now = [100.0]
        sb = Sandbox()
        g1 = gateway(self.path, sb, now, ledger=ToolLedger(self.path))
        self.assertEqual(g1.invoke("agent1", "search", {}).outcome, "succeeded")
        # Second gateway/process sharing the ledger sees the charge.
        g2 = gateway(self.path, sb, now, ledger=ToolLedger(self.path))
        r = g2.invoke("agent1", "search", {})
        self.assertEqual((r.outcome, r.reason), ("denied", "budget_exceeded"))
        now[0] = 1000.0  # next window
        self.assertEqual(g2.invoke("agent1", "search", {}).outcome, "succeeded")
        self.assertEqual(sb.calls, 2)

    def test_idempotency_key_never_executes_twice(self):
        now = [100.0]
        sb = Sandbox()
        g = gateway(self.path, sb, now, ledger=ToolLedger(self.path),
                    outbox=Outbox(self.path))
        kw = {"idempotency_key": "call-1"}
        self.assertEqual(g.invoke("agent1", "search", {"q": 1}, **kw).outcome,
                         "succeeded")
        r = g.invoke("agent1", "search", {"q": 1}, **kw)
        self.assertEqual((r.outcome, r.reason), ("denied", "duplicate_call"))
        r = g.invoke("agent1", "search", {"q": 2}, **kw)
        self.assertEqual(r.reason, "idempotency_conflict")
        self.assertEqual(sb.calls, 1)
        out = Outbox(self.path)
        out.subscribe("audit")
        events = out.poll("audit")
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].payload["outcome"], "succeeded")

    def test_sandbox_failure_marks_unknown_not_refunded(self):
        now = [100.0]
        sb = Sandbox(fail=True)
        led = ToolLedger(self.path)
        g = gateway(self.path, sb, now, ledger=led)
        r = g.invoke("agent1", "search", {}, idempotency_key="c1")
        self.assertEqual(r.outcome, "failed")
        self.assertEqual(led.usage("search", window_seconds=60, now=100), 6)
        # Host reconciles as not-acted; only then may the key retry.
        led.reconcile("c1", "released")
        sb.fail = False
        r = g.invoke("agent1", "search", {}, idempotency_key="c1")
        self.assertEqual(r.outcome, "succeeded")


class SchedulerLeaseTests(Base):
    def setUp(self):
        super().setUp()
        self.db = Path(self.dir.name) / "schedule.sqlite"
        self.now = 1000.0
        self.muse = build_controller(self.db)
        self.addCleanup(self.muse.repo.close)
        self.muse.repo.migrate()

    def scheduler(self, store, owner):
        return Scheduler(self.muse, execution=ExecutionPolicy(), max_workers=1,
                         clock=lambda: self.now, sleep=lambda d: None,
                         lease_store=store, lease_owner=owner, lease_ttl=30)

    def test_lease_held_by_other_blocks_run(self):
        store = LeaseStore(self.path)
        sched = self.scheduler(store, "owner-a")
        sched.submit("g1", {"a": "do a"})
        import hashlib
        resource = "graph-" + hashlib.sha256(b"g1").hexdigest()[:32]
        store.acquire(resource, "owner-b", 30, now=self.now)
        with self.assertRaises(ConcurrencyError):
            sched.run_ready("g1")
        # After expiry the same scheduler takes over and completes.
        self.now += 31
        tasks = sched.run_ready("g1")
        self.assertEqual(tasks["a"].status, TaskStatus.COMPLETED)
        # Lease released afterwards: another owner can acquire at once.
        self.assertIsNotNone(store.acquire(resource, "owner-c", 30, now=self.now))

    def test_no_lease_store_unchanged(self):
        sched = Scheduler(self.muse, execution=ExecutionPolicy(), max_workers=1,
                          clock=lambda: self.now, sleep=lambda d: None)
        sched.submit("g2", {"a": "do a"})
        self.assertEqual(sched.run_ready("g2")["a"].status, TaskStatus.COMPLETED)


if __name__ == "__main__":
    unittest.main()
