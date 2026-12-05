const { invoke } = window.__TAURI__.core;
const $ = (id) => document.getElementById(id);
const labels = { inbox: "整理待ち", ready: "実行候補", running: "実行中", needs_user: "回答待ち", blocked: "ブロック", deferred: "保留", done: "完了", cancelled: "取消" };
let currentTasks = [];
let pendingAction = null;
let openThreadId = null;
let selectedRepo = localStorage.getItem("kasugai-devin.selected-repo") || "";
let repositories = [];
let selectedRepoEnabled = true;
let refreshGeneration = 0;
const tabs = Array.from(document.querySelectorAll('[role="tab"]'));

function selectTab(tab, focus = false) {
  tabs.forEach((item) => {
    const selected = item === tab;
    item.setAttribute("aria-selected", String(selected));
    item.tabIndex = selected ? 0 : -1;
    $(item.getAttribute("aria-controls")).hidden = !selected;
  });
  if (focus) tab.focus();
}

$("main-tabs").addEventListener("click", (event) => {
  const tab = event.target.closest('[role="tab"]');
  if (tab) selectTab(tab);
});
$("main-tabs").addEventListener("keydown", (event) => {
  const tab = event.target.closest('[role="tab"]');
  const index = tabs.indexOf(tab);
  if (index < 0) return;
  let next = index;
  if (event.key === "ArrowDown") next = (index + 1) % tabs.length;
  else if (event.key === "ArrowUp") next = (index + tabs.length - 1) % tabs.length;
  else if (event.key === "Home") next = 0;
  else if (event.key === "End") next = tabs.length - 1;
  else return;
  event.preventDefault();
  selectTab(tabs[next], true);
});
selectTab(tabs[0]);

function toast(message) {
  const node = $("toast");
  node.textContent = message;
  node.classList.add("show");
  setTimeout(() => node.classList.remove("show"), 2800);
}

async function loadRepositories(preferred = selectedRepo, allowAll = true) {
  repositories = await invoke("list_repositories");
  const select = $("repo-select");
  select.replaceChildren(new Option("すべてのリポジトリ", ""));
  repositories.forEach((item) => select.add(new Option(item.repo, item.repo)));
  selectedRepo = repositories.some((item) => item.repo === preferred)
    ? preferred
    : (allowAll && !preferred ? "" : (repositories[0]?.repo || ""));
  select.value = selectedRepo;
  const current = repositories.find((item) => item.repo === selectedRepo);
  selectedRepoEnabled = current?.enabled ?? true;
  $("repo-enabled").checked = selectedRepoEnabled;
  $("repo-enabled").disabled = !selectedRepo;
  $("repo-control-note").textContent = selectedRepo
    ? (selectedRepoEnabled ? "選択時に RESULTS を自動取込" : "停止中: ready 課題は保持され、実行候補から除外")
    : (repositories.length ? "全 repo を表示。個別の処理制御は repo を選択" : "リポジトリを追加すると RESULTS を自動取込");
  localStorage.setItem("kasugai-devin.selected-repo", selectedRepo);
}

async function importSelectedRepository({ silent = false } = {}) {
  await loadRepositories(selectedRepo, true);
  const targets = selectedRepo ? [selectedRepo] : repositories.map((item) => item.repo);
  if (!targets.length) {
    if (!silent) toast("先にリポジトリを登録してください");
    return { imported: 0, failures: [] };
  }
  let imported = 0;
  const failures = [];
  try {
    for (const repo of targets) {
      try {
        imported += await invoke("import_repository_results", { repo });
      } catch (error) {
        failures.push(`${repo}: ${error}`);
      }
    }
  } finally {
    await loadRepositories(selectedRepo, true);
    await refresh();
  }
  if (!silent) {
    toast(failures.length
      ? `${imported}件を同期。RESULTS未確認: ${failures.length} repo`
      : `RESULTS から ${imported}件を同期しました`);
  }
  return { imported, failures };
}

