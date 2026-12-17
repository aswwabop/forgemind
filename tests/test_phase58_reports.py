"""Phase 58.1-58.3: ledger key/tool/state pairs + window-seconds length."""

import io, json, os, sqlite3, tempfile, unittest
from contextlib import redirect_stderr, redirect_stdout
from forgemind.cli import main
from forgemind.coordination import (
    CoordinationError,
    coordination_ledger_key_state_window_seconds_combined_length_breadth,
    coordination_ledger_key_tool_window_seconds_combined_length_breadth,
    coordination_ledger_tool_state_window_seconds_combined_length_breadth)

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
    def check_missing_and_malformed(self, fn, command, partial_cols):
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
        self.raw((f"CREATE TABLE tool_ledger({partial_cols})", ()), path=partial)
        with self.assertRaises(CoordinationError) as ctx: fn(partial)
        self.assertEqual(ctx.exception.code, "coordination_db_unavailable")
        code, _, _ = run_cli("coordination", "--db", partial, command)
        self.assertEqual(code, 2)
    def check_empty(self, fn, full_cols):
        self.raw(("CREATE TABLE unrelated(x)", ()))
        r = fn(self.path)
        self.assertTrue(all(v in (0, False) for v in vars(r).values()))
        self.raw((f"CREATE TABLE tool_ledger({full_cols})", ()))
        r = fn(self.path)
        self.assertTrue(all(v in (0, False) for v in vars(r).values()))
    def check_breadth(self, r, totals, sec):
        self.assertEqual((r.entries, r.joined_entries, r.lifetime_entries,
                          r.invalid_entries), totals)
        self.assertEqual(r.joined_entries + r.lifetime_entries
                         + r.invalid_entries, r.entries)
        self.assertEqual((r.distinct_lengths, r.singleton_lengths,
                          r.multi_entry_lengths,
                          r.entries_in_multi_entry_lengths,
                          r.max_entries_per_length), (5, 5, 0, 0, 1))
        self.assertEqual((getattr(r, f"lengths_with_valid_{sec}"),
                          getattr(r, f"lengths_with_invalid_{sec}"),
                          getattr(r, f"lengths_with_multiple_{sec}_states")),
                         (2, 3, 0))
        self.assertFalse(r.legacy)
    def check_collision(self, r, sec):
        # Three different triples, one sum bucket; the 99.9 row only
        # collides if fractional window_seconds truncates (2 digits),
        # not rounds (100, 3 digits). Secondary states overlap.
        self.assertEqual((r.entries, r.joined_entries, r.lifetime_entries,
                          r.invalid_entries), (3, 3, 0, 0))
        self.assertEqual((r.distinct_lengths, r.singleton_lengths,
                          r.multi_entry_lengths,
                          r.entries_in_multi_entry_lengths,
                          r.max_entries_per_length), (1, 0, 1, 3, 3))
        self.assertEqual((getattr(r, f"lengths_with_valid_{sec}"),
                          getattr(r, f"lengths_with_invalid_{sec}"),
                          getattr(r, f"lengths_with_multiple_{sec}_states")),
                         (1, 1, 1))
    def check_legacy(self, fn, cols, good_row, sec):
        self.raw((f"CREATE TABLE tool_ledger({cols})", ()),
                 (f"INSERT INTO tool_ledger VALUES {good_row}", ()),
                 (f"INSERT INTO tool_ledger VALUES "
                  f"({','.join(['42'] * len(cols.split(', ')))})", ()))
        r = fn(self.path)
        self.assertTrue(r.legacy)
        self.assertEqual((r.entries, r.joined_entries, r.lifetime_entries,
                          r.invalid_entries), (2, 0, 2, 0))
        self.assertEqual(r.distinct_lengths, 0)
        self.assertEqual((getattr(r, f"lengths_with_valid_{sec}"),
                          getattr(r, f"lengths_with_invalid_{sec}")), (0, 0))


