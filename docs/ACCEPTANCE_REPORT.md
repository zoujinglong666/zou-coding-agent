# 验收与测试报告

日期：2027-01-01

## 结果

- `python3 -X utf8 -m pytest -q`：**57 passed**（约 19s）
- `python3 -X utf8 -m compileall -q backend`：通过
- `node --check frontend/app.js`：语法通过
- 真实 `python -m backend.main` 启动冒烟：`/api/health` 200、`/` 返回前端页面、`/static/app.js` 200、`/api/sessions` 200

## 已验收功能清单

| 功能 | 验证方式 | 结果 |
|---|---|---|
| 严格分层依赖方向 | `tests/test_layering.py` AST 扫描 | 通过 |
| domain 层纯函数与策略 | `tests/test_policy.py` | 通过 |
| 路径围栏（`..`/绝对路径/`~`） | `tests/test_policy.py` + `tests/test_tools.py` | 通过 |
| 命令三级分类 safe/confirm/forbidden | `tests/test_policy.py` + `tests/test_tools.py` | 通过 |
| 文件工具读/写/编辑/列目录/搜索 | `tests/test_tools.py` | 通过 |
| 命令超时、退出码、git diff | `tests/test_tools.py` | 通过 |
| Planner→Coder→Reviewer 完整流程 | `tests/test_orchestrator.py` + `tests/test_acceptance_api.py` | 通过 |
| 审查不通过追加修复轮次 | `tests/test_orchestrator.py` | 通过 |
| 危险命令挂起审批、批准后继续 | `tests/test_orchestrator.py` + API 验收 | 通过 |
| 拒绝命令后不执行、Agent 收到拒绝 | `tests/test_orchestrator.py` + API 验收 | 通过 |
| 禁止命令即使批准也不执行 | `tests/test_orchestrator.py` + `tests/test_tools.py` | 通过 |
| 审批挂起状态跨 Orchestrator/进程重启恢复 | `tests/test_orchestrator.py` | 通过 |
| Coder 最大步数保护 | `tests/test_orchestrator.py` | 通过 |
| 模型失败 → 任务 failed + 事件可查 | `tests/test_acceptance_api.py` | 通过 |
| Session/Task/Approval REST 接口 | `tests/test_acceptance_api.py` + `tests/test_api.py` | 通过 |
| 参数校验与 404/400/422 | `tests/test_acceptance_api.py` | 通过 |
| SSE 实时事件流（真实 uvicorn + httpx 流式） | `tests/test_acceptance_api.py` | 通过 |
| 前端静态页面/JS/CSS 可访问 | `tests/test_acceptance_api.py` + 启动冒烟 | 通过 |
| 配置加载与 .env 不覆盖已有环境变量 | `tests/test_config.py` | 通过 |

## Mock 项目闭环演示

- 目标仓库：`mock_project/`（`calculator.py` 除零 bug + 失败测试 + `stale_tmp.txt`）
- 演示脚本：`scripts/demo_closed_loop.py`（真实 HTTP/SSE/SQLite/沙箱/审批链路，仅 LLM 为脚本化 MockLLM）
- 自动化验收：`tests/test_closed_loop_demo.py`
- 实跑结果：19 个事件完整串起（含 `approval.requested → approval.resolved`），`rm stale_tmp.txt` 被正确挂起并经批准执行，目标项目测试 `5 passed`，Reviewer 审查通过，`task.completed`
- 该演示也已纳入 `pytest` 全量（38 passed）

## CodeBuddy IDE 适配与一键还原

- 适配器：`backend/api/acp_harness.py` + `backend/acp_main.py`（ACP v2 stdio JSON-RPC）
- 切换脚本：`scripts/codebuddy_switch.py`（`status` / `doctor` / `install` / `restore`）
- 协议验收：`tests/test_acp_protocol.py` 使用 CodeBuddy 自带 `@tencent-ai/agent-harness` Client 连接适配器，完成完整单轮（plan/tool updates/permission 反向请求/idle），并验证目标 mock 项目被正确修改、测试通过
- 切换验收：`tests/test_codebuddy_switch.py` 验证 install → status → restore 往返、权限保持、幂等、备份篡改时拒绝还原
- 本机只读检查：`status` 找到 CodeBuddy CN 1.122.1 的 harness 入口，`doctor` 握手 OK
- 未在本机实际 `install`：当前 `.env` 的 DeepSeek API Key 为空，待用户填 Key 后执行 install 并重启 CodeBuddy IDE

## CLI（zou-agent）

- 入口：`backend/api/cli.py` + `backend/cli.py` + `bin/zou-agent`
- 安装：`scripts/install_cli.py`（已实际安装到 `~/.local/bin/zou-agent`，`zou-agent --version` 验证通过）
- 验收：`tests/test_cli.py`（一次性任务 + 终端审批 y/n、`-y` 自动批准、非交互默认拒绝、交互 REPL、安装/卸载与版本）
- 默认状态库 `~/.zou-coding-agent/agent.sqlite`；配置优先级 环境变量 > 工程 `.env` > `~/.zou-coding-agent/.env` > 本仓库 `.env`

## 未覆盖 / 说明

- 未使用真实模型 API 端到端跑一次（环境未配置 `ZOU_AGENT_LLM_API_KEY`）；模型交互由脚本化 FakeLLM 覆盖协议与分支。
- 前端未做真实浏览器点击自动化，仅做静态可达、JS 语法与接口契约验证。
- 已知后续项：子 Agent 并行调度、写文件确认模式、token 预算与上下文压缩、前端 diff 高亮。
