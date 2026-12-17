"""Phase 63.1-63.3: ledger pair + window-start + window-seconds length."""

import io, json, os, sqlite3, tempfile, unittest
from contextlib import redirect_stderr, redirect_stdout
from forgemind.cli import main
from forgemind.coordination import (
    CoordinationError,
    coordination_ledger_key_state_window_start_window_seconds_combined_length_breadth,
    coordination_ledger_key_tool_window_start_window_seconds_combined_length_breadth,
    coordination_ledger_tool_state_window_start_window_seconds_combined_length_breadth)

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
        # Three different quadruples, one sum bucket; fractional
        # window_start truncates (99.9 -> 2 digits, not 100).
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
    def check_cli(self, cmd, entries, forbidden):
        code, payload, text = run_cli(
            "coordination", "--db", self.path, cmd)
        self.assertEqual(code, 0)
        self.assertEqual(payload["entries"], entries)
        self.assertTrue(payload["snapshot"])
        for value in forbidden:
            self.assertNotIn(value, text)

# Invalid-window tail shared shape: one-NULL x2, zero seconds,
# 366 days + 1s, negative start, text start, text seconds,
# infinite start, infinite seconds (9 rows, secondary valid).
class LedgerKeyToolWindowStartWindowSeconds(Case):
    fn = staticmethod(
        coordination_ledger_key_tool_window_start_window_seconds_combined_length_breadth)
    cmd = "ledger-key-tool-window-start-window-seconds-combined-length-breadth-report"
    cols = "key, tool, state, window_start, window_seconds"
    def test_breadth(self):
        self.raw(
            (f"CREATE TABLE tool_ledger({self.cols})", ()),
            ("""INSERT INTO tool_ledger VALUES
                ('key-a','tool-a','reserved',100,60),
                ('k','t','bogus',0,0.5),
                ('key-longer','tool-b',42,1000000,1000),
                ('kb','tool-very-long','unknown',9999999999,31622400),
                ('key-c','tool-cc','',99.9,100),
                ('key-a','tool-a','reserved',NULL,NULL),
                ('bad x!','bad', 'bogus',NULL,NULL),
                ('bad x!','tool-a','reserved',100,60),
                ('key-a','bad x!','reserved',100,60),
                (42,'tool-a','reserved',100,60),
                ('key-a',42,'reserved',100,60),
                (NULL,'tool-a','reserved',100,60),
                ('key-a','tool-a','reserved',NULL,60),
                ('key-a','tool-a','reserved',100,NULL),
                ('key-a','tool-a','reserved',100,0),
                ('key-a','tool-a','reserved',100,31622401),
                ('key-a','tool-a','reserved',-1,60),
                ('key-a','tool-a','reserved','100',60),
                ('key-a','tool-a','reserved',100,'60'),
                ('key-a','tool-a','reserved',9e999,60),
                ('key-a','tool-a','reserved',100,9e999)""", ()))
        # joined 5+6+3+2=16, 1+1+1+1=4 (zero start,
        # sub-second), 10+6+7+4=27, 2+14+10+8=34 (366-day
        # boundary), 5+7+2+3=17. Lifetime/invalid never
        # classify state.
        r = self.fn(self.path)
        self.check_breadth(r, (21, 5, 2, 14), "state")
        self.check_cli(self.cmd, 21, ("key-a", "tool-very-long", "reserved"))
    def test_collision(self):
        self.raw(
            (f"CREATE TABLE tool_ledger({self.cols})", ()),
            ("""INSERT INTO tool_ledger VALUES
                ('key-a','tool-a','reserved',100,10),
                ('key-bb','toolb','bogus',99.9,100),
                ('key-ccc','tool','settled',99.9,100)""", ()))
        self.check_collision(self.fn(self.path), "state")
    def test_legacy(self):
        self.check_legacy(self.fn, "key, tool, state",
                          "('key-a','tool-a','reserved')", "state")
    def test_empty_missing(self):
        self.check_empty(self.fn, self.cols)
        self.check_missing_and_malformed(
            self.fn, self.cmd, "key, tool, window_start, window_seconds")


