"""Low-footprint native UI; RESULTS.md is the task ledger and SQLite is transient."""
from __future__ import annotations

import threading
import tkinter as tk
from tkinter import messagebox, simpledialog, ttk
from types import SimpleNamespace

from .config import db_path, handoff_path, load_config, state_dir
from .handoff import write_handoff
from .results_io import import_results
from .runner import QueueLock, run_next_once, write_notifications_file
from .scheduler import next_task, queue_summary
from .store import TaskStore


class QueueApp:
    def __init__(self, root: tk.Tk, cfg: dict):
        self.root = root
        self.cfg = cfg
        self.store = TaskStore(db_path(cfg))
        self.root.title("KASUGAI Devin - 課題オーケストレーター")
        self.root.geometry("1120x720")
        self.root.minsize(900, 560)
        self.root.configure(bg="#edf1ec")
        self._build()
        self.refresh()
        self.root.protocol("WM_DELETE_WINDOW", self.close)

    def _build(self):
        style = ttk.Style()
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure("Treeview", rowheight=29, font=("Yu Gothic UI", 10))
        style.configure("Treeview.Heading", font=("Yu Gothic UI", 10, "bold"))
        style.configure("TButton", font=("Yu Gothic UI", 10), padding=(10, 7))
        style.configure("Header.TLabel", font=("Yu Gothic UI", 19, "bold"), background="#edf1ec", foreground="#153b35")
        style.configure("Sub.TLabel", font=("Yu Gothic UI", 10), background="#edf1ec", foreground="#52655e")

        top = ttk.Frame(self.root, padding=(18, 16, 18, 8))
        top.pack(fill="x")
        ttk.Label(top, text="KASUGAI Devin", style="Header.TLabel").pack(anchor="w")
        ttk.Label(
            top,
            text="メイン AI の課題解決を支える、低負荷のキュー・監視・引き継ぎ制御",
            style="Sub.TLabel",
        ).pack(anchor="w", pady=(3, 0))

        self.status_var = tk.StringVar()
        status = ttk.Label(self.root, textvariable=self.status_var, style="Sub.TLabel", padding=(18, 8))
        status.pack(fill="x")

        toolbar = ttk.Frame(self.root, padding=(14, 2, 14, 8))
        toolbar.pack(fill="x")
        for label, command in [
            ("更新", self.refresh),
            ("課題を追加", self.add_task),
            ("RESULTS取込", self.import_results),
            ("監視を1回実行", self.watch_once),
            ("引き継ぎMD生成", self.write_handoff),
            ("ACPで1件実行…", self.confirm_acp),
        ]:
            ttk.Button(toolbar, text=label, command=command).pack(side="left", padx=(0, 6))

        columns = ("state", "origin", "severity", "repo", "title")
        self.tree = ttk.Treeview(self.root, columns=columns, show="headings", selectmode="browse")
        for name, title, width in [
            ("state", "状態", 110),
            ("origin", "出所", 110),
            ("severity", "重大度", 100),
            ("repo", "対象リポジトリ", 245),
            ("title", "課題", 500),
        ]:
            self.tree.heading(name, text=title)
            self.tree.column(name, width=width, anchor="w", stretch=name in {"repo", "title"})
        self.tree.tag_configure("needs_user", background="#fff0d8")
        self.tree.tag_configure("blocked", background="#f9dfdc")
        self.tree.tag_configure("running", background="#dceaf4")
        self.tree.pack(fill="both", expand=True, padx=18, pady=(0, 4))

        actions = ttk.Frame(self.root, padding=(14, 6, 14, 10))
        actions.pack(fill="x")
        ttk.Button(actions, text="選択を実行候補へ", command=lambda: self.set_selected("ready", ask=True)).pack(side="left", padx=4)
        ttk.Button(actions, text="選択を判断待ちへ", command=lambda: self.set_selected("needs_user", ask=True)).pack(side="left", padx=4)
        ttk.Button(actions, text="選択をブロック", command=lambda: self.set_selected("blocked", ask=True)).pack(side="left", padx=4)
        ttk.Button(actions, text="選択を取消", command=lambda: self.set_selected("cancelled")).pack(side="left", padx=4)
        ttk.Button(actions, text="通知一覧", command=self.show_notifications).pack(side="right", padx=4)

        self.next_var = tk.StringVar()
        ttk.Label(self.root, textvariable=self.next_var, style="Sub.TLabel", padding=(18, 4, 18, 12)).pack(fill="x")

    def refresh(self):
        for item in self.tree.get_children():
            self.tree.delete(item)
        states = ["inbox", "ready", "running", "needs_user", "blocked", "deferred"]
        tasks = self.store.list_tasks(states=states)
        state_order = {"running": 0, "ready": 1, "needs_user": 2, "blocked": 3, "inbox": 4, "deferred": 5}
        tasks.sort(key=lambda task: (state_order.get(task.state, 9), task.created_at))
        for task in tasks:
            repo_name = task.repo.replace("\\", "/").rstrip("/").split("/")[-1]
            self.tree.insert(
                "",
                "end",
                iid=task.id,
                values=(task.state, task.origin, task.severity, repo_name, task.title),
                tags=(task.state,),
            )
        counts = queue_summary(self.store)
        self.status_var.set(
            "  ".join(f"{name}: {counts[name]}" for name in ("ready", "running", "needs_user", "blocked", "done"))
            + f"    DB: {db_path(self.cfg)}"
        )
        task = next_task(self.store)
        self.next_var.set(f"次の優先課題: {task.title} [{task.id}]" if task else "次の優先課題: なし (判断待ち/ブロック中の課題のみ、またはキューが空です)")

    def add_task(self):
        title = simpledialog.askstring("課題追加", "課題のタイトル:", parent=self.root)
        if not title:
            return
        repos = list(self.cfg.get("repos", {}))
        default_repo = repos[0] if repos else ""
        repo = simpledialog.askstring("対象リポジトリ", "ローカルリポジトリの絶対パス:", initialvalue=default_repo, parent=self.root)
        if not repo:
            return
        description = simpledialog.askstring("課題詳細", "詳細/完了条件 (任意):", parent=self.root) or ""
        self.store.add_task(
            title=title,
            repo=repo,
            description=description,
            origin="user",
            severity="none",
            state="ready",
            source_ref="gui",
        )
        write_handoff(self.store, handoff_path(self.cfg), reason="gui-add")
        self.refresh()

    def set_selected(self, state: str, ask: bool = False):
        selection = self.tree.selection()
        if not selection:
            messagebox.showinfo("課題を選択", "先に課題を選択してください。", parent=self.root)
            return
        task_id = selection[0]
        task = self.store.get(task_id)
        if task and task.state == "running":
            messagebox.showwarning(
                "実行中",
                "実行中課題の状態はここから変更できません。先に実行セッションを終了してください。",
                parent=self.root,
            )
            return
        note = ""
        if ask:
            note = simpledialog.askstring("状態の理由", "ユーザーに見せる理由/確認事項:", parent=self.root) or ""
        self.store.set_state(task_id, state, user_note=note, error=note if state == "blocked" else "")
        if state == "needs_user":
            self.store.notify(f"{task_id}: {note or 'ユーザー判断が必要です'}", task_id=task_id, level="needs_user")
            write_notifications_file(self.store, self.cfg)
        write_handoff(self.store, handoff_path(self.cfg), reason=f"gui-state:{state}")
        self.refresh()

    def import_results(self):
        repos = self.cfg.get("repos", {})
        imported = 0
        for repo, details in repos.items():
            path = details.get("results")
            if path:
                imported += len(import_results(self.store, path, repo))
        write_handoff(self.store, handoff_path(self.cfg), reason="gui-import-results")
        self.refresh()
        messagebox.showinfo("RESULTS取込", f"{imported} 件を取り込みました。", parent=self.root)

    def watch_once(self):
        from .__main__ import cmd_watch
        cmd_watch(SimpleNamespace(), self.cfg, quiet=True)
        self.refresh()
        messagebox.showinfo("監視完了", "停止runの確認と引き継ぎMDの更新が完了しました。", parent=self.root)

    def write_handoff(self):
        path = write_handoff(self.store, handoff_path(self.cfg), reason="gui")
        messagebox.showinfo("引き継ぎMD", f"生成しました:\n{path}", parent=self.root)

    def show_notifications(self):
        path = write_notifications_file(self.store, self.cfg)
        win = tk.Toplevel(self.root)
        win.title("ユーザー判断が必要な通知")
        win.geometry("760x480")
        text = tk.Text(win, wrap="word", font=("Yu Gothic UI", 10), padx=12, pady=12)
        text.pack(fill="both", expand=True)
        text.insert("1.0", path.read_text(encoding="utf-8"))
        text.configure(state="disabled")

    def confirm_acp(self):
        if not messagebox.askyesno(
            "ACP 直接実行",
            "ACP は通常使わず、課題解決はメイン AI が行います。\n"
            "ここから1件を Devin ACP に直接依頼しますか？\n\n"
            "ACP の権限要求は自動承認せず、確認待ちとしてキューに戻します。",
            parent=self.root,
        ):
            return
        if not self.cfg.get("devinExe"):
            messagebox.showerror("ACP 実行", "devinExe が設定されていません。", parent=self.root)
            return
        self.status_var.set("ACP セッションを起動しています…")
        threading.Thread(target=self._run_acp, daemon=True).start()

    def _run_acp(self):
        lock = QueueLock(state_dir(self.cfg) / "orchestrator.lock")
        try:
            with lock:
                worker_store = TaskStore(db_path(self.cfg))
                try:
                    result = run_next_once(worker_store, self.cfg, execute=True)
                    message = result.get("summary") or result.get("question") or result.get("error") or result.get("message") or result.get("status")
                    status = str(result.get("status", ""))
                    write_handoff(worker_store, handoff_path(self.cfg), reason=f"gui-acp:{status}")
                finally:
                    worker_store.close()
            self.root.after(0, lambda: self._acp_finished(status, str(message)))
        except Exception as exc:
            self.root.after(0, lambda error=str(exc): self._acp_finished("error", error))

    def _acp_finished(self, status: str, message: str):
        self.refresh()
        messagebox.showinfo("ACP 実行結果", f"状態: {status}\n\n{message}", parent=self.root)

    def close(self):
        self.store.close()
        self.root.destroy()


def main(config_path: str | None = None):
    cfg = load_config(config_path)
    state_dir(cfg).mkdir(parents=True, exist_ok=True)
    root = tk.Tk()
    QueueApp(root, cfg)
    root.mainloop()
