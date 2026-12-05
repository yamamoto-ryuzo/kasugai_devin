# RESULTS — 修正課題の引き継ぎ

最終更新: 2026-12-05 / 更新者: KASUGAI Devin Tauri 移行・検証セッション

## 未完了の課題
- [ ] [origin:verification] [severity:major] Tauri UI と ACP 実行を接続し、実 Devin session で承認・完了・needs_user・切断復帰を E2E 検証する
  - 状況: needs_user
  - メモ: Rust + Tauri EXE と Python CLI はできている。実 ACP 作業はアカウント認証・ユーザー承認・実課題の作業影響を伴うため、このセッションでは実行していない。`docs/acp-integration.md` の手順から着手し、許可 UI は自動承認しない。
- [ ] [origin:verification] [severity:major] watchdog の定期起動を Windows Task Scheduler に登録するか決める
  - 状況: needs_user
  - メモ: `scripts/watchdog.cmd` と `watch-loop` は実装済み。ログオン時の常駐登録はユーザー環境へ永続的な自動起動設定を加えるため未実施。明示承認後に低頻度・監視専用で登録する。
- [ ] [origin:verification] [severity:major] NSIS インストーラーと署名付き配布物を整備する
  - 状況: needs_user
  - メモ: Rust release EXE はビルド済み。Tauri `bundle.active` は false。インストーラー配布は未依頼/未検証であり、WebView2 Runtime の配布方針・署名も決めていない。
- [ ] [origin:verification] [severity:major] Tauri UI に GitHub Issue 同期を追加する
  - 状況: needs_user
  - メモ: Python CLI の `sync-github` は `gh` CLI と `devin-ready` ラベルで同期済み。`git remote -v` は空で、認証済み `yamamoto-ryuzo` の `gh repo list` にも `kasugai_devin` はない。GitHub repo の作成/指定と、Tauri の認証・repo mapping をユーザーが決めるまで保留。既存のローカル変更は commit `d8053e0` 済みだが、この repo の GitHub Issue は未作成。

## 完了した課題
- [x] Rust + Tauri v2 + Cargo + WebView2 の Windows アプリ本体を追加 — 検証: `cargo test` 3件成功、`cargo build --release` 成功、実 EXE 起動・WM_CLOSE 正常終了を確認 (2026-12-05)
- [x] Tauri と Python CLI の SQLite schema / state directory を共有 — 検証: Rust schema compatibility test、claim/run 記録 test、Python CLI round-trip test 成功 (2026-12-05)
- [x] 終了時のポート残留を防ぐ設計を確定 — 検証: 起動中 `netstat` で Tauri PID の TCP LISTENING なし、WM_CLOSE 後も process/port 残留なし。Tauri は HTTP listener を開かない (2026-12-05)
- [x] Deterministic queue、RESULTS/GitHub 取込、watchdog、ACP stdio CLI adapter を実装 — 検証: Python unit/CLI test 12件成功 (2026-12-05)
- [x] 既存 `run-next-task` / `run-all-tasks` / `verify-completion` をプロジェクト skill に統合し、Canvas docs 形式の HTML マニュアルを作成 — 検証: docs 12ページの相対リンク・nav リンク検査成功 (2026-12-05)
- [x] 白背景、薄い青のアクセント、最小12px文字を skill と自動テストへ反映 — 検証: CSS minimum-font test 成功、Browser preview で desktop layout 確認 (2026-12-05)
- [x] Security hooks を設定 — 検証: pre-commit の detect-private-key / detect-secrets / bandit / cargo-audit が成功 (2026-12-05)
- [x] RESULTS 再取込時に needs_user / deferred 状態を保持 — 検証: CLI import 回帰テストで既存状態と user_note の維持を確認 (2026-12-05)
- [x] 課題登録ダイアログが非同期保存後に閉じない問題を修正 — 検証: `event.currentTarget` を await 前に保存し、WebView2 UI Automation で追加→claim→完了フローを確認 (2026-12-05)
- [x] Tauri UI を安定した id のフォーム/操作に統一し、JavaScript prompt を HTML dialog に置換 — 検証: UI DOM test と WebView2 UI Automation 成功 (2026-12-05)
- [x] Tauri UI に RESULTS import と通知一覧/既読操作を追加 — 検証: Rust parser/upsert test、WebView2 UIA import→needs_user→既読 round-trip、release build 成功 (2026-12-05)
- [x] DEV/通常版を同一 mutex で単一起動にし、DEV 優先 takeover と赤い DEV badge を追加 — 検証: WebView2 UIA normal→DEV切替、DEV中の通常起動拒否、marker/process cleanup、TCP listenerなし (2026-12-05)
- [x] 会話全体の完了確認を実施 — ユーザー指示の実装項目は完了・検証済み。queue に ready/running はなく、4件の needs_user は認証・永続設定・配布方針・GitHub repo 指定の人手判断待ちとして維持 (<2026-12-05>)
- [x] メイン画面を左サイドバーとタブで整理し、「確認待ち」を通知/判断待ち課題に分割 — 検証: WebView2 UIA で4画面切替、Python 15件、pre-commit、docs検査成功 (<2026-12-05>)
- [x] リポジトリ名を `kasugai_devin` に確定し、ローカル Git を初期化 — 検証: `git status` で作業ツリーを確認 (2026-12-05)
