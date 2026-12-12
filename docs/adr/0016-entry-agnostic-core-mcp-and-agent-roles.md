# ADR 0016: 入口无关内核、全量 MCP 暴露与外部 Agent 角色隔离

> 部分决定已由 [ADR 0020](0020-ai-engineering-product-boundary.md) 取代。只保留读取权限，旧令牌不能恢复提案、教练调用或写入。以下保留原始取舍。

- 状态: `ACCEPTED`
- 日期: 2026-12-11
- 关联: [2026-12-10-generic-harness-and-plugin-packs-design.md](../superpowers/specs/2026-12-10-generic-harness-and-plugin-packs-design.md) §15；`server/app/ai/harness/mcp/{server.py,auth.py,tools_bridge.py,resources_bridge.py,prompts_bridge.py,elicitation.py,gateway.py}`、`server/app/api/v1/mcp_http.py`、`server/app/entrypoints/mcp_stdio.py`、`server/app/domains/study/mcp_coach.py`、`docs/mcp/claude-code-setup.md`
- 决策者: Lueyu

## 背景

在早期版本中，InterviewBuddy 的 MCP 服务仅暴露 5 个手写只读取证工具（`search_bank`、`read_note`、`search_code`、`read_file_lines`、`get_user_memory`），既没有复用通用 Harness 的写提案与工作流能力，也无法向 Claude Code 等外部客户端暴露 `ask_coach`、工作区文档资源或技能 Prompts。同时，一旦通过 `/mcp` 对外部 Agent 开放写提案与教练能力，就必须解决两个高危隐患：
1. 外部客户端是否会绕过人工审批自批高风险变更（如删除工作区、关闭记忆审批、改写 `agent.md`）？
2. 外部 Agent 在对话里是否会直接伪造或写入 `SkillState` / `ExamAnswer` / `Evidence`，污染面试能力诊断证据链？

## 决定

确立**「入口无关内核 + Agent 是角色而非唯一身份 + 评分与审批永不外包」**三项原则：

1. **同一 `HarnessRegistry` 驱动 Web、CLI 与全量 MCP**：
   - `create_harness_mcp_server()`（`server/app/ai/harness/mcp/server.py`）不再手工维护工具清单，而是直接由 `ToolsetComposer` 与 `HarnessRegistry` 自动映射全部 MCP Primitives：
     - **Tools（能力）**：按作用域与设备/Pack 裁剪后的通用工具，并自动附带 MCP Tool Annotations（`T0` → `readOnlyHint`、`T3` → `destructiveHint`、幂等操作 → `idempotentHint`）；
     - **Tools（子 Agent 委托）**：`ask_coach(message, skill?, session_id?)`（`server/app/domains/study/mcp_coach.py`），允许外部编码 Agent 直接委托 InterviewBuddy 跑完带技能、Rubric 与记忆的教练循环；
     - **Resources & Templates**：暴露 `interviewbuddy://capabilities`、`interviewbuddy://settings`（密钥全量脱敏为 `***REDACTED***`）、`interviewbuddy://resources/{kind}/{id}`、`interviewbuddy://profile/{path}`、`interviewbuddy://project-cards/{id}`；
     - **Prompts**：暴露核心技能 + 当前 Pack 技能 + 工作区自创技能（在 Claude Code 中直接呈现为 `/command` 斜杠命令）。
2. **双传输与 H1 作用域令牌隔离**：
   - 同时支持本地 `stdio`（`python -m app.entrypoints.mcp_stdio`）与远程无状态 JSON Streamable HTTP（`POST /mcp`，`server/app/api/v1/mcp_http.py`）。
   - `/api/v1/mcp/tokens` 签发带前缀 `ib_mcp_...` 的 SHA-256 哈希令牌（`generation="mcp"`），绑定工作区与显式作用域子集（`mcp:read`、`mcp:propose`、`mcp:coach`），**不能调用普通 Web REST 管理接口**。
