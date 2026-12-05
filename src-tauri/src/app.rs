#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use chrono::{SecondsFormat, Utc};
use rusqlite::{params, Connection, OptionalExtension, Row};
use serde::Serialize;
use serde_json::Value;
use sha2::{Digest, Sha256};
use std::{
    collections::{BTreeMap, HashMap, HashSet},
    fs,
    path::PathBuf,
    process::Child,
    sync::{
        atomic::{AtomicU64, Ordering},
        Arc, Mutex,
    },
    time::Duration,
};
use tauri::{Manager, RunEvent, State};
use tauri_plugin_opener::OpenerExt;

static ID_COUNTER: AtomicU64 = AtomicU64::new(1);
const MANUAL_URL: &str = "https://yamamoto-ryuzo.github.io/kasugai_devin/";

struct AppState {
    db: Mutex<Connection>,
    db_path: PathBuf,
    app_mode: String,
}

type ManagedChildren = Arc<Mutex<Vec<Child>>>;

fn is_dev_mode(debug_build: bool, env_mode: Option<&str>, args: &[String]) -> bool {
    debug_build
        || env_mode.is_some_and(|mode| mode.trim().eq_ignore_ascii_case("dev"))
        || args.iter().any(|arg| arg == "--dev")
}

fn current_app_mode() -> String {
    let args = std::env::args().skip(1).collect::<Vec<_>>();
    if is_dev_mode(
        cfg!(debug_assertions),
        std::env::var("KASUGAI_DEVIN_MODE").ok().as_deref(),
        &args,
    ) {
        "DEV".to_string()
    } else {
        "NORMAL".to_string()
    }
}

fn instance_marker_path() -> PathBuf {
    std::env::var_os("LOCALAPPDATA")
        .map(PathBuf::from)
        .unwrap_or_else(std::env::temp_dir)
        .join("KASUGAI Devin")
        .join("instance-mode.txt")
}

#[cfg(windows)]
mod instance_guard {
    use super::{fs, instance_marker_path, Duration};
    use std::{ffi::c_void, path::PathBuf, ptr, thread};

    const ERROR_ALREADY_EXISTS: u32 = 183;
    const WAIT_OBJECT_0: u32 = 0;
    const WAIT_ABANDONED: u32 = 0x80;
    const WM_CLOSE: u32 = 0x0010;
    const SMTO_ABORTIFHUNG: u32 = 0x0002;

    #[link(name = "kernel32")]
    unsafe extern "system" {
        fn CreateMutexW(
            attributes: *mut c_void,
            initial_owner: i32,
            name: *const u16,
        ) -> *mut c_void;
        fn GetLastError() -> u32;
        fn WaitForSingleObject(handle: *mut c_void, milliseconds: u32) -> u32;
        fn ReleaseMutex(handle: *mut c_void) -> i32;
        fn CloseHandle(handle: *mut c_void) -> i32;
    }

    #[link(name = "user32")]
    unsafe extern "system" {
        fn FindWindowW(class_name: *const u16, window_name: *const u16) -> *mut c_void;
        fn SendMessageTimeoutW(
            window: *mut c_void,
            message: u32,
            wparam: usize,
            lparam: isize,
            flags: u32,
            timeout: u32,
            result: *mut usize,
        ) -> isize;
    }

    pub struct InstanceGuard {
        handle: usize,
        marker: PathBuf,
        pid: u32,
    }

    impl InstanceGuard {
        fn release(&mut self) {
            if self.handle == 0 {
                return;
            }
            if fs::read_to_string(&self.marker).is_ok_and(|contents| {
                contents
                    .lines()
                    .any(|line| line == format!("pid={}", self.pid))
            }) {
                let _ = fs::remove_file(&self.marker);
            }
            unsafe {
                let handle = self.handle as *mut c_void;
                let _ = ReleaseMutex(handle);
                let _ = CloseHandle(handle);
            }
            self.handle = 0;
        }
    }

    impl Drop for InstanceGuard {
        fn drop(&mut self) {
            self.release();
        }
    }

    fn wide(value: &str) -> Vec<u16> {
        value.encode_utf16().chain(std::iter::once(0)).collect()
    }

    fn write_marker(path: &PathBuf, mode: &str, pid: u32) -> bool {
        if let Some(parent) = path.parent() {
            if fs::create_dir_all(parent).is_err() {
                return false;
            }
        }
        fs::write(path, format!("mode={mode}\npid={pid}\n")).is_ok()
    }

    fn existing_mode(path: &PathBuf) -> Option<String> {
        fs::read_to_string(path)
            .ok()?
            .lines()
            .find_map(|line| line.strip_prefix("mode=").map(str::to_string))
    }

    fn request_normal_instance_close() -> bool {
        let title = wide("KASUGAI Devin");
        for _ in 0..30 {
            let window = unsafe { FindWindowW(ptr::null(), title.as_ptr()) };
            if !window.is_null() {
                let mut result = 0usize;
                return unsafe {
                    SendMessageTimeoutW(window, WM_CLOSE, 0, 0, SMTO_ABORTIFHUNG, 3000, &mut result)
                        != 0
                };
            }
            thread::sleep(Duration::from_millis(100));
        }
        false
    }

    pub fn acquire(mode: &str) -> Option<InstanceGuard> {
        let name = wide("Local\\KasugaiDevin.SingleInstance");
        let handle = unsafe { CreateMutexW(ptr::null_mut(), 1, name.as_ptr()) };
        if handle.is_null() {
            return None;
        }
        let already_exists = unsafe { GetLastError() } == ERROR_ALREADY_EXISTS;
        let marker = instance_marker_path();
        let pid = std::process::id();
        if !already_exists {
            if !write_marker(&marker, mode, pid) {
                unsafe {
                    let _ = ReleaseMutex(handle);
                    let _ = CloseHandle(handle);
                }
                return None;
            }
            return Some(InstanceGuard {
                handle: handle as usize,
                marker,
                pid,
            });
        }

        if mode != "DEV" || existing_mode(&marker).as_deref() != Some("NORMAL") {
            unsafe {
                let _ = CloseHandle(handle);
            }
            return None;
        }
        if !request_normal_instance_close() {
            unsafe {
                let _ = CloseHandle(handle);
            }
            return None;
        }
        let waited = unsafe { WaitForSingleObject(handle, 15_000) };
        if waited != WAIT_OBJECT_0 && waited != WAIT_ABANDONED {
            unsafe {
                let _ = CloseHandle(handle);
            }
            return None;
        }
        if !write_marker(&marker, mode, pid) {
            unsafe {
                let _ = ReleaseMutex(handle);
                let _ = CloseHandle(handle);
            }
            return None;
        }
        Some(InstanceGuard {
            handle: handle as usize,
            marker,
            pid,
        })
    }
}

#[cfg(not(windows))]
mod instance_guard {
    pub struct InstanceGuard;
    pub fn acquire(_mode: &str) -> Option<InstanceGuard> {
        Some(InstanceGuard)
    }
}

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
#[cfg(test)]
struct ClaimedTask {
    task: Task,
    run_id: String,
}

#[derive(Debug, Serialize)]
#[serde(rename_all = "camelCase")]
struct Notification {
    id: String,
    task_id: String,
    level: String,
    message: String,
    created_at: String,
}

#[derive(Debug, Serialize)]
#[serde(rename_all = "camelCase")]
struct Repository {
    repo: String,
    enabled: bool,
    last_import_at: String,
}

#[derive(Debug, Serialize)]
#[serde(rename_all = "camelCase")]
struct ConversationEntry {
    id: String,
    speaker: String,
    body: String,
    created_at: String,
    kind: String,
}

