"""Phase 19.1-19.3: subscription / outbox / lease audits."""

import hashlib
import io
import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

from forgemind.cli import main
from forgemind.coordination import (
    CoordinationError, LeaseStore, Outbox,
    coordination_lease_audit, coordination_outbox_audit,
    coordination_subscription_audit)


def run_cli(*argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = main(list(argv))
    text = out.getvalue() or err.getvalue()
    return code, json.loads(text) if text.strip() else {}


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "coord.db")

    def tearDown(self):
        self.tmp.cleanup()

    def raw(self, *statements):
        conn = sqlite3.connect(self.path)
        for sql, params in statements:
            conn.execute(sql, params)
        conn.commit()
        conn.close()


class TestSubscriptionAudit(Case):
    def seed(self):
        box = Outbox(self.path)
        box.subscribe("sub-a")
        box.subscribe("sub-b")
        box.close()
        self.raw(
            ("UPDATE subscriptions SET cursor=5"
             " WHERE name='sub-a'", ()),
            ("UPDATE subscriptions SET cursor=5"
             " WHERE name='sub-b'", ()),
            ("INSERT INTO subscriptions VALUES(?,?)",
             ("sub-zero", 0)),
            ("INSERT INTO subscriptions VALUES(?,?)",
             ("bad name!", 3)),
            ("INSERT INTO subscriptions VALUES(?,?)",
             ("sub-neg", -2)),
            ("INSERT INTO subscriptions VALUES(?,?)",
             ("sub-text", "soon")),
        )

    def test_audit(self):
        self.seed()
        r = coordination_subscription_audit(self.path)
        self.assertEqual(
            (r.subscriptions, r.invalid_names,
             r.invalid_cursors), (6, 1, 2))
        self.assertEqual(
            (r.zero_cursors, r.positive_cursors,
             r.min_cursor, r.max_cursor), (1, 3, 0, 5))
        self.assertEqual(
            (r.distinct_cursors, r.shared_cursor_groups,
             r.subscriptions_sharing_cursor), (3, 1, 2))

    def test_empty_missing_partial_and_cli(self):
        box = Outbox(self.path)
        box.close()
        r = coordination_subscription_audit(self.path)
        self.assertEqual(
            (r.subscriptions, r.min_cursor, r.max_cursor),
            (0, None, None))
        self.seed()
        code, payload = run_cli(
            "coordination", "--db", self.path,
            "subscriptions-audit-report")
        self.assertEqual(code, 0)
        self.assertEqual(payload["shared_cursor_groups"], 1)
        self.assertNotIn("sub-a", json.dumps(payload))
        missing = os.path.join(self.tmp.name, "nope.db")
        with self.assertRaises(CoordinationError):
            coordination_subscription_audit(missing)
        self.assertFalse(os.path.exists(missing))
        # Present table missing a column: unavailable, exit 2.
        partial = os.path.join(self.tmp.name, "partial.db")
        conn = sqlite3.connect(partial)
        conn.execute("CREATE TABLE subscriptions(name TEXT)")
        conn.commit()
        conn.close()
        with self.assertRaises(CoordinationError):
            coordination_subscription_audit(partial)
        code, payload = run_cli(
            "coordination", "--db", partial,
            "subscriptions-audit-report")
        self.assertEqual(code, 2)


