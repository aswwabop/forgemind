"""Phase 47.1-47.3: tool+digest / event-id+digest / ledger tombstone key+digest."""

import io, json, os, sqlite3, tempfile, unittest
from contextlib import redirect_stderr, redirect_stdout
from forgemind.cli import main
from forgemind.coordination import (
    CoordinationError,
    coordination_ledger_tool_digest_combined_length_breadth,
    coordination_outbox_event_id_digest_combined_length_breadth,
    coordination_ledger_tombstone_key_digest_combined_length_breadth)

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

class LedgerToolDigest(Case):
    def test_breadth(self):
        fn = coordination_ledger_tool_digest_combined_length_breadth
        self.raw(("CREATE TABLE tool_ledger(tool, digest, key)", ()),
          ("""INSERT INTO tool_ledger VALUES
              ('tool-a','d','key-a'),('tool-bb','d','bad x!'),
              ('t','',42),('tool-d','ab','key-d'),
              ('bad x!','d','key-e'),('tool-f',42,'key-f'),
              (42,'d','key-g'),(NULL,'d','key-h'),
              ('tool-i',NULL,'key-i'),('tool-j',x'64','key-j')""", ()))
        r = fn(self.path)
        # joined sums 6+1=7, 7+1=8, 1+0=1, 6+2=8 (collision);
        # empty digest joins; key only for joined
        self.assertEqual((r.entries, r.joined_entries, r.invalid_entries), (10, 4, 6))
        self.assertEqual(r.joined_entries + r.invalid_entries, r.entries)
        self.assertEqual((r.distinct_lengths, r.singleton_lengths,
            r.multi_entry_lengths, r.entries_in_multi_entry_lengths,
            r.max_entries_per_length), (3, 2, 1, 2, 2))
        self.assertEqual((r.lengths_with_valid_key, r.lengths_with_invalid_key,
            r.lengths_with_multiple_key_states), (2, 2, 1))
        code, _, text = run_cli("coordination", "--db", self.path,
            "ledger-tool-digest-combined-length-breadth-report")
        self.assertEqual(code, 0)
        self.assertNotIn("tool-a", text); self.assertNotIn("key-a", text)
    def test_empty_missing(self):
        fn = coordination_ledger_tool_digest_combined_length_breadth
        self.check_empty(fn)
        self.check_missing_and_malformed(fn,
            "ledger-tool-digest-combined-length-breadth-report",
            "CREATE TABLE tool_ledger(tool, digest)")

class OutboxEventIdDigest(Case):
    def test_breadth(self):
        fn = coordination_outbox_event_id_digest_combined_length_breadth
        self.raw(("CREATE TABLE outbox(event_id, digest, topic)", ()),
          ("""INSERT INTO outbox VALUES
              ('ev-a','d','top-a'),('ev-bb','d','bad x!'),
              ('e','',42),('ev-d','ab','top-d'),
              ('bad x!','d','top-e'),('ev-f',42,'top-f'),
              (42,'d','top-g'),(NULL,'d','top-h'),
              ('ev-i',NULL,'top-i'),('ev-j',x'64','top-j')""", ()))
        r = fn(self.path)
        self.assertEqual((r.events, r.joined_events, r.invalid_events), (10, 4, 6))
        self.assertEqual(r.joined_events + r.invalid_events, r.events)
        self.assertEqual((r.distinct_lengths, r.singleton_lengths,
            r.multi_event_lengths, r.events_in_multi_event_lengths,
            r.max_events_per_length), (3, 2, 1, 2, 2))
        self.assertEqual((r.lengths_with_valid_topic,
            r.lengths_with_invalid_topic,
            r.lengths_with_multiple_topic_states), (2, 2, 1))
        code, _, text = run_cli("coordination", "--db", self.path,
            "outbox-event-id-digest-combined-length-breadth-report")
        self.assertEqual(code, 0)
        self.assertNotIn("ev-a", text); self.assertNotIn("top-a", text)
    def test_empty_missing(self):
        fn = coordination_outbox_event_id_digest_combined_length_breadth
        self.check_empty(fn)
        self.check_missing_and_malformed(fn,
            "outbox-event-id-digest-combined-length-breadth-report",
            "CREATE TABLE outbox(event_id, digest)")

class LedgerTombstoneKeyDigest(Case):
    def test_breadth(self):
        fn = coordination_ledger_tombstone_key_digest_combined_length_breadth
        self.raw(("CREATE TABLE tool_ledger_tombstones(key, digest)", ()),
          ("""INSERT INTO tool_ledger_tombstones VALUES
              ('key-a','d'),('key-bb','d'),('k',''),('key-d','ab'),
              ('bad x!','d'),('key-f',42),(42,'d'),(NULL,'d'),
              ('key-i',NULL),('key-j',x'64')""", ()))
        r = fn(self.path)
        self.assertEqual((r.tombstones, r.joined_tombstones,
            r.invalid_tombstones), (10, 4, 6))
        self.assertEqual(r.joined_tombstones + r.invalid_tombstones, r.tombstones)
        self.assertEqual((r.distinct_lengths, r.singleton_lengths,
            r.multi_tombstone_lengths,
            r.tombstones_in_multi_tombstone_lengths,
            r.max_tombstones_per_length), (3, 2, 1, 2, 2))
        code, _, text = run_cli("coordination", "--db", self.path,
            "ledger-tombstone-key-digest-combined-length-breadth-report")
        self.assertEqual(code, 0)
        self.assertNotIn("key-a", text)
    def test_empty_missing(self):
        fn = coordination_ledger_tombstone_key_digest_combined_length_breadth
        self.check_empty(fn)
        self.check_missing_and_malformed(fn,
            "ledger-tombstone-key-digest-combined-length-breadth-report",
            "CREATE TABLE tool_ledger_tombstones(key)")
