const state = {
  sessions: [],
  currentSessionId: null,
  source: null,
  lastEventId: 0,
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

function setConn(status, text) {
  const el = $("conn");
  el.className = "conn " + status;
  $("conn-text").textContent = text;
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
      detail = data.detail || detail;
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
  const box = $("session-list");
  box.innerHTML = "";
  for (const s of state.sessions) {
    const btn = document.createElement("button");
    btn.className = "session-item" + (s.id === state.currentSessionId ? " active" : "");
    btn.innerHTML = `<span class="name">${escapeHtml(s.title)}</span><span class="path">${escapeHtml(s.workspace_path)}</span>`;
    btn.addEventListener("click", () => selectSession(s.id));
    box.appendChild(btn);
  }
}

function selectSession(id) {
  state.currentSessionId = id;
  state.lastEventId = 0;
  const session = state.sessions.find((s) => s.id === id);
  $("active-title").textContent = session ? session.title : id;
  $("active-workspace").textContent = session ? session.workspace_path : "";
  timeline.innerHTML = "";
  renderSessions();
  connectEvents();
}

function connectEvents() {
  if (state.source) state.source.close();
  const id = state.currentSessionId;
  if (!id) return;
  setConn("", "连接中…");
  const source = new EventSource(`/api/events?session_id=${encodeURIComponent(id)}&after_id=${state.lastEventId}`);
  state.source = source;
  source.onopen = () => setConn("online", "实时");
  source.onerror = () => setConn("error", "重连中…");
  source.onmessage = (msg) => {
    try {
      const ev = JSON.parse(msg.data);
      state.lastEventId = Math.max(state.lastEventId, ev.id || 0);
      appendEvent(ev);
    } catch (err) {
      console.error("bad event", err);
    }
  };
}

function clearEmpty() {
  const empty = timeline.querySelector(".empty");
  if (empty) empty.remove();
}

function scrollBottom() {
  timeline.scrollTop = timeline.scrollHeight;
}

function addCard(html, classes = "") {
  clearEmpty();
  const div = document.createElement("div");
  div.className = "event " + classes;
  div.innerHTML = html;
  timeline.appendChild(div);
  scrollBottom();
  return div;
}

function renderEvent(ev) {
  const p = ev.payload || {};
  const time = new Date(ev.created_at).toLocaleTimeString();
  switch (ev.type) {
    case "session.created":
      return { cls: "", html: `<div class="head"><span class="tag">会话创建</span><span>${time}</span></div><div class="content">工作区：${escapeHtml(p.workspace_path)}</div>` };
    case "task.started":
      return { cls: "user", html: `<div class="head"><span class="tag">任务开始</span><span>${time}</span></div><div class="content">${escapeHtml(p.goal)}</div>` };
    case "plan.created": {
      const items = (p.plan || [])
        .map((s, i) => `<li><b>${i + 1}. ${escapeHtml(s.title)}</b><br/><span class="muted">${escapeHtml(s.instruction)}</span></li>`)
        .join("");
      return { cls: "", html: `<div class="head"><span class="tag">Planner · 计划</span><span>${time}</span></div><ol class="content">${items}</ol>` };
    }
    case "agent.message":
      return { cls: "", html: `<div class="head"><span class="tag">Agent 消息</span><span>${time}</span></div><div class="content"><span class="role">${escapeHtml(p.role)}</span>${escapeHtml(p.content)}</div>` };
    case "tool.called":
      return { cls: "", html: `<div class="head"><span class="tag">工具调用 · ${escapeHtml(p.tool)}</span><span>${time}</span></div><pre>${escapeHtml(JSON.stringify(p.arguments, null, 2))}</pre>` };
    case "tool.result":
      return { cls: "", html: `<div class="head"><span class="tag">工具结果 · ${escapeHtml(p.tool)} ${p.ok ? '<span class="ok-text">✓</span>' : '<span class="err-text">✗</span>'}</span><span>${time}</span></div><pre>${escapeHtml(p.ok ? p.output : p.error)}</pre>` };
    case "approval.resolved":
      return { cls: "", html: `<div class="head"><span class="tag">审批已处理</span><span>${time}</span></div><div class="content">${p.approved ? '<span class="ok-text">已批准</span>' : '<span class="err-text">已拒绝</span>'} · ${escapeHtml(p.approval_id)}</div>` };
    case "task.completed":
      return { cls: "completed", html: `<div class="head"><span class="tag">任务完成</span><span>${time}</span></div><div class="content">${escapeHtml(p.answer)}</div>` };
    case "task.failed":
      return { cls: "failed", html: `<div class="head"><span class="tag">任务失败</span><span>${time}</span></div><div class="content err-text">${escapeHtml(p.error)}</div>` };
    case "error":
      return { cls: "failed", html: `<div class="head"><span class="tag">错误</span><span>${time}</span></div><div class="content err-text">${escapeHtml(p.message || JSON.stringify(p))}</div>` };
    default:
      return { cls: "", html: `<div class="head"><span class="tag">${escapeHtml(ev.type)}</span><span>${time}</span></div><pre>${escapeHtml(JSON.stringify(p, null, 2))}</pre>` };
  }
}

function appendEvent(ev) {
  if (ev.type === "approval.requested") {
    renderApproval(ev);
    return;
  }
  const { cls, html } = renderEvent(ev);
  addCard(html, cls);
}

function renderApproval(ev) {
  const p = ev.payload || {};
  const time = new Date(ev.created_at).toLocaleTimeString();
  const card = addCard(
    `<div class="head"><span class="tag">需要确认 · ${escapeHtml(p.tool_name)}</span><span>${time}</span></div>
     <div class="content">${escapeHtml(p.reason)}</div>
     <pre>${escapeHtml(JSON.stringify(p.arguments, null, 2))}</pre>
     <div class="approval-actions">
       <button class="ok" data-action="approve">批准执行</button>
       <button class="danger" data-action="reject">拒绝</button>
     </div>`,
    "approval"
  );
  const approveBtn = card.querySelector('[data-action="approve"]');
  const rejectBtn = card.querySelector('[data-action="reject"]');
  async function resolve(approved) {
    approveBtn.disabled = true;
    rejectBtn.disabled = true;
    try {
      await api(`/api/approvals/${encodeURIComponent(p.id)}/resolve`, {
        method: "POST",
        body: JSON.stringify({ approved }),
      });
      card.querySelector(".approval-actions").innerHTML =
        `<span class="${approved ? "ok-text" : "err-text"}">${approved ? "已批准，继续执行…" : "已拒绝，Agent 将继续处理"}</span>`;
    } catch (err) {
      card.querySelector(".approval-actions").innerHTML = `<span class="err-text">操作失败：${escapeHtml(err.message)}</span>`;
    }
  }
  approveBtn.addEventListener("click", () => resolve(true));
  rejectBtn.addEventListener("click", () => resolve(false));
}

$("session-form").addEventListener("submit", async (e) => {
  e.preventDefault();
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
    alert("创建会话失败：" + err.message);
  }
});

$("task-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const goal = $("goal").value.trim();
  if (!goal || !state.currentSessionId) return;
  const btn = e.target.querySelector("button");
  btn.disabled = true;
  try {
    await api(`/api/sessions/${encodeURIComponent(state.currentSessionId)}/tasks`, {
      method: "POST",
      body: JSON.stringify({ goal }),
    });
    $("goal").value = "";
  } catch (err) {
    alert("发送任务失败：" + err.message);
  } finally {
    btn.disabled = false;
  }
});

loadSessions().catch((err) => {
  timeline.innerHTML = `<div class="empty">加载失败：${escapeHtml(err.message)}</div>`;
});