struct ImportedResult {
    id: String,
    title: String,
    repo: String,
    description: String,
    state: String,
    origin: String,
    severity: String,
    priority: i64,
    execution_mode: String,
    source_ref: String,
    github_repo: String,
    github_number: Option<i64>,
    user_note: String,
    defer_until: String,
    attempts: i64,
    max_attempts: i64,
    metadata: Value,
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

fn normalize_repo_path(repo: &str) -> Result<String, String> {
    let normalized = repo
        .trim()
        .replace('/', "\\")
        .trim_end_matches('\\')
        .to_string();
    if normalized.is_empty() {
        return Err("リポジトリのパスは必須です".to_string());
    }
    Ok(normalized)
}

fn register_repository_in_db(db: &Connection, repo: &str) -> Result<String, String> {
    let repo = normalize_repo_path(repo)?;
    let timestamp = now();
    db.execute(
        "INSERT OR IGNORE INTO repositories(repo,enabled,created_at,updated_at)
         VALUES(?1,1,?2,?2)",
        params![repo, timestamp],
    )
    .map_err(|e| e.to_string())?;
    Ok(repo)
}

fn list_repository_paths(db: &Connection) -> Result<Vec<String>, String> {
    let mut stmt = db
        .prepare("SELECT repo FROM repositories ORDER BY repo")
        .map_err(|e| e.to_string())?;
    let rows = stmt
        .query_map([], |row| row.get(0))
        .map_err(|e| e.to_string())?
        .collect::<Result<Vec<String>, _>>()
        .map_err(|e| e.to_string());
    rows
}

fn save_repository_registry(db: &Connection, path: &PathBuf) -> Result<(), String> {
    let mut stmt = db
        .prepare("SELECT repo,enabled FROM repositories ORDER BY repo")
        .map_err(|e| e.to_string())?;
    let repositories = stmt
        .query_map([], |row| {
            Ok((row.get::<_, String>(0)?, row.get::<_, i64>(1)? != 0))
        })
        .map_err(|e| e.to_string())?
        .collect::<Result<Vec<_>, _>>()
        .map_err(|e| e.to_string())?;
    let mut merged = BTreeMap::new();
    if let Ok(existing_text) = fs::read_to_string(path) {
        if let Ok(existing) = serde_json::from_str::<Value>(&existing_text) {
            if let Some(items) = existing.get("repositories").and_then(Value::as_array) {
                for item in items {
                    if let Some(repo) = item.get("repo").and_then(Value::as_str) {
                        if !repo.trim().is_empty() {
                            merged.insert(
                                repo.to_string(),
                                item.get("enabled").and_then(Value::as_bool).unwrap_or(true),
                            );
                        }
                    }
                }
            }
        }
    }
    for (repo, enabled) in repositories {
        merged.insert(repo, enabled);
    }
    let repositories = merged
        .into_iter()
        .map(|(repo, enabled)| serde_json::json!({ "repo": repo, "enabled": enabled }))
        .collect::<Vec<_>>();
    let desired = serde_json::json!({
        "version": 1,
        "repositories": repositories,
    });
    if let Ok(existing_text) = fs::read_to_string(path) {
        if let Ok(existing) = serde_json::from_str::<Value>(&existing_text) {
            if existing == desired {
                return Ok(());
            }
        }
    }
    let content = serde_json::to_vec_pretty(&desired).map_err(|e| e.to_string())?;
    let temporary = path.with_extension("tmp");
    fs::write(&temporary, &content).map_err(|e| e.to_string())?;
    let mut last_error = None;
    for attempt in 0..5 {
        match fs::rename(&temporary, path) {
            Ok(()) => return Ok(()),
            Err(error) => {
                last_error = Some(error);
                if attempt < 4 {
                    std::thread::sleep(Duration::from_millis(50));
                }
            }
        }
    }
    Err(last_error.map(|e| e.to_string()).unwrap_or_default())
}

fn load_repository_registry(db: &mut Connection, path: &PathBuf) -> Result<(), String> {
    let content = match fs::read_to_string(path) {
        Ok(content) => content,
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => return Ok(()),
        Err(error) => return Err(error.to_string()),
    };
    let value: Value = serde_json::from_str(&content).map_err(|e| e.to_string())?;
    let Some(repositories) = value.get("repositories").and_then(Value::as_array) else {
        return Ok(());
    };
    for entry in repositories {
        let Some(repo) = entry.get("repo").and_then(Value::as_str) else {
            continue;
        };
        register_repository_in_db(db, repo)?;
        db.execute(
            "UPDATE repositories SET enabled=?1 WHERE repo=?2",
            params![
                i64::from(
                    entry
                        .get("enabled")
                        .and_then(Value::as_bool)
                        .unwrap_or(true)
                ),
                repo
            ],
        )
        .map_err(|e| e.to_string())?;
    }
    Ok(())
}

fn stable_results_id(repo: &str, title: &str) -> String {
    let mut hasher = Sha256::new();
    hasher.update(repo.as_bytes());
    hasher.update([0]);
    hasher.update(title.as_bytes());
    let digest = hasher.finalize();
    format!(
        "results-{}",
        digest[..6]
            .iter()
            .map(|byte| format!("{byte:02x}"))
            .collect::<String>()
    )
}

fn ensure_results_file(repo: &str) -> Result<PathBuf, String> {
    let path = PathBuf::from(repo).join(".devin").join("RESULTS.md");
    if !path.exists() {
        let parent = path.parent().ok_or("RESULTS.md path has no parent")?;
        fs::create_dir_all(parent).map_err(|e| e.to_string())?;
        fs::write(
            &path,
            "# RESULTS — 修正課題の引き継ぎ\n\n## 未完了の課題\n\n## 完了した課題\n",
        )
        .map_err(|e| e.to_string())?;
    }
    Ok(path)
}

fn write_task_to_results(
    repo: &str,
    title: &str,
    description: &str,
    origin: &str,
    severity: &str,
    priority: i64,
    task_state: &str,
    summary: &str,
    user_note: &str,
) -> Result<(), String> {
    let path = ensure_results_file(repo)?;
    let text = fs::read_to_string(&path).map_err(|e| e.to_string())?;
    let mut lines: Vec<String> = text.lines().map(str::to_string).collect();
    if !lines.iter().any(|line| line == "## 未完了の課題") {
        lines.extend(["".into(), "## 未完了の課題".into()]);
    }
    if !lines.iter().any(|line| line == "## 完了した課題") {
        lines.extend(["".into(), "## 完了した課題".into()]);
    }
    let mut section = "";
    let mut block_start: Option<usize> = None;
    let mut found: Option<(usize, usize)> = None;
    for index in 0..=lines.len() {
        let line = lines.get(index).map(String::as_str).unwrap_or("");
        if line.starts_with("## ") {
            section = if line == "## 未完了の課題" || line == "## 完了した課題" {
                line
            } else {
                ""
            };
        }
        let is_item = section != "" && (line.starts_with("- [ ]") || line.starts_with("- [x]"));
        if is_item || index == lines.len() || line.starts_with("## ") {
            if let Some(start) = block_start.take() {
                let raw = lines[start]
                    .strip_prefix("- [ ]")
                    .or_else(|| lines[start].strip_prefix("- [x]"))
                    .unwrap_or("")
                    .trim();
                let (block_title, _) = clean_title_and_tags(raw);
                if block_title == title {
                    found = Some((start, index));
                    break;
                }
            }
            if is_item {
                block_start = Some(index);
            }
        }
    }
    let completed = task_state == "done" || task_state == "cancelled";
    let heading = if completed {
        "## 完了した課題"
    } else {
        "## 未完了の課題"
    };
    let mut block = if let Some((start, end)) = found {
        lines.drain(start..end).collect::<Vec<_>>()
    } else {
        vec![
            format!("- [ ] [origin:{origin}] [severity:{severity}] [priority:{priority}] {title}"),
            format!("  - 詳細: {}", description.replace('\n', " / ")),
        ]
    };
    if block.is_empty() {
        return Err("RESULTS task block is empty".to_string());
    }
    block[0] = if completed {
        block[0].replacen("- [ ]", "- [x]", 1)
    } else {
        block[0].replacen("- [x]", "- [ ]", 1)
    };
    block.retain(|line| {
        let nested = line.trim();
        !nested.starts_with("- 状況:")
            && !nested.starts_with("- status:")
            && !nested.starts_with("- 検証:")
            && !nested.starts_with("- ユーザー確認:")
    });
    block.push(format!("  - 状況: {task_state}"));
    if !user_note.trim().is_empty() {
        block.push(format!("  - ユーザー確認: {}", user_note.trim()));
    }
    if !summary.trim().is_empty() {
        block.push(format!("  - 検証: {}", summary.trim()));
    }
    let heading_index = lines
        .iter()
        .position(|line| line == heading)
        .unwrap_or_else(|| {
            lines.push(heading.to_string());
            lines.len() - 1
        });
    lines.splice(heading_index + 1..heading_index + 1, block);
    fs::write(path, format!("{}\n", lines.join("\n"))).map_err(|e| e.to_string())
}

fn write_task_metadata_line(repo: &str, title: &str, metadata: &Value) -> Result<(), String> {
    let path = ensure_results_file(repo)?;
    let text = fs::read_to_string(&path).map_err(|e| e.to_string())?;
    let mut lines: Vec<String> = text.lines().map(str::to_string).collect();
    let mut section = "";
    for index in 0..lines.len() {
        let line = lines[index].as_str();
        if line.starts_with("## ") {
            section = if line == "## 未完了の課題" || line == "## 完了した課題" {
                line
            } else {
                ""
            };
            continue;
        }
        if section.is_empty() || !(line.starts_with("- [ ]") || line.starts_with("- [x]")) {
            continue;
        }
        let raw = line
            .strip_prefix("- [ ]")
            .or_else(|| line.strip_prefix("- [x]"))
            .unwrap_or("")
            .trim();
        if clean_title_and_tags(raw).0 != title {
            continue;
        }
        let mut end = index + 1;
        while end < lines.len()
            && !lines[end].starts_with("## ")
            && !lines[end].starts_with("- [ ]")
            && !lines[end].starts_with("- [x]")
        {
            end += 1;
        }
        let mut cursor = index + 1;
        while cursor < end {
            if lines[cursor].trim().starts_with("- Devin管理:") {
                lines.remove(cursor);
                end -= 1;
            } else {
                cursor += 1;
            }
        }
        lines.insert(
            index + 1,
            format!(
                "  - Devin管理: {}",
                serde_json::to_string(metadata).map_err(|e| e.to_string())?
            ),
        );
        fs::write(path, format!("{}\n", lines.join("\n"))).map_err(|e| e.to_string())?;
        return Ok(());
    }
    Err(format!("RESULTS task not found: {title}"))
}

fn sync_task_metadata_to_results(db: &Connection, task_id: &str) -> Result<(), String> {
    let row: Option<(String, String, i64, i64, String, String, String)> = db
        .query_row(
            "SELECT repo,title,attempts,max_attempts,last_error,defer_until,metadata FROM tasks WHERE id=?1",
            params![task_id],
            |row| {
                Ok((
                    row.get(0)?,
                    row.get(1)?,
                    row.get(2)?,
                    row.get(3)?,
                    row.get(4)?,
                    row.get(5)?,
                    row.get(6)?,
                ))
            },
        )
        .optional()
        .map_err(|e| e.to_string())?;
    let Some((repo, title, attempts, max_attempts, last_error, defer_until, metadata_text)) = row
    else {
        return Err(format!("task not found: {task_id}"));
    };
    let mut metadata: Value =
        serde_json::from_str(&metadata_text).unwrap_or_else(|_| serde_json::json!({}));
    metadata["id"] = Value::String(task_id.to_string());
    metadata["attempts"] = Value::from(attempts);
    metadata["max_attempts"] = Value::from(max_attempts);
    metadata["last_error"] = Value::String(last_error);
    metadata["defer_until"] = Value::String(defer_until);

    let mut runs_stmt = db
        .prepare(
            "SELECT run_id,attempt,status,started_at,finished_at,heartbeat_at,session_id,pid,
                    log_path,prompt_path,handoff_path,result_path,summary,error
             FROM runs WHERE task_id=?1 ORDER BY started_at",
        )
        .map_err(|e| e.to_string())?;
    metadata["_runs"] = Value::Array(
        runs_stmt
            .query_map(params![task_id], |row| {
                Ok(serde_json::json!({
                    "run_id": row.get::<_, String>(0)?,
                    "attempt": row.get::<_, i64>(1)?,
                    "status": row.get::<_, String>(2)?,
                    "started_at": row.get::<_, String>(3)?,
                    "finished_at": row.get::<_, String>(4)?,
                    "heartbeat_at": row.get::<_, String>(5)?,
                    "session_id": row.get::<_, String>(6)?,
                    "pid": row.get::<_, Option<i64>>(7)?,
                    "log_path": row.get::<_, String>(8)?,
                    "prompt_path": row.get::<_, String>(9)?,
                    "handoff_path": row.get::<_, String>(10)?,
                    "result_path": row.get::<_, String>(11)?,
                    "summary": row.get::<_, String>(12)?,
                    "error": row.get::<_, String>(13)?,
                }))
            })
            .map_err(|e| e.to_string())?
            .collect::<Result<Vec<_>, _>>()
            .map_err(|e| e.to_string())?,
    );
    let mut notifications_stmt = db
        .prepare("SELECT id,level,message,created_at,read_at FROM notifications WHERE task_id=?1")
        .map_err(|e| e.to_string())?;
    metadata["_notifications"] = Value::Array(
        notifications_stmt
            .query_map(params![task_id], |row| {
                Ok(serde_json::json!({
                    "id": row.get::<_, String>(0)?,
                    "level": row.get::<_, String>(1)?,
                    "message": row.get::<_, String>(2)?,
                    "created_at": row.get::<_, String>(3)?,
                    "read_at": row.get::<_, String>(4)?,
                }))
            })
            .map_err(|e| e.to_string())?
            .collect::<Result<Vec<_>, _>>()
            .map_err(|e| e.to_string())?,
    );
    let mut messages_stmt = db
        .prepare("SELECT id,speaker,body,created_at FROM task_messages WHERE task_id=?1")
        .map_err(|e| e.to_string())?;
    metadata["_messages"] = Value::Array(
        messages_stmt
            .query_map(params![task_id], |row| {
                Ok(serde_json::json!({
                    "id": row.get::<_, String>(0)?,
                    "speaker": row.get::<_, String>(1)?,
                    "body": row.get::<_, String>(2)?,
                    "created_at": row.get::<_, String>(3)?,
                }))
            })
            .map_err(|e| e.to_string())?
            .collect::<Result<Vec<_>, _>>()
            .map_err(|e| e.to_string())?,
    );
    write_task_metadata_line(&repo, &title, &metadata)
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
    let conn = Connection::open_in_memory().map_err(|e| e.to_string())?;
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
        );
        CREATE TABLE IF NOT EXISTS task_messages (
            id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
            speaker TEXT NOT NULL, body TEXT NOT NULL, created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_task_messages_task ON task_messages(task_id,created_at);
        CREATE TABLE IF NOT EXISTS repositories (
            repo TEXT PRIMARY KEY, enabled INTEGER NOT NULL DEFAULT 1,
            last_import_at TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL DEFAULT ''
        );
        INSERT OR IGNORE INTO repositories(repo,enabled)
            SELECT DISTINCT repo,1 FROM tasks WHERE repo!='';",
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

fn clean_title_and_tags(raw: &str) -> (String, HashMap<String, String>) {
    let mut title = Vec::new();
    let mut tags = HashMap::new();
    for token in raw.split_whitespace() {
        if let Some(tag) = token
            .strip_prefix('[')
            .and_then(|value| value.strip_suffix(']'))
        {
            if let Some((key, value)) = tag.split_once(':') {
                if [
                    "origin",
                    "severity",
                    "mode",
                    "priority",
                    "urgent",
                    "github_repo",
                    "github_number",
                ]
                .contains(&key)
                {
                    tags.insert(key.to_string(), value.to_string());
                    continue;
                }
            }
        }
        title.push(token);
    }
    (title.join(" "), tags)
}

fn build_imported_result(
    fields: &HashMap<String, String>,
    repo: &str,
    source_path: &str,
) -> Option<ImportedResult> {
    let raw_title = fields.get("title")?;
    let (title, tags) = clean_title_and_tags(raw_title);
    if title.is_empty() {
        return None;
    }
    let origin = fields
        .get("origin")
        .or_else(|| tags.get("origin"))
        .map(String::as_str)
        .unwrap_or("verification");
    let origin = if ["user", "verification", "system"].contains(&origin) {
        origin
    } else {
        "verification"
    };
    let severity = fields
        .get("severity")
        .or_else(|| tags.get("severity"))
        .map(String::as_str)
        .unwrap_or(if origin == "verification" {
            "major"
        } else {
            "none"
        });
    let severity = if ["none", "blocker", "critical", "major", "minor"].contains(&severity) {
        severity
    } else {
        "major"
    };
    let execution_mode = fields
        .get("mode")
        .or_else(|| tags.get("mode"))
        .map(String::as_str)
        .unwrap_or("attended");
    let execution_mode = if ["attended", "unattended", "cloud", "manual"].contains(&execution_mode)
    {
        execution_mode
    } else {
        "attended"
    };
    let priority = fields
        .get("priority")
        .or_else(|| tags.get("priority"))
        .and_then(|value| value.parse::<i64>().ok())
        .unwrap_or(0);
    let status = fields.get("状況").or_else(|| fields.get("status"));
    let memo = fields.get("メモ").or_else(|| fields.get("memo"));
    let status_state = status
        .filter(|value| {
            [
                "inbox",
                "ready",
                "running",
                "needs_user",
                "blocked",
                "deferred",
                "done",
                "cancelled",
            ]
            .contains(&value.as_str())
        })
        .cloned();
    let status_note = if status_state.is_some() { None } else { status };
    let description = match (status_note, memo) {
        (Some(status), Some(memo)) => format!("状況: {status}\nメモ: {memo}"),
        (Some(status), None) => format!("状況: {status}"),
        (None, Some(memo)) => format!("メモ: {memo}"),
        (None, None) => String::new(),
    };
    let github_repo = tags.get("github_repo").cloned().unwrap_or_default();
    let github_number = tags
        .get("github_number")
        .and_then(|value| value.parse::<i64>().ok());
    let mut metadata: Value = fields
        .get("Devin管理")
        .and_then(|raw| serde_json::from_str(raw).ok())
        .filter(Value::is_object)
        .unwrap_or_else(|| serde_json::json!({}));
    let managed_id = metadata.get("id").and_then(Value::as_str);
    let mut hasher = Sha256::new();
    hasher.update(repo.as_bytes());
    hasher.update([0]);
    hasher.update(title.as_bytes());
    let digest = hasher.finalize();
    let stable_id = managed_id.map(str::to_string).unwrap_or_else(|| {
        if !github_repo.is_empty() {
            github_number
                .map(|number| format!("gh-{}-{number}", github_repo.replace('/', "-")))
                .unwrap_or_else(|| {
                    format!(
                        "results-{}",
                        digest[..6]
                            .iter()
                            .map(|byte| format!("{byte:02x}"))
                            .collect::<String>()
                    )
                })
        } else {
            format!(
                "results-{}",
                digest[..6]
                    .iter()
                    .map(|byte| format!("{byte:02x}"))
                    .collect::<String>()
            )
        }
    });
    let checkbox_done = fields
        .get("_checkbox_state")
        .is_some_and(|value| value == "done");
    metadata["urgent"] = Value::Bool(
        tags.get("urgent")
            .is_some_and(|value| value.eq_ignore_ascii_case("true")),
    );
    Some(ImportedResult {
        id: stable_id,
        title: title.clone(),
        repo: repo.to_string(),
        description,
        state: status_state.unwrap_or_else(|| {
            if checkbox_done {
                "done".to_string()
            } else {
                "ready".to_string()
            }
        }),
        origin: origin.to_string(),
        severity: severity.to_string(),
        priority,
        execution_mode: execution_mode.to_string(),
        source_ref: format!("{source_path}: {title}"),
        github_repo,
        github_number,
        user_note: fields.get("ユーザー確認").cloned().unwrap_or_default(),
        defer_until: metadata
            .get("defer_until")
            .and_then(Value::as_str)
            .unwrap_or_default()
            .to_string(),
        attempts: metadata
            .get("attempts")
            .and_then(Value::as_i64)
            .unwrap_or(0),
        max_attempts: metadata
            .get("max_attempts")
            .and_then(Value::as_i64)
            .unwrap_or(2),
        metadata,
    })
}

fn parse_results_file(path: &str, repo: &str) -> Result<Vec<ImportedResult>, String> {
    if repo.trim().is_empty() {
        return Err("対象リポジトリは必須です".to_string());
    }
    let text = fs::read_to_string(path).map_err(|e| format!("{path}: {e}"))?;
    let mut parsed = Vec::new();
    let mut current: Option<HashMap<String, String>> = None;
    let mut section = "";
    let flush = |item: &mut Option<HashMap<String, String>>, output: &mut Vec<ImportedResult>| {
        if let Some(fields) = item.take() {
            if let Some(task) = build_imported_result(&fields, repo, path) {
                output.push(task);
            }
        }
    };
    for line in text.lines() {
        if line.starts_with("## ") {
            flush(&mut current, &mut parsed);
            section = if line.trim() == "## 未完了の課題" || line.trim() == "## 完了した課題"
            {
                line.trim()
            } else {
                ""
            };
            continue;
        }
        if section.is_empty() {
            continue;
        }
        if let Some(title) = line.strip_prefix("- [ ]") {
            flush(&mut current, &mut parsed);
            current = Some(HashMap::from([(
                "title".to_string(),
                title.trim().to_string(),
            )]));
        } else if let Some(title) = line.strip_prefix("- [x]") {
            flush(&mut current, &mut parsed);
            current = Some(HashMap::from([
                ("title".to_string(), title.trim().to_string()),
                ("_checkbox_state".to_string(), "done".to_string()),
            ]));
        } else if let Some(fields) = &mut current {
            let nested = line.trim();
            if let Some(entry) = nested.strip_prefix("- ") {
                if let Some((key, value)) = entry.split_once(':') {
                    fields.insert(key.trim().to_string(), value.trim().to_string());
                }
            }
        }
    }
    flush(&mut current, &mut parsed);
    Ok(parsed)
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

fn ready_candidates(conn: &Connection, repo_filter: Option<&str>) -> Result<Vec<Task>, String> {
    let mut tasks = query_tasks(conn, "WHERE t.state='ready'")?;
    let mut stmt = conn
        .prepare("SELECT repo FROM repositories WHERE enabled=0")
        .map_err(|e| e.to_string())?;
    let disabled_repos = stmt
        .query_map([], |row| row.get::<_, String>(0))
        .map_err(|e| e.to_string())?
        .collect::<Result<HashSet<_>, _>>()
        .map_err(|e| e.to_string())?;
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
        !disabled_repos.contains(&task.repo)
            && repo_filter.map_or(true, |repo| task.repo == repo)
            && (task.defer_until.is_empty() || task.defer_until <= current_time)
            && task
                .depends_on
                .iter()
                .all(|dependency| states.get(dependency).is_some_and(|state| state == "done"))
    });
    sort_tasks(&mut tasks);
    Ok(tasks)
}

#[tauri::command]
fn list_tasks(state: State<'_, AppState>, repo: Option<String>) -> Result<Vec<Task>, String> {
    let db = state.db.lock().map_err(|e| e.to_string())?;
    let repo = repo
        .filter(|repo| !repo.trim().is_empty())
        .map(|repo| normalize_repo_path(&repo))
        .transpose()?;
    let mut tasks = query_tasks(
        &db,
        "WHERE t.state IN ('inbox','ready','running','needs_user','blocked','deferred')",
    )?;
    if let Some(repo) = repo {
        tasks.retain(|task| task.repo == repo);
    }
    sort_tasks(&mut tasks);
    Ok(tasks)
}

#[tauri::command]
fn next_task(state: State<'_, AppState>, repo: Option<String>) -> Result<Option<Task>, String> {
    let db = state.db.lock().map_err(|e| e.to_string())?;
    let repo = repo
        .filter(|repo| !repo.trim().is_empty())
        .map(|repo| normalize_repo_path(&repo))
        .transpose()?;
    Ok(ready_candidates(&db, repo.as_deref())?.into_iter().next())
}

#[tauri::command]
fn list_repositories(state: State<'_, AppState>) -> Result<Vec<Repository>, String> {
    let db = state.db.lock().map_err(|e| e.to_string())?;
    let mut stmt = db
        .prepare("SELECT repo,enabled,last_import_at FROM repositories ORDER BY repo")
        .map_err(|e| e.to_string())?;
    let rows = stmt
        .query_map([], |row| {
            Ok(Repository {
                repo: row.get(0)?,
                enabled: row.get::<_, i64>(1)? != 0,
                last_import_at: row.get(2)?,
            })
        })
        .map_err(|e| e.to_string())?;
    let repositories = rows
        .collect::<Result<Vec<_>, _>>()
        .map_err(|e| e.to_string())?;
    Ok(repositories)
}

#[tauri::command]
fn register_repository(state: State<'_, AppState>, repo: String) -> Result<String, String> {
    let repo = normalize_repo_path(&repo)?;
    if !PathBuf::from(&repo).is_dir() {
        return Err("指定したリポジトリのフォルダが見つかりません".to_string());
    }
    let db = state.db.lock().map_err(|e| e.to_string())?;
    let repo = register_repository_in_db(&db, &repo)?;
    save_repository_registry(&db, &state.db_path)?;
    Ok(repo)
}

#[tauri::command]
fn set_repository_enabled(
    state: State<'_, AppState>,
    repo: String,
    enabled: bool,
) -> Result<(), String> {
    let repo = normalize_repo_path(&repo)?;
    let db = state.db.lock().map_err(|e| e.to_string())?;
    register_repository_in_db(&db, &repo)?;
    db.execute(
        "UPDATE repositories SET enabled=?1,updated_at=?2 WHERE repo=?3",
        params![i64::from(enabled), now(), repo],
    )
    .map_err(|e| e.to_string())?;
    save_repository_registry(&db, &state.db_path)?;
    Ok(())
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
    let repo = normalize_repo_path(&repo)?;
    if title.is_empty() || repo.is_empty() {
        return Err("タイトルと対象リポジトリは必須です".to_string());
    }
    if !PathBuf::from(&repo).is_dir() {
        return Err("対象リポジトリのフォルダが見つかりません".to_string());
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
    let id = stable_results_id(&repo, title);
    let mut db = state.db.lock().map_err(|e| e.to_string())?;
    refresh_repo_results(&mut db, &repo)?;
    let already_exists: bool = db
        .query_row(
            "SELECT EXISTS(SELECT 1 FROM tasks WHERE repo=?1 AND title=?2)",
            params![repo, title],
            |row| row.get(0),
        )
        .map_err(|e| e.to_string())?;
    if already_exists {
        return Err("同じタイトルの課題がRESULTS.mdに既にあります".to_string());
    }
    write_task_to_results(
        &repo,
        title,
        &description,
        &origin,
        &severity,
        0,
        "ready",
        "",
        "",
    )?;
    register_repository_in_db(&db, &repo)?;
    save_repository_registry(&db, &state.db_path)?;
    db.execute(
        "INSERT INTO tasks (
            id,title,repo,description,origin,severity,state,priority,execution_mode,
            depends_on,required_resources,verification,acceptance,source_ref,github_repo,
            github_number,attempts,max_attempts,created_at,updated_at,defer_until,user_note,
            last_error,metadata
         ) VALUES (?1,?2,?3,?4,?5,?6,'ready',0,'attended','[]','[]','','',?7,'',NULL,0,2,?8,?8,'','','','{}')",
        params![id, title, repo, description, origin, severity, format!("{repo}/.devin/RESULTS.md: {title}"), created_at],
    )
    .map_err(|e| e.to_string())?;
    sync_task_metadata_to_results(&db, &id)?;
    Ok(id)
}

fn import_results_into_db(
    db: &mut Connection,
    tasks: &[ImportedResult],
    repo: &str,
) -> Result<usize, String> {
    let tx = db
        .transaction_with_behavior(rusqlite::TransactionBehavior::Immediate)
        .map_err(|e| e.to_string())?;
    let timestamp = now();
    tx.execute(
        "INSERT OR IGNORE INTO repositories(repo,enabled,created_at,updated_at)
         VALUES(?1,1,?2,?2)",
        params![repo, timestamp],
    )
    .map_err(|e| e.to_string())?;
    let mut imported = 0;
    for task in tasks {
        let changed = tx
            .execute(
                "INSERT INTO tasks(
                    id,title,repo,description,origin,severity,state,priority,execution_mode,
                    source_ref,github_repo,github_number,created_at,updated_at,user_note,
                    attempts,max_attempts,last_error,defer_until,metadata
                 ) VALUES(?1,?2,?3,?4,?5,?6,?7,?8,?9,?10,?11,?12,?13,?13,?14,?15,?16,?17,?18,?19)
                 ON CONFLICT(id) DO UPDATE SET
                    title=excluded.title,repo=excluded.repo,description=excluded.description,
                    origin=excluded.origin,severity=excluded.severity,state=excluded.state,
                    priority=excluded.priority,
                    execution_mode=excluded.execution_mode,source_ref=excluded.source_ref,
                    github_repo=excluded.github_repo,github_number=excluded.github_number,
                    user_note=excluded.user_note,attempts=excluded.attempts,
                    max_attempts=excluded.max_attempts,last_error=excluded.last_error,
                    defer_until=excluded.defer_until,
                    metadata=excluded.metadata,updated_at=excluded.updated_at",
                params![
                    task.id,
                    task.title,
                    task.repo,
                    task.description,
                    task.origin,
                    task.severity,
                    task.state,
                    task.priority,
                    task.execution_mode,
                    task.source_ref,
                    task.github_repo,
                    task.github_number,
                    timestamp,
                    task.user_note,
                    task.attempts,
                    task.max_attempts,
                    task.metadata
                        .get("last_error")
                        .and_then(Value::as_str)
                        .unwrap_or_default(),
                    task.defer_until,
                    task.metadata.to_string(),
                ],
            )
            .map_err(|e| e.to_string())?;
        imported += changed;
        tx.execute("DELETE FROM runs WHERE task_id=?1", params![task.id])
            .map_err(|e| e.to_string())?;
        tx.execute(
            "DELETE FROM notifications WHERE task_id=?1",
            params![task.id],
        )
        .map_err(|e| e.to_string())?;
        tx.execute(
            "DELETE FROM task_messages WHERE task_id=?1",
            params![task.id],
        )
        .map_err(|e| e.to_string())?;
        if let Some(runs) = task.metadata.get("_runs").and_then(Value::as_array) {
            for run in runs {
                tx.execute(
                    "INSERT OR REPLACE INTO runs(
                       run_id,task_id,attempt,status,started_at,finished_at,heartbeat_at,
                       session_id,pid,log_path,prompt_path,handoff_path,result_path,summary,error
                     ) VALUES(?1,?2,?3,?4,?5,?6,?7,?8,?9,?10,?11,?12,?13,?14,?15)",
                    params![
                        run.get("run_id")
                            .and_then(Value::as_str)
                            .unwrap_or_default(),
                        task.id,
                        run.get("attempt")
                            .and_then(Value::as_i64)
                            .unwrap_or_default(),
                        run.get("status")
                            .and_then(Value::as_str)
                            .unwrap_or("running"),
                        run.get("started_at")
                            .and_then(Value::as_str)
                            .unwrap_or_default(),
                        run.get("finished_at")
                            .and_then(Value::as_str)
                            .unwrap_or_default(),
                        run.get("heartbeat_at")
                            .and_then(Value::as_str)
                            .unwrap_or_default(),
                        run.get("session_id")
                            .and_then(Value::as_str)
                            .unwrap_or_default(),
                        run.get("pid").and_then(Value::as_i64),
                        run.get("log_path")
                            .and_then(Value::as_str)
                            .unwrap_or_default(),
                        run.get("prompt_path")
                            .and_then(Value::as_str)
                            .unwrap_or_default(),
                        run.get("handoff_path")
                            .and_then(Value::as_str)
                            .unwrap_or_default(),
                        run.get("result_path")
                            .and_then(Value::as_str)
                            .unwrap_or_default(),
                        run.get("summary")
                            .and_then(Value::as_str)
                            .unwrap_or_default(),
                        run.get("error").and_then(Value::as_str).unwrap_or_default(),
                    ],
                )
                .map_err(|e| e.to_string())?;
            }
        }
        if let Some(items) = task
            .metadata
            .get("_notifications")
            .and_then(Value::as_array)
        {
            for item in items {
                tx.execute(
                    "INSERT OR REPLACE INTO notifications(id,task_id,level,message,created_at,read_at)
                     VALUES(?1,?2,?3,?4,?5,?6)",
                    params![
                        item.get("id").and_then(Value::as_str).unwrap_or_default(),
                        task.id,
                        item.get("level").and_then(Value::as_str).unwrap_or("info"),
                        item.get("message").and_then(Value::as_str).unwrap_or_default(),
                        item.get("created_at").and_then(Value::as_str).unwrap_or_default(),
                        item.get("read_at").and_then(Value::as_str).unwrap_or_default(),
                    ],
                )
                .map_err(|e| e.to_string())?;
            }
        }
        if let Some(items) = task.metadata.get("_messages").and_then(Value::as_array) {
            for item in items {
                tx.execute(
                    "INSERT OR REPLACE INTO task_messages(id,task_id,speaker,body,created_at)
                     VALUES(?1,?2,?3,?4,?5)",
                    params![
                        item.get("id").and_then(Value::as_str).unwrap_or_default(),
                        task.id,
                        item.get("speaker")
                            .and_then(Value::as_str)
                            .unwrap_or("user"),
                        item.get("body").and_then(Value::as_str).unwrap_or_default(),
                        item.get("created_at")
                            .and_then(Value::as_str)
                            .unwrap_or_default(),
                    ],
                )
                .map_err(|e| e.to_string())?;
            }
        }
    }
    tx.execute(
        "UPDATE repositories SET last_import_at=?1,updated_at=?1 WHERE repo=?2",
        params![timestamp, repo],
    )
    .map_err(|e| e.to_string())?;
    tx.commit().map_err(|e| e.to_string())?;
    Ok(imported)
}

