"""Phase 37.1-37.3: expiry/window-seconds/payload-length digit."""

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
    coordination_lease_expiry_digit_length_breadth,
    coordination_ledger_window_seconds_digit_length_breadth,
    coordination_outbox_payload_length_digit_length_breadth)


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






class LeaseExpiryDigit(Case):
    def test_breadth(self):
        fn=coordination_lease_expiry_digit_length_breadth
        self.raw(("CREATE TABLE leases(owner, expires_at)",()),
          ("INSERT INTO leases VALUES('own-a',0.5),(NULL,9),('bad x!',99),('own-b',100.0),('own-c',1000),('own-d',-1),('own-e','99'),('own-f',NULL),('own-g',X'39'),('own-h',9e999)",()))
        r=fn(self.path)
        self.assertEqual((r.leases,r.joined_leases,r.invalid_expiry_leases),(10,5,5))
        self.assertEqual((r.distinct_digit_lengths,r.singleton_digit_lengths,r.multi_lease_digit_lengths,r.leases_in_multi_lease_digit_lengths,r.max_leases_per_digit_length),(4,3,1,2,2))
        self.assertEqual((r.digit_lengths_with_valid_owner,r.digit_lengths_with_released_owner,r.digit_lengths_with_invalid_owner,r.digit_lengths_with_multiple_owner_states),(3,1,1,1))
        code,payload,text=run_cli("coordination","--db",self.path,"lease-expiry-digit-length-breadth-report")
        self.assertEqual(code,0); self.assertNotIn("own-a",text)
    def test_empty_missing(self):
        fn=coordination_lease_expiry_digit_length_breadth; self.check_empty(fn)
        self.check_missing_and_malformed(fn,"lease-expiry-digit-length-breadth-report","CREATE TABLE leases(owner)")

class LedgerWindowSecondsDigit(Case):
    def test_breadth_and_legacy(self):
        fn=coordination_ledger_window_seconds_digit_length_breadth
        self.raw(("CREATE TABLE tool_ledger(tool, window_start, window_seconds)",()),
          ("INSERT INTO tool_ledger VALUES('tool-a',0,0.5),('bad x!',0,60),('tool-b',0,3600),('tool-c',NULL,NULL),('tool-d',0,0),('tool-e',NULL,60),('tool-f',0,'60'),('tool-g',0,99999999)",()))
        r=fn(self.path)
        self.assertEqual((r.entries,r.joined_entries,r.lifetime_entries,r.invalid_window_entries,r.legacy),(8,3,1,4,False))
        self.assertEqual(r.joined_entries+r.lifetime_entries+r.invalid_window_entries,r.entries)
        self.assertEqual((r.distinct_digit_lengths,r.singleton_digit_lengths,r.multi_entry_digit_lengths),(3,3,0))
        self.assertEqual((r.digit_lengths_with_valid_tool,r.digit_lengths_with_invalid_tool),(2,1))
        code,_,text=run_cli("coordination","--db",self.path,"ledger-window-seconds-digit-length-breadth-report")
        self.assertEqual(code,0); self.assertNotIn("tool-a",text)
        legacy=os.path.join(self.tmp.name,"legacy.db")
        self.raw(("CREATE TABLE tool_ledger(tool)",()),("INSERT INTO tool_ledger VALUES('tool-a'),('tool-b')",()),path=legacy)
        r=fn(legacy); self.assertEqual((r.entries,r.lifetime_entries,r.legacy),(2,2,True))
    def test_empty_missing(self):
        fn=coordination_ledger_window_seconds_digit_length_breadth; self.check_empty(fn)
        self.check_missing_and_malformed(fn,"ledger-window-seconds-digit-length-breadth-report","CREATE TABLE tool_ledger(window_start)")

class OutboxPayloadLengthDigit(Case):
    def test_breadth(self):
        fn=coordination_outbox_payload_length_digit_length_breadth
        self.raw(("CREATE TABLE outbox(topic, payload)",()),
          ("INSERT INTO outbox VALUES('top-a',X''),('bad x!',X'0102'),('top-b',zeroblob(10)),('top-c',zeroblob(100)),('top-d','text'),('top-e',NULL),('top-f',42)",()))
        r=fn(self.path)
        self.assertEqual((r.events,r.joined_events,r.invalid_payload_events,r.zero_length_events),(7,4,3,1))
        self.assertEqual((r.distinct_digit_lengths,r.singleton_digit_lengths,r.multi_event_digit_lengths,r.events_in_multi_event_digit_lengths,r.max_events_per_digit_length),(3,2,1,2,2))
        self.assertEqual((r.digit_lengths_with_valid_topic,r.digit_lengths_with_invalid_topic,r.digit_lengths_with_multiple_topic_states),(3,1,1))
        code,_,text=run_cli("coordination","--db",self.path,"outbox-payload-length-digit-length-breadth-report")
        self.assertEqual(code,0); self.assertNotIn("top-a",text)
    def test_empty_missing(self):
        fn=coordination_outbox_payload_length_digit_length_breadth; self.check_empty(fn)
        self.check_missing_and_malformed(fn,"outbox-payload-length-digit-length-breadth-report","CREATE TABLE outbox(topic)")
