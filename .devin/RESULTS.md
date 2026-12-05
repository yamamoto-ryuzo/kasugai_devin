# RESULTS — 修正課題の引き継ぎ

最終更新: 2026-12-05 / 更新者: KASUGAI Devin Tauri 移行・検証セッション

## 未完了の課題
- [ ] Tauri UI と ACP 実行を接続し、実 Devin session で承認・完了・needs_user・切断復帰を E2E 検証する
  - 状況: 未着手
  - メモ: Rust + Tauri EXE と Python CLI はできている。実 ACP 作業はアカウント認証・ユーザー承認・実課題の作業影響を伴うため、このセッションでは実行していない。`docs/acp-integration.md` の手順から着手し、許可 UI は自動承認しない。
- [ ] watchdog の定期起動を Windows Task Scheduler に登録するか決める
  - 状況: 未着手
  - メモ: `scripts/watchdog.cmd` と `watch-loop` は実装済み。ログオン時の常駐登録はユーザー環境へ永続的な自動起動設定を加えるため未実施。明示承認後に低頻度・監視専用で登録する。
- [ ] Tauri UI から RESULTS/GitHub import と通知一覧を操作できるようにする
  - 状況: 未着手
  - メモ: 現行 Tauri UI は共有 SQLite の一覧・追加・claim・needs_user・完了記録まで。取込、監視、通知 Markdown 生成は Python CLI を使用する。
- [ ] NSIS インストーラーと署名付き配布物を整備する
  - 状況: 未着手
  - メモ: Rust release EXE はビルド済み。Tauri `bundle.active` は false。インストーラー配布は未依頼/未検証であり、WebView2 Runtime の配布方針・署名も決めていない。

## 完了した課題
- [x] Rust + Tauri v2 + Cargo + WebView2 の Windows アプリ本体を追加 — 検証: `cargo test` 3件成功、`cargo build --release` 成功、実 EXE 起動・WM_CLOSE 正常終了を確認 (2026-12-05)
- [x] Tauri と Python CLI の SQLite schema / state directory を共有 — 検証: Rust schema compatibility test、claim/run 記録 test、Python CLI round-trip test 成功 (2026-12-05)
- [x] 終了時のポート残留を防ぐ設計を確定 — 検証: 起動中 `netstat` で Tauri PID の TCP LISTENING なし、WM_CLOSE 後も process/port 残留なし。Tauri は HTTP listener を開かない (2026-12-05)
- [x] Deterministic queue、RESULTS/GitHub 取込、watchdog、ACP stdio CLI adapter を実装 — 検証: Python unit/CLI test 10件成功 (2026-12-05)
- [x] 既存 `run-next-task` / `run-all-tasks` / `verify-completion` をプロジェクト skill に統合し、Canvas docs 形式の HTML マニュアルを作成 — 検証: docs 12ページの相対リンク・nav リンク検査成功 (2026-12-05)
- [x] 白背景、薄い青のアクセント、最小12px文字を skill と自動テストへ反映 — 検証: CSS minimum-font test 成功、Browser preview で desktop layout 確認 (2026-12-05)
- [x] Security hooks を設定 — 検証: pre-commit の detect-private-key / detect-secrets / bandit / cargo-audit が成功 (2026-12-05)
- [x] リポジトリ名を `kasugai_devin` に確定し、ローカル Git を初期化 — 検証: `git status` で作業ツリーを確認 (2026-12-05)
