"""Phase 60.1-60.3: ledger key/tool/state + digest + window-seconds length."""

import io, json, os, sqlite3, tempfile, unittest
from contextlib import redirect_stderr, redirect_stdout
from forgemind.cli import main
from forgemind.coordination import (
    CoordinationError,
    coordination_ledger_key_digest_window_seconds_combined_length_breadth,
    coordination_ledger_state_digest_window_seconds_combined_length_breadth,
    coordination_ledger_tool_digest_window_seconds_combined_length_breadth)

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
    def check_breadth(self, r, totals, sec, counts=(2, 3)):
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
                         (*counts, 0))
        self.assertFalse(r.legacy)
    def check_collision(self, r, sec):
        # Three different triples, one sum bucket; the 99.9 row only
        # collides if fractional window_seconds truncates (2 digits),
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




class LedgerKeyDigestWindowSeconds(Case):
    fn = staticmethod(
        coordination_ledger_key_digest_window_seconds_combined_length_breadth)
    cmd = "ledger-key-digest-window-seconds-combined-length-breadth-report"
    cols = "key, digest, tool, window_start, window_seconds"
    def test_breadth(self):
        self.raw(
            (f"CREATE TABLE tool_ledger({self.cols})", ()),
            ("""INSERT INTO tool_ledger VALUES
                ('key-a','d1','tool-a',100,60),
                ('key-b','','bad x!',100,0.5),
                ('k','digest-long',42,100,1000),
                ('key-long','abc','tool-b',100,31622400),
                ('key-e','zz','',100,100),
                ('key-l','dd','tool-a',NULL,NULL),
                ('bad x!',42,'bad',NULL,NULL),
                ('bad x!','dd','tool-a',100,60),
                ('','dd','tool-a',100,60),
                (42,'dd','tool-a',100,60),
                (x'6b6579','dd','tool-a',100,60),
                ('key-x',42,'tool-a',100,60),
                ('key-x',NULL,'tool-a',100,60),
                ('key-x',x'6464','tool-a',100,60),
                ('key-x',1.5,'tool-a',100,60),
                ('key-x','dd','tool-a',NULL,60),
                ('key-x','dd','tool-a',100,NULL),
                ('key-x','dd','tool-a',100,0),
                ('key-x','dd','tool-a',100,31622401),
                ('key-x','dd','tool-a',-1,60),
                ('key-x','dd','tool-a','100',60),
                ('key-x','dd','tool-a',100,'60'),
                ('key-x','dd','tool-a',9e999,60),
                ('key-x','dd','tool-a',100,9e999)""", ()))
        # joined 5+2+2=9, 5+0+1=6 (empty digest, sub-second),
        # 1+11+4=16, 8+3+8=19 (366-day boundary), 5+2+3=10.
        # Lifetime and 17 invalid rows never classify tool.
        r = self.fn(self.path)
        self.check_breadth(r, (24, 5, 2, 17), "tool")
        code, payload, text = run_cli(
            "coordination", "--db", self.path, self.cmd)
        self.assertEqual(code, 0)
        self.assertEqual(payload["entries"], 24)
        self.assertTrue(payload["snapshot"])
        for value in ("key-a", "digest-long", "tool-a"):
            self.assertNotIn(value, text)
    def test_collision(self):
        self.raw(
            (f"CREATE TABLE tool_ledger({self.cols})", ()),
            ("""INSERT INTO tool_ledger VALUES
                ('key-a','ddd','tool-a',100,10),
                ('key-aa','dd','bad x!',100,99.9),
                ('key-aaa','d','tool-b',100,10)""", ()))
        self.check_collision(self.fn(self.path), "tool")
    def test_legacy(self):
        self.check_legacy(self.fn, "key, digest, tool",
                          "('key-a','dd','tool-a')", "tool")
    def test_empty_missing(self):
        self.check_empty(self.fn, self.cols)
        self.check_missing_and_malformed(
            self.fn, self.cmd, "key, digest, window_start, window_seconds")


