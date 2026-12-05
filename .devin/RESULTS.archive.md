# Verification archive

## 2026-12-05 — Rust/Tauri + queue + docs

- `cargo fmt --all -- --check`: passed after formatting.
- `cargo test`: 3 passed (shared schema, priority/dependency selection, atomic claim/run record).
- `cargo build --release`: passed; generated `src-tauri/target/release/kasugai-devin.exe`.
- Built EXE runtime: opened a WebView2 window, WM_CLOSE exited with code 0. `netstat` showed no TCP LISTENING socket for the process while running or after exit.
- `python -m unittest discover -s tests -v`: 12 passed, including CLI claim/heartbeat/finish round trip, RESULTS state preservation, stable UI IDs, and no JS `prompt()` rules.
- HTML docs: 12 pages; local links and nav targets passed; explicit CSS font minimum is 12px; body and navigation backgrounds are white with pale-blue accents.
- Pre-commit: detect-private-key, detect-secrets, bandit, cargo-audit passed; npm audit skipped because no npm lock pair is used by the app.
- Security: baseline contains no findings requiring audit.
- Verify-completion queue sync: four unchecked handoff tasks imported as `origin=verification, severity=major`; states now match the ledger (one `ready`, three `needs_user`), with three unread notifications and no active runs.
- Follow-up bug found and fixed: re-import previously reset non-running tasks to `ready`. Import now preserves existing state/user_note/error; Python regression test passed.
- Tauri UI dialogs use accessible HTML `<dialog>` controls instead of blocking JavaScript `prompt()` calls.
- WebView2 UI Automation reproduced a stuck task-add dialog caused by reading `event.currentTarget` after an awaited invoke. Capturing the form before await fixed it; add -> claim -> finish passed against a temporary DB, and the app had no listening TCP port.
- Stable IDs were added to form controls/actions; queue table is responsive without a viewport-level horizontal scroll bar.
- Final built EXE UIA smoke: add -> claim -> finish persisted one task as `done` and one run as `completed`; window closed normally and the process owned no TCP listener.
- RESULTS/notification UI completion: Rust/Tauri imports unchecked items with stable IDs matching Python's SHA-256 scheme and preserves existing state/user_note. WebView2 UIA imported a temporary task, moved it to `needs_user`, marked its notification read, and SQLite confirmed both state transitions. Four Rust tests and 12 Python tests passed.
- GitHub Issue UI synchronization was split into a `needs_user` follow-up: this worktree has no configured Git remote, so the target GitHub repository cannot be inferred safely. Existing Python `sync-github` remains available.
- DEV/normal instance behavior: `Local\KasugaiDevin.SingleInstance` is shared across debug/release. DEV closes normal via WM_CLOSE and acquires the mutex; normal cannot replace DEV. `RunEvent::Exit` releases the mutex and removes its marker. WebView2 UIA verified both mode display and graceful ownership cleanup with no listener.
- Sidebar UI refinement: title/DEV/refresh moved into the gray left rail; the `確認待ち` group has separate `通知` and `判断待ちの課題` tabs. WebView2 UIA switched Overview, Queue, Notifications, and Waiting Tasks successfully; 15 Python tests passed.

Known user-decision gaps are tracked in `.devin/RESULTS.md`: ACP live session E2E, Task Scheduler registration, NSIS/signing policy, and GitHub repo creation/mapping. Tauri RESULTS import/notifications and DEV-priority single-instance behavior are implemented and UIA-verified.

## 2026-12-05 — Help and needs-user conversation

