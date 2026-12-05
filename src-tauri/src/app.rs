#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use chrono::{SecondsFormat, Utc};
use rusqlite::{params, Connection, OptionalExtension, Row};
use serde::Serialize;
use serde_json::Value;
use std::{
    collections::HashMap,
    path::PathBuf,
    process::Child,
    sync::{
        atomic::{AtomicU64, Ordering},
        Arc, Mutex,
    },
};
use tauri::{Manager, RunEvent, State};

static ID_COUNTER: AtomicU64 = AtomicU64::new(1);

struct AppState {
    db: Mutex<Connection>,
    db_path: PathBuf,
}

type ManagedChildren = Arc<Mutex<Vec<Child>>>;

#[derive(Debug, Serialize)]
#[serde(rename_all = "camelCase")]
struct Task {
    id: String,
    title: String,
    description: String,
    repo: String,
    origin: String,
    severity: String,
    state: String,
    priority: i64,
    created_at: String,
    defer_until: String,
    user_note: String,
    attempts: i64,
    max_attempts: i64,
    active_run_id: String,
    depends_on: Vec<String>,
    urgent: bool,
}

#[derive(Debug, Serialize)]
#[serde(rename_all = "camelCase")]
struct ClaimedTask {
    task: Task,
    run_id: String,
}

fn now() -> String {
    Utc::now().to_rfc3339_opts(SecondsFormat::Secs, true)
}

fn new_id(prefix: &str) -> String {
    format!(
        "{prefix}-{}-{}",
        Utc::now().timestamp_millis(),
        ID_COUNTER.fetch_add(1, Ordering::Relaxed)
    )
}

fn shared_state_dir() -> PathBuf {
    std::env::var_os("KASUGAI_DEVIN_STATE_DIR")
        .map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from("C:/devin/.devin/task-queue"))
}

fn init_db(path: &PathBuf) -> Result<Connection, String> {
    if let Some(parent) = path.parent() {
        std::fs::create_dir_all(parent).map_err(|e| e.to_string())?;
    }
    let conn = Connection::open(path).map_err(|e| e.to_string())?;
    conn.pragma_update(None, "journal_mode", "WAL")
        .map_err(|e| e.to_string())?;
    conn.pragma_update(None, "foreign_keys", "ON")
        .map_err(|e| e.to_string())?;
    conn.execute_batch(
        "CREATE TABLE IF NOT EXISTS tasks (
            id TEXT PRIMARY KEY,
            title TEXT NOT NULL, repo TEXT NOT NULL, description TEXT NOT NULL DEFAULT '',
            origin TEXT NOT NULL, severity TEXT NOT NULL, state TEXT NOT NULL,
            priority INTEGER NOT NULL DEFAULT 0,
            execution_mode TEXT NOT NULL DEFAULT 'attended', depends_on TEXT NOT NULL DEFAULT '[]',
            required_resources TEXT NOT NULL DEFAULT '[]', verification TEXT NOT NULL DEFAULT '',
            acceptance TEXT NOT NULL DEFAULT '', source_ref TEXT NOT NULL DEFAULT '',
            github_repo TEXT NOT NULL DEFAULT '', github_number INTEGER,
            attempts INTEGER NOT NULL DEFAULT 0, max_attempts INTEGER NOT NULL DEFAULT 2,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL, defer_until TEXT NOT NULL DEFAULT '',
            user_note TEXT NOT NULL DEFAULT '', last_error TEXT NOT NULL DEFAULT '',
            metadata TEXT NOT NULL DEFAULT '{}'
        );
        CREATE INDEX IF NOT EXISTS idx_tasks_state ON tasks(state);
        CREATE INDEX IF NOT EXISTS idx_tasks_repo ON tasks(repo);
        CREATE UNIQUE INDEX IF NOT EXISTS idx_tasks_github ON tasks(github_repo, github_number)
            WHERE github_repo != '' AND github_number IS NOT NULL;
        CREATE TABLE IF NOT EXISTS runs (
            run_id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(id),
            attempt INTEGER NOT NULL, status TEXT NOT NULL, started_at TEXT NOT NULL,
            finished_at TEXT NOT NULL DEFAULT '', heartbeat_at TEXT NOT NULL DEFAULT '',
            session_id TEXT NOT NULL DEFAULT '', pid INTEGER, log_path TEXT NOT NULL DEFAULT '',
            prompt_path TEXT NOT NULL DEFAULT '', handoff_path TEXT NOT NULL DEFAULT '',
            result_path TEXT NOT NULL DEFAULT '', summary TEXT NOT NULL DEFAULT '',
            error TEXT NOT NULL DEFAULT ''
        );
        CREATE INDEX IF NOT EXISTS idx_runs_task ON runs(task_id);
        CREATE INDEX IF NOT EXISTS idx_runs_active ON runs(status);
        CREATE TABLE IF NOT EXISTS notifications (
            id TEXT PRIMARY KEY, task_id TEXT NOT NULL DEFAULT '', level TEXT NOT NULL,
            message TEXT NOT NULL, created_at TEXT NOT NULL, read_at TEXT NOT NULL DEFAULT ''
        );",
    )
    .map_err(|e| e.to_string())?;
    Ok(conn)
}

