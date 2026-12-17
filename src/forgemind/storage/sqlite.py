import json
import os
import re
import sqlite3
import threading
from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import asdict
from functools import lru_cache
from graphlib import TopologicalSorter
from os import PathLike
from pathlib import Path
from typing import NamedTuple, TypedDict
from types import MappingProxyType
from uuid import uuid4

from ..context import (
    ContextBundle, ContextDenied, ContextProvenance, ParentBinding, bindings_json,
    validate_bindings,
)
from ..core.errors import ConcurrencyError
from ..core.interfaces import TaskRecord
from ..core.models import (
    AgentResult,
    ExecutionPolicy,
    FrozenExpert,
    NodeSchedule,
    ReviewDecision,
    SchedulingSnapshot,
    Task,
    TaskEvent,
    TaskStatus,
    Usage,
    Verdict,
    exceeds_text_limit,
    canonical_json,
    json_digest,
)
from ..events import failure_code
from ..memory import SCHEMA as MEMORY_SCHEMA
from ..memory import (
    MEMORY_COLUMNS, MEMORY_CONFIG_VERSION, V3_MEMORY_SCHEMA, V3_SIDECAR_SCHEMA,
    SqliteMemoryStore, _independent, _insert_legacy_assessment, _insert_meta, _memory,
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks(
 id TEXT PRIMARY KEY, prompt TEXT, status TEXT, expert_id TEXT,
 attempts INT, revisions INT, version INT, result TEXT, summary TEXT,
 feedback TEXT, usage_in INT, usage_out INT, created_at REAL, updated_at REAL);
CREATE TABLE IF NOT EXISTS graphs(id TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS graph_nodes(
 graph_id TEXT NOT NULL REFERENCES graphs(id), name TEXT NOT NULL,
 task_id TEXT NOT NULL UNIQUE REFERENCES tasks(id), parents TEXT NOT NULL,
 deadline_at REAL, retry_at REAL, PRIMARY KEY(graph_id, name));
CREATE TABLE IF NOT EXISTS task_events(
 id TEXT PRIMARY KEY, task_id TEXT, type TEXT, actor TEXT,
 payload TEXT, created_at REAL);
CREATE INDEX IF NOT EXISTS task_events_history ON task_events(task_id, created_at);
CREATE TABLE IF NOT EXISTS agent_runs(
 id TEXT PRIMARY KEY, task_id TEXT, expert_id TEXT, output TEXT,
 usage_in INT, usage_out INT, created_at REAL);
CREATE TABLE IF NOT EXISTS reviews(
 id TEXT PRIMARY KEY, task_id TEXT, reviewer_id TEXT, verdict TEXT,
 feedback TEXT, rationale TEXT, created_at REAL);
"""


# Executed statement by statement inside migrate; never through executescript.
V2_SCHEMA = """
CREATE TABLE resource_policies(
 id TEXT PRIMARY KEY NOT NULL, digest TEXT NOT NULL, config_json TEXT NOT NULL);
CREATE TABLE budget_scopes(
 id TEXT PRIMARY KEY NOT NULL, digest TEXT NOT NULL, currency TEXT NOT NULL,
 token_limit INTEGER NOT NULL CHECK(typeof(token_limit)='integer' AND token_limit>=0),
 cost_limit INTEGER NOT NULL CHECK(typeof(cost_limit)='integer' AND cost_limit>=0),
 token_charged INTEGER NOT NULL DEFAULT 0 CHECK(typeof(token_charged)='integer' AND token_charged>=0),
 token_reserved INTEGER NOT NULL DEFAULT 0 CHECK(typeof(token_reserved)='integer' AND token_reserved>=0),
 cost_charged INTEGER NOT NULL DEFAULT 0 CHECK(typeof(cost_charged)='integer' AND cost_charged>=0),
 cost_reserved INTEGER NOT NULL DEFAULT 0 CHECK(typeof(cost_reserved)='integer' AND cost_reserved>=0),
 blocked_reason TEXT,
 CHECK(token_charged<=token_limit AND token_reserved<=token_limit-token_charged),
 CHECK(cost_charged<=cost_limit AND cost_reserved<=cost_limit-cost_charged));
CREATE TABLE graph_execution(
 graph_id TEXT PRIMARY KEY NOT NULL REFERENCES graphs(id),
 policy_json TEXT NOT NULL, policy_digest TEXT NOT NULL, profiles_json TEXT NOT NULL,
 next_ready_seq INTEGER NOT NULL DEFAULT 0 CHECK(typeof(next_ready_seq)='integer' AND next_ready_seq>=0),
 private_limit INTEGER NOT NULL CHECK(typeof(private_limit)='integer' AND private_limit>=0),
 private_bytes INTEGER NOT NULL DEFAULT 0 CHECK(typeof(private_bytes)='integer' AND private_bytes>=0),
 private_reserved INTEGER NOT NULL DEFAULT 0 CHECK(typeof(private_reserved)='integer' AND private_reserved>=0),
 CHECK(private_bytes<=private_limit AND private_reserved<=private_limit-private_bytes));
CREATE UNIQUE INDEX graph_task_membership ON graph_nodes(graph_id,task_id);
CREATE TABLE task_contexts(
 id TEXT PRIMARY KEY NOT NULL, graph_id TEXT NOT NULL,
 task_id TEXT NOT NULL UNIQUE, content TEXT NOT NULL, digest TEXT NOT NULL,
 provenance_json TEXT NOT NULL, policy_digest TEXT NOT NULL,
 FOREIGN KEY(graph_id) REFERENCES graph_execution(graph_id),
 FOREIGN KEY(graph_id,task_id) REFERENCES graph_nodes(graph_id,task_id));
CREATE TABLE node_schedule(
 graph_id TEXT NOT NULL REFERENCES graph_execution(graph_id), name TEXT NOT NULL,
 generation INTEGER NOT NULL DEFAULT 0 CHECK(typeof(generation)='integer' AND generation>=0),
 ready_seq INTEGER CHECK(ready_seq IS NULL OR (typeof(ready_seq)='integer' AND ready_seq>=0)),
 wait_reason TEXT, context_id TEXT REFERENCES task_contexts(id),
 next_call_seq INTEGER NOT NULL DEFAULT 0 CHECK(typeof(next_call_seq)='integer' AND next_call_seq>=0),
 bindings_json TEXT NOT NULL DEFAULT '[]', planned_expert_id TEXT NOT NULL,
 PRIMARY KEY(graph_id,name), FOREIGN KEY(graph_id,name) REFERENCES graph_nodes(graph_id,name));
CREATE UNIQUE INDEX node_ready ON node_schedule(graph_id,ready_seq) WHERE ready_seq IS NOT NULL;
CREATE TABLE graph_leases(
 graph_id TEXT PRIMARY KEY NOT NULL REFERENCES graph_execution(graph_id), owner_id TEXT,
 epoch INTEGER NOT NULL DEFAULT 0 CHECK(typeof(epoch)='integer' AND epoch>=0),
 expires_at REAL NOT NULL DEFAULT 0 CHECK(typeof(expires_at) IN ('real','integer') AND expires_at>=0));
CREATE TABLE model_calls(
 id TEXT PRIMARY KEY NOT NULL, task_id TEXT NOT NULL, graph_id TEXT NOT NULL,
 stage TEXT NOT NULL CHECK(stage IN ('worker','review','summary')),
 call_seq INTEGER NOT NULL CHECK(typeof(call_seq)='integer' AND call_seq>=0),
 task_version INTEGER NOT NULL CHECK(typeof(task_version)='integer' AND task_version>=0),
 owner_id TEXT NOT NULL, epoch INTEGER NOT NULL CHECK(typeof(epoch)='integer' AND epoch>=1),
 resource_policy_id TEXT NOT NULL REFERENCES resource_policies(id),
 expert_key TEXT NOT NULL, model_key TEXT NOT NULL,
 budget_scope TEXT NOT NULL REFERENCES budget_scopes(id),
 state TEXT NOT NULL CHECK(state IN ('reserved','sent','unknown','settled','abandoned')),
 quote_json TEXT NOT NULL, request_digest TEXT NOT NULL, receipt_json TEXT,
 text_reserved INTEGER NOT NULL DEFAULT 0 CHECK(typeof(text_reserved)='integer' AND text_reserved>=0),
 reserved_at REAL NOT NULL, sent_at REAL, closed_at REAL,
 UNIQUE(task_id,call_seq), FOREIGN KEY(graph_id) REFERENCES graph_execution(graph_id),
 FOREIGN KEY(graph_id,task_id) REFERENCES graph_nodes(graph_id,task_id),
 CHECK((state='reserved' AND sent_at IS NULL AND closed_at IS NULL)
    OR (state IN ('sent','unknown') AND sent_at IS NOT NULL AND closed_at IS NULL)
    OR (state='settled' AND sent_at IS NOT NULL AND closed_at IS NOT NULL)
    OR (state='abandoned' AND sent_at IS NULL AND closed_at IS NOT NULL)));
CREATE UNIQUE INDEX one_active_call ON model_calls(task_id) WHERE state IN ('reserved','sent','unknown');
CREATE INDEX active_expert_calls ON model_calls(resource_policy_id,expert_key,state);
CREATE INDEX active_model_calls ON model_calls(resource_policy_id,model_key,state);
CREATE TABLE call_receipts(
 call_id TEXT PRIMARY KEY NOT NULL REFERENCES model_calls(id), receipt_json TEXT NOT NULL,
 receipt_digest TEXT NOT NULL, created_at REAL NOT NULL,
 CHECK(length(CAST(receipt_json AS BLOB))<=2048));
CREATE TABLE scheduling_events(
 seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT NOT NULL UNIQUE,
 graph_id TEXT NOT NULL REFERENCES graph_execution(graph_id), task_id TEXT REFERENCES tasks(id),
 type TEXT NOT NULL, payload_json TEXT NOT NULL, created_at REAL NOT NULL,
 CHECK(length(CAST(payload_json AS BLOB))<=2048));
CREATE INDEX graph_schedule_events ON scheduling_events(graph_id,seq);
CREATE TABLE scheduling_clock(
 id INTEGER PRIMARY KEY CHECK(id=1), last_wall REAL NOT NULL,
 CHECK(typeof(last_wall) IN ('real','integer') AND last_wall>=0));
"""

# Preserve the Task row shape for _task without loading any private text into
# operator reads. The scheduler and runtime continue to read the full row.
_PUBLIC_TASK = """
t.id, t.status, t.expert_id, t.attempts, t.revisions, t.version,
t.usage_in, t.usage_out, t.created_at, t.updated_at,
'' AS prompt, NULL AS result, NULL AS summary, NULL AS feedback
"""
_TIMERS = "n.graph_id, n.deadline_at, n.retry_at"


class EventEntry(TypedDict):
    type: str
    actor: str
    payload: dict[str, object]


MAX_EVENT_PAGE_SIZE = 200


class GraphLimits(NamedTuple):
    nodes: int
    edges: int
    size: int


class GraphTooLarge(ValueError):
    """The operator graph cannot fit in the requested read budget."""


class EventRow(NamedTuple):
    """Safe journal fields only, including for unknown failures."""

    id: str
    type: str
    created_at: float
    reason_code: str | None


def _create_private_database(path: str | PathLike[str]) -> None:
    """Create a new database with owner-only permissions before SQLite opens it."""
    if os.fspath(path) == ":memory:":
        return
    flags = os.O_CREAT | os.O_EXCL | os.O_RDWR
    if hasattr(os, "O_CLOEXEC"):
        flags |= os.O_CLOEXEC
    try:
        descriptor = os.open(path, flags, 0o600)
    except FileExistsError:
        return
    os.close(descriptor)


def _failure_code(raw: str | None) -> str:
    if raw is None:
        return "unknown"
    try:
        payload = json.loads(raw)
    except (ValueError, RecursionError):
        return "unknown"
    return failure_code(payload)


def _schema_sql(sql: str) -> str:
    # Ignore formatting, while preserving literals and token boundaries:
    # 'work ing' differs from 'working', and T EXT differs from TEXT.
    sql = re.sub(
        r"\A(CREATE\s+(?:TABLE|(?:UNIQUE\s+)?INDEX)\s+)IF\s+NOT\s+EXISTS\s+",
        r"\1", sql.strip(),
    )
    tokens = re.findall(
        r"""'(?:''|[^'])*'|"(?:[^"]|"")*"|`(?:[^`]|``)*`|\[[^]]*\]|\w+|[^\s]""",
        sql.rstrip(";"),
    )
    return " ".join(tokens)


