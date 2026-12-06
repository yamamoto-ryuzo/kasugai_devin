---
name: verify-completion
description: 課題完了を検証し、対象 repo の RESULTS と KASUGAI Devin queue / handoff 状態を一致させる
triggers:
  - user
  - model
---

# verify-completion (KASUGAI Devin 統合版)

既存 `verify-completion` の必須チェックを維持し、キューとの状態同期を追加する。

なお課題処理の運用として、個別課題の調査/実装/検証は `python -m task_queue claim-next --parent-task-id <root> --launch-worker` で起動する**1課題専用 Devin worker session**で実行し、親セッションは queue 管理・heartbeat/watch・handoff 更新に専念する(コンテキスト不足対策)。worker 起動に失敗した場合は失敗理由を run 記録/RESULTS に残し、親で継続する場合は heartbeat と途中経過を run result/RESULTS へこまめに書く。

親セッションのコンテキストが枯渇しそうな場合は、running のまま停止せず、課題境界で `finish-run` してから `python -m task_queue handoff --reason context-rotation` で状態を保存し、新しい親セッションで再開する。やむを得ず課題途中で止める場合は `finish-run <run_id> --status interrupted --retry --error "parent context rotation"` で ready に戻す。

1. 今回の依頼と実行中 task ID / `run_id` を確認。Devin lifecycle hook の `additionalContext` に実行中 `run_id` がある場合はそれを使い、todo に未完了があれば完了扱いにしない。
2. 実装・必要なテスト/ビルド/動作確認を実行し、失敗や未実施を明記。
3. 対象 repo の `.devin/RESULTS.md` を先に更新し、完了は `完了した課題` へ移動する。更新は対象課題ブロック内の最小差分とし、`- Devin管理:` 行(run 管理データ `_runs` / `_active_run_id`)は一字一句も変更・削除・再生成しない。ファイル全体の書き直しや他課題ブロックの巻き込み編集も禁止。検証由来の新規課題は `[origin:verification] [severity:...]` を付け、再現方法/影響/検証手順を書く。
4. queue run があるなら RESULTS 反映後、成功は `finish-run --status completed`、ブロッカーは `failed`、人の判断待ちは `needs_user` として同じRESULTSへ記録する。SQLite projection は一時的な表示/選択用で、完了判定の正本にしない。running のまま応答を終えない。1課題専用 worker run では、先に `python -m task_queue completion-check <run_id>` が `ok` であることを確認する。`finish-run --status completed` は result JSON の `status=success`・`summary`・`verification`(実行した検証コマンドと結果)を機械検査し、不足時は完了を拒否する。
5. **完了課題のアーカイブ整理(必須)**: 完了が確定した課題は、queue の RESULTS 同期により対象 repo の `.devin/RESULTS.archive.md` へ記録される。archive では詳細ログをそのまま増やさず、**課題名・状態・主な修正・検証内容・日付・関連ファイルを表形式で簡素化**されていることを確認する。`.devin/RESULTS.md` 側は未完了課題中心に保ち、完了済みエントリは必要最小限の `[x]` 行と機械メタデータだけに整理する。archive 行が欠けている場合は `import-results` で RESULTS から再同期して補完する。
6. **GitHub Issue 対応課題の完了報告(詳細+close)**: 完了課題に GitHub Issue の対応情報がある場合、archive 側の簡素化とは別に、GitHub への完了報告は**詳細に**行い Issue を **close** する:
   - `python -m task_queue report-github-result <task_id>` を実行する。このコマンドは結果コメントを投稿し、続けて詳細な close コメント付きで Issue を close する。コメントには完了要約だけでなく、主な修正内容・検証方法と結果・関連ファイル/コミットを詳細に含める(必要なら `--summary` 相当の内容を finish-run 時点で詳細に書いておく)。
   - 既に結果コメント済みでも Issue が open なら、同じコマンドが close だけを冪等に補完する。
   - GitHub 未接続・mapping 不一致の場合はローカル完了を維持し、外部報告待ちとして RESULTS に記録する。
7. 追加した検証課題は `add ... --parent-task-id <ルート親課題>` で現在の親課題 scope に子課題として登録し、`import-results` で queue に取り込んで優先順位を確認する。親課題の完了前に `lineage <task_id>` で未完了子課題が残っていないか確認する。子が残る親は done にせず、queue の自動完了判定(deferred → done)に任せる。
8. `ORCHESTRATION_STATE.md` を更新し、handoff に残るべき課題と次の優先候補を確認。
9. 最終報告に検証結果、未完了/判断待ち、handoff MD と RESULTS の場所を記載。

## commit / push 前の running claim 確認(必須)

- commit や push を行う前に、対象 repo の `.devin/RESULTS.md` を読み `状況: running` の課題と `Devin管理` JSON 内 `"status":"running"` の run を確認する。
- run の `heartbeat_at` が新しく(目安: watchdog timeout 以内)、かつ自分のセッションの run でない場合、別セッションが作業中なので commit/push を保留し、その旨をユーザーへ報告する。他 worker の実装途中ファイルを巻き込んで push しない(過去に commit ed26acd で発生)。
- stale と判断できる場合だけ、run を interrupted へ整理してから commit する。判断できなければ commit しない。
- 自分の run の作業を commit する場合でも、無関係な未コミット変更(他課題の実装途中ファイル)をステージへ混ぜない。

確認待ちの課題を完了扱いにしたり、未検証の実装を成功として queue に記録しない。
