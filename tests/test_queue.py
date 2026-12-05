from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace

from task_queue.__main__ import cmd_watch
from task_queue.config import db_path, handoff_path, load_config
from task_queue.handoff import build_handoff
from task_queue.models import Task
from task_queue.results_io import import_results, parse_results_md
from task_queue.runner import permission_handler_factory
from task_queue.scheduler import eligible_tasks, next_task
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
        return self.store.add_task(
            id=task_id,
            title=task_id,
            repo=str(self.root),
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

    def test_results_import_tags_and_deduplicates(self):
        results = self.root / "RESULTS.md"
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

    def test_handoff_includes_next_and_user_waiting(self):
        self.add("next-task")
        waiting = self.add("ask-user")
        self.store.set_state(waiting.id, "needs_user", user_note="A/B のどちらか選択")
        text = build_handoff(self.store, reason="test")
        self.assertIn("次に実行すべき課題", text)
        self.assertIn("next-task", text)
        self.assertIn("A/B のどちらか選択", text)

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

        self.assertEqual(self.store.get(task.id).state, "ready")
        run = self.store.conn.execute("SELECT status FROM runs WHERE run_id=?", (run_id,)).fetchone()
        self.assertEqual(run["status"], "stalled")
        self.assertTrue(handoff_path(cfg).exists())
        self.assertEqual(len(self.store.unread_notifications()), 1)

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


if __name__ == "__main__":
    unittest.main()