fn task_from_row(row: &Row<'_>) -> rusqlite::Result<Task> {
    let metadata: String = row.get(9)?;
    let dependencies: String = row.get(10)?;
    let metadata: Value = serde_json::from_str(&metadata).unwrap_or(Value::Null);
    let depends_on = serde_json::from_str::<Vec<String>>(&dependencies).unwrap_or_default();
    Ok(Task {
        id: row.get(0)?,
        title: row.get(1)?,
        description: row.get(2)?,
        repo: row.get(3)?,
        origin: row.get(4)?,
        severity: row.get(5)?,
        state: row.get(6)?,
        priority: row.get(7)?,
        created_at: row.get(8)?,
        user_note: row.get(11)?,
        attempts: row.get(12)?,
        max_attempts: row.get(13)?,
        active_run_id: row.get(14)?,
        defer_until: row.get(15)?,
        depends_on,
        urgent: metadata
            .get("urgent")
            .and_then(Value::as_bool)
            .unwrap_or(false),
    })
}

const TASK_SELECT: &str = "
    SELECT t.id,t.title,t.description,t.repo,t.origin,t.severity,t.state,t.priority,t.created_at,
           t.metadata,t.depends_on,t.user_note,t.attempts,t.max_attempts,
           COALESCE((SELECT r.run_id FROM runs r
                     WHERE r.task_id=t.id AND r.status='running'
                     ORDER BY r.started_at DESC LIMIT 1),''),
           t.defer_until
    FROM tasks t ";

fn priority_rank(task: &Task) -> u8 {
    match task.origin.as_str() {
        "user" if task.urgent => 0,
        "user" => 10,
        "verification" => match task.severity.as_str() {
            "blocker" => 20,
            "critical" => 30,
            "major" => 40,
            "minor" => 50,
            _ => 55,
        },
        _ => 60,
    }
}

fn sort_tasks(tasks: &mut [Task]) {
    tasks.sort_by(|a, b| {
        (
            priority_rank(a),
            a.priority,
            a.created_at.as_str(),
            a.id.as_str(),
        )
            .cmp(&(
                priority_rank(b),
                b.priority,
                b.created_at.as_str(),
                b.id.as_str(),
            ))
    });
}

fn query_tasks(conn: &Connection, filter: &str) -> Result<Vec<Task>, String> {
    let sql = format!("{TASK_SELECT}{filter}");
    let mut stmt = conn.prepare(&sql).map_err(|e| e.to_string())?;
    let rows = stmt
        .query_map([], task_from_row)
        .map_err(|e| e.to_string())?
        .collect::<Result<Vec<_>, _>>()
        .map_err(|e| e.to_string())?;
    Ok(rows)
}

