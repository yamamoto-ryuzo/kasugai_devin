# 全体設計

## 判断の中心はどこか

KASUGAI Devin は **AI を何体も常時並列で動かす仕組みではなく、課題を1件ずつ主 AI に渡す調停器**として設計する。

```text
ユーザー / 検証結果 / 承認済み GitHub Issue
                    |
                    v
       KASUGAI Devin (RESULTS.md SSOT)
       - 各 repo の台帳を集約・優先順位計算
       - 依存・人の判断待ち・試行回数・会話
       - 課題状態を repo の RESULTS.md へ書戻し
                    |
           process-local projection / heartbeat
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
       -- Tauri IPC --> RESULTS + process-local projection
       -- optional ACP stdio --> Devin セッション
```

## コンポーネントと責務

| コンポーネント | 主な責務 | やらないこと |
|---|---|---|
| メイン AI + 課題解決スキル | 実装・検証・成果判定 | 自由裁量で優先順位を入れ替える |
| Rust + Tauri v2 EXE / WebView2 | RESULTS を集約表示し、課題・状態・会話を対応するファイルへ書戻す | ローカル HTTP ポートを開く、並列で Devin を多数起動する |
| Python CLI | 既存課題解決スキルとの互換、RESULTS読書き、GitHub Issue staging/result comment、watchdog | 永続task DBを作る |
| 各 repo の `.devin/RESULTS.md` | 課題・優先属性・状態・会話・試行/run履歴・通知・完了の唯一の正本 | repo 横断の優先順位計算 |
| SQLite (`:memory:`) | 起動中だけの再構成可能な検索/ソートprojection | 永続化、プロセス間同期、独立した課題台帳 |
| `repositories.json` | 登録repoと処理許可のアプリ設定 | 課題/実行状態の保存 |
| `ORCHESTRATION_STATE.md` | コンテキストクリア後に読む作業引継ぎ | RESULTS と競合する課題状態の正本化 |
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

1. `<repo>/.devin/RESULTS.md`: 課題の存在・優先属性・標準状態・会話・試行/run履歴・通知・完了/検証記録
2. `repositories.json`: 登録repoと処理許可のアプリ設定のみ
3. `ORCHESTRATION_STATE.md`: RESULTS の現在値を参照する再開用ハンドオフ
4. `USER_NOTIFICATIONS.md`: RESULTS から生成する未読通知ビュー

EXE は登録した各 repo の RESULTS を集約する唯一の操作画面です。GitHub は外部のIssue/結果台帳に限り、Issue を対象 repo の RESULTS に記録してから skill で処理し、完了後に結果だけを報告します。

SQLite projection はプロセス終了時に破棄され、次回起動時に各 RESULTS から再構成します。長期ログは run ごとのログディレクトリへ置き、RESULTS の `Devin管理:` に参照先と短い要約を記録します。

## 段階的な導入

### Phase 1 (実装済みの基盤)

RESULTS.md を唯一の課題SSOTとする優先順位処理、手動 GitHub 同期、process-local projectionによるclaim/finish/heartbeat、引き継ぎ MD、stale watchdog、ACP v1 クライアント。

### Phase 2 (実運用への定着)

既存のグローバルスキルを統合スキルでラップし、各対象リポジトリで RESULTS.md をキューへ取込。Windows Task Scheduler で監視だけを定期実行し、main AI が課題を処理する。

### Phase 3 (Windows desktop EXE)

状態・優先順位・判断待ちを操作する Rust + Tauri v2 UI と Cargo release build を追加。画面は Windows WebView2。Rust/Python のSQLiteは process-local projectionであり、状態は各 RESULTS から読書きする。Tauri app は TCP listener を起動せず、終了時に管理対象 child process の cleanup を行う。ACP の Tauri UI 接続とインストーラーバンドルは未実装/未検証。

補助 EXE は Devin 本体の内部を改造せず、ユーザー端末に置く Tauri desktop app。
