"""Phase 57.1-57.3: ledger tool/state/cost+digest + window-start length."""

import io, json, os, sqlite3, tempfile, unittest
from contextlib import redirect_stderr, redirect_stdout
from forgemind.cli import main
from forgemind.coordination import (
    CoordinationError,
    coordination_ledger_cost_digest_window_start_combined_length_breadth,
    coordination_ledger_state_digest_window_start_combined_length_breadth,
    coordination_ledger_tool_digest_window_start_combined_length_breadth)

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
    def raw(self, *statements, path=None):
        conn = sqlite3.connect(path or self.path)
        for sql, params in statements: conn.execute(sql, params)
        conn.commit(); conn.close()
    def check_missing_and_malformed(self, fn, command, partial_cols):
        missing = os.path.join(self.tmp.name, "nope.db")
        with self.assertRaises(CoordinationError) as ctx: fn(missing)
        self.assertEqual(ctx.exception.code, "coordination_db_missing")
        self.assertFalse(os.path.exists(missing))
        code, _, _ = run_cli("coordination", "--db", missing, command)
        self.assertEqual(code, 2); self.assertFalse(os.path.exists(missing))
        garbage = os.path.join(self.tmp.name, "garbage.db")
        with open(garbage, "wb") as fh: fh.write(b"not a sqlite database" * 8)
        with self.assertRaises(CoordinationError) as ctx: fn(garbage)
        self.assertEqual(ctx.exception.code, "coordination_db_unavailable")
        code, _, _ = run_cli("coordination", "--db", garbage, command)
        self.assertEqual(code, 2)
        partial = os.path.join(self.tmp.name, "partial.db")
        self.raw((f"CREATE TABLE tool_ledger({partial_cols})", ()), path=partial)
        with self.assertRaises(CoordinationError) as ctx: fn(partial)
        self.assertEqual(ctx.exception.code, "coordination_db_unavailable")
        code, _, _ = run_cli("coordination", "--db", partial, command)
        self.assertEqual(code, 2)
    def check_empty(self, fn, full_cols):
        self.raw(("CREATE TABLE unrelated(x)", ()))
        r = fn(self.path)
        self.assertTrue(all(v in (0, False) for v in vars(r).values()))
        self.raw((f"CREATE TABLE tool_ledger({full_cols})", ()))
        r = fn(self.path)
        self.assertTrue(all(v in (0, False) for v in vars(r).values()))
    def check_breadth(self, r, totals, sec):
        self.assertEqual((r.entries, r.joined_entries, r.lifetime_entries,
                          r.invalid_entries), totals)
        self.assertEqual(r.joined_entries + r.lifetime_entries
                         + r.invalid_entries, r.entries)
        self.assertEqual((r.distinct_lengths, r.singleton_lengths,
                          r.multi_entry_lengths,
                          r.entries_in_multi_entry_lengths,
                          r.max_entries_per_length), (5, 5, 0, 0, 1))
        self.assertEqual((getattr(r, f"lengths_with_valid_{sec}"),
                          getattr(r, f"lengths_with_invalid_{sec}"),
                          getattr(r, f"lengths_with_multiple_{sec}_states")),
                         (2, 3, 0))
        self.assertFalse(r.legacy)
    def check_collision(self, r, sec):
        # Three different triples, one sum bucket; the 99.9 row only
        # collides if fractional window_start truncates (2 digits),
        # not rounds (100, 3 digits). Secondary states overlap.
        self.assertEqual((r.entries, r.joined_entries, r.lifetime_entries,
                          r.invalid_entries), (3, 3, 0, 0))
        self.assertEqual((r.distinct_lengths, r.singleton_lengths,
                          r.multi_entry_lengths,
                          r.entries_in_multi_entry_lengths,
                          r.max_entries_per_length), (1, 0, 1, 3, 3))
        self.assertEqual((getattr(r, f"lengths_with_valid_{sec}"),
                          getattr(r, f"lengths_with_invalid_{sec}"),
                          getattr(r, f"lengths_with_multiple_{sec}_states")),
                         (1, 1, 1))
    def check_legacy(self, fn, cols, good_row, sec):
        self.raw((f"CREATE TABLE tool_ledger({cols})", ()),
                 (f"INSERT INTO tool_ledger VALUES {good_row}", ()),
                 (f"INSERT INTO tool_ledger VALUES "
                  f"({','.join(['42'] * len(cols.split(', ')))})", ()))
        r = fn(self.path)
        self.assertTrue(r.legacy)
        self.assertEqual((r.entries, r.joined_entries, r.lifetime_entries,
                          r.invalid_entries), (2, 0, 2, 0))
        self.assertEqual(r.distinct_lengths, 0)
        self.assertEqual((getattr(r, f"lengths_with_valid_{sec}"),
                          getattr(r, f"lengths_with_invalid_{sec}")), (0, 0))

