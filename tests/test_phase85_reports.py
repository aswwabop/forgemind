"""Phase 85.1-85.3: non-window triples tool+cost+digest, state+cost+digest, quadruple key+tool+state+cost."""
import io, json, os, sqlite3, tempfile, unittest
from contextlib import redirect_stderr, redirect_stdout
from forgemind.cli import main
from forgemind.coordination import (
    CoordinationError,
    coordination_ledger_tool_cost_digest_combined_length_breadth as f1,
    coordination_ledger_state_cost_digest_combined_length_breadth as f2,
    coordination_ledger_key_tool_state_cost_combined_length_breadth as f3)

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


class ToolCostDigest(Case):
    cmd = "ledger-tool-cost-digest-combined-length-breadth-report"
    cols = "tool, cost, digest, state"
    def test_breadth_collision_secondary(self):
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", """INSERT INTO tool_ledger VALUES
            ('tool-a',100,'abc','reserved'),
            ('t',0,'',''),
            ('tool-longer',1234567,'zz',42),
            ('tb',9,'s-very-long',NULL),
            ('tool-c',55,'wxyzz',x'00')""")
        r = f1(self.path)
        self.assertEqual((r.entries, r.joined_entries, r.invalid_entries), (5, 5, 0))
        self.assertEqual((r.distinct_lengths, r.singleton_lengths), (5, 5))
        self.assertEqual((r.lengths_with_valid_state, r.lengths_with_invalid_state, r.lengths_with_multiple_state_states), (2, 3, 0))
        self.cli(self.cmd, 5, ["tool-a", "reserved", "abc"])
    def test_collision_overlap(self):
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", """INSERT INTO tool_ledger VALUES
            ('tool-a',100,'abc','reserved'),
            ('tool-aa',99,'abc',42),
            ('tool-',100,'abcd','')""")
        r = f1(self.path)
        self.assertEqual((r.distinct_lengths, r.multi_entry_lengths, r.max_entries_per_length), (1, 1, 3))
        self.assertEqual((r.lengths_with_valid_state, r.lengths_with_invalid_state, r.lengths_with_multiple_state_states), (1, 1, 1))
    def test_invalid_strict(self):
        rows = ["('bad x!',100,'abc','reserved')", "('',100,'abc','reserved')",
                "(42,100,'abc','reserved')", "(NULL,100,'abc','reserved')",
                "('tool-a',-1,'abc','reserved')", "('tool-a','100','abc','reserved')",
                "('tool-a',1.5,'abc','reserved')", "('tool-a',NULL,'abc','reserved')",
                "('tool-a',100,42,'reserved')", "('tool-a',100,NULL,'reserved')",
                "('tool-a',100,x'00','reserved')", "('tool-a',100,1.5,'reserved')"]
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", "INSERT INTO tool_ledger VALUES " + ",".join(rows))
        r = f1(self.path)
        self.assertEqual((r.entries, r.joined_entries, r.invalid_entries), (12, 0, 12))
        self.assertEqual(r.lengths_with_valid_state, 0)
        self.missing_malformed(f1, self.cmd, "tool, cost")
    def test_empty(self): self.empty(f1, self.cols)

class StateCostDigest(Case):
    cmd = "ledger-state-cost-digest-combined-length-breadth-report"
    cols = "state, cost, digest, tool"
    def test_breadth_collision_secondary(self):
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", """INSERT INTO tool_ledger VALUES
            ('reserved',100,'abc','tool-a'),
            ('',0,'',''),
            ('bogus',1234567,'zzz','bad x!'),
            ('s-very-long',9,'d','tb'),
            ('zz',55,'wxyz',42)""")
        r = f2(self.path)
        self.assertEqual((r.entries, r.joined_entries, r.invalid_entries), (5, 5, 0))
        self.assertEqual((r.distinct_lengths, r.singleton_lengths), (5, 5))
        self.assertEqual((r.lengths_with_valid_tool, r.lengths_with_invalid_tool, r.lengths_with_multiple_tool_states), (2, 3, 0))
        self.cli(self.cmd, 5, ["tool-a", "reserved", "abc"])
    def test_collision_overlap(self):
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", """INSERT INTO tool_ledger VALUES
            ('reserved',100,'abc','tool-a'),
            ('reservedx',99,'abc','bad x!'),
            ('reserve',100,'abcd','kb')""")
        r = f2(self.path)
        self.assertEqual((r.distinct_lengths, r.multi_entry_lengths, r.max_entries_per_length), (1, 1, 3))
        self.assertEqual((r.lengths_with_valid_tool, r.lengths_with_invalid_tool, r.lengths_with_multiple_tool_states), (1, 1, 1))
    def test_invalid_strict(self):
        rows = ["(42,100,'abc','tool-a')", "(NULL,100,'abc','tool-a')",
                "(x'00',100,'abc','tool-a')", "(1.5,100,'abc','tool-a')",
                "('reserved',-1,'abc','tool-a')", "('reserved','100','abc','tool-a')",
                "('reserved',1.5,'abc','tool-a')", "('reserved',NULL,'abc','tool-a')",
                "('reserved',100,42,'tool-a')", "('reserved',100,NULL,'tool-a')",
                "('reserved',100,x'00','tool-a')", "('reserved',100,1.5,'tool-a')"]
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", "INSERT INTO tool_ledger VALUES " + ",".join(rows))
        r = f2(self.path)
        self.assertEqual((r.entries, r.joined_entries, r.invalid_entries), (12, 0, 12))
        self.assertEqual(r.lengths_with_valid_tool, 0)
        self.missing_malformed(f2, self.cmd, "state, cost")
    def test_empty(self): self.empty(f2, self.cols)

class KeyToolStateCost(Case):
    cmd = "ledger-key-tool-state-cost-combined-length-breadth-report"
    cols = "key, tool, state, cost, digest"
    def test_breadth_collision_secondary(self):
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", """INSERT INTO tool_ledger VALUES
            ('key-a','tool-a','reserved',100,'abc'),
            ('k','t','',0,''),
            ('key-longer','tool-longer','bogus',1234567,42),
            ('kb','tb','s-very-long',9,NULL),
            ('key-c','tool-c','zz',55,x'00')""")
        r = f3(self.path)
        self.assertEqual((r.entries, r.joined_entries, r.invalid_entries), (5, 5, 0))
        self.assertEqual((r.distinct_lengths, r.singleton_lengths), (5, 5))
        self.assertEqual((r.lengths_with_valid_digest, r.lengths_with_invalid_digest, r.lengths_with_multiple_digest_states), (2, 3, 0))
        self.cli(self.cmd, 5, ["key-a", "tool-a", "reserved"])
    def test_collision_overlap(self):
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", """INSERT INTO tool_ledger VALUES
            ('key-a','tool-a','reserved',100,'abc'),
            ('key-aa','tool-a','reserved',99,42),
            ('key-','tool-a','reservedx',100,'')""")
        r = f3(self.path)
        self.assertEqual((r.distinct_lengths, r.multi_entry_lengths, r.max_entries_per_length), (1, 1, 3))
        self.assertEqual((r.lengths_with_valid_digest, r.lengths_with_invalid_digest, r.lengths_with_multiple_digest_states), (1, 1, 1))
    def test_invalid_strict(self):
        rows = ["('bad x!','tool-a','reserved',100,'abc')", "('','tool-a','reserved',100,'abc')",
                "(42,'tool-a','reserved',100,'abc')", "(NULL,'tool-a','reserved',100,'abc')",
                "('key-a','bad x!','reserved',100,'abc')", "('key-a',42,'reserved',100,'abc')",
                "('key-a','tool-a',42,100,'abc')", "('key-a','tool-a',NULL,100,'abc')",
                "('key-a','tool-a',x'00',100,'abc')", "('key-a','tool-a','reserved',-1,'abc')",
                "('key-a','tool-a','reserved','100','abc')", "('key-a','tool-a','reserved',1.5,'abc')"]
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", "INSERT INTO tool_ledger VALUES " + ",".join(rows))
        r = f3(self.path)
        self.assertEqual((r.entries, r.joined_entries, r.invalid_entries), (12, 0, 12))
        self.assertEqual(r.lengths_with_valid_digest, 0)
        self.missing_malformed(f3, self.cmd, "key, tool")
    def test_empty(self): self.empty(f3, self.cols)

if __name__ == "__main__":
    unittest.main()
