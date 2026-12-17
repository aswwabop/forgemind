"""Phase 90.1-90.3: max-length triples II (key+tool+cost/digest, key+state+cost)."""
import io, json, os, sqlite3, tempfile, unittest
from contextlib import redirect_stderr, redirect_stdout
from forgemind.cli import main
from forgemind.coordination import (
    CoordinationError,
    coordination_ledger_key_tool_cost_max_length_breadth as f1,
    coordination_ledger_key_tool_digest_max_length_breadth as f2,
    coordination_ledger_key_state_cost_max_length_breadth as f3)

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


class KeyToolCost(Case):
    cmd = "ledger-key-tool-cost-max-length-breadth-report"
    cols = "key, tool, cost, state, digest"
    def test_breadth_secondary_digest_ignored(self):
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", """INSERT INTO tool_ledger VALUES
            ('key-a','tool-a',100,'reserved','abc'),
            ('k','t',0,'',''),
            ('key-longer','tool-longer',1234567,'bogus','zzz'),
            ('kb','tb',9,'s-long',42),
            ('kcc','tc',55,NULL,NULL)""")
        r = f1(self.path)
        self.assertEqual((r.entries, r.joined_entries, r.invalid_entries), (5, 5, 0))
        self.assertEqual((r.distinct_lengths, r.singleton_lengths), (5, 5))
        self.assertEqual((r.lengths_with_known_state, r.lengths_with_other_text_state,
                          r.lengths_with_non_text_state, r.lengths_with_multiple_state_states), (1, 3, 1, 0))
        self.cli(self.cmd, 5, ["key-a", "tool-a", "reserved", "abc"])
    def test_collision_max_not_sum(self):
        # Same max (8) via tool, key, and cost; sums differ and the very
        # long secondary state must not enter the maximum.
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", """INSERT INTO tool_ledger VALUES
            ('key-a','tool-aaa',100,'state-very-long-secondary','x'),
            ('key-aaaa','t',9,'reserved','x'),
            ('k','t',12345678,42,'x')""")
        r = f1(self.path)
        self.assertEqual((r.distinct_lengths, r.multi_entry_lengths, r.max_entries_per_length), (1, 1, 3))
        self.assertEqual((r.lengths_with_known_state, r.lengths_with_other_text_state,
                          r.lengths_with_non_text_state, r.lengths_with_multiple_state_states), (1, 1, 1, 1))
    def test_invalid_strict(self):
        rows = ["('bad x!','tool-a',100,'reserved','abc')", "('','tool-a',100,'reserved','abc')",
                "(42,'tool-a',100,'reserved','abc')", "(NULL,'tool-a',100,'reserved','abc')",
                "('key-a','bad x!',100,'reserved','abc')", "('key-a','',100,'reserved','abc')",
                "('key-a',42,100,'reserved','abc')", "('key-a',NULL,100,'reserved','abc')",
                "('key-a','tool-a',-1,'reserved','abc')", "('key-a','tool-a','100','reserved','abc')",
                "('key-a','tool-a',1.5,'reserved','abc')", "('key-a','tool-a',NULL,'reserved','abc')",
                "('key-a','tool-a',x'00','reserved','abc')"]
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", "INSERT INTO tool_ledger VALUES " + ",".join(rows))
        r = f1(self.path)
        self.assertEqual((r.entries, r.joined_entries, r.invalid_entries), (13, 0, 13))
        self.assertEqual(r.lengths_with_known_state, 0)
        self.missing_malformed(f1, self.cmd, "key, tool")
    def test_empty(self): self.empty(f1, "key, tool, cost, state")

class KeyToolDigest(Case):
    cmd = "ledger-key-tool-digest-max-length-breadth-report"
    cols = "key, tool, digest, cost, state"
    def test_breadth_secondary_state_ignored(self):
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", """INSERT INTO tool_ledger VALUES
            ('key-a','tool-a','abc',100,'reserved'),
            ('k','t','',0,''),
            ('key-longer','tool-longer','zzz',1234567,'bogus'),
            ('kb','tb','d',-1,42),
            ('kcc','tc','wxyz','55',NULL)""")
        r = f2(self.path)
        self.assertEqual((r.entries, r.joined_entries, r.invalid_entries), (5, 5, 0))
        self.assertEqual((r.distinct_lengths, r.singleton_lengths), (5, 5))
        self.assertEqual((r.lengths_with_valid_cost, r.lengths_with_invalid_cost,
                          r.lengths_with_multiple_cost_states), (3, 2, 0))
        self.cli(self.cmd, 5, ["key-a", "tool-a", "reserved", "abc"])
    def test_collision_max_not_sum(self):
        # Same max (8) via tool, key, and digest; the very long ignored
        # state must not affect the report at all.
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", """INSERT INTO tool_ledger VALUES
            ('key-a','tool-aaa','abc',100,'x'),
            ('key-aaaa','t','d',-1,'state-very-long-ignored'),
            ('k','t','digest-8',0,42)""")
        r = f2(self.path)
        self.assertEqual((r.distinct_lengths, r.multi_entry_lengths, r.max_entries_per_length), (1, 1, 3))
        self.assertEqual((r.lengths_with_valid_cost, r.lengths_with_invalid_cost,
                          r.lengths_with_multiple_cost_states), (1, 1, 1))
    def test_invalid_strict(self):
        rows = ["('bad x!','tool-a','abc',100,'reserved')", "('','tool-a','abc',100,'reserved')",
                "(42,'tool-a','abc',100,'reserved')", "(NULL,'tool-a','abc',100,'reserved')",
                "('key-a','bad x!','abc',100,'reserved')", "('key-a','','abc',100,'reserved')",
                "('key-a',42,'abc',100,'reserved')", "('key-a',NULL,'abc',100,'reserved')",
                "('key-a','tool-a',42,100,'reserved')", "('key-a','tool-a',NULL,100,'reserved')",
                "('key-a','tool-a',x'00',100,'reserved')"]
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", "INSERT INTO tool_ledger VALUES " + ",".join(rows))
        r = f2(self.path)
        self.assertEqual((r.entries, r.joined_entries, r.invalid_entries), (11, 0, 11))
        self.assertEqual(r.lengths_with_valid_cost, 0)
        self.missing_malformed(f2, self.cmd, "key, tool")
    def test_empty(self): self.empty(f2, "key, tool, digest, cost")

class KeyStateCost(Case):
    cmd = "ledger-key-state-cost-max-length-breadth-report"
    cols = "key, state, cost, tool, digest"
    def test_breadth_secondary_digest_ignored(self):
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", """INSERT INTO tool_ledger VALUES
            ('key-a','reserved',100,'tool-a','abc'),
            ('k','',0,'t',''),
            ('key-longer','bogus',1234567,'tool-longer','zzz'),
            ('kb','s-long',9,'bad x!',42),
            ('kc','zz',55,NULL,NULL)""")
        r = f3(self.path)
        self.assertEqual((r.entries, r.joined_entries, r.invalid_entries), (5, 5, 0))
        self.assertEqual((r.distinct_lengths, r.singleton_lengths), (5, 5))
        self.assertEqual((r.lengths_with_valid_tool, r.lengths_with_invalid_tool,
                          r.lengths_with_multiple_tool_states), (3, 2, 0))
        self.cli(self.cmd, 5, ["key-a", "tool-a", "reserved", "abc"])
    def test_collision_max_not_sum(self):
        # Same max (8) via state, key, and state+cost; sums differ and
        # the very long secondary tool must not enter the maximum.
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", """INSERT INTO tool_ledger VALUES
            ('key-a','reserved',100,'tool-very-long-secondary','x'),
            ('key-aaaa','s',9,'bad x!','x'),
            ('k','state-8x',12345678,NULL,42)""")
        r = f3(self.path)
        self.assertEqual((r.distinct_lengths, r.multi_entry_lengths, r.max_entries_per_length), (1, 1, 3))
        self.assertEqual((r.lengths_with_valid_tool, r.lengths_with_invalid_tool,
                          r.lengths_with_multiple_tool_states), (1, 1, 1))
    def test_invalid_strict(self):
        rows = ["('bad x!','reserved',100,'tool-a','abc')", "('','reserved',100,'tool-a','abc')",
                "(42,'reserved',100,'tool-a','abc')", "(NULL,'reserved',100,'tool-a','abc')",
                "('key-a',42,100,'tool-a','abc')", "('key-a',NULL,100,'tool-a','abc')",
                "('key-a',x'00',100,'tool-a','abc')",
                "('key-a','reserved',-1,'tool-a','abc')", "('key-a','reserved','100','tool-a','abc')",
                "('key-a','reserved',1.5,'tool-a','abc')", "('key-a','reserved',NULL,'tool-a','abc')"]
        self.raw(f"CREATE TABLE tool_ledger({self.cols})", "INSERT INTO tool_ledger VALUES " + ",".join(rows))
        r = f3(self.path)
        self.assertEqual((r.entries, r.joined_entries, r.invalid_entries), (11, 0, 11))
        self.assertEqual(r.lengths_with_valid_tool, 0)
        self.missing_malformed(f3, self.cmd, "key, state")
    def test_empty(self): self.empty(f3, "key, state, cost, tool")

if __name__ == "__main__":
    unittest.main()
