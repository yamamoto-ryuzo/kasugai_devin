# 全体設計

KASUGAI Devin は、課題を1件ずつ主 AI の worker session に渡す最小オーケストレーション基盤です。現在の実装は全体フローに必要な部分だけを残し、Tauri GUI、ACP 常時接続、旧 GUI、自動親ローテーション、installer、Task Scheduler 自動登録を削除しています。

```text
ユーザー / 検証結果 / 承認済み GitHub Issue
                    |
                    v
       capture-task / lifecycle hook
       各 repo の .devin/RESULTS.md に登録
                    |
                    v
       kasugai-orchestrator
       - RESULTS を読み、親課題 scope 内の次の1件を選ぶ
       - 派生課題は同じルート親の子課題に接続する
       - 同時実行は1件だけ
                    |
                    v
       run-next-task
       - claim-next --parent-task-id <root> --launch-worker
       - 1課題専用 worker session を起動
                    |
                    v
       verify-completion
       - result / RESULTS / archive / GitHub報告を照合
                    |
                    v
                 次の課題

補助:
  watchdog -- heartbeat timeout の run を ready/blocked に戻す
```

## コンポーネントと責務

| コンポーネント | 主な責務 | やらないこと |
|---|---|---|
| メイン AI + オーケストレーション skill | 優先順位に従って1件ずつ worker へ渡し、結果を監視する | 順位を自由に入れ替える、複数課題を同時実装する |
| worker session | 1課題だけを調査・実装・検証し、result と RESULTS を更新して finish-run する | 他課題の claim、無関係な変更 |
| Python CLI | RESULTS 読書き、claim/run/heartbeat/watchdog、GitHub staging/結果報告、lifecycle hook 入口 | 永続課題 DB、GUI、ACP 常時接続 |
| 各 repo の `.devin/RESULTS.md` | 課題・状態・会話・run/試行・通知・完了の唯一の正本 | 単なるログ置き場 |
| SQLite `:memory:` | 起動中だけの検索/ソート projection | 永続化、プロセス間同期 |
| `ORCHESTRATION_STATE.md` | RESULTS から生成する再開用ハンドオフ | 課題状態の正本 |

## 親課題 lineage と scoped claim

- 最初のユーザー入力・GitHub Issue・verification 由来の独立課題は親課題です。
- 作業中に派生した課題は `add ... --parent-task-id <ルート親課題>` で子課題にします。子から派生した課題も同じルート親へ平たく接続します。
- `claim-next --parent-task-id <root>` はその親課題 scope 内だけから次の ready 課題を選びます。scope 省略時は子課題がルート親課題の優先順位・作成順を引き継ぎ、同じ scope どうしがまとまって並びます。
- 親課題は自身の run が完了しても子課題が残る間 `deferred` + `_waiting_for_children` で待機し、全子課題が done/cancelled になった時点で自動的に done になります。
- `lineage <task_id>` で scope メンバーと未完了子課題を確認できます。

## 負荷を抑える方針

- 同時実行は1件。完了・保留・判断待ちにしてから次を選ぶ。
- GitHub 取得は明示コマンド `sync-github` のみ。大量 polling はしない。
- watchdog は heartbeat と状態だけを確認し、process を強制終了しない。
- needs_user / blocked / deferred は実行候補から外す。
- rate limit は `defer_until` まで候補から外し、期限後は通常の queue 順で再開する。

## 正本の優先

1. `<repo>/.devin/RESULTS.md`: 課題・状態・会話・run/試行・通知・完了/検証記録
2. `repositories.json`: 登録 repo と enabled のみ
3. `ORCHESTRATION_STATE.md`: RESULTS を参照する再開用ハンドオフ
4. `USER_NOTIFICATIONS.md`: RESULTS から生成する通知ビュー

SQLite projection はプロセス終了時に破棄され、次回起動時に各 RESULTS から再構成します。
