from __future__ import annotations

import json
import sqlite3
import threading
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from backend.domain.models import (
    Approval,
    ApprovalStatus,
    Event,
    Session,
    SubTask,
    Task,
    TaskStatus,
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


_SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,
    workspace_path TEXT NOT NULL,
    title TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    goal TEXT NOT NULL,
    status TEXT NOT NULL,
    plan_json TEXT NOT NULL,
    runtime_json TEXT NOT NULL,
    final_answer TEXT NOT NULL,
    error TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    task_id TEXT NOT NULL,
    type TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_session ON events(session_id, id);
CREATE TABLE IF NOT EXISTS approvals (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    task_id TEXT NOT NULL,
    tool_name TEXT NOT NULL,
    arguments_json TEXT NOT NULL,
    reason TEXT NOT NULL,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    resolved_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_approvals_session ON approvals(session_id, status);
"""


class SqliteStore:
    def __init__(self, db_path: str | Path) -> None:
        path = Path(db_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.executescript(_SCHEMA)
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ---------------- sessions ----------------

    def create_session(self, session: Session) -> Session:
        with self._lock:
            self._conn.execute(
                "INSERT INTO sessions(id, workspace_path, title, created_at) VALUES (?,?,?,?)",
                (session.id, session.workspace_path, session.title, session.created_at),
            )
            self._conn.commit()
        return session

    def get_session(self, session_id: str) -> Session | None:
        row = self._query_one("SELECT * FROM sessions WHERE id = ?", (session_id,))
        return _row_to_session(row) if row else None

    def list_sessions(self) -> list[Session]:
        rows = self._query_all("SELECT * FROM sessions ORDER BY created_at DESC, id DESC")
        return [_row_to_session(r) for r in rows]

    # ---------------- tasks ----------------

    def create_task(self, task: Task) -> Task:
        with self._lock:
            self._conn.execute(
                """INSERT INTO tasks(id, session_id, goal, status, plan_json, runtime_json,
                                     final_answer, error, created_at, updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (
                    task.id,
                    task.session_id,
                    task.goal,
                    str(task.status),
                    json.dumps([asdict(s) for s in task.plan], ensure_ascii=False),
                    json.dumps(task.runtime, ensure_ascii=False),
                    task.final_answer,
                    task.error,
                    task.created_at or _now(),
                    task.updated_at or task.created_at or _now(),
                ),
            )
            self._conn.commit()
        return task

    def get_task(self, task_id: str) -> Task | None:
        row = self._query_one("SELECT * FROM tasks WHERE id = ?", (task_id,))
        return _row_to_task(row) if row else None

    def list_tasks(self, session_id: str) -> list[Task]:
        rows = self._query_all(
            "SELECT * FROM tasks WHERE session_id = ? ORDER BY created_at ASC, id ASC", (session_id,)
        )
        return [_row_to_task(r) for r in rows]

    def update_task(self, task: Task) -> Task:
        with self._lock:
            self._conn.execute(
                """UPDATE tasks SET status=?, plan_json=?, runtime_json=?, final_answer=?, error=?, updated_at=?
                   WHERE id=?""",
                (
                    str(task.status),
                    json.dumps([asdict(s) for s in task.plan], ensure_ascii=False),
                    json.dumps(task.runtime, ensure_ascii=False),
                    task.final_answer,
                    task.error,
                    task.updated_at or _now(),
                    task.id,
                ),
            )
            self._conn.commit()
        return task

    def set_task_status(self, task_id: str, status: TaskStatus, error: str = "") -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE tasks SET status=?, error=?, updated_at=? WHERE id=?",
                (str(status), error, _now(), task_id),
            )
            self._conn.commit()

    # ---------------- events ----------------

    def append_event(self, session_id: str, task_id: str, type: str, payload: dict[str, Any]) -> Event:
        created_at = _now()
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO events(session_id, task_id, type, payload_json, created_at) VALUES (?,?,?,?,?)",
                (session_id, task_id or "", type, json.dumps(payload, ensure_ascii=False, default=str), created_at),
            )
            self._conn.commit()
            event_id = int(cur.lastrowid)
        return Event(id=event_id, session_id=session_id, task_id=task_id, type=type, payload=payload, created_at=created_at)

    def list_events(self, session_id: str, after_id: int = 0, limit: int = 500) -> list[Event]:
        rows = self._query_all(
            "SELECT * FROM events WHERE session_id = ? AND id > ? ORDER BY id ASC LIMIT ?",
            (session_id, int(after_id), int(limit)),
        )
        out: list[Event] = []
        for row in rows:
            try:
                payload = json.loads(row["payload_json"])
            except Exception:
                payload = {}
            out.append(
                Event(
                    id=int(row["id"]),
                    session_id=row["session_id"],
                    task_id=row["task_id"],
                    type=row["type"],
                    payload=payload,
                    created_at=row["created_at"],
                )
            )
        return out

    # ---------------- approvals ----------------

    def create_approval(self, approval: Approval) -> Approval:
        with self._lock:
            self._conn.execute(
                """INSERT INTO approvals(id, session_id, task_id, tool_name, arguments_json, reason,
                                         status, created_at, resolved_at)
                   VALUES (?,?,?,?,?,?,?,?,?)""",
                (
                    approval.id,
                    approval.session_id,
                    approval.task_id,
                    approval.tool_name,
                    json.dumps(approval.arguments, ensure_ascii=False),
                    approval.reason,
                    str(approval.status),
                    approval.created_at or _now(),
                    approval.resolved_at,
                ),
            )
            self._conn.commit()
        return approval

    def get_approval(self, approval_id: str) -> Approval | None:
        row = self._query_one("SELECT * FROM approvals WHERE id = ?", (approval_id,))
        return _row_to_approval(row) if row else None

    def list_approvals(self, session_id: str, status: ApprovalStatus | None = None) -> list[Approval]:
        if status is not None:
            rows = self._query_all(
                "SELECT * FROM approvals WHERE session_id = ? AND status = ? ORDER BY created_at ASC",
                (session_id, str(status)),
            )
        else:
            rows = self._query_all(
                "SELECT * FROM approvals WHERE session_id = ? ORDER BY created_at ASC", (session_id,)
            )
        return [_row_to_approval(r) for r in rows]

    def resolve_approval(self, approval_id: str, status: ApprovalStatus) -> Approval:
        resolved_at = _now()
        with self._lock:
            self._conn.execute(
                "UPDATE approvals SET status=?, resolved_at=? WHERE id=?",
                (str(status), resolved_at, approval_id),
            )
            self._conn.commit()
        approval = self.get_approval(approval_id)
        if approval is None:
            raise KeyError(approval_id)
        return approval

    # ---------------- helpers ----------------

    def _query_one(self, sql: str, params: tuple = ()) -> sqlite3.Row | None:
        with self._lock:
            return self._conn.execute(sql, params).fetchone()

    def _query_all(self, sql: str, params: tuple = ()) -> list[sqlite3.Row]:
        with self._lock:
            return list(self._conn.execute(sql, params).fetchall())


