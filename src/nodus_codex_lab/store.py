from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

from .models import (
    ApprovalRequestRecord,
    MemoryRecord,
    RunArtifactRecord,
    RunEventRecord,
    RunRecord,
    TaskRecord,
    ToolInvocationRecord,
)


class SqliteBackedStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=5.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=DELETE")
        conn.execute("PRAGMA synchronous=NORMAL")
        return conn

    def _initialize(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS tasks (
                    task_id TEXT PRIMARY KEY,
                    payload_json TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS runs (
                    run_id TEXT PRIMARY KEY,
                    payload_json TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS approvals (
                    approval_id TEXT PRIMARY KEY,
                    payload_json TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS run_events (
                    event_id TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL,
                    timestamp TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_run_events_run_id_timestamp ON run_events(run_id, timestamp)"
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS run_artifacts (
                    artifact_id TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_run_artifacts_run_id ON run_artifacts(run_id)"
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS tool_invocations (
                    invocation_id TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL,
                    started_at TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_tool_invocations_run_id_started_at ON tool_invocations(run_id, started_at)"
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS memories (
                    memory_id TEXT PRIMARY KEY,
                    scope_type TEXT NOT NULL,
                    scope_key TEXT NOT NULL,
                    path TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_memories_scope_path_updated ON memories(scope_type, scope_key, path, updated_at)"
            )

    def _upsert_payload(self, table: str, key_column: str, key_value: str, payload_json: str) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                f"""
                INSERT INTO {table} ({key_column}, payload_json)
                VALUES (?, ?)
                ON CONFLICT({key_column}) DO UPDATE SET payload_json = excluded.payload_json
                """,
                (key_value, payload_json),
            )

    def save_task(self, task: TaskRecord) -> TaskRecord:
        self._upsert_payload("tasks", "task_id", task.task_id, task.model_dump_json())
        return task

    def get_task(self, task_id: str) -> TaskRecord | None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT payload_json FROM tasks WHERE task_id = ?", (task_id,)).fetchone()
        return TaskRecord.model_validate_json(row["payload_json"]) if row else None

    def save_run(self, run: RunRecord) -> RunRecord:
        self._upsert_payload("runs", "run_id", run.run_id, run.model_dump_json())
        return run

    def get_run(self, run_id: str) -> RunRecord | None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT payload_json FROM runs WHERE run_id = ?", (run_id,)).fetchone()
        return RunRecord.model_validate_json(row["payload_json"]) if row else None

    def list_runs(self) -> list[RunRecord]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT payload_json FROM runs").fetchall()
        items = [RunRecord.model_validate_json(row["payload_json"]) for row in rows]
        items.sort(key=lambda item: item.created_at)
        return items

    def save_approval(self, approval: ApprovalRequestRecord) -> ApprovalRequestRecord:
        self._upsert_payload("approvals", "approval_id", approval.approval_id, approval.model_dump_json())
        return approval

    def get_approval(self, approval_id: str) -> ApprovalRequestRecord | None:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT payload_json FROM approvals WHERE approval_id = ?",
                (approval_id,),
            ).fetchone()
        return ApprovalRequestRecord.model_validate_json(row["payload_json"]) if row else None

    def list_approvals(self) -> list[ApprovalRequestRecord]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT payload_json FROM approvals").fetchall()
        items = [ApprovalRequestRecord.model_validate_json(row["payload_json"]) for row in rows]
        items.sort(key=lambda item: item.requested_at)
        return items

    def append_event(self, event: RunEventRecord) -> RunEventRecord:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO run_events (event_id, run_id, timestamp, payload_json)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(event_id) DO UPDATE SET
                    run_id = excluded.run_id,
                    timestamp = excluded.timestamp,
                    payload_json = excluded.payload_json
                """,
                (event.event_id, event.run_id, event.timestamp.isoformat(), event.model_dump_json()),
            )
        return event

    def list_events(self, run_id: str) -> list[RunEventRecord]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT payload_json FROM run_events WHERE run_id = ? ORDER BY timestamp ASC",
                (run_id,),
            ).fetchall()
        return [RunEventRecord.model_validate_json(row["payload_json"]) for row in rows]

    def replace_artifacts(self, run_id: str, artifacts: list[RunArtifactRecord]) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM run_artifacts WHERE run_id = ?", (run_id,))
            for artifact in artifacts:
                conn.execute(
                    """
                    INSERT INTO run_artifacts (artifact_id, run_id, payload_json)
                    VALUES (?, ?, ?)
                    """,
                    (artifact.artifact_id, artifact.run_id, artifact.model_dump_json()),
                )

    def list_artifacts(self, run_id: str) -> list[RunArtifactRecord]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT payload_json FROM run_artifacts WHERE run_id = ? ORDER BY artifact_id ASC",
                (run_id,),
            ).fetchall()
        return [RunArtifactRecord.model_validate_json(row["payload_json"]) for row in rows]

    def append_tool_invocation(self, invocation: ToolInvocationRecord) -> ToolInvocationRecord:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO tool_invocations (invocation_id, run_id, started_at, payload_json)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(invocation_id) DO UPDATE SET
                    run_id = excluded.run_id,
                    started_at = excluded.started_at,
                    payload_json = excluded.payload_json
                """,
                (
                    invocation.invocation_id,
                    invocation.run_id,
                    invocation.started_at.isoformat(),
                    invocation.model_dump_json(),
                ),
            )
        return invocation

    def list_tool_invocations(self, run_id: str) -> list[ToolInvocationRecord]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT payload_json FROM tool_invocations WHERE run_id = ? ORDER BY started_at ASC",
                (run_id,),
            ).fetchall()
        return [ToolInvocationRecord.model_validate_json(row["payload_json"]) for row in rows]

    def save_memory(self, memory: MemoryRecord) -> MemoryRecord:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO memories (memory_id, scope_type, scope_key, path, updated_at, payload_json)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(memory_id) DO UPDATE SET
                    scope_type = excluded.scope_type,
                    scope_key = excluded.scope_key,
                    path = excluded.path,
                    updated_at = excluded.updated_at,
                    payload_json = excluded.payload_json
                """,
                (
                    memory.memory_id,
                    memory.scope_type,
                    memory.scope_key,
                    memory.path,
                    memory.updated_at.isoformat(),
                    memory.model_dump_json(),
                ),
            )
        return memory

    def list_memories(
        self, scope_type: str, scope_key: str, *, tenant_id: str, path_prefix: str | None = None
    ) -> list[MemoryRecord]:
        query = "SELECT payload_json FROM memories WHERE scope_type = ? AND scope_key = ?"
        params: list[str] = [scope_type, scope_key]
        if path_prefix is not None:
            query += " AND path LIKE ?"
            params.append(f"{path_prefix}%")
        query += " ORDER BY updated_at DESC"
        with self._lock, self._connect() as conn:
            rows = conn.execute(query, tuple(params)).fetchall()
        items = [MemoryRecord.model_validate_json(row["payload_json"]) for row in rows]
        return [item for item in items if item.tenant_id == tenant_id]
