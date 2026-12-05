# KASUGAI Devin — 現在の引き継ぎ

更新: 2026-12-05

## このリポジトリの目的

ユーザー課題を検証派生課題より先にし、検証課題は重大度順に処理する低負荷オーケストレーションを提供する。実装/検証の主役は main AI と既存の課題解決 skills。各 repo の `.devin/RESULTS.md` が課題・状態・完了の正本。補助 EXE は登録済み repo の RESULTS を一画面へ集約し、Python CLI と共有 SQLite は横断scheduler projection/実行履歴に限定する。

## RESULTS正本アーキテクチャ (2026-12-05)

- 課題登録: GitHub Issue / user input → 対象 repo の `.devin/RESULTS.md` に先に記録 → SQLite projection に同期。
- 実行: main AI が既存 `kasugai-orchestrator` / `run-next-task` skill を使い、共有 projection から1件だけclaimして処理する。Tauri は Devin Session を直接制御しない。
- 状態/完了: EXE/skill の状態変更は対象 RESULTS に書き戻し、完了は `## 完了した課題` に検証要約付きで記録する。
- GitHub: `report-github-result <task_id>` は対応Issueへ完了結果だけをコメントし、結果報告済みrunをRESULTSへ記録する。Issue close/label変更はしない。
- 起動時は登録 repo の RESULTS を集約同期し、手動更新も同じ経路で再同期する。
- 今回の実装: Python/Rust パーサーで標準状態・完了行を同期し、Tauri/CLIの追加・状態変更・完了をRESULTSへ書き戻す。GitHub報告は明示コマンドで冪等。
- 今回の検証: Rust 7件、Python/docs 22件、`node --check src/app.js`、release build、pre-commit security hooks成功。GitHub報告APIはmockだけで未呼出。DEV EXEは既に稼働中のため停止/再起動しておらず、変更後のWebView2 UIAは未実施。
- 未完了の検証: `.devin/RESULTS.md` に `needs_user` として記録。PID 7432 のDEV EXEを停止/再起動する許可後、commit `863f55d` のWebView2操作を確認する。許可前は既存アプリを触らない。
- 人の判断は維持: GitHub owner/repo mappingと `R-1796444955291-1`（session/PID/prompt metadataなし）の処理は変更しない。

## 直近の構成

- Windows desktop app: `src-tauri/src/app.rs`, `src/index.html`, `src/app.js`, `src/app.css`
- Python queue/ACP/watchdog: `task_queue/`
- DB default: `C:\devin\.devin\task-queue\queue.sqlite3`; `KASUGAI_DEVIN_STATE_DIR` で共有 path を変更
- Tauri は HTTP/TCP server を起動しない。Tauri IPC で WebView2 と Rust を接続。
- `ExitRequested` / `Exit` で管理 child process cleanup を実行。現在 Tauri UI 自身は child/ACP を起動しない。無関係な port owner は kill しない。
- User manuals: `docs/index.html` → `docs/use/` と `docs/tech/`。白背景、薄青アクセント、最小12px。

## 今回の検証

- Rust unit tests: 6 passed
- Python/docs tests: 16 passed; documentation links and 12px minimum font check passed.
- WebView2 UIA with an isolated SQLite DB expanded a needs-user task, showed description/user note/notification, saved chat replies, and resumed the task. SQLite confirmed `ready`, preserved the original note, stored both replies, and marked notifications read.
- In-app Help content and GitHub Docs connection status were checked in WebView2 UIA. GitHub Docs remains unconfigured because no remote/repository mapping exists.
- Pre-commit security hooks passed. Tauri UI has no TCP listener.

## Shared queue snapshot

- ready: 4; running: 1; needs_user: 0; done: 6; blocked/deferred: 0; unread notifications: 0.
- Completed in this session: repo selection/control, automatic RESULTS import, GitHub staging policy and Mermaid flow; Overview and Notifications separation; consistent waiting counts and full-width queue table.
- `R-1796444955291-1` remains the only running record for Help/GitHub Docs. `session_id`, `pid`, and prompt path are blank, so it is not evidence of a running Devin Session. Do not terminate/requeue it without resolving the stale queue record and confirming the repository mapping.
- Devin Sessions are not directly enumerated/controlled by this EXE. Main AI consumes shared `ready` tasks through the orchestration skill; ACP direct session E2E remains gated on explicit authorization (`results-3e0b8392d419`).
- Previous user task `results-350ed5e0e06e` / run `R-3a2855d66c45` completed: shared single-instance identity, DEV priority, and title badge.
- Previous run `R-8e648a1ca513` completed: Tauri RESULTS import and notification list/read flow.
- Human decisions: ACP live E2E (`results-3e0b8392d419`), Task Scheduler registration (`results-7f111e58eeca`), NSIS/signing (`results-825c612f5db6`), GitHub repo creation/mapping (`results-a3f88b631838`).
- Repo path for all queue records: `C:\devin\kasugai_devin`. No TCP listener is used.

## 2026-12-05 — Current handoff

- `cargo fmt --all -- --check`, `cargo test` (6), `cargo build --release`, Python tests (20), docs tests (8), `node --check src/app.js`, `git diff --check`, and all pre-commit security hooks passed.
- WebView2 UIA confirmed the repo selector, automatic RESULTS import, the source-note/state legend, waiting count `0` in the queue and `0件` in navigation, and a full-width 1646px table with the issue column widened to 610px.
- Shared queue `ready=4/running=1/needs_user=0/done=6`. The single running run has no session/PID/prompt evidence and remains unresolved; no process was stopped or GitHub/ACP API called.
- GitHub owner/repository mapping, external result reporting, and ACP E2E remain human decisions. The in-app GitHub Docs status must remain disconnected until those details are supplied.

## 次の課題

DEV/通常は Windows named mutex で単一起動し、DEV takeover を WebView2 UIA で検証済み。既存 Tauri は HTTP listener を持たない。確認待ちは詳細/通知/返信を展開でき、返信を共有 SQLite に保存してから再開可能。Devin Sessions の直接制御は未実装で、ACP E2E は明示承認待ち。課題一覧・状態・完了は各 repo の `.devin/RESULTS.md` が正本、共有 SQLite は scheduler projection と実行履歴。再開時は `AGENTS.md` と `.devin/skills/kasugai-orchestrator/SKILL.md`、対象 repo の `AGENTS.md` / `.devin/RESULTS.md` を読む。
