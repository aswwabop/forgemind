# Phase 3 memory

Use `muse.memory` from `build_controller()` or `repo.memory` from
`SqliteTaskRepository`. Both share the task database, connection, lock and
lifetime. Opening an existing ForgeMind database adds the `memories` table
and indexes without changing task rows or the version 1 file format.
Use a separate database per trust boundary. Keys are global within a layer.

| Layer | Intended use | Default lifetime |
| --- | --- | --- |
| Working | Drafts and temporary task context | One hour |
| Episodic | A particular run or incident | Indefinite |
| Semantic | A reusable fact or constraint | Indefinite |
| Procedural | Steps checked against a test or runbook | Indefinite |

## Try it offline

Run this example with `PYTHONPATH=src python3` from the checkout root.
The example checks a deterministic property before recording verification.

```python
from forgemind.bootstrap import build_controller
from forgemind.memory import Layer

muse = build_controller()
try:
    store = muse.memory
    proposal = store.remember(
        "routing/cache", "A cache design task routes to the architect.",
        author="researcher", source="routing/example",
    )
    task = muse.run(muse.submit("design a cache").id)
    draft = muse.remember_result(task.id)
    assert not draft.verified
    if task.expert_id != "architect":
        raise RuntimeError("Routing check failed")
    store.verify(proposal.id, verifier="routing-test",
                 evidence=f"task/{task.id}/expert_id=architect", confidence=0.8)
    fact = store.promote(proposal.id, Layer.SEMANTIC, ttl=86400)
    assert store.search("cache")[0].memory == fact
finally:
    muse.repo.close()
```

## Trust and promotion

- Ordinary runs leave memory untouched. `remember_result(task_id)` reads the
  persisted expert result of a completed task, records the expert and task
  version, and stages it under `task/<id>/result`. A task review alone never
  authorizes reuse. Memory adds no provider calls or automatic prompt context.
- New working proposals start with confidence zero. Replays keep prior assessments. A trusted
  host calls `verify` once after checking the exact content. It must supply a
  different verifier identity, evidence and a finite confidence rating in
  (0, 1]. The host authenticates the verifier and evaluates the evidence.
  Never forward model-generated verification arguments directly. Confidence
  expresses the verifier's judgment and has no statistical calibration.
- `promote` reads the active verified proposal by ID and copies it to the
  requested long-term layer with a new ID, creation time and parent ID. The
  copy retains the original content, author, source, verifier, evidence,
  verification time and rating even after the proposal expires. The caller
  chooses the appropriate layer. Procedures remain inert text.
- Use nonblank UTF-8 text without NUL. Content can occupy 256 KiB, evidence
  and queries 4096 bytes each, and keys, identities and sources 512 bytes each.
  Keys and identities use Unicode case folding and collapsed whitespace.

## Conflicts, expiry and retrieval

Each write starts an immediate SQLite transaction before checking for a live
record. Replaying the same key and exact content within a layer returns the
original record, preserving its first attribution, confidence and expiry.
An existing long-term entry that fails the independence check blocks replay.
Changed content raises `MemoryConflict` with the current record in `.existing`.
Use a versioned key for a deliberate alternative. Different keys are independent.
The engine does not infer contradictions from natural language.

TTL values are positive seconds from insertion. Promotion starts its own TTL.
At or after expiry, `get`, `verify` and `promote` raise `KeyError` just as for
unknown IDs. Search skips expired rows and the key becomes reusable. Expiry
leaves the bytes on disk. No deletion runs automatically. Keep secrets out of
all fields and protect database files and backups as described in
[security guidance](security.md).

`search(query, limit=10)` scans active long-term records. Pass one `layer` to
restrict the scan, including `Layer.WORKING` to inspect unverified drafts.
Each distinct case-folded Unicode word in the query earns two points for a
key match and one for a content match. At least one match is required. Higher
confidence breaks equal keyword scores, followed by newest creation
time and ascending ID. The score adds half the confidence to the keyword total. Ranking compares confidence separately to avoid rounding ties. The scan holds
the repository lock and is intended for small local collections.

## Attribution checks

Pass `require_attribution=True` to `remember` to require matching normalized author
and exact source on replay. `remember_result` always enables this check. An
attribution mismatch in this mode raises `MemoryConflict`.

Independence checks also compare identities in Unicode NFC. Older records
with equivalent author and verifier names remain readable by ID with
`.verified == False`. They cannot be promoted or returned in long-term search.
A recorded assessment remains write-once. Use a new key to replace a disputed
long-term record after independent review.

SQLite rejects identical author and verifier values and incomplete assessments
on new writes. Legacy spellings can differ in SQLite while naming the same
person; the NFC independence check prevents their promotion and long-term reuse.
