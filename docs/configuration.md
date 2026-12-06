# 設定

## config JSON

既定では `C:/devin/.devin/kasugai-devin.config.json`、または `KASUGAI_DEVIN_CONFIG` / `--config` で指定した JSON を読みます。

```json
{
  "stateDir": "C:/devin/.devin/task-queue",
  "devinExe": "C:/path/to/devin.exe",
  "heartbeatTimeoutSec": 1200,
  "rateLimitBufferSec": 600,
  "repos": {
    "C:/devin/kasugai_devin": {
      "github": "yamamoto-ryuzo/kasugai_devin",
      "results": "C:/devin/kasugai_devin/.devin/RESULTS.md"
    }
  }
}
```

| key | 既定 | 意味 |
|---|---|---|
| `stateDir` | `C:/devin/.devin/task-queue` | handoff、通知、run 出力、repository registry の保存先 |
| `devinExe` | Windows の Devin Terminal 標準パス | `claim-next --parent-task-id <root> --launch-worker` で専用 worker sessionを起動する exe |
| `heartbeatTimeoutSec` | `1200` | watchdog が stale と判定する heartbeat 秒数 |
| `rateLimitBufferSec` | `600` | rate limit の指定待機時間へ加える予備秒数 |
| `repos` | `{}` | GitHub staging 対象 repo と GitHub mapping |

`repositories.json` には repo path と enabled だけを保存します。課題状態は保存しません。

## 主な CLI

| command | 用途 |
|---|---|
| `add` | 課題を RESULTS に登録 |
| `status` / `next` / `list` | queue 状態を表示 |
| `import-results` | RESULTS を再読込 |
| `claim-next --parent-task-id <root> --launch-worker` | 親課題 scope 内の次の1件を確保して専用 worker sessionを起動 |
| `attach-task` / `lineage` | 既存課題を親課題へ接続 / scope メンバーと未完了子課題を確認 |
| `resume-task` | needs_user/ready の課題を再開 |
| `completion-check` | worker result JSON の完了 evidence を確認 |
| `finish-run` | run を completed/failed/needs_user/interrupted に閉じる |
| `heartbeat` | run の生存を記録 |
| `watch` / `watch-loop` | stale run を整理 |
| `handoff` | `ORCHESTRATION_STATE.md` を生成 |
| `notifications` | `USER_NOTIFICATIONS.md` を生成 |
| `sync-github` | `devin-ready` ラベルの Issue を RESULTS へ取込 |
| `report-github-result` | 完了課題の詳細結果を GitHub Issue へコメントし、詳細 close コメント付きで close |
| `install-user-hooks` / `install-hooks` | lifecycle hook をユーザー設定または repo に登録 |

削除済み: `run-one`、`prepare-next`、`resume-due`、`install-auto-resume`、`rotate-parent`、GUI 起動コマンド。
