"""Phase 53.1-53.3: ledger key/tool/digest + window-start combined length."""

import io, json, os, sqlite3, tempfile, unittest
from contextlib import redirect_stderr, redirect_stdout
from forgemind.cli import main
from forgemind.coordination import (
    CoordinationError,
    coordination_ledger_digest_window_start_combined_length_breadth,
    coordination_ledger_key_window_start_combined_length_breadth,
    coordination_ledger_tool_window_start_combined_length_breadth)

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
    def check_common(self, r, totals, sec="tool"):
        self.assertEqual((r.entries, r.joined_entries, r.lifetime_entries,
                          r.invalid_entries), totals)
        self.assertEqual(r.joined_entries + r.lifetime_entries
                         + r.invalid_entries, r.entries)
        self.assertEqual((r.distinct_lengths, r.singleton_lengths,
                          r.multi_entry_lengths,
                          r.entries_in_multi_entry_lengths,
                          r.max_entries_per_length), (4, 3, 1, 2, 2))
        self.assertEqual((getattr(r, f"lengths_with_valid_{sec}"),
                          getattr(r, f"lengths_with_invalid_{sec}"),
                          getattr(r, f"lengths_with_multiple_{sec}_states")),
                         (2, 3, 1))
        self.assertFalse(r.legacy)
    def check_legacy(self, fn, col, sec="tool"):
        self.raw((f"CREATE TABLE tool_ledger({col}, {sec})", ()),
                 ("INSERT INTO tool_ledger VALUES ('x-a','tool-a'),('bad x!','tool-b')", ()))
        r = fn(self.path)
        self.assertTrue(r.legacy)
        self.assertEqual((r.entries, r.joined_entries, r.lifetime_entries,
                          r.invalid_entries), (2, 0, 2, 0))

class LedgerKeyWindowStart(Case):
    fn = staticmethod(coordination_ledger_key_window_start_combined_length_breadth)
    cmd = "ledger-key-window-start-combined-length-breadth-report"
    def test_breadth(self):
        self.raw(
            ("CREATE TABLE tool_ledger(key, tool, window_start, window_seconds)", ()),
            ("""INSERT INTO tool_ledger VALUES
                ('key-a','tool-a',100,60),('key-b','bad x!',5,60),
                ('k',42,0.5,60),('key-long','tool-d',1000,60),
                ('key-ee','bad y!',10,60),
                ('key-l','tool-l',NULL,NULL),('bad x!','bad',NULL,NULL),
                ('bad x!','tool-x',100,60),(42,'tool-x',100,60),
                ('key-x','tool-x',NULL,60),('key-x','tool-x',100,NULL),
                ('key-x','tool-x',100,0),('key-x','tool-x',-1,60),
                ('key-x','tool-x','100',60),('key-x','tool-x',100,'60')""", ()))
        # joined sums 5+3=8, 5+1=6, 1+1=2 (0.5 truncates to 0),
        # 8+4=12, 6+2=8 collision
        self.check_common(self.fn(self.path), (15, 5, 2, 8))
        code, _, text = run_cli("coordination", "--db", self.path, self.cmd)
        self.assertEqual(code, 0); self.assertNotIn("key-a", text)
        self.assertNotIn("tool-a", text)
    def test_legacy(self): self.check_legacy(self.fn, "key")
    def test_empty_missing(self):
        self.check_empty(self.fn)
        self.check_missing_and_malformed(self.fn, self.cmd)

class LedgerToolWindowStart(Case):
    fn = staticmethod(coordination_ledger_tool_window_start_combined_length_breadth)
    cmd = "ledger-tool-window-start-combined-length-breadth-report"
    def test_breadth(self):
        self.raw(
            ("CREATE TABLE tool_ledger(tool, key, window_start, window_seconds)", ()),
            ("""INSERT INTO tool_ledger VALUES
                ('tool-a','key-a',100,60),('tool-b','bad x!',5,60),
                ('t',42,0.5,60),('tool-long','key-d',1000,60),
                ('tool-ee','bad y!',10,60),
                ('tool-l','key-l',NULL,NULL),('bad x!','bad',NULL,NULL),
                ('bad x!','key-x',100,60),(42,'key-x',100,60),
                ('tool-x','key-x',NULL,60),('tool-x','key-x',100,NULL),
                ('tool-x','key-x',100,0),('tool-x','key-x',-1,60),
                ('tool-x','key-x','100',60),('tool-x','key-x',100,'60')""", ()))
        # joined sums 6+3=9, 6+1=7, 1+1=2, 9+4=13, 7+2=9 collision;
        # key validity is secondary, only for joined rows
        self.check_common(self.fn(self.path), (15, 5, 2, 8), sec="key")
        code, _, text = run_cli("coordination", "--db", self.path, self.cmd)
        self.assertEqual(code, 0); self.assertNotIn("tool-a", text)
        self.assertNotIn("key-a", text)
    def test_legacy(self): self.check_legacy(self.fn, "tool", sec="key")
    def test_empty_missing(self):
        self.check_empty(self.fn)
        self.check_missing_and_malformed(self.fn, self.cmd)

class LedgerDigestWindowStart(Case):
    fn = staticmethod(coordination_ledger_digest_window_start_combined_length_breadth)
    cmd = "ledger-digest-window-start-combined-length-breadth-report"
    def test_breadth(self):
        self.raw(
            ("CREATE TABLE tool_ledger(digest, tool, window_start, window_seconds)", ()),
            (f"""INSERT INTO tool_ledger VALUES
                ('{D}','tool-a',100,60),('','bad x!',5,60),
                ('xyz',42,0.5,60),('{D}','tool-d',1000,60),
                ('{'a' * 66}','bad y!',10,60),
                ('{D}','tool-l',NULL,NULL),(42,'bad',NULL,NULL),
                (42,'tool-x',100,60),(NULL,'tool-x',100,60),
                ('{D}','tool-x',NULL,60),('{D}','tool-x',100,0),
                ('{D}','tool-x','100',60)""", ()))
        # joined sums 64+3=67, 0+1=1, 3+1=4, 64+4=68, 66+2=68 collision;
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
    def test_unicode_digest_python_chars(self):
        self.raw(
            ("CREATE TABLE tool_ledger(digest, tool, window_start, window_seconds)", ()),
            ("INSERT INTO tool_ledger VALUES ('状态','tool-a',0,60),('ab','tool-b',0,60)", ()))
        r = coordination_ledger_digest_window_start_combined_length_breadth(self.path)
        # len('状态') == 2 Python characters, collides with len('ab')
        self.assertEqual((r.joined_entries, r.distinct_lengths,
                          r.max_entries_per_length), (2, 1, 2))
    def test_nul_key_invalid(self):
        self.raw(
            ("CREATE TABLE tool_ledger(key, tool, window_start, window_seconds)", ()),
            ("INSERT INTO tool_ledger VALUES (char(107,0,97),'tool-a',0,60)", ()))
        r = coordination_ledger_key_window_start_combined_length_breadth(self.path)
        self.assertEqual((r.joined_entries, r.invalid_entries), (0, 1))

if __name__ == "__main__":
    unittest.main()