fn refresh_repo_results(db: &mut Connection, repo: &str) -> Result<(), String> {
    let results_path = ensure_results_file(repo)?;
    let tasks = parse_results_file(&results_path.to_string_lossy(), repo)?;
    import_results_into_db(db, &tasks, repo)?;
    Ok(())
}

fn refresh_task_results(db: &mut Connection, task_id: &str) -> Result<(), String> {
    let repo: Option<String> = db
        .query_row(
            "SELECT repo FROM tasks WHERE id=?1",
            params![task_id],
            |row| row.get(0),
        )
        .optional()
        .map_err(|e| e.to_string())?;
    let Some(repo) = repo else {
        return Err("課題が見つかりません".to_string());
    };
    refresh_repo_results(db, &repo)
}

#[tauri::command]
fn import_results(state: State<'_, AppState>, path: String, repo: String) -> Result<usize, String> {
    let path = path.trim();
    let repo = normalize_repo_path(&repo)?;
    if path.is_empty() {
        return Err("RESULTS.md と対象リポジトリのパスは必須です".to_string());
    }
    let tasks = parse_results_file(path, &repo)?;
    let mut db = state.db.lock().map_err(|e| e.to_string())?;
    let imported = import_results_into_db(&mut db, &tasks, &repo)?;
    save_repository_registry(&db, &state.db_path)?;
    Ok(imported)
}

