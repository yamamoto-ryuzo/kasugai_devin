# KASUGAI Devin

課題を各 repo の `.devin/RESULTS.md` に集約し、**メイン AI のオーケストレーション skill が1件ずつ1課題専用 worker sessionへ渡して処理する**ための最小基盤です。

**ドキュメント (GitHub Pages): https://yamamoto-ryuzo.github.io/kasugai_devin/**

## 現在の全体フロー

1. `capture-task` / lifecycle hook / GitHub staging が最初の入力を親課題として RESULTS に登録する。
2. `kasugai-orchestrator` が queue 状態を確認し、親課題 scope 内の次の1件を選ぶ。派生課題は `--parent-task-id` で同じルート親の子課題にする。
3. `run-next-task` が `claim-next --parent-task-id <root> --launch-worker` で1課題専用 worker sessionを起動する。
4. worker は result JSON/MD と RESULTS を更新し、`completion-check` が `ok` であることを確認して `finish-run` する。
5. 親課題は自身と全子課題が完了するまで done にならない。子が残る間は `deferred` で待ち、全子完了時に自動で done になる。
6. `verify-completion` が結果・RESULTS・lineage・archive・GitHub報告を照合する。
7. heartbeat が止まった run は watchdog が ready/blocked に戻す。

いったん全体フローに関係ないものは削除しています。Tauri/WebView2 GUI、ACP 常時接続、旧 Tkinter GUI、親セッション自動ローテーション、installer、Task Scheduler 自動登録は現在ありません。

## 正本と状態

- 各 repo の `.devin/RESULTS.md` が課題・状態・会話・run/試行・通知・完了の唯一の正本です。
- SQLite は起動中だけの `:memory:` projection で、永続課題 DB ではありません。
- `repositories.json` は登録 repo と enabled だけを保持するアプリ設定です。
- `ORCHESTRATION_STATE.md` と `USER_NOTIFICATIONS.md` は RESULTS から生成する引き継ぎ/通知ビューです。

## クイックスタート

Python 3.11+ と Devin Terminal が必要です。

```powershell
cd C:\devin\kasugai_devin
python -m task_queue init-config C:\devin\.devin\kasugai-devin.config.json
python -m task_queue install-user-hooks
python -m task_queue add "課題名" --repo C:\devin\kasugai_devin --description "詳細"
python -m task_queue status
python -m task_queue next
python -m task_queue claim-next --parent-task-id <root_task_id> --launch-worker
```

worker / hook 側の run 完了例:

```powershell
python -m task_queue heartbeat --run-id R-...
python -m task_queue completion-check R-...
python -m task_queue finish-run R-... --status completed --summary "実装・検証完了"
```

失敗時は `--status failed --retry`、判断待ちは `--status needs_user --note "確認事項"`。rate limit は待機指示を error に残し、`defer_until` まで自動候補から外れます。

## 監視

```powershell
python -m task_queue watch
python -m task_queue watch-loop --interval 60
```

watchdog は実行を開始せず process も kill せず、heartbeat timeout の run を ready/blocked に戻すだけです。

## ドキュメント

- [ユーザーマニュアル (GitHub Pages)](https://yamamoto-ryuzo.github.io/kasugai_devin/)
- [ユーザーマニュアル (HTML)](docs/index.html)
- [全体設計](docs/architecture.md)
- [キュー・優先順位・状態遷移](docs/queue-policy.md)
- [スキル統合](docs/skills-integration.md)
- [引き継ぎ・監視](docs/handoff-and-watchdog.md)
- [設定](docs/configuration.md)

## 検証

```powershell
python -m unittest discover -s tests -v
python -m pre_commit run --files ...
```