let autoSyncInFlight = false;
async function syncResultsSilently() {
  if (autoSyncInFlight) return;
  autoSyncInFlight = true;
  try {
    await importSelectedRepository({ silent: true });
  } catch (_) {
    // RESULTS が一時的に読めない場合は次の周期で再試行する。
  } finally {
    autoSyncInFlight = false;
  }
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
  const generation = ++refreshGeneration;
  const repo = selectedRepo || null;
  const tasks = await invoke("list_tasks", { repo });
  if (generation !== refreshGeneration) return;
  currentTasks = tasks;
  const tbody = $("tasks");
  tbody.replaceChildren();
  const counts = {};
  tasks.forEach((task) => {
    counts[task.state] = (counts[task.state] || 0) + 1;
    const row = document.createElement("tr");
    row.className = `state-${task.state}`;
    row.innerHTML = `<td data-label="状態"><span class="state-pill">${esc(labels[task.state] || task.state)}</span></td>
      <td data-label="出所">${esc(task.origin === "user" ? "ユーザー" : task.origin)}</td>
      <td data-label="重大度">${esc(severityLabel(task))}</td>
      <td data-label="対象" class="repo">${esc(task.repo.split(/[\\/]/).filter(Boolean).at(-1) || task.repo)}</td>
      <td data-label="課題"><strong>${esc(task.title)}</strong><small class="description">RESULTS記載: ${esc(task.description)}</small></td>
      <td data-label="操作" class="actions">${task.state === "running" && task.activeRunId ? `<button data-run-id="${esc(task.activeRunId)}">実行内容を記録</button>` : ""}
      ${task.state === "needs_user" ? `<button data-id="${esc(task.id)}" data-state="ready">再開</button>` : ""}
      ${task.state !== "running" ? `<button data-id="${esc(task.id)}" data-state="needs_user">判断待ちにする</button>` : ""}</td>`;
    tbody.append(row);
  });
  $("empty").hidden = tasks.length !== 0;
  $("tab-queue-count").textContent = `${tasks.length}件`;
  $("overview-ready").textContent = String(counts.ready || 0);
  $("overview-running").textContent = String(counts.running || 0);
  $("overview-needs-user").textContent = String(counts.needs_user || 0);
  $("overview-blocked").textContent = String((counts.blocked || 0) + (counts.deferred || 0));
  $("counts").innerHTML = ["ready", "running", "needs_user", "blocked"].map((key) => `<span><b>${counts[key] || 0}</b> ${labels[key]}</span>`).join("");
  const waitingTasks = tasks.filter((task) => task.state === "needs_user");
  $("tab-waiting-count").textContent = `${waitingTasks.length}件`;
  $("waiting-task-count").textContent = `${waitingTasks.length}件`;
  $("waiting-tasks-empty").hidden = waitingTasks.length > 0;
  const conversations = await Promise.all(waitingTasks.map(async (task) => ({
    task,
    messages: await invoke("list_task_conversation", { taskId: task.id }),
  })));
  if (generation !== refreshGeneration) return;
  $("waiting-tasks").innerHTML = conversations.map(({ task, messages }) => {
    const entries = messages.map((item) => {
      const speaker = item.kind === "notification" ? "システム通知" : item.speaker === "user" ? "ユーザー" : "メイン AI";
      return `<li class="chat-message chat-${esc(item.kind)}"><small>${esc(speaker)} · ${esc(item.createdAt)}</small><p>${esc(item.body)}</p></li>`;
    }).join("");
    const open = task.id === openThreadId ? " open" : "";
    return `<li><details id="thread-${esc(task.id)}" class="waiting-card"${open}>
      <summary><span><strong>${esc(task.title)}</strong><small>${esc(task.repo)} · ${esc(task.state)}</small></span></summary>
      <div class="conversation-body">
        <p class="history-disclaimer">保存済みの依頼内容・確認メモ・通知を経緯として表示します。過去に別の場所で行われた会話は保存されていないため、ここからの返信が新しいチャット履歴になります。</p>
        <div class="task-context"><strong>課題の詳細</strong><p>${esc(task.description || "詳細は登録されていません。")}</p>
          <strong>確認待ちメモ</strong><p>${esc(task.userNote || "確認メモはありません。")}</p></div>
        <ol class="chat-thread" aria-label="課題の通知と返信">${entries || '<li class="chat-empty">まだ通知や返信はありません。</li>'}</ol>
        <form class="reply-form" data-reply-task="${esc(task.id)}">
          <label for="reply-${esc(task.id)}">この課題への返信</label>
          <textarea id="reply-${esc(task.id)}" name="message" rows="3" maxlength="8000" required></textarea>
          <div><button type="submit" value="send">チャットに送信</button><button type="submit" value="resume" class="primary">回答して課題を再開</button></div>
        </form>
      </div>
    </details></li>`;
  }).join("");
  const notifications = await invoke("list_notifications", { repo });
  if (generation !== refreshGeneration) return;
  $("notification-count").textContent = `未読 ${notifications.length}件`;
  $("tab-notification-count").textContent = `${notifications.length}未読`;
  $("tab-queue").setAttribute("aria-label", `課題一覧、${tasks.length}件`);
  $("tab-notifications").setAttribute("aria-label", `通知、未読${notifications.length}件`);
  $("tab-needs-user").setAttribute("aria-label", `判断待ち課題、${waitingTasks.length}件`);
  $("notifications-empty").hidden = notifications.length > 0;
  $("notifications").innerHTML = notifications.map((item) =>
    `<li><div><strong>${esc(item.message)}</strong><small>${esc(item.taskId || item.createdAt)}</small></div>
      <button data-notification-id="${esc(item.id)}">確認済み</button></li>`
  ).join("");
  const next = await invoke("next_task", { repo });
  if (generation !== refreshGeneration) return;
  $("next-title").textContent = next?.title || "実行可能な課題はありません";
  $("next-meta").textContent = next ? `${next.origin} / ${severityLabel(next)} / ${next.repo}` : "判断待ち・ブロック中の課題だけか、キューが空です";
  const runningCount = counts.running || 0;
  const waitingCount = waitingTasks.length;
  const blockedCount = (counts.blocked || 0) + (counts.deferred || 0);
  let statusTitle = "キューは空です";
  let statusDescription = "課題一覧から依頼を追加すると、優先順位に従って次の候補を表示します。";
  if (selectedRepo && !selectedRepoEnabled) {
    statusTitle = "このリポジトリは停止中です";
    statusDescription = "ready 課題は保持されていますが、メイン AI の実行候補から除外されています。処理許可を戻すと再び候補になります。";
  } else if (runningCount > 0) {
    statusTitle = "キュー上に実行中の記録があります";
    statusDescription = next
      ? `${runningCount}件の記録があり、次候補は待機中です。この状態だけでは Devin Session が実行中かは確認できません。`
      : `${runningCount}件の実行記録があります。この状態だけでは Devin Session が実行中かは確認できません。`;
  } else if (next) {
    statusTitle = "次の課題候補があります";
    statusDescription = "この EXE は Devin Session を開始しません。メイン AI がオーケストレーション skill から課題を取得します。";
  } else if (waitingCount > 0) {
    statusTitle = `${waitingCount}件の課題が回答待ちです`;
    statusDescription = "実行できる候補はありません。判断待ち課題を開き、同じチャットに回答すると再開できます。通知は未読の連絡事項です。";
  } else if (blockedCount > 0) {
    statusTitle = "実行候補がブロックされています";
    statusDescription = `${blockedCount}件がブロックまたは保留中です。課題一覧で状態と依存関係を確認してください。`;
  } else if (tasks.length > 0) {
    statusTitle = "実行できる課題はありません";
    statusDescription = "課題の状態または依存関係を確認してください。";
  }
  $("overview-state-title").textContent = statusTitle;
  $("overview-state-description").textContent = statusDescription;
  $("overview-open-waiting").hidden = waitingCount === 0;
  const taskSource = await invoke("db_location");
  if (generation === refreshGeneration) $("db-location").textContent = taskSource;
}

