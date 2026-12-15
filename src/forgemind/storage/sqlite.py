import json
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from os import PathLike
from typing import TypedDict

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


TASK_SELECT = """
SELECT t.*, n.graph_id, n.deadline_at, n.retry_at, n.name, n.parents
FROM tasks t LEFT JOIN graph_nodes n ON t.id=n.task_id
"""


class EventEntry(TypedDict):
    type: str
    actor: str
    payload: dict[str, object]


class SqliteTaskRepository:
    """Persist each snapshot, event and optional record in one transaction."""

    # commit serializes the snapshot immediately and checks the prior version.
    can_reuse_snapshot = True

    def __init__(self, path: str | PathLike[str] = ":memory:") -> None:
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        self._active_graphs: set[str] = set()
        try:
            version = self._conn.execute("PRAGMA user_version").fetchone()[0]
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

    def load_graph(self, graph_id: str) -> tuple[dict[str, Task], dict[str, list[str]]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT t.*, n.graph_id, n.deadline_at, n.retry_at, n.name, n.parents "
                "FROM graph_nodes n LEFT JOIN tasks t ON t.id=n.task_id "
                "WHERE n.graph_id=? ORDER BY n.name",
                (graph_id,),
            ).fetchall()
        if not rows:
            raise KeyError(graph_id)
        if any(row["id"] is None for row in rows):
            raise ValueError("missing graph task")
        return (
            {row["name"]: self._task(row) for row in rows},
            {row["name"]: json.loads(row["parents"]) for row in rows},
        )

    def get(self, task_id: str) -> Task:
        with self._lock:
            row = self._conn.execute(
                TASK_SELECT + " WHERE t.id=?", (task_id,)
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

    def verdicts(self, task_id: str) -> tuple[Verdict, ...]:
        """Read committed decisions in insertion order, without review text."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT verdict FROM reviews WHERE task_id=? ORDER BY rowid",
                (task_id,),
            ).fetchall()
        return tuple(Verdict(row[0]) for row in rows)
