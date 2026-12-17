"""Phase 64.1-64.3: ledger key/tool/state+cost + both windows length."""

import io, json, os, sqlite3, tempfile, unittest
from contextlib import redirect_stderr, redirect_stdout
from forgemind.cli import main
from forgemind.coordination import (
    CoordinationError,
    coordination_ledger_key_cost_window_start_window_seconds_combined_length_breadth,
    coordination_ledger_state_cost_window_start_window_seconds_combined_length_breadth,
    coordination_ledger_tool_cost_window_start_window_seconds_combined_length_breadth)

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
class LedgerKeyCostWindowStartWindowSeconds(Case):
    fn = staticmethod(
        coordination_ledger_key_cost_window_start_window_seconds_combined_length_breadth)
    cmd = "ledger-key-cost-window-start-window-seconds-combined-length-breadth-report"
    cols = "key, cost, state, window_start, window_seconds"
    def test_breadth(self):
        self.raw(
            (f"CREATE TABLE tool_ledger({self.cols})", ()),
            ("""INSERT INTO tool_ledger VALUES
                ('key-a',100,'reserved',100,60),
                ('k',0,'bogus',0,0.5),
                ('key-longer',1000,42,1000000,1000),
                ('kb',12345678,'unknown',9999999999,31622400),
                ('key-c',99,'',99.9,100),
                ('key-a',100,'reserved',NULL,NULL),
                ('bad x!',-1,'bogus',NULL,NULL),
                ('bad x!',100,'reserved',100,60),
                ('',100,'reserved',100,60),
                (42,100,'reserved',100,60),
                (NULL,100,'reserved',100,60),
                ('key-a',-1,'reserved',100,60),
                ('key-a',1.5,'reserved',100,60),
                ('key-a','100','reserved',100,60),
                ('key-a',x'313030','reserved',100,60),
                ('key-a',NULL,'reserved',100,60),
                ('key-a',100,'reserved',NULL,60),
                ('key-a',100,'reserved',100,NULL),
                ('key-a',100,'reserved',100,0),
                ('key-a',100,'reserved',100,31622401),
                ('key-a',100,'reserved',-1,60),
                ('key-a',100,'reserved','100',60),
                ('key-a',100,'reserved',100,'60'),
                ('key-a',100,'reserved',9e999,60),
                ('key-a',100,'reserved',100,9e999)""", ()))
        # joined 5+3+3+2=13, 1+1+1+1=4 (zero cost/start,
        # sub-second), 10+4+7+4=25, 2+8+10+8=28 (366-day
        # boundary), 5+2+2+3=12. Integral-real/text/blob/NULL/
        # negative cost never joins; lifetime/invalid never
        # classify state.
        r = self.fn(self.path)
        self.check_breadth(r, (25, 5, 2, 18), "state")
        self.check_cli(self.cmd, 25, ("key-a", "12345678", "reserved"))
    def test_collision(self):
        self.raw(
            (f"CREATE TABLE tool_ledger({self.cols})", ()),
            ("""INSERT INTO tool_ledger VALUES
                ('key-a',100,'reserved',100,10),
                ('key-bb',99,'bogus',99.9,100),
                ('key-ccc',9,'settled',99.9,100)""", ()))
        self.check_collision(self.fn(self.path), "state")
    def test_legacy(self):
        self.check_legacy(self.fn, "key, cost, state",
                          "('key-a',100,'reserved')", "state")
    def test_empty_missing(self):
        self.check_empty(self.fn, self.cols)
        self.check_missing_and_malformed(
            self.fn, self.cmd, "key, cost, window_start, window_seconds")


