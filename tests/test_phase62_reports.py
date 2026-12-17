"""Phase 62.1-62.3: ledger state/cost/digest + window-start + window-seconds length."""

import io, json, os, sqlite3, tempfile, unittest
from contextlib import redirect_stderr, redirect_stdout
from forgemind.cli import main
from forgemind.coordination import (
    CoordinationError,
    coordination_ledger_cost_window_start_window_seconds_combined_length_breadth,
    coordination_ledger_digest_window_start_window_seconds_combined_length_breadth,
    coordination_ledger_state_window_start_window_seconds_combined_length_breadth)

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
        # Three different triples, one sum bucket; fractional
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

# Invalid-window tail shared shape: one-NULL x2, zero seconds,
# 366 days + 1s, negative start, text start, text seconds,
# infinite start, infinite seconds (9 rows, secondary valid).
class LedgerStateWindowStartWindowSeconds(Case):
    fn = staticmethod(
        coordination_ledger_state_window_start_window_seconds_combined_length_breadth)
    cmd = "ledger-state-window-start-window-seconds-combined-length-breadth-report"
    cols = "state, tool, window_start, window_seconds"
    def test_breadth(self):
        self.raw(
            (f"CREATE TABLE tool_ledger({self.cols})", ()),
            ("""INSERT INTO tool_ledger VALUES
                ('reserved','tool-a',100,60),
                ('bogus','bad x!',0,0.5),
                ('',42,1000000,1000),
                ('state-very-long','tool-b',9999999999,31622400),
                ('unknown','',99.9,100),
                ('reserved','tool-a',NULL,NULL),
                (42,'bad',NULL,NULL),
                (42,'tool-a',100,60),
                (NULL,'tool-a',100,60),
                (x'7374617465','tool-a',100,60),
                (1.5,'tool-a',100,60),
                ('reserved','tool-a',NULL,60),
                ('reserved','tool-a',100,NULL),
                ('reserved','tool-a',100,0),
                ('reserved','tool-a',100,31622401),
                ('reserved','tool-a',-1,60),
                ('reserved','tool-a','100',60),
                ('reserved','tool-a',100,'60'),
                ('reserved','tool-a',9e999,60),
                ('reserved','tool-a',100,9e999)""", ()))
        # joined 8+3+2=13, 5+1+1=7 (non-writer state, zero
        # start, sub-second), 0+7+4=11 (empty state joins),
        # 15+10+8=33 (366-day boundary), 7+2+3=12.
        # Lifetime/invalid never classify tool.
        r = self.fn(self.path)
        self.check_breadth(r, (20, 5, 2, 13), "tool")
        code, payload, text = run_cli(
            "coordination", "--db", self.path, self.cmd)
        self.assertEqual(code, 0)
        self.assertEqual(payload["entries"], 20)
        self.assertTrue(payload["snapshot"])
        for value in ("state-very-long", "tool-a", "reserved"):
            self.assertNotIn(value, text)
    def test_collision(self):
        self.raw(
            (f"CREATE TABLE tool_ledger({self.cols})", ()),
            ("""INSERT INTO tool_ledger VALUES
                ('reserved','tool-a',100,10),
                ('settled','bad x!',100,100),
                ('released','tool-b',99.9,100)""", ()))
        self.check_collision(self.fn(self.path), "tool")
    def test_legacy(self):
        self.check_legacy(self.fn, "state, tool",
                          "('reserved','tool-a')", "tool")
    def test_empty_missing(self):
        self.check_empty(self.fn, self.cols)
        self.check_missing_and_malformed(
            self.fn, self.cmd, "state, window_start, window_seconds")


