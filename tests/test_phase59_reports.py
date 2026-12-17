"""Phase 59.1-59.3: ledger key/tool/state + cost + window-seconds length."""

import io, json, os, sqlite3, tempfile, unittest
from contextlib import redirect_stderr, redirect_stdout
from forgemind.cli import main
from forgemind.coordination import (
    CoordinationError,
    coordination_ledger_key_cost_window_seconds_combined_length_breadth,
    coordination_ledger_state_cost_window_seconds_combined_length_breadth,
    coordination_ledger_tool_cost_window_seconds_combined_length_breadth)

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



class LedgerKeyCostWindowSeconds(Case):
    fn = staticmethod(
        coordination_ledger_key_cost_window_seconds_combined_length_breadth)
    cmd = "ledger-key-cost-window-seconds-combined-length-breadth-report"
    cols = "key, cost, state, window_start, window_seconds"
    def test_breadth(self):
        self.raw(
            (f"CREATE TABLE tool_ledger({self.cols})", ()),
            ("""INSERT INTO tool_ledger VALUES
                ('key-a',5,'reserved',100,60),
                ('key-b',0,'bogus',100,0.5),
                ('k',1000,42,100,1000),
                ('key-long',99,'settled',100,31622400),
                ('key-e',12345,'',100,100),
                ('key-l',5,'reserved',NULL,NULL),
                ('bad x!',-1,'bogus',NULL,NULL),
                ('bad x!',5,'reserved',100,60),
                ('',5,'reserved',100,60),
                (42,5,'reserved',100,60),
                (x'6b6579',5,'reserved',100,60),
                ('key-x',-1,'reserved',100,60),
                ('key-x',5.0,'reserved',100,60),
                ('key-x','5','reserved',100,60),
                ('key-x',x'35','reserved',100,60),
                ('key-x',NULL,'reserved',100,60),
                ('key-x',5,'reserved',NULL,60),
                ('key-x',5,'reserved',100,NULL),
                ('key-x',5,'reserved',100,0),
                ('key-x',5,'reserved',100,31622401),
                ('key-x',5,'reserved',-1,60),
                ('key-x',5,'reserved','100',60),
                ('key-x',5,'reserved',100,'60'),
                ('key-x',5,'reserved',9e999,60),
                ('key-x',5,'reserved',100,9e999)""", ()))
        # joined sums 5+1+2=8, 5+1+1=7 (zero cost, sub-second),
        # 1+4+4=9, 8+2+8=18 (366-day boundary), 5+5+3=13.
        # Lifetime and 18 invalid rows never classify state.
        r = self.fn(self.path)
        self.check_breadth(r, (25, 5, 2, 18), "state")
        code, payload, text = run_cli(
            "coordination", "--db", self.path, self.cmd)
        self.assertEqual(code, 0)
        self.assertEqual(payload["entries"], 25)
        self.assertTrue(payload["snapshot"])
        for value in ("key-a", "reserved"):
            self.assertNotIn(value, text)
    def test_collision(self):
        self.raw(
            (f"CREATE TABLE tool_ledger({self.cols})", ()),
            ("""INSERT INTO tool_ledger VALUES
                ('key-a',100,'reserved',100,10),
                ('key-aa',10,'bogus',100,99.9),
                ('key-aaa',5,'settled',100,10)""", ()))
        # 5+3+2, 6+2+2 and 7+1+2 all sum to 10.
        self.check_collision(self.fn(self.path), "state")
    def test_legacy(self):
        self.check_legacy(self.fn, "key, cost, state",
                          "('key-a',5,'reserved')", "state")
    def test_empty_missing(self):
        self.check_empty(self.fn, self.cols)
        self.check_missing_and_malformed(
            self.fn, self.cmd, "key, cost, window_start, window_seconds")

