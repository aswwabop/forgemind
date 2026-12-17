"""Phase 93.1-93.3: max-length pairs I (key+tool, key+state, key+cost)."""
import io, json, os, sqlite3, tempfile, unittest
from contextlib import redirect_stderr, redirect_stdout
from forgemind.cli import main
from forgemind.coordination import (
    CoordinationError,
    coordination_ledger_key_tool_max_length_breadth as f1,
    coordination_ledger_key_state_max_length_breadth as f2,
    coordination_ledger_key_cost_max_length_breadth as f3)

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



class KeyTool(Case):
    cmd = "ledger-key-tool-max-length-breadth-report"
    cols = "key, tool, state, cost, digest"
    def test_breadth_secondary_ignored_columns(self):
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", """INSERT INTO tool_ledger VALUES
            ('key-a','tool-a','reserved',100,'digest-a'),
            ('k','t','','cost-ignored','digest-ignored'),
            ('key-longer','tool-longer','bogus',1234567,'zzz'),
            ('kb','tb',42,NULL,NULL),
            ('key-ccc','tool-c','settled',55,'wxyz')""")
        r = f1(self.path)
        self.assertEqual((r.entries, r.joined_entries, r.invalid_entries), (5, 5, 0))
        self.assertEqual((r.distinct_lengths, r.singleton_lengths), (5, 5))
        self.assertEqual((r.lengths_with_known_state, r.lengths_with_other_text_state,
                          r.lengths_with_non_text_state,
                          r.lengths_with_multiple_state_states), (2, 2, 1, 0))
        self.cli(self.cmd, 5, ["key-a", "tool-a", "reserved", "digest-a"])
    def test_collision_max_not_sum(self):
        # Same max (8) via key, tool, and both; sums differ and the very
        # long secondary state / ignored columns must not enter the maximum.
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", """INSERT INTO tool_ledger VALUES
            ('key-aaaa','t','state-very-long-secondary','cost-ignored','digest-very-long-ignored'),
            ('k','tool-aaa','reserved',9,'d'),
            ('key-aaaa','tool-aaa','bogus',NULL,42)""")
        r = f1(self.path)
        self.assertEqual((r.distinct_lengths, r.multi_entry_lengths, r.max_entries_per_length), (1, 1, 3))
        self.assertEqual((r.lengths_with_known_state, r.lengths_with_other_text_state,
                          r.lengths_with_non_text_state,
                          r.lengths_with_multiple_state_states), (1, 1, 0, 1))
    def test_invalid_strict(self):
        rows = ["('bad x!','tool-a','reserved',100,'digest-a')", "('','tool-a','reserved',100,'digest-a')",
                "(42,'tool-a','reserved',100,'digest-a')", "(NULL,'tool-a','reserved',100,'digest-a')",
                "(x'00','tool-a','reserved',100,'digest-a')",
                "('key-a','bad x!','reserved',100,'digest-a')", "('key-a','','reserved',100,'digest-a')",
                "('key-a',42,'reserved',100,'digest-a')", "('key-a',NULL,'reserved',100,'digest-a')",
                "('key-a',x'00','reserved',100,'digest-a')"]
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", "INSERT INTO tool_ledger VALUES " + ",".join(rows))
        r = f1(self.path)
        self.assertEqual((r.entries, r.joined_entries, r.invalid_entries), (10, 0, 10))
        self.assertEqual(r.lengths_with_known_state, 0)
        self.missing_malformed(f1, self.cmd, "key")
    def test_empty(self): self.empty(f1, "key, tool, state")

class KeyState(Case):
    cmd = "ledger-key-state-max-length-breadth-report"
    cols = "key, state, tool, cost, digest"
    def test_breadth_secondary_ignored_columns(self):
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", """INSERT INTO tool_ledger VALUES
            ('key-a','reserved','tool-a',100,'digest-a'),
            ('k','','t','cost-ignored','digest-ignored'),
            ('key-longer','bogus','tool-longer',1234567,'zzz'),
            ('kb','s-long','bad x!',42,NULL),
            ('kc','zz',NULL,NULL,NULL)""")
        r = f2(self.path)
        self.assertEqual((r.entries, r.joined_entries, r.invalid_entries), (5, 5, 0))
        self.assertEqual((r.distinct_lengths, r.singleton_lengths), (5, 5))
        self.assertEqual((r.lengths_with_valid_tool, r.lengths_with_invalid_tool,
                          r.lengths_with_multiple_tool_states), (3, 2, 0))
        self.cli(self.cmd, 5, ["key-a", "tool-a", "reserved", "digest-a"])
    def test_collision_max_not_sum(self):
        # Same max (8) via state, key, and state again with a different
        # key length; sums differ, long secondary tool excluded.
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", """INSERT INTO tool_ledger VALUES
            ('key-a','reserved','tool-very-long-secondary',100,'digest-a'),
            ('key-aaaa','s','bad x!','cost-ignored','digest-very-long-ignored'),
            ('key-aaa','state-88',NULL,NULL,42)""")
        r = f2(self.path)
        self.assertEqual((r.distinct_lengths, r.multi_entry_lengths, r.max_entries_per_length), (1, 1, 3))
        self.assertEqual((r.lengths_with_valid_tool, r.lengths_with_invalid_tool,
                          r.lengths_with_multiple_tool_states), (1, 1, 1))
    def test_invalid_strict(self):
        rows = ["('bad x!','reserved','tool-a',100,'digest-a')", "('','reserved','tool-a',100,'digest-a')",
                "(42,'reserved','tool-a',100,'digest-a')", "(NULL,'reserved','tool-a',100,'digest-a')",
                "(x'00','reserved','tool-a',100,'digest-a')",
                "('key-a',42,'tool-a',100,'digest-a')", "('key-a',NULL,'tool-a',100,'digest-a')",
                "('key-a',x'00','tool-a',100,'digest-a')"]
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", "INSERT INTO tool_ledger VALUES " + ",".join(rows))
        r = f2(self.path)
        self.assertEqual((r.entries, r.joined_entries, r.invalid_entries), (8, 0, 8))
        self.assertEqual(r.lengths_with_valid_tool, 0)
        self.missing_malformed(f2, self.cmd, "key")
    def test_empty(self): self.empty(f2, "key, state, tool")

class KeyCost(Case):
    cmd = "ledger-key-cost-max-length-breadth-report"
    cols = "key, cost, state, tool, digest"
    def test_breadth_secondary_ignored_columns(self):
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", """INSERT INTO tool_ledger VALUES
            ('key-a',100,'reserved','tool-a','digest-a'),
            ('k',0,'','t','digest-ignored'),
            ('key-longer',1234567,'bogus','tool-longer','zzz'),
            ('kb',9,42,'bad x!',NULL),
            ('key-ccc',55,'settled',NULL,NULL)""")
        r = f3(self.path)
        self.assertEqual((r.entries, r.joined_entries, r.invalid_entries), (5, 5, 0))
        self.assertEqual((r.distinct_lengths, r.singleton_lengths), (5, 5))
        self.assertEqual((r.lengths_with_known_state, r.lengths_with_other_text_state,
                          r.lengths_with_non_text_state,
                          r.lengths_with_multiple_state_states), (2, 2, 1, 0))
        self.cli(self.cmd, 5, ["key-a", "tool-a", "reserved", "digest-a"])
    def test_collision_max_not_sum(self):
        # Same max (8) via cost, key, and both; sums differ and the very
        # long secondary state / ignored columns must not enter the maximum.
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", """INSERT INTO tool_ledger VALUES
            ('key-a',12345678,'state-very-long-secondary','tool-very-long-ignored','digest-very-long-ignored'),
            ('key-aaaa',9,'reserved','bad x!','d'),
            ('key-aaaa',12345678,'bogus',NULL,42)""")
        r = f3(self.path)
        self.assertEqual((r.distinct_lengths, r.multi_entry_lengths, r.max_entries_per_length), (1, 1, 3))
        self.assertEqual((r.lengths_with_known_state, r.lengths_with_other_text_state,
                          r.lengths_with_non_text_state,
                          r.lengths_with_multiple_state_states), (1, 1, 0, 1))
    def test_invalid_strict(self):
        rows = ["('bad x!',100,'reserved','tool-a','digest-a')", "('',100,'reserved','tool-a','digest-a')",
                "(42,100,'reserved','tool-a','digest-a')", "(NULL,100,'reserved','tool-a','digest-a')",
                "(x'00',100,'reserved','tool-a','digest-a')",
                "('key-a',-1,'reserved','tool-a','digest-a')", "('key-a','100','reserved','tool-a','digest-a')",
                "('key-a',1.5,'reserved','tool-a','digest-a')", "('key-a',NULL,'reserved','tool-a','digest-a')",
                "('key-a',x'00','reserved','tool-a','digest-a')"]
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", "INSERT INTO tool_ledger VALUES " + ",".join(rows))
        r = f3(self.path)
        self.assertEqual((r.entries, r.joined_entries, r.invalid_entries), (10, 0, 10))
        self.assertEqual(r.lengths_with_known_state, 0)
        self.missing_malformed(f3, self.cmd, "key")
    def test_empty(self): self.empty(f3, "key, cost, state")

if __name__ == "__main__":
    unittest.main()
