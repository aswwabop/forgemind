"""Phase 56.1-56.3: ledger tool/state+cost, key+digest + window-start length."""

import io, json, os, sqlite3, tempfile, unittest
from contextlib import redirect_stderr, redirect_stdout
from forgemind.cli import main
from forgemind.coordination import (
    CoordinationError,
    coordination_ledger_key_digest_window_start_combined_length_breadth,
    coordination_ledger_state_cost_window_start_combined_length_breadth,
    coordination_ledger_tool_cost_window_start_combined_length_breadth)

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
        # collides if fractional window_start truncates (2 digits),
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

class LedgerToolCostWindowStart(Case):
    fn = staticmethod(
        coordination_ledger_tool_cost_window_start_combined_length_breadth)
    cmd = "ledger-tool-cost-window-start-combined-length-breadth-report"
    cols = "tool, cost, state, window_start, window_seconds"
    def test_breadth(self):
        self.raw(
            (f"CREATE TABLE tool_ledger({self.cols})", ()),
            ("""INSERT INTO tool_ledger VALUES
                ('tool-a',10000,'reserved',100,60),
                ('tool-b',100,'bogus',5,60),
                ('t',0,42,0.5,60),
                ('tool-long',1000000,'settled',1000,60),
                ('tool-ee',1000,'',10,60),
                ('tool-l',5,'reserved',NULL,NULL),
                ('bad x!',-1,'bogus',NULL,NULL),
                ('bad x!',100,'reserved',100,60),
                (42,100,'reserved',100,60),
                (x'746f6f6c',100,'reserved',100,60),
                ('tool-x',-1,'reserved',100,60),
                ('tool-x',1.5,'reserved',100,60),
                ('tool-x',100.0,'reserved',100,60),
                ('tool-x','100','reserved',100,60),
                ('tool-x',NULL,'reserved',100,60),
                ('tool-x',x'313030','reserved',100,60),
                ('tool-x',100,'reserved',NULL,60),
                ('tool-x',100,'reserved',100,NULL),
                ('tool-x',100,'reserved',100,0),
                ('tool-x',100,'reserved',100,31622401),
                ('tool-x',100,'reserved',-1,60),
                ('tool-x',100,'reserved','100',60),
                ('tool-x',100,'reserved',100,'60'),
                ('tool-x',100,'reserved',9e999,60)""", ()))
        # joined sums 6+5+3=14, 6+3+1=10, 1+1+1=3 (zero cost, 0.5
        # truncates), 9+7+4=20, 7+4+2=13. Lifetime and 17 invalid
        # rows never classify state.
        r = self.fn(self.path)
        self.check_breadth(r, (24, 5, 2, 17), "state")
        code, payload, text = run_cli(
            "coordination", "--db", self.path, self.cmd)
        self.assertEqual(code, 0)
        self.assertEqual(payload["entries"], 24)
        self.assertTrue(payload["snapshot"])
        for value in ("tool-a", "reserved", "10000"):
            self.assertNotIn(value, text)
    def test_collision(self):
        self.raw(
            (f"CREATE TABLE tool_ledger({self.cols})", ()),
            ("""INSERT INTO tool_ledger VALUES
                ('tool-a',100,'reserved',100,60),
                ('tool-aa',100,'bogus',10,60),
                ('tool-aaa',10,'settled',99.9,31622400)""", ()))
        # 6+3+3, 7+3+2 and 8+2+2 all sum to 12; 366-day window joins.
        self.check_collision(self.fn(self.path), "state")
    def test_legacy(self):
        self.check_legacy(self.fn, "tool, cost, state",
                          "('tool-a',5,'reserved')", "state")
    def test_empty_missing(self):
        self.check_empty(self.fn, self.cols)
        self.check_missing_and_malformed(
            self.fn, self.cmd, "tool, cost, window_start, window_seconds")

