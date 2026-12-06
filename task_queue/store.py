"""Rebuildable in-memory scheduler cache backed by repository RESULTS.md files.

No task state is persisted to queue.sqlite3; each repository RESULTS.md is the
only durable task ledger.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3
import time
import uuid
import json

from .models import Task, is_lineage_member, lineage_root_id, set_lineage_metadata, utcnow

SCHEMA = """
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

def _run_freshness(entry: dict) -> str:
    """Latest timestamp of a run record; ISO strings compare lexicographically."""
    return max(str(entry.get(key) or "") for key in ("finished_at", "heartbeat_at", "started_at"))


COLUMNS = [
    "id", "title", "repo", "description", "origin", "severity", "state",
    "priority", "execution_mode", "depends_on", "required_resources",
    "verification", "acceptance", "source_ref", "github_repo", "github_number",
    "attempts", "max_attempts", "created_at", "updated_at", "defer_until",
    "user_note", "last_error", "metadata",
]


class TaskStore:
    def __init__(self, path: str | Path):
        requested_path = Path(path)
        self.path = (
            requested_path
            if requested_path.name == "repositories.json"
            else requested_path.parent / "repositories.json"
        )
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(":memory:", timeout=30, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        self._load_repository_registry()
        self._restore_run_journal()

    def _journal_dir(self) -> Path:
        return self.path.parent / "runs" / "journal"

    def _write_run_journal(self, run_id: str) -> None:
        """Mirror one run row into a small per-run JSON file.

        RESULTS.md is the task ledger, but worker agents editing it can
        accidentally drop the machine-readable `_runs` metadata.  The journal
        is outside the repo and survives such edits, so finish-run can be
        resolved even when the RESULTS run metadata was wiped.
        """
        row = self.conn.execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone()
        if not row:
            return
        try:
            journal = self._journal_dir()
            journal.mkdir(parents=True, exist_ok=True)
            temporary = journal / f"{run_id}.tmp"
            temporary.write_text(
                json.dumps(dict(row), ensure_ascii=False, default=str), encoding="utf-8"
            )
            temporary.replace(journal / f"{run_id}.json")
        except OSError:
            # The journal is a recovery aid; never break queue operations over it.
            pass

    def _restore_run_journal(self) -> None:
        """Rebuild run rows from the journal for entries missing after import.

        Journal files are written on every run update, so they are at least as
        fresh as the `_runs` metadata mirrored into RESULTS.md.
        """
        journal = self._journal_dir()
        if not journal.is_dir():
            return
        for path in sorted(journal.glob("*.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(data, dict):
                continue
            run_id = str(data.get("run_id") or path.stem)
            task_id = str(data.get("task_id") or "")
            if not run_id or not task_id or not self.get(task_id):
                continue
            existing = self.find_run(run_id)
            if existing and _run_freshness(dict(existing)) >= _run_freshness(data):
                continue
            self.conn.execute(
                """INSERT OR REPLACE INTO runs(
                     run_id,task_id,attempt,status,started_at,finished_at,heartbeat_at,
                     session_id,pid,log_path,prompt_path,handoff_path,result_path,summary,error
                   ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    run_id, task_id, data.get("attempt", 0), data.get("status", "running"),
                    data.get("started_at", ""), data.get("finished_at", ""),
                    data.get("heartbeat_at", ""), data.get("session_id", ""),
                    data.get("pid"), data.get("log_path", ""), data.get("prompt_path", ""),
                    data.get("handoff_path", ""), data.get("result_path", ""),
                    data.get("summary", ""), data.get("error", ""),
                ),
            )

    def _load_repository_registry(self) -> None:
        if not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            repos = data.get("repositories", [])
        except (OSError, ValueError, TypeError):
            repos = []
        for entry in repos:
            repo = str(entry.get("repo", "")).strip()
            if not repo:
                continue
            self.conn.execute(
                """INSERT OR IGNORE INTO repositories(repo,enabled,created_at,updated_at)
                   VALUES(?,?,?,?)""",
                (repo, int(bool(entry.get("enabled", True))), utcnow(), utcnow()),
            )
            from .results_io import parse_results_md
            for task in parse_results_md(Path(repo) / ".devin" / "RESULTS.md", repo):
                self._cache_task(task)
                self._restore_runtime(task)
        self.reconcile_lineages()

    def _restore_runtime(self, task: Task) -> None:
        for run in task.metadata.get("_runs", []):
            if not isinstance(run, dict) or not run.get("run_id"):
                continue
            existing = self.find_run(str(run["run_id"]))
            if existing and _run_freshness(dict(existing)) >= _run_freshness(run):
                continue
            self.conn.execute(
                """INSERT OR REPLACE INTO runs(
                     run_id,task_id,attempt,status,started_at,finished_at,heartbeat_at,
                     session_id,pid,log_path,prompt_path,handoff_path,result_path,summary,error
                   ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    run["run_id"], task.id, run.get("attempt", 0), run.get("status", "running"),
                    run.get("started_at", ""), run.get("finished_at", ""), run.get("heartbeat_at", ""),
                    run.get("session_id", ""), run.get("pid"), run.get("log_path", ""),
                    run.get("prompt_path", ""), run.get("handoff_path", ""),
                    run.get("result_path", ""), run.get("summary", ""), run.get("error", ""),
                ),
            )
        for item in task.metadata.get("_notifications", []):
            if isinstance(item, dict) and item.get("id"):
                self.conn.execute(
                    """INSERT OR REPLACE INTO notifications(id,task_id,level,message,created_at,read_at)
                       VALUES(?,?,?,?,?,?)""",
                    (
                        item["id"], task.id, item.get("level", "info"), item.get("message", ""),
                        item.get("created_at", ""), item.get("read_at", ""),
                    ),
                )
        for item in task.metadata.get("_messages", []):
            if isinstance(item, dict) and item.get("id"):
                self.conn.execute(
                    """INSERT OR REPLACE INTO task_messages(id,task_id,speaker,body,created_at)
                       VALUES(?,?,?,?,?)""",
                    (
                        item["id"], task.id, item.get("speaker", "user"), item.get("body", ""),
                        item.get("created_at", ""),
                    ),
                )

    def _persist_task(self, task: Task, *, state: str | None = None) -> None:
        from .results_io import sync_task_to_results
        sync_task_to_results(
            task, state=state or task.state, user_note=task.user_note,
            summary=str(task.metadata.get("_summary", "")),
        )
        self._cache_task(task)

    def _save_repository_registry(self) -> None:
        rows = self.conn.execute(
            "SELECT repo,enabled FROM repositories ORDER BY repo"
        ).fetchall()
        merged: dict[str, bool] = {}
        existing_data = None
        if self.path.exists():
            try:
                existing_data = json.loads(self.path.read_text(encoding="utf-8"))
                for item in existing_data.get("repositories", []):
                    repo = str(item.get("repo", "")).strip()
                    if repo:
                        merged[repo] = bool(item.get("enabled", True))
            except (OSError, ValueError, TypeError):
                pass
        for row in rows:
            merged[row["repo"]] = bool(row["enabled"])
        data = {
            "version": 1,
            "repositories": [
                {"repo": repo, "enabled": enabled}
                for repo, enabled in sorted(merged.items())
            ],
        }
        content = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
        if existing_data == data:
            return
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(content, encoding="utf-8")
        last_error = None
        for attempt in range(5):
            try:
                temporary.replace(self.path)
                return
            except PermissionError as exc:
                last_error = exc
                if attempt < 4:
                    time.sleep(0.05)
        if last_error is not None:
            raise last_error

    def close(self) -> None:
        self.conn.close()

    def _cache_task(self, task: Task) -> Task:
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

    def upsert_task(self, task: Task) -> Task:
        if task.repo:
            task.repo = self.register_repository(task.repo)
        from .results_io import sync_task_to_results
        sync_task_to_results(task, state=task.state)
        cached = self._cache_task(task)
        self._restore_runtime(cached)
        root_id = lineage_root_id(cached)
        if self.get(root_id):
            self.reconcile_lineage(root_id)
        return self.get(cached.id) or cached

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

    def resolve_lineage_root_id(self, task_id: str) -> str:
        task = self.get(task_id)
        if not task:
            raise KeyError(task_id)
        return lineage_root_id(task)

    def lineage_members(self, root_id: str) -> list[Task]:
        return [task for task in self.list_tasks() if is_lineage_member(task, root_id)]

    def incomplete_lineage_children(self, root_id: str) -> list[Task]:
        return [
            task for task in self.lineage_members(root_id)
            if task.id != root_id and task.state not in {"done", "cancelled"}
        ]

    def attach_child_lineage(self, task: Task, parent_ref: str) -> Task:
        """Attach a new or existing task as a direct child of the referenced root.

        `parent_ref` may be the root or any member of that lineage.  Child tasks
        are deliberately flattened onto the root parent because a task derived
        from another child still belongs to the original user request.
        """
        root_id = self.resolve_lineage_root_id(parent_ref)
        set_lineage_metadata(task, root_id)
        return task

    def attach_existing_child(self, task_id: str, parent_ref: str) -> Task:
        task = self.get(task_id)
        if not task:
            raise KeyError(task_id)
        root_id = self.resolve_lineage_root_id(parent_ref)
        current_root = lineage_root_id(task)
        if current_root != task.id and current_root != root_id:
            raise ValueError(f"task already belongs to another parent scope: {current_root}")
        set_lineage_metadata(task, root_id)
        self._persist_task(task)
        self.reconcile_lineage(root_id)
        if current_root != root_id:
            self.reconcile_lineage(current_root)
        return self.get(task_id) or task

    @staticmethod
    def _own_work_completed(task: Task) -> bool:
        if task.metadata.get("_own_completed"):
            return True
        if task.state in {"done", "cancelled"}:
            return True
        return any(
            isinstance(run, dict) and run.get("status") == "completed"
            for run in task.metadata.get("_runs", [])
        )

    def reconcile_lineage(self, root_id: str) -> bool:
        """Enforce the root completion invariant for one parent scope.

        A root may finish its own run while children are still open; it then
        waits in `deferred` with `_waiting_for_children`.  Once every child is
        done/cancelled, the root is moved to done automatically.  Adding an
        incomplete child below an already-done root reopens that root into the
        same waiting state instead of violating the invariant.
        """
        root = self.get(root_id)
        if not root or root.state in {"running", "cancelled"}:
            return False
        incomplete = self.incomplete_lineage_children(root_id)
        changed = False
        if incomplete:
            if root.state == "done" or (root.state != "deferred" and self._own_work_completed(root)):
                root.state = "deferred"
                root.metadata["_waiting_for_children"] = True
                if self._own_work_completed(root):
                    root.metadata["_own_completed"] = True
                self._persist_task(root, state="deferred")
                changed = True
            return changed
        if (
            root.state == "deferred"
            and root.metadata.get("_waiting_for_children")
            and self._own_work_completed(root)
        ):
            root.state = "done"
            root.metadata.pop("_waiting_for_children", None)
            self._persist_task(root, state="done")
            changed = True
        return changed

    def reconcile_lineages(self) -> None:
        roots = {lineage_root_id(task) for task in self.list_tasks()}
        for root_id in sorted(roots):
            self.reconcile_lineage(root_id)

    def complete_lineage_task(self, task_id: str, *, summary: str = "") -> str:
        """Mark one run's task complete and propagate root completion.

        Returns the state written for `task_id`: `done` normally, or `deferred`
        when a root finished its own work but still has incomplete children.
        """
        task = self.get(task_id)
        if not task:
            raise KeyError(task_id)
        root_id = lineage_root_id(task)
        task.metadata["_own_completed"] = True
        if summary:
            task.metadata["_summary"] = summary
        if task.id == root_id and self.incomplete_lineage_children(root_id):
            task.state = "deferred"
            task.metadata["_waiting_for_children"] = True
            self._persist_task(task, state="deferred")
            return "deferred"
        task.state = "done"
        task.metadata.pop("_waiting_for_children", None)
        self._persist_task(task, state="done")
        self.reconcile_lineage(root_id)
        return "done"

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
        self._save_repository_registry()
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
        self._save_repository_registry()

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
                    task = self.get(task_id)
                else:
                    has_reply = self.conn.execute(
                        "SELECT 1 FROM task_messages WHERE task_id=? AND speaker='user' LIMIT 1",
                        (task_id,),
                    ).fetchone()
                    if not has_reply:
                        raise ValueError("a user reply is required before resuming")
                task.state = "ready"
                self._mark_task_notifications_read(task)
                self._persist_task(task, state="ready")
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
        root_id = lineage_root_id(task)
        if state == "done":
            if task.id == root_id and self.incomplete_lineage_children(root_id):
                raise RuntimeError("parent task cannot be done while child tasks are incomplete")
            task.metadata["_own_completed"] = True
        task.state = state
        if error:
            task.last_error = error
        if user_note:
            task.user_note = user_note
        if summary:
            task.metadata["_summary"] = summary
        self._persist_task(task, state=state)
        if state in {"done", "cancelled"}:
            self.reconcile_lineage(root_id)

    def schedule_rate_limit_retry(
        self,
        task_id: str,
        *,
        wait_seconds: int,
        error: str,
        buffer_seconds: int = 600,
    ) -> Task:
        task = self.get(task_id)
        if not task:
            raise KeyError(task_id)
        if task.state == "running" and self.run_for_task(task_id):
            raise RuntimeError("cannot schedule a task while its run is active")
        retry_at = datetime.now(timezone.utc) + timedelta(seconds=max(0, wait_seconds) + buffer_seconds)
        retry_at_text = retry_at.isoformat(timespec="seconds").replace("+00:00", "Z")
        task.state = "ready"
        task.defer_until = retry_at_text
        task.last_error = error
        task.metadata["_rate_limit_retry"] = {
            "wait_seconds": max(0, wait_seconds),
            "buffer_seconds": buffer_seconds,
            "scheduled_at": utcnow(),
            "retry_at": retry_at_text,
            "error": error[:1000],
        }
        self._persist_task(task, state="ready")
        return task

    def dependencies_done(self, task: Task) -> bool:
        for dep in task.depends_on:
            other = self.get(dep)
            if not other or other.state != "done":
                return False
        return True

    def start_run(self, task_id: str, *, session_id: str = "") -> str:
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            if self.active_runs() or self.list_tasks(states=["running"]):
                raise RuntimeError("another queue run is already active")
            task = self.get(task_id)
            if not task:
                raise KeyError(task_id)
            if task.state != "ready":
                raise RuntimeError(f"task is not ready: {task.state}")
            run_id = f"R-{uuid.uuid4().hex[:12]}"
            now = utcnow()
            task.attempts += 1
            task.state = "running"
            task.defer_until = ""
            task.metadata.pop("_rate_limit_retry", None)
            run = {
                "run_id": run_id, "attempt": task.attempts, "status": "running",
                "started_at": now, "finished_at": "", "heartbeat_at": now,
                "session_id": session_id, "pid": None, "log_path": "", "prompt_path": "",
                "handoff_path": "", "result_path": "", "summary": "", "error": "",
            }
            task.metadata.setdefault("_runs", []).append(run)
            task.metadata["_active_run_id"] = run_id
            self._persist_task(task, state="running")
            self.conn.execute(
                "INSERT INTO runs(run_id,task_id,attempt,status,started_at,heartbeat_at,session_id) VALUES(?,?,?,?,?,?,?)",
                (run_id, task_id, task.attempts, "running", now, now, session_id),
            )
            self.conn.execute("COMMIT")
            self._write_run_journal(run_id)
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
        self._write_run_journal(run_id)
        row = self.conn.execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone()
        if not row:
            return
        task = self.get(row["task_id"])
        if not task:
            return
        runs = task.metadata.setdefault("_runs", [])
        for run in runs:
            if run.get("run_id") == run_id:
                run.update(dict(row))
                break
        else:
            # The run entry may be missing when a worker edit wiped the RESULTS
            # metadata; re-append it so the ledger self-heals on this write.
            runs.append(dict(row))
        self._persist_task(task)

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

    def find_run(self, run_id: str) -> sqlite3.Row | None:
        return self.conn.execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone()

    def latest_completed_run(self, task_id: str) -> sqlite3.Row | None:
        return self.conn.execute(
            """SELECT * FROM runs WHERE task_id=? AND status='completed'
               ORDER BY finished_at DESC LIMIT 1""",
            (task_id,),
        ).fetchone()

    def heartbeat(self, run_id: str) -> None:
        self.update_run(run_id, heartbeat_at=utcnow())

    def run_for_task(self, task_id: str) -> sqlite3.Row | None:
        return self.conn.execute(
            "SELECT * FROM runs WHERE task_id=? AND status='running' ORDER BY started_at DESC LIMIT 1",
            (task_id,),
        ).fetchone()

    def notify(self, message: str, *, task_id: str = "", level: str = "info") -> str:
        nid = f"N-{uuid.uuid4().hex[:10]}"
        created_at = utcnow()
        task = self.get(task_id) if task_id else None
        notification = {
            "id": nid, "level": level, "message": message,
            "created_at": created_at, "read_at": "",
        }
        if task:
            task.metadata.setdefault("_notifications", []).append(notification)
            self._persist_task(task)
        self.conn.execute(
            "INSERT INTO notifications(id,task_id,level,message,created_at) VALUES(?,?,?,?,?)",
            (nid, task_id, level, message, created_at),
        )
        return nid

    def unread_notifications(self) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM notifications WHERE read_at='' ORDER BY created_at"
        ).fetchall()

    def mark_notification_read(self, notification_id: str) -> None:
        self.conn.execute("UPDATE notifications SET read_at=? WHERE id=?", (utcnow(), notification_id))
        row = self.conn.execute(
            "SELECT task_id FROM notifications WHERE id=?", (notification_id,)
        ).fetchone()
        if row and row["task_id"]:
            task = self.get(row["task_id"])
            if task:
                for item in task.metadata.get("_notifications", []):
                    if item.get("id") == notification_id:
                        item["read_at"] = utcnow()
                self._persist_task(task)

    def _mark_task_notifications_read(self, task: Task) -> None:
        timestamp = utcnow()
        for item in task.metadata.get("_notifications", []):
            if not item.get("read_at"):
                item["read_at"] = timestamp
                self.conn.execute(
                    "UPDATE notifications SET read_at=? WHERE id=?",
                    (timestamp, item.get("id", "")),
                )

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
        created_at = utcnow()
        task = self.get(task_id)
        task.metadata.setdefault("_messages", []).append({
            "id": message_id, "speaker": speaker, "body": body, "created_at": created_at,
        })
        self._persist_task(task)
        self.conn.execute(
            "INSERT INTO task_messages(id,task_id,speaker,body,created_at) VALUES(?,?,?,?,?)",
            (message_id, task_id, speaker, body, created_at),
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
