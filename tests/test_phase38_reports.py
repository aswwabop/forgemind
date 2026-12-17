"""Phase 38.1-38.3: window-start digit / combined lengths."""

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
    coordination_ledger_window_start_digit_length_breadth,
    coordination_outbox_id_topic_combined_length_breadth,
    coordination_ledger_key_tool_combined_length_breadth)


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







class LedgerWindowStartDigit(Case):
    def test_breadth_and_legacy(self):
        fn=coordination_ledger_window_start_digit_length_breadth
        self.raw(("CREATE TABLE tool_ledger(tool, window_start, window_seconds)",()),
          ("INSERT INTO tool_ledger VALUES('tool-a',0.5,60),('bad x!',9,60),('tool-b',99,60),('tool-c',100,60),('tool-d',NULL,NULL),('tool-e',-1,60),('tool-f','99',60),('tool-g',NULL,60),('tool-h',50,0),('tool-i',9e999,60)",()))
        r=fn(self.path)
        self.assertEqual((r.entries,r.joined_entries,r.lifetime_entries,r.invalid_window_entries,r.legacy),(10,4,1,5,False))
        self.assertEqual(r.joined_entries+r.lifetime_entries+r.invalid_window_entries,r.entries)
        # digit lengths 1,1,2,3 -> distinct3 singleton2 multi1 in-multi2 max2
        self.assertEqual((r.distinct_digit_lengths,r.singleton_digit_lengths,r.multi_entry_digit_lengths,r.entries_in_multi_entry_digit_lengths,r.max_entries_per_digit_length),(3,2,1,2,2))
        self.assertEqual((r.digit_lengths_with_valid_tool,r.digit_lengths_with_invalid_tool,r.digit_lengths_with_multiple_tool_states),(3,1,1))
        code,_,text=run_cli("coordination","--db",self.path,"ledger-window-start-digit-length-breadth-report")
        self.assertEqual(code,0); self.assertNotIn("tool-a",text)
        legacy=os.path.join(self.tmp.name,"legacy.db")
        self.raw(("CREATE TABLE tool_ledger(tool)",()),("INSERT INTO tool_ledger VALUES('tool-a'),('tool-b')",()),path=legacy)
        r=fn(legacy); self.assertEqual((r.entries,r.lifetime_entries,r.legacy),(2,2,True))
    def test_empty_missing(self):
        fn=coordination_ledger_window_start_digit_length_breadth; self.check_empty(fn)
        self.check_missing_and_malformed(fn,"ledger-window-start-digit-length-breadth-report","CREATE TABLE tool_ledger(window_seconds)")

class OutboxCombined(Case):
    def test_breadth(self):
        fn=coordination_outbox_id_topic_combined_length_breadth
        good="a"*64
        self.raw(("CREATE TABLE outbox(event_id, topic, digest)",()),
          ("INSERT INTO outbox VALUES(?,?,?),(?,?,?),(?,?,?),(?,?,?),(?,?,?),(?,?,?),(?,?,?),(?,?,?)",
           ("ev-a","top-a",good, "ev-bb","top-b","short", "e","top-ccc",42,
            "bad x!","top-d",good, "ev-e","",good, "ev-f",None,good,
            42,"top-g",good, "ev-h","top-h",None)))
        r=fn(self.path)
        # joined sums: 4+5=9,5+5=10,1+7=8,4+5=9 -> distinct3 singleton2 multi1 in2 max2
        self.assertEqual((r.events,r.joined_events,r.invalid_id_events),(8,4,4))
        self.assertEqual((r.distinct_lengths,r.singleton_lengths,r.multi_event_lengths,r.events_in_multi_event_lengths,r.max_events_per_length),(3,2,1,2,2))
        self.assertEqual((r.lengths_with_valid_digest,r.lengths_with_other_text_digest,r.lengths_with_non_text_digest,r.lengths_with_multiple_digest_states),(1,1,2,1))
        code,_,text=run_cli("coordination","--db",self.path,"outbox-id-topic-combined-length-breadth-report")
        self.assertEqual(code,0); self.assertNotIn("ev-a",text); self.assertNotIn(good,text)
    def test_empty_missing(self):
        fn=coordination_outbox_id_topic_combined_length_breadth; self.check_empty(fn)
        self.check_missing_and_malformed(fn,"outbox-id-topic-combined-length-breadth-report","CREATE TABLE outbox(event_id, topic)")

class LedgerCombined(Case):
    def test_breadth(self):
        fn=coordination_ledger_key_tool_combined_length_breadth
        self.raw(("CREATE TABLE tool_ledger(key, tool, state)",()),
          ("INSERT INTO tool_ledger VALUES('key-a','tool-a','reserved'),('key-bb','tool-b','weird'),('k','tool-ccc',42),('bad x!','tool-d','settled'),('key-e','','settled'),('key-f',NULL,'settled'),(42,'tool-g','settled'),('key-h','tool-h','')",()))
        r=fn(self.path)
        # joined sums 5+6=11,6+6=12,1+8=9,5+6=11
        self.assertEqual((r.entries,r.joined_entries,r.invalid_id_entries),(8,4,4))
        self.assertEqual((r.distinct_lengths,r.singleton_lengths,r.multi_entry_lengths,r.entries_in_multi_entry_lengths,r.max_entries_per_length),(3,2,1,2,2))
        self.assertEqual((r.lengths_with_known_state,r.lengths_with_other_text_state,r.lengths_with_non_text_state,r.lengths_with_multiple_state_states),(1,2,1,1))
        code,_,text=run_cli("coordination","--db",self.path,"ledger-key-tool-combined-length-breadth-report")
        self.assertEqual(code,0); self.assertNotIn("key-a",text)
    def test_empty_missing(self):
        fn=coordination_ledger_key_tool_combined_length_breadth; self.check_empty(fn)
        self.check_missing_and_malformed(fn,"ledger-key-tool-combined-length-breadth-report","CREATE TABLE tool_ledger(key, tool)")
