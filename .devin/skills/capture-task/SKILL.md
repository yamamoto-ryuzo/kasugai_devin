---
name: capture-task
description: ユーザーの新規課題を KASUGAI Devin queue に登録し、検証派生課題より先に処理されるようにする
triggers:
  - user
---

# capture-task

1. Devin lifecycle hook の `additionalContext` に `task_id` / `run_id` が既に出ている場合は、それを現在課題として採用し、同じ入力を二重登録しない。
2. hook が未設定・失敗した場合だけ、ユーザーが入力した要求を明確なタイトル、対象 repo、完了条件、検証方法へ整理して手動登録する。
3. 対象 repo の `.devin/RESULTS.md` に `origin=user` の未完了項目として先に記録する。これが課題台帳の正本。
4. 緊急を明示された場合のみ `--urgent` を付ける。
5. 対象 repo が曖昧なら安全な範囲で特定し、どうしても特定不能なら `inbox` に保存して確認を頼む。
6. `python -m task_queue add ... --repo <path> --description ... --acceptance ... --verification ...` は対象 RESULTS を直接更新する。SQLite が有効な場合も起動中だけの再構成可能な一時projectionで、課題状態は永続化しない。
7. 既存課題の完結に必要な派生課題・回帰は独立親課題にせず、`--parent-task-id <ルート親課題>` を付けて同じ親課題 scope の子課題として登録する。子から派生した課題も同じルート親へ接続する。既存課題の接続漏れは `attach-task` で修正する。
8. `python -m task_queue import-results <repo>/.devin/RESULTS.md --repo <path>` と `handoff --reason new-user-task` で projection/handoff を更新する。
9. Devin user config で hook が未設定なら `python -m task_queue install-user-hooks` を実行し、全 repo の次回入力から自動登録する。repo 単位でだけ有効化する場合は `python -m task_queue install-hooks <repo>` を使う。
10. 直ちに解決の依頼があれば `kasugai-orchestrator` / `run-next-task` へ進む。