#[tauri::command]
fn import_repository_results(state: State<'_, AppState>, repo: String) -> Result<usize, String> {
    let repo = normalize_repo_path(&repo)?;
    let root = PathBuf::from(&repo);
    if !root.is_dir() {
        return Err("指定したリポジトリのフォルダが見つかりません".to_string());
    }
    let results_path = ensure_results_file(&repo)?;
    let tasks = parse_results_file(&results_path.to_string_lossy(), &repo)?;
    let mut db = state.db.lock().map_err(|e| e.to_string())?;
    let imported = import_results_into_db(&mut db, &tasks, &repo)?;
    save_repository_registry(&db, &state.db_path)?;
    Ok(imported)
}

#[tauri::command]
fn list_notifications(
    state: State<'_, AppState>,
    repo: Option<String>,
) -> Result<Vec<Notification>, String> {
    let db = state.db.lock().map_err(|e| e.to_string())?;
    let repo = repo
        .filter(|repo| !repo.trim().is_empty())
        .map(|repo| normalize_repo_path(&repo))
        .transpose()?;
    let mut stmt = db
        .prepare(
            "SELECT n.id,n.task_id,n.level,n.message,n.created_at
             FROM notifications n
             WHERE n.read_at=''
               AND (?1 IS NULL OR n.task_id='' OR EXISTS(
                   SELECT 1 FROM tasks t WHERE t.id=n.task_id AND t.repo=?1
               ))
             ORDER BY n.created_at",
        )
        .map_err(|e| e.to_string())?;
    let notifications = stmt
        .query_map(params![repo], |row| {
            Ok(Notification {
                id: row.get(0)?,
                task_id: row.get(1)?,
                level: row.get(2)?,
                message: row.get(3)?,
                created_at: row.get(4)?,
            })
        })
        .map_err(|e| e.to_string())?
        .collect::<Result<Vec<_>, _>>()
        .map_err(|e| e.to_string())?;
    Ok(notifications)
}

