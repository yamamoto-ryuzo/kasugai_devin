---
name: capture-task
description: ユーザーの新規課題を KASUGAI Devin queue に登録し、検証派生課題より先に処理されるようにする
triggers:
  - user
---

# capture-task

1. ユーザーが入力した要求を明確なタイトル、対象 repo、完了条件、検証方法へ整理。
2. 対象 repo の `.devin/RESULTS.md` に `origin=user` の未完了項目として先に記録する。これが課題台帳の正本。
3. 緊急を明示された場合のみ `--urgent` を付ける。
4. 対象 repo が曖昧なら安全な範囲で特定し、どうしても特定不能なら `inbox` に保存して確認を頼む。
5. `python -m task_queue add ... --repo <path> --description ... --acceptance ... --verification ...` は対象 RESULTS を直接更新する。SQLite が有効な場合も起動中だけの再構成可能な一時projectionで、課題状態は永続化しない。
6. `python -m task_queue import-results <repo>/.devin/RESULTS.md --repo <path>` と `handoff --reason new-user-task` で projection/handoff を更新する。
7. 直ちに解決の依頼があれば `kasugai-orchestrator` / `run-next-task` へ進む。
