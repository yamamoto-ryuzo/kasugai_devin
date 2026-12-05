# Verification archive

## 2026-12-05 — Rust/Tauri + queue + docs

- `cargo fmt --all -- --check`: passed after formatting.
- `cargo test`: 3 passed (shared schema, priority/dependency selection, atomic claim/run record).
- `cargo build --release`: passed; generated `src-tauri/target/release/kasugai-devin.exe`.
- Built EXE runtime: opened a WebView2 window, WM_CLOSE exited with code 0. `netstat` showed no TCP LISTENING socket for the process while running or after exit.
- `python -m unittest discover -s tests -v`: 12 passed, including CLI claim/heartbeat/finish round trip, RESULTS state preservation, stable UI IDs, and no JS `prompt()` rules.
- HTML docs: 12 pages; local links and nav targets passed; explicit CSS font minimum is 12px; body and navigation backgrounds are white with pale-blue accents.
- Pre-commit: detect-private-key, detect-secrets, bandit, cargo-audit passed; npm audit skipped because no npm lock pair is used by the app.
- Security: baseline contains no findings requiring audit.
- Verify-completion queue sync: four unchecked handoff tasks imported as `origin=verification, severity=major`; states now match the ledger (one `ready`, three `needs_user`), with three unread notifications and no active runs.
- Follow-up bug found and fixed: re-import previously reset non-running tasks to `ready`. Import now preserves existing state/user_note/error; Python regression test passed.
- Tauri UI dialogs use accessible HTML `<dialog>` controls instead of blocking JavaScript `prompt()` calls.
- WebView2 UI Automation reproduced a stuck task-add dialog caused by reading `event.currentTarget` after an awaited invoke. Capturing the form before await fixed it; add -> claim -> finish passed against a temporary DB, and the app had no listening TCP port.
- Stable IDs were added to form controls/actions; queue table is responsive without a viewport-level horizontal scroll bar.
- Final built EXE UIA smoke: add -> claim -> finish persisted one task as `done` and one run as `completed`; window closed normally and the process owned no TCP listener.
- RESULTS/notification UI completion: Rust/Tauri imports unchecked items with stable IDs matching Python's SHA-256 scheme and preserves existing state/user_note. WebView2 UIA imported a temporary task, moved it to `needs_user`, marked its notification read, and SQLite confirmed both state transitions. Four Rust tests and 12 Python tests passed.
- GitHub Issue UI synchronization was split into a `needs_user` follow-up: this worktree has no configured Git remote, so the target GitHub repository cannot be inferred safely. Existing Python `sync-github` remains available.
- DEV/normal instance behavior: `Local\KasugaiDevin.SingleInstance` is shared across debug/release. DEV closes normal via WM_CLOSE and acquires the mutex; normal cannot replace DEV. `RunEvent::Exit` releases the mutex and removes its marker. WebView2 UIA verified both mode display and graceful ownership cleanup with no listener.
- Sidebar UI refinement: title/DEV/refresh moved into the gray left rail; the `確認待ち` group has separate `通知` and `判断待ちの課題` tabs. WebView2 UIA switched Overview, Queue, Notifications, and Waiting Tasks successfully; 15 Python tests passed.

Known user-decision gaps are tracked in `.devin/RESULTS.md`: ACP live session E2E, Task Scheduler registration, NSIS/signing policy, and GitHub repo creation/mapping. Tauri RESULTS import/notifications and DEV-priority single-instance behavior are implemented and UIA-verified.
