"""Phase 51.1-51.3: ledger window pair / outbox digest+payload-digit / tool+window."""

import io, json, os, sqlite3, tempfile, unittest
from contextlib import redirect_stderr, redirect_stdout
from forgemind.cli import main
from forgemind.coordination import (
    CoordinationError,
    coordination_ledger_tool_window_seconds_combined_length_breadth,
    coordination_ledger_window_start_window_seconds_combined_length_breadth,
    coordination_outbox_digest_payload_length_digit_combined_length_breadth)

D = "a" * 64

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

class LedgerWindowPair(Case):
    def test_breadth(self):
        fn = coordination_ledger_window_start_window_seconds_combined_length_breadth
        self.raw(
            ("CREATE TABLE tool_ledger(key, window_start, window_seconds)", ()),
            ("""INSERT INTO tool_ledger VALUES
                ('key-a',100,60),('bad x!',5,3600),(42,0,0.5),
                ('key-d',1000,5),
                ('key-l',NULL,NULL),('key-l2',NULL,NULL),
                ('key-x',NULL,60),('key-x',100,NULL),('key-x',-1,60),
                ('key-x',100,0),('key-x',100,99999999),('key-x','100',60),
                ('key-x',100,'60')""", ()))
        r = fn(self.path)
        # joined sums 3+2=5, 1+4=5 collision, 1+1=2 sub-second, 4+1=5
        self.assertEqual((r.entries, r.joined_entries, r.lifetime_entries,
                          r.invalid_entries), (13, 4, 2, 7))
        self.assertEqual(r.joined_entries + r.lifetime_entries
                         + r.invalid_entries, r.entries)
        self.assertEqual((r.distinct_lengths, r.singleton_lengths,
                          r.multi_entry_lengths,
                          r.entries_in_multi_entry_lengths,
                          r.max_entries_per_length), (2, 1, 1, 3, 3))
        self.assertEqual((r.lengths_with_valid_key, r.lengths_with_invalid_key,
                          r.lengths_with_multiple_key_states), (1, 2, 1))
        self.assertFalse(r.legacy)
        code, _, text = run_cli("coordination", "--db", self.path,
            "ledger-window-start-window-seconds-combined-length-breadth-report")
        self.assertEqual(code, 0); self.assertNotIn("key-a", text)
    def test_legacy(self):
        fn = coordination_ledger_window_start_window_seconds_combined_length_breadth
        self.raw(("CREATE TABLE tool_ledger(key)", ()),
                 ("INSERT INTO tool_ledger VALUES ('key-a'),('key-b')", ()))
        r = fn(self.path)
        self.assertTrue(r.legacy)
        self.assertEqual((r.entries, r.joined_entries, r.lifetime_entries,
                          r.invalid_entries), (2, 0, 2, 0))
    def test_empty_missing(self):
        fn = coordination_ledger_window_start_window_seconds_combined_length_breadth
        self.check_empty(fn)
        self.check_missing_and_malformed(fn,
            "ledger-window-start-window-seconds-combined-length-breadth-report",
            "CREATE TABLE tool_ledger(window_start, window_seconds)")