- In-app Help tab explains intake, queue priority, needs-user handling, handoff, and GitHub Docs status. WebView2 UIA confirmed the content. GitHub Docs remains unconnected because this worktree has no remote and no `kasugai_devin` repository is available in the authenticated account.
- Needs-user tasks expand to show stored task details, `user_note`, notifications, and replies. The UI states that unrelated historical Devin chat transcripts were not saved and cannot be reconstructed.
- Replies are appended to shared SQLite `task_messages`. Sending can either leave the task in `needs_user` or atomically resume it to `ready`; resume marks notifications read. Python worker prompts include the stored note, notifications, and chat messages.
- Isolated WebView2 UIA verified expansion, context/notification display, append-only reply, and reply+resume. SQLite confirmed `ready`, original note preserved, both replies persisted, and no unread task notifications.
- Rust tests: 6 passed. Python/docs tests: 16 passed. Docs links and minimum 12px font passed. Pre-commit security hooks passed.
- Architecture clarification: Tauri organizes the queue, not Devin Sessions. The main AI consumes ready tasks through its orchestration skill; direct ACP session control remains behind the existing needs-user E2E task.

## 2026-12-05 — Repository controls, GitHub staging, and queue counts

- Added a shared `repositories` table; repository selection auto-imports `<repo>/.devin/RESULTS.md`, and the per-repository processing toggle excludes ready tasks in both Rust and Python without deleting them.
- GitHub `sync-github` now stages approved issues into the target repository's RESULTS before normal queue import. GitHub stays an external issue/result ledger; no live GitHub write/report was attempted because owner/repo mapping is still unconfirmed.
- Added Mermaid flow diagrams to `docs/queue-policy.md` and the queue technical manual. The diagram covers repository selection, auto-import, repo pause, priority scheduling, human decisions, main-AI execution, and results reporting.
- The Overview has no Tauri claim action. Rust/Python claim paths enforce one active run; empty replies cannot resume a `needs_user` task.
- Queue count mismatch clarification: queue chips and left navigation use the same selected-repository task snapshot. `RESULTS記載` text is source memo, not SQLite state; action label is now `判断待ちにする`. A refresh generation guard prevents older overlapping requests from overwriting newer counts.
- WebView2 UIA confirmed the current screen shows `0 回答待ち` in the queue and `判断待ち課題、0件` in navigation. Full-width table measured 1646px with the issue column at 610px on the test display.
- Verification: `cargo fmt --all -- --check`, 6 Rust tests, 20 Python tests, 8 docs tests, `node --check src/app.js`, release build, `git diff --check`, and all pre-commit security hooks passed.
- Shared queue at handoff: 4 ready, 1 running, 6 done, 0 needs_user, 0 unread. `R-d815c6faea9d` (Overview) was finalized and repository-control task `results-b825c8946f7f` was marked done after verification. `R-1796444955291-1` remains running with blank `session_id`, `pid`, and prompt path. It is not verified as a Devin Session and needs user direction before requeue/interruption.

## 2026-12-05 — RESULTS-ledger verification

- Commit `863f55d` makes each repository `.devin/RESULTS.md` authoritative for issue existence, standard state, and completion; the EXE aggregates repositories while SQLite remains the scheduling/runtime projection.
- Verification confirmed 7 Rust tests, 22 Python/docs tests, release build, JavaScript syntax check, and pre-commit security hooks pass. The GitHub result-comment path was tested with mocked `gh` responses; no external GitHub API was called.
- Post-commit audit found the existing DEV process PID 7432 still running. The updated WebView2 behavior has not been interaction-tested because replacing or stopping the user-requested running app requires explicit approval. This remains a `needs_user` follow-up in `.devin/RESULTS.md`.
- Existing human decisions (GitHub owner/repo mapping, ambiguous run `R-1796444955291-1`, ACP E2E, Task Scheduler, and NSIS/signing) remain open and were not modified.

## 2026-12-05 — Strict RESULTS SSOT

- Replaced persistent task storage with process-local SQLite projections in Python and Rust/Tauri. Registered repositories are reloaded from `.devin/RESULTS.md`; `repositories.json` stores only repo registration/processing configuration. Existing queue databases were neither read, changed, nor deleted.
- Persisted task IDs, state, attempts/errors, run metadata, notifications, user replies, and GitHub report markers in each task's `Devin管理:` JSON; all updates write back to that repo's RESULTS. Updated orchestration skills, README, AGENTS, and user/technical docs.
- Verification: Python/docs 23 tests, Rust 8 tests, release build, JS syntax, docs links/font scan, pre-commit security hooks, and isolated WebView2 UIA (import, history, reply, resume, notification read) passed. UIA process closed normally; its state directory contains only `repositories.json`, with no `queue.sqlite3`. GitHub APIs were not called.

