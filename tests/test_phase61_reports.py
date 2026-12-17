"""Phase 61.1-61.3: ledger cost+digest+window-seconds, key/tool + window-start + window-seconds length."""

import io, json, os, sqlite3, tempfile, unittest
from contextlib import redirect_stderr, redirect_stdout
from forgemind.cli import main
from forgemind.coordination import (
    CoordinationError,
    coordination_ledger_cost_digest_window_seconds_combined_length_breadth,
    coordination_ledger_key_window_start_window_seconds_combined_length_breadth,
    coordination_ledger_tool_window_start_window_seconds_combined_length_breadth)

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
    def check_breadth(self, r, totals, sec, counts=(2, 3)):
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
                         (*counts, 0))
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




class LedgerCostDigestWindowSeconds(Case):
    fn = staticmethod(
        coordination_ledger_cost_digest_window_seconds_combined_length_breadth)
    cmd = "ledger-cost-digest-window-seconds-combined-length-breadth-report"
    cols = "cost, digest, tool, window_start, window_seconds"
    def test_breadth(self):
        self.raw(
            (f"CREATE TABLE tool_ledger({self.cols})", ()),
            ("""INSERT INTO tool_ledger VALUES
                (100,'d1','tool-a',100,60),
                (0,'','bad x!',100,0.5),
                (5,'digest-long',42,100,1000),
                (1234567,'abc','tool-b',100,31622400),
                (999,'zz','',100,100),
                (100,'dd','tool-a',NULL,NULL),
                (-1,42,'bad',NULL,NULL),
                (-1,'dd','tool-a',100,60),
                (1.5,'dd','tool-a',100,60),
                ('100','dd','tool-a',100,60),
                (x'313030','dd','tool-a',100,60),
                (NULL,'dd','tool-a',100,60),
                (100,42,'tool-a',100,60),
                (100,NULL,'tool-a',100,60),
                (100,x'6464','tool-a',100,60),
                (100,1.5,'tool-a',100,60),
                (100,'dd','tool-a',NULL,60),
                (100,'dd','tool-a',100,NULL),
                (100,'dd','tool-a',100,0),
                (100,'dd','tool-a',100,31622401),
                (100,'dd','tool-a',-1,60),
                (100,'dd','tool-a','100',60),
                (100,'dd','tool-a',100,'60'),
                (100,'dd','tool-a',9e999,60),
                (100,'dd','tool-a',100,9e999)""", ()))
        # joined 3+2+2=7, 1+0+1=2 (zero cost, empty digest,
        # sub-second), 1+11+4=16, 7+3+8=18 (366-day boundary),
        # 3+2+3=8. Lifetime/invalid never classify tool.
        r = self.fn(self.path)
        self.check_breadth(r, (25, 5, 2, 18), "tool")
        code, payload, text = run_cli(
            "coordination", "--db", self.path, self.cmd)
        self.assertEqual(code, 0)
        self.assertEqual(payload["entries"], 25)
        self.assertTrue(payload["snapshot"])
        for value in ("digest-long", "tool-a"):
            self.assertNotIn(value, text)
    def test_collision(self):
        self.raw(
            (f"CREATE TABLE tool_ledger({self.cols})", ()),
            ("""INSERT INTO tool_ledger VALUES
                (100,'ddd','tool-a',100,10),
                (1000,'dd','bad x!',100,99.9),
                (10,'dddd','tool-b',100,10)""", ()))
        self.check_collision(self.fn(self.path), "tool")
    def test_legacy(self):
        self.check_legacy(self.fn, "cost, digest, tool",
                          "(100,'dd','tool-a')", "tool")
    def test_empty_missing(self):
        self.check_empty(self.fn, self.cols)
        self.check_missing_and_malformed(
            self.fn, self.cmd, "cost, digest, window_start, window_seconds")


