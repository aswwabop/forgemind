"""Phase 52.1-52.3: ledger key/state/digest + window-seconds combined length."""

import io, json, os, sqlite3, tempfile, unittest
from contextlib import redirect_stderr, redirect_stdout
from forgemind.cli import main
from forgemind.coordination import (
    CoordinationError,
    coordination_ledger_digest_window_seconds_combined_length_breadth,
    coordination_ledger_key_window_seconds_combined_length_breadth,
    coordination_ledger_state_window_seconds_combined_length_breadth)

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
    def check_missing_and_malformed(self, fn, command):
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
        self.raw(("CREATE TABLE tool_ledger(tool, window_start, window_seconds)", ()),
                 path=partial)
        with self.assertRaises(CoordinationError) as ctx: fn(partial)
        self.assertEqual(ctx.exception.code, "coordination_db_unavailable")
        code, _, _ = run_cli("coordination", "--db", partial, command)
        self.assertEqual(code, 2)
    def check_empty(self, fn):
        self.raw(("CREATE TABLE unrelated(x)", ()))
        r = fn(self.path)
        self.assertTrue(all(v in (0, False) for v in vars(r).values()))
    def check_common(self, r, totals):
        self.assertEqual((r.entries, r.joined_entries, r.lifetime_entries,
                          r.invalid_entries), totals)
        self.assertEqual(r.joined_entries + r.lifetime_entries
                         + r.invalid_entries, r.entries)
        self.assertEqual((r.distinct_lengths, r.singleton_lengths,
                          r.multi_entry_lengths,
                          r.entries_in_multi_entry_lengths,
                          r.max_entries_per_length), (4, 3, 1, 2, 2))
        self.assertEqual((r.lengths_with_valid_tool,
                          r.lengths_with_invalid_tool,
                          r.lengths_with_multiple_tool_states), (2, 3, 1))
        self.assertFalse(r.legacy)
    def check_legacy(self, fn, col):
        self.raw((f"CREATE TABLE tool_ledger({col}, tool)", ()),
                 ("INSERT INTO tool_ledger VALUES ('x-a','tool-a'),('bad x!','tool-b')", ()))
        r = fn(self.path)
        self.assertTrue(r.legacy)
        self.assertEqual((r.entries, r.joined_entries, r.lifetime_entries,
                          r.invalid_entries), (2, 0, 2, 0))

class LedgerKeyWindow(Case):
    fn = staticmethod(coordination_ledger_key_window_seconds_combined_length_breadth)
    cmd = "ledger-key-window-seconds-combined-length-breadth-report"
    def test_breadth(self):
        self.raw(
            ("CREATE TABLE tool_ledger(key, tool, window_start, window_seconds)", ()),
            ("""INSERT INTO tool_ledger VALUES
                ('key-a','tool-a',100,60),('key-b','bad x!',100,5),
                ('k',42,100,0.5),('key-long','tool-d',0,3600),
                ('key-ee','bad y!',0,5),
                ('key-l','tool-l',NULL,NULL),('bad x!','bad',NULL,NULL),
                ('bad x!','tool-x',100,60),(42,'tool-x',100,60),
                ('key-x','tool-x',NULL,60),('key-x','tool-x',100,NULL),
                ('key-x','tool-x',100,0),('key-x','tool-x',-1,60),
                ('key-x','tool-x','100',60),('key-x','tool-x',100,'60')""", ()))
        # joined sums 5+2=7, 5+1=6, 1+1=2, 8+4=12, 6+1=7 collision
        self.check_common(self.fn(self.path), (15, 5, 2, 8))
        code, _, text = run_cli("coordination", "--db", self.path, self.cmd)
        self.assertEqual(code, 0); self.assertNotIn("key-a", text)
        self.assertNotIn("tool-a", text)
    def test_legacy(self): self.check_legacy(self.fn, "key")
    def test_empty_missing(self):
        self.check_empty(self.fn)
        self.check_missing_and_malformed(self.fn, self.cmd)

