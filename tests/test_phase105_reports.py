"""Phase 105.1-105.3: key+tool+cost max-length + both/start/seconds windows."""
import io, json, os, sqlite3, tempfile, unittest
from contextlib import redirect_stderr, redirect_stdout
from forgemind.cli import main
from forgemind.coordination import (
    CoordinationError,
    coordination_ledger_key_tool_cost_window_start_window_seconds_max_length_breadth as f1,
    coordination_ledger_key_tool_cost_window_start_max_length_breadth as f2,
    coordination_ledger_key_tool_cost_window_seconds_max_length_breadth as f3)

def run_cli(*argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = main(list(argv))
    text = out.getvalue() or err.getvalue()
    return code, json.loads(text) if text.strip() else {}, text

COLS = "key, tool, cost, state, digest, window_start, window_seconds"
# Joined maxima 6/1/11/10-or-8/5 across variants (zero cost,
# zero start and sub-second join; state is secondary only, its
# length never enters the maximum; digest is not selected);
# 2 lifetime rows.
JOINED = """
                ('key-a','tool-a',100,'reserved','ddd',100,60),
                ('k','t',0,'','',0,0.5),
                ('key-longer','tool-longer',1234567,'bogus','dddd',1000000,1000),
                ('kb','tb',9,'s-very-longg','dddd',9999999999,31622400),
                ('key-c','t-c',55,'zz','zz',99.9,100),
                ('key-a','tool-a',100,'reserved','ddd',NULL,NULL),
                (42,42,42,42,42,NULL,NULL),"""
# 4 invalid per grouped column x3 = 12 (state invalidity is
# secondary only, never invalid_entries).
INVALID = """
                ('bad x!','tool-a',100,'reserved','ddd',100,60),
                ('','tool-a',100,'reserved','ddd',100,60),
                (42,'tool-a',100,'reserved','ddd',100,60),
                (NULL,'tool-a',100,'reserved','ddd',100,60),
                ('key-a','bad x!',100,'reserved','ddd',100,60),
                ('key-a','',100,'reserved','ddd',100,60),
                ('key-a',42,100,'reserved','ddd',100,60),
                ('key-a',NULL,100,'reserved','ddd',100,60),
                ('key-a','tool-a',-1,'reserved','ddd',100,60),
                ('key-a','tool-a','100','reserved','ddd',100,60),
                ('key-a','tool-a',100.0,'reserved','ddd',100,60),
                ('key-a','tool-a',NULL,'reserved','ddd',100,60),"""
# 9 invalid windows: one-NULL x2, zero seconds, 366d+1s,
# negative/text/infinite start, text/infinite seconds. The
# excluded window column is validated too, so all 9 are invalid
# in every variant.
P = "'key-a','tool-a',100,'reserved','ddd'"
WINDOW_TAIL = ",".join([
    f"({P},NULL,60)", f"({P},100,NULL)", f"({P},100,0)",
    f"({P},100,31622401)", f"({P},-1,60)", f"({P},'100',60)",
    f"({P},100,'60')", f"({P},9e999,60)", f"({P},100,9e999)"])
LONG_STATE = "s" * 30  # secondary only, never in the maximum

class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "coord.db")
    def tearDown(self): self.tmp.cleanup()
    def raw(self, *stmts, path=None):
        conn = sqlite3.connect(path or self.path)
        for sql in stmts: conn.execute(sql)
        conn.commit(); conn.close()
    def breadth(self, fn, cmd):
        self.raw(f"CREATE TABLE tool_ledger({COLS})",
                 f"INSERT INTO tool_ledger VALUES{JOINED}{INVALID}\n{WINDOW_TAIL}")
        r = fn(self.path)
        self.assertEqual((r.entries, r.joined_entries, r.lifetime_entries,
                          r.invalid_entries), (28, 5, 2, 21))
        self.assertEqual(r.joined_entries + r.lifetime_entries
                         + r.invalid_entries, r.entries)
        self.assertEqual((r.distinct_lengths, r.singleton_lengths,
                          r.multi_entry_lengths,
                          r.entries_in_multi_entry_lengths,
                          r.max_entries_per_length), (5, 5, 0, 0, 1))
        self.assertEqual((r.lengths_with_known_state,
                          r.lengths_with_other_text_state,
                          r.lengths_with_non_text_state,
                          r.lengths_with_multiple_state_states), (1, 4, 0, 0))
        self.assertFalse(r.legacy)
        code, payload, text = run_cli("coordination", "--db", self.path, cmd)
        self.assertEqual(code, 0); self.assertEqual(payload["entries"], 28)
        self.assertTrue(payload["snapshot"])
        for v in ("key-a", "tool-longer", "s-very-longg", "9999999999"):
            self.assertNotIn(v, text)
    def legacy(self, fn):
        # No window columns and no digest column: digest is
        # never selected, legacy rows are all lifetime.
        self.raw("CREATE TABLE tool_ledger(key, tool, cost, state)",
                 "INSERT INTO tool_ledger VALUES ('key-a','tool-a',100,'reserved'), (42,42,42,42)")
        r = fn(self.path)
        self.assertTrue(r.legacy)
        self.assertEqual((r.entries, r.joined_entries, r.lifetime_entries,
                          r.invalid_entries, r.distinct_lengths,
                          r.lengths_with_known_state,
                          r.lengths_with_other_text_state,
                          r.lengths_with_non_text_state), (2, 0, 2, 0, 0, 0, 0, 0))
    def empty_missing(self, fn, cmd):
        self.raw("CREATE TABLE unrelated(x)")
        self.assertTrue(all(v in (0, False) for v in vars(fn(self.path)).values()))
        self.raw(f"CREATE TABLE tool_ledger({COLS})")
        self.assertTrue(all(v in (0, False) for v in vars(fn(self.path)).values()))
        missing = os.path.join(self.tmp.name, "nope.db")
        with self.assertRaises(CoordinationError) as c: fn(missing)
        self.assertEqual(c.exception.code, "coordination_db_missing")
        self.assertFalse(os.path.exists(missing))
        self.assertEqual(run_cli("coordination", "--db", missing, cmd)[0], 2)
        self.assertFalse(os.path.exists(missing))
        garbage = os.path.join(self.tmp.name, "g.db")
        with open(garbage, "wb") as fh: fh.write(b"not sqlite" * 16)
        with self.assertRaises(CoordinationError) as c: fn(garbage)
        self.assertEqual(c.exception.code, "coordination_db_unavailable")
        partial = os.path.join(self.tmp.name, "p.db")
        self.raw("CREATE TABLE tool_ledger(key, tool, window_start, window_seconds)",
                 path=partial)
        with self.assertRaises(CoordinationError) as c: fn(partial)
        self.assertEqual(c.exception.code, "coordination_db_unavailable")
        self.assertEqual(run_cli("coordination", "--db", partial, cmd)[0], 2)

