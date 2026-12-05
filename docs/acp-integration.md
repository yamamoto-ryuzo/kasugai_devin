# Devin ACP 連携

## 役割

ACP は「補助 EXE が必要なときだけ Devin に作業を頼む」接続方式です。KASUGAI Devin の標準運用はメイン AI + 課題処理スキルであり、ACP は必須ではありません。ACP が切れても SQLite キュー、handoff MD、手動スキル処理は継続できます。

現在の Devin CLI は ACP サーバーとして stdio JSON-RPC で起動できます:

```text
devin.exe acp
```

このリポジトリの `task_queue/acp.py` は ACP v1 の initialize / session/new / session/prompt を実装し、Agent の進捗通知を run ログへ記録します。ACP セッションやアカウント認証の細部は Devin CLI 側に委ねます。

## 直接 ACP 実行の条件

- `python -m task_queue run-one --execute` の明示指定が必要。
- `devinExe` の実在確認と Devin へのログインが必要。
- 課題対象リポジトリに未コミット変更がある場合は自動実行せず `blocked` にする。
- 同時実行は1件だけ。
- コマンド許可は狭い allowlist だけ。未承認のコマンド/操作は拒否扱い。
- AI が `needs_user` を返したら通知 MD へ移し、次の課題に進める。
- ACP タイムアウト/切断時は run を中断扱いにし、handoff を更新する。

ACP を通した実作業には、GitHub push、リリース、デプロイ、破壊的操作を含めない。必要な場合は別の人承認ステップを設ける。

## ACP v1 として確認した範囲

Devin 同梱 CLI の `devin.exe acp` に対して initialize が応答することをローカルで確認しました。実課題を ACP 経由で動かす試験は課金・変更の可能性があるため実施していません。`session/new` / `session/prompt` は実装済みですが、実環境の認証、権限プロンプト、結果ファイル作成を含む end-to-end は別途テスト対象です。

## 今後の改善

- GUI から ACP 接続/切断・セッション ID・進捗を表示。
- ACP permission request を GUI の対話型許可へ接続する。現在は安全側に倒し、確認なしで許可せず `needs_user` に退避する。
- 新 ACP 版への追随とプロトコル conformance test。
- セッション再開 (`session/load`) は自動再送で重複作業しないことを確認してから実装する。初期版ではセッションが途切れたら課題状態から安全に再開する。
