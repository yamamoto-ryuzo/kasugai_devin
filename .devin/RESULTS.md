# RESULTS — 修正課題の引き継ぎ

最終更新: 2026-12-05 / 更新者: KASUGAI Devin RESULTS SSOT 移行セッション

## 未完了の課題
- [ ] [origin:user] [severity:none] [priority:-100] Tauri にヘルプ画面を追加し、GitHub Docs と接続して表示する
  - 状況: needs_user
  - ユーザー確認: UIは実装済み。GitHub Docsの参照先owner/repoが未指定のため、接続先の指定待ち。旧queue.sqlite3内の曖昧run記録は現在の状態として扱わない。
- [ ] [origin:verification] [severity:major] Tauri UI と ACP 実行を接続し、実 Devin session で承認・完了・needs_user・切断復帰を E2E 検証する
  - 状況: ready
  - メモ: Rust + Tauri EXE と Python CLI はできているが、EXE は Devin Sessions 一覧/既存チャットを直接制御しない。メイン AI が skill で共有キューを取得する方式。実 ACP 作業は認証・承認・実課題の作業影響を伴うため未実施。ユーザーが直接 ACP 制御を希望する場合は明示承認後に `docs/acp-integration.md` から実セッション E2E を行い、許可 UI は自動承認しない。
- [ ] [origin:verification] [severity:major] watchdog の定期起動を Windows Task Scheduler に登録するか決める
  - 状況: ready
  - メモ: `scripts/watchdog.cmd` と `watch-loop` は実装済み。ログオン時の常駐登録はユーザー環境へ永続的な自動起動設定を加えるため未実施。明示承認後に低頻度・監視専用で登録する。
- [ ] [origin:verification] [severity:major] NSIS インストーラーと署名付き配布物を整備する
  - 状況: ready
  - メモ: 共有 DB で ready に変更されていますが、インストーラー方式・署名方針は未決です。実行前に要件を確認してください。
- [ ] [origin:verification] [severity:major] Tauri UI に GitHub Issue 同期を追加する
  - 状況: ready
  - メモ: `sync-github` のRESULTS stagingと、mapping一致時に結果コメントのみを送る `report-github-result` は実装済み。残りはGUIからのIssue staging/owner-repo mappingと実API確認。`git remote -v` は空で対象 mapping が未指定のため、外部APIは呼び出さない。