class LedgerKeyToolWindowSeconds(Case):
    fn = staticmethod(
        coordination_ledger_key_tool_window_seconds_combined_length_breadth)
    cmd = "ledger-key-tool-window-seconds-combined-length-breadth-report"
    cols = "key, tool, state, window_start, window_seconds"
    def test_breadth(self):
        self.raw(
            (f"CREATE TABLE tool_ledger({self.cols})", ()),
            ("""INSERT INTO tool_ledger VALUES
                ('key-a','tool-a','reserved',100,60),
                ('key-b','t','bogus',100,0.5),
                ('k','tool-long',42,100,1000),
                ('key-long','tool-d','settled',100,31622400),
                ('key-e','tool-ee','',100,100),
                ('key-l','tool-l','reserved',NULL,NULL),
                ('bad x!','bad y!','bogus',NULL,NULL),
                ('bad x!','tool-x','reserved',100,60),
                ('','tool-x','reserved',100,60),
                (42,'tool-x','reserved',100,60),
                (x'6b6579','tool-x','reserved',100,60),
                ('key-x','bad y!','reserved',100,60),
                ('key-x','','reserved',100,60),
                ('key-x',42,'reserved',100,60),
                ('key-x',x'746f6f6c','reserved',100,60),
                ('key-x','tool-x','reserved',NULL,60),
                ('key-x','tool-x','reserved',100,NULL),
                ('key-x','tool-x','reserved',100,0),
                ('key-x','tool-x','reserved',100,31622401),
                ('key-x','tool-x','reserved',-1,60),
                ('key-x','tool-x','reserved','100',60),
                ('key-x','tool-x','reserved',100,'60'),
                ('key-x','tool-x','reserved',9e999,60),
                ('key-x','tool-x','reserved',100,9e999)""", ()))
        # joined sums 5+6+2=13, 5+1+1=7 (sub-second one digit),
        # 1+9+4=14, 8+6+8=22 (366-day boundary joins), 5+7+3=15.
        # Lifetime and 17 invalid rows never classify state.
        r = self.fn(self.path)
        self.check_breadth(r, (24, 5, 2, 17), "state")
        code, payload, text = run_cli(
            "coordination", "--db", self.path, self.cmd)
        self.assertEqual(code, 0)
        self.assertEqual(payload["entries"], 24)
        self.assertTrue(payload["snapshot"])
        for value in ("key-a", "tool-a", "reserved"):
            self.assertNotIn(value, text)
    def test_collision(self):
        self.raw(
            (f"CREATE TABLE tool_ledger({self.cols})", ()),
            ("""INSERT INTO tool_ledger VALUES
                ('key-a','tool-a','reserved',100,100),
                ('key-aa','tool-a','bogus',100,10),
                ('key-aaa','toolx','settled',100,99.9)""", ()))
        # 5+6+3, 6+6+2 and 7+5+2 all sum to 14.
        self.check_collision(self.fn(self.path), "state")
    def test_legacy(self):
        self.check_legacy(self.fn, "key, tool, state",
                          "('key-a','tool-a','reserved')", "state")
    def test_empty_missing(self):
        self.check_empty(self.fn, self.cols)
        self.check_missing_and_malformed(
            self.fn, self.cmd, "key, tool, window_start, window_seconds")

class LedgerKeyStateWindowSeconds(Case):
    fn = staticmethod(
        coordination_ledger_key_state_window_seconds_combined_length_breadth)
    cmd = "ledger-key-state-window-seconds-combined-length-breadth-report"
    cols = "key, state, tool, window_start, window_seconds"
    def test_breadth(self):
        self.raw(
            (f"CREATE TABLE tool_ledger({self.cols})", ()),
            ("""INSERT INTO tool_ledger VALUES
                ('key-a','reserved','tool-a',100,60),
                ('key-b','xyz','bad x!',100,0.5),
                ('k','','tool-c',100,1000),
                ('key-long','releasedx','tool-d',100,31622400),
                ('key-e','unknown','bad y!',100,10),
                ('key-l','reserved','tool-l',NULL,NULL),
                ('bad x!',42,'bad',NULL,NULL),
                ('bad x!','reserved','tool-x',100,60),
                ('','reserved','tool-x',100,60),
                (42,'reserved','tool-x',100,60),
                (x'6b6579','reserved','tool-x',100,60),
                ('key-x',42,'tool-x',100,60),
                ('key-x',NULL,'tool-x',100,60),
                ('key-x',x'726573','tool-x',100,60),
                ('key-x','reserved','tool-x',NULL,60),
                ('key-x','reserved','tool-x',100,NULL),
                ('key-x','reserved','tool-x',100,0),
                ('key-x','reserved','tool-x',100,31622401),
                ('key-x','reserved','tool-x',-1,60),
                ('key-x','reserved','tool-x','100',60),
                ('key-x','reserved','tool-x',100,'60'),
                ('key-x','reserved','tool-x',9e999,60),
                ('key-x','reserved','tool-x',100,9e999)""", ()))
        # joined sums 5+8+2=15, 5+3+1=9 (non-writer state joins,
        # sub-second one digit), 1+0+4=5 (empty state joins),
        # 8+9+8=25 (366-day boundary), 5+7+2=14. Lifetime and
        # 16 invalid rows never classify tool.
        r = self.fn(self.path)
        self.assertEqual((r.entries, r.joined_entries,
                          r.lifetime_entries, r.invalid_entries),
                         (23, 5, 2, 16))
        self.assertEqual((r.distinct_lengths, r.singleton_lengths,
                          r.multi_entry_lengths,
                          r.entries_in_multi_entry_lengths,
                          r.max_entries_per_length), (5, 5, 0, 0, 1))
        self.assertEqual((r.lengths_with_valid_tool,
                          r.lengths_with_invalid_tool,
                          r.lengths_with_multiple_tool_states), (3, 2, 0))
        self.assertFalse(r.legacy)
        code, payload, text = run_cli(
            "coordination", "--db", self.path, self.cmd)
        self.assertEqual(code, 0)
        self.assertEqual(payload["entries"], 23)
        self.assertTrue(payload["snapshot"])
        for value in ("key-a", "reserved", "tool-a"):
            self.assertNotIn(value, text)
    def test_collision(self):
        self.raw(
            (f"CREATE TABLE tool_ledger({self.cols})", ()),
            ("""INSERT INTO tool_ledger VALUES
                ('key-a','reserved','tool-a',100,100),
                ('key-aa','reserved','bad x!',100,10),
                ('key-aaa','unknown','tool-c',100,99.9)""", ()))
        # 5+8+3, 6+8+2 and 7+7+2 all sum to 16.
        self.check_collision(self.fn(self.path), "tool")
    def test_legacy(self):
        self.check_legacy(self.fn, "key, state, tool",
                          "('key-a','reserved','tool-a')", "tool")
    def test_empty_missing(self):
        self.check_empty(self.fn, self.cols)
        self.check_missing_and_malformed(
            self.fn, self.cmd, "key, state, window_start, window_seconds")

