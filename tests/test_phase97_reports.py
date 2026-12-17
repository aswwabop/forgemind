"""Phase 97.1-97.3: max-length state/cost/digest singles."""
import io, json, os, sqlite3, tempfile, unittest
from contextlib import redirect_stderr, redirect_stdout
from forgemind.cli import main
from forgemind.coordination import (
    CoordinationError,
    coordination_ledger_state_max_length_breadth as f1,
    coordination_ledger_cost_max_length_breadth as f2,
    coordination_ledger_digest_max_length_breadth as f3)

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

class StateSingle(Case):
    cmd = "ledger-state-max-length-breadth-report"
    cols = "state, key, tool, cost, digest"
    def test_breadth_secondary_ignored_columns(self):
        # Empty and non-writer text states join by shape; lengths
        # 8/1/0/2/3 all distinct.
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", """INSERT INTO tool_ledger VALUES
            ('reserved','key-a','tool-a',100,'digest-a'),
            ('x','k','t','cost-ignored','digest-ignored'),
            ('','key-longer',42,NULL,NULL),
            ('ab','bad x!',NULL,NULL,NULL),
            ('abc',NULL,NULL,NULL,NULL)""")
        r = f1(self.path)
        self.assertEqual((r.entries, r.joined_entries, r.invalid_entries), (5, 5, 0))
        self.assertEqual((r.distinct_lengths, r.singleton_lengths), (5, 5))
        self.assertEqual((r.lengths_with_valid_key, r.lengths_with_invalid_key,
                          r.lengths_with_multiple_key_states), (3, 2, 0))
        self.cli(self.cmd, 5, ["key-a", "tool-a", "reserved", "digest-a"])
    def test_collision_same_length(self):
        # Same state length (8), different states; the very long
        # secondary key and ignored columns stay out of the grouping.
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", """INSERT INTO tool_ledger VALUES
            ('state-aa','key-very-long-secondary','tool-very-long-ignored','cost-ignored','digest-very-long-ignored'),
            ('state-bb','bad x!',NULL,NULL,NULL),
            ('state-cc',NULL,NULL,NULL,NULL)""")
        r = f1(self.path)
        self.assertEqual((r.distinct_lengths, r.multi_entry_lengths, r.max_entries_per_length), (1, 1, 3))
        self.assertEqual((r.lengths_with_valid_key, r.lengths_with_invalid_key,
                          r.lengths_with_multiple_key_states), (1, 1, 1))
    def test_invalid_strict(self):
        rows = ["(42,'key-a','tool-a',100,'digest-a')",
                "(1.5,'key-a','tool-a',100,'digest-a')",
                "(NULL,'key-a','tool-a',100,'digest-a')",
                "(x'00','key-a','tool-a',100,'digest-a')"]
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", "INSERT INTO tool_ledger VALUES " + ",".join(rows))
        r = f1(self.path)
        self.assertEqual((r.entries, r.joined_entries, r.invalid_entries), (4, 0, 4))
        self.assertEqual(r.lengths_with_valid_key, 0)
        self.missing_malformed(f1, self.cmd, "state")
    def test_empty(self): self.empty(f1, "state, key")

class CostSingle(Case):
    cmd = "ledger-cost-max-length-breadth-report"
    cols = "cost, key, tool, state, digest"
    def test_breadth_secondary_ignored_columns(self):
        # Digit lengths 3/1(zero)/7/2/4 all distinct.
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", """INSERT INTO tool_ledger VALUES
            (100,'key-a','tool-a','reserved','digest-a'),
            (0,'k','t','bogus','digest-ignored'),
            (1234567,'key-longer',42,NULL,NULL),
            (55,'bad x!',NULL,NULL,NULL),
            (1234,NULL,NULL,NULL,NULL)""")
        r = f2(self.path)
        self.assertEqual((r.entries, r.joined_entries, r.invalid_entries), (5, 5, 0))
        self.assertEqual((r.distinct_lengths, r.singleton_lengths), (5, 5))
        self.assertEqual((r.lengths_with_valid_key, r.lengths_with_invalid_key,
                          r.lengths_with_multiple_key_states), (3, 2, 0))
        self.cli(self.cmd, 5, ["key-a", "tool-a", "reserved", "digest-a"])
    def test_collision_same_digit_length(self):
        # Same digit length (3) incl. leading-digit variety; zero is
        # one digit in its own bucket; very long secondary/ignored
        # columns stay out.
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", """INSERT INTO tool_ledger VALUES
            (100,'key-very-long-secondary','tool-very-long-ignored','state-very-long-ignored','digest-very-long-ignored'),
            (999,'bad x!',NULL,NULL,NULL),
            (500,NULL,NULL,NULL,NULL),
            (0,'key-a',NULL,NULL,NULL)""")
        r = f2(self.path)
        self.assertEqual((r.distinct_lengths, r.multi_entry_lengths, r.max_entries_per_length), (2, 1, 3))
        self.assertEqual((r.lengths_with_valid_key, r.lengths_with_invalid_key,
                          r.lengths_with_multiple_key_states), (2, 1, 1))
    def test_invalid_strict(self):
        rows = ["(-1,'key-a','tool-a','reserved','digest-a')",
                "('100','key-a','tool-a','reserved','digest-a')",
                "(100.0,'key-a','tool-a','reserved','digest-a')",
                "(NULL,'key-a','tool-a','reserved','digest-a')",
                "(x'00','key-a','tool-a','reserved','digest-a')"]
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", "INSERT INTO tool_ledger VALUES " + ",".join(rows))
        r = f2(self.path)
        self.assertEqual((r.entries, r.joined_entries, r.invalid_entries), (5, 0, 5))
        self.assertEqual(r.lengths_with_valid_key, 0)
        self.missing_malformed(f2, self.cmd, "cost")
    def test_empty(self): self.empty(f2, "cost, key")

class DigestSingle(Case):
    cmd = "ledger-digest-max-length-breadth-report"
    cols = "digest, tool, key, state, cost"
    def test_breadth_secondary_ignored_columns(self):
        # Empty and non-hex text digests join by shape; lengths
        # 8/1/0/2/3 all distinct.
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", """INSERT INTO tool_ledger VALUES
            ('digest-a','tool-a','key-a','reserved',100),
            ('z','t','k','bogus','cost-ignored'),
            ('','tool-longer',42,NULL,NULL),
            ('ab','bad x!',NULL,NULL,NULL),
            ('abc',NULL,NULL,NULL,NULL)""")
        r = f3(self.path)
        self.assertEqual((r.entries, r.joined_entries, r.invalid_entries), (5, 5, 0))
        self.assertEqual((r.distinct_lengths, r.singleton_lengths), (5, 5))
        self.assertEqual((r.lengths_with_valid_tool, r.lengths_with_invalid_tool,
                          r.lengths_with_multiple_tool_states), (3, 2, 0))
        self.cli(self.cmd, 5, ["key-a", "tool-a", "reserved", "digest-a"])
    def test_collision_same_length(self):
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", """INSERT INTO tool_ledger VALUES
            ('digest-a','tool-very-long-secondary','key-very-long-ignored','state-very-long-ignored','cost-ignored'),
            ('digest-b','bad x!',NULL,NULL,NULL),
            ('digest-c',NULL,NULL,NULL,NULL)""")
        r = f3(self.path)
        self.assertEqual((r.distinct_lengths, r.multi_entry_lengths, r.max_entries_per_length), (1, 1, 3))
        self.assertEqual((r.lengths_with_valid_tool, r.lengths_with_invalid_tool,
                          r.lengths_with_multiple_tool_states), (1, 1, 1))
    def test_invalid_strict(self):
        rows = ["(42,'tool-a','key-a','reserved',100)",
                "(1.5,'tool-a','key-a','reserved',100)",
                "(NULL,'tool-a','key-a','reserved',100)",
                "(x'00','tool-a','key-a','reserved',100)"]
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", "INSERT INTO tool_ledger VALUES " + ",".join(rows))
        r = f3(self.path)
        self.assertEqual((r.entries, r.joined_entries, r.invalid_entries), (4, 0, 4))
        self.assertEqual(r.lengths_with_valid_tool, 0)
        self.missing_malformed(f3, self.cmd, "digest")
    def test_empty(self): self.empty(f3, "digest, tool")

if __name__ == "__main__":
    unittest.main()
