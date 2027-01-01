# 架构说明

## 分层与依赖方向

```
api ──▶ application ──▶ domain
             ▲
             │ implements ports
      infrastructure
main.py ── 组合根，注入所有实现
```

- **domain**：`models.py`（Session/Task/SubTask/Approval/事件等）、`policy.py`（路径围栏 + 命令分级）、`errors.py`。纯函数与 dataclass，不碰 I/O。
- **application**：
  - `ports.py` 定义 `LLMClient`、`ToolExecutor`、`SessionStore` 协议；
  - `agents/` 三个角色：Planner 出子任务 JSON、Coder 走工具循环、Reviewer 审 diff 出 JSON；
  - `orchestrator.py` 是唯一状态机：`plan → coder → review → (fix 轮次) → done/failed`，遇 `ApprovalRequired` 把 Coder 消息上下文与待执行调用写入 `Task.runtime`，状态置 `waiting_approval`。
- **infrastructure**：
  - `sqlite_store.py` 实现持久化（sessions / tasks / events / approvals）；
  - `llm_openai.py` 实现 OpenAI 兼容 `/chat/completions`；
  - `tools.py` 实现文件/搜索/命令/git diff 工具与审批拦截。
- **api/app.py**：REST + SSE（轮询 SQLite 增量事件推送），不包含业务判断。

## 一次任务的时序

1. `POST /api/sessions/{id}/tasks` → `Orchestrator.create_task`（落库 + `task.started`），后台 `run_task`。
2. Planner → `plan.created`。
3. 逐个 SubTask 交给 Coder：
   - 每次 LLM 响应写 `tool.called`；工具结果写 `tool.result`；
   - 需确认命令 → `approvals` 表新增 pending、任务 `waiting_approval`、写 `approval.requested`，流程停止但状态可恢复；
   - 用户 `POST /api/approvals/{id}/resolve` → 执行或拒绝 → 把 tool message 拼回挂起消息 → Coder 继续。
4. 所有子任务完成后拿 `git diff` 给 Reviewer；不通过则追加一个修复子任务，最多 `ZOU_AGENT_MAX_REVIEW_ROUNDS` 轮。
5. 结束写 `task.completed` / `task.failed`。

## 安全策略细节

- 路径：`resolve_in_workspace` 用 `Path.resolve()` 后校验 `relative_to(root)`。
- 命令：
  - forbidden 正则表（sudo / mkfs / `rm -rf /` / `curl|sh` 等）；
  - 含 shell 元字符、绝对路径、`..`、`~` → confirm；
  - 白名单命令按子命令细分（git 只读子命令、npm 只 test/run/list、python 只 `-m pytest/unittest/...`）。
- 审批与拒绝消息都会作为 `role=tool` 结果返回给模型，避免模型绕路或空转。

## 已有测试

- `tests/test_layering.py`：AST 校验分层依赖方向。
- `tests/test_policy.py`：路径越界与命令分级矩阵。
- `tests/test_tools.py`：文件工具、搜索、安全/确认/禁止命令。
- `tests/test_orchestrator.py`：脚本化 FakeLLM 驱动完整流程、审批批准/拒绝、禁止命令、审查打回修复。
- `tests/test_api.py`：健康检查与 session CRUD。
