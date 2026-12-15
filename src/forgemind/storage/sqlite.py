import json
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from os import PathLike
from pathlib import Path
from typing import NamedTuple, TypedDict

from ..core.errors import ConcurrencyError
from ..core.interfaces import TaskRecord
from ..core.models import (
    AgentResult,
    ReviewDecision,
    Task,
    TaskEvent,
    TaskStatus,
    Usage,
    Verdict,
)
from ..events import failure_code
from ..memory import SCHEMA as MEMORY_SCHEMA
from ..memory import SqliteMemoryStore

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


def _failure_code(raw: str | None) -> str:
    if raw is None:
        return "unknown"
    try:
        payload = json.loads(raw)
    except (ValueError, RecursionError):
        return "unknown"
    return failure_code(payload)


class SqliteTaskRepository:
    """Persist each snapshot, event and optional record in one transaction."""

    # commit serializes the snapshot immediately and checks the prior version.
    can_reuse_snapshot = True

    def __init__(self, path: str | PathLike[str] = ":memory:", *, read_only: bool = False) -> None:
        if read_only:
            # Encode the entire filename, including any '?' or '#' in it.
            path = Path(path).resolve(strict=True).as_uri() + "?mode=ro"
        self._conn = sqlite3.connect(path, uri=read_only, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        self._active_graphs: set[str] = set()
        try:
            version = self._conn.execute("PRAGMA user_version").fetchone()[0]
            if read_only:
                if version != 1:
                    raise ValueError("expected an existing ForgeMind v1 database")
                self._conn.execute("PRAGMA query_only=ON")
                self.memory = SqliteMemoryStore(self._conn, self._lock)
                return
            if version not in (0, 1):
                raise ValueError(
                    f"Unsupported ForgeMind database version {version}, expected 0 or 1"
                )
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA foreign_keys=ON")
            self._conn.executescript(SCHEMA + MEMORY_SCHEMA)
            self.memory = SqliteMemoryStore(self._conn, self._lock)
            self._conn.execute("PRAGMA user_version=1")
            self._conn.commit()
        except BaseException:
            self._conn.close()
            raise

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