class LedgerToolCostWindowStartWindowSeconds(Case):
    fn = staticmethod(
        coordination_ledger_tool_cost_window_start_window_seconds_combined_length_breadth)
    cmd = "ledger-tool-cost-window-start-window-seconds-combined-length-breadth-report"
    cols = "tool, cost, state, window_start, window_seconds"
    def test_breadth(self):
        self.raw(
            (f"CREATE TABLE tool_ledger({self.cols})", ()),
            ("""INSERT INTO tool_ledger VALUES
                ('tool-a',100,'reserved',100,60),
                ('t',0,'bogus',0,0.5),
                ('tool-longer',1000,42,1000000,1000),
                ('tb',12345678,'unknown',9999999999,31622400),
                ('tool-c',99,'',99.9,100),
                ('tool-a',100,'reserved',NULL,NULL),
                ('bad x!',-1,'bogus',NULL,NULL),
                ('bad x!',100,'reserved',100,60),
                ('',100,'reserved',100,60),
                (42,100,'reserved',100,60),
                (NULL,100,'reserved',100,60),
                ('tool-a',-1,'reserved',100,60),
                ('tool-a',1.5,'reserved',100,60),
                ('tool-a','100','reserved',100,60),
                ('tool-a',x'313030','reserved',100,60),
                ('tool-a',NULL,'reserved',100,60),
                ('tool-a',100,'reserved',NULL,60),
                ('tool-a',100,'reserved',100,NULL),
                ('tool-a',100,'reserved',100,0),
                ('tool-a',100,'reserved',100,31622401),
                ('tool-a',100,'reserved',-1,60),
                ('tool-a',100,'reserved','100',60),
                ('tool-a',100,'reserved',100,'60'),
                ('tool-a',100,'reserved',9e999,60),
                ('tool-a',100,'reserved',100,9e999)""", ()))
        # joined 6+3+3+2=14, 1+1+1+1=4, 11+4+7+4=26,
        # 2+8+10+8=28 (366-day boundary), 6+2+2+3=13.
        r = self.fn(self.path)
        self.check_breadth(r, (25, 5, 2, 18), "state")
        self.check_cli(self.cmd, 25, ("tool-a", "12345678", "reserved"))
    def test_collision(self):
        self.raw(
            (f"CREATE TABLE tool_ledger({self.cols})", ()),
            ("""INSERT INTO tool_ledger VALUES
                ('tool-a',100,'reserved',100,10),
                ('tool-bb',99,'bogus',99.9,100),
                ('tool-ccc',9,'settled',99.9,100)""", ()))
        # 6+3+3+2 = 7+2+2+3 = 8+1+2+3 = 14, one bucket.
        self.check_collision(self.fn(self.path), "state")
    def test_legacy(self):
        self.check_legacy(self.fn, "tool, cost, state",
                          "('tool-a',100,'reserved')", "state")
    def test_empty_missing(self):
        self.check_empty(self.fn, self.cols)
        self.check_missing_and_malformed(
            self.fn, self.cmd, "tool, cost, window_start, window_seconds")


class LedgerStateCostWindowStartWindowSeconds(Case):
    fn = staticmethod(
        coordination_ledger_state_cost_window_start_window_seconds_combined_length_breadth)
    cmd = "ledger-state-cost-window-start-window-seconds-combined-length-breadth-report"
    cols = "state, cost, key, window_start, window_seconds"
    def test_breadth(self):
        self.raw(
            (f"CREATE TABLE tool_ledger({self.cols})", ()),
            ("""INSERT INTO tool_ledger VALUES
                ('reserved',100,'key-a',100,60),
                ('bogus',0,'bad x!',0,0.5),
                ('',1000,42,1000000,1000),
                ('state-very-long',12345678,'key-b',9999999999,31622400),
                ('unknown',99,'',99.9,100),
                ('reserved',100,'key-a',NULL,NULL),
                (42,-1,'bad',NULL,NULL),
                (42,100,'key-a',100,60),
                (NULL,100,'key-a',100,60),
                (x'7374617465',100,'key-a',100,60),
                (1.5,100,'key-a',100,60),
                ('reserved',-1,'key-a',100,60),
                ('reserved',1.5,'key-a',100,60),
                ('reserved','100','key-a',100,60),
                ('reserved',x'313030','key-a',100,60),
                ('reserved',NULL,'key-a',100,60),
                ('reserved',100,'key-a',NULL,60),
                ('reserved',100,'key-a',100,NULL),
                ('reserved',100,'key-a',100,0),
                ('reserved',100,'key-a',100,31622401),
                ('reserved',100,'key-a',-1,60),
                ('reserved',100,'key-a','100',60),
                ('reserved',100,'key-a',100,'60'),
                ('reserved',100,'key-a',9e999,60),
                ('reserved',100,'key-a',100,9e999)""", ()))
        # joined 8+3+3+2=16, 5+1+1+1=8 (non-writer state,
        # zero cost/start, sub-second), 0+4+7+4=15 (empty
        # state joins), 15+8+10+8=41 (366-day boundary),
        # 7+2+2+3=14. Lifetime/invalid never classify key.
        r = self.fn(self.path)
        self.check_breadth(r, (25, 5, 2, 18), "key")
        self.check_cli(self.cmd, 25, ("state-very-long", "12345678", "key-a"))
    def test_collision(self):
        self.raw(
            (f"CREATE TABLE tool_ledger({self.cols})", ()),
            ("""INSERT INTO tool_ledger VALUES
                ('reserved',100,'key-a',100,10),
                ('settled',99,'bad x!',99.9,10000),
                ('unknown',999,'key-c',99.9,1000)""", ()))
        # 8+3+3+2 = 7+2+2+5 = 7+3+2+4 = 16, one bucket.
        self.check_collision(self.fn(self.path), "key")
    def test_legacy(self):
        self.check_legacy(self.fn, "state, cost, key",
                          "('reserved',100,'key-a')", "key")
    def test_empty_missing(self):
        self.check_empty(self.fn, self.cols)
        self.check_missing_and_malformed(
            self.fn, self.cmd, "state, cost, window_start, window_seconds")

if __name__ == "__main__":
    unittest.main()
