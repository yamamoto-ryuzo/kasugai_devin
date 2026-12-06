---
name: kasugai-orchestrator
description: KASUGAI Devin の全体フローだけを使い、RESULTS 上の課題を1件ずつ1課題専用 worker sessionへ渡して完了検証する
triggers:
  - user
---

# KASUGAI Devin メイン AI オーケストレーター

このスキルは全体フローだけを対象にする。ACP 常時接続、Tauri GUI、旧GUI、親セッション自動ローテーション、インストーラー、Task Scheduler 自動登録などの周辺機能はいったん削除済みであり、復活させない。

## 全体フロー

```mermaid
flowchart TD
    INPUT["ユーザー入力 / GitHub / verification"]

    subgraph CAPTURE["capture-task"]
        PARENT["親課題として RESULTS に登録"]
    end

    subgraph ORCH["kasugai-orchestrator"]
        SELECT["親課題とその子課題から未完了1課題を選ぶ"]
        CHECK{"親課題自身と全子課題が完了?"}
        PARENT_DONE["親課題完了"]
        NEXT_PARENT["次の親課題へ"]
        FINISH["報告して終了"]
    end

    subgraph RUNNEXT["run-next-task"]
        SESSION["1課題1セッションで解決"]
        RESULT{"結果"}
        UPDATE["RESULTS と run を更新"]
        CHILD["親課題の子課題として登録"]
        HOLD["needs_user / failed / rate-limit として記録"]
    end

    subgraph VERIFY_SCOPE["verify-completion"]
        VERIFY["完了検証 / archive / GitHub報告"]
    end

    INPUT -->|課題入力| PARENT
    PARENT -->|登録済み親課題| SELECT
    SELECT -->|1件だけ依頼| SESSION
    SESSION --> RESULT
    RESULT -->|解決| UPDATE
    RESULT -->|派生課題| CHILD
    RESULT -->|判断待ち/失敗| HOLD
    CHILD -->|同じ親課題の子課題| SELECT
    UPDATE -->|完了候補| VERIFY
    VERIFY -->|検証済み| CHECK
    HOLD --> CHECK
    CHECK -->|いいえ| SELECT
    CHECK -->|はい| PARENT_DONE
    PARENT_DONE --> NEXT_PARENT
    NEXT_PARENT -->|次親課題で run-next-task を再実行| SELECT
    PARENT_DONE --> FINISH
    SESSION -. heartbeat timeout .-> WD["watchdog が stale run を ready/blocked に戻す"]
    WD --> SELECT

    linkStyle 0,1,2,3,4,8,9,12,13,15,16 stroke:#2563eb,stroke-width:4px;
```

読み方:

- 正本は常に対象 repo の `.devin/RESULTS.md`。SQLite は起動中だけの再構成可能な projection で、永続課題 DB ではない。
- **親課題**は最初に登録された課題、**子課題**は親課題の完結に必要な派生課題。子から派生した課題も同じ親の子にする。
- 実行単位は常に **1課題1セッション**。親は queue 管理と監視に専念し、個別課題の実装は worker session が行う。
- 親課題 lineage / scoped claim / 親完了判定は実装済み。子課題はルート親課題へ平たく接続し、親は自身の完了後に子が残る間 `deferred` で待ち、全子完了時に自動で `done` になる。太い青線は標準メインルート。
- watchdog は process を kill せず、heartbeat timeout になった run を ready/blocked に戻すだけ。

## 開始時

1. `stateDir` の `ORCHESTRATION_STATE.md` と `USER_NOTIFICATIONS.md`、対象 repo の `AGENTS.md`、`.devin/RESULTS.md` を読む。
2. `python -m task_queue watch` を1回実行し、stale run を整理する。
3. `python -m task_queue status` と `python -m task_queue next` で状態を確認する。
4. 実行中課題がある場合は二重着手しない。

## ユーザーの新規入力

- lifecycle hook の `additionalContext` に `task_id` / `run_id` がある場合は登録済みなので二重登録しない。`run_id` がある場合は停止前に必ず同じ run を `finish-run` で閉じる。
- hook 由来でない新規要求は `python -m task_queue add ...` で `origin=user` の課題として RESULTS に登録する。
- 作業中に見つけた新規課題・回帰は現在課題へ混ぜず、対象 repo の RESULTS へ `--parent-task-id <ルート親課題>` 付きの子課題として登録する。既存課題の接続漏れは `attach-task <task_id> --parent-task-id <ルート親課題>` で修正する。

## 1件の処理

1. `python -m task_queue next` で次候補の `root_task_id` を確認し、`python -m task_queue claim-next --parent-task-id <root_task_id> --launch-worker` でその親課題 scope 内の次の1件だけを claim して、1課題専用 Devin worker session を起動する。scope を省略した claim でも、子課題はルート親課題の優先順位・作成順を引き継ぎ、同じ親課題 scope がまとまって選ばれる。
2. worker はその1課題だけを処理し、result JSON/MD と RESULTS を更新して自分で `finish-run` する。親は実作業を抱え込まず `status` / `watch` / heartbeat / handoff を監視する。
3. worker 起動に失敗した場合は失敗理由を run/RESULTS に残す。親で fallback する場合も heartbeat と途中経過をこまめに書く。
4. worker が完了で閉じる前に `completion-check <run_id>` が `ok` であること。result JSON の `status=success`、`summary`、`verification` は必須。
5. 終了状態:
   - 完了: `finish-run <run_id> --status completed --summary "..."`
   - 判断待ち: `finish-run <run_id> --status needs_user --note "..."`
   - 再試行可能な失敗: `finish-run <run_id> --status failed --retry --error "..."`
   - rate limit: 提供者の待機指示を error に残す。`finish-run` は待機秒数 + `rateLimitBufferSec` の `defer_until` まで候補から外す。期限後は通常の queue 順で再開する。
6. `needs_user` の返信後は `python -m task_queue resume-task <task_id>`、別セッションなら `resume-task <task_id> --launch-worker`。
7. 親課題の run が完了しても子課題が残る間は、親は `deferred` + `_waiting_for_children` で待機する。全子課題が done/cancelled になると親は自動で done になる。`lineage <task_id>` でメンバーと未完了一覧を確認できる。
8. 完了した課題は queue が `.devin/RESULTS.archive.md` へ、課題名・状態・主な修正・検証・日付・関連ファイルを表形式で簡素化して記録する。`.devin/RESULTS.md` 側は必要最小限の完了表示に整理されていることを確認する。GitHub Issue 対応課題は `report-github-result` で詳細報告と Issue close を行う。

## コンテキストが不足してきた場合

自動親ローテーションは削除済み。課題境界で run を閉じ、`python -m task_queue handoff --reason context-rotation` を実行して状態を保存し、新しい親セッションで `ORCHESTRATION_STATE.md` から再開する。running のまま停止しない。やむを得ず課題途中で止める場合は `finish-run <run_id> --status interrupted --retry --error "parent context rotation"` で ready に戻す。

## 禁止

- 同時に複数課題を実装しない。
- 同じ失敗を無限に再実行しない。
- push / release / deploy / destructive operation は明示許可なしで行わない。
- RESULTS の `- Devin管理:` 行を整形・削除・再生成しない。
