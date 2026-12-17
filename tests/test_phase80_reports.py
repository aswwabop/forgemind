"""Phase 80.1-80.3: key+tool triples + window-seconds combined-length breadth."""

import io, json, os, sqlite3, tempfile, unittest
from contextlib import redirect_stderr, redirect_stdout
from forgemind.cli import main
from forgemind.coordination import (
    CoordinationError,
    coordination_ledger_key_tool_state_window_seconds_combined_length_breadth,
    coordination_ledger_key_tool_cost_window_seconds_combined_length_breadth,
    coordination_ledger_key_tool_digest_window_seconds_combined_length_breadth)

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

class LedgerKeyToolStateWindowSeconds(Case):
    fn = staticmethod(coordination_ledger_key_tool_state_window_seconds_combined_length_breadth)
    cmd = "ledger-key-tool-state-window-seconds-combined-length-breadth-report"
    cols = "key, tool, state, cost, window_start, window_seconds"
    def test_breadth(self):
        self.raw((f"CREATE TABLE tool_ledger({self.cols})", ()),
            (f"""INSERT INTO tool_ledger VALUES
                ('key-a','tool-a','reserved',100,100,60),
                ('k','t','','x',0,0.5),
                ('key-longer','tool-longer','bogus',NULL,1000000,1000),
                ('kb','tb','s-very-long',9,9999999999,31622400),
                ('key-c','tool-c','zz',1.5,99.9,100),
                ('key-a','tool-a','reserved',100,NULL,NULL),
                (42,42,42,'x',NULL,NULL),
                ('bad x!','tool-a','reserved',100,100,60),
                ('','tool-a','reserved',100,100,60),
                (42,'tool-a','reserved',100,100,60),
                (NULL,'tool-a','reserved',100,100,60),
                ('key-a','bad x!','reserved',100,100,60),
                ('key-a','','reserved',100,100,60),
                ('key-a',42,'reserved',100,100,60),
                ('key-a',NULL,'reserved',100,100,60),
                ('key-a','tool-a',42,100,100,60),
                ('key-a','tool-a',NULL,100,100,60),
                ('key-a','tool-a',x'7374617465',100,100,60),
                ('key-a','tool-a',1.5,100,100,60),
                {window_tail("'key-a','tool-a','reserved',100")}""", ()))
        # Empty/non-writer state joins (shape); cost secondary
        # integer-storage >=0, joined only.
        r = self.fn(self.path)
        self.check_breadth(r, (28, 5, 2, 21), "cost")
        self.check_cli(self.cmd, 28, ("key-a", "tool-longer", "s-very-long"))
    def test_collision(self):
        self.raw((f"CREATE TABLE tool_ledger({self.cols})", ()),
            ("""INSERT INTO tool_ledger VALUES
                ('key-a','tool-a','reserved',100,10,60),
                ('key-b','tool-bbb','unknow',-1,10,99.9),
                ('key-ccc','tool-c','unknow',5,10,60)""", ()))
        self.check_collision(self.fn(self.path), "cost")
    def test_start_length_excluded(self):
        self.raw((f"CREATE TABLE tool_ledger({self.cols})", ()),
            ("""INSERT INTO tool_ledger VALUES
                ('key-a','tool-a','reserved',100,100,60),
                ('key-a','tool-a','reserved',100,1000000,60)""", ()))
        r = self.fn(self.path)
        self.assertEqual((r.joined_entries, r.distinct_lengths,
                          r.max_entries_per_length), (2, 1, 2))
    def test_legacy(self):
        self.check_legacy(self.fn, "key, tool, state, cost", "('key-a','tool-a','reserved',100)", "cost")
    def test_empty_missing(self):
        self.check_empty(self.fn, self.cols)
        self.check_missing_and_malformed(self.fn, self.cmd, "key, tool, window_start, window_seconds")

