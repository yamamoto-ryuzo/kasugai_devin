# KASUGAI Devin

課題を集約・優先順位付けし、**メイン AI の課題解決スキルが1件ずつ継続処理する**ためのオーケストレーション基盤です。

**ドキュメント (GitHub Pages): https://yamamoto-ryuzo.github.io/kasugai_devin/**

## システムの基本

1. **メイン AI + スキルが主役**: `run-next-task` / `run-all-tasks` が課題を実装・検証する。課題ごとに独立した作業コンテキストを使う。
2. **補助 EXE は Rust + Tauri v2**: Cargo が Windows EXE をビルドし、WebView2 の画面から各 repo の `.devin/RESULTS.md` を操作する。課題データは RESULTS が唯一の正本で、SQLite はプロセス内だけの一時projection。
3. **ACP は必要時のみ**: 補助 EXE が Devin を常時起動する設計にはしない。人が「直接 ACP で実行」を選んだ時だけ接続する。標準運用はメイン AI のセッションで処理する。
4. **コンテキスト超過対策**: 各 repo の RESULTS から `ORCHESTRATION_STATE.md` を生成する。新セッションはそれと対象 skill を読み、途中課題を再開できる。
5. **人の判断はキューから一時退避**: 課題を `needs_user` に移し、質問を通知ファイルへ出し、後続課題の処理を続ける。

## 優先順位

- ユーザーが新規入力した通常課題を、検証から派生した課題より先にする。
- ユーザーが `--urgent` 指定した課題をユーザー課題群の先頭にする。
- 検証派生課題は `blocker > critical > major > minor > none`。
- 同じ順位帯では数値 `priority` の小さいもの、作成日時の古いものを先にする。
- `needs_user` / `blocked` / `deferred` / `inbox` は実行候補にしない。
- 依存課題がすべて `done` になるまで後続課題を実行しない。

## クイックスタート

EXE 開発環境: Rust stable / Cargo、Windows WebView2 Runtime。補助 CLI を使う場合は Python 3.11+。ACP 接続を使う場合は Devin for Terminal の `devin.exe` も必要です。

```powershell
cd C:\devin\kasugai_devin
cd src-tauri
cargo run
# 配布可能な単体 EXE をビルド
cargo build --release
cd ..
# CLI/既存スキル用
python -m task_queue init-config C:\devin\.devin\kasugai-devin.config.json
python -m task_queue add "課題名" --repo C:\devin\kasugai_canvas --description "詳細" --ready
python -m task_queue status
python -m task_queue next
python -m task_queue claim-next
```

`claim-next` は1件を排他的に確保し、`prompt.md` と実行状態を生成します。メイン AI は既存の `run-next-task` スキルで作業し、完了後に次のように記録します。

```powershell
python -m task_queue heartbeat --run-id R-...
python -m task_queue finish-run R-... --status completed --summary "実装・検証完了"
```

失敗時は `--status failed --retry` (再試行を許す場合)、判断待ちは `--status needs_user --note "選択肢と確認事項"`。質問は `USER_NOTIFICATIONS.md` に集約され、課題は自動選択から外れます。

## RESULTS.md / GitHub 連携

- 各 repo の `.devin/RESULTS.md` が課題・状態・会話・通知・run履歴・完了の唯一の管理データSSOT。EXE は複数 repo の RESULTS を集約します。
- `python -m task_queue import-results PATH --repo REPO` は RESULTS を読み直してプロセス内projectionを再構成します。課題追加・状態変更・完了・会話・通知は RESULTS に書き戻され、queue.sqlite3 は作成・参照しません。
- GitHub Issue は `devin-ready` ラベル付きだけを候補として取り込みます。人の承認なく Issue を勝手に実行しない設計です。
- Issue ラベル `severity:blocker|critical|major|minor` と `priority:high|low|urgent` を使えます。
- 完了した GitHub Issue の結果のみを `python -m task_queue report-github-result TASK-ID` でコメントします。Issue close/label変更はしません。

## 監視

`watch` は1回の監視パスを実行し、ハートビートが `heartbeatTimeoutSec` を超えた run を stalled と判定します。途中で止まった課題を再試行可能なら `ready` に戻し、上限到達なら `blocked` にします。その後、引き継ぎ MD と通知 MD を更新します。

```powershell
python -m task_queue watch
python -m task_queue watch-loop --interval 60
```

`watch-loop` はタスク実行を開始しない監視専用です。Windows タスクスケジューラから `scripts\watchdog.cmd` を起動する運用ができます。人が停止した作業を watchdog が強制終了したり、Git 操作をしたりはしません。

## Tauri / WebView2 / ポート

メイン UI は `src-tauri/` の Rust + Tauri v2、画面描画は Windows WebView2 です。Tauri IPC から Rust コマンドを呼び、登録した各 repo の RESULTS を読み書きします。SQLite は起動中だけの一時projectionで、`KASUGAI_DEVIN_STATE_DIR` (既定 `C:\devin\.devin\task-queue`) には repo registry / handoff / run logs を保存します。GitHub Issue 同期は既存 Python CLI の明示コマンドを使います。

DEV 起動は `cargo run` または `KASUGAI_DEVIN_MODE=dev` で判定し、タイトル横に赤い `DEV` badge を表示します。DEV / 通常版は同一 Windows named mutex で単一起動です。通常版の起動中に DEV を起動すると通常版を正常終了して DEV が引き継ぎ、DEV 起動中に通常版を起動しても DEV は置き換わりません。Tauri は TCP listener を持たず、repo RESULTS が両モードで共有されます。

アプリは HTTP サーバーを起動せず、TCP 待受ポートを持ちません。Tauri の内蔵 WebView2 IPC を使うため、終了時に解放するポート自体がありません。将来追加する ACP/補助プロセスは EXE が起動した子だけを終了時に停止します。**ポート番号から無関係な他アプリを強制終了することはしません。**

`cargo build --release` は Rust EXE を生成します。NSIS インストーラー・自動更新バンドル・アイコンの最終デザインは別途配布工程です。旧 Tkinter GUI は試作であり、通常利用には Tauri UI を使います。

## ドキュメント

- [ユーザーマニュアル (GitHub Pages)](https://yamamoto-ryuzo.github.io/kasugai_devin/) — `master` ブランチの `docs/` から自動公開。Canvas と同じく用途別の「使い方」と「技術資料」を nav から参照
- [ユーザーマニュアル (HTML)](docs/index.html) — ローカル参照用
- [全体設計と運用モデル](docs/architecture.md)
- [キュー・優先順位・状態遷移](docs/queue-policy.md)
- [既存スキル統合と処理方法](docs/skills-integration.md)
- [コンテキスト引き継ぎ・監視](docs/handoff-and-watchdog.md)
- [ACP 連携](docs/acp-integration.md)
- [設定](docs/configuration.md)

## 現在の実装範囲

本リポジトリは Rust/Tauri v2/WebView2 EXE、Python CLI・ACP v1 stdio アダプター、RESULTS SSOT、Markdown handoff、stale-run watchdog、Canvas docs 形式の HTML マニュアルを備えます。SQLite task table は永続化せず、Tauri はポートを開かず、終了時に管理対象子プロセスの cleanup を実行します。ACP の Tauri UI 接続、実 session E2E、Windows Task Scheduler の自動登録、署名付きインストーラーは未検証/未実装です。標準運用はメイン AI の課題解決スキルです。
