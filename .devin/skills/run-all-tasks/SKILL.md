---
name: run-all-tasks
description: KASUGAI Devin の実行候補を優先順位に従って1件ずつ解決する。needs_user と blocked は飛ばして他を継続
triggers:
  - user
---

# run-all-tasks (KASUGAI Devin 統合版)

`run-next-task` の統合手順を実行候補がなくなるまで逐次繰り返す。並列実行しない。

各 repo の `.devin/RESULTS.md` が課題・状態・完了・run履歴の唯一の正本。SQLiteは起動中だけの一時projectionで、queue.sqlite3は使用しない。Tauri/CLIからの登録や状態変更も対象RESULTSへ書き戻す。

1. セッション開始時に handoff MD、`watch`、`status` を確認。
2. 1課題を claim → 独立コンテキストへ依頼 → 実装/検証 → 親側 spot check → `finish-run` の順で処理。
3. `needs_user` は `USER_NOTIFICATIONS.md` に記録し、すぐ次の ready 課題へ進む。
4. `blocked` は同じ原因を再試行せず、次へ進む。
5. 同じ課題は `max_attempts` 上限の範囲で1回だけ再試行し、繰返し失敗を無限ループにしない。rate limit / 利用上限は待機時間+10分後の自動再開待ちとし、即時再試行しない。
6. 1件ごとに `ORCHESTRATION_STATE.md` と対象 repo の `.devin/RESULTS.md` を更新。
7. タスク間に `cooldownSec` 以上の休止を推奨。`maxTasksPerRun` に達したら handoff を保存し、そのバッチを終える。
8. 完了報告では成功件数、判断待ち件数、blocked 件数を分けて示す。
