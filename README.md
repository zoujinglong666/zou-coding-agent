# zou-coding-agent

多智能体自主编码 Agent：在网页里指定一个本地仓库和任务目标，由 **Planner / Coder / Reviewer** 三个角色协作完成「拆解 → 改代码/跑命令 → 审查 → 修复」，危险操作会挂起等待你在网页里确认。

- 后端：Python + FastAPI + SQLite + SSE（实时事件流）
- 前端：原生 HTML/CSS/JS，零构建
- 模型：默认接入 DeepSeek（OpenAI 兼容接口，`deepseek-chat`）；也可配其他 OpenAI 兼容服务

## 快速开始

```bash
cd zou-coding-agent
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

cp .env.example .env
# 编辑 .env，填入 DeepSeek API Key：ZOU_AGENT_LLM_API_KEY=sk-...
# 默认已是：ZOU_AGENT_LLM_BASE_URL=https://api.deepseek.com / ZOU_AGENT_LLM_MODEL=deepseek-chat

python -m backend.main
# 打开 http://127.0.0.1:8000
```

### DeepSeek 配置说明

- `ZOU_AGENT_LLM_BASE_URL=https://api.deepseek.com`（客户端请求 `/chat/completions`）
- `ZOU_AGENT_LLM_MODEL=deepseek-chat`（支持 function calling / 工具调用，推荐）
- `deepseek-reasoner` 也可填入，但推理模型返回较慢且会带 `reasoning_content`，编码 Agent 场景优先 `deepseek-chat`
- 若账户余额不足，客户端会返回「HTTP 402 余额不足」并在任务中标记 failed，不会伪装成功

## 使用方式

1. 左侧输入本地仓库绝对路径，创建会话。
2. 在底部输入任务目标，例如「给 app/utils.py 的 parse 函数补参数校验并写单测」。
3. 页面实时显示 Planner 计划、Coder 工具调用、Reviewer 审查结论。
4. 遇到 `rm`、`git push`、安装依赖等需要确认的命令，页面出现审批卡片：
   - 批准：继续执行原命令；
   - 拒绝：Agent 收到拒绝结果并改走安全方案或说明原因。

## 代码分层（严格）

依赖方向固定为 `api → application → domain`，`infrastructure` 只实现 `application/ports.py` 中的端口，`backend/main.py` 是唯一的组装入口（组合根）。

```
backend/
├── api/              # 接口层：FastAPI 路由、请求响应 schema、SSE
├── application/      # 应用层：编排状态机、角色 Agent、端口协议
│   ├── agents/       # Planner / Coder / Reviewer
│   ├── orchestrator.py
│   ├── ports.py      # LLM / ToolExecutor / SessionStore 协议
│   └── prompts.py
├── domain/           # 领域层：纯模型、枚举、路径/命令策略、错误（无 I/O、无三方依赖）
├── infrastructure/   # 基础设施层：SQLite 存储、OpenAI 兼容客户端、工具执行器
├── config.py         # 环境配置
└── main.py           # 组合根（唯一允许跨层组装的地方）
frontend/             # 单页前端（index.html / styles.css / app.js）
tests/                # 分层守卫 + 策略 + 工具 + 编排 + API 测试
```

分层规则由 `tests/test_layering.py` 用 AST 强制校验：

| 层 | 可依赖 | 禁止依赖 |
|---|---|---|
| `domain` | 仅标准库与自身 | 任何其他层、任何三方库 |
| `application` | `domain`、自身 | `infrastructure`、`api`、fastapi/httpx/sqlite3 |
| `infrastructure` | `domain`、`application`（仅端口） | `api`、fastapi |
| `api` | `domain`、`application`、自身 | `infrastructure`、httpx/sqlite3 |
| `main.py` / `config.py` | 全部（组合根） | — |

> 简单说：业务判断和编排在 `application`，纯规则在 `domain`，外部世界（HTTP/DB/子进程）都在 `infrastructure`，`api` 只做协议转换。

## 安全模型

- **路径围栏**：所有文件工具只能访问选定仓库内部，拒绝绝对越界路径、`..`、`~`。
- **命令分级**：
  - `safe`（`ls`、只读 `git`、`pytest`、`python -m pytest` 等）自动执行；
  - `confirm`（`rm`、`git push`、安装依赖、联网、绝对路径/复杂 shell 等）挂起为审批；
  - `forbidden`（`sudo`、`mkfs`、`rm -rf /`、`curl | sh` 等）永久禁止，即使批准也不执行。
- **审批持久化**：挂起的操作与 Agent 上下文落 SQLite，重启后可继续恢复。
- **事件可回溯**：所有计划、工具调用、审批、结论都写入 `events` 表并可通过 SSE 回放。

## 闭环演示（无需 API Key）

仓库自带一个 mock 目标项目 `mock_project/`（有除零 bug 和待清理临时文件）与脚本化 MockLLM 演示：