class LedgerToolCostWindowSeconds(Case):
    fn = staticmethod(
        coordination_ledger_tool_cost_window_seconds_combined_length_breadth)
    cmd = "ledger-tool-cost-window-seconds-combined-length-breadth-report"
    cols = "tool, cost, state, window_start, window_seconds"
    def test_breadth(self):
        self.raw(
            (f"CREATE TABLE tool_ledger({self.cols})", ()),
            ("""INSERT INTO tool_ledger VALUES
                ('tool-a',5,'reserved',100,60),
                ('tool-b',0,'bogus',100,0.5),
                ('t',10000,42,100,1000),
                ('tool-long',99,'settled',100,31622400),
                ('tool-e',12345,'',100,100),
                ('tool-l',5,'reserved',NULL,NULL),
                ('bad x!',-1,'bogus',NULL,NULL),
                ('bad x!',5,'reserved',100,60),
                ('',5,'reserved',100,60),
                (42,5,'reserved',100,60),
                (x'746f6f6c',5,'reserved',100,60),
                ('tool-x',-1,'reserved',100,60),
                ('tool-x',5.0,'reserved',100,60),
                ('tool-x','5','reserved',100,60),
                ('tool-x',x'35','reserved',100,60),
                ('tool-x',NULL,'reserved',100,60),
                ('tool-x',5,'reserved',NULL,60),
                ('tool-x',5,'reserved',100,NULL),
                ('tool-x',5,'reserved',100,0),
                ('tool-x',5,'reserved',100,31622401),
                ('tool-x',5,'reserved',-1,60),
                ('tool-x',5,'reserved','100',60),
                ('tool-x',5,'reserved',100,'60'),
                ('tool-x',5,'reserved',9e999,60),
                ('tool-x',5,'reserved',100,9e999)""", ()))
        # joined sums 6+1+2=9, 6+1+1=8, 1+5+4=10, 9+2+8=19,
        # 6+5+3=14. Lifetime and 18 invalid never classify state.
        r = self.fn(self.path)
        self.check_breadth(r, (25, 5, 2, 18), "state")
        code, payload, text = run_cli(
            "coordination", "--db", self.path, self.cmd)
        self.assertEqual(code, 0)
        self.assertEqual(payload["entries"], 25)
        self.assertTrue(payload["snapshot"])
        for value in ("tool-a", "reserved"):
            self.assertNotIn(value, text)
    def test_collision(self):
        self.raw(
            (f"CREATE TABLE tool_ledger({self.cols})", ()),
            ("""INSERT INTO tool_ledger VALUES
                ('tool-a',100,'reserved',100,10),
                ('tool-aa',10,'bogus',100,99.9),
                ('tool-aaa',5,'settled',100,10)""", ()))
        # 6+3+2, 7+2+2 and 8+1+2 all sum to 11.
        self.check_collision(self.fn(self.path), "state")
    def test_legacy(self):
        self.check_legacy(self.fn, "tool, cost, state",
                          "('tool-a',5,'reserved')", "state")
    def test_empty_missing(self):
        self.check_empty(self.fn, self.cols)
        self.check_missing_and_malformed(
            self.fn, self.cmd, "tool, cost, window_start, window_seconds")

class LedgerStateCostWindowSeconds(Case):
    fn = staticmethod(
        coordination_ledger_state_cost_window_seconds_combined_length_breadth)
    cmd = "ledger-state-cost-window-seconds-combined-length-breadth-report"
    cols = "state, cost, key, window_start, window_seconds"
    def test_breadth(self):
        self.raw(
            (f"CREATE TABLE tool_ledger({self.cols})", ()),
            ("""INSERT INTO tool_ledger VALUES
                ('reserved',5,'key-a',100,60),
                ('xyz',0,'bad x!',100,0.5),
                ('',1000,'key-c',100,1000),
                ('releasedx',99,'key-d',100,31622400),
                ('unknown',12345,'bad y!',100,10),
                ('reserved',5,'key-l',NULL,NULL),
                (42,-1,'bad',NULL,NULL),
                (42,5,'key-x',100,60),
                (NULL,5,'key-x',100,60),
                (x'726573',5,'key-x',100,60),
                ('reserved',-1,'key-x',100,60),
                ('reserved',5.0,'key-x',100,60),
                ('reserved','5','key-x',100,60),
                ('reserved',x'35','key-x',100,60),
                ('reserved',NULL,'key-x',100,60),
                ('reserved',5,'key-x',NULL,60),
                ('reserved',5,'key-x',100,NULL),
                ('reserved',5,'key-x',100,0),
                ('reserved',5,'key-x',100,31622401),
                ('reserved',5,'key-x',-1,60),
                ('reserved',5,'key-x','100',60),
                ('reserved',5,'key-x',100,'60'),
                ('reserved',5,'key-x',9e999,60),
                ('reserved',5,'key-x',100,9e999)""", ()))
        # joined sums 8+1+2=11, 3+1+1=5 (non-writer state and
        # zero cost join), 0+4+4=8 (empty state joins),
        # 9+2+8=19 (366-day boundary), 7+5+2=14. Lifetime and
        # 17 invalid rows never classify key.
        r = self.fn(self.path)
        self.assertEqual((r.entries, r.joined_entries,
                          r.lifetime_entries, r.invalid_entries),
                         (24, 5, 2, 17))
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
        self.assertEqual(payload["entries"], 24)
        self.assertTrue(payload["snapshot"])
        for value in ("reserved", "key-a"):
            self.assertNotIn(value, text)
    def test_collision(self):
        self.raw(
            (f"CREATE TABLE tool_ledger({self.cols})", ()),
            ("""INSERT INTO tool_ledger VALUES
                ('reserved',100,'key-a',100,10),
                ('reservedx',10,'bad x!',100,99.9),
                ('unknown',1000,'key-c',100,10)""", ()))
        # 8+3+2, 9+2+2 and 7+4+2 all sum to 13.
        self.check_collision(self.fn(self.path), "key")
    def test_legacy(self):
        self.check_legacy(self.fn, "state, cost, key",
                          "('reserved',5,'key-a')", "key")
    def test_empty_missing(self):
        self.check_empty(self.fn, self.cols)
        self.check_missing_and_malformed(
            self.fn, self.cmd, "state, cost, window_start, window_seconds")

if __name__ == "__main__":
    unittest.main()
