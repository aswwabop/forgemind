"""Phase 95.1-95.3: max-length pairs III (tool+digest, state+cost, state+digest)."""
import io, json, os, sqlite3, tempfile, unittest
from contextlib import redirect_stderr, redirect_stdout
from forgemind.cli import main
from forgemind.coordination import (
    CoordinationError,
    coordination_ledger_tool_digest_max_length_breadth as f1,
    coordination_ledger_state_cost_max_length_breadth as f2,
    coordination_ledger_state_digest_max_length_breadth as f3)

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

class ToolDigest(Case):
    cmd = "ledger-tool-digest-max-length-breadth-report"
    cols = "tool, digest, key, state, cost"
    def test_breadth_secondary_ignored_columns(self):
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", """INSERT INTO tool_ledger VALUES
            ('tool-a','digest-a','key-a','reserved',100),
            ('t','','k','state-ignored','cost-ignored'),
            ('tool-longer','zzz','key-longer','bogus',1234567),
            ('tb','digest-longg','bad x!',42,NULL),
            ('tc','zz',NULL,NULL,NULL)""")
        r = f1(self.path)
        self.assertEqual((r.entries, r.joined_entries, r.invalid_entries), (5, 5, 0))
        self.assertEqual((r.distinct_lengths, r.singleton_lengths), (5, 5))
        self.assertEqual((r.lengths_with_valid_key, r.lengths_with_invalid_key,
                          r.lengths_with_multiple_key_states), (3, 2, 0))
        self.cli(self.cmd, 5, ["key-a", "tool-a", "reserved", "digest-a"])
    def test_collision_max_not_sum(self):
        # Same max (8) via tool, digest, and both; sums differ and the very
        # long secondary key / ignored columns must not enter the maximum.
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", """INSERT INTO tool_ledger VALUES
            ('tool-aaa','d','key-very-long-secondary','state-very-long-ignored','cost-ignored'),
            ('t','digest88','bad x!',NULL,42),
            ('tool-aa','digest88',NULL,NULL,NULL)""")
        r = f1(self.path)
        self.assertEqual((r.distinct_lengths, r.multi_entry_lengths, r.max_entries_per_length), (1, 1, 3))
        self.assertEqual((r.lengths_with_valid_key, r.lengths_with_invalid_key,
                          r.lengths_with_multiple_key_states), (1, 1, 1))
    def test_invalid_strict(self):
        rows = ["('bad x!','digest-a','key-a','reserved',100)", "('','digest-a','key-a','reserved',100)",
                "(42,'digest-a','key-a','reserved',100)", "(NULL,'digest-a','key-a','reserved',100)",
                "(x'00','digest-a','key-a','reserved',100)",
                "('tool-a',42,'key-a','reserved',100)", "('tool-a',NULL,'key-a','reserved',100)",
                "('tool-a',x'00','key-a','reserved',100)",
                "('bad x!',42,'key-a','reserved',100)"]
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", "INSERT INTO tool_ledger VALUES " + ",".join(rows))
        r = f1(self.path)
        self.assertEqual((r.entries, r.joined_entries, r.invalid_entries), (9, 0, 9))
        self.assertEqual(r.lengths_with_valid_key, 0)
        self.missing_malformed(f1, self.cmd, "tool")
    def test_empty(self): self.empty(f1, "tool, digest, key")

class StateCost(Case):
    cmd = "ledger-state-cost-max-length-breadth-report"
    cols = "state, cost, tool, key, digest"
    def test_breadth_secondary_ignored_columns(self):
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", """INSERT INTO tool_ledger VALUES
            ('reserved',100,'tool-a','key-a','digest-a'),
            ('',0,'t','k','digest-ignored'),
            ('bogus',1234567,'tool-longer','key-longer','zzz'),
            ('s-long',9,'bad x!','bad x!',42),
            ('zz',55,NULL,NULL,NULL)""")
        r = f2(self.path)
        self.assertEqual((r.entries, r.joined_entries, r.invalid_entries), (5, 5, 0))
        self.assertEqual((r.distinct_lengths, r.singleton_lengths), (5, 5))
        self.assertEqual((r.lengths_with_valid_tool, r.lengths_with_invalid_tool,
                          r.lengths_with_multiple_tool_states), (3, 2, 0))
        self.cli(self.cmd, 5, ["key-a", "tool-a", "reserved", "digest-a"])
    def test_collision_max_not_sum(self):
        # Same max (8) via state, cost, and both; sums differ, zero cost is
        # one digit, and the very long secondary tool is excluded.
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", """INSERT INTO tool_ledger VALUES
            ('state-88',0,'tool-very-long-secondary','key-very-long-ignored','digest-very-long-ignored'),
            ('s',12345678,'bad x!',NULL,42),
            ('state-aa',12345678,NULL,NULL,NULL)""")
        r = f2(self.path)
        self.assertEqual((r.distinct_lengths, r.multi_entry_lengths, r.max_entries_per_length), (1, 1, 3))
        self.assertEqual((r.lengths_with_valid_tool, r.lengths_with_invalid_tool,
                          r.lengths_with_multiple_tool_states), (1, 1, 1))
    def test_invalid_strict(self):
        rows = ["(42,100,'tool-a','key-a','digest-a')", "(NULL,100,'tool-a','key-a','digest-a')",
                "(x'00',100,'tool-a','key-a','digest-a')",
                "('reserved',-1,'tool-a','key-a','digest-a')", "('reserved','100','tool-a','key-a','digest-a')",
                "('reserved',1.5,'tool-a','key-a','digest-a')", "('reserved',NULL,'tool-a','key-a','digest-a')",
                "('reserved',x'00','tool-a','key-a','digest-a')",
                "(42,-1,'tool-a','key-a','digest-a')"]
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", "INSERT INTO tool_ledger VALUES " + ",".join(rows))
        r = f2(self.path)
        self.assertEqual((r.entries, r.joined_entries, r.invalid_entries), (9, 0, 9))
        self.assertEqual(r.lengths_with_valid_tool, 0)
        self.missing_malformed(f2, self.cmd, "state")
    def test_empty(self): self.empty(f2, "state, cost, tool")

class StateDigest(Case):
    cmd = "ledger-state-digest-max-length-breadth-report"
    cols = "state, digest, key, tool, cost"
    def test_breadth_secondary_ignored_columns(self):
        # Includes the zero bucket: empty state with empty digest.
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", """INSERT INTO tool_ledger VALUES
            ('reserved','digest-a','key-a','tool-a',100),
            ('','','k','t','cost-ignored'),
            ('bogus','zzz','key-longer','tool-longer',1234567),
            ('s-long','digest-longg','bad x!',42,NULL),
            ('zz','zz',NULL,NULL,NULL)""")
        r = f3(self.path)
        self.assertEqual((r.entries, r.joined_entries, r.invalid_entries), (5, 5, 0))
        self.assertEqual((r.distinct_lengths, r.singleton_lengths), (5, 5))
        self.assertEqual((r.lengths_with_valid_key, r.lengths_with_invalid_key,
                          r.lengths_with_multiple_key_states), (3, 2, 0))
        self.cli(self.cmd, 5, ["key-a", "tool-a", "reserved", "digest-a"])
    def test_collision_max_not_sum(self):
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", """INSERT INTO tool_ledger VALUES
            ('state-88','d','key-very-long-secondary','tool-very-long-ignored','cost-ignored'),
            ('s','digest88','bad x!',NULL,42),
            ('state-aa','digest88',NULL,NULL,NULL)""")
        r = f3(self.path)
        self.assertEqual((r.distinct_lengths, r.multi_entry_lengths, r.max_entries_per_length), (1, 1, 3))
        self.assertEqual((r.lengths_with_valid_key, r.lengths_with_invalid_key,
                          r.lengths_with_multiple_key_states), (1, 1, 1))
    def test_invalid_strict(self):
        rows = ["(42,'digest-a','key-a','tool-a',100)", "(NULL,'digest-a','key-a','tool-a',100)",
                "(x'00','digest-a','key-a','tool-a',100)",
                "('reserved',42,'key-a','tool-a',100)", "('reserved',NULL,'key-a','tool-a',100)",
                "('reserved',x'00','key-a','tool-a',100)",
                "(42,42,'key-a','tool-a',100)"]
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", "INSERT INTO tool_ledger VALUES " + ",".join(rows))
        r = f3(self.path)
        self.assertEqual((r.entries, r.joined_entries, r.invalid_entries), (7, 0, 7))
        self.assertEqual(r.lengths_with_valid_key, 0)
        self.missing_malformed(f3, self.cmd, "state")
    def test_empty(self): self.empty(f3, "state, digest, key")

if __name__ == "__main__":
    unittest.main()
