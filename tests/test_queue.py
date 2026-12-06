from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace

from task_queue.__main__ import cmd_watch
from task_queue.config import db_path, handoff_path, load_config
from task_queue.github_sync import sync_repo
from task_queue.handoff import build_handoff
from task_queue.github_sync import report_completed_result
from task_queue.models import Task, lineage_root_id
from task_queue.results_io import append_task_to_results, import_results, parse_results_md, results_task_id, sync_task_to_results
from task_queue.rate_limit import rate_limit_retry_delay_seconds
from task_queue.runner import build_worker_prompt, prepare_prompt
from task_queue.scheduler import eligible_tasks, next_task
from task_queue.store import TaskStore
from task_queue.worker_control import TASK_WORKER_PROMPT_MARKER, task_worker_control_line
from task_queue.worker_session import build_worker_launch_command


class QueueTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.store = TaskStore(self.root / "queue.sqlite3")

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def add(self, task_id: str, *, origin="user", severity="none", **kwargs):
        repo = kwargs.pop("repo", str(self.root))
        return self.store.add_task(
            id=task_id,
            title=task_id,
            repo=repo,
            origin=origin,
            severity=severity,
            state=kwargs.pop("state", "ready"),
            **kwargs,
        )

    def test_priority_user_before_verification_and_severity_order(self):
        self.add("v-minor", origin="verification", severity="minor")
        self.add("v-major", origin="verification", severity="major")
        self.add("v-blocker", origin="verification", severity="blocker")
        self.add("u-normal")
        self.add("u-urgent", metadata={"urgent": True})

        self.assertEqual(
            [task.id for task in eligible_tasks(self.store)],
            ["u-urgent", "u-normal", "v-blocker", "v-major", "v-minor"],
        )

    def test_user_needed_and_dependencies_are_not_selected(self):
        self.add("waiting", state="needs_user")
        self.add("dependent", depends_on=["parent"])
        self.add("parent", state="ready")

        self.assertEqual(next_task(self.store).id, "parent")

        self.store.set_state("parent", "done")
        self.assertEqual(next_task(self.store).id, "dependent")

    def test_start_run_rejects_a_second_active_queue_run(self):
        first = self.add("first-run")
        second = self.add("second-run")
        self.store.start_run(first.id)

        with self.assertRaisesRegex(RuntimeError, "another queue run"):
            self.store.start_run(second.id)

        self.assertEqual(self.store.get(second.id).state, "ready")

    def test_paused_repository_is_excluded_from_ready_candidates(self):
        paused = self.add("paused-repo-task", repo=str(self.root / "paused"))
        active = self.add("active-repo-task", repo=str(self.root / "active"))
        self.store.set_repository_enabled(paused.repo, False)

        self.assertEqual([task.id for task in eligible_tasks(self.store)], [active.id])

    def test_repository_registry_write_merges_repos_added_by_another_process(self):
        registry = self.root / "repositories.json"
        repo_a = str(self.root / "repo-a")
        repo_b = str(self.root / "repo-b")
        self.store.register_repository(repo_a)
        registry.write_text(json.dumps({
            "version": 1,
            "repositories": [
                {"repo": repo_a, "enabled": True},
                {"repo": repo_b, "enabled": True},
            ],
        }), encoding="utf-8")

        self.store.set_repository_enabled(repo_a, True)
        data = json.loads(registry.read_text(encoding="utf-8"))
        self.assertEqual(
            {item["repo"] for item in data["repositories"]},
            {repo_a, repo_b},
        )

    def test_github_issue_is_staged_in_repo_results_before_queue_import(self):
        repo = self.root / "github-target"
        repo.mkdir()
        issue = {
            "number": 42,
            "title": "GitHub request",
            "body": "Keep this local detail",
            "labels": [{"name": "devin-ready"}, {"name": "severity:major"}],
            "url": "https://github.com/example/project/issues/42",
        }
        with patch("task_queue.github_sync.shutil.which", return_value="gh"), patch(
            "task_queue.github_sync.subprocess.check_output",
            return_value=json.dumps([issue]),
        ):
            imported = sync_repo(
                self.store, github_repo="example/project", local_repo=str(repo)
            )

        results = (repo / ".devin" / "RESULTS.md").read_text(encoding="utf-8")
        self.assertIn("[github_repo:example/project] [github_number:42]", results)
        self.assertIn("Keep this local detail", results)
        self.assertEqual(len(imported), 1)
        self.assertEqual(imported[0].github_number, 42)
        self.assertEqual(imported[0].repo, str(repo))

    def test_waiting_task_requires_reply_and_preserves_original_note(self):
        task = self.add("waiting-reply", state="needs_user")
        self.store.set_state(task.id, "needs_user", user_note="Original question")

        with self.assertRaisesRegex(ValueError, "user reply is required"):
            self.store.set_state(task.id, "ready")
        self.assertEqual(self.store.get(task.id).state, "needs_user")

        self.store.set_state(task.id, "ready", user_note="Answer")
        resumed = self.store.get(task.id)
        self.assertEqual(resumed.state, "ready")
        self.assertEqual(resumed.user_note, "Original question")
        self.assertEqual(
            [message["body"] for message in self.store.task_conversation(task.id) if message["speaker"] == "user"],
            ["Answer"],
        )

    def test_results_import_tags_and_deduplicates(self):
        results = self.root / ".devin" / "RESULTS.md"
        results.parent.mkdir(parents=True)
        results.write_text(
            "# RESULTS\n\n## 未完了の課題\n"
            "- [ ] [origin:verification] [severity:blocker] 描画が止まる\n"
            "  - 状況: 調査中\n"
            "  - メモ: 小さいレイヤで再現\n"
            "  - 詳細: 1行目の再現手順\n"
            "  - 詳細: 2行目の期待結果\n"
            "- [ ] [origin:user] 表示名の調整\n"
            "  - 状況: 未着手\n\n## 完了した課題\n",
            encoding="utf-8",
        )
        parsed = parse_results_md(results, str(self.root))
        self.assertEqual(len(parsed), 2)
        self.assertEqual(parsed[0].origin, "verification")
        self.assertEqual(parsed[0].severity, "blocker")
        self.assertIn("小さいレイヤ", parsed[0].description)
        self.assertIn("1行目の再現手順", parsed[0].description)
        self.assertIn("2行目の期待結果", parsed[0].description)
        self.assertEqual(parsed[1].origin, "user")
        self.assertEqual(parsed[0].id, parse_results_md(results, str(self.root))[0].id)

        imported = import_results(self.store, results, str(self.root))
        self.assertEqual(len(imported), 2)
        waiting_id, deferred_id = imported[0].id, imported[1].id
        self.store.set_state(waiting_id, "needs_user", user_note="回答待ち")
        self.store.set_state(deferred_id, "deferred", user_note="後日確認")
        self.assertEqual(len(import_results(self.store, results, str(self.root))), 2)
        self.assertEqual(len(self.store.list_tasks()), 2)
        self.assertEqual(self.store.get(waiting_id).state, "needs_user")
        self.assertEqual(self.store.get(waiting_id).user_note, "回答待ち")
        self.assertEqual(self.store.get(deferred_id).state, "deferred")

    def test_results_append_does_not_write_trailing_whitespace_for_blank_details(self):
        repo = self.root / "blank-detail-repo"
        repo.mkdir()
        title = "blank detail round trip"
        task = Task(
            id=results_task_id(str(repo), title),
            title=title,
            repo=str(repo),
            state="ready",
            origin="user",
            severity="none",
            description="prompt_id: \n\nユーザー入力:\n確認して",
        )
        append_task_to_results(task)
        content = (repo / ".devin" / "RESULTS.md").read_text(encoding="utf-8")
        self.assertFalse(any(line.endswith((" ", "\t")) for line in content.splitlines()))
        parsed = parse_results_md(repo / ".devin" / "RESULTS.md", str(repo))
        self.assertIn("prompt_id:", parsed[0].description)
        self.assertIn("ユーザー入力:", parsed[0].description)
        self.assertIn("確認して", parsed[0].description)

    def test_results_ledger_drives_states_and_receives_completion(self):
        repo = self.root / "ledger-repo"
        repo.mkdir()
        title = "Ledger-owned task"
        task = Task(
            id=results_task_id(str(repo), title),
            title=title,
            repo=str(repo),
            state="ready",
            origin="user",
            severity="none",
            description="Long implementation detail that belongs in archive-oriented history",
            source_ref="src/example.py",
        )
        path = repo / ".devin" / "RESULTS.md"
        append_task_to_results(task)
        self.store.upsert_task(task)
        self.store.set_state(task.id, "needs_user", user_note="Choose A or B")
        self.assertIn("状況: needs_user", path.read_text(encoding="utf-8"))
        self.assertEqual(import_results(self.store, path, str(repo))[0].state, "needs_user")

        result_json = repo / ".devin" / "archive-result.json"
        result_json.write_text(json.dumps({
            "status": "success",
            "summary": "tests passed",
            "verification": "python -m unittest: OK",
            "files": ["src/example.py"],
        }), encoding="utf-8")
        stored = self.store.get(task.id)
        stored.metadata["_runs"] = [{
            "run_id": "R-archive",
            "status": "completed",
            "finished_at": "2026-01-02T03:04:05+00:00",
            "result_path": str(result_json),
            "summary": "tests passed",
        }]
        self.store.upsert_task(stored)

        self.store.set_state(task.id, "done", summary="tests passed")
        content = path.read_text(encoding="utf-8")
        self.assertIn("## 完了した課題", content)
        self.assertIn("- [x]", content)
        self.assertIn("検証: tests passed", content)
        self.assertIn("アーカイブ: .devin/RESULTS.archive.md", content)
        self.assertNotIn("Long implementation detail", content)
        self.assertEqual(self.store.get(task.id).state, "done")
        archive = (repo / ".devin" / "RESULTS.archive.md").read_text(encoding="utf-8")
        self.assertIn("| 日付 | 課題ID | 課題名 | 状態 | 主な修正 | 検証 | 関連ファイル |", archive)
        self.assertIn(f"| `{task.id}` |", archive)
        self.assertIn("Ledger-owned task", archive)
        self.assertIn("tests passed", archive)
        self.assertIn("src/example.py", archive)
        self.assertNotIn("現在記録なし", archive)

        path.write_text(content.rstrip() + "\n\n完了済みの履歴は `.devin/RESULTS.archive.md` を参照。\n", encoding="utf-8")
        parsed = parse_results_md(path, str(repo))
        self.assertEqual(parsed[0].title, title)

        sync_task_to_results(task, state="done", summary="tests passed\nsecond verification line")
        rewritten = path.read_text(encoding="utf-8")
        self.assertIn("検証: tests passed / second verification line", rewritten)
        self.assertNotIn("\n検証:", rewritten)
        self.assertLess(rewritten.index("- [x]"), rewritten.index("完了済みの履歴"))
        self.assertLess(rewritten.index("- Devin管理"), rewritten.index("完了済みの履歴"))
        archive = (repo / ".devin" / "RESULTS.archive.md").read_text(encoding="utf-8")
        self.assertEqual(archive.count(f"| `{task.id}` |"), 1)

    def test_github_result_report_is_explicit_and_idempotent(self):
        task = self.add(
            "gh-example-project-42",
            state="ready",
            github_repo="example/project",
            github_number=42,
        )
        run_id = self.store.start_run(task.id)
        self.store.finish_run(run_id, "completed", summary="Verified locally")
        self.store.set_state(task.id, "done", summary="Verified locally")
        with patch("task_queue.github_sync.shutil.which", return_value="gh"), patch(
            "task_queue.github_sync.subprocess.check_output", return_value='{"comments":[],"state":"OPEN"}'
        ), patch("task_queue.github_sync.subprocess.check_call") as post:
            result = report_completed_result(self.store, task.id)
        self.assertTrue(result["reported"])
        self.assertTrue(result["closed"])
        self.assertEqual(post.call_count, 2)
        comment_command = post.call_args_list[0].args[0]
        close_command = post.call_args_list[1].args[0]
        self.assertIn("comment", comment_command)
        self.assertIn("Verified locally", comment_command[-1])
        self.assertIn("close", close_command)
        self.assertIn("Verified locally", close_command[-1])
        results_text = (Path(task.repo) / ".devin" / "RESULTS.md").read_text(encoding="utf-8")
        self.assertIn(f"GitHub報告: コメント送信済 / Issue close済 (run `{run_id}`)", results_text)

        marker = f"<!-- kasugai-devin-result:{run_id} -->"
        results_path = Path(task.repo) / ".devin" / "RESULTS.md"
        results_path.write_text(
            results_path.read_text(encoding="utf-8").replace(" / Issue close済", ""),
            encoding="utf-8",
        )
        with patch("task_queue.github_sync.shutil.which", return_value="gh"), patch(
            "task_queue.github_sync.subprocess.check_output",
            return_value=json.dumps({"comments": [{"body": marker}], "state": "OPEN"}),
        ), patch("task_queue.github_sync.subprocess.check_call") as post:
            result = report_completed_result(self.store, task.id)
        self.assertFalse(result["reported"])
        self.assertTrue(result["closed"])
        post.assert_called_once()
        self.assertIn("close", post.call_args.args[0])
        self.assertIn("Issue close済", results_path.read_text(encoding="utf-8"))

        with patch("task_queue.github_sync.shutil.which", return_value="gh"), patch(
            "task_queue.github_sync.subprocess.check_output",
            return_value=json.dumps({"comments": [{"body": marker}], "state": "CLOSED"}),
        ), patch("task_queue.github_sync.subprocess.check_call") as post:
            result = report_completed_result(self.store, task.id)
        self.assertFalse(result["reported"])
        self.assertFalse(result["closed"])
        post.assert_not_called()

    def test_rate_limit_wait_is_detected_and_buffered(self):
        self.assertEqual(
            rate_limit_retry_delay_seconds("Rate limit reached. Please try again in 45 minutes."),
            45 * 60 + 600,
        )
        self.assertEqual(
            rate_limit_retry_delay_seconds("429 Too Many Requests\nRetry-After: 120"),
            120 + 600,
        )
        self.assertEqual(
            rate_limit_retry_delay_seconds("利用上限に達しました。30分後に再試行してください"),
            30 * 60 + 600,
        )
        self.assertIsNone(rate_limit_retry_delay_seconds("Rate limit reached. Try again later."))
        self.assertIsNone(rate_limit_retry_delay_seconds(" ordinary failure in 5 minutes "))

    def test_rate_limit_retry_is_hidden_until_due_and_marked_for_auto_resume(self):
        task = self.add("rate-limited")
        self.store.schedule_rate_limit_retry(task.id, wait_seconds=60, error="Rate limit; try again in 60 seconds")

        scheduled = self.store.get(task.id)
        self.assertEqual(scheduled.state, "ready")
        self.assertTrue(scheduled.defer_until.endswith("Z"))
        self.assertGreater(datetime.fromisoformat(scheduled.defer_until.replace("Z", "+00:00")), datetime.now().astimezone())
        self.assertEqual(scheduled.metadata["_rate_limit_retry"]["wait_seconds"], 60)
        self.assertEqual(next_task(self.store), None)

        scheduled.defer_until = "2000-01-01T00:00:00Z"
        self.store.upsert_task(scheduled)
        self.assertEqual(next_task(self.store).id, task.id)

    def test_rate_limit_retry_round_trips_through_results(self):
        task = self.add("rate-limit-results")
        self.store.schedule_rate_limit_retry(task.id, wait_seconds=60, error="Rate limit; try again in 60 seconds")
        results = (Path(task.repo) / ".devin" / "RESULTS.md").read_text(encoding="utf-8")
        self.assertIn('"defer_until"', results)
        self.assertIn('"_rate_limit_retry"', results)

        parsed = parse_results_md(Path(task.repo) / ".devin" / "RESULTS.md", task.repo)[0]
        self.assertEqual(parsed.defer_until, self.store.get(task.id).defer_until)
        self.assertEqual(parsed.metadata["_rate_limit_retry"]["buffer_seconds"], 600)

    def test_handoff_includes_next_and_user_waiting(self):
        self.add("next-task")
        waiting = self.add("ask-user")
        self.store.set_state(waiting.id, "needs_user", user_note="A/B のどちらか選択")
        text = build_handoff(self.store, reason="test")
        self.assertIn("次に実行すべき課題", text)
        self.assertIn("next-task", text)
        self.assertIn("A/B のどちらか選択", text)
        self.assertIn("1課題専用 worker session", text)
        self.assertIn("handoff --reason context-rotation", text)

    def test_task_conversation_is_persisted_and_included_in_worker_prompt(self):
        task = self.add(
            "chat-task",
            state="needs_user",
            description="確認したい内容",
            user_note="A/B のどちらですか",
        )
        self.store.notify("選択肢を回答してください", task_id=task.id, level="needs_user")
        self.store.add_task_message(task.id, "B を選択します")
        conversation = self.store.task_conversation(task.id)
        self.assertEqual(len(conversation), 2)
        bodies = {entry["body"] for entry in conversation}
        self.assertEqual(bodies, {"選択肢を回答してください", "B を選択します"})

        self.store.set_state(task.id, "ready")
        run_dir, prompt_path, _ = prepare_prompt(task, {"stateDir": str(self.root)}, conversation=conversation)
        prompt = Path(prompt_path).read_text(encoding="utf-8")
        self.assertIn("A/B のどちらですか", prompt)
        self.assertIn("B を選択します", prompt)

    def test_watchdog_requeues_stale_run_and_writes_handoff(self):
        task = self.add("stale-task")
        run_id = self.store.start_run(task.id)
        old = "2000-01-01T00:00:00+00:00"
        self.store.update_run(run_id, heartbeat_at=old)
        cfg_path = self.root / "config.json"
        state_dir = self.root / "state"
        cfg_path.write_text(json.dumps({
            "stateDir": str(self.root),
            "heartbeatTimeoutSec": 1,
        }), encoding="utf-8")
        cfg = load_config(str(cfg_path))

        cmd_watch(SimpleNamespace(), cfg)

        reopened = TaskStore(self.root / "queue.sqlite3")
        self.assertEqual(reopened.get(task.id).state, "ready")
        run = reopened.find_run(run_id)
        self.assertEqual(run["status"], "stalled")
        self.assertTrue(handoff_path(cfg).exists())
        self.assertEqual(len(reopened.unread_notifications()), 1)

    def test_task_store_is_rebuilt_from_results_without_queue_database(self):
        task = self.add("only-in-results")
        expected_db = self.root / "queue.sqlite3"
        self.assertFalse(expected_db.exists())

        reopened = TaskStore(expected_db)
        restored = reopened.get(task.id)
        self.assertIsNotNone(restored)
        self.assertEqual(restored.state, "ready")
        self.assertFalse(expected_db.exists())
        self.assertIn("only-in-results", (task.repo and (Path(task.repo) / ".devin" / "RESULTS.md").read_text(encoding="utf-8")))
        reopened.close()

    def test_cli_claim_heartbeat_and_finish_round_trip(self):
        cfg = self.root / "config.json"
        cfg.write_text(json.dumps({
            "stateDir": str(self.root),
            "heartbeatTimeoutSec": 1200,
        }), encoding="utf-8")
        repo = self.root / "target-repo"
        repo.mkdir()

        def cli(*args):
            return json.loads(subprocess.check_output(
                [sys.executable, "-m", "task_queue", "--config", str(cfg), *args],
                cwd=Path(__file__).resolve().parents[1],
                text=True,
                encoding="utf-8",
            ))

        cli("add", "CLI smoke task", "--repo", str(repo), "--description", "round trip")
        claim = cli("claim-next")
        self.assertEqual(claim["status"], "claimed")
        self.assertTrue(Path(claim["prompt"]).exists())
        self.assertTrue(Path(claim["handoff"]).exists())

        cli("heartbeat", "--run-id", claim["run_id"])
        Path(claim["result_json"]).write_text(json.dumps({
            "status": "success",
            "summary": "CLI round trip passed",
            "verification": "python -m unittest targeted test: ok",
            "files": ["task_queue/example.py"],
        }), encoding="utf-8")
        cli("finish-run", claim["run_id"], "--status", "completed", "--summary", "CLI round trip passed")

        status = cli("status")
        self.assertEqual(status["summary"]["done"], 1)
        self.assertEqual(status["active_runs"], [])
        archive = (repo / ".devin" / "RESULTS.archive.md").read_text(encoding="utf-8")
        self.assertIn("CLI smoke task", archive)
        self.assertIn("CLI round trip passed", archive)
        self.assertIn("python -m unittest targeted test: ok", archive)
        self.assertIn("task_queue/example.py", archive)
        results = (repo / ".devin" / "RESULTS.md").read_text(encoding="utf-8")
        self.assertIn("アーカイブ: .devin/RESULTS.archive.md", results)
        self.assertIn('"_active_run_id":""', results)
        self.assertNotIn("詳細: round trip", results)


    def test_worker_launch_command_uses_cwd_workspace_not_positional_directories(self):
        prompt = self.root / "worker-prompt.md"
        target = self.root / "target-repo"
        queue_repo = self.root / "queue-repo"
        target.mkdir()
        queue_repo.mkdir()
        command = build_worker_launch_command(
            {"devinExe": "devin"},
            prompt,
            target,
        )
        if os.name == "nt":
            self.assertEqual(
                command,
                ["cmd.exe", "/c", "start", "KASUGAI Devin worker", "/D", str(target.resolve()), "devin", "--prompt-file", str(prompt.resolve())],
            )
        else:
            self.assertEqual(command, ["devin", "--prompt-file", str(prompt.resolve())])
        self.assertNotIn(str(queue_repo.resolve()), command)

    def test_dedicated_worker_prompt_carries_control_run_and_resume_commands(self):
        task = self.add("worker-prompt-task")
        prompt = build_worker_prompt(
            task,
            self.root / "run-dir",
            self.root / "handoff.md",
            run_id="R-worker",
            launcher="LAUNCHER",
        )

        self.assertEqual(prompt.splitlines()[0], task_worker_control_line(task.id, "R-worker"))
        self.assertIn("LAUNCHER heartbeat --run-id R-worker", prompt)
        self.assertIn("LAUNCHER finish-run R-worker --status completed", prompt)
        self.assertIn("LAUNCHER resume-task worker-prompt-task", prompt)
        self.assertIn("claim-next` で別課題を取得せず", prompt)
        self.assertIn("--parent-task-id worker-prompt-task", prompt)

    def test_cli_claim_launch_worker_failure_requeues_task(self):
        cfg = self.root / "config.json"
        missing = self.root / "missing-devin.exe"
        state = self.root / "state"
        cfg.write_text(json.dumps({
            "stateDir": str(state),
            "devinExe": str(missing),
            "heartbeatTimeoutSec": 1200,
        }), encoding="utf-8")
        repo = self.root / "launch-target"
        repo.mkdir()

        def cli(*args):
            return json.loads(subprocess.check_output(
                [sys.executable, "-m", "task_queue", "--config", str(cfg), *args],
                cwd=Path(__file__).resolve().parents[1],
                text=True,
                encoding="utf-8",
            ))

        cli("add", "Launch worker task", "--repo", str(repo), "--description", "dedicated session")
        claim = cli("claim-next", "--launch-worker", "--launch-timeout", "0")

        self.assertEqual(claim["status"], "launch-failed")
        self.assertEqual(claim["state"], "ready")
        self.assertIn("worker session launch failed", claim["error"])
        prompt = Path(claim["prompt"]).read_text(encoding="utf-8")
        self.assertTrue(prompt.startswith(TASK_WORKER_PROMPT_MARKER))
        self.assertIn(claim["run_id"], prompt.splitlines()[0])

        status = cli("status")
        self.assertEqual(status["active_runs"], [])
        self.assertEqual(status["summary"]["ready"], 1)
        journal = state / "runs" / "journal" / f"{claim['run_id']}.json"
        self.assertEqual(json.loads(journal.read_text(encoding="utf-8"))["status"], "interrupted")

    def test_sync_preserves_file_run_metadata_against_stale_writer(self):
        from task_queue.results_io import sync_task_to_results
        task = self.add("stale-writer-task")
        run_id = self.store.start_run(task.id)
        results_path = Path(task.repo) / ".devin" / "RESULTS.md"
        self.assertIn(run_id, results_path.read_text(encoding="utf-8"))

        # A stale projection without any run metadata must not erase the
        # run history or active run pointer already stored in the ledger.
        stale = self.store.get(task.id)
        stale.metadata = {}
        sync_task_to_results(stale, state="running")
        content = results_path.read_text(encoding="utf-8")
        self.assertIn(run_id, content)
        self.assertIn('"_active_run_id"', content)

        # A fresher incoming record must still win for the same run.
        self.store.finish_run(run_id, "completed", summary="done")
        content = results_path.read_text(encoding="utf-8")
        self.assertIn('"status":"completed"', content)

    def test_results_reimport_does_not_overwrite_fresher_run_projection(self):
        task = self.add("stale-results-import")
        run_id = self.store.start_run(task.id)
        results_path = Path(task.repo) / ".devin" / "RESULTS.md"
        stale_results = results_path.read_text(encoding="utf-8")

        fresh_heartbeat = "2099-01-01T00:00:00+00:00"
        self.store.update_run(run_id, heartbeat_at=fresh_heartbeat, summary="fresh progress")
        self.assertEqual(self.store.find_run(run_id)["summary"], "fresh progress")

        # Simulate another writer restoring an older RESULTS snapshot, then the
        # long-lived queue process importing that stale ledger again.
        results_path.write_text(stale_results, encoding="utf-8")
        import_results(self.store, results_path, task.repo)

        restored = self.store.find_run(run_id)
        self.assertEqual(restored["status"], "running")
        self.assertEqual(restored["heartbeat_at"], fresh_heartbeat)
        self.assertEqual(restored["summary"], "fresh progress")

    def test_cli_finish_run_recovers_run_metadata_wiped_by_worker_edit(self):
        cfg = self.root / "config.json"
        cfg.write_text(json.dumps({
            "stateDir": str(self.root),
            "heartbeatTimeoutSec": 1200,
        }), encoding="utf-8")
        repo = self.root / "worker-repo"
        repo.mkdir()

        def cli(*args):
            return json.loads(subprocess.check_output(
                [sys.executable, "-m", "task_queue", "--config", str(cfg), *args],
                cwd=Path(__file__).resolve().parents[1],
                text=True,
                encoding="utf-8",
            ))

        cli("add", "Wiped metadata task", "--repo", str(repo), "--description", "worker wipes")
        claim = cli("claim-next")
        self.assertEqual(claim["status"], "claimed")

        # Simulate a worker edit that drops the machine-readable managed line
        # (the kasugai_canvas incident: _runs/_active_run_id disappeared).
        results_path = repo / ".devin" / "RESULTS.md"
        lines = results_path.read_text(encoding="utf-8").splitlines()
        lines = [line for line in lines if not line.strip().startswith("- Devin管理:")]
        results_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        self.assertNotIn(claim["run_id"], results_path.read_text(encoding="utf-8"))

        Path(claim["result_json"]).write_text(json.dumps({
            "status": "success",
            "summary": "recovered from journal",
            "verification": "run journal recovery unit test: ok",
        }), encoding="utf-8")
        finished = cli(
            "finish-run", claim["run_id"], "--status", "completed",
            "--summary", "recovered from journal",
        )
        self.assertEqual(finished["status"], "completed")

        content = results_path.read_text(encoding="utf-8")
        self.assertIn(claim["run_id"], content)
        self.assertIn('"status":"completed"', content)
        status = cli("status")
        self.assertEqual(status["summary"]["done"], 1)
        self.assertEqual(status["active_runs"], [])


    def test_finish_run_completed_requires_worker_completion_evidence(self):
        cfg = self.root / "config.json"
        cfg.write_text(json.dumps({
            "stateDir": str(self.root),
            "heartbeatTimeoutSec": 1200,
        }), encoding="utf-8")
        repo = self.root / "completion-repo"
        repo.mkdir()
        root = Path(__file__).resolve().parents[1]

        def cli(*args):
            return json.loads(subprocess.check_output(
                [sys.executable, "-m", "task_queue", "--config", str(cfg), *args],
                cwd=root,
                text=True,
                encoding="utf-8",
            ))

        cli("add", "Completion evidence task", "--repo", str(repo), "--description", "verify gate")
        claim = cli("claim-next")
        self.assertEqual(claim["status"], "claimed")

        missing = subprocess.run(
            [sys.executable, "-m", "task_queue", "--config", str(cfg), "completion-check", claim["run_id"]],
            cwd=root,
            text=True,
            encoding="utf-8",
            capture_output=True,
        )
        self.assertNotEqual(missing.returncode, 0)
        self.assertIn("result JSON", missing.stdout)
        rejected = subprocess.run(
            [sys.executable, "-m", "task_queue", "--config", str(cfg), "finish-run", claim["run_id"], "--status", "completed", "--summary", "done"],
            cwd=root,
            text=True,
            encoding="utf-8",
            capture_output=True,
        )
        self.assertNotEqual(rejected.returncode, 0)
        self.assertIn("完了検証が不足", rejected.stderr)
        self.assertEqual(cli("status")["active_runs"][0]["run_id"], claim["run_id"])

        Path(claim["result_json"]).write_text(json.dumps({
            "status": "success",
            "summary": "implemented completion gate",
            "verification": "python -m unittest completion gate test: ok",
        }), encoding="utf-8")
        checked = cli("completion-check", claim["run_id"])
        self.assertEqual(checked["status"], "ok")
        finished = cli("finish-run", claim["run_id"], "--status", "completed", "--summary", "implemented completion gate")
        self.assertEqual(finished["status"], "completed")
        content = (repo / ".devin" / "RESULTS.md").read_text(encoding="utf-8")
        self.assertIn("python -m unittest completion gate test: ok", content)

    def test_dedicated_worker_prompt_requires_completion_check_before_finish(self):
        task = self.add("worker-completion-prompt")
        prompt = build_worker_prompt(
            task,
            self.root / "run-dir",
            self.root / "handoff.md",
            run_id="R-completion",
            launcher="LAUNCHER",
        )

        self.assertIn("verify-completion", prompt)
        self.assertIn("LAUNCHER completion-check R-completion", prompt)
        self.assertIn("completed の場合は `completion-check` が ok になってから閉じる", prompt)
        self.assertIn("実行した検証コマンドと結果", prompt)

    def test_cli_finish_run_rate_limit_defers_until_wait_plus_buffer(self):
        cfg = self.root / "config.json"
        cfg.write_text(json.dumps({
            "stateDir": str(self.root),
            "heartbeatTimeoutSec": 1200,
        }), encoding="utf-8")
        repo = self.root / "rate-repo"
        repo.mkdir()

        def cli(*args):
            return json.loads(subprocess.check_output(
                [sys.executable, "-m", "task_queue", "--config", str(cfg), *args],
                cwd=Path(__file__).resolve().parents[1],
                text=True,
                encoding="utf-8",
            ))

        cli("add", "Rate limited task", "--repo", str(repo), "--description", "retry later")
        claim = cli("claim-next")
        finished = cli(
            "finish-run", claim["run_id"], "--status", "failed", "--retry",
            "--error", "Rate limit reached. Please try again in 5 minutes.",
        )
        self.assertIn("defer_until", finished)
        self.assertEqual(finished["retry_wait_seconds"], 300)

        status = cli("status")
        self.assertIsNone(status["next"])
        results = (repo / ".devin" / "RESULTS.md").read_text(encoding="utf-8")
        self.assertIn('"_rate_limit_retry"', results)
        handoff = (self.root / "ORCHESTRATION_STATE.md").read_text(encoding="utf-8")
        self.assertIn("rate-limit 再開待ち", handoff)
        self.assertIn("Rate limited task", handoff)

    def test_lineage_metadata_round_trips_and_child_of_child_is_flattened(self):
        parent = self.add("lineage-parent", created_at="2026-01-01T00:00:00+00:00")
        child = self.add("lineage-child")
        grandchild = self.add("lineage-grandchild")

        attached = self.store.attach_existing_child(child.id, parent.id)
        self.assertEqual(attached.metadata["_lineage"]["root_id"], parent.id)
        flattened = self.store.attach_existing_child(grandchild.id, child.id)
        self.assertEqual(flattened.metadata["_lineage"]["parent_id"], parent.id)
        self.assertEqual(flattened.metadata["_lineage"]["root_id"], parent.id)

        results_path = Path(parent.repo) / ".devin" / "RESULTS.md"
        content = results_path.read_text(encoding="utf-8")
        self.assertIn('"_lineage"', content)
        self.assertIn(f"親課題: {parent.id}", content)
        self.assertIn(f"ルート課題: {parent.id}", content)

        parsed = {task.id: task for task in parse_results_md(results_path, parent.repo)}
        self.assertEqual(parsed[parent.id].created_at, "2026-01-01T00:00:00+00:00")
        self.assertEqual(lineage_root_id(parsed[child.id]), parent.id)
        self.assertEqual(lineage_root_id(parsed[grandchild.id]), parent.id)
        self.assertEqual(parsed[grandchild.id].metadata["_lineage"]["parent_id"], parent.id)

    def test_started_parent_scope_is_exhausted_before_next_parent(self):
        parent = self.add("scope-parent", created_at="2026-01-01T00:00:00+00:00")
        child = self.add("scope-child", origin="verification", severity="blocker", created_at="2026-01-01T00:01:00+00:00")
        other_parent = self.add("scope-other-parent", created_at="2026-01-01T00:02:00+00:00")
        self.store.attach_existing_child(child.id, parent.id)
        self.store.set_state(parent.id, "deferred")

        self.assertEqual(next_task(self.store).id, child.id)
        self.assertEqual(next_task(self.store, root_id=parent.id).id, child.id)
        self.assertEqual(next_task(self.store, root_id=other_parent.id).id, other_parent.id)
        ordered = [task.id for task in eligible_tasks(self.store)]
        self.assertLess(ordered.index(child.id), ordered.index(other_parent.id))

    def test_urgent_user_parent_still_precedes_verification_scope_children(self):
        verification_parent = self.add(
            "verification-scope-parent",
            origin="verification",
            severity="blocker",
            created_at="2026-01-01T00:00:00+00:00",
        )
        child = self.add("verification-scope-child", origin="verification", severity="blocker")
        urgent_user = self.add("urgent-user-parent", metadata={"urgent": True})
        self.store.attach_existing_child(child.id, verification_parent.id)
        self.store.set_state(verification_parent.id, "deferred")

        self.assertEqual(next_task(self.store).id, urgent_user.id)
        ordered = [task.id for task in eligible_tasks(self.store)]
        self.assertLess(ordered.index(urgent_user.id), ordered.index(child.id))

    def test_parent_completion_waits_for_children_then_auto_completes(self):
        parent = self.add("completion-parent")
        child = self.add("completion-child")
        self.store.attach_existing_child(child.id, parent.id)

        parent_run = self.store.start_run(parent.id)
        self.store.finish_run(parent_run, "completed", summary="parent direct work done")
        parent_state = self.store.complete_lineage_task(parent.id, summary="parent direct work done")
        self.assertEqual(parent_state, "deferred")
        waiting = self.store.get(parent.id)
        self.assertEqual(waiting.state, "deferred")
        self.assertTrue(waiting.metadata["_waiting_for_children"])

        child_run = self.store.start_run(child.id)
        self.store.finish_run(child_run, "completed", summary="child done")
        child_state = self.store.complete_lineage_task(child.id, summary="child done")
        self.assertEqual(child_state, "done")
        self.assertEqual(self.store.get(child.id).state, "done")
        self.assertEqual(self.store.get(parent.id).state, "done")
        self.assertNotIn("_waiting_for_children", self.store.get(parent.id).metadata)

    def test_child_added_after_parent_done_reopens_parent_until_child_done(self):
        parent = self.add("reopen-parent")
        parent_run = self.store.start_run(parent.id)
        self.store.finish_run(parent_run, "completed", summary="parent done")
        self.store.complete_lineage_task(parent.id, summary="parent done")
        self.assertEqual(self.store.get(parent.id).state, "done")

        child = self.add("late-child")
        self.store.attach_existing_child(child.id, parent.id)
        self.assertEqual(self.store.get(parent.id).state, "deferred")
        with self.assertRaisesRegex(RuntimeError, "child tasks are incomplete"):
            self.store.set_state(parent.id, "done")

        child_run = self.store.start_run(child.id)
        self.store.finish_run(child_run, "completed", summary="late child done")
        self.store.complete_lineage_task(child.id, summary="late child done")
        self.assertEqual(self.store.get(parent.id).state, "done")

    def test_cli_parent_scoped_claim_and_completion_propagation(self):
        cfg = self.root / "config.json"
        cfg.write_text(json.dumps({
            "stateDir": str(self.root),
            "heartbeatTimeoutSec": 1200,
        }), encoding="utf-8")
        repo = self.root / "lineage-repo"
        repo.mkdir()
        root = Path(__file__).resolve().parents[1]

        def cli(*args):
            return json.loads(subprocess.check_output(
                [sys.executable, "-m", "task_queue", "--config", str(cfg), *args],
                cwd=root,
                text=True,
                encoding="utf-8",
            ))

        parent = cli("add", "Parent scoped flow", "--repo", str(repo), "--description", "root")["added"]
        child = cli(
            "add", "Child scoped flow", "--repo", str(repo), "--description", "derived",
            "--origin", "verification", "--severity", "major", "--parent-task-id", parent["id"],
        )["added"]
        self.assertEqual(child["root_task_id"], parent["id"])

        claim = cli("claim-next")
        self.assertEqual(claim["task"]["id"], parent["id"])
        Path(claim["result_json"]).write_text(json.dumps({
            "status": "success",
            "summary": "parent implementation finished",
            "verification": "lineage CLI integration test: ok",
        }), encoding="utf-8")
        finished = cli("finish-run", claim["run_id"], "--status", "completed", "--summary", "parent implementation finished")
        self.assertEqual(finished["task_state"], "deferred")

        scoped = cli("next", "--parent-task-id", parent["id"])
        self.assertEqual(scoped["next"]["id"], child["id"])
        child_claim = cli("claim-next", "--parent-task-id", parent["id"])
        self.assertEqual(child_claim["task"]["id"], child["id"])
        Path(child_claim["result_json"]).write_text(json.dumps({
            "status": "success",
            "summary": "child implementation finished",
            "verification": "lineage CLI integration test: ok",
        }), encoding="utf-8")
        cli("finish-run", child_claim["run_id"], "--status", "completed", "--summary", "child implementation finished")

        lineage = cli("lineage", parent["id"])
        self.assertEqual(lineage["incomplete_children"], [])
        states = {member["id"]: member["state"] for member in lineage["members"]}
        self.assertEqual(states[parent["id"]], "done")
        self.assertEqual(states[child["id"]], "done")


if __name__ == "__main__":
    unittest.main()
