---
name: capture-task
description: ユーザーの新規課題を KASUGAI Devin queue に登録し、検証派生課題より先に処理されるようにする
triggers:
  - user
---

# capture-task

1. ユーザーが入力した要求を明確なタイトル、対象 repo、完了条件、検証方法へ整理。
2. ユーザー入力は `origin=user` として追加し、検証派生課題より優先させる。
3. 緊急を明示された場合のみ `--urgent` を付ける。
4. 対象 repo が曖昧なら安全な範囲で特定し、どうしても特定不能なら `inbox` に保存して確認を頼む。
5. `python -m task_queue add ... --repo <path> --description ... --acceptance ... --verification ...` を使う。通常の新規依頼は既定で ready。
6. `python -m task_queue handoff --reason new-user-task` を実行し、新しい優先候補を反映。
7. 直ちに解決の依頼があれば `kasugai-orchestrator` / `run-next-task` へ進む。
