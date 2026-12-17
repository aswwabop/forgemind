"""Phase 82.1-82.3: final window-seconds triple + non-window triples."""
import io, json, os, sqlite3, tempfile, unittest
from contextlib import redirect_stderr, redirect_stdout
from forgemind.cli import main
from forgemind.coordination import (
    CoordinationError,
    coordination_ledger_state_cost_digest_window_seconds_combined_length_breadth as f1,
    coordination_ledger_key_tool_state_combined_length_breadth as f2,
    coordination_ledger_key_tool_cost_combined_length_breadth as f3)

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
    def raw(self, *stmts, path=None):
        conn = sqlite3.connect(path or self.path)
        for sql in stmts: conn.execute(sql)
        conn.commit(); conn.close()
    def missing_malformed(self, fn, cmd, partial):
        missing = os.path.join(self.tmp.name, "nope.db")
        with self.assertRaises(CoordinationError) as c: fn(missing)
        self.assertEqual(c.exception.code, "coordination_db_missing")
        self.assertFalse(os.path.exists(missing))
        self.assertEqual(run_cli("coordination", "--db", missing, cmd)[0], 2)
        garbage = os.path.join(self.tmp.name, "g.db")
        with open(garbage, "wb") as fh: fh.write(b"not sqlite" * 16)
        with self.assertRaises(CoordinationError) as c: fn(garbage)
        self.assertEqual(c.exception.code, "coordination_db_unavailable")
        partial_path = os.path.join(self.tmp.name, "p.db")
        self.raw(f"CREATE TABLE tool_ledger({partial})", path=partial_path)
        with self.assertRaises(CoordinationError) as c: fn(partial_path)
        self.assertEqual(c.exception.code, "coordination_db_unavailable")
        self.assertEqual(run_cli("coordination", "--db", partial_path, cmd)[0], 2)
    def empty(self, fn, cols):
        self.raw("CREATE TABLE unrelated(x)")
        self.assertTrue(all(v in (0, False) for v in vars(fn(self.path)).values()))
        self.raw(f"CREATE TABLE tool_ledger({cols})")
        self.assertTrue(all(v in (0, False) for v in vars(fn(self.path)).values()))
    def cli(self, cmd, entries, forbidden):
        code, payload, text = run_cli("coordination", "--db", self.path, cmd)
        self.assertEqual(code, 0); self.assertEqual(payload["entries"], entries)
        self.assertTrue(payload["snapshot"])
        for v in forbidden: self.assertNotIn(v, text)

