#!/usr/bin/env node
/**
 * Protocol check: connect CodeBuddy's real @tencent-ai/agent-harness client to the
 * zou-coding-agent ACP stdio adapter and drive one full turn.
 *
 * Usage: node scripts/acp_client_check.mjs <workspacePath> <goal>
 */
import { spawnSync } from "node:child_process";
import { fileURLToPath, pathToFileURL } from "node:url";
import path from "node:path";

const workspace = process.argv[2];
const goal = process.argv[3] || "修复 calculator.divide 除零问题并让测试全部通过，同时清理 stale_tmp.txt";
if (!workspace) {
  console.error("usage: acp_client_check.mjs <workspacePath> [goal]");
  process.exit(2);
}

const here = path.dirname(fileURLToPath(import.meta.url));
const root = path.resolve(here, "..");
const harnessRoot =
  process.env.ZOU_CODEBUDDY_HARNESS_ROOT ||
  "/Applications/CodeBuddy CN.app/Contents/Resources/app/extensions/genie/harness/node_modules/@tencent-ai/agent-harness";
const clientModule = pathToFileURL(path.join(harnessRoot, "lib/client/public.js")).href;
const { createClient } = await import(clientModule);

const python = process.env.PYTHON || "python3";
const serverScript = path.join(root, "scripts", "acp_demo_adapter.py");

const client = createClient({ clientInfo: { name: "zou-acp-check", version: "0.1.0" } });
const updates = [];
const permissionRequests = [];
let idleResolve;
let idleReject;
const idlePromise = new Promise((resolve, reject) => {
  idleResolve = resolve;
  idleReject = reject;
});
const timer = setTimeout(() => idleReject(new Error("timeout waiting for state_update idle")), 45000);

client.on("session/update", (u) => {
  updates.push(u.update);
  if (u.update && u.update.sessionUpdate === "state_update" && u.update.state === "idle") {
    idleResolve(u.update);
  }
});
client.on("session/request_permission", async (req) => {
  permissionRequests.push(req);
  return { outcome: { outcome: "selected", optionId: "allow_once" } };
});

let out = { ok: false };
try {
  await client.connect({
    cmd: [python, "-X", "utf8", serverScript],
    env: { ...process.env, PYTHONPATH: root },
  });
  const session = await client.session.new({ cwd: workspace, mcpServers: [] });
  const ack = await client.session.prompt({
    sessionId: session.sessionId,
    prompt: [{ type: "text", text: goal }],
  });
  const idle = await idlePromise;
  clearTimeout(timer);
  const agentText = updates
    .filter((u) => u.sessionUpdate === "agent_message_chunk" && u.content && u.content.type === "text")
    .map((u) => u.content.text)
    .join("\n");
  out = {
    ok: idle.stopReason === "end_turn",
    sessionId: session.sessionId,
    ack,
    stopReason: idle.stopReason,
    updateTypes: [...new Set(updates.map((u) => u.sessionUpdate))],
    toolUpdates: updates.filter((u) => u.sessionUpdate === "tool_call_update").length,
    permissionRequests: permissionRequests.map((r) => ({ title: r.title, options: r.options.map((o) => o.kind) })),
    agentText,
  };
} catch (err) {
  out = { ok: false, error: err && (err.stack || err.message || String(err)) };
} finally {
  try {
    await client.close();
  } catch {}
  await new Promise((r) => setTimeout(r, 100));
  console.log(JSON.stringify(out));
  process.exit(out.ok ? 0 : 1);
}
