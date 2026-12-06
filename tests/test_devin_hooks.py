from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from task_queue.devin_hooks import install_hooks, install_user_hooks
from task_queue.worker_control import task_worker_control_line

ROOT = Path(__file__).resolve().parents[1]


class DevinHookTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.config = self.root / "config.json"
        self.config.write_text(json.dumps({
            "stateDir": str(self.root / "state"),
            "heartbeatTimeoutSec": 1200,
        }), encoding="utf-8")

    def tearDown(self):
        self.temp.cleanup()

    def hook(self, event: str, payload: dict):
        env = os.environ.copy()
        env["DEVIN_PROJECT_DIR"] = str(self.repo)
        output = subprocess.check_output(
            [sys.executable, "-m", "task_queue", "--config", str(self.config), event],
            input=json.dumps(payload),
            cwd=ROOT,
            env=env,
            text=True,
            encoding="utf-8",
        )
        return json.loads(output)

    def prompt(self, text: str, *, session="session-1", prompt_id="prompt-1"):
        return self.hook("hook-user-prompt", {
            "hook_event_name": "UserPromptSubmit",
            "prompt": text,
            "session_id": session,
            "prompt_id": prompt_id,
        })

    def finish(self, run_id: str):
        subprocess.check_call(
            [
                sys.executable, "-m", "task_queue", "--config", str(self.config),
                "finish-run", run_id, "--status", "completed", "--summary", "verified",
            ],
            cwd=ROOT,
        )

    def results_text(self) -> str:
        return (self.repo / ".devin" / "RESULTS.md").read_text(encoding="utf-8")


    def test_user_prompt_is_registered_as_running_in_results(self):
        result = self.prompt("実行中状態を直して", prompt_id="prompt-running")
        data = result["kasugaiDevin"]
        self.assertEqual(data["status"], "running")
        self.assertIn("finish-run", result["hookSpecificOutput"]["additionalContext"])
        self.assertIn(f"--parent-task-id {data['task_id']}", result["hookSpecificOutput"]["additionalContext"])

        text = self.results_text()
        self.assertIn("実行中状態を直して", text)
        self.assertIn("状況: running", text)
        self.assertIn('"session_id":"session-1"', text)
        self.assertIn('"_devin_hook"', text)

    def test_follow_up_prompt_is_attached_to_existing_session_run(self):
        first = self.prompt("最初の課題", prompt_id="prompt-first")
        second = self.prompt("追加の確認です", prompt_id="prompt-second")
        self.assertEqual(second["kasugaiDevin"]["status"], "attached")
        self.assertEqual(second["kasugaiDevin"]["run_id"], first["kasugaiDevin"]["run_id"])

        text = self.results_text()
        self.assertEqual(text.count("- [ ] [origin:user]"), 1)
        self.assertIn("prompt_id=prompt-second", text)
        self.assertIn("追加の確認です", text)

    def test_stop_hook_blocks_until_run_is_finished(self):
        started = self.prompt("停止前に閉じる課題", prompt_id="prompt-stop")
        run_id = started["kasugaiDevin"]["run_id"]
        stopped = self.hook("hook-stop", {"session_id": "session-1", "stop_hook_active": False})
        self.assertEqual(stopped["decision"], "block")
        self.assertIn(run_id, stopped["reason"])

        self.finish(run_id)
        stopped = self.hook("hook-stop", {"session_id": "session-1", "stop_hook_active": False})
        self.assertEqual(stopped, {})

    def test_session_end_requeues_an_unfinished_session_run(self):
        started = self.prompt("途中で閉じた課題", prompt_id="prompt-end")
        run_id = started["kasugaiDevin"]["run_id"]
        ended = self.hook("hook-session-end", {"session_id": "session-1", "reason": "quit"})
        self.assertEqual(ended["kasugaiDevin"]["ended"][0]["run_id"], run_id)

        text = self.results_text()
        self.assertIn("状況: ready", text)
        self.assertIn('"status":"interrupted"', text)

    def test_first_hook_imports_existing_results_before_starting_a_run(self):
        results_dir = self.repo / ".devin"
        results_dir.mkdir()
        (results_dir / "RESULTS.md").write_text(
            "# RESULTS\n\n## 未完了の課題\n"
            "- [ ] [origin:user] [severity:none] [priority:0] 既存の実行中課題\n"
            "  - 状況: running\n"
            '  - Devin管理: {"id":"existing-running-task","attempts":1,"max_attempts":2,"_active_run_id":"R-existing","_runs":[{"run_id":"R-existing","attempt":1,"status":"running","started_at":"2026-01-01T00:00:00+00:00","finished_at":"","heartbeat_at":"2026-01-01T00:00:00+00:00"}]}\n'
            "\n## 完了した課題\n",
            encoding="utf-8",
        )

        result = self.prompt("新しい入力", prompt_id="prompt-after-existing")
        self.assertEqual(result["kasugaiDevin"]["status"], "attached")
        self.assertEqual(result["kasugaiDevin"]["run_id"], "R-existing")

    def test_follow_up_prompt_is_attached_to_a_queued_session_task(self):
        other = self.prompt("別セッションの実行中課題", session="session-other", prompt_id="prompt-other")
        self.assertEqual(other["kasugaiDevin"]["status"], "running")

        queued = self.prompt("待機する最初の課題", prompt_id="prompt-queued")
        self.assertEqual(queued["kasugaiDevin"]["status"], "queued")
        follow_up = self.prompt("待機課題への追加情報", prompt_id="prompt-queued-follow-up")
        self.assertEqual(follow_up["kasugaiDevin"]["status"], "queued-attached")
        self.assertEqual(follow_up["kasugaiDevin"]["task_id"], queued["kasugaiDevin"]["task_id"])

        text = self.results_text()
        self.assertEqual(text.count("- [ ] [origin:user]"), 2)
        self.assertIn("prompt_id=prompt-queued-follow-up", text)
        self.assertIn("待機課題への追加情報", text)


    def cli(self, *args):
        return json.loads(subprocess.check_output(
            [sys.executable, "-m", "task_queue", "--config", str(self.config), *args],
            cwd=ROOT,
            text=True,
            encoding="utf-8",
        ))

    def test_task_worker_control_prompt_binds_session_without_creating_a_user_task(self):
        self.cli("add", "専用ワーカー課題", "--repo", str(self.repo), "--description", "one task one session")
        claim = self.cli("claim-next")
        task_id = claim["task"]["id"]
        run_id = claim["run_id"]

        result = self.prompt(
            task_worker_control_line(task_id, run_id) + "\n\n# dedicated worker",
            session="worker-session",
            prompt_id="worker-initial-prompt",
        )

        self.assertEqual(result, {})
        status = self.cli("status")
        self.assertEqual(len(status["active_runs"]), 1)
        self.assertEqual(status["active_runs"][0]["run_id"], run_id)
        self.assertEqual(status["active_runs"][0]["session_id"], "worker-session")
        self.assertEqual(status["summary"]["ready"], 0)
        text = self.results_text()
        self.assertEqual(text.count("専用ワーカー課題"), 1)
        self.assertIn('"task_worker":true', text)
        audit = self.root / "state" / "task-worker-events.jsonl"
        self.assertTrue(audit.exists())
        row = json.loads(audit.read_text(encoding="utf-8").splitlines()[-1])
        self.assertEqual(row["status"], "bound")
        self.assertEqual(row["run_id"], run_id)

    def test_task_worker_needs_user_reply_can_resume_in_same_dedicated_session(self):
        self.cli("add", "確認が必要なワーカー課題", "--repo", str(self.repo), "--description", "resume flow")
        claim = self.cli("claim-next")
        task_id = claim["task"]["id"]
        run_id = claim["run_id"]
        self.prompt(
            task_worker_control_line(task_id, run_id) + "\n\n# dedicated worker",
            session="worker-session",
            prompt_id="worker-initial",
        )
        self.cli("finish-run", run_id, "--status", "needs_user", "--note", "どちらを選びますか")

        reply = self.prompt("B を選んでつづけて", session="worker-session", prompt_id="worker-reply")
        self.assertEqual(reply["kasugaiDevin"]["status"], "queued-attached")
        self.assertIn("resume-task", reply["hookSpecificOutput"]["additionalContext"])

        resumed = self.cli("resume-task", task_id)
        self.assertEqual(resumed["status"], "resumed")
        self.assertEqual(resumed["task"]["id"], task_id)
        self.assertNotEqual(resumed["run_id"], run_id)
        status = self.cli("status")
        self.assertEqual(status["active_runs"][0]["run_id"], resumed["run_id"])
        self.assertEqual(status["active_runs"][0]["session_id"], "worker-session")
        prompt = Path(resumed["prompt"]).read_text(encoding="utf-8")
        self.assertIn("B を選んでつづけて", prompt)
        self.assertIn(resumed["run_id"], prompt.splitlines()[0])

    def test_same_titled_prompts_do_not_share_a_results_block(self):
        first = self.prompt("続けて", prompt_id="prompt-repeat-1")
        self.finish(first["kasugaiDevin"]["run_id"])
        second = self.prompt("続けて", prompt_id="prompt-repeat-2")
        self.assertNotEqual(first["kasugaiDevin"]["task_id"], second["kasugaiDevin"]["task_id"])

        text = self.results_text()
        self.assertEqual(
            sum(1 for line in text.splitlines() if line.startswith(("- [ ]", "- [x]")) and line.endswith("続けて")),
            2,
        )
        self.assertIn(first["kasugaiDevin"]["task_id"], text)
        self.assertIn(second["kasugaiDevin"]["task_id"], text)

    def test_install_user_hooks_merges_existing_user_config(self):
        appdata = self.root / "appdata"
        config_dir = appdata / "devin"
        config_dir.mkdir(parents=True)
        config_path = config_dir / "config.json"
        config_path.write_text(json.dumps({
            "version": 1,
            "permissions": {"allow": ["exec"]},
            "hooks": {
                "Stop": [{"matcher": "", "hooks": [{"type": "command", "command": "existing-stop"}]}]
            },
        }), encoding="utf-8")

        with patch.dict(os.environ, {"APPDATA": str(appdata)}):
            result = install_user_hooks()
            self.assertTrue(result["changed"])
            data = json.loads(config_path.read_text(encoding="utf-8"))
            self.assertEqual(data["permissions"], {"allow": ["exec"]})
            self.assertIn("existing-stop", json.dumps(data["hooks"]["Stop"], ensure_ascii=False))
            for event in ("UserPromptSubmit", "Stop", "SessionEnd"):
                self.assertIn("hook_entry.py", json.dumps(data["hooks"][event], ensure_ascii=False))
            second = install_user_hooks()
            self.assertFalse(second["changed"])

    def test_install_hooks_merges_without_removing_existing_hooks(self):
        hook_dir = self.repo / ".devin"
        hook_dir.mkdir()
        hook_path = hook_dir / "hooks.v1.json"
        hook_path.write_text(json.dumps({
            "PreToolUse": [{"matcher": "exec", "hooks": [{"type": "command", "command": "custom"}]}]
        }), encoding="utf-8")

        result = install_hooks(str(self.repo))
        self.assertTrue(result["changed"])
        data = json.loads(hook_path.read_text(encoding="utf-8"))
        self.assertEqual(data["PreToolUse"][0]["hooks"][0]["command"], "custom")
        for event in ("UserPromptSubmit", "Stop", "SessionEnd"):
            self.assertIn(event, data)
            self.assertIn("hook_entry.py", json.dumps(data[event], ensure_ascii=False))

        second = install_hooks(str(self.repo))
        self.assertFalse(second["changed"])


if __name__ == "__main__":
    unittest.main()
