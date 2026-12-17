"""Phase 77.1-77.3: triples + window-start combined-length breadth (continued)."""

import io, json, os, sqlite3, tempfile, unittest
from contextlib import redirect_stderr, redirect_stdout
from forgemind.cli import main
from forgemind.coordination import (
    CoordinationError,
    coordination_ledger_key_state_digest_window_start_combined_length_breadth,
    coordination_ledger_key_cost_digest_window_start_combined_length_breadth,
    coordination_ledger_tool_state_cost_window_start_combined_length_breadth)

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
    def check_breadth(self, r, totals, sec=None):
        self.assertEqual((r.entries, r.joined_entries, r.lifetime_entries,
                          r.invalid_entries), totals)
        self.assertEqual(r.joined_entries + r.lifetime_entries
                         + r.invalid_entries, r.entries)
        self.assertEqual((r.distinct_lengths, r.singleton_lengths,
                          r.multi_entry_lengths,
                          r.entries_in_multi_entry_lengths,
                          r.max_entries_per_length), (5, 5, 0, 0, 1))
        if sec:
            self.assertEqual((getattr(r, f"lengths_with_valid_{sec}"),
                              getattr(r, f"lengths_with_invalid_{sec}"),
                              getattr(r, f"lengths_with_multiple_{sec}_states")),
                             (2, 3, 0))
        self.assertFalse(r.legacy)
    def check_collision(self, r, sec=None):
        # Three different tuples, one sum bucket; fractional
        # window_seconds truncates (99.9 -> 2 digits, not 100).
        self.assertEqual((r.entries, r.joined_entries, r.lifetime_entries,
                          r.invalid_entries), (3, 3, 0, 0))
        self.assertEqual((r.distinct_lengths, r.singleton_lengths,
                          r.multi_entry_lengths,
                          r.entries_in_multi_entry_lengths,
                          r.max_entries_per_length), (1, 0, 1, 3, 3))
        if sec:
            self.assertEqual((getattr(r, f"lengths_with_valid_{sec}"),
                              getattr(r, f"lengths_with_invalid_{sec}"),
                              getattr(r, f"lengths_with_multiple_{sec}_states")),
                             (1, 1, 1))
    def check_legacy(self, fn, cols, good_row, sec=None):
        self.raw((f"CREATE TABLE tool_ledger({cols})", ()),
                 (f"INSERT INTO tool_ledger VALUES {good_row}", ()),
                 (f"INSERT INTO tool_ledger VALUES "
                  f"({','.join(['42'] * len(cols.split(', ')))})", ()))
        r = fn(self.path)
        self.assertTrue(r.legacy)
        self.assertEqual((r.entries, r.joined_entries, r.lifetime_entries,
                          r.invalid_entries), (2, 0, 2, 0))
        self.assertEqual(r.distinct_lengths, 0)
        if sec:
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



# Invalid-window tail: one-NULL x2, zero seconds, 366d+1s,
# negative/text/infinite start, text/infinite seconds (9 rows).
def window_tail(prefix):
    rows=[f"({prefix},NULL,60)",f"({prefix},100,NULL)",
          f"({prefix},100,0)",f"({prefix},100,31622401)",
          f"({prefix},-1,60)",f"({prefix},'100',60)",
          f"({prefix},100,'60')",f"({prefix},9e999,60)",
          f"({prefix},100,9e999)"]
    return ",\n                ".join(rows)


# Triple invalid: 4 per grouped column x3 = 12 + 9 window tail
# = 21 invalid, 2 lifetime, 5 joined, 28 total.

