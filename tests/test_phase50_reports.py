"""Phase 50.1-50.3: ledger cost+window / outbox seq+payload-digit / id+payload-digit."""

import io, json, os, sqlite3, tempfile, unittest
from contextlib import redirect_stderr, redirect_stdout
from forgemind.cli import main
from forgemind.coordination import (
    CoordinationError,
    coordination_ledger_cost_window_seconds_combined_length_breadth,
    coordination_outbox_event_id_payload_length_digit_combined_length_breadth,
    coordination_outbox_seq_payload_length_digit_combined_length_breadth)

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
    def tearDown(self): self.tmp.cleanup()
    def raw(self, *statements, path=None):
        conn = sqlite3.connect(path or self.path)
        for sql, params in statements: conn.execute(sql, params)
        conn.commit(); conn.close()
    def check_missing_and_malformed(self, fn, command, partial_sql):
        missing = os.path.join(self.tmp.name, "nope.db")
        with self.assertRaises(CoordinationError) as ctx: fn(missing)
        self.assertEqual(ctx.exception.code, "coordination_db_missing")
        self.assertFalse(os.path.exists(missing))
        code, _, _ = run_cli("coordination", "--db", missing, command)
        self.assertEqual(code, 2); self.assertFalse(os.path.exists(missing))
        garbage = os.path.join(self.tmp.name, "garbage.db")
        with open(garbage, "wb") as fh: fh.write(b"not a sqlite database" * 8)
        with self.assertRaises(CoordinationError) as ctx: fn(garbage)
        self.assertEqual(ctx.exception.code, "coordination_db_unavailable")
        code, _, _ = run_cli("coordination", "--db", garbage, command)
        self.assertEqual(code, 2)
        partial = os.path.join(self.tmp.name, "partial.db")
        self.raw((partial_sql, ()), path=partial)
        with self.assertRaises(CoordinationError) as ctx: fn(partial)
        self.assertEqual(ctx.exception.code, "coordination_db_unavailable")
        code, _, _ = run_cli("coordination", "--db", partial, command)
        self.assertEqual(code, 2)
    def check_empty(self, fn):
        self.raw(("CREATE TABLE unrelated(x)", ()))
        r = fn(self.path)
        self.assertTrue(all(v in (0, False) for v in vars(r).values()))

class LedgerCostWindow(Case):
    def test_breadth(self):
        fn = coordination_ledger_cost_window_seconds_combined_length_breadth
        self.raw(
            ("CREATE TABLE tool_ledger(cost, key, window_start, window_seconds)", ()),
            ("""INSERT INTO tool_ledger VALUES
                (5,'key-a',100,60),(42,'bad x!',100,5),(0,42,100,0.5),
                (7,'key-d',0,3600),
                (5,'key-l',NULL,NULL),(-1,'key-l2',NULL,NULL),
                (-1,'key-x',100,60),('5','key-x',100,60),(5.5,'key-x',100,60),
                (5,'key-x',NULL,60),(5,'key-x',100,NULL),(5,'key-x',100,0),
                (5,'key-x',100,99999999),(5,'key-x',-1,60),
                (NULL,'key-x',100,60)""", ()))
        r = fn(self.path)
        # joined sums 1+2=3, 2+1=3 (collision), 1+1=2 (sub-second), 1+4=5;
        # lifetime disjoint (cost unclassified); rest invalid once
        self.assertEqual((r.entries, r.joined_entries, r.lifetime_entries,
                          r.invalid_entries), (15, 4, 2, 9))
        self.assertEqual(r.joined_entries + r.lifetime_entries
                         + r.invalid_entries, r.entries)
        self.assertEqual((r.distinct_lengths, r.singleton_lengths,
                          r.multi_entry_lengths,
                          r.entries_in_multi_entry_lengths,
                          r.max_entries_per_length), (3, 2, 1, 2, 2))
        self.assertEqual((r.lengths_with_valid_key, r.lengths_with_invalid_key,
                          r.lengths_with_multiple_key_states), (2, 2, 1))
        self.assertFalse(r.legacy)
        code, _, text = run_cli("coordination", "--db", self.path,
            "ledger-cost-window-seconds-combined-length-breadth-report")
        self.assertEqual(code, 0)
        self.assertNotIn("key-a", text); self.assertNotIn("key-d", text)
    def test_legacy(self):
        fn = coordination_ledger_cost_window_seconds_combined_length_breadth
        self.raw(("CREATE TABLE tool_ledger(cost, key)", ()),
                 ("INSERT INTO tool_ledger VALUES (5,'key-a'),(-1,'key-b')", ()))
        r = fn(self.path)
        self.assertTrue(r.legacy)
        self.assertEqual((r.entries, r.joined_entries, r.lifetime_entries,
                          r.invalid_entries), (2, 0, 2, 0))
    def test_empty_missing(self):
        fn = coordination_ledger_cost_window_seconds_combined_length_breadth
        self.check_empty(fn)
        self.check_missing_and_malformed(fn,
            "ledger-cost-window-seconds-combined-length-breadth-report",
            "CREATE TABLE tool_ledger(cost, window_start, window_seconds)")

