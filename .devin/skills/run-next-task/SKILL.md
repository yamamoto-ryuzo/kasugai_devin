---
name: run-next-task
description: KASUGAI Devin queue の最優先未完了課題を1件だけ、独立した作業コンテキストで解決する
triggers:
  - user
---

# run-next-task (KASUGAI Devin 統合版)

既存の `run-next-task` の「1課題につき独立コンテキスト」「親オーケストレーターが結果を検証」という原則を維持し、課題取得と状態反映を KASUGAI Devin に接続する。

1. まず `C:\devin\.devin\task-queue\ORCHESTRATION_STATE.md` と対象 repo の `AGENTS.md` / `.devin/RESULTS.md` を読む。
2. `python -m task_queue watch`、`status` で stale run / 重複着手の有無を確認。
3. 各 repo の `.devin/RESULTS.md` が課題/状態/完了/run履歴の唯一の正本。毎回RESULTSを読み、優先順位に従って**1件だけ**選ぶ。`claim-next` がある環境では排他制御の補助として使うが、永続キューDBは参照しない。RESULTS.md の単純な先頭行を優先順位の代用にしない。
4. `run_subagent` の `subagent_general` をフォアグラウンドで1回だけ呼び、課題本文・repo rules・検証・結果書込み先を具体的に渡す。
5. 子エージェントには、対象課題以外を混ぜないこと、`.devin/RESULTS.md` を更新すること、新規課題/回帰は別行で記録することを指示。
6. 子エージェントの返答を鵜呑みにせず、結果ファイル/RESULTS、変更差分、軽量テストを独立確認。
7. 先に対象 repo の RESULTS に最終状態・検証結果を書き、`finish-run` で projection/run を同期。保留は通知して次課題へ移る。rate limit / 利用上限なら待機指示を error に残し、待機時間+10分後まで再開を延期する。
8. task が終わったら必ず `ORCHESTRATION_STATE.md` を最新化し、1件で停止する。

GitHub 対応課題の完了後は config の repo mapping が一致するときだけ `report-github-result <task_id>` で結果をコメントする。Issue の close/label 変更や push はしない。