class LedgerStateCostWindowStart(Case):
    fn = staticmethod(
        coordination_ledger_state_cost_window_start_combined_length_breadth)
    cmd = "ledger-state-cost-window-start-combined-length-breadth-report"
    cols = "state, cost, key, window_start, window_seconds"
    def test_breadth(self):
        self.raw(
            (f"CREATE TABLE tool_ledger({self.cols})", ()),
            ("""INSERT INTO tool_ledger VALUES
                ('reserved',10000,'key-a',100,60),
                ('settled',100,'bad x!',5,60),
                ('',0,42,0.5,60),
                ('releasedx',1000000,'key-d',1000,60),
                ('unknown',1000,'bad y!',10,60),
                ('reserved',5,'key-l',NULL,NULL),
                (42,-1,'bad',NULL,NULL),
                (42,100,'key-x',100,60),
                (NULL,100,'key-x',100,60),
                (x'726573',100,'key-x',100,60),
                ('reserved',-1,'key-x',100,60),
                ('reserved',1.5,'key-x',100,60),
                ('reserved',100.0,'key-x',100,60),
                ('reserved','100','key-x',100,60),
                ('reserved',NULL,'key-x',100,60),
                ('reserved',x'313030','key-x',100,60),
                ('reserved',100,'key-x',NULL,60),
                ('reserved',100,'key-x',100,NULL),
                ('reserved',100,'key-x',100,0),
                ('reserved',100,'key-x',100,31622401),
                ('reserved',100,'key-x',-1,60),
                ('reserved',100,'key-x','100',60),
                ('reserved',100,'key-x',100,'60'),
                ('reserved',100,'key-x',9e999,60)""", ()))
        # joined sums 8+5+3=16, 7+3+1=11, 0+1+1=2 (empty state
        # joins), 9+7+4=20 (state shape, not validity), 7+4+2=13.
        # Lifetime and 17 invalid rows never classify key.
        r = self.fn(self.path)
        self.check_breadth(r, (24, 5, 2, 17), "key")
        code, payload, text = run_cli(
            "coordination", "--db", self.path, self.cmd)
        self.assertEqual(code, 0)
        self.assertEqual(payload["entries"], 24)
        self.assertTrue(payload["snapshot"])
        for value in ("reserved", "key-a", "10000"):
            self.assertNotIn(value, text)
    def test_collision(self):
        self.raw(
            (f"CREATE TABLE tool_ledger({self.cols})", ()),
            ("""INSERT INTO tool_ledger VALUES
                ('reserved',10,'key-a',100,60),
                ('settled',1000,'bad x!',10,60),
                ('unknownx',100,'key-c',99.9,31622400)""", ()))
        # 8+2+3, 7+4+2 and 8+3+2 all sum to 13; 366-day window joins.
        self.check_collision(self.fn(self.path), "key")
    def test_legacy(self):
        self.check_legacy(self.fn, "state, cost, key",
                          "('reserved',5,'key-a')", "key")
    def test_empty_missing(self):
        self.check_empty(self.fn, self.cols)
        self.check_missing_and_malformed(
            self.fn, self.cmd, "state, cost, window_start, window_seconds")

class LedgerKeyDigestWindowStart(Case):
    fn = staticmethod(
        coordination_ledger_key_digest_window_start_combined_length_breadth)
    cmd = "ledger-key-digest-window-start-combined-length-breadth-report"
    cols = "key, digest, tool, window_start, window_seconds"
    def test_breadth(self):
        self.raw(
            (f"CREATE TABLE tool_ledger({self.cols})", ()),
            ("""INSERT INTO tool_ledger VALUES
                ('key-a','abcd1234','tool-a',100,60),
                ('key-b','xyz','bad x!',5,60),
                ('k','',42,0.5,60),
                ('key-long','deadbeefcafe','tool-d',1000,60),
                ('key-ee','abcd','bad y!',10,60),
                ('key-l','abcd','tool-l',NULL,NULL),
                ('bad x!',42,'bad',NULL,NULL),
                ('bad x!','abcd','tool-x',100,60),
                (42,'abcd','tool-x',100,60),
                (x'6b6579','abcd','tool-x',100,60),
                ('key-x',42,'tool-x',100,60),
                ('key-x',NULL,'tool-x',100,60),
                ('key-x',x'616263','tool-x',100,60),
                ('key-x','abcd','tool-x',NULL,60),
                ('key-x','abcd','tool-x',100,NULL),
                ('key-x','abcd','tool-x',100,0),
                ('key-x','abcd','tool-x',100,31622401),
                ('key-x','abcd','tool-x',-1,60),
                ('key-x','abcd','tool-x','100',60),
                ('key-x','abcd','tool-x',100,'60'),
                ('key-x','abcd','tool-x',9e999,60)""", ()))
        # joined sums 5+8+3=16, 5+3+1=9 (non-hex digest joins:
        # shape, not validity), 1+0+1=2 (empty digest joins),
        # 8+12+4=24, 6+4+2=12. Lifetime and 14 invalid rows never
        # classify tool.
        r = self.fn(self.path)
        self.check_breadth(r, (21, 5, 2, 14), "tool")
        code, payload, text = run_cli(
            "coordination", "--db", self.path, self.cmd)
        self.assertEqual(code, 0)
        self.assertEqual(payload["entries"], 21)
        self.assertTrue(payload["snapshot"])
        for value in ("key-a", "abcd1234", "tool-a"):
            self.assertNotIn(value, text)
    def test_collision(self):
        self.raw(
            (f"CREATE TABLE tool_ledger({self.cols})", ()),
            ("""INSERT INTO tool_ledger VALUES
                ('key-a','abcd','tool-a',100,60),
                ('key-aa','abcd','bad x!',10,60),
                ('key-aaa','abc','tool-c',99.9,31622400)""", ()))
        # 5+4+3, 6+4+2 and 7+3+2 all sum to 12; 366-day window joins.
        self.check_collision(self.fn(self.path), "tool")
    def test_legacy(self):
        self.check_legacy(self.fn, "key, digest, tool",
                          "('key-a','abcd','tool-a')", "tool")
    def test_empty_missing(self):
        self.check_empty(self.fn, self.cols)
        self.check_missing_and_malformed(
            self.fn, self.cmd, "key, digest, window_start, window_seconds")

if __name__ == "__main__":
    unittest.main()
