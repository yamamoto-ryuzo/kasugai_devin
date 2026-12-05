# 状態引き継ぎと watchdog

## なぜ handoff MD を作るか

メイン AI のコンテキストは有限で、セッションが終了しても課題そのものは残ります。実行中の対話履歴を全部移すのではなく、キューから小さな再開スナップショットを生成し、新しいメイン AI に「どの課題を、どの状態から、どのルールで再開するか」だけを伝えます。

既定パス:

```text
C:\devin\.devin\task-queue\ORCHESTRATION_STATE.md
C:\devin\.devin\task-queue\USER_NOTIFICATIONS.md
```

課題・状態・run/試行履歴・会話・通知の正本は各 repo の `.devin/RESULTS.md` です。SQLite は起動中だけの一時 projection で、`queue.sqlite3` は作成も参照もしません。`ORCHESTRATION_STATE.md` には RESULTS から再構成した queue 概要、次の候補、ユーザー判断待ち、再開手順、禁止事項を記録します。

## コンテキスト超過時の手順

### 旧セッション (停止前に可能なら)

```powershell
python -m task_queue heartbeat --run-id R-...
```

これにより現在時刻と再開 MD を保存します。時間がなくても watchdog が heartbeat timeout を検出するので、終了前に必ず保存する前提にはしません。

### 新しいメイン AI セッション

1. `ORCHESTRATION_STATE.md` を読む。
2. 対象リポジトリの `AGENTS.md` と `.devin/RESULTS.md` を読む。
3. `run-next-task` の責務を使い、既に running であれば RESULTS と handoff にある最終状態から再開する。前回の変更を `git status` で確認する。
4. `finish-run` で古い run を `interrupted` に閉じてから新しい run を claim するか、watchdog が ready に戻した課題を新たに claim する。
5. 1課題ずつ進める。必要に応じて heartbeat を更新する。

新セッションで `running` のままのものが見つかったら、前のセッションがまだ生きている可能性があります。作業を重ねず、`watch` と lock PID を確認してから回復します。

## watchdog の動作

`watch` は RESULTS の `Devin管理:` に保存した `runs.status=running` の `heartbeat_at` を `heartbeatTimeoutSec` と比較します。既定20分を超えたら:

1. run を `stalled` にし、エラーに「heartbeat timeout」を記録して RESULTS へ書戻す。
2. task の試行上限未満なら `ready` に戻し、上限到達なら `blocked`。
3. 未読通知と handoff MD を更新。
4. Devin プロセスを kill しない。途中の作業ファイルを勝手に消去しない。

監視プロセス自体は明示的に起動します:

```powershell
python -m task_queue watch-loop --interval 60
```

Windows Task Scheduler に登録する場合は `scripts\watchdog.cmd` を指定します。常駐監視が停止していても、新規セッション開始時に `watch` を1回実行することで状態を修復できます。

## 通知

人の判断待ちは自動処理から外し、RESULTS 内の通知記録から `USER_NOTIFICATIONS.md` を生成します。初期版はローカル Markdown と CLI 表示が通知面です。Windows toast / email / Teams などの外部送信はこの初期実装では行いません。

```powershell
python -m task_queue notifications
python -m task_queue notifications --mark-all-read
```

ユーザーが回答したら課題を `ready` に戻して回答を記録します。保留中も他の優先課題は止めません。

## ロック回復

同時実行を防ぐ `orchestrator.lock` は PID を持ちます。PID が終了済みと確認できる場合だけ次回取得で回復します。所有者が生存中か判断できない場合は lock を維持し、並列処理を防ぎます。破損 lock の自動削除はしません。
