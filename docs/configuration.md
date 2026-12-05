# 設定

## 設定ファイル

生成:

```powershell
python -m task_queue init-config C:\devin\.devin\kasugai-devin.config.json
```

設定探索順:

1. CLI `--config`
2. 環境変数 `KASUGAI_DEVIN_CONFIG`
3. `C:\devin\.devin\kasugai-devin.config.json`
4. `%USERPROFILE%\.config\kasugai_devin\config.json`
5. リポジトリ `config\config.local.json`

主要設定:

| Key | Default | 用途 |
|---|---:|---|
| `stateDir` | `C:/devin/.devin/task-queue` | repo registry・handoff・run ログ (課題状態は保存しない) |
| `devinExe` | Devin Terminal の exe | ACP を明示利用する場合 |
| `maxConcurrentTasks` | `1` | 将来の UI/worker 制限。現在の runner は常に1件 |
| `heartbeatTimeoutSec` | `1200` | stalled 判定 |
| `cooldownSec` | `30` | 連続実行の推奨休止時間 |
| `maxTasksPerRun` | `5` | 一度のオーケストレーション上限 |
| `rateLimitBufferSec` | `600` | rate limit 指定待機時間へ加える予備秒数 |
| `autoAllowCommands` | 小さな read/test allowlist | ACP permission 自動許可対象 |
| `repos` | `{}` | local path → GitHub repo / RESULTS path |

`config.example.json` は例です。認証トークン、API キー、パスワードを記載しないでください。認証は `gh auth login` / Devin CLI の既存ログインを利用します。

## CLI

| Command | 用途 |
|---|---|
| `add` | 課題追加 (`--inbox` で整理待ちにできる) |
| `list` / `status` / `next` | 一覧と優先順位確認 |
| `import-results` | RESULTS.md を読み直し、プロセス内の一時 projection を再構成 |
| `sync-github` | `devin-ready` Issue を手動取込 |
| `report-github-result` | RESULTS で完了したIssue課題の結果コメント (Issueは閉じない) |
| `claim-next` | メイン AI 用に1件を排他的に確保 |
| `heartbeat` | run 稼働確認と handoff MD 更新 |
| `finish-run` | completed / failed / needs_user を反映。rate limit 待機は `--retry-after-seconds` または error から抽出 |
| `ready` / `needs-user` / `block` / `defer` | 状態遷移 |
| `handoff` | 引き継ぎ MD を生成 |
| `watch` / `watch-loop` | 停止監視 |
| `resume-due` | 期限が来た rate-limit 課題だけを再開確認/実行 |
| `install-auto-resume` | Windows Task Scheduler に自動再開確認を登録 (`--print-only` で確認) |
| `run-one --execute` | 明示的な ACP 直接実行 |

全 CLI の help:

```powershell
python -m task_queue --help
python -m task_queue add --help
```
