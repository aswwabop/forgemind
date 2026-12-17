"""Phase 49.1-49.3: ledger cost+digest / outbox seq+digest / tombstone seq+digest."""

import io, json, os, sqlite3, tempfile, unittest
from contextlib import redirect_stderr, redirect_stdout
from forgemind.cli import main
from forgemind.coordination import (
    CoordinationError,
    coordination_ledger_cost_digest_combined_length_breadth,
    coordination_outbox_seq_digest_combined_length_breadth,
    coordination_outbox_tombstone_seq_digest_combined_length_breadth)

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
    def check_missing_and_malformed(self, fn, command, partial_sql):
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
        self.raw((partial_sql, ()), path=partial)
        with self.assertRaises(CoordinationError) as ctx: fn(partial)
        self.assertEqual(ctx.exception.code, "coordination_db_unavailable")
        code, _, _ = run_cli("coordination", "--db", partial, command)
        self.assertEqual(code, 2)
    def check_empty(self, fn):
        self.raw(("CREATE TABLE unrelated(x)", ()))
        r = fn(self.path)
        self.assertTrue(all(v in (0, False) for v in vars(r).values()))
    def check_stats(self, r, total, joined, invalid):
        self.assertEqual((total, joined, invalid), (11, 4, 7))
        self.assertEqual(joined + invalid, total)
        self.assertEqual((r.distinct_lengths, r.singleton_lengths), (3, 2))
        self.assertEqual(r.max_entries_per_length if hasattr(r, "max_entries_per_length")
                         else r.max_events_per_length if hasattr(r, "max_events_per_length")
                         else r.max_tombstones_per_length, 2)

ROWS = """(5,'d',%s),(42,'d','bad x!'),(0,'',42),(7,'ab',%s),
          (-1,'d',%s),(5,42,%s),('5','d',%s),(5.5,'d',%s),
          (NULL,'d',%s),(5,NULL,%s),(5,x'64',%s)"""

class LedgerCostDigest(Case):
    def test_breadth(self):
        fn = coordination_ledger_cost_digest_combined_length_breadth
        rows = ROWS % tuple(["'key-a'"] + ["'key-x'"] * 8)
        rows = rows.replace("(7,'ab','key-x')", "(7,'ab','key-d')")
        self.raw(("CREATE TABLE tool_ledger(cost, digest, key)", ()),
                 (f"INSERT INTO tool_ledger VALUES {rows}", ()))
        r = fn(self.path)
        # joined sums 1+1=2, 2+1=3, 1+0=1, 1+2=3 (collision);
        # negative/real/text/NULL cost and non-text digest invalid once;
        # key only for joined: valid at 2,3 ; invalid at 3,1
        self.check_stats(r, r.entries, r.joined_entries, r.invalid_entries)
        self.assertEqual((r.multi_entry_lengths,
            r.entries_in_multi_entry_lengths), (1, 2))
        self.assertEqual((r.lengths_with_valid_key, r.lengths_with_invalid_key,
            r.lengths_with_multiple_key_states), (2, 2, 1))
        code, _, text = run_cli("coordination", "--db", self.path,
            "ledger-cost-digest-combined-length-breadth-report")
        self.assertEqual(code, 0)
        self.assertNotIn("key-a", text); self.assertNotIn("key-d", text)
    def test_empty_missing(self):
        fn = coordination_ledger_cost_digest_combined_length_breadth
        self.check_empty(fn)
        self.check_missing_and_malformed(fn,
            "ledger-cost-digest-combined-length-breadth-report",
            "CREATE TABLE tool_ledger(cost, digest)")

class OutboxSeqDigest(Case):
    def test_breadth(self):
        fn = coordination_outbox_seq_digest_combined_length_breadth
        rows = ROWS % tuple(["'ev-a'"] + ["'ev-x'"] * 8)
        rows = rows.replace("(7,'ab','ev-x')", "(7,'ab','ev-d')")
        self.raw(("CREATE TABLE outbox(seq, digest, event_id)", ()),
                 (f"INSERT INTO outbox VALUES {rows}", ()))
        r = fn(self.path)
        self.check_stats(r, r.events, r.joined_events, r.invalid_events)
        self.assertEqual((r.multi_event_lengths,
            r.events_in_multi_event_lengths), (1, 2))
        self.assertEqual((r.lengths_with_valid_event_id,
            r.lengths_with_invalid_event_id,
            r.lengths_with_multiple_event_id_states), (2, 2, 1))
        code, _, text = run_cli("coordination", "--db", self.path,
            "outbox-seq-digest-combined-length-breadth-report")
        self.assertEqual(code, 0)
        self.assertNotIn("ev-a", text); self.assertNotIn("ev-d", text)
    def test_empty_missing(self):
        fn = coordination_outbox_seq_digest_combined_length_breadth
        self.check_empty(fn)
        self.check_missing_and_malformed(fn,
            "outbox-seq-digest-combined-length-breadth-report",
            "CREATE TABLE outbox(seq, digest)")

class OutboxTombstoneSeqDigest(Case):
    def test_breadth(self):
        fn = coordination_outbox_tombstone_seq_digest_combined_length_breadth
        rows = ROWS % tuple(["'top-a'"] + ["'top-x'"] * 8)
        rows = rows.replace("(7,'ab','top-x')", "(7,'ab','top-d')")
        self.raw(("CREATE TABLE outbox_tombstones(seq, digest, topic)", ()),
                 (f"INSERT INTO outbox_tombstones VALUES {rows}", ()))
        r = fn(self.path)
        self.check_stats(r, r.tombstones, r.joined_tombstones,
                         r.invalid_tombstones)
        self.assertEqual((r.multi_tombstone_lengths,
            r.tombstones_in_multi_tombstone_lengths), (1, 2))
        self.assertEqual((r.lengths_with_valid_topic,
            r.lengths_with_invalid_topic,
            r.lengths_with_multiple_topic_states), (2, 2, 1))
        code, _, text = run_cli("coordination", "--db", self.path,
            "outbox-tombstone-seq-digest-combined-length-breadth-report")
        self.assertEqual(code, 0)
        self.assertNotIn("top-a", text); self.assertNotIn("top-d", text)
    def test_empty_missing(self):
        fn = coordination_outbox_tombstone_seq_digest_combined_length_breadth
        self.check_empty(fn)
        self.check_missing_and_malformed(fn,
            "outbox-tombstone-seq-digest-combined-length-breadth-report",
            "CREATE TABLE outbox_tombstones(seq, digest)")
