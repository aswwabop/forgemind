"""Phase 39.1-39.3: tombstone/lease/delivery combined lengths."""

import io
import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

from forgemind.cli import main
from forgemind.coordination import (
    CoordinationError,
    coordination_outbox_tombstone_id_topic_combined_length_breadth,
    coordination_lease_resource_owner_combined_length_breadth,
    coordination_delivery_sub_seq_combined_length_breadth)


def run_cli(*argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = main(list(argv))
    text = out.getvalue() or err.getvalue()
    return code, json.loads(text) if text.strip() else {}, text


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "coord.db")

    def tearDown(self):
        self.tmp.cleanup()

    def raw(self, *statements, path=None):
        conn = sqlite3.connect(path or self.path)
        for sql, params in statements:
            conn.execute(sql, params)
        conn.commit()
        conn.close()

    def check_missing_and_malformed(self, fn, command,
                                    partial_sql):
        missing = os.path.join(self.tmp.name, "nope.db")
        with self.assertRaises(CoordinationError) as ctx:
            fn(missing)
        self.assertEqual(ctx.exception.code,
                         "coordination_db_missing")
        self.assertFalse(os.path.exists(missing))
        code, _, _ = run_cli(
            "coordination", "--db", missing, command)
        self.assertEqual(code, 2)
        self.assertFalse(os.path.exists(missing))
        garbage = os.path.join(self.tmp.name, "garbage.db")
        with open(garbage, "wb") as fh:
            fh.write(b"not a sqlite database" * 8)
        with self.assertRaises(CoordinationError) as ctx:
            fn(garbage)
        self.assertEqual(ctx.exception.code,
                         "coordination_db_unavailable")
        code, _, _ = run_cli(
            "coordination", "--db", garbage, command)
        self.assertEqual(code, 2)
        partial = os.path.join(self.tmp.name, "partial.db")
        self.raw((partial_sql, ()), path=partial)
        with self.assertRaises(CoordinationError) as ctx:
            fn(partial)
        self.assertEqual(ctx.exception.code,
                         "coordination_db_unavailable")
        code, _, _ = run_cli(
            "coordination", "--db", partial, command)
        self.assertEqual(code, 2)

    def check_empty(self, fn):
        self.raw(("CREATE TABLE unrelated(x)", ()))
        r = fn(self.path)
        self.assertTrue(all(
            v in (0, False) for v in vars(r).values()))








class TombstoneCombined(Case):
    def test_breadth(self):
        fn=coordination_outbox_tombstone_id_topic_combined_length_breadth
        good="a"*64
        self.raw(("CREATE TABLE outbox_tombstones(event_id, topic, digest)",()),
          ("INSERT INTO outbox_tombstones VALUES(?,?,?),(?,?,?),(?,?,?),(?,?,?),(?,?,?),(?,?,?),(?,?,?),(?,?,?)",
           ("ev-a","top-a",good, "ev-bb","top-b","short", "e","top-ccc",42,
            "bad x!","top-d",good, "ev-e","",good, "ev-f",None,good,
            42,"top-g",good, "ev-h","top-h",None)))
        r=fn(self.path)
        self.assertEqual((r.tombstones,r.joined_tombstones,r.invalid_id_tombstones),(8,4,4))
        self.assertEqual(r.joined_tombstones+r.invalid_id_tombstones,r.tombstones)
        self.assertEqual((r.distinct_lengths,r.singleton_lengths,r.multi_tombstone_lengths,r.tombstones_in_multi_tombstone_lengths,r.max_tombstones_per_length),(3,2,1,2,2))
        self.assertEqual((r.lengths_with_valid_digest,r.lengths_with_other_text_digest,r.lengths_with_non_text_digest,r.lengths_with_multiple_digest_states),(1,1,2,1))
        code,_,text=run_cli("coordination","--db",self.path,"outbox-tombstone-id-topic-combined-length-breadth-report")
        self.assertEqual(code,0); self.assertNotIn("ev-a",text); self.assertNotIn(good,text)
    def test_empty_missing(self):
        fn=coordination_outbox_tombstone_id_topic_combined_length_breadth; self.check_empty(fn)
        self.check_missing_and_malformed(fn,"outbox-tombstone-id-topic-combined-length-breadth-report","CREATE TABLE outbox_tombstones(event_id, topic)")