class LedgerKeyStateWindowStartWindowSeconds(Case):
    fn = staticmethod(
        coordination_ledger_key_state_window_start_window_seconds_combined_length_breadth)
    cmd = "ledger-key-state-window-start-window-seconds-combined-length-breadth-report"
    cols = "key, state, tool, window_start, window_seconds"
    def test_breadth(self):
        self.raw(
            (f"CREATE TABLE tool_ledger({self.cols})", ()),
            ("""INSERT INTO tool_ledger VALUES
                ('key-a','reserved','tool-a',100,60),
                ('k','bogus','bad x!',0,0.5),
                ('key-longer','',42,1000000,1000),
                ('kb','state-very-long','tool-b',9999999999,31622400),
                ('key-c','unknown','',99.9,100),
                ('key-a','reserved','tool-a',NULL,NULL),
                ('bad x!',42,'bad',NULL,NULL),
                ('bad x!','reserved','tool-a',100,60),
                ('','reserved','tool-a',100,60),
                ('key-a',42,'tool-a',100,60),
                ('key-a',NULL,'tool-a',100,60),
                ('key-a',x'7374617465','tool-a',100,60),
                ('key-a',1.5,'tool-a',100,60),
                ('key-a','reserved','tool-a',NULL,60),
                ('key-a','reserved','tool-a',100,NULL),
                ('key-a','reserved','tool-a',100,0),
                ('key-a','reserved','tool-a',100,31622401),
                ('key-a','reserved','tool-a',-1,60),
                ('key-a','reserved','tool-a','100',60),
                ('key-a','reserved','tool-a',100,'60'),
                ('key-a','reserved','tool-a',9e999,60),
                ('key-a','reserved','tool-a',100,9e999)""", ()))
        # joined 5+8+3+2=18, 1+5+1+1=8 (non-writer state,
        # zero start, sub-second), 10+0+7+4=21 (empty state
        # joins), 2+15+10+8=35 (366-day boundary),
        # 5+7+2+3=17. Lifetime/invalid never classify tool.
        r = self.fn(self.path)
        self.check_breadth(r, (22, 5, 2, 15), "tool")
        self.check_cli(self.cmd, 22, ("key-a", "state-very-long", "tool-a"))
    def test_collision(self):
        self.raw(
            (f"CREATE TABLE tool_ledger({self.cols})", ()),
            ("""INSERT INTO tool_ledger VALUES
                ('key-a','reserved','tool-a',100,10),
                ('key-bb','settled','bad x!',99.9,100),
                ('key-ccc','released','tool-b',9.9,10)""", ()))
        self.check_collision(self.fn(self.path), "tool")
    def test_legacy(self):
        self.check_legacy(self.fn, "key, state, tool",
                          "('key-a','reserved','tool-a')", "tool")
    def test_empty_missing(self):
        self.check_empty(self.fn, self.cols)
        self.check_missing_and_malformed(
            self.fn, self.cmd, "key, state, window_start, window_seconds")


class LedgerToolStateWindowStartWindowSeconds(Case):
    fn = staticmethod(
        coordination_ledger_tool_state_window_start_window_seconds_combined_length_breadth)
    cmd = "ledger-tool-state-window-start-window-seconds-combined-length-breadth-report"
    cols = "tool, state, key, window_start, window_seconds"
    def test_breadth(self):
        self.raw(
            (f"CREATE TABLE tool_ledger({self.cols})", ()),
            ("""INSERT INTO tool_ledger VALUES
                ('tool-a','reserved','key-a',100,60),
                ('t','bogus','bad x!',0,0.5),
                ('tool-longer','',42,1000000,1000),
                ('tb','state-very-long','key-b',9999999999,31622400),
                ('tool-c','unknown','',99.9,100),
                ('tool-a','reserved','key-a',NULL,NULL),
                ('bad x!',42,'bad',NULL,NULL),
                ('bad x!','reserved','key-a',100,60),
                ('','reserved','key-a',100,60),
                ('tool-a',42,'key-a',100,60),
                ('tool-a',NULL,'key-a',100,60),
                ('tool-a',x'7374617465','key-a',100,60),
                ('tool-a',1.5,'key-a',100,60),
                ('tool-a','reserved','key-a',NULL,60),
                ('tool-a','reserved','key-a',100,NULL),
                ('tool-a','reserved','key-a',100,0),
                ('tool-a','reserved','key-a',100,31622401),
                ('tool-a','reserved','key-a',-1,60),
                ('tool-a','reserved','key-a','100',60),
                ('tool-a','reserved','key-a',100,'60'),
                ('tool-a','reserved','key-a',9e999,60),
                ('tool-a','reserved','key-a',100,9e999)""", ()))
        # joined 6+8+3+2=19, 1+5+1+1=8 (non-writer state,
        # zero start, sub-second), 11+0+7+4=22 (empty state
        # joins), 2+15+10+8=35 (366-day boundary),
        # 6+7+2+3=18. Lifetime/invalid never classify key.
        r = self.fn(self.path)
        self.check_breadth(r, (22, 5, 2, 15), "key")
        self.check_cli(self.cmd, 22, ("tool-a", "state-very-long", "key-a"))
    def test_collision(self):
        self.raw(
            (f"CREATE TABLE tool_ledger({self.cols})", ()),
            ("""INSERT INTO tool_ledger VALUES
                ('tool-a','reserved','key-a',100,10),
                ('tool-bb','settled','bad x!',99.9,100),
                ('tool-ccc','released','key-b',9.9,10)""", ()))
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