## 2026-12-05 — Verify completion, commit, and DEV launch

- Re-read `.devin/RESULTS.md` and cross-checked the conversation's priority/low-load orchestration, skill execution, Tauri/WebView2 behavior, handoff, UI organization, GitHub-through-RESULTS flow, SSOT, commit, and DEV launch records.
- Re-ran `cargo fmt --all -- --check`, `cargo test` (8 passed), `cargo build --release`, Python/docs tests (23 passed), `node --check src/app.js`, and `pre-commit run --all-files`; all passed.
- Commit `17e880a` (`fix: make RESULTS the sole task source of truth`) exists. Worktree was clean after commit before this audit's RESULTS/handoff bookkeeping.
- DEV debug EXE PID `26608` remains running with the DEV badge. Default state has no registered repositories, so the app opens to an empty repository list until one is added.
- Remaining items are explicitly marked `needs_user`: GitHub Docs/Issue owner-repo mapping, real ACP E2E authorization, Task Scheduler registration choice, and installer/signing policy. No external API, live Devin session, or persistent scheduler task was started.

## 2026-12-05 — RESULTS reimport investigation (false alarm closed)

- Suspected bug "reimport does not reflect RESULTS state changes" was disproven: the raw mouse-coordinate click used in verification missed the button due to DPI virtualization. Using the UIA InvokePattern on `import-results` synced correctly: queue showed 6 tasks / 5 needs_user and the toast `RESULTS から 30件を同期しました`, matching the ledger. No app code change was needed.

## 2026-12-05 — GitHub repository created and pushed

- Created public repo `yamamoto-ryuzo/kasugai_devin` (https://github.com/yamamoto-ryuzo/kasugai_devin) via `gh repo create --public --source . --remote origin --push`; visibility mirrors the other public kasugai-family repos.
- Remote `origin/master` matches local HEAD. The owner/repo mapping for GitHub Docs help and Issue sync is now fixed as `yamamoto-ryuzo/kasugai_devin`; those two ledger items moved from `needs_user` to `ready`.

## 2026-12-05 — GitHub Pages enabled

- Enabled Pages on `yamamoto-ryuzo/kasugai_devin`: source `master` `/docs`, legacy build. Added `docs/.nojekyll` so HTML manuals are served as-is (the first Jekyll build errored; `.nojekyll` build succeeded).
- Verified live: https://yamamoto-ryuzo.github.io/kasugai_devin/ returns HTTP 200 with the correct title; `nav.js`, `style.css`, `use/1-6-GUIとACP.html`, `tech/1-2-キュー仕様.html` all return 200.
- README now links to the Pages manual both in the header and in the documentation section. Commits `c9ab062` and `c1bbc78` pushed.

## 2026-12-05 — Help GitHub Docs connection verified; parallel-worker commit incident

- Help screen GitHub Docs connection (commit `ed26acd`): fixed-URL link opens the Pages manual via Tauri opener. Verified end-to-end with UIA on rebuilt DEV (PID 33472): invoking `github-docs-link` opened Chrome showing `KASUGAI Devin — 課題解決オーケストレーション` from GitHub Pages. Rust 8 + Python/docs 29 tests, release build, pre-commit all pass.
- Incident: while a parallel Devin session was implementing the running task `R-2ef3876b4a5b` (auto-registering session tasks into RESULTS), this session committed `ed26acd`, which swept up that worker's in-progress `task_queue/` files (rate_limit.py, runner/scheduler/store changes). The committed state passes all 29 tests, so master is coherent but contains feature work still in progress under a misleading single-purpose commit message. No force-push/history rewrite performed. Mitigation recorded as a new ledger task: check RESULTS for running claims before any commit/push.
- Coordination decision: this session stopped touching git/task implementation while the parallel worker holds the running claim. Ledger updates (help-docs completion, incident note) were applied with surgical edits only.
