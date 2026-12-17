"""Phase 89.1-89.3: final quadruple, quintuple, first triple max-length breadth."""
import io, json, os, sqlite3, tempfile, unittest
from contextlib import redirect_stderr, redirect_stdout
from forgemind.cli import main
from forgemind.coordination import (
    CoordinationError,
    coordination_ledger_key_state_cost_digest_max_length_breadth as f1,
    coordination_ledger_key_tool_state_cost_digest_max_length_breadth as f2,
    coordination_ledger_key_tool_state_max_length_breadth as f3)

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


class KeyStateCostDigest(Case):
    cmd = "ledger-key-state-cost-digest-max-length-breadth-report"
    cols = "key, state, cost, digest, tool"
    def test_breadth_secondary(self):
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", """INSERT INTO tool_ledger VALUES
            ('key-a','reserved',100,'abc','tool-a'),
            ('k','',0,'','t'),
            ('key-longer','bogus',1234567,'zzz','tool-longer'),
            ('kb','s-long',9,'d','bad x!'),
            ('kc','zz',55,'wxyz',NULL)""")
        r = f1(self.path)
        self.assertEqual((r.entries, r.joined_entries, r.invalid_entries), (5, 5, 0))
        self.assertEqual((r.distinct_lengths, r.singleton_lengths), (5, 5))
        self.assertEqual((r.lengths_with_valid_tool, r.lengths_with_invalid_tool, r.lengths_with_multiple_tool_states), (3, 2, 0))
        self.cli(self.cmd, 5, ["key-a", "tool-a", "reserved", "abc"])
    def test_collision_max_not_sum(self):
        # Same max (8) via state, key, and cost/digest; sums differ and the
        # very long secondary tool must not enter the maximum.
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", """INSERT INTO tool_ledger VALUES
            ('key-a','reserved',100,'abc','tool-very-long-secondary'),
            ('key-aaaa','s',9,'d','bad x!'),
            ('k','state-8x',12345678,'digest-8',NULL)""")
        r = f1(self.path)
        self.assertEqual((r.distinct_lengths, r.multi_entry_lengths, r.max_entries_per_length), (1, 1, 3))
        self.assertEqual((r.lengths_with_valid_tool, r.lengths_with_invalid_tool, r.lengths_with_multiple_tool_states), (1, 1, 1))
    def test_invalid_strict(self):
        rows = ["('bad x!','reserved',100,'abc','tool-a')", "('','reserved',100,'abc','tool-a')",
                "(42,'reserved',100,'abc','tool-a')", "(NULL,'reserved',100,'abc','tool-a')",
                "('key-a',42,100,'abc','tool-a')", "('key-a',NULL,100,'abc','tool-a')",
                "('key-a',x'00',100,'abc','tool-a')",
                "('key-a','reserved',-1,'abc','tool-a')", "('key-a','reserved','100','abc','tool-a')",
                "('key-a','reserved',1.5,'abc','tool-a')", "('key-a','reserved',NULL,'abc','tool-a')",
                "('key-a','reserved',100,42,'tool-a')", "('key-a','reserved',100,NULL,'tool-a')",
                "('key-a','reserved',100,x'00','tool-a')"]
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", "INSERT INTO tool_ledger VALUES " + ",".join(rows))
        r = f1(self.path)
        self.assertEqual((r.entries, r.joined_entries, r.invalid_entries), (14, 0, 14))
        self.assertEqual(r.lengths_with_valid_tool, 0)
        self.missing_malformed(f1, self.cmd, "key, state")
    def test_empty(self): self.empty(f1, self.cols)

class KeyToolStateCostDigest(Case):
    cmd = "ledger-key-tool-state-cost-digest-max-length-breadth-report"
    cols = "key, tool, state, cost, digest"
    def test_breadth_no_secondary(self):
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", """INSERT INTO tool_ledger VALUES
            ('key-a','tool-a','reserved',100,'abc'),
            ('k','t','',0,''),
            ('key-longer','tool-longer','bogus',1234567,'zzz'),
            ('kb','tb','s-long',9,'d'),
            ('kc','tc','zz',55,'wxyz')""")
        r = f2(self.path)
        self.assertEqual((r.entries, r.joined_entries, r.invalid_entries), (5, 5, 0))
        self.assertEqual((r.distinct_lengths, r.singleton_lengths), (5, 5))
        self.assertFalse(any(k.startswith("lengths_with_") for k in vars(r)))
        self.cli(self.cmd, 5, ["key-a", "tool-a", "reserved", "abc"])
    def test_collision_max_not_sum(self):
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", """INSERT INTO tool_ledger VALUES
            ('key-a','tool-a','reserved',100,'abc'),
            ('key-aaaa','t','s',9,'d'),
            ('k','tool-aaa','state-8x',12345678,'digest-8')""")
        r = f2(self.path)
        self.assertEqual((r.distinct_lengths, r.multi_entry_lengths, r.max_entries_per_length), (1, 1, 3))
        self.assertFalse(any(k.startswith("lengths_with_") for k in vars(r)))
    def test_invalid_strict(self):
        rows = ["('bad x!','tool-a','reserved',100,'abc')", "('','tool-a','reserved',100,'abc')",
                "(42,'tool-a','reserved',100,'abc')", "(NULL,'tool-a','reserved',100,'abc')",
                "('key-a','bad x!','reserved',100,'abc')", "('key-a','', 'reserved',100,'abc')",
                "('key-a',42,'reserved',100,'abc')", "('key-a',NULL,'reserved',100,'abc')",
                "('key-a','tool-a',42,100,'abc')", "('key-a','tool-a',NULL,100,'abc')",
                "('key-a','tool-a',x'00',100,'abc')",
                "('key-a','tool-a','reserved',-1,'abc')", "('key-a','tool-a','reserved','100','abc')",
                "('key-a','tool-a','reserved',1.5,'abc')", "('key-a','tool-a','reserved',NULL,'abc')",
                "('key-a','tool-a','reserved',100,42)", "('key-a','tool-a','reserved',100,NULL)",
                "('key-a','tool-a','reserved',100,x'00')"]
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", "INSERT INTO tool_ledger VALUES " + ",".join(rows))
        r = f2(self.path)
        self.assertEqual((r.entries, r.joined_entries, r.invalid_entries), (18, 0, 18))
        self.missing_malformed(f2, self.cmd, "key, tool")
    def test_empty(self): self.empty(f2, self.cols)

class KeyToolState(Case):
    cmd = "ledger-key-tool-state-max-length-breadth-report"
    cols = "key, tool, state, cost, digest"
    def test_breadth_secondary_digest_ignored(self):
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", """INSERT INTO tool_ledger VALUES
            ('key-a','tool-a','reserved',100,'abc'),
            ('k','t','',0,''),
            ('key-longer','tool-longer','bogus',1234567,'zzz'),
            ('kb','tb','s-long',-1,42),
            ('kc','tc','zz','55',NULL)""")
        r = f3(self.path)
        self.assertEqual((r.entries, r.joined_entries, r.invalid_entries), (5, 5, 0))
        self.assertEqual((r.distinct_lengths, r.singleton_lengths), (5, 5))
        self.assertEqual((r.lengths_with_valid_cost, r.lengths_with_invalid_cost, r.lengths_with_multiple_cost_states), (3, 2, 0))
        self.cli(self.cmd, 5, ["key-a", "tool-a", "reserved", "abc"])
    def test_collision_max_not_sum(self):
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", """INSERT INTO tool_ledger VALUES
            ('key-a','tool-a','reserved',100,'abc'),
            ('key-aaaa','t','s',-1,'d'),
            ('k','tool-aaa','state-8x',0,42)""")
        r = f3(self.path)
        self.assertEqual((r.distinct_lengths, r.multi_entry_lengths, r.max_entries_per_length), (1, 1, 3))
        self.assertEqual((r.lengths_with_valid_cost, r.lengths_with_invalid_cost, r.lengths_with_multiple_cost_states), (1, 1, 1))
    def test_invalid_strict(self):
        rows = ["('bad x!','tool-a','reserved',100,'abc')", "('','tool-a','reserved',100,'abc')",
                "(42,'tool-a','reserved',100,'abc')", "(NULL,'tool-a','reserved',100,'abc')",
                "('key-a','bad x!','reserved',100,'abc')", "('key-a','','reserved',100,'abc')",
                "('key-a',42,'reserved',100,'abc')", "('key-a',NULL,'reserved',100,'abc')",
                "('key-a','tool-a',42,100,'abc')", "('key-a','tool-a',NULL,100,'abc')",
                "('key-a','tool-a',x'00',100,'abc')"]
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", "INSERT INTO tool_ledger VALUES " + ",".join(rows))
        r = f3(self.path)
        self.assertEqual((r.entries, r.joined_entries, r.invalid_entries), (11, 0, 11))
        self.assertEqual(r.lengths_with_valid_cost, 0)
        self.missing_malformed(f3, self.cmd, "key, tool")
    def test_empty(self): self.empty(f3, "key, tool, state, cost")

if __name__ == "__main__":
    unittest.main()