@lru_cache(maxsize=4)
def _expected_schema(version: int, with_fts: bool = False,
                     with_vector: bool = False) -> dict[str, tuple[str, str]]:
    # Build the reference independently of the database being opened. No user
    # data or private side-table content is read while verifying its layout.
    conn = sqlite3.connect(":memory:")
    try:
        if version not in (1, 2, 3):
            raise ValueError(f"unsupported ForgeMind database version {version}")
        if with_fts and version != 3:
            raise ValueError("lexical indexes require schema version 3")
        if with_vector and version != 3:
            raise ValueError("vector indexes require schema version 3")
        memory_schema = MEMORY_SCHEMA if version < 3 else ""
        reference = SCHEMA + memory_schema + (V2_SCHEMA if version >= 2 else "")
        for statement in reference.split(";"):
            if statement.strip():
                conn.execute(statement)
        if version == 3:
            # SQLite quotes the final name on ALTER TABLE RENAME. Match that
            # canonical declaration without loosening v1/v2 layout checks.
            table, *indexes = V3_MEMORY_SCHEMA.split(";")
            conn.execute(table.replace("IF NOT EXISTS memories(", "memories_v3("))
            conn.execute("ALTER TABLE memories_v3 RENAME TO memories")
            for statement in indexes + V3_SIDECAR_SCHEMA.split(";"):
                if statement.strip():
                    conn.execute(statement)
            if with_fts:
                from ..memory import FTS_SCHEMA

                # Let this SQLite build declare its real FTS5 shadow objects.
                for statement in FTS_SCHEMA:
                    conn.execute(statement)
            if with_vector:
                from ..vector import VECTOR_SCHEMA

                for statement in VECTOR_SCHEMA:
                    conn.execute(statement)
        return {name: (kind, _schema_sql(sql)) for name, kind, sql in conn.execute(
            "SELECT name,type,sql FROM sqlite_master WHERE sql IS NOT NULL"
        )}
    finally:
        conn.close()


