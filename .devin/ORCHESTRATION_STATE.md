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

- Rust unit tests: 5 passed
- Python tests: 13 passed
- `cargo build --release`: success (`src-tauri/target/release/kasugai-devin.exe`)
- Built EXE: WebView2 UI Automation completed add -> claim -> finish in a temporary DB; the task/run round-trip persisted as `done`/`completed`. WM_CLOSE returned exit code 0; no TCP listener while running or after exit.
- WebView2 UIA also imported a temporary RESULTS.md task, set it to `needs_user`, and marked its generated notification read; SQLite confirmed the final state.
- Pre-commit security hooks passed.
- JavaScript `prompt()` calls were replaced with accessible HTML dialogs; the UI has stable element IDs.

## Shared queue snapshot

- ready: 0; running: 0; needs_user: 4; done: 3; blocked/deferred: 0; unread notifications: 5.
- Latest user task `results-24f1839bd2a2` / run `R-db283f420399` completed: left sidebar groups confirmation items into separate notifications and needs-user task navigation.
- Previous user task `results-350ed5e0e06e` / run `R-3a2855d66c45` completed: shared single-instance identity, DEV priority, and title badge.
- Previous run `R-8e648a1ca513` completed: Tauri RESULTS import and notification list/read flow.
- Human decisions: ACP live E2E (`results-3e0b8392d419`), Task Scheduler registration (`results-7f111e58eeca`), NSIS/signing (`results-825c612f5db6`), GitHub repo creation/mapping (`results-a3f88b631838`).
- Repo path for all queue records: `C:\devin\kasugai_devin`. No TCP listener is used.

## 次の課題

DEV/通常は Windows named mutex で単一起動し、DEV takeover を WebView2 UIA で検証済み。既存 Tauri は HTTP listener を持たないため、新規ポートは導入しない。RESULTS parser/notifications も完了済み。次の確認待ちは ACP E2E、Task Scheduler 登録、NSIS/署名、GitHub UI の owner/repo mapping。未完了項目・ブロッカーは `.devin/RESULTS.md` と shared SQLite queue を正本として確認する。再開時は `AGENTS.md` と `.devin/skills/kasugai-orchestrator/SKILL.md`、対象 repo の `AGENTS.md` / `.devin/RESULTS.md` を読む。
