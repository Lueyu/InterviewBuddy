# ADR 0024：双旗舰职业主线激活、一账号一方向绑定锁与声明式能力隔离

- **状态**：`ACCEPTED`（修订 [ADR 0020](0020-ai-engineering-product-boundary.md) 中“管理咨询仅历史只读”的条款；其余冻结项维持不变）
- **日期**：2026-12-19
- **关联**：`server/app/platform/runtime/product_boundary.py`、`server/app/ai/packs/binding.py`、`server/app/api/v1/{onboarding,settings_overview,settings_workspaces,auth,projects,projects_ingest,project_cards,config_actions,devices_ws,devices_tasks,sandbox,exams_creation}.py`、`server/app/ai/harness/tools/{toolset,generic/code_tools,generic/exec_tools,generic/workflow_tool}.py`、`packs/{ai-engineering,management-consulting}/pack.json`
- **决策者**：Lueyu

## 背景

[ADR 0020](0020-ai-engineering-product-boundary.md) 在早期收敛期将 `ai-engineering` 设为唯一新建主线，将 `management-consulting` 暂置为 `historical_readonly`。随着管理咨询与大厂战略 / BA 声明式能力包（`packs/management-consulting/`，包含 14 道带 Exhibit 与精确 `answer_key` 的种子题库、`/case` 四阶段状态机、`/pei` 深挖协议、双轨标尺与口述习惯）完备并通过验证，需要正式开放双旗舰职业方向。

但同时暴露两类真实工程风险：

1. **跨职业数据污染**：一个账号先练 AI 工程（积累代码能力域、源码项目记忆、编程题历史），中途切到管理咨询（叠加 MECE 案例、商业尽调记忆），会导致能力雷达、题库抽卷与长期记忆混杂失真，且账号本身已按单工作空间模式（`SINGLE_WORKSPACE_ONLY`）收敛。
2. **能力面越界泄漏**：如果仅在前端隐藏“代码仓库/IDE/沙箱”入口而不做服务端 fail-closed 拦截，管理咨询工作区仍可直接调用 Git 仓库导入、GitHub 仓库列表、源码传输策略、编码实操考试或直调 `code_*` 工具；反之 AI 工程会话也可能误触发咨询专属 `case` 工作流。

## 决定

1. **双旗舰主线并行激活（修订 ADR 0020）**：
   - `PRODUCT_CAPABILITIES["management_consulting_pack"]` 升级为 `status="active_new"`、`new_creation=True`、`switch_to_ai_engineering=False`，与 `ai-engineering` 并列为官方开放的两个旗舰职业包。
   - ADR 0020 中的其余冻结边界**全部继续生效**：自定义行业包创建（`custom_pack_creation`）、Tier-C 本地动态插件（`local_dynamic_plugins`）、MV3 浏览器扩展新配对（`browser_extension_pairing`）、夜间自动记忆整理（`nightly_auto_dreaming`）与 MCP 只读范围均维持冻结。
2. **一账号一方向绑定锁（1-Account = 1-Career Lock）**：
   - 以 `server/app/ai/packs/binding.py` 为唯一判定源（`build_pack_binding_state` / `require_pack_switch_allowed`）。
   - 新注册账号可在注册时（`POST /api/v1/auth/register` 可选 `pack_id`）或在初始化引导完成前自由选择职业方向；一旦满足以下任一条件即自动锁定：`onboarding.pack_locked_at` 已写入、`onboarding.wizard_completed_at` 已写入、`StudySession` 数量 > 0 或 `Exam` 数量 > 0。重放引导（`replay_wizard` / `reset_all`）保留 `pack_locked_at`，不可绕过绑定锁。
   - 锁定后，任何跨方向变更 `pack_id` 或 `industry_key` 的写请求（`PATCH /onboarding/state`、`PATCH /settings/workspace`、`PATCH /settings/workspaces/{id}`）均返回 `409 PACK_BINDING_LOCKED`，携带 `recommended_action="register_new_account"` 与中英文引导；**同方向内**修改 `target_role`、`target_level`、`focus_domains` 或工作区名称始终放行。
