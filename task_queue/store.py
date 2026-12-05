"""SQLite-backed task queue store.

SQLite is used because concurrent Markdown edits are brittle. RESULTS.md remains
important as a human/handoff view, but this database is the scheduler's state.
"""
from __future__ import annotations

from pathlib import Path
import sqlite3
import uuid

from .models import Task, utcnow

SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS tasks (
  id TEXT PRIMARY KEY,
  title TEXT NOT NULL,
  repo TEXT NOT NULL,
  description TEXT NOT NULL DEFAULT '',
  origin TEXT NOT NULL,
  severity TEXT NOT NULL,
  state TEXT NOT NULL,
  priority INTEGER NOT NULL DEFAULT 0,
  execution_mode TEXT NOT NULL DEFAULT 'attended',
  depends_on TEXT NOT NULL DEFAULT '[]',
  required_resources TEXT NOT NULL DEFAULT '[]',
  verification TEXT NOT NULL DEFAULT '',
  acceptance TEXT NOT NULL DEFAULT '',
  source_ref TEXT NOT NULL DEFAULT '',
  github_repo TEXT NOT NULL DEFAULT '',
  github_number INTEGER,
  attempts INTEGER NOT NULL DEFAULT 0,
  max_attempts INTEGER NOT NULL DEFAULT 2,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  defer_until TEXT NOT NULL DEFAULT '',
  user_note TEXT NOT NULL DEFAULT '',
  last_error TEXT NOT NULL DEFAULT '',
  metadata TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_tasks_state ON tasks(state);
CREATE INDEX IF NOT EXISTS idx_tasks_repo ON tasks(repo);
CREATE UNIQUE INDEX IF NOT EXISTS idx_tasks_github
  ON tasks(github_repo, github_number)
  WHERE github_repo != '' AND github_number IS NOT NULL;

CREATE TABLE IF NOT EXISTS runs (
  run_id TEXT PRIMARY KEY,
  task_id TEXT NOT NULL REFERENCES tasks(id),
  attempt INTEGER NOT NULL,
  status TEXT NOT NULL,
  started_at TEXT NOT NULL,
  finished_at TEXT NOT NULL DEFAULT '',
  heartbeat_at TEXT NOT NULL DEFAULT '',
  session_id TEXT NOT NULL DEFAULT '',
  pid INTEGER,
  log_path TEXT NOT NULL DEFAULT '',
  prompt_path TEXT NOT NULL DEFAULT '',
  handoff_path TEXT NOT NULL DEFAULT '',
  result_path TEXT NOT NULL DEFAULT '',
  summary TEXT NOT NULL DEFAULT '',
  error TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_runs_task ON runs(task_id);
CREATE INDEX IF NOT EXISTS idx_runs_active ON runs(status);

CREATE TABLE IF NOT EXISTS notifications (
  id TEXT PRIMARY KEY,
  task_id TEXT NOT NULL DEFAULT '',
  level TEXT NOT NULL,
  message TEXT NOT NULL,
  created_at TEXT NOT NULL,
  read_at TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS task_messages (
  id TEXT PRIMARY KEY,
  task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
  speaker TEXT NOT NULL,
  body TEXT NOT NULL,
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_task_messages_task ON task_messages(task_id, created_at);
CREATE TABLE IF NOT EXISTS repositories (
  repo TEXT PRIMARY KEY,
  enabled INTEGER NOT NULL DEFAULT 1,
  last_import_at TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL DEFAULT '',
  updated_at TEXT NOT NULL DEFAULT ''
);
INSERT OR IGNORE INTO repositories(repo,enabled)
SELECT DISTINCT repo,1 FROM tasks WHERE repo!='';
"""

COLUMNS = [
    "id", "title", "repo", "description", "origin", "severity", "state",
    "priority", "execution_mode", "depends_on", "required_resources",
    "verification", "acceptance", "source_ref", "github_repo", "github_number",
    "attempts", "max_attempts", "created_at", "updated_at", "defer_until",
    "user_note", "last_error", "metadata",
]


class TaskStore:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)

    def close(self) -> None:
        self.conn.close()

    def upsert_task(self, task: Task) -> Task:
        task.updated_at = utcnow()
        if task.repo:
            task.repo = self.register_repository(task.repo)
        params = task.to_params()
        cols = ",".join(COLUMNS)
        placeholders = ",".join(f":{c}" for c in COLUMNS)
        updates = ",".join(f"{c}=excluded.{c}" for c in COLUMNS if c not in {"id", "created_at"})
        self.conn.execute(
            f"INSERT INTO tasks({cols}) VALUES({placeholders}) "
            f"ON CONFLICT(id) DO UPDATE SET {updates}",
            params,
        )
        return task

    def add_task(self, **kwargs) -> Task:
        task = Task(id=kwargs.pop("id", None) or f"T-{uuid.uuid4().hex[:10]}", **kwargs)
        return self.upsert_task(task)

    def get(self, task_id: str) -> Task | None:
        row = self.conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        return Task.from_row(row) if row else None

    def by_github(self, github_repo: str, number: int) -> Task | None:
        row = self.conn.execute(
            "SELECT * FROM tasks WHERE github_repo=? AND github_number=?",
            (github_repo, number),
        ).fetchone()
        return Task.from_row(row) if row else None

    def list_tasks(self, states: list[str] | None = None, repo: str | None = None) -> list[Task]:
        sql = "SELECT * FROM tasks"
        where = []
        args: list[object] = []
        if states:
            where.append("state IN (" + ",".join("?" for _ in states) + ")")
            args.extend(states)
        if repo:
            where.append("repo=?")
            args.append(repo)
        if where:
            sql += " WHERE " + " AND ".join(where)
        rows = self.conn.execute(sql, args).fetchall()
        return [Task.from_row(r) for r in rows]

    def register_repository(self, repo: str) -> str:
        repo = repo.strip().replace("/", "\\").rstrip("\\")
        if not repo:
            raise ValueError("repository path must not be empty")
        timestamp = utcnow()
        self.conn.execute(
            """INSERT OR IGNORE INTO repositories(repo,enabled,created_at,updated_at)
               VALUES(?,1,?,?)""",
            (repo, timestamp, timestamp),
        )
        return repo

    def list_repositories(self) -> list[dict[str, object]]:
        rows = self.conn.execute(
            "SELECT repo,enabled,last_import_at FROM repositories ORDER BY repo"
        ).fetchall()
        return [dict(row) for row in rows]

    def repository_enabled(self, repo: str) -> bool:
        row = self.conn.execute(
            "SELECT enabled FROM repositories WHERE repo=?", (repo,)
        ).fetchone()
        return bool(row["enabled"]) if row else True

    def set_repository_enabled(self, repo: str, enabled: bool) -> None:
        repo = self.register_repository(repo)
        self.conn.execute(
            "UPDATE repositories SET enabled=?,updated_at=? WHERE repo=?",
            (int(enabled), utcnow(), repo),
        )

    def mark_repository_imported(self, repo: str) -> None:
        repo = self.register_repository(repo)
        timestamp = utcnow()
        self.conn.execute(
            "UPDATE repositories SET last_import_at=?,updated_at=? WHERE repo=?",
            (timestamp, timestamp, repo),
        )

    def set_state(
        self, task_id: str, state: str, *, error: str = "", user_note: str = "", summary: str = ""
    ) -> None:
        task = self.get(task_id)
        if not task:
            raise KeyError(task_id)
        if state == "ready" and task.state == "needs_user":
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                task = self.get(task_id)
                if not task or task.state != "needs_user":
                    raise RuntimeError("task is no longer waiting for a user")
                if user_note.strip():
                    self.add_task_message(task_id, user_note)
                else:
                    has_reply = self.conn.execute(
                        "SELECT 1 FROM task_messages WHERE task_id=? AND speaker='user' LIMIT 1",
                        (task_id,),
                    ).fetchone()
                    if not has_reply:
                        raise ValueError("a user reply is required before resuming")
                task.state = "ready"
                self.upsert_task(task)
                self.conn.execute(
                    "UPDATE notifications SET read_at=? WHERE task_id=? AND read_at=''",
                    (utcnow(), task_id),
                )
                from .results_io import sync_task_to_results
                sync_task_to_results(task, state="ready", user_note=user_note, summary=summary)
                self.conn.execute("COMMIT")
            except Exception:
                if self.conn.in_transaction:
                    self.conn.execute("ROLLBACK")
                raise
            return
        task = self.get(task_id)
        if not task:
            raise KeyError(task_id)
        if task.state == "running" and self.run_for_task(task_id):
            raise RuntimeError("cannot change a task while its run is active")
        task.state = state
        if error:
            task.last_error = error
        if user_note:
            task.user_note = user_note
        from .results_io import sync_task_to_results
        sync_task_to_results(task, state=state, user_note=user_note, summary=summary)
        self.upsert_task(task)

    def dependencies_done(self, task: Task) -> bool:
        for dep in task.depends_on:
            other = self.get(dep)
            if not other or other.state != "done":
                return False
        return True

    def start_run(self, task_id: str) -> str:
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            active = self.conn.execute(
                """SELECT 1 FROM tasks WHERE state='running'
                   UNION ALL SELECT 1 FROM runs WHERE status='running' LIMIT 1"""
            ).fetchone()
            if active:
                raise RuntimeError("another queue run is already active")
            task = self.get(task_id)
            if not task:
                raise KeyError(task_id)
            if task.state != "ready":
                raise RuntimeError(f"task is not ready: {task.state}")
            task.attempts += 1
            task.state = "running"
            self.upsert_task(task)
            run_id = f"R-{uuid.uuid4().hex[:12]}"
            now = utcnow()
            self.conn.execute(
                "INSERT INTO runs(run_id,task_id,attempt,status,started_at,heartbeat_at) VALUES(?,?,?,?,?,?)",
                (run_id, task_id, task.attempts, "running", now, now),
            )
            from .results_io import sync_task_to_results
            sync_task_to_results(task, state="running")
            self.conn.execute("COMMIT")
            return run_id
        except Exception:
            if self.conn.in_transaction:
                self.conn.execute("ROLLBACK")
            raise

    def update_run(self, run_id: str, **fields) -> None:
        if not fields:
            return
        keys = ",".join(f"{k}=?" for k in fields)
        self.conn.execute(f"UPDATE runs SET {keys} WHERE run_id=?", (*fields.values(), run_id))

    def finish_run(self, run_id: str, status: str, *, summary: str = "", error: str = "") -> None:
        self.update_run(
            run_id,
            status=status,
            finished_at=utcnow(),
            summary=summary,
            error=error,
        )

    def active_runs(self) -> list[sqlite3.Row]:
        return self.conn.execute("SELECT * FROM runs WHERE status='running'").fetchall()

    def heartbeat(self, run_id: str) -> None:
        self.update_run(run_id, heartbeat_at=utcnow())

    def run_for_task(self, task_id: str) -> sqlite3.Row | None:
        return self.conn.execute(
            "SELECT * FROM runs WHERE task_id=? AND status='running' ORDER BY started_at DESC LIMIT 1",
            (task_id,),
        ).fetchone()

    def notify(self, message: str, *, task_id: str = "", level: str = "info") -> str:
        nid = f"N-{uuid.uuid4().hex[:10]}"
        self.conn.execute(
            "INSERT INTO notifications(id,task_id,level,message,created_at) VALUES(?,?,?,?,?)",
            (nid, task_id, level, message, utcnow()),
        )
        return nid

    def unread_notifications(self) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM notifications WHERE read_at='' ORDER BY created_at"
        ).fetchall()

    def mark_notification_read(self, notification_id: str) -> None:
        self.conn.execute("UPDATE notifications SET read_at=? WHERE id=?", (utcnow(), notification_id))

    def add_task_message(self, task_id: str, body: str, *, speaker: str = "user") -> str:
        if not self.get(task_id):
            raise KeyError(task_id)
        body = body.strip()
        if not body:
            raise ValueError("message body must not be empty")
        if len(body) > 8000:
            raise ValueError("message body is too long")
        if speaker not in {"user", "assistant", "system"}:
            raise ValueError(f"unsupported message speaker: {speaker}")
        message_id = f"M-{uuid.uuid4().hex[:12]}"
        self.conn.execute(
            "INSERT INTO task_messages(id,task_id,speaker,body,created_at) VALUES(?,?,?,?,?)",
            (message_id, task_id, speaker, body, utcnow()),
        )
        return message_id

    def task_conversation(self, task_id: str) -> list[dict[str, str]]:
        rows = self.conn.execute(
            """SELECT id,'system' AS speaker,message AS body,created_at,'notification' AS kind
                 FROM notifications WHERE task_id=?
               UNION ALL
               SELECT id,speaker,body,created_at,'message' AS kind
                 FROM task_messages WHERE task_id=?
               ORDER BY created_at,id""",
            (task_id, task_id),
        ).fetchall()
        return [dict(row) for row in rows]