class BothWindows(Case):
    cmd = "ledger-key-tool-cost-window-start-window-seconds-max-length-breadth-report"
    def test_breadth(self): self.breadth(f1, self.cmd)
    def test_collision_max_not_sum(self):
        # Max 8 reached via cost digits, window-start digits and
        # window-seconds digits respectively; sums all differ.
        # The overlong other-text secondary state neither enters
        # the maximum nor invalidates; known/other/non-text
        # categories share the bucket.
        self.raw(f"CREATE TABLE tool_ledger({COLS})", f"""INSERT INTO tool_ledger VALUES
            ('key-a','tool-a',12345678,'{LONG_STATE}','d',100,10),
            ('key-bb','tool-bb',10,'reserved','d',99999999,100),
            ('key-c','tool-c',10,42,'d',99.9,10000000)""")
        r = f1(self.path)
        self.assertEqual((r.entries, r.joined_entries, r.invalid_entries), (3, 3, 0))
        self.assertEqual((r.distinct_lengths, r.multi_entry_lengths,
                          r.max_entries_per_length), (1, 1, 3))
        self.assertEqual((r.lengths_with_known_state,
                          r.lengths_with_other_text_state,
                          r.lengths_with_non_text_state,
                          r.lengths_with_multiple_state_states), (1, 1, 1, 1))
    def test_legacy(self): self.legacy(f1)
    def test_empty_missing(self): self.empty_missing(f1, self.cmd)

