# KASUGAI Devin 開発ルール

## 製品構成

- 配布アプリの正本は `src-tauri/` の Rust + Tauri v2。Windows UI は Microsoft WebView2 を使う。
- `src/` は Tauri WebView UI。UI/IPC の権限は `src-tauri/capabilities/` と CSP を最小限に保つ。
- `task_queue/` は既存 skills と CLI の互換アダプター。課題状態の正本は各 repo の `.devin/RESULTS.md` のみ。SQLite は process-local の再構成可能な projection に限り、queue.sqlite3 を作成・参照しない。
- `docs/index.html` がユーザーマニュアルの入口。`docs/nav.js` が章立ての正本。

## Queue invariants

- ユーザー課題は verification 課題より先。verification 課題は blocker > critical > major > minor。
- needs_user / blocked / deferred / 未完了依存を次候補にしない。
- rate limit / 利用上限の待機指示がある課題は即時再試行せず、指定待機時間 + `rateLimitBufferSec`(既定600秒)の `defer_until` まで候補から外す。期限後は優先順位を変えず、`resume-due` / Task Scheduler / 通常スケジューラで再開する。
- claim は単一プロセス内の一時 projection で原子的に行う。タスクは既定で逐次処理し、別プロセス間の状態同期は `.devin/RESULTS.md` を再読込して行う。
- `repositories.enabled=0` の repo は ready 課題を保持したまま Rust/Python 両方の候補から除外する。repo 選択時は `<repo>/.devin/RESULTS.md` を取り込む。
- 各 repo の `.devin/RESULTS.md` が課題・状態・会話・run/試行・通知・完了の唯一の管理データSSOT。`Devin管理:` 行はUI/skill間の機械可読メタデータであり、課題行と同じファイル内に保存する。EXE/CLI は起動・同期時に読み込み、変更を同じファイルへ書き戻す。
- GitHub は課題/結果の外部台帳。GitHub Issue は repo の RESULTS に記録してから共通キュー規則で処理し、GitHub へは完了結果だけを報告する。Tauri は Devin Session を直接起動しない。
- SQLite の task/run/notification/message table はプロセス内でのみ使う一時projectionで、閉じれば破棄する。永続 task DB やPython/Rust間のschema共有を追加しない。
- `repositories.json` は登録repoと処理許可のアプリ設定、`KASUGAI_DEVIN_STATE_DIR` はその設定・handoff・ログの保存先であり、課題状態の正本にしない。

## Process / port lifecycle

- Tauri UI は Tauri IPC を使い、ローカル TCP/HTTP listener を開かない。ポートを必要としない構成を維持する。
- DEV / 通常の両モードは同じ Windows named mutex を使い、複数起動しない。通常起動中に DEV を起動した場合だけ通常ウィンドウへ `WM_CLOSE` を送り、DEV が mutex を引き継ぐ。DEV 起動中の通常起動は終了し、DEV を置き換えない。
- DEV は `cargo run` / debug build、または `KASUGAI_DEVIN_MODE=dev` / `--dev` で判定し、タイトル横に赤い `DEV` badge を表示する。ポートは設けず、両モードで同一の Tauri IPC 経路を使う。
- 終了時にはアプリが明示的に起動した管理対象 child process だけを停止する。
- ポート番号を調べて無関係な別アプリを kill しない。別プロセスを導入する場合は ownership を保持し、終了 hook から cleanup する。

## Docs / visual rules

- 使い方は `docs/use/N-N-名前.html`、内部仕様は `docs/tech/N-N-名前.html` に分ける (KASUGAI Canvas の docs 構造を参考)。
- ページとナビゲーションの背景は白。メリハリの着色は薄い青系。文字は最小12px。
- `docs-manual` skill のリンク検査・文字サイズ検査を通す。

## 検証

```powershell
cd src-tauri
cargo fmt --all -- --check
cargo test
cargo build --release
cd ..
python -m unittest discover -s tests -v
python -m pre_commit run --files ...
```

Rust schema/priority changes need Rust tests. Python CLI changes need Python tests. Tauri UI changes need a WebView2 launch/interaction check when a desktop session is available.
