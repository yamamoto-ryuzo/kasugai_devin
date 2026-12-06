# KASUGAI Devin 開発ルール

## 製品構成

- 正本は Python の `task_queue/` CLI と `.devin/skills/`。
- 課題状態の唯一の SSOT は各 repo の `.devin/RESULTS.md`。SQLite は process-local の再構成可能な projection に限り、queue.sqlite3 を作成・参照しない。
- `docs/index.html` がユーザーマニュアルの入口。`docs/nav.js` が章立ての正本。
- GUI/EXE/Tauri/ACP/親セッション自動ローテーション/Windows Task Scheduler 自動再開/配布インストーラーは現行の対象外。

## 全体フロー

1. `capture-task` がユーザー・GitHub・verification 由来課題を RESULTS へ登録する。
2. `kasugai-orchestrator` が状態確認と次の一手を決める。
3. `run-next-task` が `claim-next --parent-task-id <root> --launch-worker` で1課題1セッション worker を起動する。
4. worker は自分の run_id だけを heartbeat/更新し、完了前に `completion-check` を通して `finish-run` する。
5. `verify-completion` がユーザー指示・RESULTS/handoff/検証結果を照合する。
6. watchdog (`watch` / `watch-loop`) は heartbeat timeout の stale run を検出し、ready/blocked に戻す。自動再起動はしない。

## Queue invariants

- ユーザー課題は verification 課題より先。verification 課題は blocker > critical > major > minor。
- 最初の独立課題は親課題、派生課題は `--parent-task-id` で同じルート親の子課題にする。子から派生した課題も同じルート親へ平たく接続する。lineage は RESULTS の `親課題` / `ルート課題` 行と `Devin管理` JSON `_lineage` に round-trip 可能な形で保持する。
- 子課題はルート親課題の優先順位・作成順を引き継ぎ、同じ親課題 scope をまとめて選択する。`claim-next --parent-task-id <root>` は指定 scope 内だけから claim する。
- 親課題は自身と全子課題が完了するまで done にしない。親自身が先に完了した場合は `deferred` + `_waiting_for_children` で待ち、全子完了時に自動で done にする。
- needs_user / blocked / deferred / 未完了依存を次候補にしない。
- rate limit / 利用上限の待機指示がある課題は指定待機時間 + `rateLimitBufferSec`(既定600秒)の `defer_until` まで候補から外す。
- claim は単一プロセス内の一時 projection で原子的に行う。タスクは既定で逐次処理し、別プロセス間の状態同期は `.devin/RESULTS.md` を再読込して行う。
- 各 repo の `.devin/RESULTS.md` が課題・状態・会話・run/試行・通知・完了の唯一の管理データSSOT。`Devin管理:` 行はUI/skill間の機械可読メタデータであり、課題行と同じファイル内に保存する。
- GitHub は課題/結果の外部台帳。GitHub Issue は repo の RESULTS に記録してから共通キュー規則で処理し、GitHub へは完了結果だけを報告する。
- 1課題専用 worker run を completed にする前に `completion-check <run_id>` が `ok` であることを確認し、result JSON の `status=success`・`summary`・`verification` を必須にする。
- 完了課題は対象 repo の `.devin/RESULTS.archive.md` へ移し、課題名・状態・主な修正・検証・日付・関連ファイルを表形式で簡素化して記録する。`.devin/RESULTS.md` は未完了課題中心に保つ。
- GitHub Issue 対応課題の完了報告は詳細に行い、`report-github-result` の結果コメント後に `gh issue close` で Issue を close する。
- `repositories.json` は登録repoと処理許可のアプリ設定、`KASUGAI_DEVIN_STATE_DIR` は設定・handoff・ログの保存先であり、課題状態の正本にしない。

## Process lifecycle

- ローカル TCP/HTTP listener を開かない。
- 終了時には明示的に起動した管理対象 child process だけを停止する。
- ポート番号を調べて無関係な別アプリを kill しない。

## Docs / visual rules

- 使い方は `docs/use/N-N-名前.html`、内部仕様は `docs/tech/N-N-名前.html` に分ける。
- ページとナビゲーションの背景は白。メリハリの着色は薄い青系。文字は最小12px。
- docs のリンク検査・文字サイズ検査を `tests.test_docs` で通す。

## 検証

```powershell
python -m unittest discover -s tests -v
python -m pre_commit run --files ...
git diff --check
```

Python CLI/docs/skill変更には Python tests を追加または更新する。docs 変更は `tests.test_docs` でリンク・章立て・最小文字サイズを検証する。
