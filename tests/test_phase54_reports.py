"""Phase 54.1-54.3: ledger state/cost/key+tool + window-start combined length."""

import io, json, os, sqlite3, tempfile, unittest
from contextlib import redirect_stderr, redirect_stdout
from forgemind.cli import main
from forgemind.coordination import (
    CoordinationError,
    coordination_ledger_cost_window_start_combined_length_breadth,
    coordination_ledger_key_tool_window_start_combined_length_breadth,
    coordination_ledger_state_window_start_combined_length_breadth)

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
    def check_legacy(self, fn, cols, sec="tool"):
        self.raw((f"CREATE TABLE tool_ledger({cols})", ()),
                 (f"INSERT INTO tool_ledger VALUES ({','.join(repr(v) for v in cols.split(', '))})".replace("'state'","'reserved'").replace("'cost'","5").replace("'key'","'key-a'").replace("'tool'","'tool-a'"), ()),
                 (f"INSERT INTO tool_ledger VALUES ({','.join(['42']*len(cols.split(', ')))})", ()))
        r = fn(self.path)
        self.assertTrue(r.legacy)
        self.assertEqual((r.entries, r.joined_entries, r.lifetime_entries,
                          r.invalid_entries), (2, 0, 2, 0))

class LedgerStateWindowStart(Case):
    fn = staticmethod(coordination_ledger_state_window_start_combined_length_breadth)
    cmd = "ledger-state-window-start-combined-length-breadth-report"
    def test_breadth(self):
        self.raw(
            ("CREATE TABLE tool_ledger(state, tool, window_start, window_seconds)", ()),
            ("""INSERT INTO tool_ledger VALUES
                ('reserved','tool-a',100,60),('settled','bad x!',5,60),
                ('',42,0.5,60),('releasedx','tool-d',1000,60),
                ('unknown','bad y!',10,60),
                ('reserved','tool-l',NULL,NULL),(42,'bad',NULL,NULL),
                (42,'tool-x',100,60),(NULL,'tool-x',100,60),
                ('reserved','tool-x',NULL,60),('reserved','tool-x',100,NULL),
                ('reserved','tool-x',100,0),('reserved','tool-x',-1,60),
                ('reserved','tool-x','100',60),('reserved','tool-x',100,'60')""", ()))
        # joined sums 8+3=11, 7+1=8, 0+1=1 (empty state joins, 0.5 truncates),
        # 9+4=13, 7+2=9: no collision
        r = self.fn(self.path)
        self.assertEqual((r.entries, r.joined_entries, r.lifetime_entries,
                          r.invalid_entries), (15, 5, 2, 8))
        code, _, text = run_cli("coordination", "--db", self.path, self.cmd)
        self.assertEqual(code, 0); self.assertNotIn("reserved", text)
        self.assertNotIn("tool-a", text)
    def test_collision_and_secondary(self):
        self.raw(
            ("CREATE TABLE tool_ledger(state, tool, window_start, window_seconds)", ()),
            ("""INSERT INTO tool_ledger VALUES
                ('reserved','tool-a',100,60),('settled','bad x!',5,60),
                ('',42,0.5,60),('releasedx','tool-d',1000,60),
                ('unknownx','bad y!',10,60)""", ()))
        # sums 11, 8, 1, 13, 10: distinct
        r = self.fn(self.path)
        self.assertEqual(r.distinct_lengths, 5)
    def test_legacy(self): self.check_legacy(self.fn, "state, tool")
    def test_empty_missing(self):
        self.check_empty(self.fn)
        self.check_missing_and_malformed(self.fn, self.cmd, "state, window_start, window_seconds")