class OutboxSeqPayload(Case):
    def test_breadth(self):
        fn = coordination_outbox_seq_payload_length_digit_combined_length_breadth
        self.raw(
            ("CREATE TABLE outbox(seq, payload, event_id)", ()),
            ("""INSERT INTO outbox VALUES
                (5,x'61','ev-a'),(42,x'','ev-b'),(0,zeroblob(10),42),
                (7,zeroblob(100),'ev-d'),
                (-1,x'61','ev-x'),('5',x'61','ev-x'),(5.5,x'61','ev-x'),
                (NULL,x'61','ev-x'),(5,'text','ev-x'),(5,NULL,'ev-x'),
                (5,42,'ev-x')""", ()))
        r = fn(self.path)
        # joined sums 1+1=2, 2+1=3 (zero payload), 1+2=3 (collision), 1+3=4
        self.assertEqual((r.events, r.joined_events, r.invalid_events,
                          r.zero_length_events), (11, 4, 7, 1))
        self.assertEqual(r.joined_events + r.invalid_events, r.events)
        self.assertEqual((r.distinct_lengths, r.singleton_lengths,
                          r.multi_event_lengths,
                          r.events_in_multi_event_lengths,
                          r.max_events_per_length), (3, 2, 1, 2, 2))
        self.assertEqual((r.lengths_with_valid_event_id,
                          r.lengths_with_invalid_event_id,
                          r.lengths_with_multiple_event_id_states), (3, 1, 1))
        code, _, text = run_cli("coordination", "--db", self.path,
            "outbox-seq-payload-length-digit-combined-length-breadth-report")
        self.assertEqual(code, 0)
        self.assertNotIn("ev-a", text); self.assertNotIn("ev-d", text)
    def test_empty_missing(self):
        fn = coordination_outbox_seq_payload_length_digit_combined_length_breadth
        self.check_empty(fn)
        self.check_missing_and_malformed(fn,
            "outbox-seq-payload-length-digit-combined-length-breadth-report",
            "CREATE TABLE outbox(seq, payload)")

class OutboxEventIdPayload(Case):
    def test_breadth(self):
        fn = coordination_outbox_event_id_payload_length_digit_combined_length_breadth
        self.raw(
            ("CREATE TABLE outbox(event_id, payload, topic)", ()),
            ("""INSERT INTO outbox VALUES
                ('ev-a',x'61','top-a'),('ev-b',x'','bad x!'),
                ('e',zeroblob(10),42),('event-d',zeroblob(100),'top-d'),
                ('bad x!',x'61','top-x'),(42,x'61','top-x'),
                (NULL,x'61','top-x'),('',x'61','top-x'),
                ('ev-x','text','top-x'),('ev-x',NULL,'top-x'),
                ('ev-x',42,'top-x')""", ()))
        r = fn(self.path)
        # joined sums 4+1=5, 4+1=5 (zero payload, collision), 1+2=3, 7+3=10
        self.assertEqual((r.events, r.joined_events, r.invalid_events,
                          r.zero_length_events), (11, 4, 7, 1))
        self.assertEqual(r.joined_events + r.invalid_events, r.events)
        self.assertEqual((r.distinct_lengths, r.singleton_lengths,
                          r.multi_event_lengths,
                          r.events_in_multi_event_lengths,
                          r.max_events_per_length), (3, 2, 1, 2, 2))
        self.assertEqual((r.lengths_with_valid_topic,
                          r.lengths_with_invalid_topic,
                          r.lengths_with_multiple_topic_states), (2, 2, 1))
        code, _, text = run_cli("coordination", "--db", self.path,
            "outbox-event-id-payload-length-digit-combined-length-breadth-report")
        self.assertEqual(code, 0)
        self.assertNotIn("ev-a", text); self.assertNotIn("top-a", text)
    def test_empty_missing(self):
        fn = coordination_outbox_event_id_payload_length_digit_combined_length_breadth
        self.check_empty(fn)
        self.check_missing_and_malformed(fn,
            "outbox-event-id-payload-length-digit-combined-length-breadth-report",
            "CREATE TABLE outbox(event_id, payload)")

if __name__ == "__main__":
    unittest.main()
