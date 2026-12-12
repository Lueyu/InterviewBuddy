# ADR 0015: 两级插件体系（Tier-A 一方插件 × Tier-B 纯声明式 Domain Pack × 创造模式）

> 部分决定已由 [ADR 0020](0020-ai-engineering-product-boundary.md) 取代。完整行业包创作与 Tier-C 执行已冻结，个人技能和历史读取保留。以下保留原始取舍。

- 状态: `ACCEPTED`
- 日期: 2026-12-10
- 关联: [2026-12-10-generic-harness-and-plugin-packs-design.md](../superpowers/specs/2026-12-10-generic-harness-and-plugin-packs-design.md) §9, §18；`server/app/entrypoints/capability_plugins.py`、`server/app/ai/packs/{schema.py,loader.py,registry.py,resolver.py}`、`server/app/domains/authoring/{plugin.py,validators.py}`、`packs/{ai-engineering,management-consulting}/`
- 决策者: Lueyu

## 背景

InterviewBuddy 最初的题库、能力域、追问树和 UI 开关都耦合在互联网技术/AI 工程语境下。如果要扩展到管理咨询（MBB / Strategy & BA）等全新行业，同时支持开源社区贡献新行业包及用户在聊天中定制个人技能，系统需要回答：**插件应该允许带可执行代码吗？**

类似个人编码 Agent（如单机本地开发 Harness）允许插件直接运行任意 Python/JS 代码并由 Agent 自写热加载；但 InterviewBuddy 同时服务**多租户云端（T1）**与**处理用户敏感履历/代码/NDA Deck 的自托管环境（T2）**——若允许社区 Pack 或运行时 Agent 写入可执行代码，会立即打开服务端 RCE 与跨租户越权通道。

## 决定

采用**两级信任隔离插件架构**，并在安全层之上开放**纯声明式创造模式（Creation Mode）**：

1. **Tier A（一方能力插件 · 仓内可信 Python）**：
   - `server/app/entrypoints/capability_plugins.py` 在启动时显式装配 9 个有序的一方 `CapabilityPlugin`（`study`、`learning`、`bank`、`assessment`、`project`、`config_control`、`devices`、`ingest`、`authoring`），不扫描未知动态目录。
   - 负责注册 `SettingSpec`、`ResourceKind`、`WorkflowSpec`、`VisualKindSpec`、核心技能与 `CodeSourceBridge`。
2. **Tier B（Domain Pack · 纯声明式零代码资产包）**：
   - 存放于 `packs/<id>/`，仅允许 JSON 与 Markdown（`pack.json`、`competencies.json`、`rubrics/*.json`、`grill_trees/*.json`、`starter_bank.json`、`skills/*.md`、`coaching/{delivery_habits.json,asr_hotwords.txt}`）。
   - 启动时由 `server/app/ai/packs/schema.py`（Pydantic v2 `ConfigDict(extra="forbid")`）与 `loader.py` 执行 fail-closed 校验：
     - **严禁可执行后缀**（`.py`、`.sh`、`.js`、`.ts`、`.exe` 等）与符号链接/路径穿越；
     - **严禁明文密钥**（`scrub_chat_secrets`）；
     - `allowed_tools` 必须是 `VALID_TIER_A_TOOL_NAMES` 子集；
     - 若 `twin_coaching.voice_mock_blueprint.supports_inline_exhibit=true`，则 `starter_bank.json` 必须包含至少一道带 `exhibit` 和 `answer_key` 的 Case 题；
     - 默认开箱交付 `packs/ai-engineering`（`is_default: true`）与 `packs/management-consulting`（隐藏 `code_*` 与沙箱工具，启用 `case_exhibit` 与 `pptx_redaction`）。
3. **工作区创造模式（Declarative Creation Mode）**：
   - `server/app/domains/authoring/` 将 `skill`、`pack`、`profile_doc` 注册为可创作资源，Agent 通过 `propose_resource_change` 生成或更新当前工作区专属技能与草稿 Pack。
   - 写入前复用同一套 `PackManifest` / `load_pack_dir` / 密钥校验器（`validators.py`），失败返回 `expected_schema` 供 Agent 自纠错；通过后强制走 `T2` Diff 审批卡，仅在用户于 Web UI 批准后写入 `AuthoredStore` 并热覆盖当前工作区叠加层（`_WS_SKILL_OVERLAYS` / `_WS_PACK_OVERLAYS`），不污染全局或其它租户。

## 备选方案

| 方案 | 放弃理由 |
|---|---|
| 允许 Domain Pack 包含自定义 Python 钩子与工具代码 | 社区 PR 或用户输入 Pack 会直接变成云端任意代码执行（RCE）攻击面，破坏多租户隔离与审计边界 |
| 在内核里通过 `if industry == "consulting"` 硬编码分支 | 每加一个行业都要改动路由、前端判断与提示词代码，回到无法规模化的行业特例泥潭 |
| 彻底禁止运行时 Agent 生成新技能或新 Pack | 丢失通用 Agent 随用户岗位快速长出专属考官技能（如「字节 Agent 岗拷打」）的自扩展体验 |

## 后果

**收益**：
- **RCE 攻击面归零的同时保留完整行业扩展性**：管理咨询包把工具数精确收敛到 `11` 个、切换 `case_proposal` 默认题型与预制 Exhibit 表，零硬编码行业逻辑泄漏进核心引擎（Wave 4 基准咨询专项 `10/10`、创造模式 `5/5` 全过，见 [`generality-wave4-20261210.json`](../benchmarks/generality-wave4-20261210.json)）；
- **前端与工具面自动联动**：`ui_capabilities`（`code_ide`、`repo_scan`、`docker_sandbox`、`case_exhibit`、`pptx_redaction`）与 `PackContract` 在启动时校验一致，非技术类工作区不再暴露无关的代码 IDE 与仓库扫描按钮。

**代价与已知短板**：
- 如果一个新行业需要**全新的确定性外部连接器或全新的数据结构执行引擎**（而不是组合已有工作流/Rubric/Exhibit/视觉块），纯声明式 Pack 无法独自完成，仍须由仓内 Tier-A 开发者先补齐通用原语；
- 当前创造模式生成的草稿 Pack 与技能保存在工作区级 `AuthoredStore` 叠加层中，尚未内建一键打包导出为仓内 PR 的 CLI 命令，需通过 `interviewbuddy profile pull` 手动拷贝整理。

## 表述口径

> 我们没有为了省事而允许不可信插件跑 Python 代码，而是把扩展性拆成**「可信仓内 Python 原语（Tier A, 9 个）× 不可信纯数据 Domain Pack（Tier B）」**：任何社区或 Agent 创作的新行业包都只能以声明式 JSON/Markdown 裁剪并组合已有能力，在保留创造模式自扩展能力的同时把插件层 RCE 风险降为零。

## 复核触发条件

- 若新增行业需要新的视觉呈现原语（`VisualKindSpec`）或新的交互式题型校验（超越现有 `code` / `case_proposal` / `spot_bug` / `exhibit`），须先在 Tier A 抽象通用原语并评审安全边界，再暴露给 Tier B Pack 引用；
- 若未来需要开放公开 Pack 市场分发，须另立 ADR 规定签名校验、版本号兼容策略与隔离评测门禁。
