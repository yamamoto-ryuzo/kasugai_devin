# 全体設計

## 判断の中心はどこか

KASUGAI Devin は **AI を何体も常時並列で動かす仕組みではなく、課題を1件ずつ主 AI に渡す調停器**として設計する。

```text
ユーザー / 検証結果 / 承認済み GitHub Issue
                    |
                    v
       KASUGAI Devin 課題キュー (SQLite)
       - 正規化 / 重複防止 / 優先順位
       - 依存・人の判断待ち・試行回数
       - ローカルの状態MD / 通知MDを生成
                    |
           claim-next / heartbeat
                    |
                    v
  メイン AI オーケストレーター (主役)
  - run-next-task / run-all-tasks
  - 作業ルール・対象リポジトリのスキルを適用
  - 1課題を実装・検証し、状態を返す
                    |
                    +---- needs_user ----> 通知MDに記録
                    |                          |
                    |                    後続課題を続行
                    v
                 次の課題

必要な場合だけ:
  KASUGAI Devin (Rust + Tauri v2 + WebView2)
       -- Tauri IPC --> SQLite queue
       -- optional ACP stdio --> Devin セッション
```

## コンポーネントと責務

| コンポーネント | 主な責務 | やらないこと |
|---|---|---|
| メイン AI + 課題解決スキル | 実装・検証・成果判定 | 自由裁量で優先順位を入れ替える |
| Rust + Tauri v2 EXE / WebView2 | 課題表示・入力・状態更新。Rust コマンドで SQLite を操作 | ローカル HTTP ポートを開く、並列で Devin を多数起動する |
| Python CLI | 既存課題解決スキルとの互換、RESULTS/GitHub import-export、watchdog | Tauri UI と別の queue DB を作る |
| SQLite | タスク/実行/通知の機械正本 | 人間向けの長い作業ログ保管 |
| `ORCHESTRATION_STATE.md` | コンテキストクリア後の復元ビュー | SQLite と別に編集して正本化する |
| 各リポジトリ `.devin/RESULTS.md` | 課題別作業引き継ぎ、既存スキル互換 | 全リポジトリ横断キューの正本 |
| ACP | 必要時に EXE から Devin を呼ぶ接続方式 | 常時接続、判断を自動承認する仕組み |

## 負荷を抑える方針

- 同時実行は初期値 `1`。1件完了・保留・判断待ちにしてから次を選ぶ。
- ACP はユーザー選択時に限る。既定の `run-one` は prompt 準備まで。
- GitHub 取得は明示コマンド `sync-github` のみ。大量 polling は行わない。
- watchdog は run の heartbeat と lock の状態だけを確認し、作業を強制終了しない。
- 一時停止中・ユーザー判断待ちはキューから外し、別課題を進める。
- リトライは課題ごとの `max_attempts` まで。同じ失敗を無限再実行しない。
- システム負荷が高い場合は実行間隔を長くし、候補タスク数の上限を設定する。永続の高頻度ループは採用しない。

## 正本の優先

1. `task-queue/queue.sqlite3`: キュー状態と実行状態
2. `<repo>/.devin/RESULTS.md`: 対象課題の具体的な作業/検証内容
3. `ORCHESTRATION_STATE.md`: 上記をまとめた再開用スナップショット
4. `USER_NOTIFICATIONS.md`: ユーザー判断・通知の未読一覧

必要な長期ログは SQLite に詰めず、run ごとのログディレクトリへ置き、DB/Markdown にはパスだけ記録する。

## 段階的な導入

### Phase 1 (実装済みの基盤)

SQLite キュー、優先順位、RESULTS.md import/export、手動 GitHub 同期、claim/finish/heartbeat、引き継ぎ MD、stale watchdog、ACP v1 クライアント。

### Phase 2 (実運用への定着)

既存のグローバルスキルを統合スキルでラップし、各対象リポジトリで RESULTS.md をキューへ取込。Windows Task Scheduler で監視だけを定期実行し、main AI が課題を処理する。

### Phase 3 (Windows desktop EXE)

状態・優先順位・判断待ちを操作する Rust + Tauri v2 UI と Cargo release build を追加。画面は Windows WebView2、キューは Python CLI と同じ SQLite schema/path を使う。Tauri app は TCP listener を起動せず、終了時に管理対象 child process の cleanup を行う。ACP の Tauri UI 接続とインストーラーバンドルは未実装/未検証。

補助 EXE は Devin 本体の内部を改造せず、ユーザー端末に置く Tauri desktop app。