fn ready_candidates(conn: &Connection) -> Result<Vec<Task>, String> {
    let mut tasks = query_tasks(conn, "WHERE t.state='ready'")?;
    let mut statement = conn
        .prepare("SELECT id,state FROM tasks")
        .map_err(|e| e.to_string())?;
    let states = statement
        .query_map([], |row| {
            Ok((row.get::<_, String>(0)?, row.get::<_, String>(1)?))
        })
        .map_err(|e| e.to_string())?
        .collect::<Result<HashMap<_, _>, _>>()
        .map_err(|e| e.to_string())?;
    let current_time = now();
    tasks.retain(|task| {
        (task.defer_until.is_empty() || task.defer_until <= current_time)
            && task
                .depends_on
                .iter()
                .all(|dependency| states.get(dependency).is_some_and(|state| state == "done"))
    });
    sort_tasks(&mut tasks);
    Ok(tasks)
}

#[tauri::command]
fn list_tasks(state: State<'_, AppState>) -> Result<Vec<Task>, String> {
    let db = state.db.lock().map_err(|e| e.to_string())?;
    let mut tasks = query_tasks(
        &db,
        "WHERE t.state IN ('inbox','ready','running','needs_user','blocked','deferred')",
    )?;
    sort_tasks(&mut tasks);
    Ok(tasks)
}

#[tauri::command]
fn next_task(state: State<'_, AppState>) -> Result<Option<Task>, String> {
    let db = state.db.lock().map_err(|e| e.to_string())?;
    Ok(ready_candidates(&db)?.into_iter().next())
}

#[tauri::command]
fn add_task(
    state: State<'_, AppState>,
    title: String,
    repo: String,
    description: String,
    origin: Option<String>,
    severity: Option<String>,
) -> Result<String, String> {
    let title = title.trim();
    let repo = repo.trim();
    if title.is_empty() || repo.is_empty() {
        return Err("タイトルと対象リポジトリは必須です".to_string());
    }
    let origin = origin.unwrap_or_else(|| "user".to_string());
    if !["user", "verification", "system"].contains(&origin.as_str()) {
        return Err("origin が不正です".to_string());
    }
    let severity = severity.unwrap_or_else(|| "none".to_string());
    if !["none", "minor", "major", "critical", "blocker"].contains(&severity.as_str()) {
        return Err("severity が不正です".to_string());
    }
    let created_at = now();
    let id = new_id("T");
    let db = state.db.lock().map_err(|e| e.to_string())?;
    db.execute(
        "INSERT INTO tasks (
            id,title,repo,description,origin,severity,state,priority,execution_mode,
            depends_on,required_resources,verification,acceptance,source_ref,github_repo,
            github_number,attempts,max_attempts,created_at,updated_at,defer_until,user_note,
            last_error,metadata
         ) VALUES (?1,?2,?3,?4,?5,?6,'ready',0,'attended','[]','[]','','','tauri-ui','',NULL,0,2,?7,?7,'','','','{}')",
        params![id, title, repo, description, origin, severity, created_at],
    )
    .map_err(|e| e.to_string())?;
    Ok(id)
}

#[tauri::command]
fn set_task_state(
    state: State<'_, AppState>,
    task_id: String,
    next_state: String,
    note: Option<String>,
) -> Result<(), String> {
    if ![
        "ready",
        "needs_user",
        "blocked",
        "done",
        "deferred",
        "cancelled",
    ]
    .contains(&next_state.as_str())
    {
        return Err("許可されていない状態です".to_string());
    }
    let db = state.db.lock().map_err(|e| e.to_string())?;
    let note = note.unwrap_or_default();
    let changed = db
        .execute(
            "UPDATE tasks SET state=?1,user_note=CASE WHEN ?2='' THEN user_note ELSE ?2 END,updated_at=?3
             WHERE id=?4 AND state!='running'",
            params![next_state, note, now(), task_id],
        )
        .map_err(|e| e.to_string())?;
    if changed == 0 {
        return Err("課題が存在しないか、実行中です".to_string());
    }
    if next_state == "needs_user" {
        db.execute(
            "INSERT INTO notifications(id,task_id,level,message,created_at)
             VALUES(?1,?2,'warning',?3,?4)",
            params![
                new_id("N"),
                task_id,
                if note.is_empty() {
                    "ユーザー判断が必要です"
                } else {
                    note.as_str()
                },
                now()
            ],
        )
        .map_err(|e| e.to_string())?;
    }
    Ok(())
}