$("refresh").addEventListener("click", () => importSelectedRepository().catch((e) => toast(String(e))));
$("repo-select").addEventListener("change", async (event) => {
  refreshGeneration += 1;
  selectedRepo = event.target.value;
  localStorage.setItem("kasugai-devin.selected-repo", selectedRepo);
  await loadRepositories(selectedRepo, true);
  try { await importSelectedRepository(); } catch (error) { toast(String(error)); }
});
$("repo-enabled").addEventListener("change", async (event) => {
  if (!selectedRepo) return;
  try {
    await invoke("set_repository_enabled", { repo: selectedRepo, enabled: event.target.checked });
    selectedRepoEnabled = event.target.checked;
    await loadRepositories(selectedRepo);
    await refresh();
  } catch (error) { toast(String(error)); }
});
$("repo-register").addEventListener("click", () => $("repo-dialog").showModal());
$("repo-form").addEventListener("submit", async (event) => {
  if (event.submitter?.value !== "default") return;
  event.preventDefault();
  const repo = $("repo-path").value.trim();
  try {
    selectedRepo = await invoke("register_repository", { repo });
    $("repo-dialog").close();
    $("repo-form").reset();
    await loadRepositories(selectedRepo);
    await importSelectedRepository();
  } catch (error) { toast(String(error)); }
});
$("overview-open-waiting").addEventListener("click", () => selectTab($("tab-needs-user"), true));
$("overview-open-queue").addEventListener("click", () => selectTab($("tab-queue"), true));
$("add").addEventListener("click", () => {
  $("add-repo").value = selectedRepo || "";
  $("add-dialog").showModal();
});
$("import-results").addEventListener("click", () => importSelectedRepository().catch((error) => toast(String(error))));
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
function handleTaskAction(event) {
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
    required: true,
  };
  $("action-title").textContent = resume ? "課題を再開" : "判断待ちとして記録";
  $("action-label").textContent = resume ? "ユーザー回答（会話として保存）" : "確認事項・判断理由";
  $("action-note").required = true;
  $("action-note").value = "";
  $("action-submit").textContent = resume ? "再開" : "判断待ちにする";
  $("action-dialog").showModal();
}
$("tasks").addEventListener("click", handleTaskAction);
$("waiting-tasks").addEventListener("submit", async (event) => {
  const form = event.target.closest("form[data-reply-task]");
  if (!form) return;
  event.preventDefault();
  const message = new FormData(form).get("message").trim();
  const taskId = form.dataset.replyTask;
  const resume = event.submitter?.value === "resume";
  try {
    await invoke("send_task_reply", { taskId, message, resume });
    openThreadId = resume ? null : taskId;
    await refresh();
    toast(resume ? "返信を保存し、課題を再開しました" : "返信をチャットに保存しました");
  } catch (error) {
    toast(String(error));
  }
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
document.querySelectorAll("[data-open-manual]").forEach((link) => {
  link.addEventListener("click", (event) => {
    event.preventDefault();
    invoke("open_manual").catch((error) => toast(`マニュアルを開けませんでした: ${error}`));
  });
});

loadRepositories("", true).then(async () => {
  await importSelectedRepository();
  setInterval(syncResultsSilently, 5000);
}).catch((error) => toast(String(error)));