class StartOnly(Case):
    cmd = "ledger-key-tool-cost-window-start-max-length-breadth-report"
    def test_breadth(self): self.breadth(f2, self.cmd)
    def test_collision_and_seconds_excluded(self):
        # Three rows max 8 (cost digits / start digits / start
        # digits); two rows max 5 although seconds digits are
        # 8 vs 2, which proves seconds length is excluded
        # (validity still required, covered by the breadth
        # window tail). State categories share both buckets;
        # the overlong secondary state stays out of the maximum.
        self.raw(f"CREATE TABLE tool_ledger({COLS})", f"""INSERT INTO tool_ledger VALUES
            ('key-a','tool-a',12345678,'{LONG_STATE}','d',100,10000000),
            ('key-bb','tool-bb',10,'reserved','d',99999999,100),
            ('key-c','tool-c',10,42,'d',10000000,10),
            ('key-d','tool',5,'zz','d',100,10000000),
            ('key-e','tool',5,'reserved','d',100,10)""")
        r = f2(self.path)
        self.assertEqual((r.entries, r.joined_entries, r.invalid_entries), (5, 5, 0))
        self.assertEqual((r.distinct_lengths, r.multi_entry_lengths,
                          r.entries_in_multi_entry_lengths,
                          r.max_entries_per_length), (2, 2, 5, 3))
        self.assertEqual((r.lengths_with_known_state,
                          r.lengths_with_other_text_state,
                          r.lengths_with_non_text_state,
                          r.lengths_with_multiple_state_states), (2, 2, 1, 2))
    def test_legacy(self): self.legacy(f2)
    def test_empty_missing(self): self.empty_missing(f2, self.cmd)

class SecondsOnly(Case):
    cmd = "ledger-key-tool-cost-window-seconds-max-length-breadth-report"
    def test_breadth(self): self.breadth(f3, self.cmd)
    def test_collision_and_start_excluded(self):
        # Three rows max 8 (cost digits / seconds digits /
        # seconds digits); two rows max 5 although start digits
        # are 10 vs 2, proving start length is excluded. State
        # categories share both buckets; the overlong secondary
        # state stays out of the maximum.
        self.raw(f"CREATE TABLE tool_ledger({COLS})", f"""INSERT INTO tool_ledger VALUES
            ('key-a','tool-a',12345678,'{LONG_STATE}','d',9999999999,10),
            ('key-bb','tool-bb',10,'reserved','d',100,10000000),
            ('key-c','tool-c',10,x'7374617465','d',99.9,31622400),
            ('key-d','tool',5,'zz','d',9999999999,10),
            ('key-e','tool',5,'reserved','d',99,10)""")
        r = f3(self.path)
        self.assertEqual((r.entries, r.joined_entries, r.invalid_entries), (5, 5, 0))
        self.assertEqual((r.distinct_lengths, r.multi_entry_lengths,
                          r.entries_in_multi_entry_lengths,
                          r.max_entries_per_length), (2, 2, 5, 3))
        self.assertEqual((r.lengths_with_known_state,
                          r.lengths_with_other_text_state,
                          r.lengths_with_non_text_state,
                          r.lengths_with_multiple_state_states), (2, 2, 1, 2))
    def test_legacy(self): self.legacy(f3)
    def test_empty_missing(self): self.empty_missing(f3, self.cmd)

if __name__ == "__main__":
    unittest.main()
