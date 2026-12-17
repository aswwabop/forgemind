"""Phase 91.1-91.3: max-length triples III (key+state+digest, key+cost+digest, tool+state+cost)."""
import io, json, os, sqlite3, tempfile, unittest
from contextlib import redirect_stderr, redirect_stdout
from forgemind.cli import main
from forgemind.coordination import (
    CoordinationError,
    coordination_ledger_key_state_digest_max_length_breadth as f1,
    coordination_ledger_key_cost_digest_max_length_breadth as f2,
    coordination_ledger_tool_state_cost_max_length_breadth as f3)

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


class KeyStateDigest(Case):
    cmd = "ledger-key-state-digest-max-length-breadth-report"
    cols = "key, state, digest, tool, cost"
    def test_breadth_secondary_cost_ignored(self):
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", """INSERT INTO tool_ledger VALUES
            ('key-a','reserved','abc','tool-a',100),
            ('k','','','t',0),
            ('key-longer','bogus','zzz','tool-longer',1234567),
            ('kb','s-long','d','bad x!',42),
            ('kc','zz','wxyz',NULL,NULL)""")
        r = f1(self.path)
        self.assertEqual((r.entries, r.joined_entries, r.invalid_entries), (5, 5, 0))
        self.assertEqual((r.distinct_lengths, r.singleton_lengths), (5, 5))
        self.assertEqual((r.lengths_with_valid_tool, r.lengths_with_invalid_tool,
                          r.lengths_with_multiple_tool_states), (3, 2, 0))
        self.cli(self.cmd, 5, ["key-a", "tool-a", "reserved", "abc"])
    def test_collision_max_not_sum(self):
        # Same max (8) via state, key, and digest; sums differ and the
        # very long secondary tool must not enter the maximum.
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", """INSERT INTO tool_ledger VALUES
            ('key-a','reserved','abc','tool-very-long-secondary',100),
            ('key-aaaa','s','d','bad x!',9),
            ('k','zz','digest-8',NULL,42)""")
        r = f1(self.path)
        self.assertEqual((r.distinct_lengths, r.multi_entry_lengths, r.max_entries_per_length), (1, 1, 3))
        self.assertEqual((r.lengths_with_valid_tool, r.lengths_with_invalid_tool,
                          r.lengths_with_multiple_tool_states), (1, 1, 1))
    def test_invalid_strict(self):
        rows = ["('bad x!','reserved','abc','tool-a',100)", "('','reserved','abc','tool-a',100)",
                "(42,'reserved','abc','tool-a',100)", "(NULL,'reserved','abc','tool-a',100)",
                "('key-a',42,'abc','tool-a',100)", "('key-a',NULL,'abc','tool-a',100)",
                "('key-a',x'00','abc','tool-a',100)",
                "('key-a','reserved',42,'tool-a',100)", "('key-a','reserved',NULL,'tool-a',100)",
                "('key-a','reserved',x'00','tool-a',100)"]
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", "INSERT INTO tool_ledger VALUES " + ",".join(rows))
        r = f1(self.path)
        self.assertEqual((r.entries, r.joined_entries, r.invalid_entries), (10, 0, 10))
        self.assertEqual(r.lengths_with_valid_tool, 0)
        self.missing_malformed(f1, self.cmd, "key, state")
    def test_empty(self): self.empty(f1, "key, state, digest, tool")

class KeyCostDigest(Case):
    cmd = "ledger-key-cost-digest-max-length-breadth-report"
    cols = "key, cost, digest, tool, state"
    def test_breadth_secondary_state_ignored(self):
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", """INSERT INTO tool_ledger VALUES
            ('key-a',100,'abc','tool-a','reserved'),
            ('k',0,'','t',''),
            ('key-longer',1234567,'zzz','tool-longer','bogus'),
            ('kb',9,'d','bad x!',42),
            ('kc',55,'wxyz',NULL,NULL)""")
        r = f2(self.path)
        self.assertEqual((r.entries, r.joined_entries, r.invalid_entries), (5, 5, 0))
        self.assertEqual((r.distinct_lengths, r.singleton_lengths), (5, 5))
        self.assertEqual((r.lengths_with_valid_tool, r.lengths_with_invalid_tool,
                          r.lengths_with_multiple_tool_states), (3, 2, 0))
        self.cli(self.cmd, 5, ["key-a", "tool-a", "reserved", "abc"])
    def test_collision_max_not_sum(self):
        # Same max (8) via cost, key, and digest; sums differ and the
        # very long ignored state must not affect the report at all.
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", """INSERT INTO tool_ledger VALUES
            ('key-a',12345678,'abc','tool-very-long-secondary','x'),
            ('key-aaaa',9,'d','bad x!','state-very-long-ignored'),
            ('k',0,'digest-8',NULL,42)""")
        r = f2(self.path)
        self.assertEqual((r.distinct_lengths, r.multi_entry_lengths, r.max_entries_per_length), (1, 1, 3))
        self.assertEqual((r.lengths_with_valid_tool, r.lengths_with_invalid_tool,
                          r.lengths_with_multiple_tool_states), (1, 1, 1))
    def test_invalid_strict(self):
        rows = ["('bad x!',100,'abc','tool-a','reserved')", "('',100,'abc','tool-a','reserved')",
                "(42,100,'abc','tool-a','reserved')", "(NULL,100,'abc','tool-a','reserved')",
                "('key-a',-1,'abc','tool-a','reserved')", "('key-a','100','abc','tool-a','reserved')",
                "('key-a',1.5,'abc','tool-a','reserved')", "('key-a',NULL,'abc','tool-a','reserved')",
                "('key-a',x'00','abc','tool-a','reserved')",
                "('key-a',100,42,'tool-a','reserved')", "('key-a',100,NULL,'tool-a','reserved')",
                "('key-a',100,x'00','tool-a','reserved')"]
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", "INSERT INTO tool_ledger VALUES " + ",".join(rows))
        r = f2(self.path)
        self.assertEqual((r.entries, r.joined_entries, r.invalid_entries), (12, 0, 12))
        self.assertEqual(r.lengths_with_valid_tool, 0)
        self.missing_malformed(f2, self.cmd, "key, cost")
    def test_empty(self): self.empty(f2, "key, cost, digest, tool")

class ToolStateCost(Case):
    cmd = "ledger-tool-state-cost-max-length-breadth-report"
    cols = "tool, state, cost, key, digest"
    def test_breadth_secondary_digest_ignored(self):
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", """INSERT INTO tool_ledger VALUES
            ('tool-a','reserved',100,'key-a','abc'),
            ('t','',0,'k',''),
            ('tool-longer','bogus',1234567,'key-longer','zzz'),
            ('tb','s-long',9,'bad x!',42),
            ('tc','zz',55,NULL,NULL)""")
        r = f3(self.path)
        self.assertEqual((r.entries, r.joined_entries, r.invalid_entries), (5, 5, 0))
        self.assertEqual((r.distinct_lengths, r.singleton_lengths), (5, 5))
        self.assertEqual((r.lengths_with_valid_key, r.lengths_with_invalid_key,
                          r.lengths_with_multiple_key_states), (3, 2, 0))
        self.cli(self.cmd, 5, ["key-a", "tool-a", "reserved", "abc"])
    def test_collision_max_not_sum(self):
        # Same max (8) via state, tool, and cost; sums differ and the
        # very long secondary key must not enter the maximum.
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", """INSERT INTO tool_ledger VALUES
            ('tool-a','reserved',100,'key-very-long-secondary','x'),
            ('tool-aaa','s',9,'bad x!','x'),
            ('t','zz',12345678,NULL,42)""")
        r = f3(self.path)
        self.assertEqual((r.distinct_lengths, r.multi_entry_lengths, r.max_entries_per_length), (1, 1, 3))
        self.assertEqual((r.lengths_with_valid_key, r.lengths_with_invalid_key,
                          r.lengths_with_multiple_key_states), (1, 1, 1))
    def test_invalid_strict(self):
        rows = ["('bad x!','reserved',100,'key-a','abc')", "('','reserved',100,'key-a','abc')",
                "(42,'reserved',100,'key-a','abc')", "(NULL,'reserved',100,'key-a','abc')",
                "('tool-a',42,100,'key-a','abc')", "('tool-a',NULL,100,'key-a','abc')",
                "('tool-a',x'00',100,'key-a','abc')",
                "('tool-a','reserved',-1,'key-a','abc')", "('tool-a','reserved','100','key-a','abc')",
                "('tool-a','reserved',1.5,'key-a','abc')", "('tool-a','reserved',NULL,'key-a','abc')"]
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", "INSERT INTO tool_ledger VALUES " + ",".join(rows))
        r = f3(self.path)
        self.assertEqual((r.entries, r.joined_entries, r.invalid_entries), (11, 0, 11))
        self.assertEqual(r.lengths_with_valid_key, 0)
        self.missing_malformed(f3, self.cmd, "tool, state")
    def test_empty(self): self.empty(f3, "tool, state, cost, key")

if __name__ == "__main__":
    unittest.main()
