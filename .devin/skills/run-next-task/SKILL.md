---
name: run-next-task
description: KASUGAI Devin queue の最優先未完了課題を1件だけ、1課題専用 worker sessionで解決する
triggers:
  - user
---

# run-next-task (KASUGAI Devin 統合版)

最優先の実行可能課題を1件だけ、独立した1課題専用 worker sessionで処理する。

1. `stateDir/ORCHESTRATION_STATE.md` と対象 repo の `AGENTS.md` / `.devin/RESULTS.md` を読む。
2. `python -m task_queue watch`、`python -m task_queue status` で stale run / 重複着手の有無を確認する。
3. `python -m task_queue next` で次候補の `root_task_id` を確認し、`python -m task_queue claim-next --parent-task-id <root_task_id> --launch-worker` を実行する。親課題 scope 内の次の1件だけを claim して専用 Devin worker session を起動し、`run_id`、`task`、`prompt`、`worker_binding` を記録する。
4. `worker_binding=bound` を確認する。`unverified` が続く場合は hook 設定と heartbeat を確認し、二重起動しない。`launch-failed` の場合は理由を RESULTS/run に記録する。
5. worker session はプロンプト内の1課題だけを処理し、result ファイルと対象 repo の `.devin/RESULTS.md` を更新して自分で `finish-run` する。親セッションは実作業を抱え込まず、queue 管理と監視に専念する。
6. worker が `needs_user` で停止した場合は、ユーザー返信後に `python -m task_queue resume-task <task_id>` で再開する。別セッションで再開する場合は `resume-task <task_id> --launch-worker` を使う。
7. 結果は result ファイル、RESULTS、変更差分、軽量テストで確認する。worker が完了で閉じる前に `completion-check <run_id>` が `ok` で、result JSON の `verification` に実行した検証コマンドと結果が入っていることを確認する。
8. rate limit / 利用上限なら待機指示を error に残し、待機時間 + `rateLimitBufferSec` の `defer_until` まで再開を延期する。期限後は通常の queue 順で再開する。
9. 派生課題は `add ... --parent-task-id <ルート親課題>` で同じ親課題 scope の子として登録する。親は自身と全子課題が完了するまで done にならず、子が残る間は `deferred` で待機する。`lineage <task_id>` で確認する。
10. 完了した課題は queue が `.devin/RESULTS.archive.md` へ、課題名・状態・主な修正・検証・日付・関連ファイルを表形式で簡素化して記録する。`.devin/RESULTS.md` が未完了課題中心の最小完了表示になっていることを確認する。
11. 1件で停止する。親セッションのコンテキストが不足してきた場合は、run を閉じてから `python -m task_queue handoff --reason context-rotation` で状態を保存し、新しい親セッションで再開する。

GitHub 対応課題の完了後は config の repo mapping が一致するときだけ `report-github-result <task_id>` を実行する。このコマンドは詳細な完了報告コメント投稿と、詳細な close コメント付きの Issue close を冪等に行う。push は明示許可がない限りしない。