class LeaseCombined(Case):
    def test_breadth(self):
        fn=coordination_lease_resource_owner_combined_length_breadth
        self.raw(("CREATE TABLE leases(resource, owner, token)",()),
          ("INSERT INTO leases VALUES('res-a','own-a',1),('res-bb','own-b',0),('r','own-ccc',1.0),('res-d',NULL,5),('bad x!',NULL,5),('res-e','',5),('res-f',42,5),(42,'own-g',5),('res-h','own-h',NULL)",()))
        r=fn(self.path)
        # joined sums 5+5=10,6+5=11,1+7=8,5+5=10; released res-d; invalid rest 4
        self.assertEqual((r.leases,r.joined_leases,r.released_leases,r.invalid_id_leases),(9,4,1,4))
        self.assertEqual(r.joined_leases+r.released_leases+r.invalid_id_leases,r.leases)
        self.assertEqual((r.distinct_lengths,r.singleton_lengths,r.multi_lease_lengths,r.leases_in_multi_lease_lengths,r.max_leases_per_length),(3,2,1,2,2))
        self.assertEqual((r.lengths_with_valid_token,r.lengths_with_other_token,r.lengths_with_multiple_token_states),(1,3,1))
        code,_,text=run_cli("coordination","--db",self.path,"lease-resource-owner-combined-length-breadth-report")
        self.assertEqual(code,0); self.assertNotIn("res-a",text); self.assertNotIn("own-a",text)
    def test_empty_missing(self):
        fn=coordination_lease_resource_owner_combined_length_breadth; self.check_empty(fn)
        self.check_missing_and_malformed(fn,"lease-resource-owner-combined-length-breadth-report","CREATE TABLE leases(resource, owner)")

class DeliveryCombined(Case):
    def test_breadth(self):
        fn=coordination_delivery_sub_seq_combined_length_breadth
        self.raw(("CREATE TABLE deliveries(sub, seq, attempts)",()),
          ("INSERT INTO deliveries VALUES('sub-a',0,0),('sub-bb',9,2),('s',100,-1),('bad x!',5,0),('sub-e',-1,0),('sub-f','9',0),(42,9,0),('sub-h',7,NULL),('sub-i',1.0,0)",()))
        r=fn(self.path)
        # joined sums 5+1=6,6+1=7,1+3=4,5+1=6
        self.assertEqual((r.deliveries,r.joined_deliveries,r.invalid_deliveries),(9,4,5))
        self.assertEqual(r.joined_deliveries+r.invalid_deliveries,r.deliveries)
        self.assertEqual((r.distinct_lengths,r.singleton_lengths,r.multi_delivery_lengths,r.deliveries_in_multi_delivery_lengths,r.max_deliveries_per_length),(3,2,1,2,2))
        self.assertEqual((r.lengths_with_zero_attempts,r.lengths_with_positive_attempts,r.lengths_with_invalid_attempts,r.lengths_with_multiple_attempt_states),(1,1,2,1))
        code,_,text=run_cli("coordination","--db",self.path,"delivery-sub-seq-combined-length-breadth-report")
        self.assertEqual(code,0); self.assertNotIn("sub-a",text)
    def test_empty_missing(self):
        fn=coordination_delivery_sub_seq_combined_length_breadth; self.check_empty(fn)
        self.check_missing_and_malformed(fn,"delivery-sub-seq-combined-length-breadth-report","CREATE TABLE deliveries(sub, seq)")
