import os
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from forgemind.coordination import (  # noqa: E402
    CoordinationError, LeaseStore, Outbox, StaleFencingError, ToolLedger)


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.dir.name, "coord.db")

    def tearDown(self):
        self.dir.cleanup()


class LeaseTests(Base):
    def test_acquire_conflict_expiry_takeover_fencing(self):
        s = LeaseStore(self.path)
        a = s.acquire("graph-1", "owner-a", 10, now=100)
        self.assertEqual(a.fencing_token, 1)
        self.assertIsNone(s.acquire("graph-1", "owner-b", 10, now=105))
        b = s.acquire("graph-1", "owner-b", 10, now=111)
        self.assertEqual(b.fencing_token, 2)
        self.assertFalse(s.check_fencing("graph-1", a.fencing_token, now=112))
        with self.assertRaises(StaleFencingError):
            s.guard("graph-1", a.fencing_token, now=112)
        s.guard("graph-1", b.fencing_token, now=112)
        s.close()

    def test_same_owner_renew_keeps_token_release_increases(self):
        s = LeaseStore(self.path)
        a = s.acquire("g", "a", 10, now=0)
        r = s.renew(a, 10, now=5)
        self.assertEqual(r.fencing_token, a.fencing_token)
        self.assertEqual(r.expires_at, 15)
        self.assertTrue(s.release(r))
        self.assertFalse(s.release(r))
        b = s.acquire("g", "b", 10, now=6)
        self.assertGreater(b.fencing_token, a.fencing_token)
        s.close()

    def test_stale_renew_fails_and_expired_current_none(self):
        s = LeaseStore(self.path)
        a = s.acquire("g", "a", 5, now=0)
        s.acquire("g", "b", 5, now=6)
        self.assertIsNone(s.renew(a, 5, now=7))
        self.assertIsNone(s.current("g", now=12))
        s.close()

    def test_concurrent_acquire_one_winner(self):
        results = []
        def try_acquire(i):
            s = LeaseStore(self.path)
            results.append(s.acquire("g", f"owner-{i}", 60))
            s.close()
        threads = [threading.Thread(target=try_acquire, args=(i,)) for i in range(8)]
        [t.start() for t in threads]; [t.join() for t in threads]
        self.assertEqual(sum(r is not None for r in results), 1)

    def test_invalid_inputs(self):
        s = LeaseStore(self.path)
        for fn in (lambda: s.acquire("bad id", "a", 1),
                   lambda: s.acquire("g", "a", 0),
                   lambda: s.acquire("g", "a", float("inf"))):
            with self.assertRaises(CoordinationError):
                fn()
        s.close()

    def test_persistence_across_reopen(self):
        s = LeaseStore(self.path); a = s.acquire("g", "a", 100, now=0); s.close()
        s2 = LeaseStore(self.path)
        self.assertEqual(s2.current("g", now=1).fencing_token, a.fencing_token)
        s2.close()


class OutboxTests(Base):
    def test_append_idempotent_conflict_and_poll_ack(self):
        o = Outbox(self.path)
        self.assertEqual(o.append("e1", "task.done", {"x": 1}), 1)
        self.assertEqual(o.append("e1", "task.done", {"x": 1}), 1)
        with self.assertRaises(CoordinationError):
            o.append("e1", "task.done", {"x": 2})
        o.append("e2", "task.done", {"x": 2})
        o.subscribe("sub")
        events = o.poll("sub")
        self.assertEqual([e.event_id for e in events], ["e1", "e2"])
        self.assertEqual(o.lag("sub"), 2)
        # redelivery before ack (at-least-once); polling is not a failure
        self.assertEqual(o.poll("sub")[0].attempts, 0)
        # acking ahead cannot skip e1
        self.assertEqual(o.ack("sub", events[-1].seq), 0)
        o.ack("sub", events[0].seq)
        self.assertEqual(o.poll("sub"), [])
        self.assertEqual(o.lag("sub"), 0)
        o.close()

    def test_subscribe_from_now_and_cursor_monotonic(self):
        o = Outbox(self.path)
        o.append("e1", "t", None)
        o.subscribe("late", from_beginning=False)
        self.assertEqual(o.poll("late"), [])
        o.append("e2", "t", None)
        self.assertEqual(len(o.poll("late")), 1)
        with self.assertRaises(CoordinationError):
            o.ack("late", 99)  # unknown event
        self.assertEqual(o.ack("late", 2), 2)
        o.close()

    def test_dead_letter_after_max_attempts(self):
        o = Outbox(self.path, max_attempts=2)
        o.append("e1", "t", {"bad": True}); o.subscribe("s")
        o.poll("s"); self.assertFalse(o.nack("s", 1))
        o.poll("s"); self.assertTrue(o.nack("s", 1))
        self.assertEqual(o.poll("s"), [])
        self.assertEqual(o.lag("s"), 0)  # dead-letter is terminal, cursor passed it
        o.close()

    def test_unknown_subscription_and_payload_bounds(self):
        o = Outbox(self.path)
        with self.assertRaises(CoordinationError):
            o.poll("nope")
        with self.assertRaises(CoordinationError):
            o.append("big", "t", {"x": "y" * 70000})
        o.close()

    def test_persistence(self):
        o = Outbox(self.path); o.append("e1", "t", [1]); o.subscribe("s"); o.close()
        o2 = Outbox(self.path)
        self.assertEqual(o2.poll("s")[0].payload, [1]); o2.close()


class LedgerTests(Base):
    def test_reserve_quota_settle_release(self):
        led = ToolLedger(self.path)
        led.reserve("k1", "search", 60, 100, {"q": 1})
        with self.assertRaises(CoordinationError) as cm:
            led.reserve("k2", "search", 50, 100)
        self.assertEqual(cm.exception.code, "quota_exceeded")
        led.release("k1")
        led.reserve("k2", "search", 50, 100)
        led.settle("k2")
        self.assertEqual(led.usage("search"), 50)
        led.close()

    def test_idempotent_and_conflict(self):
        led = ToolLedger(self.path)
        a = led.reserve("k", "t", 10, 100, {"q": 1})
        b = led.reserve("k", "t", 10, 100, {"q": 1})
        self.assertEqual(a, b)
        with self.assertRaises(CoordinationError):
            led.reserve("k", "t", 10, 100, {"q": 2})
        led.close()

    def test_unknown_not_refunded_until_reconcile(self):
        led = ToolLedger(self.path)
        led.reserve("k", "t", 90, 100)
        led.mark_unknown("k")
        self.assertEqual(led.usage("t"), 90)
        with self.assertRaises(CoordinationError):
            led.reserve("k2", "t", 20, 100)
        with self.assertRaises(CoordinationError):
            led.release("k")  # unknown cannot silently release
        led.reconcile("k", "released")
        self.assertEqual(led.usage("t"), 0)
        led.close()

    def test_invalid_transitions_and_concurrent_quota(self):
        led = ToolLedger(self.path)
        led.reserve("k", "t", 10, 100); led.settle("k")
        with self.assertRaises(CoordinationError):
            led.release("k")
        led.close()
        wins = []
        def try_reserve(i):
            l2 = ToolLedger(self.path)
            try:
                l2.reserve(f"c{i}", "race", 30, 100); wins.append(i)
            except CoordinationError:
                pass
            l2.close()
        threads = [threading.Thread(target=try_reserve, args=(i,)) for i in range(8)]
        [t.start() for t in threads]; [t.join() for t in threads]
        self.assertEqual(len(wins), 3)  # 3*30 <= 100 < 4*30


if __name__ == "__main__":
    unittest.main()
