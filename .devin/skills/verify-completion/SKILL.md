---
name: verify-completion
description: 課題完了を検証し、対象 repo の RESULTS と KASUGAI Devin queue / handoff 状態を一致させる
triggers:
  - user
  - model
---

# verify-completion (KASUGAI Devin 統合版)

既存 `verify-completion` の必須チェックを維持し、キューとの状態同期を追加する。

1. 今回の依頼と実行中 task ID / `run_id` を確認。Devin lifecycle hook の `additionalContext` に実行中 `run_id` がある場合はそれを使い、todo に未完了があれば完了扱いにしない。
2. 実装・必要なテスト/ビルド/動作確認を実行し、失敗や未実施を明記。
3. 対象 repo の `.devin/RESULTS.md` を先に更新し、完了は `完了した課題` へ移動する。検証由来の新規課題は `[origin:verification] [severity:...]` を付け、再現方法/影響/検証手順を書く。
4. queue run があるなら RESULTS 反映後、成功は `finish-run --status completed`、ブロッカーは `failed`、人の判断待ちは `needs_user` として同じRESULTSへ記録する。SQLite projection は一時的な表示/選択用で、完了判定の正本にしない。running のまま応答を終えない。
5. 完了課題に GitHub Issue の対応情報がある場合は `python -m task_queue report-github-result <task_id>` で結果だけをコメントし、Issue は close/label 変更しない。
6. 追加した検証課題を `import-results` で queue に取り込み、優先順位を確認する。
7. `ORCHESTRATION_STATE.md` を更新し、handoff に残るべき課題と次の優先候補を確認。
8. 最終報告に検証結果、未完了/判断待ち、handoff MD と RESULTS の場所を記載。

## commit / push 前の running claim 確認(必須)

- commit や push を行う前に、対象 repo の `.devin/RESULTS.md` を読み `状況: running` の課題と `Devin管理` JSON 内 `"status":"running"` の run を確認する。
- run の `heartbeat_at` が新しく(目安: watchdog timeout 以内)、かつ自分のセッションの run でない場合、別セッションが作業中なので commit/push を保留し、その旨をユーザーへ報告する。他 worker の実装途中ファイルを巻き込んで push しない(過去に commit ed26acd で発生)。
- stale と判断できる場合だけ、run を interrupted へ整理してから commit する。判断できなければ commit しない。
- 自分の run の作業を commit する場合でも、無関係な未コミット変更(他課題の実装途中ファイル)をステージへ混ぜない。

確認待ちの課題を完了扱いにしたり、未検証の実装を成功として queue に記録しない。
