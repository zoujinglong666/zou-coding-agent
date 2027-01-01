const state = {
  sessions: [],
  currentSessionId: null,
  currentTaskId: null,
  source: null,
  lastEventId: 0,
  eventCount: 0,
  approvals: new Map(),
  taskRefreshTimer: null,
};

const $ = (id) => document.getElementById(id);
const timeline = $("timeline");

function escapeHtml(text) {
  return String(text ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

function pad(n, len = 3) {
  return String(n).padStart(len, "0");
}

function clockTime(iso) {
  try {
    return new Date(iso).toLocaleTimeString("zh-CN", { hour12: false });
  } catch {
    return "";
  }
}

function setConn(status, text) {
  $("conn").className = "conn " + status;
  $("conn-text").textContent = text;
}

function showFormError(id, message) {
  const el = $(id);
  if (!message) {
    el.hidden = true;
    el.textContent = "";
    return;
  }
  el.hidden = false;
  el.textContent = message;
}

async function api(path, options = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  if (!res.ok) {
    let detail = res.statusText;
    try {
      const data = await res.json();
      if (typeof data.detail === "string") detail = data.detail;
      else if (data.detail) detail = JSON.stringify(data.detail);
    } catch {}
    throw new Error(detail);
  }
  return res.json();
}

async function loadSessions() {
  state.sessions = await api("/api/sessions");
  renderSessions();
  if (!state.currentSessionId && state.sessions.length) {
    selectSession(state.sessions[0].id);
  }
}

function renderSessions() {
  $("session-count").textContent = String(state.sessions.length);
  const box = $("session-list");
  box.innerHTML = "";
  if (!state.sessions.length) {
    const empty = document.createElement("div");
    empty.className = "session-empty";
    empty.textContent = "还没有会话。填写上方的仓库路径创建一个。";
    box.appendChild(empty);
    return;
  }
  state.sessions.forEach((s, idx) => {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "session-item" + (s.id === state.currentSessionId ? " active" : "");
    btn.innerHTML =
      `<span class="session-index">${pad(idx + 1)}</span>` +
      `<span><span class="session-name">${escapeHtml(s.title)}</span>` +
      `<span class="session-path">${escapeHtml(s.workspace_path)}</span></span>`;
    btn.addEventListener("click", () => selectSession(s.id));
    box.appendChild(btn);
  });
}

function resetTimeline() {
  timeline.innerHTML =
    '<div class="empty-state"><div class="empty-index">00</div>' +
    '<div class="empty-title">等待指令</div>' +
    "<p>登录已完成。在底部输入任务目标，事件会逐条落到这里。</p></div>";
  state.eventCount = 0;
  $("event-count").textContent = "000 条事件";
}

function setRunStatus(status, errorText = "") {
  const el = $("run-status");
  const map = {
    idle: "IDLE",
    pending: "QUEUED",
    running: "RUNNING",
    waiting_approval: "WAITING",
    done: "DONE",
    failed: "FAILED",
    cancelled: "STOPPED",
  };
  el.className = "status-chip status-" + status;
  el.textContent = map[status] || String(status).toUpperCase();
  el.title = errorText || "";
}

function setRunGoal(goal) {
  const el = $("run-goal");
  if (!goal) {
    el.className = "run-goal is-empty";
    el.textContent = "暂无运行中的任务";
    return;
  }
  el.className = "run-goal";
  el.textContent = goal;
}

function renderPlan(plan, taskStatus) {
  const list = $("plan-list");
  list.innerHTML = "";
  if (!plan || !plan.length) return;
  let activeMarked = false;
  plan.forEach((item, idx) => {
    let cls = "";
    if (item.status === "done") cls = "done";
    else if (taskStatus === "failed") cls = "failed";
    else if (!activeMarked && (taskStatus === "running" || taskStatus === "waiting_approval")) {
      cls = "active";
      activeMarked = true;
    }
    const li = document.createElement("li");
    li.className = "plan-row " + cls;
    li.innerHTML =
      `<span class="plan-mark"></span>` +
      `<span><span class="plan-title">${pad(idx + 1, 2)} / ${escapeHtml(item.title)}</span>` +
      `<span class="plan-inst">${escapeHtml(item.instruction)}</span></span>`;
    list.appendChild(li);
  });
}

function renderApprovalCount() {
  $("approval-count").textContent = String(state.approvals.size);
}

function renderApprovals() {
  const box = $("approval-list");
  box.innerHTML = "";
  renderApprovalCount();
  if (!state.approvals.size) {
    box.innerHTML = '<p class="muted">当前没有需要确认的操作。</p>';
    return;
  }
  for (const approval of state.approvals.values()) {
    box.appendChild(buildApprovalCard(approval));
  }
}

function buildApprovalCard(approval) {
  const card = document.createElement("div");
  card.className = "approval-card";
  card.dataset.approvalId = approval.id;
  card.innerHTML =
    `<div class="approval-head"><span>${escapeHtml(approval.tool_name)}</span><span>CONFIRM</span></div>` +
    `<div class="approval-reason">${escapeHtml(approval.reason)}</div>` +
    `<pre>${escapeHtml(JSON.stringify(approval.arguments, null, 2))}</pre>` +
    '<div class="approval-actions">' +
    '<button type="button" class="btn btn-accent" data-action="approve">批准执行</button>' +
    '<button type="button" class="btn btn-quiet" data-action="reject">拒绝</button>' +
    "</div>";
  const actions = card.querySelector(".approval-actions");
  const approveBtn = card.querySelector('[data-action="approve"]');
  const rejectBtn = card.querySelector('[data-action="reject"]');
  async function resolve(approved) {
    approveBtn.disabled = true;
    rejectBtn.disabled = true;
    try {
      await api(`/api/approvals/${encodeURIComponent(approval.id)}/resolve`, {
        method: "POST",
        body: JSON.stringify({ approved }),
      });
      state.approvals.delete(approval.id);
      const status = document.createElement("div");
      status.className = "approval-status " + (approved ? "ok" : "err");
      status.textContent = approved ? "已批准，正在继续执行。" : "已拒绝，Agent 会继续处理。";
      actions.innerHTML = "";
      actions.appendChild(status);
      renderApprovalCount();
      scheduleTaskRefresh();
    } catch (err) {
      actions.innerHTML = `<span class="approval-status err">操作失败：${escapeHtml(err.message)}</span>`;
    }
  }
  approveBtn.addEventListener("click", () => resolve(true));
  rejectBtn.addEventListener("click", () => resolve(false));
  return card;
}

function scheduleTaskRefresh() {
  if (!state.currentTaskId) return;
  clearTimeout(state.taskRefreshTimer);
  state.taskRefreshTimer = setTimeout(refreshTask, 120);
}

async function refreshTask() {
  if (!state.currentTaskId) return;
  try {
    const task = await api(`/api/tasks/${encodeURIComponent(state.currentTaskId)}`);
    setRunGoal(task.goal);
    setRunStatus(task.status, task.error);
    renderPlan(task.plan, task.status);
  } catch {}
}

async function loadSessionContext(sessionId) {
  state.currentTaskId = null;
  state.approvals = new Map();
  setRunGoal("");
  setRunStatus("idle");
  renderPlan([], "idle");
  renderApprovals();
  try {
    const [tasks, pending] = await Promise.all([
      api(`/api/sessions/${encodeURIComponent(sessionId)}/tasks`),
      api(`/api/sessions/${encodeURIComponent(sessionId)}/approvals?status=pending`),
    ]);
    for (const approval of pending) state.approvals.set(approval.id, approval);
    renderApprovals();
    if (tasks.length) {
      state.currentTaskId = tasks[tasks.length - 1].id;
      await refreshTask();
    }
  } catch {}
}

function selectSession(id) {
  state.currentSessionId = id;
  state.lastEventId = 0;
  const session = state.sessions.find((s) => s.id === id);
  $("active-title").textContent = session ? session.title : id;
  $("active-workspace").textContent = session ? session.workspace_path : "";
  renderSessions();
  resetTimeline();
  loadSessionContext(id);
  connectEvents();
}

function connectEvents() {
  if (state.source) state.source.close();
  const id = state.currentSessionId;
  if (!id) return;
  setConn("", "连接中");
  const source = new EventSource(
    `/api/events?session_id=${encodeURIComponent(id)}&after_id=${state.lastEventId}`
  );
  state.source = source;
  source.onopen = () => setConn("online", "实时");
  source.onerror = () => setConn("error", "重连中");
  source.onmessage = (msg) => {
    try {
      const ev = JSON.parse(msg.data);
      state.lastEventId = Math.max(state.lastEventId, ev.id || 0);
      appendEvent(ev);
      handleRailEvent(ev);
    } catch (err) {
      console.error("bad event", err);
    }
  };
}

function handleRailEvent(ev) {
  const p = ev.payload || {};
  switch (ev.type) {
    case "task.started":
      state.currentTaskId = ev.task_id;
      setRunGoal(p.goal);
      setRunStatus("running");
      renderPlan([], "running");
      scheduleTaskRefresh();
      break;
    case "plan.created":
      renderPlan(p.plan || [], "running");
      scheduleTaskRefresh();
      break;
    case "approval.requested":
      setRunStatus("waiting_approval");
      state.approvals.set(p.id, p);
      renderApprovals();
      break;
    case "approval.resolved":
      state.approvals.delete(p.approval_id);
      renderApprovals();
      setRunStatus("running");
      scheduleTaskRefresh();
      break;
    case "agent.message":
      scheduleTaskRefresh();
      break;
    case "task.completed":
      setRunStatus("done");
      scheduleTaskRefresh();
      break;
    case "task.failed":
      setRunStatus("failed", p.error);
      scheduleTaskRefresh();
      break;
    default:
      break;
  }
}

function resetEmptyIfNeeded() {
  const empty = timeline.querySelector(".empty-state");
  if (empty) empty.remove();
}

function appendEvent(ev) {
  resetEmptyIfNeeded();
  const p = ev.payload || {};
  const seq = ++state.eventCount;
  $("event-count").textContent = pad(seq) + " 条事件";

  const rendered = renderEvent(ev);
  const row = document.createElement("article");
  row.className = "event " + (rendered.cls || "");
  row.innerHTML =
    `<div class="ev-gutter"><span class="ev-seq">${pad(seq)}</span>` +
    `<span class="ev-time">${escapeHtml(clockTime(ev.created_at))}</span></div>` +
    `<div class="ev-body"><div class="ev-label"><span>${rendered.label}</span>${rendered.tag || ""}</div>` +
    `<div class="ev-content">${rendered.body}</div></div>`;
  timeline.appendChild(row);
  timeline.scrollTop = timeline.scrollHeight;
}

function renderEvent(ev) {
  const p = ev.payload || {};
  switch (ev.type) {
    case "session.created":
      return {
        cls: "",
        label: "SESSION",
        body: `工作区 ${escapeHtml(p.workspace_path)}`,
      };
    case "task.started":
      return {
        cls: "is-user",
        label: "TASK",
        body: escapeHtml(p.goal),
      };
    case "plan.created": {
      const items = (p.plan || [])
        .map(
          (s, i) =>
            `<li><span class="plan-item-no">${pad(i + 1, 2)}</span><span>` +
            `<span class="plan-item-title">${escapeHtml(s.title)}</span>` +
            `<div class="plan-item-inst">${escapeHtml(s.instruction)}</div></span></li>`
        )
        .join("");
      return {
        cls: "is-plan",
        label: "PLANNER / 计划",
        tag: `<span class="ev-tag">${(p.plan || []).length} 步</span>`,
        body: `<ul class="plan-items">${items}</ul>`,
      };
    }
    case "agent.message":
      return {
        cls: "",
        label: "AGENT MESSAGE",
        tag: `<span class="ev-tag">${escapeHtml(p.role || "")}</span>`,
        body: escapeHtml(p.content),
      };
    case "tool.called":
      return {
        cls: "",
        label: `TOOL CALL / ${escapeHtml(p.tool)}`,
        body: `<pre>${escapeHtml(JSON.stringify(p.arguments, null, 2))}</pre>`,
      };
    case "tool.result":
      return {
        cls: "",
        label: `TOOL RESULT / ${escapeHtml(p.tool)}`,
        tag: `<span class="ev-tag ${p.ok ? "ok" : "err"}">${p.ok ? "OK" : "ERR"}</span>`,
        body: `<pre>${escapeHtml(p.ok ? p.output : p.error)}</pre>`,
      };
    case "approval.requested":
      return {
        cls: "is-approval",
        label: "APPROVAL REQUIRED",
        tag: '<span class="ev-tag accent">WAITING</span>',
        body:
          `<div>${escapeHtml(p.reason)}</div>` +
          `<pre>${escapeHtml(JSON.stringify(p.arguments, null, 2))}</pre>` +
          `<div class="muted" style="margin-top:7px">请在右侧「待确认操作」里批准或拒绝。</div>`,
      };
    case "approval.resolved":
      return {
        cls: "",
        label: "APPROVAL RESOLVED",
        tag: `<span class="ev-tag ${p.approved ? "ok" : "err"}">${p.approved ? "APPROVED" : "REJECTED"}</span>`,
        body: escapeHtml(p.approval_id),
      };
    case "task.completed":
      return {
        cls: "is-done",
        label: "TASK COMPLETED",
        tag: '<span class="ev-tag ok">DONE</span>',
        body: escapeHtml(p.answer),
      };
    case "task.failed":
      return {
        cls: "is-failed",
        label: "TASK FAILED",
        tag: '<span class="ev-tag err">FAILED</span>',
        body: escapeHtml(p.error),
      };
    case "error":
      return {
        cls: "is-failed",
        label: "ERROR",
        tag: '<span class="ev-tag err">ERR</span>',
        body: escapeHtml(p.message || JSON.stringify(p)),
      };
    default:
      return {
        cls: "",
        label: escapeHtml(ev.type),
        body: `<pre>${escapeHtml(JSON.stringify(p, null, 2))}</pre>`,
      };
  }
}

$("session-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  showFormError("session-error", "");
  const workspace_path = $("workspace").value.trim();
  const title = $("session-title").value.trim();
  if (!workspace_path) return;
  try {
    const session = await api("/api/sessions", {
      method: "POST",
      body: JSON.stringify({ workspace_path, title }),
    });
    $("workspace").value = "";
    $("session-title").value = "";
    state.sessions.unshift(session);
    state.currentSessionId = null;
    await loadSessions();
    selectSession(session.id);
  } catch (err) {
    showFormError("session-error", "创建失败：" + err.message);
  }
});

$("task-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  showFormError("task-error", "");
  const goal = $("goal").value.trim();
  if (!goal) {
    showFormError("task-error", "请先填写任务目标。");
    return;
  }
  if (!state.currentSessionId) {
    showFormError("task-error", "请先在左侧创建或选择一个会话。");
    return;
  }
  const btn = e.target.querySelector("button");
  btn.disabled = true;
  try {
    await api(`/api/sessions/${encodeURIComponent(state.currentSessionId)}/tasks`, {
      method: "POST",
      body: JSON.stringify({ goal }),
    });
    $("goal").value = "";
  } catch (err) {
    showFormError("task-error", "发送失败：" + err.message);
  } finally {
    btn.disabled = false;
  }
});

loadSessions().catch((err) => {
  timeline.innerHTML =
    '<div class="empty-state"><div class="empty-index">ERR</div>' +
    '<div class="empty-title">加载失败</div>' +
    `<p>${escapeHtml(err.message)}</p></div>`;
});
