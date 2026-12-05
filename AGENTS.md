# KASUGAI Devin 開発ルール

## 製品構成

- 配布アプリの正本は `src-tauri/` の Rust + Tauri v2。Windows UI は Microsoft WebView2 を使う。
- `src/` は Tauri WebView UI。UI/IPC の権限は `src-tauri/capabilities/` と CSP を最小限に保つ。
- `task_queue/` は既存 skills と CLI の互換アダプター。Rust UI と同じ SQLite schema と DB path を使い、別キューを作らない。
- `docs/index.html` がユーザーマニュアルの入口。`docs/nav.js` が章立ての正本。

## Queue invariants

- ユーザー課題は verification 課題より先。verification 課題は blocker > critical > major > minor。
- needs_user / blocked / deferred / 未完了依存を次候補にしない。
- claim は SQLite transaction で原子的に行う。タスクは既定で逐次処理。
- `repositories.enabled=0` の repo は ready 課題を保持したまま Rust/Python 両方の候補から除外する。repo 選択時は `<repo>/.devin/RESULTS.md` を取り込む。
- 各 repo の `.devin/RESULTS.md` が課題一覧・標準状態・完了記録の正本。EXE は登録 repo の RESULTS を一画面へ集約し、追加/状態変更/完了を該当 RESULTS へ書き戻す。共有 SQLite は優先順位計算・原子的 claim・実行履歴/通知のための scheduler projection/cache であり、独立した課題台帳にしない。
- GitHub は課題/結果の外部台帳。GitHub Issue は repo の RESULTS に記録してから共通キュー規則で処理し、GitHub へは完了結果だけを報告する。Tauri は Devin Session を直接起動しない。
- `task_queue/store.py` の schema が Python/Rust 間 SQLite 互換の基準。変更時は両実装を同じ migration に合わせ、相互読み書きテストを追加する。
- `KASUGAI_DEVIN_STATE_DIR` で両実装共通の state directory を切り替える。

## Process / port lifecycle

- Tauri UI は Tauri IPC を使い、ローカル TCP/HTTP listener を開かない。ポートを必要としない構成を維持する。
- DEV / 通常の両モードは同じ Windows named mutex と SQLite state を使い、複数起動しない。通常起動中に DEV を起動した場合だけ通常ウィンドウへ `WM_CLOSE` を送り、DEV が mutex を引き継ぐ。DEV 起動中の通常起動は終了し、DEV を置き換えない。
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