class SqliteTaskRepository:
    """Persist each snapshot, event and optional record in one transaction."""

    # commit serializes the snapshot immediately and checks the prior version.
    can_reuse_snapshot = True

    def __init__(self, path: str | PathLike[str] = ":memory:", *, read_only: bool = False) -> None:
        if os.fspath(path) != ":memory:":
            database = Path(path)
            wal = Path(str(database) + "-wal")
            if database.exists() and database.stat().st_size:
                # Even a read-only SQLite connection can create WAL sidecars.
                # immutable is safe only when no pending WAL must be read.
                # With a pending WAL, mode=ro prevents rejected opens from
                # checkpointing user data, but may create/update the SHM index.
                immutable = not wal.exists() or not wal.stat().st_size
                uri = database.resolve().as_uri() + "?mode=ro"
                probe = sqlite3.connect(uri + ("&immutable=1" if immutable else ""), uri=True)
                try:
                    version = probe.execute("PRAGMA user_version").fetchone()[0]
                    if version not in (0, 1, 2, 3):
                        raise ValueError(f"Unsupported ForgeMind database version {version}")
                    if version == 0 and probe.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone():
                        raise ValueError("cannot initialize a nonempty ForgeMind version 0 database")
                    if version:
                        self._verify_schema(version, connection=probe)
                finally:
                    probe.close()
        if not read_only:
            _create_private_database(path)
        if read_only:
            # Encode the entire filename, including any '?' or '#' in it.
            path = Path(path).resolve(strict=True).as_uri() + "?mode=ro"
        self._conn = sqlite3.connect(path, uri=read_only, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        self._active_graphs: set[str] = set()
        self._read_only = read_only
        try:
            version = self._conn.execute("PRAGMA user_version").fetchone()[0]
            if version not in (0, 1, 2, 3):
                raise ValueError(f"Unsupported ForgeMind database version {version}")
            if read_only:
                if version == 0:
                    raise ValueError("expected an existing ForgeMind v1/v2/v3 database")
                self._verify_schema(version)
                self._conn.execute("PRAGMA foreign_keys=ON")
                self._conn.execute("PRAGMA query_only=ON")
                self._schema_version = version
                self.memory = SqliteMemoryStore(self._conn, self._lock)
                return
            empty = not self._conn.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
            if version == 0 and not empty:
                raise ValueError("cannot initialize a nonempty ForgeMind version 0 database")
            if version != 0:
                self._verify_schema(version)
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA foreign_keys=ON")
            if version == 0:
                if empty:
                    self._conn.executescript(SCHEMA + MEMORY_SCHEMA)
                self._conn.execute("PRAGMA user_version=1")
                self._conn.commit()
            self.memory = SqliteMemoryStore(self._conn, self._lock)
            self._schema_version = version or 1
        except BaseException:
            self._conn.close()
            raise

    def _verify_schema(self, version: int, *, connection: sqlite3.Connection | None = None) -> None:
        connection = self._conn if connection is None else connection
        actual = {name: (kind, _schema_sql(sql))
                  for name, kind, sql in connection.execute(
                      "SELECT name,type,sql FROM sqlite_master WHERE sql IS NOT NULL"
                  )}
        with_fts = version == 3 and "memory_fts" in actual
        with_vector = version == 3 and "memory_vector_state" in actual
        if actual != _expected_schema(version, with_fts, with_vector):
            raise ValueError(f"invalid ForgeMind database layout for version {version}")

    def _verify_integrity(self) -> None:
        if ([row[0] for row in self._conn.execute("PRAGMA integrity_check")] != ["ok"]
                or self._conn.execute("PRAGMA foreign_key_check").fetchone() is not None):
            raise ValueError("invalid ForgeMind database integrity")

    def _migrate_memory_v3(self) -> None:
        """Rebuild and backfill inside migrate's transaction; no commits here."""
        table, *indexes = V3_MEMORY_SCHEMA.split(";")
        self._conn.execute(table.replace("IF NOT EXISTS memories(", "memories_v3("))
        columns = ",".join(MEMORY_COLUMNS)
        count = self._conn.execute("SELECT count(*) FROM memories").fetchone()[0]
        self._conn.execute(f"INSERT INTO memories_v3({columns}) SELECT {columns} FROM memories")
        if self._conn.execute("SELECT count(*) FROM memories_v3").fetchone()[0] != count:
            raise ValueError("memory migration row count mismatch")
        self._conn.execute("DROP TABLE memories")
        self._conn.execute("ALTER TABLE memories_v3 RENAME TO memories")
        for statement in indexes:
            if statement.strip():
                self._conn.execute(statement)
        for statement in V3_SIDECAR_SCHEMA.split(";"):
            if statement.strip():
                self._conn.execute(statement)
        self._conn.execute(
            "INSERT INTO memory_collection VALUES (1,0,?)", (MEMORY_CONFIG_VERSION,),
        )
        for row in self._conn.execute("SELECT * FROM memories ORDER BY id"):
            item = _memory(row)
            state = ("quarantined" if item.layer != "working"
                     and not _independent(item.author, item.verifier) else "active")
            _insert_meta(self._conn, item, state)
            if item.verifier is not None:
                _insert_legacy_assessment(self._conn, item)

    def migrate(self, target_version: int = 2) -> None:
        """Explicit v1→v2 or v1/v2→v3; default remains Phase 7's v2."""
        if type(target_version) is not int or target_version not in (2, 3):
            raise ValueError("only migration to version 2 or 3 is supported")
        with self._lock:
            version = self._conn.execute("PRAGMA user_version").fetchone()[0]
            if version not in (1, 2, 3) or version > target_version:
                raise ValueError(f"cannot migrate ForgeMind database version {version}")
            if self._conn.in_transaction:
                raise ValueError("migration requires no active transaction")
            self._verify_schema(version)
            if target_version == 3:
                self._verify_integrity()
            if version == target_version:
                self._schema_version = version
                return
            if self._read_only:
                raise ValueError("migration requires a writable repository")
            foreign_keys = self._conn.execute("PRAGMA foreign_keys").fetchone()[0]
            try:
                if target_version == 3:
                    # This must precede BEGIN: SQLite ignores FK toggles inside
                    # a transaction. It avoids old self-FK enforcement on DROP.
                    self._conn.execute("PRAGMA foreign_keys=OFF")
                self._conn.execute("BEGIN IMMEDIATE")
                # Recheck after obtaining the cross-connection writer lock.
                version = self._conn.execute("PRAGMA user_version").fetchone()[0]
                if version not in (1, 2, 3) or version > target_version:
                    raise ValueError("database version changed during migration")
                self._verify_schema(version)
                if target_version == 3:
                    self._verify_integrity()
                if version == 1:
                    for statement in V2_SCHEMA.split(";"):
                        if statement.strip():
                            self._conn.execute(statement)
                if target_version == 3 and version < 3:
                    self._migrate_memory_v3()
                self._conn.execute(f"PRAGMA user_version={target_version}")
                self._verify_schema(target_version)
                if target_version == 3:
                    self._verify_integrity()
                self._conn.commit()
                self._schema_version = target_version
            except BaseException:
                self._conn.rollback()
                raise
            finally:
                self._conn.execute(f"PRAGMA foreign_keys={foreign_keys}")

    def close(self) -> None:
        """Release the connection when the caller finishes using the repository."""
        with self._lock:
            self._conn.close()

    def _row(self, task: Task) -> tuple[object, ...]:
        return (
            task.id,
            task.prompt,
            task.status.value,
            task.expert_id,
            task.attempts,
            task.revisions,
            task.version,
            task.result,
            task.summary,
            task.feedback,
            task.usage.input_tokens,
            task.usage.output_tokens,
            task.created_at,
            task.updated_at,
        )

    def create(self, task: Task) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO tasks VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                self._row(task),
            )

    def create_graph(
        self, graph_id: str, tasks: dict[str, Task], parents: dict[str, tuple[str, ...]]
    ) -> None:
        with self._lock, self._conn:
            self._conn.execute("INSERT INTO graphs VALUES (?)", (graph_id,))
            self._conn.executemany(
                "INSERT INTO tasks VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (self._row(task) for task in tasks.values()),
            )
            self._conn.executemany(
                "INSERT INTO graph_nodes(graph_id,name,task_id,parents) VALUES (?,?,?,?)",
                (
                    (graph_id, name, task.id, json.dumps(parents[name]))
                    for name, task in tasks.items()
                ),
            )

    def preflight_managed_graph(
        self, graph_id: str, tasks: dict[str, Task],
        parents: dict[str, tuple[str, ...]], *, policy: ExecutionPolicy,
        profiles: tuple[FrozenExpert, ...],
        bindings: Mapping[str, Sequence[ParentBinding]] | None = None,
    ) -> tuple[dict[str, str], str, int]:
        """Validate initial quotas without writing or invoking the router."""
        limits = policy.limits
        if not tasks or len(tasks) > limits.nodes:
            raise ValueError("managed graph node limit exceeded")
        if set(tasks) != set(parents):
            raise ValueError("managed graph membership mismatch")
        for name in (graph_id, *tasks):
            if type(name) is not str or not name.strip() or "\x00" in name:
                raise ValueError("invalid managed graph or node name")
            try:
                name.encode("utf-8")
            except UnicodeError:
                raise ValueError("invalid managed graph or node name") from None
        for task in tasks.values():
            if (type(task.prompt) is not str or not task.prompt.strip()
                    or "\x00" in task.prompt):
                raise ValueError("invalid managed prompt")
            try:
                if exceeds_text_limit(task.prompt):
                    raise ValueError("managed prompt exceeds text byte limit")
            except UnicodeError:
                raise ValueError("invalid managed prompt") from None
        for links in parents.values():
            if type(links) not in (tuple, list) or any(
                type(parent) is not str or parent not in tasks for parent in links
            ):
                raise ValueError("unknown managed prerequisite")
            if len(set(links)) != len(links):
                raise ValueError("duplicate managed prerequisite")
        tuple(TopologicalSorter(parents).static_order())
        if any(len(name.encode("utf-8")) > limits.name_bytes
               for name in (graph_id, *tasks)):
            raise ValueError("managed graph name byte limit exceeded")
        if sum(map(len, parents.values())) > limits.edges:
            raise ValueError("managed graph edge limit exceeded")
        dependencies = {name: canonical_json(parents[name]) for name in tasks}
        if sum(len(raw.encode("utf-8")) for raw in dependencies.values()) > limits.dependency_bytes:
            raise ValueError("managed graph dependency byte limit exceeded")
        if type(profiles) is not tuple or not all(type(p) is FrozenExpert for p in profiles):
            raise ValueError("profiles must be a tuple of FrozenExpert")
        profile_ids = {p.id for p in profiles}
        if len(profile_ids) != len(profiles) or "reviewer" not in profile_ids:
            raise ValueError("managed graph requires unique profiles including reviewer")
        profiles_json = canonical_json([asdict(profile) for profile in profiles])
        bound = validate_bindings(bindings, parents, max_parents=limits.context_parents,
                                  policy_id=policy.context_policy_id)
        private_bytes = len(profiles_json.encode("utf-8")) + sum(
            len(task.prompt.encode("utf-8")) for task in tasks.values()
        )
        if bound:
            # Account for every persisted binding list in a bound graph,
            # including empty lists. Unbound graphs retain increment A's quota.
            private_bytes += sum(len(bindings_json(bound.get(name, ())).encode("utf-8"))
                                 for name in tasks)
        if private_bytes > limits.private_bytes:
            raise ValueError("managed graph private byte limit exceeded")
        return dependencies, profiles_json, private_bytes

    def create_managed_graph(
        self, graph_id: str, tasks: dict[str, Task],
        parents: dict[str, tuple[str, ...]], *, policy: ExecutionPolicy,
        profiles: tuple[FrozenExpert, ...], planned: Mapping[str, str],
        bindings: Mapping[str, Sequence[ParentBinding]] | None = None,
    ) -> None:
        """Recheck quotas, then atomically persist the graph and frozen plan."""
        bound = validate_bindings(bindings, parents, max_parents=policy.limits.context_parents,
                                  policy_id=policy.context_policy_id)
        dependencies, profiles_json, private_bytes = self.preflight_managed_graph(
            graph_id, tasks, parents, policy=policy, profiles=profiles, bindings=bound,
        )
        limits = policy.limits
        profile_ids = {p.id for p in profiles}
        if set(tasks) != set(planned) or any(
            expert not in profile_ids or expert == "reviewer" for expert in planned.values()
        ):
            raise ValueError("invalid planned expert")
        policy_json = policy.canonical_json()
        roots = {name: seq for seq, name in enumerate(
            sorted(name for name in tasks if not parents[name])
        )}
        with self._lock, self._conn:
            if self._conn.execute("PRAGMA user_version").fetchone()[0] != 2:
                raise ValueError("managed submit requires explicit migrate(2)")
            self._conn.execute("INSERT INTO graphs VALUES (?)", (graph_id,))
            self._conn.executemany(
                "INSERT INTO tasks VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (self._row(task) for task in tasks.values()),
            )
            self._conn.executemany(
                "INSERT INTO graph_nodes(graph_id,name,task_id,parents) VALUES (?,?,?,?)",
                ((graph_id, name, task.id, dependencies[name]) for name, task in tasks.items()),
            )
            self._conn.execute(
                "INSERT INTO graph_execution(graph_id,policy_json,policy_digest,profiles_json,"
                "next_ready_seq,private_limit,private_bytes) VALUES (?,?,?,?,?,?,?)",
                (graph_id, policy_json, policy.policy_digest, profiles_json, len(roots),
                 limits.private_bytes, private_bytes),
            )
            self._conn.executemany(
                "INSERT INTO node_schedule(graph_id,name,planned_expert_id,ready_seq,wait_reason,bindings_json) "
                "VALUES (?,?,?,?,?,?)",
                ((graph_id, name, planned[name], roots.get(name),
                  None if name in roots else "dependencies", bindings_json(bound.get(name, ())))
                 for name in tasks),
            )

    def is_managed_graph(self, graph_id: str) -> bool:
        with self._lock:
            if self._conn.execute("PRAGMA user_version").fetchone()[0] != 2:
                return False
            return self._conn.execute(
                "SELECT 1 FROM graph_execution WHERE graph_id=?", (graph_id,)
            ).fetchone() is not None

    def get_node_schedules(self, graph_id: str) -> list[NodeSchedule]:
        with self._lock:
            return self._node_schedules(graph_id)

    def _node_schedules(self, graph_id: str) -> list[NodeSchedule]:
        return [NodeSchedule(**dict(row)) for row in self._conn.execute(
            "SELECT graph_id,name,planned_expert_id,ready_seq,generation,wait_reason,next_call_seq,"
            "context_id AS bound_context_id "
            "FROM node_schedule WHERE graph_id=? ORDER BY name", (graph_id,)
        )]

    def load_managed_graph(
        self, graph_id: str,
    ) -> tuple[ExecutionPolicy, tuple[FrozenExpert, ...], list[NodeSchedule]]:
        """Trusted-host read of private configuration, with digest verification."""
        with self._lock:
            row = self._conn.execute(
                "SELECT policy_json,policy_digest,profiles_json,next_ready_seq "
                "FROM graph_execution WHERE graph_id=?", (graph_id,)
            ).fetchone()
            if row is None:
                raise ValueError("not a managed graph")
            if json_digest(row["policy_json"]) != row["policy_digest"]:
                raise ValueError("policy_digest mismatch")
            policy = ExecutionPolicy.from_json(row["policy_json"])
            try:
                values = json.loads(row["profiles_json"])
                if type(values) is not list or not values:
                    raise ValueError("invalid profiles")
                if any(not value.get("profile_digest") for value in values):
                    raise ValueError("missing profile_digest")
                profiles = tuple(FrozenExpert(**value) for value in values)
                if canonical_json([asdict(p) for p in profiles]) != row["profiles_json"]:
                    raise ValueError("noncanonical profiles")
            except (TypeError, AttributeError) as error:
                raise ValueError("invalid profiles") from error
            ids = {p.id for p in profiles}
            if len(ids) != len(profiles) or "reviewer" not in ids:
                raise ValueError("invalid managed profiles")
            schedules = self._node_schedules(graph_id)
            names = {r[0] for r in self._conn.execute(
                "SELECT name FROM graph_nodes WHERE graph_id=?", (graph_id,)
            )}
            if {s.name for s in schedules} != names or not names:
                raise ValueError("incomplete node schedules")
            if any(s.planned_expert_id not in ids or s.planned_expert_id == "reviewer"
                   or (s.ready_seq is not None and s.ready_seq >= row["next_ready_seq"])
                   for s in schedules):
                raise ValueError("invalid managed node schedule")
            tickets = [s.ready_seq for s in schedules if s.ready_seq is not None]
            if len(tickets) != len(set(tickets)):
                raise ValueError("duplicate managed ready sequence")
            # An interrupted freeze always commits its link with the row. An
            # unlinked row is corruption, even if bindings were also removed.
            if self._conn.execute(
                "SELECT 1 FROM task_contexts c LEFT JOIN graph_nodes n "
                "ON n.graph_id=c.graph_id AND n.task_id=c.task_id "
                "LEFT JOIN node_schedule s ON s.graph_id=n.graph_id AND s.name=n.name "
                "WHERE c.graph_id=? AND (s.context_id IS NULL OR s.context_id!=c.id) LIMIT 1",
                (graph_id,),
            ).fetchone() is not None:
                raise ValueError("invalid_context")
            self._context_bindings(graph_id, policy)
            return policy, profiles, schedules

    def _context_bindings(
        self, graph_id: str, policy: ExecutionPolicy,
    ) -> dict[str, tuple[ParentBinding, ...]]:
        """Read only canonical, semantically valid bindings. Caller holds _lock."""
        try:
            rows = self._conn.execute(
                "SELECT n.name,n.parents,s.bindings_json FROM graph_nodes n "
                "LEFT JOIN node_schedule s ON s.graph_id=n.graph_id AND s.name=n.name "
                "WHERE n.graph_id=? ORDER BY n.name", (graph_id,),
            ).fetchall()
            parents, bindings = {}, {}
            names = {row["name"] for row in rows}
            if not rows:
                raise ValueError()
            for row in rows:
                links = json.loads(row["parents"])
                if (type(links) is not list or any(type(p) is not str or p not in names for p in links)
                        or len(set(links)) != len(links)):
                    raise ValueError()
                parents[row["name"]] = links
                values = json.loads(row["bindings_json"])
                if (type(values) is not list or any(type(v) is not dict
                        or set(v) != {"parent_name", "field", "max_bytes"} for v in values)):
                    raise ValueError()
                entries = tuple(ParentBinding(**value) for value in values)
                if bindings_json(entries) != row["bindings_json"]:
                    raise ValueError()
                bindings[row["name"]] = entries
            result = validate_bindings(bindings, parents, max_parents=policy.limits.context_parents,
                                       policy_id=policy.context_policy_id)
            if any(bindings[name] != entries for name, entries in result.items()):
                raise ValueError()
            return result
        except (ValueError, TypeError, KeyError, UnicodeError):
            raise ValueError("invalid_context_bindings") from None

    def get_context_bindings(self, graph_id: str) -> dict[str, tuple[ParentBinding, ...]]:
        """Trusted-host read; the load_managed_graph triple remains unchanged."""
        policy, _, _ = self.load_managed_graph(graph_id)
        with self._lock:
            return self._context_bindings(graph_id, policy)

    def _validate_context_bundle(
        self, graph_id: str, name: str, bundle: ContextBundle,
    ) -> None:
        """Enforce the persisted export contract even without a scheduler.

        Caller holds _lock. Terminal children may legitimately retain a bundle
        after failure or cancellation; parent eligibility must still hold.
        """
        row = self._conn.execute(
            "SELECT e.policy_json,e.policy_digest,n.parents,s.bindings_json "
            "FROM graph_execution e JOIN graph_nodes n ON n.graph_id=e.graph_id "
            "JOIN node_schedule s ON s.graph_id=n.graph_id AND s.name=n.name "
            "WHERE e.graph_id=? AND n.name=?", (graph_id, name),
        ).fetchone()
        if row is None or json_digest(row["policy_json"]) != row["policy_digest"]:
            raise ValueError("invalid_context")
        policy = ExecutionPolicy.from_json(row["policy_json"])
        links = json.loads(row["parents"])
        values = json.loads(row["bindings_json"])
        if (type(links) is not list or any(type(p) is not str for p in links)
                or len(set(links)) != len(links) or type(values) is not list
                or any(type(v) is not dict or set(v) != {"parent_name", "field", "max_bytes"}
                       for v in values)):
            raise ValueError("invalid_context")
        entries = tuple(ParentBinding(**value) for value in values)
        bound = validate_bindings({name: entries}, {name: links},
            max_parents=policy.limits.context_parents, policy_id=policy.context_policy_id)
        if (bindings_json(entries) != row["bindings_json"]
                or entries != bound.get(name, ())):
            raise ValueError("invalid_context")
        if (bundle.policy_id != policy.context_policy_id
                or tuple(p.parent_name for p in bundle.provenance) != tuple(b.parent_name for b in entries)
                or any(len(canonical_json(value["summary"]).encode("utf-8")) - 2 > binding.max_bytes
                       for value, binding in zip(json.loads(bundle.content), entries))):
            raise ValueError("invalid_context")
        for source in bundle.provenance:
            parent = self._conn.execute(
                "SELECT t.id,t.status,t.version FROM graph_nodes n JOIN tasks t ON t.id=n.task_id "
                "WHERE n.graph_id=? AND n.name=?", (graph_id, source.parent_name),
            ).fetchone()
            if (parent is None or parent["id"] != source.task_id
                    or parent["version"] != source.version or parent["status"] != TaskStatus.COMPLETED.value):
                raise ValueError("invalid_context_parent")

    def _task_context(
        self, graph_id: str, name: str, *, policy_id: str, policy_digest: str,
    ) -> ContextBundle | None:
        """Check ownership, canonical data and the export contract. Holds _lock."""
        try:
            node = self._conn.execute(
                "SELECT n.task_id,s.context_id FROM graph_nodes n JOIN node_schedule s "
                "ON s.graph_id=n.graph_id AND s.name=n.name WHERE n.graph_id=? AND n.name=?",
                (graph_id, name),
            ).fetchone()
            if node is None:
                raise ValueError()
            rows = self._conn.execute(
                "SELECT * FROM task_contexts WHERE id=? OR task_id=?",
                (node["context_id"], node["task_id"]),
            ).fetchall()
            if node["context_id"] is None and not rows:
                return None
            if len(rows) != 1:
                raise ValueError()
            row = rows[0]
            if (row["id"] != node["context_id"] or row["graph_id"] != graph_id
                    or row["task_id"] != node["task_id"] or row["policy_digest"] != policy_digest):
                raise ValueError()
            values = json.loads(row["provenance_json"])
            if type(values) is not list:
                raise ValueError()
            bundle = ContextBundle(row["content"], row["digest"], policy_id, row["policy_digest"],
                                   tuple(ContextProvenance(**v) for v in values))
            if bundle.provenance_json() != row["provenance_json"]:
                raise ValueError()
            self._validate_context_bundle(graph_id, name, bundle)
            return bundle
        except (ValueError, TypeError, KeyError, UnicodeError):
            raise ValueError("invalid_context") from None

    def get_task_context(
        self, graph_id: str, name: str, *, policy_id: str, policy_digest: str,
    ) -> ContextBundle | None:
        with self._lock:
            return self._task_context(graph_id, name, policy_id=policy_id, policy_digest=policy_digest)

    def freeze_task_context(
        self, graph_id: str, name: str, bundle: ContextBundle, *, expected_version: int,
    ) -> ContextBundle:
        """Atomically freeze content, link the node and charge private bytes once.

        This transaction precedes the engine's separate assignment commit. A
        crash between them leaves a CREATED task whose bundle is reused.
        """
        if type(bundle) is not ContextBundle or type(expected_version) is not int or expected_version < 0:
            raise ValueError("invalid_context")
        with self._lock, self._conn:
            existing = self._task_context(graph_id, name, policy_id=bundle.policy_id,
                                           policy_digest=bundle.policy_digest)
            if existing is not None:
                return existing
            node = self._conn.execute(
                "SELECT t.id,t.status,t.version FROM tasks t JOIN graph_nodes n ON n.task_id=t.id "
                "WHERE n.graph_id=? AND n.name=?", (graph_id, name),
            ).fetchone()
            if node["version"] != expected_version or node["status"] != TaskStatus.CREATED.value:
                raise ConcurrencyError("context_checkpoint_changed")
            self._validate_context_bundle(graph_id, name, bundle)
            provenance = bundle.provenance_json()
            size = len(bundle.content.encode("utf-8")) + len(provenance.encode("utf-8"))
            cursor = self._conn.execute(
                "UPDATE graph_execution SET private_bytes=private_bytes+? WHERE graph_id=? "
                "AND ?<=private_limit-private_bytes-private_reserved", (size, graph_id, size),
            )
            if cursor.rowcount != 1:
                raise ContextDenied()
            context_id = uuid4().hex
            self._conn.execute(
                "INSERT INTO task_contexts(id,graph_id,task_id,content,digest,provenance_json,policy_digest) "
                "VALUES (?,?,?,?,?,?,?)", (context_id, graph_id, node["id"], bundle.content,
                    bundle.digest, provenance, bundle.policy_digest),
            )
            self._conn.execute(
                "UPDATE node_schedule SET context_id=? WHERE graph_id=? AND name=?",
                (context_id, graph_id, name),
            )
            return bundle

    def queue_nodes(
        self, graph_id: str, *, enqueue: Iterable[str] = (), clear: Iterable[str] = (),
        wait_reason: str | None = None, consumed: bool = False,
    ) -> list[NodeSchedule]:
        """Keep existing tickets; allocate new ones only from the durable tail."""
        with self._lock, self._conn:
            row = self._conn.execute(
                "SELECT next_ready_seq FROM graph_execution WHERE graph_id=?", (graph_id,)
            ).fetchone()
            if row is None:
                raise ValueError("not a managed graph")
            seq = row[0]
            for name in clear:
                cursor = self._conn.execute(
                    "UPDATE node_schedule SET ready_seq=NULL,wait_reason=?,generation=generation+? "
                    "WHERE graph_id=? AND name=?",
                    (wait_reason, int(consumed), graph_id, name),
                )
                if cursor.rowcount != 1:
                    raise ValueError("unknown scheduled node")
            queued = []
            for name in enqueue:
                current = self._conn.execute(
                    "SELECT ready_seq FROM node_schedule WHERE graph_id=? AND name=?",
                    (graph_id, name),
                ).fetchone()
                if current is None:
                    raise ValueError("unknown scheduled node")
                if current[0] is None:
                    if seq >= 2**63 - 1:
                        raise ValueError("ready sequence exhausted")
                    self._conn.execute(
                        "UPDATE node_schedule SET ready_seq=?,wait_reason=NULL WHERE graph_id=? AND name=?",
                        (seq, graph_id, name),
                    )
                    seq += 1
                queued.append(NodeSchedule(**dict(self._conn.execute(
                    "SELECT graph_id,name,planned_expert_id,ready_seq,generation,wait_reason,next_call_seq,"
                    "context_id AS bound_context_id "
                    "FROM node_schedule WHERE graph_id=? AND name=?", (graph_id, name)
                ).fetchone())))
            self._conn.execute(
                "UPDATE graph_execution SET next_ready_seq=? WHERE graph_id=?", (seq, graph_id)
            )
            return queued

    def scheduling_snapshot(self, graph_id: str) -> SchedulingSnapshot:
        """Read counters and safe reasons without selecting any private text."""
        if not self.is_managed_graph(graph_id):
            raise ValueError("inspect requires a managed graph")
        with self._lock:
            rows = self._conn.execute(
                "SELECT n.name,s.name AS scheduled_name,s.ready_seq,s.wait_reason,t.status,"
                "n.retry_at,n.deadline_at,g.next_ready_seq,"
                "(SELECT count(*) FROM node_schedule WHERE graph_id=?) AS schedule_count "
                "FROM graph_execution g JOIN graph_nodes n ON n.graph_id=g.graph_id "
                "LEFT JOIN node_schedule s ON s.graph_id=n.graph_id AND s.name=n.name "
                "LEFT JOIN tasks t ON t.id=n.task_id WHERE g.graph_id=? ORDER BY n.name", (graph_id, graph_id)
            ).fetchall()
        # An inner join would hide missing schedules and undercount the graph.
        # Validate public scheduling metadata without loading profiles or text.
        if (not rows or rows[0]["schedule_count"] != len(rows)
                or any(r["scheduled_name"] is None for r in rows)):
            raise ValueError("incomplete node schedules")
        if any(r["status"] is None for r in rows):
            raise ValueError("missing graph task")
        tickets = [r["ready_seq"] for r in rows if r["ready_seq"] is not None]
        if any(ticket >= rows[0]["next_ready_seq"] for ticket in tickets):
            raise ValueError("invalid managed node schedule")
        if len(tickets) != len(set(tickets)):
            raise ValueError("duplicate managed ready sequence")
        pending = [r for r in rows if not TaskStatus(r["status"]).terminal]
        wake = [min(t for t in (r["retry_at"], r["deadline_at"]) if t is not None)
                for r in pending if r["retry_at"] is not None]
        ready = sum(r["ready_seq"] is not None for r in pending)
        return SchedulingSnapshot(
            graph_id, "fifo_v1", len(rows), ready, len(pending) - ready,
            rows[0]["next_ready_seq"],
            MappingProxyType({r["name"]: r["wait_reason"] for r in pending if r["wait_reason"]}),
            min(wake) if wake else None,
        )

    @contextmanager
    def coordinate(self, graph_id: str) -> Iterator[None]:
        """Reject overlapping runs on this repository, including listener reentry."""
        with self._lock:
            if graph_id in self._active_graphs:
                raise ConcurrencyError("graph already has an active coordinator")
            self._active_graphs.add(graph_id)
        try:
            yield
        finally:
            with self._lock:
                self._active_graphs.remove(graph_id)

    def load_graph(
        self, graph_id: str, *, redacted: bool = False, limits: GraphLimits | None = None,
    ) -> tuple[dict[str, Task], dict[str, list[str]]]:
        """Use one statement for the whole snapshot. Limit only operator reads."""
        columns = _PUBLIC_TASK if redacted else "t.*"
        tasks, parents = {}, {}
        edges = size = 0
        with self._lock:
            rows = self._conn.execute(
                f"SELECT {columns}, {_TIMERS}, n.name, n.parents "
                "FROM graph_nodes n LEFT JOIN tasks t ON t.id=n.task_id "
                "WHERE n.graph_id=? ORDER BY n.name LIMIT ?",
                (graph_id, -1 if limits is None else limits.nodes + 1),
            )
            try:
                for row in rows:
                    if limits is not None:
                        # These fields alone give a lower bound on the JSON size.
                        size += sum(len(row[k] or "") for k in ("id", "name", "expert_id"))
                        if len(tasks) >= limits.nodes or size > limits.size:
                            raise GraphTooLarge()
                    if row["id"] is None:
                        raise ValueError("missing graph task")
                    links = json.loads(row["parents"])
                    if not isinstance(links, list) or not all(type(p) is str for p in links):
                        raise ValueError("invalid graph parents")
                    if limits is not None:
                        edges += len(links)
                        size += sum(map(len, links))
                        if edges > limits.edges or size > limits.size:
                            raise GraphTooLarge()
                    tasks[row["name"]] = self._task(row)
                    parents[row["name"]] = links
            finally:
                rows.close()
        if not tasks:
            raise KeyError(graph_id)
        return tasks, parents

    def get(self, task_id: str, *, redacted: bool = False) -> Task:
        columns = _PUBLIC_TASK if redacted else "t.*"
        with self._lock:
            row = self._conn.execute(
                f"SELECT {columns}, {_TIMERS} FROM tasks t "
                "LEFT JOIN graph_nodes n ON t.id=n.task_id WHERE t.id=?", (task_id,)
            ).fetchone()
        if row is None:
            raise KeyError(task_id)
        return self._task(row)

    @staticmethod
    def _task(row: sqlite3.Row) -> Task:
        return Task(
            graph_id=row["graph_id"],
            deadline_at=row["deadline_at"],
            retry_at=row["retry_at"],
            prompt=row["prompt"],
            id=row["id"],
            status=TaskStatus(row["status"]),
            expert_id=row["expert_id"],
            attempts=row["attempts"],
            revisions=row["revisions"],
            version=row["version"],
            result=row["result"],
            summary=row["summary"],
            feedback=row["feedback"],
            usage=Usage(row["usage_in"], row["usage_out"]),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def commit(
        self,
        task: Task,
        event: TaskEvent,
        expected_version: int,
        *,
        record: TaskRecord | None = None,
    ) -> None:
        """Reject stale writes and advance the stored version by exactly one."""
        if (
            type(expected_version) is not int
            or type(task.version) is not int
            or task.version != expected_version + 1
        ):
            raise ConcurrencyError(
                f"Task {task.id} must advance one version from {expected_version}"
            )
        if event.task_id != task.id:
            raise ValueError("event belongs to another task")
        with self._lock, self._conn:
            self._update_task(task, expected_version)
            if task.graph_id is not None:
                cursor = self._conn.execute(
                    "UPDATE graph_nodes SET deadline_at=?,retry_at=? "
                    "WHERE graph_id=? AND task_id=?",
                    (task.deadline_at, task.retry_at, task.graph_id, task.id),
                )
                if cursor.rowcount != 1:
                    raise ValueError("graph membership mismatch")
                if self._schema_version >= 2 and (task.status.terminal or task.retry_at is not None):
                    self._conn.execute(
                        "UPDATE node_schedule SET ready_seq=NULL,wait_reason=? "
                        "WHERE graph_id=? AND name=(SELECT name FROM graph_nodes "
                        "WHERE graph_id=? AND task_id=?)",
                        (None if task.status.terminal else "retry",
                         task.graph_id, task.graph_id, task.id),
                    )
            self._insert_event(event)
            if record is not None:
                if record.task_id != task.id:
                    raise ValueError("record belongs to another task")
                if isinstance(record, AgentResult):
                    self._insert_run(record)
                elif isinstance(record, ReviewDecision):
                    self._insert_review(record)
                else:
                    raise TypeError("unknown task record")

    def _update_task(self, task: Task, expected_version: int) -> None:
        cursor = self._conn.execute(
            "UPDATE tasks SET prompt=?,status=?,expert_id=?,attempts=?,revisions=?,"
            "version=?,result=?,summary=?,feedback=?,usage_in=?,usage_out=?,updated_at=? "
            "WHERE id=? AND version=?",
            (
                task.prompt,
                task.status.value,
                task.expert_id,
                task.attempts,
                task.revisions,
                task.version,
                task.result,
                task.summary,
                task.feedback,
                task.usage.input_tokens,
                task.usage.output_tokens,
                task.updated_at,
                task.id,
                expected_version,
            ),
        )
        if cursor.rowcount != 1:
            raise ConcurrencyError(
                f"Task {task.id} no longer matches version {expected_version}"
            )

    def record_event(self, event: TaskEvent) -> None:
        """Persistence hook for standalone events published on the bus."""
        with self._lock, self._conn:
            self._insert_event(event)

    def _insert_event(self, event: TaskEvent) -> None:
        payload = event.payload
        encoded = "{}" if type(payload) is dict and not payload else json.dumps(payload)
        self._conn.execute(
            "INSERT INTO task_events VALUES (?,?,?,?,?,?)",
            (
                event.id,
                event.task_id,
                event.type,
                event.actor,
                encoded,
                event.created_at,
            ),
        )

    def record_run(self, run: AgentResult) -> None:
        with self._lock, self._conn:
            self._insert_run(run)

    def _insert_run(self, run: AgentResult) -> None:
        self._conn.execute(
            "INSERT INTO agent_runs VALUES (?,?,?,?,?,?,?)",
            (
                run.id,
                run.task_id,
                run.expert_id,
                run.output,
                run.usage.input_tokens,
                run.usage.output_tokens,
                run.created_at,
            ),
        )

    def record_review(self, review: ReviewDecision) -> None:
        with self._lock, self._conn:
            self._insert_review(review)

    def _insert_review(self, review: ReviewDecision) -> None:
        self._conn.execute(
            "INSERT INTO reviews VALUES (?,?,?,?,?,?,?)",
            (
                review.id,
                review.task_id,
                review.reviewer_id,
                review.verdict.value,
                review.feedback,
                review.rationale,
                review.created_at,
            ),
        )

    def events(self, task_id: str) -> list[EventEntry]:
        """Read independent event dictionaries in journal insertion order."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT type,actor,payload FROM task_events WHERE task_id=? ORDER BY rowid",
                (task_id,),
            ).fetchall()
        return [
            {
                "type": kind,
                "actor": actor,
                "payload": {} if raw == "{}" else json.loads(raw),
            }
            for kind, actor, raw in rows
        ]

    def event_window(
        self, task_id: str, after_id: str | None, limit: int
    ) -> tuple[int, tuple[EventRow, ...], bool] | None:
        """Return version, redacted rows and lookahead, or None for an absent anchor."""
        if type(limit) is not int or not 1 <= limit <= MAX_EVENT_PAGE_SIZE:
            raise ValueError("invalid_limit")
        # A single statement pins the version, task-scoped anchor and page to
        # one snapshot, even across connections. Preserve tasks with no events.
        # Select positions from the history index before fetching any payloads.
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT t.version, a.id AS anchor, e.rowid AS position,
                       e.id, e.type, e.created_at,
                       CASE WHEN e.type='task.failed' THEN e.payload END AS failure
                FROM tasks t
                LEFT JOIN task_events a ON a.id=:after AND a.task_id=t.id
                LEFT JOIN task_events e ON e.rowid IN (
                    SELECT h.rowid FROM task_events h
                    WHERE h.task_id=t.id AND (:after IS NULL OR a.rowid IS NOT NULL)
                      AND (:after IS NULL OR h.rowid>a.rowid)
                    ORDER BY h.rowid LIMIT :count
                )
                WHERE t.id=:task ORDER BY e.rowid
                """,
                {"task": task_id, "after": after_id, "count": limit + 1},
            ).fetchall()
        if not rows:
            raise KeyError(task_id)
        if after_id is not None and rows[0]["anchor"] is None:
            return None
        events = tuple(
            EventRow(
                row["id"], row["type"], row["created_at"],
                _failure_code(row["failure"]) if row["type"] == "task.failed" else None,
            )
            for row in rows[:limit]
            if row["position"] is not None
        )
        return rows[0]["version"], events, len(rows) > limit

    def verdicts(self, task_id: str) -> tuple[Verdict, ...]:
        """Read committed decisions in insertion order, without review text."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT verdict FROM reviews WHERE task_id=? ORDER BY rowid",
                (task_id,),
            ).fetchall()
        return tuple(Verdict(row[0]) for row in rows)
