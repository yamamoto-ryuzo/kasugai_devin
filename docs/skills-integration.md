# 既存スキル統合

## 目的と役割分担

既存の課題解決スキルは捨てずに、KASUGAI Devin の「実行 worker」として活用します。

| スキル | KASUGAI Devin との接続点 | 実行するタイミング |
|---|---|---|
| `capture-task` (追加) | ユーザー入力を `origin=user` として queue 登録 | 新規要求を受けたとき |
| `kasugai-orchestrator` (追加) | handoff / watchdog / claim / run 状態を確認し main AI を統制 | セッション開始・復帰時 |
| `run-next-task` (既存を統合) | 1件 claim 後、従来どおり個別コンテキストへ実装依頼 | 通常の1件処理 |
| `run-all-tasks` (既存を統合) | `run-next-task` の逐次反復。needs_user と blocked をスキップ | 明示的な全件処理 |
| `verify-completion` (既存を統合) | `.devin/RESULTS.md`・テスト結果・queue run の完了を照合 | 課題を閉じる直前 |
| feature/QML/engine 等の専門スキル | その課題の対象ライブラリの検証・実装方法を worker へ提供 | 課題と対象リポジトリが該当するとき |

## 登録した統合スキル

このリポジトリで有効化するプロジェクトスキル:

```text
.devin/skills/capture-task/SKILL.md
.devin/skills/kasugai-orchestrator/SKILL.md
.devin/skills/run-next-task/SKILL.md
.devin/skills/run-all-tasks/SKILL.md
.devin/skills/verify-completion/SKILL.md
```

これらは既存グローバルスキルの目的を保ちつつ、`claim-next` / `heartbeat` / `finish-run` を追加しています。特定の issue 解決を頼む通常の会話では、`capture-task` → `kasugai-orchestrator` → `run-next-task` の順で動くことを想定します。

## 1課題の標準処理

```text
新規入力/検証結果
  -> 課題登録・重複/重大度/出所を設定
  -> scheduler が1件を選択
  -> main AI が run-next-task を実行
  -> worker が対象repoルールを読み、実装・検証
  -> 親AIが結果・差分を独立確認
  -> RESULTS.md と finish-run を同期
  -> handoff を生成
  -> 次の候補へ
```

worker は1課題専任で、別課題を抱き合わせません。実行中に検証派生の新規課題を見つけたら、対象 repo の `.devin/RESULTS.md` へ別項目として記録します。親オーケストレーターがそれを queue に import し、priority を再計算します。

## スキルの段階適用

全スキルを毎回読み込むとコンテキストも検証負荷も増えるため、次のゲートを使います。

1. 課題のファイル/機能領域から関連スキル候補を抽出。
2. `AGENTS.md` の「変更時に必須」とするスキルと、対象固有の検証スキルのみ発動。
3. 変更がなく該当しない検証は実行しない。広範囲変更や「全部検証」だけ `canvas-verify` 等の統合スキルを起点にする。
4. test が重い/外部 QGIS 必須の場合、低コスト検証を先にし、休止時間・実行窓のルールを守ってから重い検証へ進む。
5. 検証により見つかった未対応/失敗は blocker/critical/major/minor を付けて別タスクにする。現在の課題を勝手に拡張しない。

## 既存グローバルスキルの扱い

`run-next-task`、`run-all-tasks`、`verify-completion` のグローバル版を上書き・削除しません。KASUGAI Devin を使うワークスペースでは、この repo の `.devin/skills/` をプロジェクトレベルの入口にします。グローバル版へ統合する場合は、この統合版をレビューしてからユーザーがコピーします。

既存の 50 以上の `engine-*` / `qml-*` / `verify-*` スキルは、各対象プロジェクトの適用規則を正とします。KASUGAI Devin は名称を列挙するだけで全件を自動発動せず、課題の変更対象と該当 skill trigger から必要なものだけ選びます。スキル本文を queue DB に複製せず、対象 repo の現在のファイルを読むことで更新を反映します。

## 状態の同期

- main AI の claim: `running` と run ID を記録
- 進行中: heartbeat ごとに run timestamp + `ORCHESTRATION_STATE.md` 更新
- 完了: `verify-completion` の確認後 `finish-run --status completed`
- 判断待ち: `needs_user` + 質問/選択肢を通知。回答後に `ready` へ戻す
- 検証発生課題: repo RESULTS へ記録後に import。origin は `verification`
- セッション停止: watchdog が stale にし、変更が無ければ ready、worktree dirty なら blocked にして人が差分確認

各 repo の `.devin/RESULTS.md` が課題状態・完了・会話・run/試行履歴・通知の唯一の正本です。SQLite は process-local の再構成可能な一時 projection に限定します。長い成果説明と実装ログは repo の RESULTS / run ログファイルへ置き、参照先だけを RESULTS の `Devin管理:` に記録します。