#[tauri::command]
fn list_task_conversation(
    state: State<'_, AppState>,
    task_id: String,
) -> Result<Vec<ConversationEntry>, String> {
    let db = state.db.lock().map_err(|e| e.to_string())?;
    list_task_conversation_from_db(&db, &task_id)
}

fn list_task_conversation_from_db(
    db: &Connection,
    task_id: &str,
) -> Result<Vec<ConversationEntry>, String> {
    let mut stmt = db
        .prepare(
            "SELECT id,'system' AS speaker,message AS body,created_at,'notification' AS kind
               FROM notifications WHERE task_id=?1
             UNION ALL
             SELECT id,speaker,body,created_at,'message' AS kind
               FROM task_messages WHERE task_id=?1
             ORDER BY created_at,id",
        )
        .map_err(|e| e.to_string())?;
    let rows = stmt
        .query_map(params![task_id], |row| {
            Ok(ConversationEntry {
                id: row.get(0)?,
                speaker: row.get(1)?,
                body: row.get(2)?,
                created_at: row.get(3)?,
                kind: row.get(4)?,
            })
        })
        .map_err(|e| e.to_string())?;
    rows.collect::<Result<Vec<_>, _>>()
        .map_err(|e| e.to_string())
}

#[tauri::command]
fn send_task_reply(
    state: State<'_, AppState>,
    task_id: String,
    message: String,
    resume: bool,
) -> Result<(), String> {
    let mut db = state.db.lock().map_err(|e| e.to_string())?;
    refresh_task_results(&mut db, &task_id)?;
    let task_record: Option<(String, String, String, String, String, i64)> = db
        .query_row(
            "SELECT repo,title,description,origin,severity,priority FROM tasks WHERE id=?1",
            params![task_id],
            |row| {
                Ok((
                    row.get(0)?,
                    row.get(1)?,
                    row.get(2)?,
                    row.get(3)?,
                    row.get(4)?,
                    row.get(5)?,
                ))
            },
        )
        .optional()
        .map_err(|e| e.to_string())?;
    let Some((repo, title, description, origin, severity, priority)) = task_record else {
        return Err("課題が見つかりません".to_string());
    };
    send_task_reply_to_db(&mut db, &task_id, &message, resume)?;
    if resume {
        write_task_to_results(
            &repo,
            &title,
            &description,
            &origin,
            &severity,
            priority,
            "ready",
            "",
            &message,
        )?;
    }
    sync_task_metadata_to_results(&db, &task_id)
}

