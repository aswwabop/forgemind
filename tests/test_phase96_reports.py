"""Phase 96.1-96.3: max-length cost+digest pair, key/tool singles."""
import io, json, os, sqlite3, tempfile, unittest
from contextlib import redirect_stderr, redirect_stdout
from forgemind.cli import main
from forgemind.coordination import (
    CoordinationError,
    coordination_ledger_cost_digest_max_length_breadth as f1,
    coordination_ledger_key_max_length_breadth as f2,
    coordination_ledger_tool_max_length_breadth as f3)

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

class CostDigest(Case):
    cmd = "ledger-cost-digest-max-length-breadth-report"
    cols = "cost, digest, key, tool, state"
    def test_breadth_secondary_ignored_columns(self):
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", """INSERT INTO tool_ledger VALUES
            (100,'digest-a','key-a','tool-a','reserved'),
            (0,'','k','t','bogus'),
            (1234567,'zzz','key-longer','tool-longer',42),
            (9,'digest-longg','bad x!',NULL,NULL),
            (55,'zz',NULL,NULL,NULL)""")
        r = f1(self.path)
        self.assertEqual((r.entries, r.joined_entries, r.invalid_entries), (5, 5, 0))
        self.assertEqual((r.distinct_lengths, r.singleton_lengths), (5, 5))
        self.assertEqual((r.lengths_with_valid_key, r.lengths_with_invalid_key,
                          r.lengths_with_multiple_key_states), (3, 2, 0))
        self.cli(self.cmd, 5, ["key-a", "tool-a", "reserved", "digest-a"])
    def test_collision_max_not_sum(self):
        # Same max (8) via digest, cost, and both; sums differ, zero cost is
        # one digit, and the very long secondary key / ignored columns are
        # excluded from the maximum.
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", """INSERT INTO tool_ledger VALUES
            (0,'digest88','key-very-long-secondary','tool-very-long-ignored','state-very-long-ignored'),
            (12345678,'d','bad x!',NULL,42),
            (12345678,'digest88',NULL,NULL,NULL)""")
        r = f1(self.path)
        self.assertEqual((r.distinct_lengths, r.multi_entry_lengths, r.max_entries_per_length), (1, 1, 3))
        self.assertEqual((r.lengths_with_valid_key, r.lengths_with_invalid_key,
                          r.lengths_with_multiple_key_states), (1, 1, 1))
    def test_invalid_strict(self):
        rows = ["(-1,'digest-a','key-a','tool-a','reserved')", "('100','digest-a','key-a','tool-a','reserved')",
                "(1.5,'digest-a','key-a','tool-a','reserved')", "(NULL,'digest-a','key-a','tool-a','reserved')",
                "(x'00','digest-a','key-a','tool-a','reserved')",
                "(100,42,'key-a','tool-a','reserved')", "(100,NULL,'key-a','tool-a','reserved')",
                "(100,x'00','key-a','tool-a','reserved')",
                "(-1,42,'key-a','tool-a','reserved')"]
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", "INSERT INTO tool_ledger VALUES " + ",".join(rows))
        r = f1(self.path)
        self.assertEqual((r.entries, r.joined_entries, r.invalid_entries), (9, 0, 9))
        self.assertEqual(r.lengths_with_valid_key, 0)
        self.missing_malformed(f1, self.cmd, "cost")
    def test_empty(self): self.empty(f1, "cost, digest, key")

class KeySingle(Case):
    cmd = "ledger-key-max-length-breadth-report"
    cols = "key, tool, state, cost, digest"
    def test_breadth_secondary_ignored_columns(self):
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", """INSERT INTO tool_ledger VALUES
            ('key-a','tool-a','reserved',100,'digest-a'),
            ('k','t','bogus','cost-ignored','digest-ignored'),
            ('key-longer','tool-longer',42,NULL,NULL),
            ('kb','bad x!',NULL,NULL,NULL),
            ('kcd',NULL,NULL,NULL,NULL)""")
        r = f2(self.path)
        self.assertEqual((r.entries, r.joined_entries, r.invalid_entries), (5, 5, 0))
        self.assertEqual((r.distinct_lengths, r.singleton_lengths), (5, 5))
        self.assertEqual((r.lengths_with_valid_tool, r.lengths_with_invalid_tool,
                          r.lengths_with_multiple_tool_states), (3, 2, 0))
        self.cli(self.cmd, 5, ["key-a", "tool-a", "reserved", "digest-a"])
    def test_collision_same_length(self):
        # Same key length (8); the very long secondary tool and ignored
        # columns must not enter the grouping.
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", """INSERT INTO tool_ledger VALUES
            ('key-aaaa','tool-very-long-secondary','state-very-long-ignored','cost-ignored','digest-very-long-ignored'),
            ('key-bbbb','bad x!',NULL,NULL,NULL),
            ('key-cccc',NULL,NULL,NULL,NULL)""")
        r = f2(self.path)
        self.assertEqual((r.distinct_lengths, r.multi_entry_lengths, r.max_entries_per_length), (1, 1, 3))
        self.assertEqual((r.lengths_with_valid_tool, r.lengths_with_invalid_tool,
                          r.lengths_with_multiple_tool_states), (1, 1, 1))
    def test_invalid_strict(self):
        rows = ["('bad x!','tool-a','reserved',100,'digest-a')", "('','tool-a','reserved',100,'digest-a')",
                "(42,'tool-a','reserved',100,'digest-a')", "(NULL,'tool-a','reserved',100,'digest-a')",
                "(x'00','tool-a','reserved',100,'digest-a')"]
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", "INSERT INTO tool_ledger VALUES " + ",".join(rows))
        r = f2(self.path)
        self.assertEqual((r.entries, r.joined_entries, r.invalid_entries), (5, 0, 5))
        self.assertEqual(r.lengths_with_valid_tool, 0)
        self.missing_malformed(f2, self.cmd, "key")
    def test_empty(self): self.empty(f2, "key, tool")

class ToolSingle(Case):
    cmd = "ledger-tool-max-length-breadth-report"
    cols = "tool, key, state, cost, digest"
    def test_breadth_secondary_ignored_columns(self):
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", """INSERT INTO tool_ledger VALUES
            ('tool-a','key-a','reserved',100,'digest-a'),
            ('t','k','bogus','cost-ignored','digest-ignored'),
            ('tool-longer','key-longer',42,NULL,NULL),
            ('tb','bad x!',NULL,NULL,NULL),
            ('tcd',NULL,NULL,NULL,NULL)""")
        r = f3(self.path)
        self.assertEqual((r.entries, r.joined_entries, r.invalid_entries), (5, 5, 0))
        self.assertEqual((r.distinct_lengths, r.singleton_lengths), (5, 5))
        self.assertEqual((r.lengths_with_valid_key, r.lengths_with_invalid_key,
                          r.lengths_with_multiple_key_states), (3, 2, 0))
        self.cli(self.cmd, 5, ["key-a", "tool-a", "reserved", "digest-a"])
    def test_collision_same_length(self):
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", """INSERT INTO tool_ledger VALUES
            ('tool-aaa','key-very-long-secondary','state-very-long-ignored','cost-ignored','digest-very-long-ignored'),
            ('tool-bbb','bad x!',NULL,NULL,NULL),
            ('tool-ccc',NULL,NULL,NULL,NULL)""")
        r = f3(self.path)
        self.assertEqual((r.distinct_lengths, r.multi_entry_lengths, r.max_entries_per_length), (1, 1, 3))
        self.assertEqual((r.lengths_with_valid_key, r.lengths_with_invalid_key,
                          r.lengths_with_multiple_key_states), (1, 1, 1))
    def test_invalid_strict(self):
        rows = ["('bad x!','key-a','reserved',100,'digest-a')", "('','key-a','reserved',100,'digest-a')",
                "(42,'key-a','reserved',100,'digest-a')", "(NULL,'key-a','reserved',100,'digest-a')",
                "(x'00','key-a','reserved',100,'digest-a')"]
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", "INSERT INTO tool_ledger VALUES " + ",".join(rows))
        r = f3(self.path)
        self.assertEqual((r.entries, r.joined_entries, r.invalid_entries), (5, 0, 5))
        self.assertEqual(r.lengths_with_valid_key, 0)
        self.missing_malformed(f3, self.cmd, "tool")
    def test_empty(self): self.empty(f3, "tool, key")

if __name__ == "__main__":
    unittest.main()