class LedgerKeyStateDigestWindowStart(Case):
    fn = staticmethod(coordination_ledger_key_state_digest_window_start_combined_length_breadth)
    cmd = "ledger-key-state-digest-window-start-combined-length-breadth-report"
    cols = "key, state, digest, tool, window_start, window_seconds"
    def test_breadth(self):
        self.raw((f"CREATE TABLE tool_ledger({self.cols})", ()),
            (f"""INSERT INTO tool_ledger VALUES
                ('key-a','reserved','ddd','tool-a',100,60),
                ('k','','','bad x!',0,0.5),
                ('key-longer','bogus','dddd','',1000000,1000),
                ('kb','s-very-long','dddd','tb',9999999999,31622400),
                ('key-c','zz','dd',42,99.9,100),
                ('key-a','reserved','ddd','tool-a',NULL,NULL),
                (42,42,42,42,NULL,NULL),
                ('bad x!','reserved','ddd','tool-a',100,60),
                ('','reserved','ddd','tool-a',100,60),
                (42,'reserved','ddd','tool-a',100,60),
                (NULL,'reserved','ddd','tool-a',100,60),
                ('key-a',42,'ddd','tool-a',100,60),
                ('key-a',NULL,'ddd','tool-a',100,60),
                ('key-a',x'7374617465','ddd','tool-a',100,60),
                ('key-a',1.5,'ddd','tool-a',100,60),
                ('key-a','reserved',42,'tool-a',100,60),
                ('key-a','reserved',NULL,'tool-a',100,60),
                ('key-a','reserved',x'646464','tool-a',100,60),
                ('key-a','reserved',1.5,'tool-a',100,60),
                {window_tail("'key-a','reserved','ddd','tool-a'")}""", ()))
        # Empty/non-writer state and empty/non-hex digest join
        # (shape); tool secondary writers' id rule, joined only.
        r = self.fn(self.path)
        self.check_breadth(r, (28, 5, 2, 21), "tool")
        self.check_cli(self.cmd, 28, ("key-a", "s-very-long", "dddd"))
    def test_collision(self):
        self.raw((f"CREATE TABLE tool_ledger({self.cols})", ()),
            ("""INSERT INTO tool_ledger VALUES
                ('key-a','reserved','dd','tool-a',10,60),
                ('key-b','unknownx','dd','bad x!',99.9,60),
                ('key-ccc','unknow','dd','tool-c',10,60)""", ()))
        self.check_collision(self.fn(self.path), "tool")
    def test_seconds_length_excluded(self):
        self.raw((f"CREATE TABLE tool_ledger({self.cols})", ()),
            ("""INSERT INTO tool_ledger VALUES
                ('key-a','reserved','ddd','tool-a',100,60),
                ('key-a','reserved','ddd','tool-a',100,100000)""", ()))
        r = self.fn(self.path)
        self.assertEqual((r.joined_entries, r.distinct_lengths,
                          r.max_entries_per_length), (2, 1, 2))
    def test_legacy(self):
        self.check_legacy(self.fn, "key, state, digest, tool", "('key-a','reserved','ddd','tool-a')", "tool")
    def test_empty_missing(self):
        self.check_empty(self.fn, self.cols)
        self.check_missing_and_malformed(self.fn, self.cmd, "key, state, window_start, window_seconds")

class LedgerKeyCostDigestWindowStart(Case):
    fn = staticmethod(coordination_ledger_key_cost_digest_window_start_combined_length_breadth)
    cmd = "ledger-key-cost-digest-window-start-combined-length-breadth-report"
    cols = "key, cost, digest, tool, window_start, window_seconds"
    def test_breadth(self):
        self.raw((f"CREATE TABLE tool_ledger({self.cols})", ()),
            (f"""INSERT INTO tool_ledger VALUES
                ('key-a',100,'ddd','tool-a',100,60),
                ('k',0,'','bad x!',0,0.5),
                ('key-longer',1234567,'dddd','',1000000,1000),
                ('kb',9,'dddd','tb',9999999999,31622400),
                ('key-c',55,'zz',42,99.9,100),
                ('key-a',100,'ddd','tool-a',NULL,NULL),
                (42,'x',42,42,NULL,NULL),
                ('bad x!',100,'ddd','tool-a',100,60),
                ('',100,'ddd','tool-a',100,60),
                (42,100,'ddd','tool-a',100,60),
                (NULL,100,'ddd','tool-a',100,60),
                ('key-a',-1,'ddd','tool-a',100,60),
                ('key-a',1.5,'ddd','tool-a',100,60),
                ('key-a','100','ddd','tool-a',100,60),
                ('key-a',NULL,'ddd','tool-a',100,60),
                ('key-a',100,42,'tool-a',100,60),
                ('key-a',100,NULL,'tool-a',100,60),
                ('key-a',100,x'646464','tool-a',100,60),
                ('key-a',100,1.5,'tool-a',100,60),
                {window_tail("'key-a',100,'ddd','tool-a'")}""", ()))
        # Empty/non-hex digest joins (shape); tool secondary
        # writers' id rule, joined only.
        r = self.fn(self.path)
        self.check_breadth(r, (28, 5, 2, 21), "tool")
        self.check_cli(self.cmd, 28, ("key-a", "1234567", "dddd"))
    def test_collision(self):
        self.raw((f"CREATE TABLE tool_ledger({self.cols})", ()),
            ("""INSERT INTO tool_ledger VALUES
                ('key-a',100,'dd','tool-a',10,60),
                ('key-b',10,'ddd','bad x!',99.9,60),
                ('key-ccc',1,'dd','tool-c',10,60)""", ()))
        self.check_collision(self.fn(self.path), "tool")
    def test_seconds_length_excluded(self):
        self.raw((f"CREATE TABLE tool_ledger({self.cols})", ()),
            ("""INSERT INTO tool_ledger VALUES
                ('key-a',100,'ddd','tool-a',100,60),
                ('key-a',100,'ddd','tool-a',100,100000)""", ()))
        r = self.fn(self.path)
        self.assertEqual((r.joined_entries, r.distinct_lengths,
                          r.max_entries_per_length), (2, 1, 2))
    def test_legacy(self):
        self.check_legacy(self.fn, "key, cost, digest, tool", "('key-a',100,'ddd','tool-a')", "tool")
    def test_empty_missing(self):
        self.check_empty(self.fn, self.cols)
        self.check_missing_and_malformed(self.fn, self.cmd, "key, cost, window_start, window_seconds")

