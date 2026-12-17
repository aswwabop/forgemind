"""Phase 46.1-46.3: key+digest / topic+payload-digit / tombstone topic+digest."""

import io, json, os, sqlite3, tempfile, unittest
from contextlib import redirect_stderr, redirect_stdout
from forgemind.cli import main
from forgemind.coordination import (
    CoordinationError,
    coordination_ledger_key_digest_combined_length_breadth,
    coordination_outbox_topic_payload_length_digit_combined_length_breadth,
    coordination_outbox_tombstone_topic_digest_combined_length_breadth)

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

class LedgerKeyDigest(Case):
    def test_breadth(self):
        fn = coordination_ledger_key_digest_combined_length_breadth
        self.raw(("CREATE TABLE tool_ledger(key, digest, tool)", ()),
          ("""INSERT INTO tool_ledger VALUES
              ('key-a','d','tool-a'),('key-bb','d','bad x!'),
              ('k','',42),('key-d','ab','tool-d'),
              ('bad x!','d','tool-e'),('key-f',42,'tool-f'),
              (42,'d','tool-g'),(NULL,'d','tool-h'),
              ('key-i',NULL,'tool-i'),('key-j',x'64','tool-j')""", ()))
        r = fn(self.path)
        # joined sums 5+1=6, 6+1=7, 1+0=1, 5+2=7 (collision);
        # empty digest joins; tool only for joined
        self.assertEqual((r.entries, r.joined_entries, r.invalid_entries), (10, 4, 6))
        self.assertEqual(r.joined_entries + r.invalid_entries, r.entries)
        self.assertEqual((r.distinct_lengths, r.singleton_lengths,
            r.multi_entry_lengths, r.entries_in_multi_entry_lengths,
            r.max_entries_per_length), (3, 2, 1, 2, 2))
        self.assertEqual((r.lengths_with_valid_tool, r.lengths_with_invalid_tool,
            r.lengths_with_multiple_tool_states), (2, 2, 1))
        code, _, text = run_cli("coordination", "--db", self.path,
            "ledger-key-digest-combined-length-breadth-report")
        self.assertEqual(code, 0)
        self.assertNotIn("key-a", text); self.assertNotIn("tool-a", text)
    def test_empty_missing(self):
        fn = coordination_ledger_key_digest_combined_length_breadth
        self.check_empty(fn)
        self.check_missing_and_malformed(fn,
            "ledger-key-digest-combined-length-breadth-report",
            "CREATE TABLE tool_ledger(key, digest)")

class OutboxTopicPayloadDigit(Case):
    def test_breadth(self):
        fn = coordination_outbox_topic_payload_length_digit_combined_length_breadth
        self.raw(("CREATE TABLE outbox(topic, payload, event_id)", ()),
          ("INSERT INTO outbox VALUES ('top-a', zeroblob(5), 'ev-a'),"
           "('top-bb', zeroblob(9), 'bad x!'),"
           "('t', zeroblob(0), 42),"
           "('top-d', zeroblob(10), 'ev-d'),"
           "('bad x!', zeroblob(5), 'ev-e'),"
           "('top-f', 'text', 'ev-f'),"
           "(42, zeroblob(5), 'ev-g'),"
           "(NULL, zeroblob(5), 'ev-h'),"
           "('top-i', NULL, 'ev-i'),"
           "('top-j', 42, 'ev-j')", ()))
        r = fn(self.path)
        # joined sums 5+1=6, 6+1=7, 1+1=2 (zero payload one digit),
        # 5+2=7 (collision); event_id only for joined
        self.assertEqual((r.events, r.joined_events, r.invalid_events), (10, 4, 6))
        self.assertEqual(r.joined_events + r.invalid_events, r.events)
        self.assertEqual(r.zero_length_events, 1)
        self.assertEqual((r.distinct_lengths, r.singleton_lengths,
            r.multi_event_lengths, r.events_in_multi_event_lengths,
            r.max_events_per_length), (3, 2, 1, 2, 2))
        self.assertEqual((r.lengths_with_valid_event_id,
            r.lengths_with_invalid_event_id,
            r.lengths_with_multiple_event_id_states), (2, 2, 1))
        code, _, text = run_cli("coordination", "--db", self.path,
            "outbox-topic-payload-length-digit-combined-length-breadth-report")
        self.assertEqual(code, 0)
        self.assertNotIn("top-a", text); self.assertNotIn("ev-a", text)
    def test_empty_missing(self):
        fn = coordination_outbox_topic_payload_length_digit_combined_length_breadth
        self.check_empty(fn)
        self.check_missing_and_malformed(fn,
            "outbox-topic-payload-length-digit-combined-length-breadth-report",
            "CREATE TABLE outbox(topic, payload)")

class TombstoneTopicDigest(Case):
    def test_breadth(self):
        fn = coordination_outbox_tombstone_topic_digest_combined_length_breadth
        self.raw(("CREATE TABLE outbox_tombstones(topic, digest, event_id)", ()),
          ("""INSERT INTO outbox_tombstones VALUES
              ('top-a','d','ev-a'),('top-bb','d','bad x!'),
              ('t','',42),('top-d','ab','ev-d'),
              ('bad x!','d','ev-e'),('top-f',42,'ev-f'),
              (42,'d','ev-g'),(NULL,'d','ev-h'),
              ('top-i',NULL,'ev-i'),('top-j',x'64','ev-j')""", ()))
        r = fn(self.path)
        self.assertEqual((r.tombstones, r.joined_tombstones,
            r.invalid_tombstones), (10, 4, 6))
        self.assertEqual(r.joined_tombstones + r.invalid_tombstones, r.tombstones)
        self.assertEqual((r.distinct_lengths, r.singleton_lengths,
            r.multi_tombstone_lengths,
            r.tombstones_in_multi_tombstone_lengths,
            r.max_tombstones_per_length), (3, 2, 1, 2, 2))
        self.assertEqual((r.lengths_with_valid_event_id,
            r.lengths_with_invalid_event_id,
            r.lengths_with_multiple_event_id_states), (2, 2, 1))
        code, _, text = run_cli("coordination", "--db", self.path,
            "outbox-tombstone-topic-digest-combined-length-breadth-report")
        self.assertEqual(code, 0)
        self.assertNotIn("top-a", text); self.assertNotIn("ev-a", text)
    def test_empty_missing(self):
        fn = coordination_outbox_tombstone_topic_digest_combined_length_breadth
        self.check_empty(fn)
        self.check_missing_and_malformed(fn,
            "outbox-tombstone-topic-digest-combined-length-breadth-report",
            "CREATE TABLE outbox_tombstones(topic, digest)")