class LedgerCostWindowStartWindowSeconds(Case):
    fn = staticmethod(
        coordination_ledger_cost_window_start_window_seconds_combined_length_breadth)
    cmd = "ledger-cost-window-start-window-seconds-combined-length-breadth-report"
    cols = "cost, key, window_start, window_seconds"
    def test_breadth(self):
        self.raw(
            (f"CREATE TABLE tool_ledger({self.cols})", ()),
            ("""INSERT INTO tool_ledger VALUES
                (100,'key-a',100,60),
                (0,'bad x!',0,0.5),
                (5,42,1000000,1000),
                (1234567,'key-b',9999999999,31622400),
                (99,'',99.9,100),
                (100,'key-a',NULL,NULL),
                (-1,'bad',NULL,NULL),
                (-1,'key-a',100,60),
                (1.5,'key-a',100,60),
                ('100','key-a',100,60),
                (x'313030','key-a',100,60),
                (NULL,'key-a',100,60),
                (100,'key-a',NULL,60),
                (100,'key-a',100,NULL),
                (100,'key-a',100,0),
                (100,'key-a',100,31622401),
                (100,'key-a',-1,60),
                (100,'key-a','100',60),
                (100,'key-a',100,'60'),
                (100,'key-a',9e999,60),
                (100,'key-a',100,9e999)""", ()))
        # joined 3+3+2=8, 1+1+1=3 (zero cost/start,
        # sub-second), 1+7+4=12, 7+10+8=25 (366-day
        # boundary), 2+2+3=7. Lifetime/invalid never
        # classify key.
        r = self.fn(self.path)
        self.check_breadth(r, (21, 5, 2, 14), "key")
        code, payload, text = run_cli(
            "coordination", "--db", self.path, self.cmd)
        self.assertEqual(code, 0)
        self.assertEqual(payload["entries"], 21)
        self.assertTrue(payload["snapshot"])
        for value in ("key-a", "1234567"):
            self.assertNotIn(value, text)
    def test_collision(self):
        self.raw(
            (f"CREATE TABLE tool_ledger({self.cols})", ()),
            ("""INSERT INTO tool_ledger VALUES
                (100,'key-a',100,10),
                (1000,'bad x!',9.9,100),
                (10,'key-b',10,1000)""", ()))
        self.check_collision(self.fn(self.path), "key")
    def test_legacy(self):
        self.check_legacy(self.fn, "cost, key",
                          "(100,'key-a')", "key")
    def test_empty_missing(self):
        self.check_empty(self.fn, self.cols)
        self.check_missing_and_malformed(
            self.fn, self.cmd, "cost, window_start, window_seconds")


class LedgerDigestWindowStartWindowSeconds(Case):
    fn = staticmethod(
        coordination_ledger_digest_window_start_window_seconds_combined_length_breadth)
    cmd = "ledger-digest-window-start-window-seconds-combined-length-breadth-report"
    cols = "digest, tool, window_start, window_seconds"
    def test_breadth(self):
        self.raw(
            (f"CREATE TABLE tool_ledger({self.cols})", ()),
            ("""INSERT INTO tool_ledger VALUES
                ('d1','tool-a',100,60),
                ('','bad x!',0,0.5),
                ('digest-long',42,1000000,1000),
                ('abc','tool-b',9999999999,31622400),
                ('zzz','',99.9,100),
                ('dd','tool-a',NULL,NULL),
                (42,'bad',NULL,NULL),
                (42,'tool-a',100,60),
                (NULL,'tool-a',100,60),
                (x'6464','tool-a',100,60),
                (1.5,'tool-a',100,60),
                ('dd','tool-a',NULL,60),
                ('dd','tool-a',100,NULL),
                ('dd','tool-a',100,0),
                ('dd','tool-a',100,31622401),
                ('dd','tool-a',-1,60),
                ('dd','tool-a','100',60),
                ('dd','tool-a',100,'60'),
                ('dd','tool-a',9e999,60),
                ('dd','tool-a',100,9e999)""", ()))
        # joined 2+3+2=7, 0+1+1=2 (empty digest, zero
        # start, sub-second), 11+7+4=22, 3+10+8=21
        # (366-day boundary), 3+2+3=8. Lifetime/invalid
        # never classify tool.
        r = self.fn(self.path)
        self.check_breadth(r, (20, 5, 2, 13), "tool")
        code, payload, text = run_cli(
            "coordination", "--db", self.path, self.cmd)
        self.assertEqual(code, 0)
        self.assertEqual(payload["entries"], 20)
        self.assertTrue(payload["snapshot"])
        for value in ("digest-long", "tool-a"):
            self.assertNotIn(value, text)
    def test_collision(self):
        self.raw(
            (f"CREATE TABLE tool_ledger({self.cols})", ()),
            ("""INSERT INTO tool_ledger VALUES
                ('ddd','tool-a',100,10),
                ('dd','bad x!',99.9,1000),
                ('dddd','tool-b',9.9,100)""", ()))
        self.check_collision(self.fn(self.path), "tool")
    def test_legacy(self):
        self.check_legacy(self.fn, "digest, tool",
                          "('dd','tool-a')", "tool")
    def test_empty_missing(self):
        self.check_empty(self.fn, self.cols)
        self.check_missing_and_malformed(
            self.fn, self.cmd, "digest, window_start, window_seconds")

if __name__ == "__main__":
    unittest.main()
