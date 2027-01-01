# AGENTS.md

本仓库是 `zou-coding-agent`：一个多智能体自主编码 Agent（FastAPI 后端 + 原生 Web 前端）。

## 必须遵守

1. **严格分层**（由 `tests/test_layering.py` 强制）：
   - `domain` 只依赖标准库与自己，禁止任何三方库与 I/O。
   - `application` 只依赖 `domain`、自身和端口协议，禁止导入 `infrastructure` / `api` / fastapi / httpx / sqlite3。
   - `infrastructure` 实现 `application/ports.py` 的协议，可依赖 `domain` / `application` 端口，禁止导入 `api`。
   - `api` 只做 HTTP/SSE 协议转换，可依赖 `application` / `domain`，禁止导入 `infrastructure`。
   - 唯二允许跨层组装的文件：`backend/main.py`（组合根）与 `backend/config.py`（配置）。
2. **安全不变量**：
   - 任何文件访问必须经 `domain.policy.resolve_in_workspace`。
   - 任何命令必须经 `domain.policy.classify_command`：
     - `forbidden` 永远拒绝，即使 `approved=True`；
     - `confirm` 未批准时必须抛 `ApprovalRequired` 并挂起；
     - `safe` 才可直接执行。
   - 写操作/危险命令挂起状态必须落 SQLite（`approvals` + 任务 runtime），不能只存内存。
3. **新增工具**：在 `infrastructure/tools.py` 注册 schema 与实现，不得绕过策略层；对应补测试。
4. **测试先行**：改动后运行 `python3 -X utf8 -m pytest -q`，全部通过才提交。
5. **禁止在 handler/路由里写业务编排逻辑**：编排只放 `application/orchestrator.py`，路由只调 `app.state.orchestrator` 的公开方法。
6. **CodeBuddy 接入**：`backend/api/acp_harness.py` 是 ACP v2 stdio 适配层，只依赖 application/domain；`backend/acp_main.py` 是 ACP 模式组合根；切换脚本 `scripts/codebuddy_switch.py` 必须先备份原始文件、校验 sha256 后才能 restore，禁止绕过备份直接改写 CodeBuddy 安装目录。
7. **CLI 入口**：`backend/api/cli.py` 只依赖 application/domain，`backend/cli.py` 是组合根；审批交互只在 CLI 接口层做，默认拒绝非交互确认，不得绕过 orchestrator 的 pending approval 状态机。

## 目录

```
backend/domain/         纯模型/策略/错误
backend/application/    编排器、Planner/Coder/Reviewer、端口协议、提示词
backend/infrastructure/ SQLite 存储、OpenAI 兼容客户端、工具执行
backend/api/           FastAPI 路由、schema、SSE
backend/config.py      环境变量配置
backend/main.py        组合根
frontend/              单页前端
tests/                 单元与集成测试
```
