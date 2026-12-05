from __future__ import annotations

import json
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
from task_queue.models import Task
from task_queue.results_io import append_task_to_results, import_results, parse_results_md, results_task_id
from task_queue.rate_limit import rate_limit_retry_delay_seconds
from task_queue.runner import permission_handler_factory, run_next_once
from task_queue.scheduler import eligible_tasks, next_task, rate_limit_resume_candidate
from task_queue.store import TaskStore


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
            "- [ ] [origin:user] 表示名の調整\n"
            "  - 状況: 未着手\n\n## 完了した課題\n",
            encoding="utf-8",
        )
        parsed = parse_results_md(results, str(self.root))
        self.assertEqual(len(parsed), 2)
        self.assertEqual(parsed[0].origin, "verification")
        self.assertEqual(parsed[0].severity, "blocker")
        self.assertIn("小さいレイヤ", parsed[0].description)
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
        )
        path = repo / ".devin" / "RESULTS.md"
        append_task_to_results(task)
        self.store.upsert_task(task)
        self.store.set_state(task.id, "needs_user", user_note="Choose A or B")
        self.assertIn("状況: needs_user", path.read_text(encoding="utf-8"))
        self.assertEqual(import_results(self.store, path, str(repo))[0].state, "needs_user")

        self.store.set_state(task.id, "done", summary="tests passed")
        content = path.read_text(encoding="utf-8")
        self.assertIn("## 完了した課題", content)
        self.assertIn("- [x]", content)
        self.assertIn("検証: tests passed", content)
        self.assertEqual(self.store.get(task.id).state, "done")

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
            "task_queue.github_sync.subprocess.check_output", return_value='{"comments":[]}'
        ), patch("task_queue.github_sync.subprocess.check_call") as post:
            result = report_completed_result(self.store, task.id)
        self.assertTrue(result["reported"])
        post.assert_called_once()
        self.assertIn("Verified locally", post.call_args.args[0][-1])
        self.assertNotIn("close", post.call_args.args[0])
        results_text = (Path(task.repo) / ".devin" / "RESULTS.md").read_text(encoding="utf-8")
        self.assertIn(f"GitHub報告: コメント送信済 (run `{run_id}`)", results_text)

        marker = f"<!-- kasugai-devin-result:{run_id} -->"
        with patch("task_queue.github_sync.shutil.which", return_value="gh"), patch(
            "task_queue.github_sync.subprocess.check_output",
            return_value=json.dumps({"comments": [{"body": marker}]}),
        ), patch("task_queue.github_sync.subprocess.check_call") as post:
            result = report_completed_result(self.store, task.id)
        self.assertFalse(result["reported"])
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
        self.assertEqual(rate_limit_resume_candidate(self.store).id, task.id)

        scheduled.defer_until = "2000-01-01T00:00:00Z"
        self.store.upsert_task(scheduled)
        self.assertEqual(next_task(self.store).id, task.id)
        self.assertEqual(rate_limit_resume_candidate(self.store).id, task.id)

    def test_rate_limit_retry_round_trips_through_results(self):
        task = self.add("rate-limit-results")
        self.store.schedule_rate_limit_retry(task.id, wait_seconds=60, error="Rate limit; try again in 60 seconds")
        results = (Path(task.repo) / ".devin" / "RESULTS.md").read_text(encoding="utf-8")
        self.assertIn('"defer_until"', results)
        self.assertIn('"_rate_limit_retry"', results)

        parsed = parse_results_md(Path(task.repo) / ".devin" / "RESULTS.md", task.repo)[0]
        self.assertEqual(parsed.defer_until, self.store.get(task.id).defer_until)
        self.assertEqual(parsed.metadata["_rate_limit_retry"]["buffer_seconds"], 600)

    def test_rate_limit_resume_candidate_respects_queue_priority(self):
        self.add("ordinary-first")
        limited = self.add("rate-limited-second")
        self.store.schedule_rate_limit_retry(limited.id, wait_seconds=0, error="429 retry after 0 seconds")
        limited = self.store.get(limited.id)
        limited.defer_until = "2000-01-01T00:00:00Z"
        self.store.upsert_task(limited)

        self.assertIsNone(rate_limit_resume_candidate(self.store))

    def test_handoff_includes_next_and_user_waiting(self):
        self.add("next-task")
        waiting = self.add("ask-user")
        self.store.set_state(waiting.id, "needs_user", user_note="A/B のどちらか選択")
        text = build_handoff(self.store, reason="test")
        self.assertIn("次に実行すべき課題", text)
        self.assertIn("next-task", text)
        self.assertIn("A/B のどちらか選択", text)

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
        result = run_next_once(self.store, {"stateDir": str(self.root)})
        prompt = Path(result["prompt"]).read_text(encoding="utf-8")
        self.assertIn("A/B のどちらですか", prompt)
        self.assertIn("B を選択します", prompt)

    def test_permission_allowlist_blocks_shell_chaining(self):
        requested = []
        handler = permission_handler_factory(
            {"autoAllowCommands": ["git status"]},
            str(self.root),
            on_needs_user=requested.append,
        )
        params = {
            "title": "Run command",
            "options": [{"optionId": "allow-once", "kind": "allow_once"}],
            "subject": {"command": "git status --short"},
        }
        self.assertEqual(handler(params), "allow-once")
        params["subject"]["command"] = "git status; del important.txt"
        self.assertIsNone(handler(params))
        self.assertEqual(len(requested), 1)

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
        cli("finish-run", claim["run_id"], "--status", "completed", "--summary", "CLI round trip passed")

        status = cli("status")
        self.assertEqual(status["summary"]["done"], 1)
        self.assertEqual(status["active_runs"], [])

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
        self.assertIn("自動再開待ち", handoff)
        self.assertIn("Rate limited task", handoff)

        waiting = cli("resume-due")
        self.assertEqual(waiting["status"], "waiting")
        results_path = repo / ".devin" / "RESULTS.md"
        results_path.write_text(
            results_path.read_text(encoding="utf-8").replace(
                finished["defer_until"], "2000-01-01T00:00:00Z"
            ),
            encoding="utf-8",
        )
        due = cli("resume-due")
        self.assertEqual(due["status"], "due")
        self.assertEqual(due["task"]["title"], "Rate limited task")

        install = cli("install-auto-resume", "--print-only", "--interval", "1")
        self.assertEqual(install["status"], "prepared")
        self.assertTrue(Path(install["wrapper"]).exists())
        self.assertEqual(install["schedule_command"][0], "schtasks")
        self.assertIn("resume-due --execute", Path(install["wrapper"]).read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