fn send_task_reply_to_db(
    db: &mut Connection,
    task_id: &str,
    message: &str,
    resume: bool,
) -> Result<(), String> {
    let body = message.trim();
    if body.is_empty() {
        return Err("返信を入力してください".to_string());
    }
    if body.chars().count() > 8000 {
        return Err("返信は8000文字以内にしてください".to_string());
    }
    let tx = db.transaction().map_err(|e| e.to_string())?;
    let task_state: String = tx
        .query_row(
            "SELECT state FROM tasks WHERE id=?1",
            params![task_id],
            |row| row.get(0),
        )
        .map_err(|e| e.to_string())?;
    if task_state != "needs_user" {
        return Err("判断待ちではない課題には返信できません".to_string());
    }
    let created_at = now();
    tx.execute(
        "INSERT INTO task_messages(id,task_id,speaker,body,created_at) VALUES(?1,?2,'user',?3,?4)",
        params![new_id("M"), task_id, body, created_at],
    )
    .map_err(|e| e.to_string())?;
    if resume {
        tx.execute(
            "UPDATE tasks SET state='ready',updated_at=?1 WHERE id=?2 AND state='needs_user'",
            params![created_at, task_id],
        )
        .map_err(|e| e.to_string())?;
        tx.execute(
            "UPDATE notifications SET read_at=?1 WHERE task_id=?2 AND read_at=''",
            params![created_at, task_id],
        )
        .map_err(|e| e.to_string())?;
    }
    tx.commit().map_err(|e| e.to_string())
}