#[tauri::command]
fn claim_next(state: State<'_, AppState>) -> Result<Option<ClaimedTask>, String> {
    let mut db = state.db.lock().map_err(|e| e.to_string())?;
    claim_next_from_db(&mut db)
}

fn claim_next_from_db(db: &mut Connection) -> Result<Option<ClaimedTask>, String> {
    let tx = db
        .transaction_with_behavior(rusqlite::TransactionBehavior::Immediate)
        .map_err(|e| e.to_string())?;
    let Some(mut task) = ready_candidates(&tx)?.into_iter().next() else {
        tx.commit().map_err(|e| e.to_string())?;
        return Ok(None);
    };
    let run_id = new_id("R");
    let started_at = now();
    let attempt = task.attempts + 1;
    tx.execute(
        "UPDATE tasks SET state='running',attempts=?1,updated_at=?2 WHERE id=?3 AND state='ready'",
        params![attempt, started_at, task.id],
    )
    .map_err(|e| e.to_string())?;
    tx.execute(
        "INSERT INTO runs(run_id,task_id,attempt,status,started_at,heartbeat_at)
         VALUES(?1,?2,?3,'running',?4,?4)",
        params![run_id, task.id, attempt, started_at],
    )
    .map_err(|e| e.to_string())?;
    tx.commit().map_err(|e| e.to_string())?;
    task.state = "running".to_string();
    task.attempts = attempt;
    task.active_run_id = run_id.clone();
    Ok(Some(ClaimedTask { task, run_id }))
}

#[tauri::command]
fn heartbeat(state: State<'_, AppState>, run_id: String) -> Result<(), String> {
    let db = state.db.lock().map_err(|e| e.to_string())?;
    let changed = db
        .execute(
            "UPDATE runs SET heartbeat_at=?1 WHERE run_id=?2 AND status='running'",
            params![now(), run_id],
        )
        .map_err(|e| e.to_string())?;
    if changed == 0 {
        return Err("実行中の run がありません".to_string());
    }
    Ok(())
}

#[tauri::command]
fn finish_run(
    state: State<'_, AppState>,
    run_id: String,
    status: String,
    summary: Option<String>,
) -> Result<(), String> {
    let task_state = match status.as_str() {
        "completed" => "done",
        "needs_user" => "needs_user",
        "blocked" | "failed" => "blocked",
        _ => return Err("不正な完了状態です".to_string()),
    };
    let finished_at = now();
    let db = state.db.lock().map_err(|e| e.to_string())?;
    let tx = db.unchecked_transaction().map_err(|e| e.to_string())?;
    let task_id: Option<String> = tx
        .query_row(
            "SELECT task_id FROM runs WHERE run_id=?1 AND status='running'",
            params![run_id],
            |row| row.get(0),
        )
        .optional()
        .map_err(|e| e.to_string())?;
    let Some(task_id) = task_id else {
        return Err("実行中の run がありません".to_string());
    };
    tx.execute(
        "UPDATE runs SET status=?1,finished_at=?2,heartbeat_at=?2,summary=?3 WHERE run_id=?4",
        params![status, finished_at, summary.unwrap_or_default(), run_id],
    )
    .map_err(|e| e.to_string())?;
    tx.execute(
        "UPDATE tasks SET state=?1,updated_at=?2 WHERE id=?3",
        params![task_state, finished_at, task_id],
    )
    .map_err(|e| e.to_string())?;
    tx.commit().map_err(|e| e.to_string())?;
    Ok(())
}

#[tauri::command]
fn db_location(state: State<'_, AppState>) -> String {
    state.db_path.to_string_lossy().into_owned()
}

fn stop_managed_children(children: &ManagedChildren) {
    if let Ok(mut children) = children.lock() {
        for child in children.iter_mut() {
            let _ = child.kill();
            let _ = child.wait();
        }
        children.clear();
    }
}

