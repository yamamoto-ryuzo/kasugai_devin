# KASUGAI Devin — 現在の引き継ぎ

更新: 2026-12-05

## このリポジトリの目的

ユーザー課題を検証派生課題より先にし、検証課題は重大度順に処理する低負荷キューを提供する。実装/検証の主役は main AI と既存の課題解決 skills。補助 EXE は Rust + Tauri v2 + WebView2、データは Python CLI と共有 SQLite。

## 直近の構成

- Windows desktop app: `src-tauri/src/app.rs`, `src/index.html`, `src/app.js`, `src/app.css`
- Python queue/ACP/watchdog: `task_queue/`
- DB default: `C:\devin\.devin\task-queue\queue.sqlite3`; `KASUGAI_DEVIN_STATE_DIR` で共有 path を変更
- Tauri は HTTP/TCP server を起動しない。Tauri IPC で WebView2 と Rust を接続。
- `ExitRequested` / `Exit` で管理 child process cleanup を実行。現在 Tauri UI 自身は child/ACP を起動しない。無関係な port owner は kill しない。
- User manuals: `docs/index.html` → `docs/use/` と `docs/tech/`。白背景、薄青アクセント、最小12px。

## 今回の検証

- Rust unit tests: 3 passed
- Python tests: 10 passed
- `cargo build --release`: success (`src-tauri/target/release/kasugai-devin.exe`)
- Built EXE: started, WM_CLOSE returned exit code 0; no TCP listener while running or after exit.
- Pre-commit security hooks passed.

## 次の課題

未完了項目・ブロッカーは `.devin/RESULTS.md` を正本として確認する。特に Tauri UI から ACP を実行する E2E、Task Scheduler の定期監視登録承認、RESULTS/GitHub import UI、NSIS installer は未完了。再開時は `AGENTS.md` と `.devin/skills/kasugai-orchestrator/SKILL.md`、対象 repo の `AGENTS.md` / `.devin/RESULTS.md` を先に読む。