#[tauri::command]
fn mark_notification_read(
    state: State<'_, AppState>,
    notification_id: String,
) -> Result<(), String> {
    let mut db = state.db.lock().map_err(|e| e.to_string())?;
    let task_id: Option<String> = db
        .query_row(
            "SELECT task_id FROM notifications WHERE id=?1",
            params![notification_id],
            |row| row.get(0),
        )
        .optional()
        .map_err(|e| e.to_string())?;
    let Some(task_id) = task_id else {
        return Err("未読通知が見つかりません".to_string());
    };
    refresh_task_results(&mut db, &task_id)?;
    let changed = db
        .execute(
            "UPDATE notifications SET read_at=?1 WHERE id=?2 AND read_at=''",
            params![now(), notification_id],
        )
        .map_err(|e| e.to_string())?;
    if changed == 0 {
        return Err("未読通知が見つかりません".to_string());
    }
    sync_task_metadata_to_results(&db, &task_id)?;
    Ok(())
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
    let mut db = state.db.lock().map_err(|e| e.to_string())?;
    refresh_task_results(&mut db, &task_id)?;
    let note = note.unwrap_or_default();
    let task_record: Option<(String, String, String, String, String, i64)> = db
        .query_row(
            "SELECT repo,title,description,origin,severity,priority FROM tasks WHERE id=?1",
            params![task_id],
            |row| {
                Ok((
                    row.get(0)?,
                    row.get(1)?,
                    row.get(2)?,
                    row.get(3)?,
                    row.get(4)?,
                    row.get(5)?,
                ))
            },
        )
        .optional()
        .map_err(|e| e.to_string())?;
    let Some((repo, title, description, origin, severity, priority)) = task_record else {
        return Err("課題が見つかりません".to_string());
    };
    if next_state == "ready" {
        let current_state: String = db
            .query_row(
                "SELECT state FROM tasks WHERE id=?1",
                params![task_id],
                |row| row.get(0),
            )
            .map_err(|e| e.to_string())?;
        if current_state == "needs_user" {
            send_task_reply_to_db(&mut db, &task_id, &note, true)?;
            write_task_to_results(
                &repo,
                &title,
                &description,
                &origin,
                &severity,
                priority,
                "ready",
                "",
                &note,
            )?;
            return sync_task_metadata_to_results(&db, &task_id);
        }
    }
    let tx = db
        .transaction_with_behavior(rusqlite::TransactionBehavior::Immediate)
        .map_err(|e| e.to_string())?;
    let current_state: String = tx
        .query_row(
            "SELECT state FROM tasks WHERE id=?1",
            params![task_id],
            |row| row.get(0),
        )
        .map_err(|e| e.to_string())?;
    if current_state == "running" {
        return Err("実行中の課題は状態変更できません".to_string());
    }
    write_task_to_results(
        &repo,
        &title,
        &description,
        &origin,
        &severity,
        priority,
        &next_state,
        "",
        &note,
    )?;
    let changed = tx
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
        tx.execute(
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
    tx.commit().map_err(|e| e.to_string())?;
    sync_task_metadata_to_results(&db, &task_id)
}

#[cfg(test)]
fn claim_next_from_db(db: &mut Connection) -> Result<Option<ClaimedTask>, String> {
    let tx = db
        .transaction_with_behavior(rusqlite::TransactionBehavior::Immediate)
        .map_err(|e| e.to_string())?;
    let active_run: i64 = tx
        .query_row(
            "SELECT EXISTS(
                SELECT 1 FROM tasks WHERE state='running'
                UNION ALL
                SELECT 1 FROM runs WHERE status='running'
            )",
            [],
            |row| row.get(0),
        )
        .map_err(|e| e.to_string())?;
    if active_run != 0 {
        tx.commit().map_err(|e| e.to_string())?;
        return Ok(None);
    }
    let Some(mut task) = ready_candidates(&tx, None)?.into_iter().next() else {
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
    let mut db = state.db.lock().map_err(|e| e.to_string())?;
    let task_id: Option<String> = db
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
    refresh_task_results(&mut db, &task_id)?;
    let changed = db
        .execute(
            "UPDATE runs SET heartbeat_at=?1 WHERE run_id=?2 AND status='running'",
            params![now(), run_id],
        )
        .map_err(|e| e.to_string())?;
    if changed == 0 {
        return Err("実行中の run がありません".to_string());
    }
    sync_task_metadata_to_results(&db, &task_id)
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
    let mut db = state.db.lock().map_err(|e| e.to_string())?;
    let task_id: Option<String> = db
        .query_row(
            "SELECT task_id FROM runs WHERE run_id=?1",
            params![run_id],
            |row| row.get(0),
        )
        .optional()
        .map_err(|e| e.to_string())?;
    let Some(task_id) = task_id else {
        return Err("実行中の run がありません".to_string());
    };
    refresh_task_results(&mut db, &task_id)?;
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
    let summary = summary.unwrap_or_default();
    let task_record: (String, String, String, String, String, i64) = tx
        .query_row(
            "SELECT repo,title,description,origin,severity,priority FROM tasks WHERE id=?1",
            params![task_id],
            |row| {
                Ok((
                    row.get(0)?,
                    row.get(1)?,
                    row.get(2)?,
                    row.get(3)?,
                    row.get(4)?,
                    row.get(5)?,
                ))
            },
        )
        .map_err(|e| e.to_string())?;
    tx.execute(
        "UPDATE runs SET status=?1,finished_at=?2,heartbeat_at=?2,summary=?3 WHERE run_id=?4",
        params![status, finished_at, summary, run_id],
    )
    .map_err(|e| e.to_string())?;
    tx.execute(
        "UPDATE tasks SET state=?1,updated_at=?2 WHERE id=?3",
        params![task_state, finished_at, task_id],
    )
    .map_err(|e| e.to_string())?;
    if task_state == "needs_user" {
        tx.execute(
            "INSERT INTO notifications(id,task_id,level,message,created_at)
             VALUES(?1,?2,'warning',?3,?4)",
            params![
                new_id("N"),
                task_id,
                if summary.is_empty() {
                    "ユーザー判断が必要です"
                } else {
                    summary.as_str()
                },
                finished_at
            ],
        )
        .map_err(|e| e.to_string())?;
    }
    tx.commit().map_err(|e| e.to_string())?;
    let (repo, title, description, origin, severity, priority) = task_record;
    write_task_to_results(
        &repo,
        &title,
        &description,
        &origin,
        &severity,
        priority,
        task_state,
        if task_state == "done" { &summary } else { "" },
        if task_state == "needs_user" {
            &summary
        } else {
            ""
        },
    )?;
    sync_task_metadata_to_results(&db, &task_id)
}

#[tauri::command]
fn db_location(state: State<'_, AppState>) -> String {
    let _ = state;
    "課題の正本: 各repoの .devin/RESULTS.md（queue.sqlite3 は使用しません）".to_string()
}

#[tauri::command]
fn app_mode(state: State<'_, AppState>) -> String {
    state.app_mode.clone()
}

#[tauri::command]
fn open_manual(app: tauri::AppHandle) -> Result<(), String> {
    app.opener()
        .open_url(MANUAL_URL, None::<&str>)
        .map_err(|error| error.to_string())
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
    let mode = current_app_mode();
    let instance_guard = match instance_guard::acquire(&mode) {
        Some(guard) => guard,
        None => return,
    };
    let instance = Arc::new(Mutex::new(Some(instance_guard)));
    let exit_instance = Arc::clone(&instance);
    let managed_children: ManagedChildren = Arc::new(Mutex::new(Vec::new()));
    let cleanup = Arc::clone(&managed_children);
    let state_mode = mode.clone();
    let app = tauri::Builder::default()
        .plugin(tauri_plugin_opener::init())
        .setup(move |app| {
            let db_path = shared_state_dir().join("repositories.json");
            let mut db = init_db(&db_path).map_err(std::io::Error::other)?;
            load_repository_registry(&mut db, &db_path).map_err(std::io::Error::other)?;
            for repository in list_repository_paths(&db).map_err(std::io::Error::other)? {
                let results_path =
                    ensure_results_file(&repository).map_err(std::io::Error::other)?;
                let tasks = parse_results_file(&results_path.to_string_lossy(), &repository)
                    .map_err(std::io::Error::other)?;
                import_results_into_db(&mut db, &tasks, &repository)
                    .map_err(std::io::Error::other)?;
            }
            app.manage(AppState {
                db: Mutex::new(db),
                db_path,
                app_mode: state_mode.clone(),
            });
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
            list_tasks,
            next_task,
            list_repositories,
            register_repository,
            set_repository_enabled,
            add_task,
            import_results,
            import_repository_results,
            list_notifications,
            list_task_conversation,
            send_task_reply,
            mark_notification_read,
            set_task_state,
            heartbeat,
            finish_run,
            db_location,
            app_mode,
            open_manual
        ])
        .build(tauri::generate_context!())
        .expect("failed to build Tauri app");

    app.run(move |_handle, event| match event {
        RunEvent::ExitRequested { .. } => stop_managed_children(&cleanup),
        RunEvent::Exit => {
            stop_managed_children(&cleanup);
            if let Ok(mut guard) = exit_instance.lock() {
                guard.take();
            }
        }
        _ => {}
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
        assert!(
            !path.exists(),
            "the in-memory projection must not create a database file"
        );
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
        let message_columns = db
            .prepare("PRAGMA table_info(task_messages)")
            .unwrap()
            .query_map([], |row| row.get::<_, String>(1))
            .unwrap()
            .collect::<Result<Vec<_>, _>>()
            .unwrap();
        for required in ["id", "task_id", "speaker", "body", "created_at"] {
            assert!(message_columns.iter().any(|column| column == required));
        }
        let repository_columns = db
            .prepare("PRAGMA table_info(repositories)")
            .unwrap()
            .query_map([], |row| row.get::<_, String>(1))
            .unwrap()
            .collect::<Result<Vec<_>, _>>()
            .unwrap();
        for required in ["repo", "enabled", "last_import_at"] {
            assert!(repository_columns.iter().any(|column| column == required));
        }
        drop(db);
        let _ = std::fs::remove_file(path);
    }

    #[test]
    fn repository_registry_write_merges_repos_added_by_another_process() {
        let (path, db) = temp_db();
        let registry = std::env::temp_dir().join(format!("repositories-{}.json", new_id("reg")));
        let repo_a = r"C:\repo-a".to_string();
        let repo_b = r"C:\repo-b".to_string();
        register_repository_in_db(&db, &repo_a).unwrap();
        save_repository_registry(&db, &registry).unwrap();
        fs::write(
            &registry,
            serde_json::to_string_pretty(&serde_json::json!({
                "version": 1,
                "repositories": [
                    {"repo": repo_a.clone(), "enabled": true},
                    {"repo": repo_b.clone(), "enabled": true}
                ]
            }))
            .unwrap(),
        )
        .unwrap();

        save_repository_registry(&db, &registry).unwrap();
        let saved: Value = serde_json::from_str(&fs::read_to_string(&registry).unwrap()).unwrap();
        let repos = saved
            .get("repositories")
            .and_then(Value::as_array)
            .unwrap()
            .iter()
            .filter_map(|item| item.get("repo").and_then(Value::as_str))
            .collect::<Vec<_>>();
        assert!(repos.contains(&r"C:\repo-a"));
        assert!(repos.contains(&r"C:\repo-b"));
        drop(db);
        let _ = std::fs::remove_file(path);
        let _ = std::fs::remove_file(registry);
    }

    #[test]
    fn needs_user_reply_is_persisted_and_resumes_only_when_requested() {
        let (path, mut db) = temp_db();
        insert_task(&db, "reply-task", "user", "none", "{}", "[]");
        db.execute(
            "UPDATE tasks SET state='needs_user',user_note='Original question' WHERE id='reply-task'",
            [],
        )
        .unwrap();
        db.execute(
            "INSERT INTO notifications(id,task_id,level,message,created_at)
             VALUES('N-test','reply-task','needs_user','Please choose A or B',?1)",
            params![now()],
        )
        .unwrap();

        send_task_reply_to_db(&mut db, "reply-task", "I choose A", false).unwrap();
        let state: String = db
            .query_row("SELECT state FROM tasks WHERE id='reply-task'", [], |row| {
                row.get(0)
            })
            .unwrap();
        assert_eq!(state, "needs_user");
        let conversation = list_task_conversation_from_db(&db, "reply-task").unwrap();
        assert_eq!(conversation.len(), 2);
        assert!(conversation
            .iter()
            .any(|entry| entry.kind == "notification" && entry.body == "Please choose A or B"));
        assert!(conversation
            .iter()
            .any(|entry| entry.kind == "message" && entry.body == "I choose A"));
        assert!(send_task_reply_to_db(&mut db, "reply-task", "  ", true).is_err());
        let state: String = db
            .query_row("SELECT state FROM tasks WHERE id='reply-task'", [], |row| {
                row.get(0)
            })
            .unwrap();
        assert_eq!(state, "needs_user");

        send_task_reply_to_db(&mut db, "reply-task", "I choose A", true).unwrap();
        let (state, note): (String, String) = db
            .query_row(
                "SELECT state,user_note FROM tasks WHERE id='reply-task'",
                [],
                |row| Ok((row.get(0)?, row.get(1)?)),
            )
            .unwrap();
        assert_eq!(state, "ready");
        assert_eq!(note, "Original question");
        let unread: i64 = db
            .query_row(
                "SELECT COUNT(*) FROM notifications WHERE task_id='reply-task' AND read_at=''",
                [],
                |row| row.get(0),
            )
            .unwrap();
        assert_eq!(unread, 0);
        let conversation = list_task_conversation_from_db(&db, "reply-task").unwrap();
        assert_eq!(
            conversation
                .iter()
                .filter(|entry| entry.kind == "message" && entry.speaker == "user")
                .count(),
            2
        );
        drop(db);
        let _ = std::fs::remove_file(path);
    }

    #[test]
    fn dev_mode_is_explicit_and_shared_across_builds() {
        assert!(is_dev_mode(true, None, &[]));
        assert!(is_dev_mode(false, Some("DEV"), &[]));
        assert!(is_dev_mode(false, None, &["--dev".to_string()]));
        assert!(!is_dev_mode(false, Some("normal"), &[]));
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

        let titles = ready_candidates(&db, None)
            .unwrap()
            .into_iter()
            .map(|task| task.id)
            .collect::<Vec<_>>();
        assert_eq!(
            titles,
            ["user-urgent", "user-ordinary", "verification-blocker"]
        );
        db.execute(
            "UPDATE tasks SET repo='C:\\devin\\paused-repo' WHERE id='user-ordinary'",
            [],
        )
        .unwrap();
        db.execute(
            "INSERT INTO repositories(repo,enabled) VALUES('C:\\devin\\paused-repo',0)",
            [],
        )
        .unwrap();
        let enabled_titles = ready_candidates(&db, None)
            .unwrap()
            .into_iter()
            .map(|task| task.id)
            .collect::<Vec<_>>();
        assert_eq!(enabled_titles, ["user-urgent", "verification-blocker"]);
        drop(db);
        let _ = std::fs::remove_file(path);
    }

    #[test]
    fn claim_creates_a_running_record_in_shared_schema() {
        let (path, mut db) = temp_db();
        insert_task(&db, "new-user-task", "user", "none", "{}", "[]");
        insert_task(&db, "second-user-task", "user", "none", "{}", "[]");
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
        assert!(claim_next_from_db(&mut db).unwrap().is_none());
        let waiting_state: String = db
            .query_row(
                "SELECT state FROM tasks WHERE id='second-user-task'",
                [],
                |row| row.get(0),
            )
            .unwrap();
        assert_eq!(waiting_state, "ready");
        drop(db);
        let _ = std::fs::remove_file(path);
    }

    #[test]
    fn results_import_deduplicates_and_preserves_waiting_state() {
        let (path, mut db) = temp_db();
        let repo_path = path.with_extension("repo");
        std::fs::create_dir_all(repo_path.join(".devin")).unwrap();
        let repo = repo_path.to_string_lossy().into_owned();
        let md_path = repo_path.join(".devin").join("RESULTS.md");
        std::fs::write(
            &md_path,
            "# RESULTS\n\n## 未完了の課題\n\
             - [ ] [origin:verification] [severity:blocker] 停止する課題\n\
             - 状況: 調査中\n\
             - メモ: 再現手順\n\n## 完了した課題\n",
        )
        .unwrap();
        let tasks = parse_results_file(md_path.to_str().unwrap(), &repo).unwrap();
        assert_eq!(tasks.len(), 1);
        assert_eq!(tasks[0].origin, "verification");
        assert_eq!(tasks[0].severity, "blocker");
        assert!(tasks[0].description.contains("再現手順"));
        assert_eq!(import_results_into_db(&mut db, &tasks, &repo).unwrap(), 1);
        write_task_to_results(
            &repo,
            "停止する課題",
            &tasks[0].description,
            "verification",
            "blocker",
            0,
            "needs_user",
            "",
            "回答待ち",
        )
        .unwrap();
        let tasks = parse_results_file(md_path.to_str().unwrap(), &repo).unwrap();
        assert_eq!(import_results_into_db(&mut db, &tasks, &repo).unwrap(), 1);
        let (state, note): (String, String) = db
            .query_row(
                "SELECT state,user_note FROM tasks WHERE id=?1",
                params![tasks[0].id],
                |row| Ok((row.get(0)?, row.get(1)?)),
            )
            .unwrap();
        assert_eq!(state, "needs_user");
        assert_eq!(note, "回答待ち");
        drop(db);
        let _ = std::fs::remove_file(path);
        let _ = std::fs::remove_dir_all(repo_path);
    }

    #[test]
    fn results_is_authoritative_for_state_and_completion_writeback() {
        let (db_path, mut db) = temp_db();
        let repo_path = db_path.with_extension("repo");
        std::fs::create_dir_all(repo_path.join(".devin")).unwrap();
        let repo = repo_path.to_string_lossy().into_owned();
        let results = repo_path.join(".devin").join("RESULTS.md");
        std::fs::write(
            &results,
            "# RESULTS\n\n## 未完了の課題\n- [ ] [origin:user] [severity:none] ledger test\n  - 状況: needs_user\n\n## 完了した課題\n",
        )
        .unwrap();
        let tasks = parse_results_file(results.to_str().unwrap(), &repo).unwrap();
        assert_eq!(tasks.len(), 1);
        assert_eq!(tasks[0].state, "needs_user");
        import_results_into_db(&mut db, &tasks, &repo).unwrap();
        let state: String = db
            .query_row(
                "SELECT state FROM tasks WHERE id=?1",
                params![tasks[0].id],
                |row| row.get(0),
            )
            .unwrap();
        assert_eq!(state, "needs_user");

        write_task_to_results(
            &repo,
            "ledger test",
            "",
            "user",
            "none",
            0,
            "done",
            "unit tests passed",
            "",
        )
        .unwrap();
        let updated = fs::read_to_string(&results).unwrap();
        assert!(!updated.contains("- [ ] [origin:user] [severity:none] ledger test"));
        assert!(updated.contains("## 完了した課題\n- [x]"));
        assert!(updated.contains("検証: unit tests passed"));
        let completed = parse_results_file(results.to_str().unwrap(), &repo).unwrap();
        assert_eq!(completed[0].state, "done");

        drop(db);
        let _ = fs::remove_file(db_path);
        let _ = fs::remove_dir_all(repo_path);
    }

    #[test]
    fn results_rebuilds_runtime_history_without_a_persistent_queue_database() {
        let (db_path, mut db) = temp_db();
        let repo_path = db_path.with_extension("repo");
        std::fs::create_dir_all(repo_path.join(".devin")).unwrap();
        let repo = repo_path.to_string_lossy().into_owned();
        let results = repo_path.join(".devin").join("RESULTS.md");
        std::fs::write(
            &results,
            "# RESULTS\n\n## 未完了の課題\n- [ ] [origin:user] [severity:none] runtime task\n\n## 完了した課題\n",
        )
        .unwrap();
        let tasks = parse_results_file(results.to_str().unwrap(), &repo).unwrap();
        let task_id = tasks[0].id.clone();
        import_results_into_db(&mut db, &tasks, &repo).unwrap();
        db.execute(
            "UPDATE tasks SET state='done',attempts=1 WHERE id=?1",
            params![task_id],
        )
        .unwrap();
        db.execute(
            "INSERT INTO runs(run_id,task_id,attempt,status,started_at,finished_at,heartbeat_at,summary)
             VALUES('run-ssot',?1,1,'completed','start','finish','finish','verified')",
            params![task_id],
        )
        .unwrap();
        db.execute(
            "INSERT INTO task_messages(id,task_id,speaker,body,created_at)
             VALUES('message-ssot',?1,'user','please verify','message-time')",
            params![task_id],
        )
        .unwrap();
        db.execute(
            "INSERT INTO notifications(id,task_id,level,message,created_at,read_at)
             VALUES('notification-ssot',?1,'info','verified','notice-time','read-time')",
            params![task_id],
        )
        .unwrap();
        write_task_to_results(
            &repo,
            "runtime task",
            "",
            "user",
            "none",
            0,
            "done",
            "verified",
            "",
        )
        .unwrap();
        sync_task_metadata_to_results(&db, &task_id).unwrap();

        let (reopened_path, mut reopened) = temp_db();
        let tasks = parse_results_file(results.to_str().unwrap(), &repo).unwrap();
        assert_eq!(tasks[0].id, task_id);
        assert_eq!(tasks[0].state, "done");
        import_results_into_db(&mut reopened, &tasks, &repo).unwrap();
        let (attempts, message_count, notification_count, run_status): (i64, i64, i64, String) =
            reopened
                .query_row(
                    "SELECT t.attempts,
                            (SELECT COUNT(*) FROM task_messages WHERE task_id=t.id),
                            (SELECT COUNT(*) FROM notifications WHERE task_id=t.id),
                            (SELECT status FROM runs WHERE task_id=t.id)
                     FROM tasks t WHERE t.id=?1",
                    params![task_id],
                    |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?, row.get(3)?)),
                )
                .unwrap();
        assert_eq!(attempts, 1);
        assert_eq!(message_count, 1);
        assert_eq!(notification_count, 1);
        assert_eq!(run_status, "completed");
        assert!(!db_path.exists());
        assert!(!reopened_path.exists());
        drop(db);
        drop(reopened);
        let _ = std::fs::remove_dir_all(repo_path);
    }

    #[test]
    fn rate_limit_defer_until_round_trips_through_results_and_hides_task_until_due() {
        let (db_path, mut db) = temp_db();
        let repo_path = db_path.with_extension("repo-rate-limit");
        std::fs::create_dir_all(repo_path.join(".devin")).unwrap();
        let repo = repo_path.to_string_lossy().into_owned();
        let results = repo_path.join(".devin").join("RESULTS.md");
        std::fs::write(
            &results,
            concat!(
                "# RESULTS

## 未完了の課題
",
                "- [ ] [origin:user] [severity:none] rate-limit target
",
                "  - 状況: ready
",
                "  - Devin管理: {\"id\":\"rl-task\",\"defer_until\":\"2999-01-01T00:00:00Z\",",
                "\"_rate_limit_retry\":{\"wait_seconds\":60,\"buffer_seconds\":600}}

",
                "## 完了した課題
"
            ),
        )
        .unwrap();
        let tasks = parse_results_file(results.to_str().unwrap(), &repo).unwrap();
        assert_eq!(tasks[0].id, "rl-task");
        assert_eq!(tasks[0].defer_until, "2999-01-01T00:00:00Z");
        assert!(tasks[0].metadata.get("_rate_limit_retry").is_some());
        import_results_into_db(&mut db, &tasks, &repo).unwrap();
        let defer_until: String = db
            .query_row(
                "SELECT defer_until FROM tasks WHERE id='rl-task'",
                [],
                |row| row.get(0),
            )
            .unwrap();
        assert_eq!(defer_until, "2999-01-01T00:00:00Z");
        assert!(ready_candidates(&db, None).unwrap().is_empty());

        db.execute(
            "UPDATE tasks SET defer_until='2000-01-01T00:00:00Z' WHERE id='rl-task'",
            [],
        )
        .unwrap();
        sync_task_metadata_to_results(&db, "rl-task").unwrap();
        let ledger = fs::read_to_string(&results).unwrap();
        assert!(ledger.contains("\"defer_until\":\"2000-01-01T00:00:00Z\""));
        let tasks = parse_results_file(results.to_str().unwrap(), &repo).unwrap();
        import_results_into_db(&mut db, &tasks, &repo).unwrap();
        assert_eq!(ready_candidates(&db, None).unwrap()[0].id, "rl-task");

        drop(db);
        let _ = std::fs::remove_dir_all(repo_path);
    }
}
