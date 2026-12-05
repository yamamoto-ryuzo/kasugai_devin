# KASUGAI Devin — 現在の引き継ぎ

更新: 2026-12-05

## 最新状態 (2026-12-05)

- コード/マニュアル変更は commit `17e880a` (`fix: make RESULTS the sole task source of truth`) に記録済み。
- 完了確認として Rust 8件、Python/docs 23件、release build、JS syntax、pre-commit security hooks を再実行し成功。
- DEV debug EXE は PID `26608` で稼働中。UIAで赤いDEV badgeを確認。ユーザーの「開発版を起動」依頼を維持するため停止しない。
- 既定 state directory に `repositories.json` がなく、現在の開発画面は未登録repoの状態。必要なrepoはGUIの「リポジトリ追加」から登録する。
- RESULTSの未完了は人の判断待ちとして記録: GitHub owner/repo mapping、ACP実session E2E承認、Task Scheduler登録可否、installer/signing方針。

## このリポジトリの目的

ユーザー課題を検証派生課題より先にし、検証課題は重大度順に処理する低負荷オーケストレーションを提供する。実装/検証の主役は main AI と既存の課題解決 skills。各 repo の `.devin/RESULTS.md` が課題・状態・会話・通知・実行履歴・完了の唯一の管理データSSOT。補助 EXE は登録済み repo の RESULTS を一画面へ集約する。

## RESULTS SSOT の実装 (2026-12-05)

- 課題登録: GitHub Issue / user input → 対象 repo の `.devin/RESULTS.md` に記録 → CLI/EXE が読み直す。GitHub は補助で、完了結果だけを報告する。
- 実行: main AI が既存 `kasugai-orchestrator` / `run-next-task` skill を使い、RESULTSから1件だけ選択して処理する。Tauri は Devin Session を直接制御しない。
- 状態/履歴: EXE/skill の状態・会話・通知・試行/run更新は対象 RESULTS の課題行と `Devin管理:` JSON に保存する。
- SQLite はプロセス内だけの一時projection。`queue.sqlite3` を作成・読込み・更新せず、終了時に破棄する。`repositories.json` はrepo登録/処理許可のみ、課題台帳ではない。
- Handoff / notification Markdown は RESULTS から生成する要約。状態判断で古い handoff や旧 queue file を正本にしない。
- 実装済み範囲: Python `TaskStore` は `:memory:` に変更し、RESULTSからtask/run/notifications/messagesを復元・書戻し。Rust/Tauriも in-memory DBとrepo registry JSONを使い、起動時にRESULTSを再構成、状態/会話/runtime履歴を同じ台帳へ保存する。
- 直近検証: Rust 8件、Python/docs 23件、Release build、`node --check src/app.js`、docs link/font scan、pre-commit security hooksが成功。isolated WebView2 UIAでRESULTS import→会話表示→返信→ready再開/通知既読を確認。終了後のstate dirにqueue.sqlite3なし。GitHub APIは呼び出していない。
- 作業の次段階: `.devin/RESULTS.md` の人の判断待ち（GitHub Docs owner/repo mapping、ACP E2E、Task Scheduler、署名/installer、GitHub Issue GUI）を継続。旧queue.sqlite3は参照・変更・削除しない。

## 次の操作

- `.devin/RESULTS.md` の先頭未完了課題を参照。WebView2 UIAは一時repo/state dirで完了し、テストアプリは正常終了済み。
- 旧 `queue.sqlite3` が存在していても読み書き・削除しない。過去の未確定 run は新しいRESULTS正本に存在しない限り、現在の実行状態として扱わない。

## 直近の構成

- Windows desktop app: `src-tauri/src/app.rs`, `src/index.html`, `src/app.js`, `src/app.css`
- Python CLI/ACP/watchdog: `task_queue/`
- `KASUGAI_DEVIN_STATE_DIR` (既定 `C:\devin\.devin\task-queue`): repo registry、handoff、notifications view、run logsのみ
- Tauri は HTTP/TCP server を起動しない。Tauri IPC で WebView2 と Rust を接続。
- `ExitRequested` / `Exit` で管理 child process cleanup を実行。現在 Tauri UI 自身は child/ACP を起動しない。無関係な port owner は kill しない。
- User manuals: `docs/index.html` → `docs/use/` と `docs/tech/`。白背景、薄青アクセント、最小12px。

## Legacy queue snapshot (historical only; not authoritative)

以下の値は先行永続SQLite実装時の記録で、今回のRESULTS SSOT移行後は現在状態として参照しない。

- ready: 4; running: 1; needs_user: 0; done: 6; blocked/deferred: 0; unread notifications: 0.
- Completed in this session: repo selection/control, automatic RESULTS import, GitHub staging policy and Mermaid flow; Overview and Notifications separation; consistent waiting counts and full-width queue table.
- `R-1796444955291-1` remains the only running record for Help/GitHub Docs. `session_id`, `pid`, and prompt path are blank, so it is not evidence of a running Devin Session. Do not terminate/requeue it without resolving the stale queue record and confirming the repository mapping.
- Devin Sessions are not directly enumerated/controlled by this EXE. Main AI consumes shared `ready` tasks through the orchestration skill; ACP direct session E2E remains gated on explicit authorization (`results-3e0b8392d419`).
- Previous user task `results-350ed5e0e06e` / run `R-3a2855d66c45` completed: shared single-instance identity, DEV priority, and title badge.
- Previous run `R-8e648a1ca513` completed: Tauri RESULTS import and notification list/read flow.
- Human decisions: ACP live E2E (`results-3e0b8392d419`), Task Scheduler registration (`results-7f111e58eeca`), NSIS/signing (`results-825c612f5db6`), GitHub repo creation/mapping (`results-a3f88b631838`).
- Repo path for all queue records: `C:\devin\kasugai_devin`. No TCP listener is used.

## 2026-12-05 — Historical handoff before strict SSOT

- これは先行永続SQLite実装時のhandoff記録。現在の状態や検証結果の正本ではない。
- WebView2 UIA confirmed the repo selector, automatic RESULTS import, the source-note/state legend, waiting count `0` in the queue and `0件` in navigation, and a full-width 1646px table with the issue column widened to 610px.
- Shared queue `ready=4/running=1/needs_user=0/done=6`. The single running run has no session/PID/prompt evidence and remains unresolved; no process was stopped or GitHub/ACP API called.
- GitHub owner/repository mapping, external result reporting, and ACP E2E remain human decisions. The in-app GitHub Docs status must remain disconnected until those details are supplied.

## 現在の次の課題

参照 `.devin/RESULTS.md` の先頭未完了課題。DEV/通常の単一起動、WebView2 UI、GitHub/ACPの判断待ちなどの過去記録は各RESULTS項目と照合する。課題の再開時は `AGENTS.md` と `.devin/skills/kasugai-orchestrator/SKILL.md`、対象repoの `AGENTS.md` / `.devin/RESULTS.md` を読む。旧SQLite snapshotから状態を復元しない。