class StateCostDigestWindowSeconds(Case):
    cmd = "ledger-state-cost-digest-window-seconds-combined-length-breadth-report"
    cols = "state, cost, digest, tool, window_start, window_seconds"
    def test_breadth_collision_excluded_start(self):
        # sums: 8+3+3+2=16, 0+1+0+1=2, 5+7+2+4=18, 11+1+1+8=21, 2+2+4+3=11 distinct
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", """INSERT INTO tool_ledger VALUES
            ('reserved',100,'abc','tool-a',100,60),
            ('',0,'','bad x!',0,0.5),
            ('bogus',1234567,'zz','',1000000,1000),
            ('s-very-long',9,'d','tb',9999999999,31622400),
            ('zz',55,'wxyz',42,99.9,100),
            ('reserved',100,'abc','tool-a',NULL,NULL),
            (42,'x',42,42,NULL,NULL)""")
        r = f1(self.path)
        self.assertEqual((r.entries, r.joined_entries, r.lifetime_entries, r.invalid_entries), (7, 5, 2, 0))
        self.assertEqual((r.distinct_lengths, r.singleton_lengths, r.multi_entry_lengths, r.max_entries_per_length), (5, 5, 0, 1))
        self.assertEqual((r.lengths_with_valid_tool, r.lengths_with_invalid_tool, r.lengths_with_multiple_tool_states), (2, 3, 0))
        self.assertFalse(r.legacy)
        self.cli(self.cmd, 7, ["reserved", "tool-a", "abc"])
    def test_collision_fractional_and_start_length_excluded(self):
        # same tuple, ws 99.9 truncates 2 digits; starts 1 vs 10 digits collide
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", """INSERT INTO tool_ledger VALUES
            ('reserved',100,'abc','tool-a',1,99.9),
            ('reserved',100,'abc','bad x!',9999999999,60),
            ('reserved',100,'abc','tool-b',100,99)""")
        r = f1(self.path)
        self.assertEqual((r.entries, r.joined_entries, r.distinct_lengths, r.multi_entry_lengths,
                          r.entries_in_multi_entry_lengths, r.max_entries_per_length), (3, 3, 1, 1, 3, 3))
        self.assertEqual((r.lengths_with_valid_tool, r.lengths_with_invalid_tool, r.lengths_with_multiple_tool_states), (1, 1, 1))
    def test_invalid_and_window_tail(self):
        rows = ["(42,100,'abc','tool-a',100,60)", "(NULL,100,'abc','tool-a',100,60)",
                "(x'00',100,'abc','tool-a',100,60)", "(1.5,100,'abc','tool-a',100,60)",
                "('reserved',-1,'abc','tool-a',100,60)", "('reserved','100','abc','tool-a',100,60)",
                "('reserved',1.5,'abc','tool-a',100,60)", "('reserved',NULL,'abc','tool-a',100,60)",
                "('reserved',100,42,'tool-a',100,60)", "('reserved',100,NULL,'tool-a',100,60)",
                "('reserved',100,x'00','tool-a',100,60)", "('reserved',100,1.5,'tool-a',100,60)"]
        tail = [f"('reserved',100,'abc','tool-a',{a},{b})" for a, b in
                [("NULL", "60"), ("100", "NULL"), ("100", "0"), ("100", "31622401"),
                 ("-1", "60"), ("'100'", "60"), ("100", "'60'"), ("9e999", "60"), ("100", "9e999")]]
        self.raw(f"CREATE TABLE tool_ledger({self.cols})",
                 "INSERT INTO tool_ledger VALUES " + ",".join(rows + tail))
        r = f1(self.path)
        self.assertEqual((r.entries, r.joined_entries, r.lifetime_entries, r.invalid_entries), (21, 0, 0, 21))
        self.assertEqual(r.lengths_with_valid_tool, 0)
    def test_legacy_empty_missing(self):
        self.raw("CREATE TABLE tool_ledger(state, cost, digest, tool)",
                 "INSERT INTO tool_ledger VALUES ('reserved',100,'abc','tool-a'),(42,42,42,42)")
        r = f1(self.path)
        self.assertTrue(r.legacy)
        self.assertEqual((r.entries, r.joined_entries, r.lifetime_entries, r.invalid_entries), (2, 0, 2, 0))
        self.missing_malformed(f1, self.cmd, "state, cost")
    def test_empty(self): self.empty(f1, self.cols)

class KeyToolState(Case):
    cmd = "ledger-key-tool-state-combined-length-breadth-report"
    cols = "key, tool, state, cost"
    def test_breadth_collision_secondary(self):
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", """INSERT INTO tool_ledger VALUES
            ('key-a','tool-a','reserved',100),
            ('k','t','',0),
            ('key-longer','tool-longer','bogus',-1),
            ('kb','tb','s-very-long','x'),
            ('key-c','tool-c','zz',NULL)""")
        r = f2(self.path)
        self.assertEqual((r.entries, r.joined_entries, r.invalid_entries), (5, 5, 0))
        self.assertEqual((r.distinct_lengths, r.singleton_lengths), (5, 5))
        self.assertEqual((r.lengths_with_valid_cost, r.lengths_with_invalid_cost, r.lengths_with_multiple_cost_states), (2, 3, 0))
        self.cli(self.cmd, 5, ["key-a", "tool-a", "reserved"])
    def test_collision_overlap(self):
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", """INSERT INTO tool_ledger VALUES
            ('key-a','tool-a','reserved',100),
            ('key-aa','tool-','reserved',-1),
            ('key-','tool-aa','reserved',0)""")
        r = f2(self.path)
        self.assertEqual((r.distinct_lengths, r.multi_entry_lengths, r.max_entries_per_length), (1, 1, 3))
        self.assertEqual((r.lengths_with_valid_cost, r.lengths_with_invalid_cost, r.lengths_with_multiple_cost_states), (1, 1, 1))
    def test_invalid_strict(self):
        rows = ["('bad x!','tool-a','reserved',100)", "('','tool-a','reserved',100)",
                "(42,'tool-a','reserved',100)", "(NULL,'tool-a','reserved',100)",
                "('key-a','bad x!','reserved',100)", "('key-a','', 'reserved',100)",
                "('key-a',42,'reserved',100)", "('key-a',NULL,'reserved',100)",
                "('key-a','tool-a',42,100)", "('key-a','tool-a',NULL,100)",
                "('key-a','tool-a',x'00',100)", "('key-a','tool-a',1.5,100)"]
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", "INSERT INTO tool_ledger VALUES " + ",".join(rows))
        r = f2(self.path)
        self.assertEqual((r.entries, r.joined_entries, r.invalid_entries), (12, 0, 12))
        self.assertEqual(r.lengths_with_valid_cost, 0)
        self.missing_malformed(f2, self.cmd, "key, tool")
    def test_empty(self): self.empty(f2, self.cols)

class KeyToolCost(Case):
    cmd = "ledger-key-tool-cost-combined-length-breadth-report"
    cols = "key, tool, cost, state"
    def test_breadth_collision_secondary(self):
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", """INSERT INTO tool_ledger VALUES
            ('key-a','tool-a',100,'reserved'),
            ('k','t',0,'bogus'),
            ('key-longer','tool-longer',1234567,42),
            ('kb','tb',9,'settled'),
            ('key-c','tool-c',55,'')""")
        r = f3(self.path)
        self.assertEqual((r.entries, r.joined_entries, r.invalid_entries), (5, 5, 0))
        self.assertEqual((r.distinct_lengths, r.singleton_lengths), (5, 5))
        self.assertEqual((r.lengths_with_known_state, r.lengths_with_other_text_state,
                          r.lengths_with_non_text_state, r.lengths_with_multiple_state_states), (2, 2, 1, 0))
        self.cli(self.cmd, 5, ["key-a", "tool-a", "reserved"])
    def test_collision_overlap(self):
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", """INSERT INTO tool_ledger VALUES
            ('key-a','tool-a',100,'reserved'),
            ('key-aa','tool-',100,'bogus'),
            ('key-','tool-aa',100,42)""")
        r = f3(self.path)
        self.assertEqual((r.distinct_lengths, r.multi_entry_lengths, r.max_entries_per_length), (1, 1, 3))
        self.assertEqual((r.lengths_with_known_state, r.lengths_with_other_text_state,
                          r.lengths_with_non_text_state, r.lengths_with_multiple_state_states), (1, 1, 1, 1))
    def test_invalid_strict(self):
        rows = ["('bad x!','tool-a',100,'reserved')", "('','tool-a',100,'reserved')",
                "(42,'tool-a',100,'reserved')", "(NULL,'tool-a',100,'reserved')",
                "('key-a','bad x!',100,'reserved')", "('key-a','',100,'reserved')",
                "('key-a',42,100,'reserved')", "('key-a',NULL,100,'reserved')",
                "('key-a','tool-a',-1,'reserved')", "('key-a','tool-a','100','reserved')",
                "('key-a','tool-a',1.5,'reserved')", "('key-a','tool-a',NULL,'reserved')"]
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", "INSERT INTO tool_ledger VALUES " + ",".join(rows))
        r = f3(self.path)
        self.assertEqual((r.entries, r.joined_entries, r.invalid_entries), (12, 0, 12))
        self.assertEqual(r.lengths_with_known_state, 0)
        self.missing_malformed(f3, self.cmd, "key, tool")
    def test_empty(self): self.empty(f3, self.cols)

if __name__ == "__main__":
    unittest.main()
