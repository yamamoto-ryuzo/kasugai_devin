# キューと優先順位

## 課題の入力源

| 入力源 | origin | 自動実行 |
|---|---|---|
| ユーザーが新規に入力 | `user` | ready として候補。明示的に inbox 登録も可 |
| 検証で派生した不具合 | `verification` | ready。severity で並べる |
| システム運用・保守 | `system` | user/verification より後 |
| GitHub Issue | `user` | RESULTS.md に記録後、repo 処理許可と共通キュー規則で判定 |
| `.devin/RESULTS.md` | 行の `[origin:...]` | 各 repo の課題・標準状態・完了の正本。EXE/skill はここへ書き戻す |

各 repo の `.devin/RESULTS.md` が課題・状態・会話・run/試行履歴・通知・完了の唯一の管理データSSOTです。EXE/CLI/skill は同じ台帳を読み書きします。`Devin管理:` 行はランタイム履歴を保持する機械可読領域です。SQLite は起動中だけの一時projectionで、永続化もプロセス間同期も行いません。

GitHub は課題・結果の外部管理台帳です。GitHub Issue を処理する場合も、まず対象リポジトリの `.devin/RESULTS.md` に課題として記録し、既存のオーケストレーションskillが通常ルールで処理します。完了を RESULTS に記録した後、結果だけを GitHub Issue へ報告します。GitHub からキューへ直接実行登録する経路は設けません。

```mermaid
flowchart TD
    H[人が対象リポジトリを登録・選択] --> I[そのリポジトリの .devin/RESULTS.md を自動取込]
    G[GitHub Issue] -->|課題を取り込む場合| R[対象リポジトリの RESULTS.md に記録]
    R --> I
    I --> Q[process-local 一時 projection]
    H --> P{リポジトリの処理許可}
    P -->|停止| X[ready 課題は保持し候補から除外]
    P -->|許可| S[優先順位で次候補を選択]
    Q --> S
    S --> U{人の判断が必要か}
    U -->|はい| N[通知・課題チャットで回答待ち]
    N --> Q
    U -->|いいえ| A[メイン AI が既存 skill で1件ずつ処理]
    A --> V[既存 skill が検証・RESULTS を更新]
    V -->|RESULTSを次回同期| Q
    V --> C{GitHub Issue と関連付け済みか}
    C -->|はい| O[結果のみ GitHub Issue へ報告]
    C -->|いいえ| L[ローカル完了]
    A -. Tauri は Devin Session を直接起動・同期しない .-> D[ACP 直接制御は別途承認]
```

GitHub は Issue を作っただけでは処理されません。Issue をローカル `RESULTS.md` に記録して対象リポジトリへ紐付け、人がそのリポジトリの処理許可を有効にした後、キューの優先順位に従ってメイン AI が処理します。

## ソート規則 (高優先から)

1. ユーザーの urgent (`metadata.urgent=true`)
2. その他ユーザー課題
3. 検証課題 `blocker`
4. 検証課題 `critical`
5. 検証課題 `major`
6. 検証課題 `minor`
7. 検証課題 severity `none`
8. system 課題

同じ区分では `priority` の数値が小さい課題、作成日時の古い課題、ID の辞書順に選びます。ユーザー課題の severity 値は検証課題の階層を飛び越えるために使いません。`--urgent` は明示的な緊急割り込みです。

## 状態

```text
inbox -> ready -> running -> done
                         \-> needs_user -> ready (回答後)
                         \-> blocked -> ready (ブロッカー解消後)
                         \-> deferred -> ready (期限後/手動再開)
                         \-> cancelled
```

- `inbox`: 内容や対象リポジトリを整理するまで選択しない
- `ready`: repo 処理許可が有効で、依存/期限条件を満たせばスケジューラが選択可能
- `running`: RESULTS 内の状態と `Devin管理:` run履歴。通常1件だけ。Devin Session の存在を意味しない
- `needs_user`: 選択肢や許可が必要。通知して自動候補から外す
- `blocked`: コード/環境/依存等のブロッカー。自動リトライ対象ではない
- `deferred`: ユーザーが後回しにした課題。期限指定と手動再開をサポート
- `done` / `cancelled`: 終端状態

repo の「処理許可」を停止すると、その repo の `ready` は保持したまま Python/Rust 両方の候補から除外します。実行中の作業は停止しません。EXE 起動時は登録 repo の RESULTS を集約同期し、個別選択時はその repo を再同期します。`状況` が `inbox/ready/running/needs_user/blocked/deferred/done/cancelled` のいずれか、または完了欄の `[x]` は RESULTS 側の状態として projection に反映します。自由記述の `状況` はメモとして扱います。

### 人の判断が必要な課題

判断が必要なときは「質問・選択肢・判断しない場合の影響」を記録し `needs_user` にします。通知を `USER_NOTIFICATIONS.md` に出し、処理は止めずに別の `ready` 課題へ進みます。回答後は:

```powershell
python -m task_queue ready TASK-ID --note "ユーザー回答: ..."
```

## 重複/依存/再試行

- GitHub Issue は `(repo, number)` で重複を排除。
- RESULTS.md は repo + 課題タイトルの SHA-256 ID で同じ行の二重取込を防ぐ。
- `depends_on` の全課題が `done` でない場合は実行しない。
- 中断や失敗の自動再試行は既定2回まで。上限後は `blocked` として人に知らせる。
- rate limit / 利用上限は即時再試行しない。待機秒数を error / `Retry-After` / `--retry-after-seconds` から読み取り、`rateLimitBufferSec`(既定600秒)を足した `defer_until` まで `ready` のまま候補外にする。期限後は優先順位に従って `resume-due` または通常スケジューラで再開する。
- ユーザー判断待ちは再試行回数を消費しない。

## rate limit / 利用上限の延期

待機指示を含む失敗は、`Devin管理:` JSON に `defer_until` と `_rate_limit_retry` を保存します。`defer_until` は「提供者が指定した待機時間 + 予備10分」です。RESULTS.md が正本なので、Rust GUI と Python CLI はどちらもこの時刻を読み、期限前の課題を実行候補から外します。

`python -m task_queue resume-due` は期限が来ているかを確認し、`--execute` 付きなら ACP 実行を試します。Windows では `python -m task_queue install-auto-resume --interval 5` が5分ごとの Task Scheduler 項目を登録します。通常の ready 課題が優先順位で先にある場合は、rate-limit 課題だけを割り込ませません。

## Issue 運用

標準ラベル (外部 Issue から local RESULTS へ取り込む際の入口条件):

- `devin-ready`: キューに取り込み可能
- `devin-skip`: 同時に付いている場合は取り込み除外
- `severity:blocker`, `severity:critical`, `severity:major`, `severity:minor`
- `priority:urgent`, `priority:high`, `priority:low`

同期は明示コマンドで行い、Issue を直接 SQLite queue へ登録せず、対象 repository の RESULTS に記録してから通常の import を通します。

```powershell
python -m task_queue sync-github --repo C:\devin\kasugai_canvas
```

完了時はローカルの実行ルールと検証結果を確定した後、対象 repo の `config.repos[local].github` mapping と Issue の repository が一致する場合に限り、`python -m task_queue report-github-result <task_id>` で結果のみを GitHub Issue へコメントします。冪等 marker で同じ完了 run の重複コメントを防ぎます。Issue の close / label 操作は行いません。トークンや認証情報を config / task / prompt / state MD に書かず、`gh` のログイン状態を利用します。