3. **单一声明式事实源驱动全链路能力隔离（`PackContract` + `require_pack_capability`）**：
   - 所有 HTTP 门禁与 Agent 工具/工作流门禁统一读取 `PackContract.allows_capability` / `manifest.ui_capabilities`，严禁散落硬编码行业名分支。
   - 缺失 `repo_scan`（如 `management-consulting`）时，Git 仓库导入、ProjectCard 导入、代码深度分析/扫描、`GET /projects/github-repos`、`GET/PATCH /devices/source-policy`、代码/仓库类 `DeviceTask` 及代码类 Edge RPC 统一 fail-closed 返回 `403 PACK_CAPABILITY_DISABLED`；手工项目/案例档案维护保持畅通。
   - 缺失 `code_ide` / `sandbox` 时，显式请求 `practical_format="code"` 或包含 `code` 题型的考试/AI Live 出卷任务、以及 `/sandbox/verify`、`/exams/{id}/questions/{order_no}/run-code` 统一返回 `403 PACK_CAPABILITY_DISABLED`；默认实操题型自动落到 `PackContract.default_practical_format`（咨询为 `case_proposal`）。
   - Agent Harness 侧：`ToolsetComposer` 保证管理咨询会话永不暴露 `code_*`、`run_readonly_command`、`sandbox_run`、`call_local_plugin`；即便绕过工具列表直接调用上述工具，也由 `PolicyEngine` fail-closed 拦截（`PACK_FORBIDDEN` / `FEATURE_FROZEN`）；AI 工程会话直接调用咨询专属 `case` 工作流同样返回 `PACK_FORBIDDEN`（受 `required_pack_capability="case_exhibit"` 与 `allowed_workflows` 双重约束）。

## 备选方案

- **备选 A：恢复多工作空间，让同一账号建两个空间分别承载 AI 工程与管理咨询**。放弃理由：单工作空间模型已简化鉴权、设备配对、配额与记忆归属；重新引入多空间切换会放大跨空间误操作、设备归属歧义与前端状态复杂度，且新建账号已能实现彻底数据隔离。
- **备选 B：允许账号随时切换职业方向并按 `pack_id` 动态过滤历史数据**。放弃理由：现有能力快照、长期记忆、RAG 索引与题目曝光表均为工作区级，中途切方向会造成历史上下文残余与能力评估口径漂移，增加全表过滤心智与回归风险。
- **备选 C：仅在前端按 `ui_capabilities` 隐藏按钮，后端保留宽松接口**。放弃理由：违反 fail-closed 纪律，CLI / MCP / 直接 HTTP 请求或模型工具幻觉仍可触发跨职业接口并写入错误形态数据。

## 后果

- **正面收益**：AI 工程与管理咨询两大主线可并行开放新建；每个账号的题库、能力画像与长期记忆保持纯净；所有能力边界由 `pack.json` 单一声明源自动驱动，新增职业包无需复制大量硬编码判断。
- **负面代价**：同一用户若同时备战 AI 工程与管理咨询，需注册两个独立账号；旧有已产生练习记录的历史咨询工作区不再支持单向切换至 AI 工程（仍可完整读取、导出与继续在管理咨询主线训练）。
- **已知短板**：本 ADR 仅开放官方两个内置声明式包，从零新建第三方行业 Pack（`custom_pack_creation`）仍按 ADR 0020 保持冻结。

## 2026-12-31 修订：官方绑定向稀疏补丁（`workspace_pack_overlay`）

- 激活 `PRODUCT_CAPABILITIES["workspace_pack_overlay"] = "active_new"`，开放常驻 `/pack` 技能与 `packs/<bound_pack_id>/overlay.json` 声明式稀疏补丁（Strategic Merge Patch），允许用户在**已绑定的官方职业包安全天花板内**深度自定义面试官流派、能力域权重、Rubric、追问树、语音面蓝图、表达习惯、ASR 热词、种子题补充与精讲模板。
- **不变红线**：
  1. 一账号一方向绑定锁（`1-Account = 1-Career Lock`）与禁止新建未知第三方 Pack ID（`custom_pack_creation`、`kind="pack"` 写操作）继续冻结；
  2. Monotonic Capability Ceiling（L0 不可变天花板）：Overlay 只允许裁剪工具/能力，严禁在咨询包提权开启 `code_ide`/`repo_scan`/`sandbox` 或引入非 Tier-A 工具/可执行脚本/明文密钥；
  3. 诚实评测标识（Decision 2A）：若 L1 修改削弱核心红线或将过关分压低至 `< 60`，自动打标 `custom_relaxed_rubric=true` 并在报告与设置中透明提示「自定义宽松口径」。

## 表述口径

“InterviewBuddy 当前以单声明式 `PackContract` 驱动 AI 工程与管理咨询双旗舰主线：服务端统一通过 `pack_binding` 保证一账号一方向防数据污染，并通过 `require_pack_capability` 与 `PolicyEngine` 在 REST 接口、考试题型和 Agent 工具/工作流三层执行 fail-closed 能力隔离。”

## 复核触发条件

- 若未来需要开放第三个官方职业包（如产品/算法专项）或解冻自定义 Pack 创建，需核对 `PRODUCT_CAPABILITIES`、新包 `ui_capabilities` 矩阵及对应端到端隔离回归测试。
- 若未来产品形态明确要求单账号多职业并行且愿意承担全表按 `pack_id` 隔离与设备多空间路由成本，应新建 ADR 取代本文的一账号一方向绑定锁条款。
