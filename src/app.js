const { invoke } = window.__TAURI__.core;
const $ = (id) => document.getElementById(id);
const labels = { inbox: "整理待ち", ready: "実行候補", running: "実行中", needs_user: "判断待ち", blocked: "ブロック", deferred: "保留", done: "完了", cancelled: "取消" };
let currentTasks = [];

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

async function refresh() {
  currentTasks = await invoke("list_tasks");
  const tbody = $("tasks");
  tbody.replaceChildren();
  const counts = {};
  currentTasks.forEach((task) => {
    counts[task.state] = (counts[task.state] || 0) + 1;
    const row = document.createElement("tr");
    row.className = `state-${task.state}`;
    row.innerHTML = `<td><span class="state-pill">${esc(labels[task.state] || task.state)}</span></td>
      <td>${esc(task.origin === "user" ? "ユーザー" : task.origin)}</td>
      <td>${esc(severityLabel(task))}</td>
      <td class="repo">${esc(task.repo.split(/[\\/]/).filter(Boolean).at(-1) || task.repo)}</td>
      <td><strong>${esc(task.title)}</strong><small class="description">${esc(task.description)}</small></td>
      <td class="actions">${task.state === "running" && task.activeRunId ? `<button data-run-id="${esc(task.activeRunId)}">確認して完了</button>` : ""}
      ${task.state === "needs_user" ? `<button data-id="${esc(task.id)}" data-state="ready">再開</button>` : ""}
      ${task.state !== "running" ? `<button data-id="${esc(task.id)}" data-state="needs_user">判断待ち</button>` : ""}</td>`;
    tbody.append(row);
  });
  $("empty").hidden = currentTasks.length !== 0;
  $("counts").innerHTML = ["ready", "running", "needs_user", "blocked"].map((key) => `<span><b>${counts[key] || 0}</b> ${labels[key]}</span>`).join("");
  const next = await invoke("next_task");
  $("next-title").textContent = next?.title || "実行可能な課題はありません";
  $("next-meta").textContent = next ? `${next.origin} / ${severityLabel(next)} / ${next.repo}` : "判断待ち・ブロック中の課題だけか、キューが空です";
  $("db-location").textContent = await invoke("db_location");
}

$("refresh").addEventListener("click", () => refresh().catch((e) => toast(String(e))));
$("add").addEventListener("click", () => $("add-dialog").showModal());
$("add-form").addEventListener("submit", async (event) => {
  if (event.submitter?.value !== "default") return;
  event.preventDefault();
  const data = new FormData(event.currentTarget);
  try {
    await invoke("add_task", {
      title: data.get("title"),
      repo: data.get("repo"),
      description: data.get("description"),
      origin: data.get("origin"),
      severity: data.get("severity"),
    });
    event.currentTarget.reset();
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
$("tasks").addEventListener("click", async (event) => {
  const finish = event.target.closest("button[data-run-id]");
  if (finish) {
    const summary = prompt("実施した検証と完了内容を記録してください:");
    if (!summary?.trim()) return;
    try {
      await invoke("finish_run", { runId: finish.dataset.runId, status: "completed", summary });
      await refresh();
      toast("実行を完了として記録しました");
    } catch (error) {
      toast(String(error));
    }
    return;
  }
  const button = event.target.closest("button[data-id]");
  if (!button) return;
  const note = button.dataset.state === "ready" ? prompt("ユーザー回答・再開理由 (任意):") || "" : prompt("確認事項・判断理由:") || "";
  if (button.dataset.state === "needs_user" && !note) return;
  try {
    await invoke("set_task_state", { taskId: button.dataset.id, nextState: button.dataset.state, note });
    await refresh();
  } catch (error) {
    toast(String(error));
  }
});

refresh().catch((error) => toast(String(error)));
