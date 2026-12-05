const { invoke } = window.__TAURI__.core;
const $ = (id) => document.getElementById(id);
const labels = { inbox: "整理待ち", ready: "実行候補", running: "実行中", needs_user: "判断待ち", blocked: "ブロック", deferred: "保留", done: "完了", cancelled: "取消" };
let currentTasks = [];
let pendingAction = null;

function toast(message) {
  const node = $("toast");
  node.textContent = message;
  node.classList.add("show");
  setTimeout(() => node.classList.remove("show"), 2800);
}

function esc(value) {
  return String(value ?? "").replace(/[&<>"']/g, (ch) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[ch]);
}

function severityLabel(task) {
  return task.severity === "none" ? "—" : task.severity;
}

invoke("app_mode").then((mode) => {
  $("dev-badge").hidden = mode !== "DEV";
}).catch((error) => toast(String(error)));

async function refresh() {
  currentTasks = await invoke("list_tasks");
  const tbody = $("tasks");
  tbody.replaceChildren();
  const counts = {};
  currentTasks.forEach((task) => {
    counts[task.state] = (counts[task.state] || 0) + 1;
    const row = document.createElement("tr");
    row.className = `state-${task.state}`;
    row.innerHTML = `<td data-label="状態"><span class="state-pill">${esc(labels[task.state] || task.state)}</span></td>
      <td data-label="出所">${esc(task.origin === "user" ? "ユーザー" : task.origin)}</td>
      <td data-label="重大度">${esc(severityLabel(task))}</td>
      <td data-label="対象" class="repo">${esc(task.repo.split(/[\\/]/).filter(Boolean).at(-1) || task.repo)}</td>
      <td data-label="課題"><strong>${esc(task.title)}</strong><small class="description">${esc(task.description)}</small></td>
      <td data-label="操作" class="actions">${task.state === "running" && task.activeRunId ? `<button data-run-id="${esc(task.activeRunId)}">確認して完了</button>` : ""}
      ${task.state === "needs_user" ? `<button data-id="${esc(task.id)}" data-state="ready">再開</button>` : ""}
      ${task.state !== "running" ? `<button data-id="${esc(task.id)}" data-state="needs_user">判断待ち</button>` : ""}</td>`;
    tbody.append(row);
  });
  $("empty").hidden = currentTasks.length !== 0;
  $("counts").innerHTML = ["ready", "running", "needs_user", "blocked"].map((key) => `<span><b>${counts[key] || 0}</b> ${labels[key]}</span>`).join("");
  const notifications = await invoke("list_notifications");
  $("notification-count").textContent = `${notifications.length}件`;
  $("notifications-empty").hidden = notifications.length > 0;
  $("notifications").innerHTML = notifications.map((item) =>
    `<li><div><strong>${esc(item.message)}</strong><small>${esc(item.taskId || item.createdAt)}</small></div>
      <button data-notification-id="${esc(item.id)}">確認済み</button></li>`
  ).join("");
  const next = await invoke("next_task");
  $("next-title").textContent = next?.title || "実行可能な課題はありません";
  $("next-meta").textContent = next ? `${next.origin} / ${severityLabel(next)} / ${next.repo}` : "判断待ち・ブロック中の課題だけか、キューが空です";
  $("db-location").textContent = await invoke("db_location");
}

$("refresh").addEventListener("click", () => refresh().catch((e) => toast(String(e))));
$("add").addEventListener("click", () => $("add-dialog").showModal());
$("import-results").addEventListener("click", () => $("import-dialog").showModal());
$("import-form").addEventListener("submit", async (event) => {
  if (event.submitter?.value !== "default") return;
  event.preventDefault();
  const form = event.currentTarget;
  const data = new FormData(form);
  try {
    const count = await invoke("import_results", { path: data.get("path"), repo: data.get("repo") });
    form.reset();
    $("import-dialog").close();
    await refresh();
    toast(`${count}件を取り込みました`);
  } catch (error) {
    toast(String(error));
  }
});
$("add-form").addEventListener("submit", async (event) => {
  if (event.submitter?.value !== "default") return;
  event.preventDefault();
  const form = event.currentTarget;
  const data = new FormData(form);
  try {
    await invoke("add_task", {
      title: data.get("title"),
      repo: data.get("repo"),
      description: data.get("description"),
      origin: data.get("origin"),
      severity: data.get("severity"),
    });
    form.reset();
    $("add-dialog").close();
    await refresh();
    toast("課題を登録しました");
  } catch (error) {
    toast(String(error));
  }
});
$("claim").addEventListener("click", async () => {
  try {
    const claim = await invoke("claim_next");
    if (!claim) return toast("実行可能な課題はありません");
    await refresh();
    toast(`確保しました: ${claim.task.title} / run ${claim.runId}`);
  } catch (error) {
    toast(String(error));
  }
});
$("action-form").addEventListener("submit", async (event) => {
  if (event.submitter?.value !== "default" || !pendingAction) return;
  event.preventDefault();
  const note = $("action-note").value.trim();
  if (pendingAction.required && !note) return;
  try {
    if (pendingAction.kind === "finish") {
      await invoke("finish_run", { runId: pendingAction.runId, status: "completed", summary: note });
      toast("実行を完了として記録しました");
    } else {
      await invoke("set_task_state", {
        taskId: pendingAction.taskId,
        nextState: pendingAction.nextState,
        note,
      });
      toast(pendingAction.nextState === "ready" ? "課題を再開しました" : "判断待ちとして記録しました");
    }
    $("action-dialog").close();
    pendingAction = null;
    await refresh();
  } catch (error) {
    toast(String(error));
  }
});
$("tasks").addEventListener("click", async (event) => {
  const finish = event.target.closest("button[data-run-id]");
  if (finish) {
    pendingAction = { kind: "finish", runId: finish.dataset.runId, required: true };
    $("action-title").textContent = "完了内容を記録";
    $("action-label").textContent = "実施した検証と完了内容";
    $("action-note").required = true;
    $("action-note").value = "";
    $("action-submit").textContent = "完了にする";
    $("action-dialog").showModal();
    return;
  }
  const button = event.target.closest("button[data-id]");
  if (!button) return;
  const resume = button.dataset.state === "ready";
  pendingAction = {
    kind: "state",
    taskId: button.dataset.id,
    nextState: button.dataset.state,
    required: !resume,
  };
  $("action-title").textContent = resume ? "課題を再開" : "判断待ちとして記録";
  $("action-label").textContent = resume ? "ユーザー回答・再開理由 (任意)" : "確認事項・判断理由";
  $("action-note").required = !resume;
  $("action-note").value = "";
  $("action-submit").textContent = resume ? "再開" : "判断待ちにする";
  $("action-dialog").showModal();
});
$("notifications").addEventListener("click", async (event) => {
  const button = event.target.closest("button[data-notification-id]");
  if (!button) return;
  try {
    await invoke("mark_notification_read", { notificationId: button.dataset.notificationId });
    await refresh();
  } catch (error) {
    toast(String(error));
  }
});

refresh().catch((error) => toast(String(error)));