class TestOutboxAudit(Case):
    def seed(self):
        box = Outbox(self.path)
        box.append("ev-good", "topic-a", {"n": 1})
        box.append("ev-good2", "topic-a", {"n": 2})
        box.close()
        payload = b'{"n":3}'
        digest = hashlib.sha256(payload).hexdigest()
        rows = [
            # seq, event_id, topic, payload, digest
            (90, "bad id!", "topic-b", payload, digest),
            (91, "ev-bad-topic", "bad topic!", payload, digest),
            (0, "ev-zero-seq", "topic-b", payload, digest),
            (92, "ev-bad-digest", "topic-b", payload, "XYZ"),
            (93, "ev-mismatch", "topic-b", payload, "a" * 64),
            (94, "ev-not-json", "topic-b", b"not json",
             hashlib.sha256(b"not json").hexdigest()),
            (95, "ev-text-payload", "topic-b", "text", digest),
            (96, "ev-empty", "topic-b", b"",
             hashlib.sha256(b"").hexdigest()),
            (97, "ev-oversized", "topic-b", b"x" * 70000,
             hashlib.sha256(b"x" * 70000).hexdigest()),
            # JSON scalar payloads are writer-legal.
            (98, "ev-scalar", "topic-b", b"7",
             hashlib.sha256(b"7").hexdigest()),
        ]
        self.raw(*[("INSERT INTO outbox VALUES(?,?,?,?,?)", r)
                   for r in rows])

    def test_audit(self):
        self.seed()
        r = coordination_outbox_audit(self.path)
        self.assertEqual(r.events, 12)
        self.assertEqual(
            (r.invalid_event_ids, r.invalid_topics,
             r.invalid_seqs), (1, 1, 1))
        self.assertEqual(
            (r.invalid_digests, r.invalid_payloads,
             r.digest_mismatches), (1, 4, 1))
        self.assertEqual(r.distinct_topics, 2)

    def test_empty_and_cli_no_payloads(self):
        box = Outbox(self.path)
        box.close()
        r = coordination_outbox_audit(self.path)
        self.assertEqual((r.events, r.distinct_topics), (0, 0))
        self.seed()
        code, payload = run_cli(
            "coordination", "--db", self.path,
            "outbox-audit-report")
        self.assertEqual(code, 0)
        blob = json.dumps(payload)
        for secret in ("ev-good", "topic-a", "not json"):
            self.assertNotIn(secret, blob)
        missing = os.path.join(self.tmp.name, "nope.db")
        with self.assertRaises(CoordinationError):
            coordination_outbox_audit(missing)
        self.assertFalse(os.path.exists(missing))


class TestLeaseAudit(Case):
    def seed(self):
        store = LeaseStore(self.path)
        store.acquire("res-a", "owner-a", 60, now=1000.0)
        store.acquire("res-b", "owner-b", 60, now=1000.0)
        store.close()
        rows = [
            # resource, owner, token, expires_at
            ("res-released", None, 7, 0),
            ("bad resource!", "owner-c", 1, 2000.0),
            ("res-bad-owner", "bad owner!", 1, 2000.0),
            ("res-zero-token", "owner-d", 0, 2000.0),
            ("res-text-token", "owner-e", "x", 2000.0),
            ("res-neg-expiry", "owner-f", 3, -5.0),
            ("res-owned-zero", "owner-g", 4, 0),
        ]
        self.raw(*[("INSERT INTO leases VALUES(?,?,?,?)", r)
                   for r in rows])

    def test_audit(self):
        self.seed()
        r = coordination_lease_audit(self.path)
        self.assertEqual(
            (r.leases, r.owned, r.ownerless), (9, 8, 1))
        self.assertEqual(
            (r.invalid_resources, r.invalid_owners,
             r.invalid_tokens), (1, 1, 2))
        # Valid tokens: 1,1,7,1,1,3,4 -> distinct 4,
        # token 1 shared by 4 leases in 1 group.
        self.assertEqual(
            (r.distinct_tokens, r.shared_token_groups,
             r.leases_sharing_token), (4, 1, 4))
        self.assertEqual(
            (r.invalid_expiries, r.owned_without_expiry),
            (1, 1))

    def test_empty_missing_and_cli_no_names(self):
        store = LeaseStore(self.path)
        store.close()
        r = coordination_lease_audit(self.path)
        self.assertEqual((r.leases, r.distinct_tokens), (0, 0))
        self.seed()
        code, payload = run_cli(
            "coordination", "--db", self.path,
            "leases-audit-report")
        self.assertEqual(code, 0)
        blob = json.dumps(payload)
        for secret in ("res-a", "owner-a"):
            self.assertNotIn(secret, blob)
        missing = os.path.join(self.tmp.name, "nope.db")
        with self.assertRaises(CoordinationError):
            coordination_lease_audit(missing)
        self.assertFalse(os.path.exists(missing))
        code, payload = run_cli(
            "coordination", "--db", missing,
            "leases-audit-report")
        self.assertEqual(code, 2)
        self.assertEqual(payload["error"],
                         "coordination_db_missing")


if __name__ == "__main__":
    unittest.main()