class LedgerToolDigestWindowStart(Case):
    fn = staticmethod(
        coordination_ledger_tool_digest_window_start_combined_length_breadth)
    cmd = "ledger-tool-digest-window-start-combined-length-breadth-report"
    cols = "tool, digest, state, window_start, window_seconds"
    def test_breadth(self):
        self.raw(
            (f"CREATE TABLE tool_ledger({self.cols})", ()),
            ("""INSERT INTO tool_ledger VALUES
                ('tool-a','abcd1234','reserved',100,60),
                ('tool-b','xyz','bogus',5,60),
                ('t','','',0.5,60),
                ('tool-long','deadbeefcafe','settled',1000,60),
                ('tool-ee','abcd',42,10,60),
                ('tool-l','abcd','reserved',NULL,NULL),
                ('bad x!',42,'bogus',NULL,NULL),
                ('bad x!','abcd','reserved',100,60),
                ('','abcd','reserved',100,60),
                (42,'abcd','reserved',100,60),
                (x'746f6f6c','abcd','reserved',100,60),
                ('tool-x',42,'reserved',100,60),
                ('tool-x',NULL,'reserved',100,60),
                ('tool-x',x'616263','reserved',100,60),
                ('tool-x','abcd','reserved',NULL,60),
                ('tool-x','abcd','reserved',100,NULL),
                ('tool-x','abcd','reserved',100,0),
                ('tool-x','abcd','reserved',100,31622401),
                ('tool-x','abcd','reserved',-1,60),
                ('tool-x','abcd','reserved','100',60),
                ('tool-x','abcd','reserved',100,'60'),
                ('tool-x','abcd','reserved',9e999,60)""", ()))
        # joined sums 6+8+3=17, 6+3+1=10 (non-hex digest joins:
        # shape, not validity), 1+0+1=2 (empty digest joins, 0.5
        # truncates), 9+12+4=25, 7+4+2=13. Lifetime and 15
        # invalid rows never classify state.
        r = self.fn(self.path)
        self.check_breadth(r, (22, 5, 2, 15), "state")
        code, payload, text = run_cli(
            "coordination", "--db", self.path, self.cmd)
        self.assertEqual(code, 0)
        self.assertEqual(payload["entries"], 22)
        self.assertTrue(payload["snapshot"])
        for value in ("tool-a", "abcd1234", "reserved"):
            self.assertNotIn(value, text)
    def test_collision(self):
        self.raw(
            (f"CREATE TABLE tool_ledger({self.cols})", ()),
            ("""INSERT INTO tool_ledger VALUES
                ('tool-a','abcd','reserved',100,60),
                ('tool-aa','abcd','bogus',10,60),
                ('tool-aaa','abc','settled',99.9,31622400)""", ()))
        # 6+4+3, 7+4+2 and 8+3+2 all sum to 13; 366-day window joins.
        self.check_collision(self.fn(self.path), "state")
    def test_legacy(self):
        self.check_legacy(self.fn, "tool, digest, state",
                          "('tool-a','abcd','reserved')", "state")
    def test_empty_missing(self):
        self.check_empty(self.fn, self.cols)
        self.check_missing_and_malformed(
            self.fn, self.cmd, "tool, digest, window_start, window_seconds")

class LedgerStateDigestWindowStart(Case):
    fn = staticmethod(
        coordination_ledger_state_digest_window_start_combined_length_breadth)
    cmd = "ledger-state-digest-window-start-combined-length-breadth-report"
    cols = "state, digest, key, window_start, window_seconds"
    def test_breadth(self):
        self.raw(
            (f"CREATE TABLE tool_ledger({self.cols})", ()),
            ("""INSERT INTO tool_ledger VALUES
                ('reserved','abcd1234','key-a',100,60),
                ('settled','xyz','bad x!',5,60),
                ('','',42,0.5,60),
                ('releasedx','deadbeefcafe','key-d',1000,60),
                ('unknown','abcd','bad y!',10,60),
                ('reserved','abcd','key-l',NULL,NULL),
                (42,42,'bad',NULL,NULL),
                (42,'abcd','key-x',100,60),
                (NULL,'abcd','key-x',100,60),
                (x'726573','abcd','key-x',100,60),
                ('reserved',42,'key-x',100,60),
                ('reserved',NULL,'key-x',100,60),
                ('reserved',x'616263','key-x',100,60),
                ('reserved','abcd','key-x',NULL,60),
                ('reserved','abcd','key-x',100,NULL),
                ('reserved','abcd','key-x',100,0),
                ('reserved','abcd','key-x',100,31622401),
                ('reserved','abcd','key-x',-1,60),
                ('reserved','abcd','key-x','100',60),
                ('reserved','abcd','key-x',100,'60'),
                ('reserved','abcd','key-x',9e999,60)""", ()))
        # joined sums 8+8+3=19, 7+3+1=11 (non-hex digest joins),
        # 0+0+1=1 (empty state and digest join), 9+12+4=25 (state
        # shape, not validity), 7+4+2=13. Lifetime and 14 invalid
        # rows never classify key.
        r = self.fn(self.path)
        self.check_breadth(r, (21, 5, 2, 14), "key")
        code, payload, text = run_cli(
            "coordination", "--db", self.path, self.cmd)
        self.assertEqual(code, 0)
        self.assertEqual(payload["entries"], 21)
        self.assertTrue(payload["snapshot"])
        for value in ("reserved", "abcd1234", "key-a"):
            self.assertNotIn(value, text)
    def test_collision(self):
        self.raw(
            (f"CREATE TABLE tool_ledger({self.cols})", ()),
            ("""INSERT INTO tool_ledger VALUES
                ('reserved','ab','key-a',100,60),
                ('settled','abcd','bad x!',10,60),
                ('unknownx','abc','key-c',99.9,31622400)""", ()))
        # 8+2+3, 7+4+2 and 8+3+2 all sum to 13; 366-day window joins.
        self.check_collision(self.fn(self.path), "key")
    def test_legacy(self):
        self.check_legacy(self.fn, "state, digest, key",
                          "('reserved','abcd','key-a')", "key")
    def test_empty_missing(self):
        self.check_empty(self.fn, self.cols)
        self.check_missing_and_malformed(
            self.fn, self.cmd, "state, digest, window_start, window_seconds")

