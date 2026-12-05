# キューと優先順位

## 課題の入力源

| 入力源 | origin | 自動実行 |
|---|---|---|
| ユーザーが新規に入力 | `user` | ready として候補。明示的に inbox 登録も可 |
| 検証で派生した不具合 | `verification` | ready。severity で並べる |
| システム運用・保守 | `system` | user/verification より後 |
| GitHub Issue | `user` | `devin-ready` label が付いている場合のみ |
| `.devin/RESULTS.md` | `verification` 既定 | import 後に自動候補。`[origin:user]` で上書き可 |

GitHub は Issue を作っただけでは実行されません。人が `devin-ready` を付けることで自動キューに載ります。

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
- `ready`: スケジューラが選択可能
- `running`: 1件だけ作業中。run ID と heartbeat が付く
- `needs_user`: 選択肢や許可が必要。通知して自動候補から外す
- `blocked`: コード/環境/依存等のブロッカー。自動リトライ対象ではない
- `deferred`: ユーザーが後回しにした課題。期限指定と手動再開をサポート
- `done` / `cancelled`: 終端状態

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
- ユーザー判断待ちは再試行回数を消費しない。

## Issue 運用

標準ラベル:

- `devin-ready`: キューに取り込み可能
- `devin-skip`: 同時に付いている場合は取り込み除外
- `severity:blocker`, `severity:critical`, `severity:major`, `severity:minor`
- `priority:urgent`, `priority:high`, `priority:low`

同期は手動:

```powershell
python -m task_queue sync-github --repo C:\devin\kasugai_canvas
```

トークンや認証情報を config / task / prompt / state MD に書かない。`gh` のログイン状態を利用する。
