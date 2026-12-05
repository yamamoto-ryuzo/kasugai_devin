# RESULTS — 修正課題の引き継ぎ

最終更新: 2026-12-05 / 更新者: KASUGAI Devin Tauri 移行・検証セッション

## 未完了の課題
- [ ] [origin:verification] [severity:major] commit `863f55d` の更新後にWebView2でRESULTS集約・更新・状態書戻しを操作確認する
  - 状況: needs_user
  - メモ: Rust 7件、Python/docs 22件、Release build、JS syntax、security hooksは成功。既存DEVアプリ PID 7432 (`src-tauri/target/debug/kasugai-devin.exe`, 起動 2026-12-05 13:56:49) が稼働中で、今回の更新を再起動後に読み込む保証がない。ユーザー稼働中のEXEを停止/置換せずUIAは保留した。停止・再起動の許可後に repo 全件取込、手動更新、追加/状態変更/RESULTS書戻しを操作確認する。
- [ ] [origin:user] [severity:none] [priority:-100] Tauri にヘルプ画面を追加し、GitHub Docs と接続して表示する
  - 状況: running
  - メモ: ヘルプ画面自体は実装済み (下の完了記録参照)。関連run `R-1796444955291-1` が共有 DB で running のままですが session_id / pid / prompt_path は空で、Devin Session 実行を確認できません。owner/repo 指定も未回答です。課題実装ではなく、キューrun所有権とGitHub Docs接続先の判断が残っています。停止・再投入しないこと。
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
- [x] 各repoのRESULTS.mdを課題台帳の正本にし、EXEで一元管理しつつ既存スキル実行へ同期する — 検証: Rust 7件、Python/docs 22件、`node --check src/app.js`、Release build、pre-commit security hooks成功。GitHub結果報告はmockで冪等性を確認し、実APIはmapping未確定のため呼び出さず。実行中の既存DEVアプリはユーザー稼働を尊重して停止/再起動せず、WebView2再確認は未実施 (2026-12-05)
- [x] リポジトリ単位の処理許可/RESULTS自動取込、GitHub IssueのRESULTS経由、Mermaidフロー、全幅一覧を追加 — 検証: Rust 6件、Python 20件、docs 8件、pre-commit成功。WebView2 UIAでrepo selector/自動取込/全幅テーブルを確認。GitHub外部送信はowner/repo未指定のため未実施
- [x] 概要を通知と分離し、判断待ち数を一覧/ナビ同一スナップショットで表示 — 検証: WebView2 UIAでqueue `0 回答待ち` とナビ `0件` を確認。RESULTS原文メモと現在state、状態変更ボタンをUIで区別し、並行refreshの古い描画を抑止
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
- [x] 旧セッション時点の完了確認を実施 — 当時の queue snapshot のみを記録。現在の共有 queue に `R-1796444955291-1` が残るため「ready/runningなし」とは扱わない。現在の曖昧runと人手判断は上記未完了項目に維持 (2026-12-05)
- [x] メイン画面を左サイドバーとタブで整理し、「確認待ち」を通知/判断待ち課題に分割 — 検証: WebView2 UIA で4画面切替、Python 15件、pre-commit、docs検査成功 (<2026-12-05>)
- [x] Tauri に基本操作の「ヘルプ」画面を追加 — 検証: WebView2 UIA でヘルプ本文と GitHub Docs 未接続状態の表示を確認。GitHub repository 未指定のため外部 DOCS 接続は needs_user (<2026-12-05>)
- [x] 判断待ち課題の経緯を展開表示し、チャット返信・返信後の再開を追加 — 検証: temporary SQLite DB の WebView2 UIA で詳細/メモ/通知、追記返信、再開を確認。Rust 6件・Python/docs 16件、security hooks 成功 (<2026-12-05>)
- [x] リポジトリ名を `kasugai_devin` に確定し、ローカル Git を初期化 — 検証: `git status` で作業ツリーを確認 (2026-12-05)
- [x] 会話全体の主要指示を照合 — ユーザー/検証課題の優先順と逐次低負荷処理、既存skillを実行主体にすること、EXEによるrepo単位の一元管理、停止/コンテキストoverflowのhandoff、判断待ち通知と独立課題の継続、Tauri/DEV単一起動と画面・表示ルール、RESULTS自動取込、GitHubのRESULTS経由/完了結果のみ報告、MermaidとHTMLマニュアルを各完了記録・上記未完了課題と照合。テスト/Release build/security hooks成功。WebView2再操作のみ稼働中EXEの停止許可待ち (2026-12-05)
