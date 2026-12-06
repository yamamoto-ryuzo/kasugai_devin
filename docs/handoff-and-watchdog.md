# 引き継ぎ・監視

## 引き継ぎファイル

`ORCHESTRATION_STATE.md` は RESULTS と run 状態から生成する再開用ハンドオフです。課題状態の正本ではありません。親セッションの開始時と重要な状態変更後に更新します。

```powershell
python -m task_queue handoff --reason manual
```

`USER_NOTIFICATIONS.md` は needs_user / warning の未読通知ビューです。内容の正本も各 repo の RESULTS にあります。

## 親セッションの再開

自動親ローテーションは削除済みです。コンテキストが不足してきた場合は、課題境界で run を閉じてから次を実行し、新しい親セッションで `ORCHESTRATION_STATE.md` を読んで再開します。

```powershell
python -m task_queue handoff --reason context-rotation
```

課題途中でどうしても止める場合は、途中経過を RESULTS/run に残し、次で ready に戻します。

```powershell
python -m task_queue finish-run <run_id> --status interrupted --retry --error "parent context rotation"
```

## watchdog

`watch` は1回の監視パスを実行します。heartbeat が `heartbeatTimeoutSec`(既定1200秒)を超えた run を stalled と判定し、課題を ready または blocked に戻します。process kill や task 起動はしません。

```powershell
python -m task_queue watch
python -m task_queue watch-loop --interval 60
```

`watch-loop` は監視専用です。`scripts\watchdog.cmd` はこのコマンドを起動する薄い wrapper です。Task Scheduler への自動登録機能は削除済みなので、定期実行が必要な場合はユーザーが明示的に OS 側へ登録します。

## heartbeat

長時間作業では節目ごとに heartbeat を更新します。

```powershell
python -m task_queue heartbeat --run-id <run_id>
```

heartbeat timeout は作業時間制限ではなく、run が生きているかの異常検知です。timeout 後すぐ二重実行せず、watch が状態を整理してから再開します。
