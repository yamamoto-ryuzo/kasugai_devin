# キュー・優先順位・状態遷移

## 状態

| state | 意味 | 自動候補 |
|---|---|---|
| `inbox` | 登録済みだが未着手扱い | いいえ |
| `ready` | 実行可能 | はい |
| `running` | run を確保済み | いいえ |
| `needs_user` | 人の判断待ち | いいえ |
| `blocked` | 外部要因・上限で停止 | いいえ |
| `deferred` | 明示的に後回し、または親課題が子課題完了待ち | いいえ |
| `done` | 完了 | いいえ |
| `cancelled` | 取り消し | いいえ |

## 優先順位

1. `--urgent` のユーザー課題
2. 通常のユーザー課題
3. verification 課題 (`blocker > critical > major > minor > none`)
4. system 課題

同じ帯では数値 `priority` の小さいもの、作成日時の古いものを先にします。

## 親課題 scope

- 最初に登録された独立課題が親課題、派生課題は `--parent-task-id` を付けた子課題です。子からの派生も同じルート親へ平たく接続されます。
- lineage は RESULTS の `- 親課題:` / `- ルート課題:` と `Devin管理` JSON の `_lineage` に保存され、再読込できます。
- `claim-next --parent-task-id <root>` は指定親課題 scope 内だけを対象にします。scope 省略時は子課題がルート親課題の優先順位・作成順を引き継ぎ、同じ scope どうしがまとまって並びます。
- 親課題自身の run が完了しても子課題が残る間は `deferred` + `_waiting_for_children` になり、全子課題が done/cancelled になると自動で done になります。子が残る親を手動で done にはできません。

## 実行候補にしない条件

- `needs_user` / `blocked` / `deferred` / `inbox`
- 依存課題がすべて `done` になっていない
- `defer_until` が未来
- repo が `repositories.json` で disabled
- 別の run が active

## run の状態遷移

```text
ready --claim-next/resume-task--> running
running --finish-run completed--> done (子未完の親は deferred)
deferred(親の子完了待ち) --全子 done/cancelled--> done
running --finish-run needs_user--> needs_user
running --finish-run failed/interrupted/stalled--> ready or blocked
running --heartbeat timeout watchdog--> ready or blocked
```

`finish-run failed` は `--retry` があり `attempts < max_attempts` なら ready に戻し、上限または retry 指定なしなら blocked にします。rate limit / 利用上限の待機指示がある場合は、指定待機時間 + `rateLimitBufferSec`(既定600秒)後の `defer_until` を付けて ready に戻し、期限までは候補から外します。

## RESULTS.md の役割

各 repo の `.devin/RESULTS.md` が唯一の正本です。CLI は起動時に登録 repo の RESULTS を読み、状態変更・run・通知・会話を同じ RESULTS に書き戻します。SQLite は `:memory:` の一時 projectionで、永続化しません。

完了した課題は RESULTS 同期時に同じ repo の `.devin/RESULTS.archive.md` へ、課題名・状態・主な修正・検証・日付・関連ファイルを表形式で記録します。`.devin/RESULTS.md` は未完了課題中心に保ち、完了済みブロックは `[x]` 行と必要な機械メタデータを残す最小表示に整理します。

`- Devin管理:` 行は `_runs` / `_active_run_id` / hook metadata を含む機械可読行です。worker や人が整形・削除・再生成してはいけません。