class LedgerCostWindowStart(Case):
    fn = staticmethod(coordination_ledger_cost_window_start_combined_length_breadth)
    cmd = "ledger-cost-window-start-combined-length-breadth-report"
    def test_breadth(self):
        self.raw(
            ("CREATE TABLE tool_ledger(cost, key, window_start, window_seconds)", ()),
            ("""INSERT INTO tool_ledger VALUES
                (10000,'key-a',100,60),(100,'bad x!',5,60),
                (0,42,0.5,60),(1000000,'key-d',1000,60),
                (1000,'bad y!',10,60),
                (5,'key-l',NULL,NULL),(-1,'bad',NULL,NULL),
                (-1,'key-x',100,60),(1.5,'key-x',100,60),('100','key-x',100,60),
                (100,'key-x',NULL,60),(100,'key-x',100,NULL),
                (100,'key-x',100,0),(100,'key-x',-1,60),
                (100,'key-x','100',60)""", ()))
        # joined sums 5+3=8, 3+1=4, 1+1=2, 7+4=11, 4+2=6: no collision,
        # secondary key valid in 2 buckets, invalid in 3, none multiple
        r = self.fn(self.path)
        self.assertEqual((r.entries, r.joined_entries, r.lifetime_entries,
                          r.invalid_entries), (15, 5, 2, 8))
        self.assertEqual((r.distinct_lengths, r.singleton_lengths,
                          r.multi_entry_lengths, r.max_entries_per_length),
                         (5, 5, 0, 1))
        self.assertEqual((r.lengths_with_valid_key, r.lengths_with_invalid_key,
                          r.lengths_with_multiple_key_states), (2, 3, 0))
        code, _, text = run_cli("coordination", "--db", self.path, self.cmd)
        self.assertEqual(code, 0); self.assertNotIn("key-a", text)
    def test_collision(self):
        self.raw(
            ("CREATE TABLE tool_ledger(cost, key, window_start, window_seconds)", ()),
            ("INSERT INTO tool_ledger VALUES (100,'key-a',10,60),(10,'bad x!',100,60)", ()))
        # 3+2=5 collides with 2+3=5; key states overlap in one bucket
        r = self.fn(self.path)
        self.assertEqual((r.distinct_lengths, r.max_entries_per_length,
                          r.lengths_with_multiple_key_states), (1, 2, 1))
    def test_legacy(self): self.check_legacy(self.fn, "cost, key", sec="key")
    def test_empty_missing(self):
        self.check_empty(self.fn)
        self.check_missing_and_malformed(self.fn, self.cmd, "cost, window_start, window_seconds")

class LedgerKeyToolWindowStart(Case):
    fn = staticmethod(coordination_ledger_key_tool_window_start_combined_length_breadth)
    cmd = "ledger-key-tool-window-start-combined-length-breadth-report"
    def test_breadth(self):
        self.raw(
            ("CREATE TABLE tool_ledger(key, tool, state, window_start, window_seconds)", ()),
            ("""INSERT INTO tool_ledger VALUES
                ('key-a','tool-a','reserved',100,60),
                ('key-b','tool-b','bogus',5,60),
                ('k','t',42,0.5,60),
                ('key-long','tool-long','settled',1000,60),
                ('key-ee','tool-ee','',10,60),
                ('key-l','tool-l','reserved',NULL,NULL),
                ('bad x!','bad','bogus',NULL,NULL),
                ('bad x!','tool-x','reserved',100,60),
                ('key-x','bad x!','reserved',100,60),
                (42,'tool-x','reserved',100,60),
                ('key-x',42,'reserved',100,60),
                ('key-x','tool-x','reserved',NULL,60),
                ('key-x','tool-x','reserved',100,0),
                ('key-x','tool-x','reserved','100',60)""", ()))
        # joined sums 5+6+3=14, 5+6+1=12, 1+1+1=3, 8+9+4=21, 6+7+2=15
        r = self.fn(self.path)
        self.assertEqual((r.entries, r.joined_entries, r.lifetime_entries,
                          r.invalid_entries), (14, 5, 2, 7))
        self.assertEqual((r.distinct_lengths, r.singleton_lengths,
                          r.multi_entry_lengths, r.max_entries_per_length),
                         (5, 5, 0, 1))
        self.assertEqual((r.lengths_with_valid_state,
                          r.lengths_with_invalid_state,
                          r.lengths_with_multiple_state_states), (2, 3, 0))
        code, _, text = run_cli("coordination", "--db", self.path, self.cmd)
        self.assertEqual(code, 0); self.assertNotIn("key-a", text)
        self.assertNotIn("reserved", text)
    def test_collision(self):
        self.raw(
            ("CREATE TABLE tool_ledger(key, tool, state, window_start, window_seconds)", ()),
            ("""INSERT INTO tool_ledger VALUES
                ('key-a','tool-a','reserved',100,60),
                ('key-aa','tool-a','bogus',10,60)""", ()))
        # 5+6+3=14 collides with 6+6+2=14; state states overlap
        r = self.fn(self.path)
        self.assertEqual((r.distinct_lengths, r.max_entries_per_length,
                          r.lengths_with_multiple_state_states), (1, 2, 1))
    def test_legacy(self): self.check_legacy(self.fn, "key, tool, state", sec="state")
    def test_empty_missing(self):
        self.check_empty(self.fn)
        self.check_missing_and_malformed(self.fn, self.cmd, "key, tool, window_start, window_seconds")

if __name__ == "__main__":
    unittest.main()