class LedgerKeyToolCostWindowSeconds(Case):
    fn = staticmethod(coordination_ledger_key_tool_cost_window_seconds_combined_length_breadth)
    cmd = "ledger-key-tool-cost-window-seconds-combined-length-breadth-report"
    cols = "key, tool, cost, state, window_start, window_seconds"
    def test_breadth(self):
        self.raw((f"CREATE TABLE tool_ledger({self.cols})", ()),
            (f"""INSERT INTO tool_ledger VALUES
                ('key-a','tool-a',100,'reserved',100,60),
                ('k','t',0,'',0,0.5),
                ('key-longer','tool-longer',1234567,'bogus',1000000,1000),
                ('kb','tb',9,'unknown',9999999999,31622400),
                ('key-c','tool-c',555,42,99.9,100),
                ('key-a','tool-a',100,'reserved',NULL,NULL),
                (42,42,'x',42,NULL,NULL),
                ('bad x!','tool-a',100,'reserved',100,60),
                ('','tool-a',100,'reserved',100,60),
                (42,'tool-a',100,'reserved',100,60),
                (NULL,'tool-a',100,'reserved',100,60),
                ('key-a','bad x!',100,'reserved',100,60),
                ('key-a','',100,'reserved',100,60),
                ('key-a',42,100,'reserved',100,60),
                ('key-a',NULL,100,'reserved',100,60),
                ('key-a','tool-a',-1,'reserved',100,60),
                ('key-a','tool-a',1.5,'reserved',100,60),
                ('key-a','tool-a','100','reserved',100,60),
                ('key-a','tool-a',NULL,'reserved',100,60),
                {window_tail("'key-a','tool-a',100,'reserved'")}""", ()))
        r = self.fn(self.path)
        self.check_breadth(r, (28, 5, 2, 21), "state")
        self.check_cli(self.cmd, 28, ("key-a", "tool-longer", "1234567"))
    def test_collision(self):
        self.raw((f"CREATE TABLE tool_ledger({self.cols})", ()),
            ("""INSERT INTO tool_ledger VALUES
                ('key-a','tool-a',100,'reserved',10,60),
                ('key-b','tool-bb',10,'bogus',10,99.9),
                ('key-ccc','tool-c',1,'settled',10,60)""", ()))
        self.check_collision(self.fn(self.path), "state")
    def test_start_length_excluded(self):
        self.raw((f"CREATE TABLE tool_ledger({self.cols})", ()),
            ("""INSERT INTO tool_ledger VALUES
                ('key-a','tool-a',100,'reserved',100,60),
                ('key-a','tool-a',100,'reserved',1000000,60)""", ()))
        r = self.fn(self.path)
        self.assertEqual((r.joined_entries, r.distinct_lengths,
                          r.max_entries_per_length), (2, 1, 2))
    def test_legacy(self):
        self.check_legacy(self.fn, "key, tool, cost, state", "('key-a','tool-a',100,'reserved')", "state")
    def test_empty_missing(self):
        self.check_empty(self.fn, self.cols)
        self.check_missing_and_malformed(self.fn, self.cmd, "key, tool, window_start, window_seconds")

class LedgerKeyToolDigestWindowSeconds(Case):
    fn = staticmethod(coordination_ledger_key_tool_digest_window_seconds_combined_length_breadth)
    cmd = "ledger-key-tool-digest-window-seconds-combined-length-breadth-report"
    cols = "key, tool, digest, state, window_start, window_seconds"
    def test_breadth(self):
        self.raw((f"CREATE TABLE tool_ledger({self.cols})", ()),
            (f"""INSERT INTO tool_ledger VALUES
                ('key-a','tool-a','ddd','reserved',100,60),
                ('k','t','','',0,0.5),
                ('key-longer','tool-longer','dddd','bogus',1000000,1000),
                ('kb','tb','ddddd','unknown',9999999999,31622400),
                ('key-c','tool-c','zzzz',42,99.9,100),
                ('key-a','tool-a','ddd','reserved',NULL,NULL),
                (42,42,42,42,NULL,NULL),
                ('bad x!','tool-a','ddd','reserved',100,60),
                ('','tool-a','ddd','reserved',100,60),
                (42,'tool-a','ddd','reserved',100,60),
                (NULL,'tool-a','ddd','reserved',100,60),
                ('key-a','bad x!','ddd','reserved',100,60),
                ('key-a','','ddd','reserved',100,60),
                ('key-a',42,'ddd','reserved',100,60),
                ('key-a',NULL,'ddd','reserved',100,60),
                ('key-a','tool-a',42,'reserved',100,60),
                ('key-a','tool-a',NULL,'reserved',100,60),
                ('key-a','tool-a',x'646464','reserved',100,60),
                ('key-a','tool-a',1.5,'reserved',100,60),
                {window_tail("'key-a','tool-a','ddd','reserved'")}""", ()))
        r = self.fn(self.path)
        self.check_breadth(r, (28, 5, 2, 21), "state")
        self.check_cli(self.cmd, 28, ("key-a", "tool-longer", "ddddd"))
    def test_collision(self):
        self.raw((f"CREATE TABLE tool_ledger({self.cols})", ()),
            ("""INSERT INTO tool_ledger VALUES
                ('key-a','tool-a','dd','reserved',10,60),
                ('key-b','tool-bb','d','bogus',10,99.9),
                ('key-ccc','tool-c','','settled',10,60)""", ()))
        self.check_collision(self.fn(self.path), "state")
    def test_start_length_excluded(self):
        self.raw((f"CREATE TABLE tool_ledger({self.cols})", ()),
            ("""INSERT INTO tool_ledger VALUES
                ('key-a','tool-a','ddd','reserved',100,60),
                ('key-a','tool-a','ddd','reserved',1000000,60)""", ()))
        r = self.fn(self.path)
        self.assertEqual((r.joined_entries, r.distinct_lengths,
                          r.max_entries_per_length), (2, 1, 2))
    def test_legacy(self):
        self.check_legacy(self.fn, "key, tool, digest, state", "('key-a','tool-a','ddd','reserved')", "state")
    def test_empty_missing(self):
        self.check_empty(self.fn, self.cols)
        self.check_missing_and_malformed(self.fn, self.cmd, "key, tool, window_start, window_seconds")

if __name__ == "__main__":
    unittest.main()