3. **强制权限与评分内核隔离（Never Trust External Agent Approvals）**：
   - MCP 调用方在 `PolicyPrincipal` 中固定标记 `channel="mcp"`，属于不可信外部通道。
   - **永不自批**：外部 Agent 对 `T2` 变更的请求仅生成 `ToolInvocation` 提案（支持 MCP Elicitation 时向用户展示 diff 预览，且强制返回 `status="pending_approval"`、`can_approve=False` 与 `ui_approval_url`）；`T3` 绝不在 MCP 发起 Elicitation，必须回到受控 Web UI 完成确认。
   - **评分只在内核**：`SkillState`、`ExamAnswer`、`Evidence`、`exam` 与 `competency` 对话写工具保持只读；外部 Agent 只能通过 `run_workflow("exam", ...)` 提交作答，由服务端确定性 `rubric_judge` 产生评分与能力更新。
   - **明确不做**：不启用 MCP `sampling`（评分不能依赖未知客户端模型），也不自建完整 OAuth 2.1 授权服务器（作用域 `ib_mcp_...` 令牌已满足端到端鉴权需求）。

## 备选方案

| 方案 | 放弃理由 |
|---|---|
| 保持 MCP 仅作为 5 个只读检索工具的薄接口 | 外部编码 Agent 无法推进面试工作流、读工作区作者层档案或请求专业教练 `ask_coach` |
| 允许外部 MCP 客户端直接批准 `T2` 变更或直接写入 `SkillState` | 一旦外部客户端受本地代码仓库提示注入，将发生静默篡改能力档案、删除数据或越权改配置 |
| 实现完整的 OAuth 2.1 Dynamic Client Registration 服务器 | 增加大量认证复杂度与攻击面；个人/自托管与云端个人访问使用作用域 `ib_mcp_...` 令牌更轻量可控 |

## 后果

**收益**：
- **真正可被外部 Agent 编排的记录系统**：在 Web 端，InterviewBuddy 是主教练；在 Claude Code 中，InterviewBuddy 自动切换为「可信赖的备战记录系统 + 领域专家子 Agent（`ask_coach`）」，零重复逻辑；
- **强安全回归验证**：仓内 `test_mcp_policy.py`、`test_mcp_grading_boundary.py`、`test_mcp_registry_parity.py` 与真实 LLM 端到端测试（[`digital-twin-wave5-20261211.json`](../benchmarks/digital-twin-wave5-20261211.json) `mcp_http_initialize_200=true`, `mcp_http_tools_list_200=true`）确认外部 MCP 无法越权批准或篡改能力分。

**代价与已知短板**：
- 当用户在 Claude Code 中通过 `propose_resource_change` 触发 `T2` 改动（例如创建新笔记或新技能）时，仍需点击返回的 `ui_approval_url` 切回浏览器 Web UI 批准一次，体验上多一次上下文切换；
- 面向第三方大规模 SaaS 客户端生态（需要浏览器 OAuth 弹窗授权而非粘贴 `ib_mcp_...` Token）时，未来仍需补齐 OAuth 2.1 授权码流。

## 表述口径

> InterviewBuddy 的核心能力是**入口无关**的：同一套 `HarnessRegistry` + `ToolsetComposer` + `PolicyEngine` 同时服务 Web、CLI 与全量 MCP（`/mcp` Streamable HTTP + `stdio`）。我们把「Agent 身份」降维为角色——Web 上它是主教练，在 Claude Code 里它是带作用域 `ib_mcp_...` 令牌的记录系统与 `ask_coach` 专家子 Agent；**但无论从哪个入口进来，外部 Agent 永远不能自批 `T2/T3` 变更，能力评分也永远只在服务端内核产生。**

## 复核触发条件

- 若主流 MCP 客户端的 Elicitation 与安全签名批准规范达成不可伪造的人机硬件签名标准，可重新评估是否在安全通道内开放部分低危 `T2` 批准；
- 若开放多方第三方 SaaS 集成平台接入 `/mcp`，须另立 ADR 评估 OAuth 2.1 PKCE 流程与多租户同意屏幕。