class LedgerStateWindow(Case):
    fn = staticmethod(coordination_ledger_state_window_seconds_combined_length_breadth)
    cmd = "ledger-state-window-seconds-combined-length-breadth-report"
    def test_breadth(self):
        self.raw(
            ("CREATE TABLE tool_ledger(state, tool, window_start, window_seconds)", ()),
            ("""INSERT INTO tool_ledger VALUES
                ('settled','tool-a',100,60),('','bad x!',100,5),
                ('unknown',42,100,0.5),('reserved-long','tool-d',0,3600),
                ('settledx','bad y!',0,5),
                ('settled','tool-l',NULL,NULL),(42,'bad',NULL,NULL),
                (42,'tool-x',100,60),(NULL,'tool-x',100,60),
                ('settled','tool-x',NULL,60),('settled','tool-x',100,0),
                ('settled','tool-x','100',60)""", ()))
        # joined sums 7+2=9, 0+1=1, 7+1=8, 13+4=17, 8+1=9 collision;
        # empty text state joins (shape, not validity)
        self.check_common(self.fn(self.path), (12, 5, 2, 5))
        code, _, text = run_cli("coordination", "--db", self.path, self.cmd)
        self.assertEqual(code, 0); self.assertNotIn("settled", text)
        self.assertNotIn("tool-a", text)
    def test_legacy(self): self.check_legacy(self.fn, "state")
    def test_empty_missing(self):
        self.check_empty(self.fn)
        self.check_missing_and_malformed(self.fn, self.cmd)

class LedgerDigestWindow(Case):
    fn = staticmethod(coordination_ledger_digest_window_seconds_combined_length_breadth)
    cmd = "ledger-digest-window-seconds-combined-length-breadth-report"
    def test_breadth(self):
        self.raw(
            ("CREATE TABLE tool_ledger(digest, tool, window_start, window_seconds)", ()),
            (f"""INSERT INTO tool_ledger VALUES
                ('{D}','tool-a',100,60),('','bad x!',100,5),
                ('xyz',42,100,0.5),('{D}','tool-d',0,3600),
                ('{'a' * 65}','bad y!',0,5),
                ('{D}','tool-l',NULL,NULL),(42,'bad',NULL,NULL),
                (42,'tool-x',100,60),(NULL,'tool-x',100,60),
                ('{D}','tool-x',NULL,60),('{D}','tool-x',100,0),
                ('{D}','tool-x','100',60)""", ()))
        # joined sums 64+2=66, 0+1=1, 3+1=4, 64+4=68, 65+1=66 collision;
        # empty/non-hex text digest joins (shape, not validity)
        self.check_common(self.fn(self.path), (12, 5, 2, 5))
        code, _, text = run_cli("coordination", "--db", self.path, self.cmd)
        self.assertEqual(code, 0); self.assertNotIn(D, text)
        self.assertNotIn("tool-a", text)
    def test_legacy(self): self.check_legacy(self.fn, "digest")
    def test_empty_missing(self):
        self.check_empty(self.fn)
        self.check_missing_and_malformed(self.fn, self.cmd)

class LengthSemantics(Case):
    def test_unicode_state_python_chars(self):
        self.raw(
            ("CREATE TABLE tool_ledger(state, tool, window_start, window_seconds)", ()),
            ("INSERT INTO tool_ledger VALUES ('状态','tool-a',0,5),('ab','tool-b',0,5)", ()))
        r = coordination_ledger_state_window_seconds_combined_length_breadth(self.path)
        # len('状态') == 2 Python characters, collides with len('ab')
        self.assertEqual((r.joined_entries, r.distinct_lengths,
                          r.max_entries_per_length), (2, 1, 2))
    def test_nul_key_invalid(self):
        self.raw(
            ("CREATE TABLE tool_ledger(key, tool, window_start, window_seconds)", ()),
            ("INSERT INTO tool_ledger VALUES (char(107,0,97),'tool-a',0,5)", ()))
        r = coordination_ledger_key_window_seconds_combined_length_breadth(self.path)
        self.assertEqual((r.joined_entries, r.invalid_entries), (0, 1))

if __name__ == "__main__":
    unittest.main()