class OutboxDigestPayload(Case):
    def test_breadth(self):
        fn = coordination_outbox_digest_payload_length_digit_combined_length_breadth
        self.raw(
            ("CREATE TABLE outbox(digest, payload, topic)", ()),
            (f"""INSERT INTO outbox VALUES
                ('{D}',x'61','top-a'),('{D}',x'','bad x!'),
                ('{D}',zeroblob(10),42),('{D}',zeroblob(100),'top-d'),
                ('xyz',x'61','top-x'),(42,x'61','top-x'),(NULL,x'61','top-x'),
                ('{D}','text','top-x'),('{D}',NULL,'top-x'),('{D}',42,'top-x')""", ()))
        r = fn(self.path)
        # joined sums 64+1=65 twice (zero subset), 64+2=66, 64+3=67
        self.assertEqual((r.events, r.joined_events, r.invalid_events,
                          r.zero_length_events), (10, 4, 6, 1))
        self.assertEqual(r.joined_events + r.invalid_events, r.events)
        self.assertEqual((r.distinct_lengths, r.singleton_lengths,
                          r.multi_event_lengths,
                          r.events_in_multi_event_lengths,
                          r.max_events_per_length), (3, 2, 1, 2, 2))
        self.assertEqual((r.lengths_with_valid_topic,
                          r.lengths_with_invalid_topic,
                          r.lengths_with_multiple_topic_states), (2, 2, 1))
        code, _, text = run_cli("coordination", "--db", self.path,
            "outbox-digest-payload-length-digit-combined-length-breadth-report")
        self.assertEqual(code, 0); self.assertNotIn("top-a", text)
        self.assertNotIn(D, text)
    def test_empty_missing(self):
        fn = coordination_outbox_digest_payload_length_digit_combined_length_breadth
        self.check_empty(fn)
        self.check_missing_and_malformed(fn,
            "outbox-digest-payload-length-digit-combined-length-breadth-report",
            "CREATE TABLE outbox(digest, payload)")

class LedgerToolWindow(Case):
    def test_breadth(self):
        fn = coordination_ledger_tool_window_seconds_combined_length_breadth
        self.raw(
            ("CREATE TABLE tool_ledger(tool, key, window_start, window_seconds)", ()),
            ("""INSERT INTO tool_ledger VALUES
                ('tool-a','key-a',100,60),('tool-b','bad x!',100,5),
                ('t',42,100,0.5),('tool-long','key-d',0,3600),
                ('tool-l','key-l',NULL,NULL),('bad x!','key-l2',NULL,NULL),
                ('bad x!','key-x',100,60),(42,'key-x',100,60),
                ('tool-x','key-x',NULL,60),('tool-x','key-x',100,NULL),
                ('tool-x','key-x',100,0),('tool-x','key-x',-1,60)""", ()))
        r = fn(self.path)
        # joined sums 6+2=8, 6+1=7, 1+1=2, 9+4=13; lifetime disjoint
        self.assertEqual((r.entries, r.joined_entries, r.lifetime_entries,
                          r.invalid_entries), (12, 4, 2, 6))
        self.assertEqual(r.joined_entries + r.lifetime_entries
                         + r.invalid_entries, r.entries)
        self.assertEqual((r.distinct_lengths, r.singleton_lengths,
                          r.multi_entry_lengths,
                          r.entries_in_multi_entry_lengths,
                          r.max_entries_per_length), (4, 4, 0, 0, 1))
        self.assertEqual((r.lengths_with_valid_key, r.lengths_with_invalid_key,
                          r.lengths_with_multiple_key_states), (2, 2, 0))
        self.assertFalse(r.legacy)
        code, _, text = run_cli("coordination", "--db", self.path,
            "ledger-tool-window-seconds-combined-length-breadth-report")
        self.assertEqual(code, 0); self.assertNotIn("tool-a", text)
    def test_legacy(self):
        fn = coordination_ledger_tool_window_seconds_combined_length_breadth
        self.raw(("CREATE TABLE tool_ledger(tool, key)", ()),
                 ("INSERT INTO tool_ledger VALUES ('tool-a','key-a'),('bad x!','key-b')", ()))
        r = fn(self.path)
        self.assertTrue(r.legacy)
        self.assertEqual((r.entries, r.joined_entries, r.lifetime_entries,
                          r.invalid_entries), (2, 0, 2, 0))
    def test_empty_missing(self):
        fn = coordination_ledger_tool_window_seconds_combined_length_breadth
        self.check_empty(fn)
        self.check_missing_and_malformed(fn,
            "ledger-tool-window-seconds-combined-length-breadth-report",
            "CREATE TABLE tool_ledger(tool, window_start, window_seconds)")

if __name__ == "__main__":
    unittest.main()