class LedgerToolStateWindowSeconds(Case):
    fn = staticmethod(
        coordination_ledger_tool_state_window_seconds_combined_length_breadth)
    cmd = "ledger-tool-state-window-seconds-combined-length-breadth-report"
    cols = "tool, state, key, window_start, window_seconds"
    def test_breadth(self):
        self.raw(
            (f"CREATE TABLE tool_ledger({self.cols})", ()),
            ("""INSERT INTO tool_ledger VALUES
                ('tool-a','reserved','key-a',100,60),
                ('tool-b','xyz','bad x!',100,0.5),
                ('t','','key-c',100,1000),
                ('tool-long','releasedx','key-d',100,31622400),
                ('tool-e','unknown','bad y!',100,10),
                ('tool-l','reserved','key-l',NULL,NULL),
                ('bad x!',42,'bad',NULL,NULL),
                ('bad x!','reserved','key-x',100,60),
                ('','reserved','key-x',100,60),
                (42,'reserved','key-x',100,60),
                (x'746f6f6c','reserved','key-x',100,60),
                ('tool-x',42,'key-x',100,60),
                ('tool-x',NULL,'key-x',100,60),
                ('tool-x',x'726573','key-x',100,60),
                ('tool-x','reserved','key-x',NULL,60),
                ('tool-x','reserved','key-x',100,NULL),
                ('tool-x','reserved','key-x',100,0),
                ('tool-x','reserved','key-x',100,31622401),
                ('tool-x','reserved','key-x',-1,60),
                ('tool-x','reserved','key-x','100',60),
                ('tool-x','reserved','key-x',100,'60'),
                ('tool-x','reserved','key-x',9e999,60),
                ('tool-x','reserved','key-x',100,9e999)""", ()))
        # joined sums 6+8+2=16, 6+3+1=10, 1+0+4=5, 9+9+8=26,
        # 6+7+2=15. Lifetime and 16 invalid never classify key.
        r = self.fn(self.path)
        self.assertEqual((r.entries, r.joined_entries,
                          r.lifetime_entries, r.invalid_entries),
                         (23, 5, 2, 16))
        self.assertEqual((r.distinct_lengths, r.singleton_lengths,
                          r.multi_entry_lengths,
                          r.entries_in_multi_entry_lengths,
                          r.max_entries_per_length), (5, 5, 0, 0, 1))
        self.assertEqual((r.lengths_with_valid_key,
                          r.lengths_with_invalid_key,
                          r.lengths_with_multiple_key_states), (3, 2, 0))
        self.assertFalse(r.legacy)
        code, payload, text = run_cli(
            "coordination", "--db", self.path, self.cmd)
        self.assertEqual(code, 0)
        self.assertEqual(payload["entries"], 23)
        self.assertTrue(payload["snapshot"])
        for value in ("tool-a", "reserved", "key-a"):
            self.assertNotIn(value, text)
    def test_collision(self):
        self.raw(
            (f"CREATE TABLE tool_ledger({self.cols})", ()),
            ("""INSERT INTO tool_ledger VALUES
                ('tool-a','reserved','key-a',100,100),
                ('tool-aa','reserved','bad x!',100,10),
                ('tool-aaa','unknown','key-c',100,99.9)""", ()))
        # 6+8+3, 7+8+2 and 8+7+2 all sum to 17.
        self.check_collision(self.fn(self.path), "key")
    def test_legacy(self):
        self.check_legacy(self.fn, "tool, state, key",
                          "('tool-a','reserved','key-a')", "key")
    def test_empty_missing(self):
        self.check_empty(self.fn, self.cols)
        self.check_missing_and_malformed(
            self.fn, self.cmd, "tool, state, window_start, window_seconds")

if __name__ == "__main__":
    unittest.main()
