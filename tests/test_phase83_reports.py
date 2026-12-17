"""Phase 83.1-83.3: non-window triples key+tool+digest, key+state+cost, key+state+digest."""
import io, json, os, sqlite3, tempfile, unittest
from contextlib import redirect_stderr, redirect_stdout
from forgemind.cli import main
from forgemind.coordination import (
    CoordinationError,
    coordination_ledger_key_tool_digest_combined_length_breadth as f1,
    coordination_ledger_key_state_cost_combined_length_breadth as f2,
    coordination_ledger_key_state_digest_combined_length_breadth as f3)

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

class KeyToolDigest(Case):
    cmd = "ledger-key-tool-digest-combined-length-breadth-report"
    cols = "key, tool, digest, cost"
    def test_breadth_collision_secondary(self):
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", """INSERT INTO tool_ledger VALUES
            ('key-a','tool-a','abc',100),
            ('k','t','',0),
            ('key-longer','tool-longer','zz',-1),
            ('kb','tb','s-very-long','x'),
            ('key-c','tool-c','wxyzz',NULL)""")
        r = f1(self.path)
        self.assertEqual((r.entries, r.joined_entries, r.invalid_entries), (5, 5, 0))
        self.assertEqual((r.distinct_lengths, r.singleton_lengths), (5, 5))
        self.assertEqual((r.lengths_with_valid_cost, r.lengths_with_invalid_cost, r.lengths_with_multiple_cost_states), (2, 3, 0))
        self.cli(self.cmd, 5, ["key-a", "tool-a", "abc"])
    def test_collision_overlap(self):
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", """INSERT INTO tool_ledger VALUES
            ('key-a','tool-a','abc',100),
            ('key-aa','tool-','abc',-1),
            ('key-','tool-aa','abc',0)""")
        r = f1(self.path)
        self.assertEqual((r.distinct_lengths, r.multi_entry_lengths, r.max_entries_per_length), (1, 1, 3))
        self.assertEqual((r.lengths_with_valid_cost, r.lengths_with_invalid_cost, r.lengths_with_multiple_cost_states), (1, 1, 1))
    def test_invalid_strict(self):
        rows = ["('bad x!','tool-a','abc',100)", "('','tool-a','abc',100)",
                "(42,'tool-a','abc',100)", "(NULL,'tool-a','abc',100)",
                "('key-a','bad x!','abc',100)", "('key-a','','abc',100)",
                "('key-a',42,'abc',100)", "('key-a',NULL,'abc',100)",
                "('key-a','tool-a',42,100)", "('key-a','tool-a',NULL,100)",
                "('key-a','tool-a',x'00',100)", "('key-a','tool-a',1.5,100)"]
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", "INSERT INTO tool_ledger VALUES " + ",".join(rows))
        r = f1(self.path)
        self.assertEqual((r.entries, r.joined_entries, r.invalid_entries), (12, 0, 12))
        self.assertEqual(r.lengths_with_valid_cost, 0)
        self.missing_malformed(f1, self.cmd, "key, tool")
    def test_empty(self): self.empty(f1, self.cols)

class KeyStateCost(Case):
    cmd = "ledger-key-state-cost-combined-length-breadth-report"
    cols = "key, state, cost, tool"
    def test_breadth_collision_secondary(self):
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", """INSERT INTO tool_ledger VALUES
            ('key-a','reserved',100,'tool-a'),
            ('k','',0,''),
            ('key-longer','bogus',1234567,'bad x!'),
            ('kb','s-very-long',9,'tb'),
            ('key-c','zz',55,42)""")
        r = f2(self.path)
        self.assertEqual((r.entries, r.joined_entries, r.invalid_entries), (5, 5, 0))
        self.assertEqual((r.distinct_lengths, r.singleton_lengths), (5, 5))
        self.assertEqual((r.lengths_with_valid_tool, r.lengths_with_invalid_tool, r.lengths_with_multiple_tool_states), (2, 3, 0))
        self.cli(self.cmd, 5, ["key-a", "tool-a", "reserved"])
    def test_collision_overlap(self):
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", """INSERT INTO tool_ledger VALUES
            ('key-a','reserved',100,'tool-a'),
            ('key-aa','reserved',99,'bad x!'),
            ('key-','reserved',1000,'tb')""")
        r = f2(self.path)
        self.assertEqual((r.distinct_lengths, r.multi_entry_lengths, r.max_entries_per_length), (1, 1, 3))
        self.assertEqual((r.lengths_with_valid_tool, r.lengths_with_invalid_tool, r.lengths_with_multiple_tool_states), (1, 1, 1))
    def test_invalid_strict(self):
        rows = ["('bad x!','reserved',100,'tool-a')", "('','reserved',100,'tool-a')",
                "(42,'reserved',100,'tool-a')", "(NULL,'reserved',100,'tool-a')",
                "('key-a',42,100,'tool-a')", "('key-a',NULL,100,'tool-a')",
                "('key-a',x'00',100,'tool-a')", "('key-a',1.5,100,'tool-a')",
                "('key-a','reserved',-1,'tool-a')", "('key-a','reserved','100','tool-a')",
                "('key-a','reserved',1.5,'tool-a')", "('key-a','reserved',NULL,'tool-a')"]
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", "INSERT INTO tool_ledger VALUES " + ",".join(rows))
        r = f2(self.path)
        self.assertEqual((r.entries, r.joined_entries, r.invalid_entries), (12, 0, 12))
        self.assertEqual(r.lengths_with_valid_tool, 0)
        self.missing_malformed(f2, self.cmd, "key, state")
    def test_empty(self): self.empty(f2, self.cols)

class KeyStateDigest(Case):
    cmd = "ledger-key-state-digest-combined-length-breadth-report"
    cols = "key, state, digest, tool"
    def test_breadth_collision_secondary(self):
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", """INSERT INTO tool_ledger VALUES
            ('key-a','reserved','abc','tool-a'),
            ('k','','',''),
            ('key-longer','bogus','zz','bad x!'),
            ('kb','s-very-long','d','tb'),
            ('key-c','zz','wxyz',42)""")
        r = f3(self.path)
        self.assertEqual((r.entries, r.joined_entries, r.invalid_entries), (5, 5, 0))
        self.assertEqual((r.distinct_lengths, r.singleton_lengths), (5, 5))
        self.assertEqual((r.lengths_with_valid_tool, r.lengths_with_invalid_tool, r.lengths_with_multiple_tool_states), (2, 3, 0))
        self.cli(self.cmd, 5, ["key-a", "tool-a", "reserved", "abc"])
    def test_collision_overlap(self):
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", """INSERT INTO tool_ledger VALUES
            ('key-a','reserved','abc','tool-a'),
            ('key-aa','reserved','ab','bad x!'),
            ('key-','reserved','abcd','tb')""")
        r = f3(self.path)
        self.assertEqual((r.distinct_lengths, r.multi_entry_lengths, r.max_entries_per_length), (1, 1, 3))
        self.assertEqual((r.lengths_with_valid_tool, r.lengths_with_invalid_tool, r.lengths_with_multiple_tool_states), (1, 1, 1))
    def test_invalid_strict(self):
        rows = ["('bad x!','reserved','abc','tool-a')", "('','reserved','abc','tool-a')",
                "(42,'reserved','abc','tool-a')", "(NULL,'reserved','abc','tool-a')",
                "('key-a',42,'abc','tool-a')", "('key-a',NULL,'abc','tool-a')",
                "('key-a',x'00','abc','tool-a')", "('key-a',1.5,'abc','tool-a')",
                "('key-a','reserved',42,'tool-a')", "('key-a','reserved',NULL,'tool-a')",
                "('key-a','reserved',x'00','tool-a')", "('key-a','reserved',1.5,'tool-a')"]
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", "INSERT INTO tool_ledger VALUES " + ",".join(rows))
        r = f3(self.path)
        self.assertEqual((r.entries, r.joined_entries, r.invalid_entries), (12, 0, 12))
        self.assertEqual(r.lengths_with_valid_tool, 0)
        self.missing_malformed(f3, self.cmd, "key, state")
    def test_empty(self): self.empty(f3, self.cols)

if __name__ == "__main__":
    unittest.main()