```bash
python3 scripts/demo_closed_loop.py
```

脚本会复制一份 `mock_project` 到临时工作区并初始化 git，启动真实 FastAPI 服务，通过 HTTP API + SSE 驱动完整流程：Planner 拆成两个子任务 → Coder 读/改 `calculator.py` → 跑测试 → `rm stale_tmp.txt` 触发审批挂起 → 卡上批准后继续 → 复跑测试 → Reviewer 审 diff 通过 → `task.completed`。最后校验目标项目测试全部通过、临时文件被清理、diff 含修复内容。

## CLI 使用（像 Claude Code 一样在任意工程目录运行）

安装 CLI（链接到 `~/.local/bin/zou-agent`，该目录在你的 PATH 中）：

```bash
cd /Users/zou/Documents/zou-coding-agent
python3 scripts/install_cli.py
# 卸载：python3 scripts/install_cli.py --uninstall
```

在你的任意工程目录里使用：

```bash
cd /path/to/your-project

# 一次性任务
zou-agent "给 utils.py 的 parse 函数补参数校验并写单测"

# 交互模式（多轮追问，输入 /exit 退出）
zou-agent

# 指定工程目录
zou-agent -C /path/to/your-project "修复登录回归"

# 自动批准需要确认的命令（谨慎使用；默认在终端弹 y/N 确认）
zou-agent -y "跑测试并清理临时文件"
```

- 内置模型审批：`rm`、`git push`、安装依赖等命令默认在终端打印 `[confirm]` 并询问 `允许执行? [y/N]`；非交互 stdin 默认拒绝
- 实时输出 `[plan]` `[tool]` `[OK]/[ERR]` `[coder]` `[review]` `[done]` 事件
- 配置：环境变量 > 当前工程 `.env` > `~/.zou-coding-agent/.env` > 本仓库 `.env`；默认状态库在 `~/.zou-coding-agent/agent.sqlite`
- 入口实现：`backend/api/cli.py`（接口层）+ `backend/cli.py`（组合根）+ `bin/zou-agent`

## 替换 CodeBuddy IDE 底层编程智能体（可一键还原）

`zou-coding-agent` 实现了 CodeBuddy 内置 `@tencent-ai/agent-harness` 的 ACP v2 stdio 协议适配器（`backend/api/acp_harness.py` + `backend/acp_main.py`），并附带带回滚的切换脚本 `scripts/codebuddy_switch.py`。

```bash
# 只读检查：目标位置、当前状态、适配器握手
python3 scripts/codebuddy_switch.py status
python3 scripts/codebuddy_switch.py doctor

# 切换：自动备份 CodeBuddy 原始 harness 入口，写入 shim（装好后重启 CodeBuddy IDE）
# 注意：先在 .env 填好 DeepSeek API Key，否则 CodeBuddy 对话会报模型未配置
python3 scripts/codebuddy_switch.py install

# 一键还原：把原始 harness 文件写回并校验 sha256（还原后重启 CodeBuddy IDE）
python3 scripts/codebuddy_switch.py restore
```

- 备份位置：`~/.zou-coding-agent/codebuddy-switch/backups/<时间戳>/agent-harness.js.original`，附 `manifest.json`（原始 sha256、权限、时间）
- 还原前会校验备份文件 sha256，校验失败会中止，不会把损坏文件写回
- 支持重复执行：重复 `install` / `restore` 都是幂等的
- 适配范围：CodeBuddy IDE 启动的 stdio agent harness 入口。模型审批流通过 ACP 反向 `session/request_permission` 弹到 CodeBuddy 界面（允许本次 / 拒绝），拒绝则不会执行危险命令
- 注意：CodeBuddy 应用自动更新可能覆盖 shim；更新后重新执行 `install` 即可（如状态不一致可先 `restore`）

协议适配已用 CodeBuddy 自带客户端库（`@tencent-ai/agent-harness` 的 `createClient`）做过完整单轮验收：真实客户端连接我们的适配器，跑完 `initialize → session/new → session/prompt → tool updates → permission 请求 → state_update idle`，并校验目标项目测试通过。

## 测试

```bash
python3 -X utf8 -m pytest -q
```

覆盖：分层依赖守卫、路径围栏、命令分级、工具读写/搜索/命令/审批、编排全流程（计划→编码→审查→修复）、危险命令挂起/批准/拒绝恢复、审批状态跨重启恢复、HTTP API 全流程与 SSE 实时流、配置加载。完整验收报告见 `docs/ACCEPTANCE_REPORT.md`。

## 当前边界（后续可扩展）

- 子 Agent 目前按子任务串行执行，尚未做并行调度与依赖图。
- 审批仅覆盖 `run_command`，写文件在仓库内自动执行（符合当前策略）。
- 前端未做会话删除、历史任务切换、diff 高亮。
- 未实现 token 预算与上下文自动压缩。