class LedgerKeyWindowStartWindowSeconds(Case):
    fn = staticmethod(
        coordination_ledger_key_window_start_window_seconds_combined_length_breadth)
    cmd = "ledger-key-window-start-window-seconds-combined-length-breadth-report"
    cols = "key, tool, window_start, window_seconds"
    def test_breadth(self):
        self.raw(
            (f"CREATE TABLE tool_ledger({self.cols})", ()),
            ("""INSERT INTO tool_ledger VALUES
                ('key-a','tool-a',100,60),
                ('key-b','bad x!',0,0.5),
                ('k',42,1000000,1000),
                ('key-long','tool-b',9999999999,31622400),
                ('key-ee','',99.9,100),
                ('key-l','tool-a',NULL,NULL),
                ('bad x!','bad',NULL,NULL),
                ('bad x!','tool-a',100,60),
                ('','tool-a',100,60),
                (42,'tool-a',100,60),
                (x'6b6579','tool-a',100,60),
                ('key-x','tool-a',NULL,60),
                ('key-x','tool-a',100,NULL),
                ('key-x','tool-a',100,0),
                ('key-x','tool-a',100,31622401),
                ('key-x','tool-a',-1,60),
                ('key-x','tool-a','100',60),
                ('key-x','tool-a',100,'60'),
                ('key-x','tool-a',9e999,60),
                ('key-x','tool-a',100,9e999)""", ()))
        # joined 5+3+2=10, 5+1+1=7 (zero start, sub-second),
        # 1+7+4=12, 8+10+8=26 (366-day boundary), 6+2+3=11
        # (fractional start truncates). Lifetime/invalid never
        # classify tool.
        r = self.fn(self.path)
        self.check_breadth(r, (20, 5, 2, 13), "tool")
        code, payload, text = run_cli(
            "coordination", "--db", self.path, self.cmd)
        self.assertEqual(code, 0)
        self.assertEqual(payload["entries"], 20)
        self.assertTrue(payload["snapshot"])
        for value in ("key-a", "tool-a"):
            self.assertNotIn(value, text)
    def test_collision(self):
        self.raw(
            (f"CREATE TABLE tool_ledger({self.cols})", ()),
            ("""INSERT INTO tool_ledger VALUES
                ('key-a','tool-a',100,10),
                ('key-aa','bad x!',9.9,100),
                ('key-aaa','tool-b',10,9)""", ()))
        self.check_collision(self.fn(self.path), "tool")
    def test_legacy(self):
        self.check_legacy(self.fn, "key, tool",
                          "('key-a','tool-a')", "tool")
    def test_empty_missing(self):
        self.check_empty(self.fn, self.cols)
        self.check_missing_and_malformed(
            self.fn, self.cmd, "key, window_start, window_seconds")


class LedgerToolWindowStartWindowSeconds(Case):
    fn = staticmethod(
        coordination_ledger_tool_window_start_window_seconds_combined_length_breadth)
    cmd = "ledger-tool-window-start-window-seconds-combined-length-breadth-report"
    cols = "tool, state, window_start, window_seconds"
    def test_breadth(self):
        self.raw(
            (f"CREATE TABLE tool_ledger({self.cols})", ()),
            ("""INSERT INTO tool_ledger VALUES
                ('tool-a','reserved',100,60),
                ('tool-b','bogus',0,0.5),
                ('t',42,1000000,1000),
                ('tool-long','settled',9999999999,31622400),
                ('tool-eee','',99.9,100),
                ('tool-l','reserved',NULL,NULL),
                ('bad x!','bogus',NULL,NULL),
                ('bad x!','reserved',100,60),
                ('','reserved',100,60),
                (42,'reserved',100,60),
                (x'746f6f6c','reserved',100,60),
                ('tool-x','reserved',NULL,60),
                ('tool-x','reserved',100,NULL),
                ('tool-x','reserved',100,0),
                ('tool-x','reserved',100,31622401),
                ('tool-x','reserved',-1,60),
                ('tool-x','reserved','100',60),
                ('tool-x','reserved',100,'60'),
                ('tool-x','reserved',9e999,60),
                ('tool-x','reserved',100,9e999)""", ()))
        # joined 6+3+2=11, 6+1+1=8 (zero start, sub-second),
        # 1+7+4=12, 9+10+8=27 (366-day boundary), 8+2+3=13
        # (fractional start truncates). Lifetime/invalid never
        # classify state.
        r = self.fn(self.path)
        self.check_breadth(r, (20, 5, 2, 13), "state")
        code, payload, text = run_cli(
            "coordination", "--db", self.path, self.cmd)
        self.assertEqual(code, 0)
        self.assertEqual(payload["entries"], 20)
        self.assertTrue(payload["snapshot"])
        for value in ("tool-a", "reserved"):
            self.assertNotIn(value, text)
    def test_collision(self):
        self.raw(
            (f"CREATE TABLE tool_ledger({self.cols})", ()),
            ("""INSERT INTO tool_ledger VALUES
                ('tool-a','reserved',100,10),
                ('tool-aa','bogus',9.9,100),
                ('tool-aaa','settled',10,9)""", ()))
        self.check_collision(self.fn(self.path), "state")
    def test_legacy(self):
        self.check_legacy(self.fn, "tool, state",
                          "('tool-a','reserved')", "state")
    def test_empty_missing(self):
        self.check_empty(self.fn, self.cols)
        self.check_missing_and_malformed(
            self.fn, self.cmd, "tool, window_start, window_seconds")

if __name__ == "__main__":
    unittest.main()