def _row_to_session(row: sqlite3.Row) -> Session:
    return Session(
        id=row["id"],
        workspace_path=row["workspace_path"],
        title=row["title"],
        created_at=row["created_at"],
    )


def _row_to_task(row: sqlite3.Row) -> Task:
    try:
        plan_raw = json.loads(row["plan_json"] or "[]")
        plan = [
            SubTask(
                title=str(item.get("title") or ""),
                instruction=str(item.get("instruction") or ""),
                status=str(item.get("status") or "pending"),
                result=str(item.get("result") or ""),
            )
            for item in plan_raw
            if isinstance(item, dict)
        ]
    except Exception:
        plan = []
    try:
        runtime = json.loads(row["runtime_json"] or "{}")
    except Exception:
        runtime = {}
    return Task(
        id=row["id"],
        session_id=row["session_id"],
        goal=row["goal"],
        status=TaskStatus(row["status"]),
        plan=plan,
        runtime=runtime,
        final_answer=row["final_answer"],
        error=row["error"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _row_to_approval(row: sqlite3.Row) -> Approval:
    try:
        args = json.loads(row["arguments_json"] or "{}")
    except Exception:
        args = {}
    return Approval(
        id=row["id"],
        session_id=row["session_id"],
        task_id=row["task_id"],
        tool_name=row["tool_name"],
        arguments=args,
        reason=row["reason"],
        status=ApprovalStatus(row["status"]),
        created_at=row["created_at"],
        resolved_at=row["resolved_at"],
    )
