# zou-coding-agent 设计文档

日期：2027-01-01

## 目标

构建一个全新、可本地运行的多智能体自主编码 Agent：用户给出本地仓库与任务目标，Planner/Coder/Reviewer 协作完成拆解、修改代码、执行验证与审查修复；危险操作挂起等待网页确认。

## 关键决策

- 技术栈：Python + FastAPI + SQLite + SSE；前端为零构建原生单页。
- 模型接入：OpenAI 兼容 API（`.env` 配 base_url/api_key/model）。
- 形态：多 Agent 协作（Planner / Coder / Reviewer，审查不通过触发修复轮次）。
- 权限：工作区内自主读写；命令按 safe/confirm/forbidden 三级，confirm 需审批，forbidden 永不执行。
- 分层：`api → application → domain`，`infrastructure` 实现端口，`main.py` 组合根；测试用 AST 强制守卫。

## 组件

- domain：models / policy / errors
- application：ports / prompts / agents(planner,coder,reviewer) / orchestrator
- infrastructure：sqlite_store / llm_openai / tools
- api：app / schemas
- frontend：index.html / styles.css / app.js

## 数据流

任务创建 → Planner 生成子任务 → Coder 工具循环 → （审批暂停与恢复）→ Reviewer 审查 diff → 通过或追加修复任务 → 任务完成/失败事件落库 → SSE 推送到前端。

## 安全与错误处理

- 模型失败：任务置 failed 并写 `task.failed`，错误原文可见，不伪装成功。
- 工具错误/命令非零退出：作为 tool 消息返回给模型并记录事件。
- 审批：持久化在 SQLite；批准/拒绝后恢复 Coder 上下文继续。

## 测试策略

确定性部分（分层、策略、工具、编排状态机、API 冒烟）用 pytest；LLM 用脚本化 FakeLLM 替代。