class LedgerCostDigestWindowStart(Case):
    fn = staticmethod(
        coordination_ledger_cost_digest_window_start_combined_length_breadth)
    cmd = "ledger-cost-digest-window-start-combined-length-breadth-report"
    cols = "cost, digest, tool, window_start, window_seconds"
    def test_breadth(self):
        self.raw(
            (f"CREATE TABLE tool_ledger({self.cols})", ()),
            ("""INSERT INTO tool_ledger VALUES
                (10000,'abcd1234','tool-a',100,60),
                (100,'xyz','bad x!',5,60),
                (0,'',42,0.5,60),
                (1000000,'deadbeefcafe','tool-d',1000,60),
                (1000,'abcd','bad y!',10,60),
                (5,'abcd','tool-l',NULL,NULL),
                (-1,42,'bad',NULL,NULL),
                (-1,'abcd','tool-x',100,60),
                (1.5,'abcd','tool-x',100,60),
                (100.0,'abcd','tool-x',100,60),
                ('100','abcd','tool-x',100,60),
                (NULL,'abcd','tool-x',100,60),
                (x'313030','abcd','tool-x',100,60),
                (100,42,'tool-x',100,60),
                (100,NULL,'tool-x',100,60),
                (100,x'616263','tool-x',100,60),
                (100,'abcd','tool-x',NULL,60),
                (100,'abcd','tool-x',100,NULL),
                (100,'abcd','tool-x',100,0),
                (100,'abcd','tool-x',100,31622401),
                (100,'abcd','tool-x',-1,60),
                (100,'abcd','tool-x','100',60),
                (100,'abcd','tool-x',100,'60'),
                (100,'abcd','tool-x',9e999,60)""", ()))
        # joined sums 5+8+3=16, 3+3+1=7 (non-hex digest joins),
        # 1+0+1=2 (zero cost, empty digest), 7+12+4=23, 4+4+2=10.
        # Lifetime and 17 invalid rows (incl. integral-real and
        # blob cost) never classify tool.
        r = self.fn(self.path)
        self.check_breadth(r, (24, 5, 2, 17), "tool")
        code, payload, text = run_cli(
            "coordination", "--db", self.path, self.cmd)
        self.assertEqual(code, 0)
        self.assertEqual(payload["entries"], 24)
        self.assertTrue(payload["snapshot"])
        for value in ("abcd1234", "tool-a", "10000"):
            self.assertNotIn(value, text)
    def test_collision(self):
        self.raw(
            (f"CREATE TABLE tool_ledger({self.cols})", ()),
            ("""INSERT INTO tool_ledger VALUES
                (100,'abcd','tool-a',100,60),
                (1000,'abcd','bad x!',10,60),
                (10,'abcdef','tool-c',99.9,31622400)""", ()))
        # 3+4+3, 4+4+2 and 2+6+2 all sum to 10; 366-day window joins.
        self.check_collision(self.fn(self.path), "tool")
    def test_legacy(self):
        self.check_legacy(self.fn, "cost, digest, tool",
                          "(5,'abcd','tool-a')", "tool")
    def test_empty_missing(self):
        self.check_empty(self.fn, self.cols)
        self.check_missing_and_malformed(
            self.fn, self.cmd, "cost, digest, window_start, window_seconds")

if __name__ == "__main__":
    unittest.main()
