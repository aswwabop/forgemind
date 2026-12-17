"""Phase 88.1-88.3: key-led quadruples max-length breadth (digest/cost/state secondaries)."""
import io, json, os, sqlite3, tempfile, unittest
from contextlib import redirect_stderr, redirect_stdout
from forgemind.cli import main
from forgemind.coordination import (
    CoordinationError,
    coordination_ledger_key_tool_state_cost_max_length_breadth as f1,
    coordination_ledger_key_tool_state_digest_max_length_breadth as f2,
    coordination_ledger_key_tool_cost_digest_max_length_breadth as f3)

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


class KeyToolStateCost(Case):
    cmd = "ledger-key-tool-state-cost-max-length-breadth-report"
    cols = "key, tool, state, cost, digest"
    def test_breadth_secondary(self):
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", """INSERT INTO tool_ledger VALUES
            ('key-a','tool-a','reserved',100,'abc'),
            ('k','t','',0,''),
            ('key-longer','tool-longer','bogus',1234567,'zzz'),
            ('kb','tb','s-long',9,42),
            ('kc','tc','zz',55,NULL)""")
        r = f1(self.path)
        self.assertEqual((r.entries, r.joined_entries, r.invalid_entries), (5, 5, 0))
        self.assertEqual((r.distinct_lengths, r.singleton_lengths), (5, 5))
        self.assertEqual((r.lengths_with_valid_digest, r.lengths_with_invalid_digest, r.lengths_with_multiple_digest_states), (3, 2, 0))
        self.cli(self.cmd, 5, ["key-a", "tool-a", "reserved", "abc"])
    def test_collision_max_not_sum(self):
        # Same max (8) via state, key, and tool/state/cost; sums all differ.
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", """INSERT INTO tool_ledger VALUES
            ('key-a','tool-a','reserved',100,'abc'),
            ('key-aaaa','t','s',9,42),
            ('k','tool-aaa','state-8x',12345678,'d')""")
        r = f1(self.path)
        self.assertEqual((r.distinct_lengths, r.multi_entry_lengths, r.max_entries_per_length), (1, 1, 3))
        self.assertEqual((r.lengths_with_valid_digest, r.lengths_with_invalid_digest, r.lengths_with_multiple_digest_states), (1, 1, 1))
    def test_invalid_strict(self):
        rows = ["('bad x!','tool-a','reserved',100,'abc')", "('','tool-a','reserved',100,'abc')",
                "(42,'tool-a','reserved',100,'abc')", "(NULL,'tool-a','reserved',100,'abc')",
                "('key-a','bad x!','reserved',100,'abc')", "('key-a',42,'reserved',100,'abc')",
                "('key-a','tool-a',42,100,'abc')", "('key-a','tool-a',NULL,100,'abc')",
                "('key-a','tool-a',x'00',100,'abc')",
                "('key-a','tool-a','reserved',-1,'abc')", "('key-a','tool-a','reserved','100','abc')",
                "('key-a','tool-a','reserved',1.5,'abc')", "('key-a','tool-a','reserved',NULL,'abc')"]
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", "INSERT INTO tool_ledger VALUES " + ",".join(rows))
        r = f1(self.path)
        self.assertEqual((r.entries, r.joined_entries, r.invalid_entries), (13, 0, 13))
        self.assertEqual(r.lengths_with_valid_digest, 0)
        self.missing_malformed(f1, self.cmd, "key, tool")
    def test_empty(self): self.empty(f1, self.cols)

class KeyToolStateDigest(Case):
    cmd = "ledger-key-tool-state-digest-max-length-breadth-report"
    cols = "key, tool, state, digest, cost"
    def test_breadth_secondary(self):
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", """INSERT INTO tool_ledger VALUES
            ('key-a','tool-a','reserved','abc',100),
            ('k','t','','',0),
            ('key-longer','tool-longer','bogus','zzz',1234567),
            ('kb','tb','s-long','d',-1),
            ('kc','tc','zz','wxyz','55')""")
        r = f2(self.path)
        self.assertEqual((r.entries, r.joined_entries, r.invalid_entries), (5, 5, 0))
        self.assertEqual((r.distinct_lengths, r.singleton_lengths), (5, 5))
        self.assertEqual((r.lengths_with_valid_cost, r.lengths_with_invalid_cost, r.lengths_with_multiple_cost_states), (3, 2, 0))
        self.cli(self.cmd, 5, ["key-a", "tool-a", "reserved", "abc"])
    def test_collision_max_not_sum(self):
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", """INSERT INTO tool_ledger VALUES
            ('key-a','tool-a','reserved','abc',100),
            ('key-aaaa','t','s','d',-1),
            ('k','tool-aaa','state-8x','digest-8',0)""")
        r = f2(self.path)
        self.assertEqual((r.distinct_lengths, r.multi_entry_lengths, r.max_entries_per_length), (1, 1, 3))
        self.assertEqual((r.lengths_with_valid_cost, r.lengths_with_invalid_cost, r.lengths_with_multiple_cost_states), (1, 1, 1))
    def test_invalid_strict(self):
        rows = ["('bad x!','tool-a','reserved','abc',100)", "('','tool-a','reserved','abc',100)",
                "(42,'tool-a','reserved','abc',100)", "(NULL,'tool-a','reserved','abc',100)",
                "('key-a','bad x!','reserved','abc',100)", "('key-a',42,'reserved','abc',100)",
                "('key-a','tool-a',42,'abc',100)", "('key-a','tool-a',NULL,'abc',100)",
                "('key-a','tool-a',x'00','abc',100)",
                "('key-a','tool-a','reserved',42,100)", "('key-a','tool-a','reserved',NULL,100)",
                "('key-a','tool-a','reserved',x'00',100)"]
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", "INSERT INTO tool_ledger VALUES " + ",".join(rows))
        r = f2(self.path)
        self.assertEqual((r.entries, r.joined_entries, r.invalid_entries), (12, 0, 12))
        self.assertEqual(r.lengths_with_valid_cost, 0)
        self.missing_malformed(f2, self.cmd, "key, tool")
    def test_empty(self): self.empty(f2, self.cols)

class KeyToolCostDigest(Case):
    cmd = "ledger-key-tool-cost-digest-max-length-breadth-report"
    cols = "key, tool, cost, digest, state"
    def test_breadth_secondary(self):
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", """INSERT INTO tool_ledger VALUES
            ('key-a','tool-a',100,'abc','reserved'),
            ('k','t',0,'',''),
            ('key-longer','tool-longer',1234567,'zzz','bogus'),
            ('kb','tb',9,'d',NULL),
            ('kc','tc',55,'wxyz',x'00')""")
        r = f3(self.path)
        self.assertEqual((r.entries, r.joined_entries, r.invalid_entries), (5, 5, 0))
        self.assertEqual((r.distinct_lengths, r.singleton_lengths), (5, 5))
        self.assertEqual((r.lengths_with_valid_state, r.lengths_with_invalid_state, r.lengths_with_multiple_state_states), (3, 2, 0))
        self.cli(self.cmd, 5, ["key-a", "tool-a", "reserved", "abc"])
    def test_collision_max_not_sum(self):
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", """INSERT INTO tool_ledger VALUES
            ('key-a','tool-a',100,'digest-8','reserved'),
            ('key-aaaa','t',9,'d',42),
            ('k','tool-aaa',12345678,'d','s')""")
        r = f3(self.path)
        self.assertEqual((r.distinct_lengths, r.multi_entry_lengths, r.max_entries_per_length), (1, 1, 3))
        self.assertEqual((r.lengths_with_valid_state, r.lengths_with_invalid_state, r.lengths_with_multiple_state_states), (1, 1, 1))
    def test_invalid_strict(self):
        rows = ["('bad x!','tool-a',100,'abc','reserved')", "('','tool-a',100,'abc','reserved')",
                "(42,'tool-a',100,'abc','reserved')", "(NULL,'tool-a',100,'abc','reserved')",
                "('key-a','bad x!',100,'abc','reserved')", "('key-a',42,100,'abc','reserved')",
                "('key-a','tool-a',-1,'abc','reserved')", "('key-a','tool-a','100','abc','reserved')",
                "('key-a','tool-a',1.5,'abc','reserved')", "('key-a','tool-a',NULL,'abc','reserved')",
                "('key-a','tool-a',100,42,'reserved')", "('key-a','tool-a',100,NULL,'reserved')",
                "('key-a','tool-a',100,x'00','reserved')"]
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", "INSERT INTO tool_ledger VALUES " + ",".join(rows))
        r = f3(self.path)
        self.assertEqual((r.entries, r.joined_entries, r.invalid_entries), (13, 0, 13))
        self.assertEqual(r.lengths_with_valid_state, 0)
        self.missing_malformed(f3, self.cmd, "key, tool")
    def test_empty(self): self.empty(f3, self.cols)

if __name__ == "__main__":
    unittest.main()