class LedgerToolStateCostWindowStart(Case):
    fn = staticmethod(coordination_ledger_tool_state_cost_window_start_combined_length_breadth)
    cmd = "ledger-tool-state-cost-window-start-combined-length-breadth-report"
    cols = "tool, state, cost, key, window_start, window_seconds"
    def test_breadth(self):
        self.raw((f"CREATE TABLE tool_ledger({self.cols})", ()),
            (f"""INSERT INTO tool_ledger VALUES
                ('tool-a','reserved',100,'key-a',100,60),
                ('t','',0,'bad x!',0,0.5),
                ('tool-longer','bogus',1234567,'',1000000,1000),
                ('tb','s-very-long',9,'kb',9999999999,31622400),
                ('tool-c','zz',55,42,99.9,100),
                ('tool-a','reserved',100,'key-a',NULL,NULL),
                (42,42,'x',42,NULL,NULL),
                ('bad x!','reserved',100,'key-a',100,60),
                ('','reserved',100,'key-a',100,60),
                (42,'reserved',100,'key-a',100,60),
                (NULL,'reserved',100,'key-a',100,60),
                ('tool-a',42,100,'key-a',100,60),
                ('tool-a',NULL,100,'key-a',100,60),
                ('tool-a',x'7374617465',100,'key-a',100,60),
                ('tool-a',1.5,100,'key-a',100,60),
                ('tool-a','reserved',-1,'key-a',100,60),
                ('tool-a','reserved',1.5,'key-a',100,60),
                ('tool-a','reserved','100','key-a',100,60),
                ('tool-a','reserved',NULL,'key-a',100,60),
                {window_tail("'tool-a','reserved',100,'key-a'")}""", ()))
        # Empty/non-writer state joins (shape); key secondary
        # writers' id rule, joined only.
        r = self.fn(self.path)
        self.check_breadth(r, (28, 5, 2, 21), "key")
        self.check_cli(self.cmd, 28, ("tool-a", "s-very-long", "1234567"))
    def test_collision(self):
        self.raw((f"CREATE TABLE tool_ledger({self.cols})", ()),
            ("""INSERT INTO tool_ledger VALUES
                ('tool-a','reserved',100,'key-a',10,60),
                ('tool-b','unknownx',100,'bad x!',99.9,60),
                ('tool-ccc','unknow',100,'key-c',10,60)""", ()))
        self.check_collision(self.fn(self.path), "key")
    def test_seconds_length_excluded(self):
        self.raw((f"CREATE TABLE tool_ledger({self.cols})", ()),
            ("""INSERT INTO tool_ledger VALUES
                ('tool-a','reserved',100,'key-a',100,60),
                ('tool-a','reserved',100,'key-a',100,100000)""", ()))
        r = self.fn(self.path)
        self.assertEqual((r.joined_entries, r.distinct_lengths,
                          r.max_entries_per_length), (2, 1, 2))
    def test_legacy(self):
        self.check_legacy(self.fn, "tool, state, cost, key", "('tool-a','reserved',100,'key-a')", "key")
    def test_empty_missing(self):
        self.check_empty(self.fn, self.cols)
        self.check_missing_and_malformed(self.fn, self.cmd, "tool, state, window_start, window_seconds")

if __name__ == "__main__":
    unittest.main()
