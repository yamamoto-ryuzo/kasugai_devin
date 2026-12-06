# スキル統合と処理方法

KASUGAI Devin は次の4スキルだけを全体フローに使います。

| skill | 役割 |
|---|---|
| `capture-task` | ユーザー入力・GitHub Issue・verification 課題を RESULTS に登録する |
| `kasugai-orchestrator` | queue 状態を読み、次の1件を選び、継続/停止を判断する |
| `run-next-task` | `claim-next --parent-task-id <root> --launch-worker` で1課題専用 worker sessionを起動する |
| `verify-completion` | result・RESULTS・archive・GitHub報告を照合して完了を確定する |

## 1課題1セッション

個別課題の調査・実装・検証は `claim-next --parent-task-id <root> --launch-worker` で起動する **1課題専用 Devin worker session** に分離します。親セッションは queue 管理、heartbeat/watch、handoff 更新、結果の spot check に専念します。

```powershell
python -m task_queue next
python -m task_queue claim-next --parent-task-id <root_task_id> --launch-worker
```

worker は prompt に書かれた1課題だけを処理し、次を行います。

1. 対象 repo の `AGENTS.md` / `.devin/RESULTS.md` を読む。
2. 実装と検証を行う。
3. result JSON/MD を書く。
4. RESULTS の対象課題ブロックだけを最小差分で更新する。
5. `completion-check <run_id>` が `ok` であることを確認する。
6. `finish-run` で run を閉じる。

## 親課題 / 子課題

作業中に見つけた派生課題は、現在の課題へ混ぜずに同じルート親課題の子として登録します。子から派生した課題も同じルート親へ平たく接続されます。

```powershell
python -m task_queue add "派生課題" --repo <repo> --parent-task-id <root_task_id> --origin verification --severity major
python -m task_queue attach-task <existing_task_id> --parent-task-id <root_task_id>
python -m task_queue lineage <task_id>
```

親課題は自身と全子課題が完了するまで done になりません。親自身が先に完了した場合は `deferred` + `_waiting_for_children` で待機し、全子課題の done/cancelled 後に自動で done になります。

## 親セッションのコンテキスト不足

自動親ローテーションは削除済みです。親セッションのコンテキストが不足してきた場合は、課題境界で run を閉じ、次で状態を保存して新しい親セッションへ手動再開します。

```powershell
python -m task_queue handoff --reason context-rotation
```

running のまま停止してはいけません。やむを得ず課題途中で止める場合だけ、`finish-run <run_id> --status interrupted --retry --error "parent context rotation"` で ready に戻します。

## 判断待ちと再開

worker が `needs_user` で閉じた課題は自動候補から外れます。ユーザー返信は lifecycle hook が同じ課題へ記録します。続行する前に新しい run を取得します。

```powershell
python -m task_queue resume-task <task_id>
python -m task_queue resume-task <task_id> --launch-worker
```

## 完了後

- 完了課題は queue が `.devin/RESULTS.archive.md` へ、課題名・状態・主な修正・検証・日付・関連ファイルを表形式で簡素化して記録する。
- GitHub Issue 対応課題は `report-github-result <task_id>` で詳細な完了報告をコメントし、詳細な close コメント付きで close する。既に報告済みでも open のままなら close を冪等に補完する。
- 完了報告を残さないまま archive だけで済ませない。
