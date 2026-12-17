"""Phase 94.1-94.3: max-length pairs II (key+digest, tool+state, tool+cost)."""
import io, json, os, sqlite3, tempfile, unittest
from contextlib import redirect_stderr, redirect_stdout
from forgemind.cli import main
from forgemind.coordination import (
    CoordinationError,
    coordination_ledger_key_digest_max_length_breadth as f1,
    coordination_ledger_tool_state_max_length_breadth as f2,
    coordination_ledger_tool_cost_max_length_breadth as f3)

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



class KeyDigest(Case):
    cmd = "ledger-key-digest-max-length-breadth-report"
    cols = "key, digest, tool, state, cost"
    def test_breadth_secondary_ignored_columns(self):
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", """INSERT INTO tool_ledger VALUES
            ('key-a','digest-a','tool-a','reserved',100),
            ('k','','t','state-ignored','cost-ignored'),
            ('key-longer','zzz','tool-longer','bogus',1234567),
            ('kb','digest-long','bad x!',42,NULL),
            ('kc','zz',NULL,NULL,NULL)""")
        r = f1(self.path)
        self.assertEqual((r.entries, r.joined_entries, r.invalid_entries), (5, 5, 0))
        self.assertEqual((r.distinct_lengths, r.singleton_lengths), (5, 5))
        self.assertEqual((r.lengths_with_valid_tool, r.lengths_with_invalid_tool,
                          r.lengths_with_multiple_tool_states), (3, 2, 0))
        self.cli(self.cmd, 5, ["key-a", "tool-a", "reserved", "digest-a"])
    def test_collision_max_not_sum(self):
        # Same max (8) via key, digest, and both; sums differ and the very
        # long secondary tool / ignored columns must not enter the maximum.
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", """INSERT INTO tool_ledger VALUES
            ('key-aaaa','d','tool-very-long-secondary','state-very-long-ignored','cost-ignored'),
            ('k','digest88','bad x!',NULL,42),
            ('key-aaa','digest88',NULL,NULL,NULL)""")
        r = f1(self.path)
        self.assertEqual((r.distinct_lengths, r.multi_entry_lengths, r.max_entries_per_length), (1, 1, 3))
        self.assertEqual((r.lengths_with_valid_tool, r.lengths_with_invalid_tool,
                          r.lengths_with_multiple_tool_states), (1, 1, 1))
    def test_invalid_strict(self):
        rows = ["('bad x!','digest-a','tool-a','reserved',100)", "('','digest-a','tool-a','reserved',100)",
                "(42,'digest-a','tool-a','reserved',100)", "(NULL,'digest-a','tool-a','reserved',100)",
                "(x'00','digest-a','tool-a','reserved',100)",
                "('key-a',42,'tool-a','reserved',100)", "('key-a',NULL,'tool-a','reserved',100)",
                "('key-a',x'00','tool-a','reserved',100)",
                "('bad x!',42,'tool-a','reserved',100)"]
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", "INSERT INTO tool_ledger VALUES " + ",".join(rows))
        r = f1(self.path)
        self.assertEqual((r.entries, r.joined_entries, r.invalid_entries), (9, 0, 9))
        self.assertEqual(r.lengths_with_valid_tool, 0)
        self.missing_malformed(f1, self.cmd, "key")
    def test_empty(self): self.empty(f1, "key, digest, tool")

class ToolState(Case):
    cmd = "ledger-tool-state-max-length-breadth-report"
    cols = "tool, state, key, cost, digest"
    def test_breadth_secondary_ignored_columns(self):
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", """INSERT INTO tool_ledger VALUES
            ('tool-a','reserved','key-a',100,'digest-a'),
            ('t','','k','cost-ignored','digest-ignored'),
            ('tool-longer','bogus','key-longer',1234567,'zzz'),
            ('tb','s-long','bad x!',42,NULL),
            ('tc','zz',NULL,NULL,NULL)""")
        r = f2(self.path)
        self.assertEqual((r.entries, r.joined_entries, r.invalid_entries), (5, 5, 0))
        self.assertEqual((r.distinct_lengths, r.singleton_lengths), (5, 5))
        self.assertEqual((r.lengths_with_valid_key, r.lengths_with_invalid_key,
                          r.lengths_with_multiple_key_states), (3, 2, 0))
        self.cli(self.cmd, 5, ["key-a", "tool-a", "reserved", "digest-a"])
    def test_collision_max_not_sum(self):
        # Same max (8) via state, tool, and state again with a different
        # tool length; sums differ, long secondary key excluded.
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", """INSERT INTO tool_ledger VALUES
            ('tool-a','reserved','key-very-long-secondary',100,'digest-a'),
            ('tool-aaa','s','bad x!','cost-ignored','digest-very-long-ignored'),
            ('tool-aa','state-88',NULL,NULL,42)""")
        r = f2(self.path)
        self.assertEqual((r.distinct_lengths, r.multi_entry_lengths, r.max_entries_per_length), (1, 1, 3))
        self.assertEqual((r.lengths_with_valid_key, r.lengths_with_invalid_key,
                          r.lengths_with_multiple_key_states), (1, 1, 1))
    def test_invalid_strict(self):
        rows = ["('bad x!','reserved','key-a',100,'digest-a')", "('','reserved','key-a',100,'digest-a')",
                "(42,'reserved','key-a',100,'digest-a')", "(NULL,'reserved','key-a',100,'digest-a')",
                "(x'00','reserved','key-a',100,'digest-a')",
                "('tool-a',42,'key-a',100,'digest-a')", "('tool-a',NULL,'key-a',100,'digest-a')",
                "('tool-a',x'00','key-a',100,'digest-a')",
                "('bad x!',42,'key-a',100,'digest-a')"]
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", "INSERT INTO tool_ledger VALUES " + ",".join(rows))
        r = f2(self.path)
        self.assertEqual((r.entries, r.joined_entries, r.invalid_entries), (9, 0, 9))
        self.assertEqual(r.lengths_with_valid_key, 0)
        self.missing_malformed(f2, self.cmd, "tool")
    def test_empty(self): self.empty(f2, "tool, state, key")

class ToolCost(Case):
    cmd = "ledger-tool-cost-max-length-breadth-report"
    cols = "tool, cost, state, key, digest"
    def test_breadth_secondary_ignored_columns(self):
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", """INSERT INTO tool_ledger VALUES
            ('tool-a',100,'reserved','key-a','digest-a'),
            ('t',0,'','k','digest-ignored'),
            ('tool-longer',1234567,'bogus','key-longer','zzz'),
            ('tb',9,42,'bad x!',NULL),
            ('tool-ccc',55,'settled',NULL,NULL)""")
        r = f3(self.path)
        self.assertEqual((r.entries, r.joined_entries, r.invalid_entries), (5, 5, 0))
        self.assertEqual((r.distinct_lengths, r.singleton_lengths), (5, 5))
        self.assertEqual((r.lengths_with_known_state, r.lengths_with_other_text_state,
                          r.lengths_with_non_text_state,
                          r.lengths_with_multiple_state_states), (2, 2, 1, 0))
        self.cli(self.cmd, 5, ["key-a", "tool-a", "reserved", "digest-a"])
    def test_collision_max_not_sum(self):
        # Same max (8) via cost, tool, and both; sums differ and the very
        # long secondary state / ignored columns must not enter the maximum.
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", """INSERT INTO tool_ledger VALUES
            ('tool-a',12345678,'state-very-long-secondary','key-very-long-ignored','digest-very-long-ignored'),
            ('tool-aaa',9,'reserved','bad x!','d'),
            ('tool-aaa',12345678,'bogus',NULL,42)""")
        r = f3(self.path)
        self.assertEqual((r.distinct_lengths, r.multi_entry_lengths, r.max_entries_per_length), (1, 1, 3))
        self.assertEqual((r.lengths_with_known_state, r.lengths_with_other_text_state,
                          r.lengths_with_non_text_state,
                          r.lengths_with_multiple_state_states), (1, 1, 0, 1))
    def test_invalid_strict(self):
        rows = ["('bad x!',100,'reserved','key-a','digest-a')", "('',100,'reserved','key-a','digest-a')",
                "(42,100,'reserved','key-a','digest-a')", "(NULL,100,'reserved','key-a','digest-a')",
                "(x'00',100,'reserved','key-a','digest-a')",
                "('tool-a',-1,'reserved','key-a','digest-a')", "('tool-a','100','reserved','key-a','digest-a')",
                "('tool-a',1.5,'reserved','key-a','digest-a')", "('tool-a',NULL,'reserved','key-a','digest-a')",
                "('tool-a',x'00','reserved','key-a','digest-a')",
                "('bad x!',-1,'reserved','key-a','digest-a')"]
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", "INSERT INTO tool_ledger VALUES " + ",".join(rows))
        r = f3(self.path)
        self.assertEqual((r.entries, r.joined_entries, r.invalid_entries), (11, 0, 11))
        self.assertEqual(r.lengths_with_known_state, 0)
        self.missing_malformed(f3, self.cmd, "tool")
    def test_empty(self): self.empty(f3, "tool, cost, state")

if __name__ == "__main__":
    unittest.main()
