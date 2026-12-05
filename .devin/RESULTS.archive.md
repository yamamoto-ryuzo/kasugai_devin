# Verification archive

## 2026-12-05 — Rust/Tauri + queue + docs

- `cargo fmt --all -- --check`: passed after formatting.
- `cargo test`: 3 passed (shared schema, priority/dependency selection, atomic claim/run record).
- `cargo build --release`: passed; generated `src-tauri/target/release/kasugai-devin.exe`.
- Built EXE runtime: opened a WebView2 window, WM_CLOSE exited with code 0. `netstat` showed no TCP LISTENING socket for the process while running or after exit.
- `python -m unittest discover -s tests -v`: 10 passed, including CLI claim/heartbeat/finish round trip and documentation rules.
- HTML docs: 12 pages; local links and nav targets passed; explicit CSS font minimum is 12px; body and navigation backgrounds are white with pale-blue accents.
- Pre-commit: detect-private-key, detect-secrets, bandit, cargo-audit passed; npm audit skipped because no npm lock pair is used by the app.
- Security: baseline contains no findings requiring audit.

Known verification gaps are tracked in `.devin/RESULTS.md`: ACP live session E2E, Task Scheduler registration, Tauri import/notifications UI, and NSIS installer.