fn main() {
    let managed_children: ManagedChildren = Arc::new(Mutex::new(Vec::new()));
    let cleanup = Arc::clone(&managed_children);
    let app = tauri::Builder::default()
        .setup(|app| {
            let db_path = shared_state_dir().join("queue.sqlite3");
            let db = init_db(&db_path).map_err(std::io::Error::other)?;
            app.manage(AppState {
                db: Mutex::new(db),
                db_path,
            });
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
            list_tasks,
            next_task,
            add_task,
            set_task_state,
            claim_next,
            heartbeat,
            finish_run,
            db_location
        ])
        .build(tauri::generate_context!())
        .expect("failed to build Tauri app");

    app.run(move |_handle, event| {
        if matches!(event, RunEvent::ExitRequested { .. } | RunEvent::Exit) {
            stop_managed_children(&cleanup);
        }
    });
}

#[cfg(test)]
mod tests {
    use super::*;

    fn temp_db() -> (PathBuf, Connection) {
        let path =
            std::env::temp_dir().join(format!("kasugai-devin-test-{}.sqlite3", new_id("db")));
        let db = init_db(&path).expect("test database initializes");
        (path, db)
    }

    fn insert_task(
        db: &Connection,
        id: &str,
        origin: &str,
        severity: &str,
        metadata: &str,
        dependencies: &str,
    ) {
        db.execute(
            "INSERT INTO tasks(id,title,repo,origin,severity,state,created_at,updated_at,metadata,depends_on)
             VALUES(?1,?1,'C:/repo',?2,?3,'ready',?4,?4,?5,?6)",
            params![id, origin, severity, now(), metadata, dependencies],
        )
        .expect("task inserted");
    }

    #[test]
    fn schema_is_compatible_with_python_queue_store() {
        let (path, db) = temp_db();
        let columns = db
            .prepare("PRAGMA table_info(tasks)")
            .unwrap()
            .query_map([], |row| row.get::<_, String>(1))
            .unwrap()
            .collect::<Result<Vec<_>, _>>()
            .unwrap();
        for required in [
            "execution_mode",
            "depends_on",
            "attempts",
            "max_attempts",
            "user_note",
            "metadata",
        ] {
            assert!(columns.iter().any(|column| column == required));
        }
        drop(db);
        let _ = std::fs::remove_file(path);
    }

    #[test]
    fn ready_candidates_keep_user_priority_and_dependency_rules() {
        let (path, db) = temp_db();
        insert_task(
            &db,
            "verification-blocker",
            "verification",
            "blocker",
            "{}",
            "[]",
        );
        insert_task(&db, "user-ordinary", "user", "none", "{}", "[]");
        insert_task(
            &db,
            "user-urgent",
            "user",
            "none",
            r#"{"urgent":true}"#,
            "[]",
        );
        insert_task(
            &db,
            "dependency-child",
            "user",
            "none",
            "{}",
            r#"["missing-parent"]"#,
        );

        let titles = ready_candidates(&db)
            .unwrap()
            .into_iter()
            .map(|task| task.id)
            .collect::<Vec<_>>();
        assert_eq!(
            titles,
            ["user-urgent", "user-ordinary", "verification-blocker"]
        );
        drop(db);
        let _ = std::fs::remove_file(path);
    }

    #[test]
    fn claim_creates_a_running_record_in_shared_schema() {
        let (path, mut db) = temp_db();
        insert_task(&db, "new-user-task", "user", "none", "{}", "[]");
        let claim = claim_next_from_db(&mut db).unwrap().unwrap();
        assert_eq!(claim.task.state, "running");
        assert_eq!(claim.task.attempts, 1);
        let status: String = db
            .query_row(
                "SELECT status FROM runs WHERE run_id=?1",
                params![claim.run_id],
                |row| row.get(0),
            )
            .unwrap();
        assert_eq!(status, "running");
        drop(db);
        let _ = std::fs::remove_file(path);
    }
}