## 完了した課題
- [x] 各repoのRESULTS.mdを課題・状態・会話・通知・run履歴・完了の唯一のSSOTに統一 — 検証: PythonとRust/Tauriは起動時にRESULTSを読込み、変更を同じファイルへ書戻す。queue.sqlite3を使わず、process-local DBはRESULTSから再構成する。Python 23件/Rust 8件、Release build、node check、docs link/font検査、pre-commit成功 (2026-12-05)
- [x] RESULTS SSOT移行後のWebView2 UIAを実行 — 検証: isolated repoのneeds_user課題を読込み、会話と通知を表示、返信をDevin管理JSONへ追記し、再開でready/既読をRESULTSへ保存。アプリ正常終了、registry以外の永続状態/queue.sqlite3なし (2026-12-05)
- [x] リポジトリ単位の処理許可/RESULTS自動取込、GitHub IssueのRESULTS経由、Mermaidフロー、全幅一覧を追加 — 検証: Rust 6件、Python 20件、docs 8件、pre-commit成功。WebView2 UIAでrepo selector/自動取込/全幅テーブルを確認。GitHub外部送信はowner/repo未指定のため未実施
- [x] 概要を通知と分離し、判断待ち数を一覧/ナビ同一スナップショットで表示 — 検証: WebView2 UIAでqueue `0 回答待ち` とナビ `0件` を確認。RESULTS原文メモと現在state、状態変更ボタンをUIで区別し、並行refreshの古い描画を抑止
- [x] Rust + Tauri v2 + Cargo + WebView2 の Windows アプリ本体を追加 — 検証: `cargo test` 3件成功、`cargo build --release` 成功、実 EXE 起動・WM_CLOSE 正常終了を確認 (2026-12-05)
- [x] Rust/Tauri と Python CLI の一時projectionをRESULTSから再構成する — 検証: Rustのmetadata round-trip testとPython CLI claim/heartbeat/finish test、queue.sqlite3非生成テスト成功 (2026-12-05)
- [x] 終了時のポート残留を防ぐ設計を確定 — 検証: 起動中 `netstat` で Tauri PID の TCP LISTENING なし、WM_CLOSE 後も process/port 残留なし。Tauri は HTTP listener を開かない (2026-12-05)
- [x] Deterministic queue、RESULTS/GitHub 取込、watchdog、ACP stdio CLI adapter を実装 — 検証: Python unit/CLI test 12件成功 (2026-12-05)
- [x] 既存 `run-next-task` / `run-all-tasks` / `verify-completion` をプロジェクト skill に統合し、Canvas docs 形式の HTML マニュアルを作成 — 検証: docs 12ページの相対リンク・nav リンク検査成功 (2026-12-05)
- [x] 白背景、薄い青のアクセント、最小12px文字を skill と自動テストへ反映 — 検証: CSS minimum-font test 成功、Browser preview で desktop layout 確認 (2026-12-05)
- [x] Security hooks を設定 — 検証: pre-commit の detect-private-key / detect-secrets / bandit / cargo-audit が成功 (2026-12-05)
- [x] RESULTS再取込時に台帳の状態を常に正として同期 — 検証: Python/Rustで外部状態変更を再取込し、メモリprojectionを更新する回帰テスト成功 (2026-12-05)
- [x] 課題登録ダイアログが非同期保存後に閉じない問題を修正 — 検証: `event.currentTarget` を await 前に保存し、WebView2 UI Automation で追加→claim→完了フローを確認 (2026-12-05)
- [x] Tauri UI を安定した id のフォーム/操作に統一し、JavaScript prompt を HTML dialog に置換 — 検証: UI DOM test と WebView2 UI Automation 成功 (2026-12-05)
- [x] Tauri UI に RESULTS import と通知一覧/既読操作を追加 — 検証: Rust parser/upsert test、WebView2 UIA import→needs_user→既読 round-trip、release build 成功 (2026-12-05)
- [x] DEV/通常版を同一 mutex で単一起動にし、DEV 優先 takeover と赤い DEV badge を追加 — 検証: WebView2 UIA normal→DEV切替、DEV中の通常起動拒否、marker/process cleanup、TCP listenerなし (2026-12-05)
- [x] 旧セッション時点の完了確認を実施 — 永続queueのsnapshotは履歴扱いにし、現行状態は各repo RESULTSから判定する (2026-12-05)
- [x] メイン画面を左サイドバーとタブで整理し、「確認待ち」を通知/判断待ち課題に分割 — 検証: WebView2 UIA で4画面切替、Python 15件、pre-commit、docs検査成功 (<2026-12-05>)
- [x] Tauri に基本操作の「ヘルプ」画面を追加 — 検証: WebView2 UIA でヘルプ本文と GitHub Docs 未接続状態の表示を確認。GitHub repository 未指定のため外部 DOCS 接続は needs_user (<2026-12-05>)
- [x] 判断待ち課題の経緯を展開表示し、チャット返信・返信後の再開を追加 — 検証: temporary SQLite DB の WebView2 UIA で詳細/メモ/通知、追記返信、再開を確認。Rust 6件・Python/docs 16件、security hooks 成功 (<2026-12-05>)
- [x] リポジトリ名を `kasugai_devin` に確定し、ローカル Git を初期化 — 検証: `git status` で作業ツリーを確認 (2026-12-05)
- [x] 会話全体の主要指示を照合 — RESULTS SSOTへの統一、既存skillを実行主体にすること、EXEのrepo集約、状態/会話/通知の書戻し、GitHubの補助連携、優先順/逐次実行、handoff、docs整備と検証を各課題に反映。テスト/Release build/security hooks/WebView2 UIA成功 (2026-12-05)