class LedgerToolDigestWindowSeconds(Case):
    fn = staticmethod(
        coordination_ledger_tool_digest_window_seconds_combined_length_breadth)
    cmd = "ledger-tool-digest-window-seconds-combined-length-breadth-report"
    cols = "tool, digest, state, window_start, window_seconds"
    def test_breadth(self):
        self.raw(
            (f"CREATE TABLE tool_ledger({self.cols})", ()),
            ("""INSERT INTO tool_ledger VALUES
                ('tool-a','d1','reserved',100,60),
                ('tool-b','','bogus',100,0.5),
                ('t','digest-long',42,100,1000),
                ('tool-long','abc','settled',100,31622400),
                ('tool-e','zz','',100,100),
                ('tool-l','dd','reserved',NULL,NULL),
                ('bad x!',42,'bogus',NULL,NULL),
                ('bad x!','dd','reserved',100,60),
                ('','dd','reserved',100,60),
                (42,'dd','reserved',100,60),
                (x'746f6f6c','dd','reserved',100,60),
                ('tool-x',42,'reserved',100,60),
                ('tool-x',NULL,'reserved',100,60),
                ('tool-x',x'6464','reserved',100,60),
                ('tool-x',1.5,'reserved',100,60),
                ('tool-x','dd','reserved',NULL,60),
                ('tool-x','dd','reserved',100,NULL),
                ('tool-x','dd','reserved',100,0),
                ('tool-x','dd','reserved',100,31622401),
                ('tool-x','dd','reserved',-1,60),
                ('tool-x','dd','reserved','100',60),
                ('tool-x','dd','reserved',100,'60'),
                ('tool-x','dd','reserved',9e999,60),
                ('tool-x','dd','reserved',100,9e999)""", ()))
        # joined 6+2+2=10, 6+0+1=7 (empty digest, sub-second),
        # 1+11+4=16, 9+3+8=20 (366-day boundary), 6+2+3=11.
        # Lifetime and 17 invalid rows never classify state.
        r = self.fn(self.path)
        self.check_breadth(r, (24, 5, 2, 17), "state")
        code, payload, text = run_cli(
            "coordination", "--db", self.path, self.cmd)
        self.assertEqual(code, 0)
        self.assertEqual(payload["entries"], 24)
        self.assertTrue(payload["snapshot"])
        for value in ("tool-a", "digest-long", "reserved"):
            self.assertNotIn(value, text)
    def test_collision(self):
        self.raw(
            (f"CREATE TABLE tool_ledger({self.cols})", ()),
            ("""INSERT INTO tool_ledger VALUES
                ('tool-a','ddd','reserved',100,10),
                ('tool-aa','dd','bogus',100,99.9),
                ('tool-aaa','d','settled',100,10)""", ()))
        self.check_collision(self.fn(self.path), "state")
    def test_legacy(self):
        self.check_legacy(self.fn, "tool, digest, state",
                          "('tool-a','dd','reserved')", "state")
    def test_empty_missing(self):
        self.check_empty(self.fn, self.cols)
        self.check_missing_and_malformed(
            self.fn, self.cmd, "tool, digest, window_start, window_seconds")


class LedgerStateDigestWindowSeconds(Case):
    fn = staticmethod(
        coordination_ledger_state_digest_window_seconds_combined_length_breadth)
    cmd = "ledger-state-digest-window-seconds-combined-length-breadth-report"
    cols = "state, digest, key, window_start, window_seconds"
    def test_breadth(self):
        self.raw(
            (f"CREATE TABLE tool_ledger({self.cols})", ()),
            ("""INSERT INTO tool_ledger VALUES
                ('reserved','d1','key-a',100,60),
                ('xyz','','bad x!',100,0.5),
                ('','digest-long','key-c',100,1000),
                ('releasedx','abc','key-d',100,31622400),
                ('unknown','zz','bad y!',100,10),
                ('reserved','dd','key-l',NULL,NULL),
                (42,42,'bad',NULL,NULL),
                (42,'dd','key-x',100,60),
                (NULL,'dd','key-x',100,60),
                (x'726573','dd','key-x',100,60),
                (1.5,'dd','key-x',100,60),
                ('reserved',42,'key-x',100,60),
                ('reserved',NULL,'key-x',100,60),
                ('reserved',x'6464','key-x',100,60),
                ('reserved',1.5,'key-x',100,60),
                ('reserved','dd','key-a',NULL,60),
                ('reserved','dd','key-a',100,NULL),
                ('reserved','dd','key-a',100,0),
                ('reserved','dd','key-a',100,31622401),
                ('reserved','dd','key-a',-1,60),
                ('reserved','dd','key-a','100',60),
                ('reserved','dd','key-a',100,'60'),
                ('reserved','dd','key-a',9e999,60),
                ('reserved','dd','key-a',100,9e999)""", ()))
        # joined 8+2+2=12, 3+0+1=4 (non-writer state, empty
        # digest, sub-second), 0+11+4=15 (empty state joins),
        # 9+3+8=20 (366-day boundary), 7+2+2=11. Lifetime and
        # 17 invalid rows never classify key.
        r = self.fn(self.path)
        self.check_breadth(r, (24, 5, 2, 17), "key", counts=(3, 2))
        code, payload, text = run_cli(
            "coordination", "--db", self.path, self.cmd)
        self.assertEqual(code, 0)
        self.assertEqual(payload["entries"], 24)
        self.assertTrue(payload["snapshot"])
        for value in ("reserved", "digest-long", "key-a"):
            self.assertNotIn(value, text)
    def test_collision(self):
        self.raw(
            (f"CREATE TABLE tool_ledger({self.cols})", ()),
            ("""INSERT INTO tool_ledger VALUES
                ('reserved','ddd','key-a',100,10),
                ('reservedx','dd','bad x!',100,99.9),
                ('unknown','dddd','key-c',100,10)""", ()))
        self.check_collision(self.fn(self.path), "key")
    def test_legacy(self):
        self.check_legacy(self.fn, "state, digest, key",
                          "('reserved','dd','key-a')", "key")
    def test_empty_missing(self):
        self.check_empty(self.fn, self.cols)
        self.check_missing_and_malformed(
            self.fn, self.cmd, "state, digest, window_start, window_seconds")

if __name__ == "__main__":
    unittest.main()
