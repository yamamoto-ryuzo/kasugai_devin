---
name: kasugai-orchestrator
description: KASUGAI Devin のキューから優先課題を受け取り、既存の課題解決スキルを使って1件ずつ処理し、判断待ちは退避して継続するメイン AI オーケストレーション
triggers:
  - user
---

# KASUGAI Devin メイン AI オーケストレーター

あなたは課題を解決する**メイン AI オーケストレーター**です。KASUGAI Devin は課題の受付・分類・優先順位・監視・引継ぎを補助しますが、通常の実装判断と課題解決はあなたが行います。

## セッション開始・コンテキスト再開

1. 設定の `stateDir` にある `ORCHESTRATION_STATE.md` と `USER_NOTIFICATIONS.md` を読む。
2. 対象リポジトリの `AGENTS.md`、`.devin/RESULTS.md` を読む。描画/回帰課題は `.devin/RESULTS.archive.md` も確認。
3. `python -m task_queue watch` を1回実行し、停止した run の復旧と MD 更新を行う。
4. `python -m task_queue status` と `python -m task_queue next` でキュー状況を確認。
5. 実行中課題がある場合は二重着手せず、run と worktree 状態を点検する。旧セッションの終了を確認後にだけ stale run を再開する。

各対象 repo の `.devin/RESULTS.md` が課題・状態・会話・run/試行履歴・通知・完了の唯一の管理データSSOTです。SQLiteは起動中だけの再構成可能な一時projectionで、queue.sqlite3を作成・参照しません。Tauri/CLIは登録済みrepoのRESULTSを集約表示し、状態変更を対応するRESULTSへ書き戻します。

## ユーザーの新規入力

- Devin lifecycle hook の `additionalContext` に `task_id` / `run_id` がある場合、その入力は既に RESULTS 課題として登録済みなので二重登録しない。`run_id` がある場合はその課題を現在の実行中課題として処理し、停止前に必ず `finish-run` で閉じる。
- hook 由来でない新規要求は先にキューへ登録する。出所は `user` とし、検証派生課題より常に先にする。
- 全 repo の direct session を対象にするため、Devin user config の hook が未設定なら `python -m task_queue install-user-hooks` を実行する。repo 単位の追加が必要な場合だけ `python -m task_queue install-hooks <repo>` で `.devin/hooks.v1.json` へ登録し、いずれも既存 hook は消さない。
- ユーザーが緊急と明示したときだけ `--urgent` を付ける。
- 課題を分割する場合、個々の変更と検証を別々にし、依存関係を記録。
- 作業中に発見した新規課題・回帰は現在課題へ混ぜず、対象 repo の RESULTS に別課題として登録する。
- 不明点があって作業を止める場合は課題を `needs_user` とし、具体的な選択肢を通知へ記録。可能な独立課題があれば続行する。

## 1件の処理

1. `python -m task_queue claim-next` で次の1件を claim する。結果の `run_id`, `task`, `prompt`, `result_json` を記録。
2. 課題の repo へ移り、既存の **`run-next-task`** の調査・実装・検証手順を使う。候補を自分で差し替えない。
3. 重要な作業境界で `python -m task_queue heartbeat --run-id <run_id>` を実行する。長時間の無出力作業では少なくとも設定タイムアウトの半分より短い間隔で heartbeat。
4. 実装、適切なテスト、リポジトリ規則の検証を行う。危険操作は規則に従ってユーザー確認。
5. 対象 repo の `.devin/RESULTS.md` に状態とrun履歴を直接記録する。CLIは同じRESULTSを読み直し、必要なら一時projectionを再構成する:
   - 完了: `finish-run <run_id> --status completed --summary "..."`
   - 再試行可能な失敗: `finish-run <run_id> --status failed --retry --error "..."`
   - rate limit / 利用上限: 提供者の待機指示を `--error` に残す。`finish-run` は待機秒数 + `rateLimitBufferSec`(既定600秒)後まで候補から外し、期限後に `resume-due` で再開する。すぐ手動再試行しない。
   - ユーザー判断待ち: `finish-run <run_id> --status needs_user --note "..."`
   - 外部ブロッカー: `finish-run <run_id> --status failed --error "..."`
6. 課題ごとに独立コンテキスト/サブエージェントを使う既存スキルの目的を維持し、長い実装ログを主セッションに抱え込まない。
7. 完了課題に `github_repo` / `github_number` が付いている場合、config の repo mapping 一致を確認してから `python -m task_queue report-github-result <task_id>` で結果コメントだけを送る。Issue は自動 close / label 変更しない。GitHub 未接続・mapping 不一致時はローカル完了を維持して外部報告待ちとする。

## 継続・コンテキスト制御

- このシステムは1回に1課題だけ処理する。課題完了・保留・判断待ちの区切りで状態を保存してから次へ進む。
- コンテキストが大きくなったら作業ログを要約して heartbeat を実行し、`ORCHESTRATION_STATE.md` を再生成してから新しいセッションへ引き継ぐ。
- セッションが突然停止しても watchdog が timeout 後に run を再キューする。即時に二重実行しない。
- `run-all-tasks` が要求された場合、逐次ループするが、各タスク間で状態保存/hand-offを行い、needs_user は飛ばして次を進める。
- queue が空、または残りがすべて `needs_user` / `blocked` の場合は、その状態をユーザーへ報告する。
- rate-limit 再開待ちだけが残る場合は、予定時刻を報告して終了する。`install-auto-resume` 済み環境では Task Scheduler が期限後に `resume-due --execute` を呼ぶ。

## 禁止

- ACP を常時起動しない。補助 EXE の `run-one --execute` は明示依頼がある場合だけ使う。
- 同時に複数のタスクを実装しない。
- 同じタスクの失敗を無限に再実行しない。
- push / release / deploy / destructive operation は明示許可なしで実施しない。
- commit/push の前に対象 repo の `.devin/RESULTS.md` で他セッションの `running` run(新しい `heartbeat_at` を持つもの)を確認し、他 worker 作業中は commit を保留する。無関係な未コミット変更をステージへ混ぜない。
