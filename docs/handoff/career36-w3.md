# CAREER-36 · Wave 3 (W3) 完成交接单

- **分支 / 工作树**：`feat/career36-w3-ui-a11y-routing`（基于 `origin/dev` `79364b7` 并已合拢 PR #305 React Query 与 `/api/v1/library/summary` 单请求缓存契约）
- **覆盖清单**：全部 11 项 UI / 路由 / 可访问性 / 文案诚实化审计问题 + 3 项衍生修复（`IB-16, IB-17, IB-18, IB-23, IB-31, IB-32, IB-33, IB-34, IB-35, IB-36, IB-37` + `B-01, B-04, B-05`）

---

## 一、Figma 基准标定与双轨改动摘要

### Gate 1 · Figma 视觉基准与归档标定（`IB-35`）
- **有效真值文件**：`tNtqyWj9mv9MeVCylv4Gas`
  - W1 基准页 `10:2`（`14:2` / `14:207` / `14:322` / `15:2` / `15:101`）
  - W3 新增定稿页 `20:2`（`03 · InterviewBuddy W3 · Honest UI, Routing & A11y`，含 `22:2` 路由/协议真值索引、`22:76` 题库与资料、`23:2` 设置与设备、`23:125` 松烟夜间关键状态集、`24:2` 移动端 `390px` + 焦点圈焦）
- **非破坏式历史归档**：已为旧文件与旧页加上 `[Archived · Historical ...]` 前缀（`tNtqyWj9mv9MeVCylv4Gas` `0:1`、`Ut32IePZNTwxDV80P2UdG0` 全 5 页、`Hs6iSCHD6qytkFfjo9aKDJ` 全 14 页），并将现行 Figma/路由/CLI 真值表落盘至 `docs/design/figma-baseline.md`。

### 轨道 A · 资料溯源、通勤播客诚实态、BYOK 校验、产品边界与文案去内泄（`IB-16, 17, 18, 23, 36`）
- **`IB-16`**：移除 `/library` 固定 5 节点伪因果图，将真实可回查来源（`NOTE-{id}` / `PROJ-{id}` / `SET-{id}`）聚合进 `GET /api/v1/library/summary`（保留 PR #305 单 GET 缓存不变量），`/library` 落地键盘可达的 `library-source-list` 并支持 `/collections?note={id}` 自动定位原文。
- **`IB-17`**：`POST /api/v1/podcasts/commute` 新增 `confirm_save_question: bool = False`，无匹配素材时不再静默往私题库写合成题，而是返回讲稿预览与 `requires_bank_confirmation=True`；前端严格呈现四态（`讲稿草稿` / `音频合成中` / `云端可播` / `本机已缓存` 真实查 Cache API）并提供显式确认入库按钮 `commute-confirm-save-bank-btn`。
- **`IB-18`**：`localByokVault.ts` 新增 `verified` 字段与 `saveLocalLlmCandidate()`，未校验候选绝不编入 `encodeLocalByokHeader()`；切换厂商预设立即清空未保存的 `apiKeyInput`；拆分为「仅保存为候选」与「测试连通并设为主力」（失败保留旧主力），新增 `model-scope-summary` 并接通 `defaultFocus`（`asr`/`tts`）。
- **`IB-23`**：新增 `server/app/platform/runtime/product_boundary.py` 暴露唯一权威能力矩阵 `PRODUCT_CAPABILITIES`（`active_new` / `historical_readonly` / `manual_only` / `frozen`），新建引导仅开放 `ai-engineering`（历史咨询空间只读），同步收敛 `README.md` / `README.en.md` / `docs/getting-started.md` / `docsContent.ts` 并清除失效旧路径。
- **`IB-36`**：`PublicLandingPage.tsx` 与 `PluginsAndEdgeCenter.tsx` 彻底移除内部标识符泄漏（`ws_hub.py`、`PRIVACY_BLOCKLIST_DENIED`、`ASK_APPROVAL_REQUIRED`、`EXAMPLE_READ_ONLY`、`SkillState +0.00` 等），补齐冻结能力的人话说明（`nl-skill-frozen-reason` / `tier-c-frozen-reason`）与剪贴板失败手抄回退。

### 轨道 B · 路由真值统一、中英双语、键盘可达性、高对比度与流状态收敛（`IB-31, 32, 33, 34, 35, 37, B-01, B-04, B-05`）
- **`IB-31` & `B-01`**：新增前后端共享路由真值 `server/app/ai/harness/tools/generic/route_manifest.py` 与 `web/src/interview/routes.ts`；桌面侧栏收敛为 5 项（与 Figma `14:2` 对齐，`/plugins` 高亮第 5 项）；移动端保留 4 项底栏 + 顶栏常驻设置入口（`mobile-topbar-settings-btn`，全页顶栏控件 `<= 4`）；补齐 `/settings/twin -> /twin`、`/settings/devices -> /settings?tab=devices`、`/competency -> /twin` 重定向与 `?voice=1`/`?focus=voice|asr|tts` 自动展开；`ui_navigate` 对非特权账号拦截 `/dev/telemetry` 与 `/settings?tab=diagnostics`（`UNAUTHORIZED_NAVIGATE_TARGET`）。
- **`IB-32`**：修齐 `/library`、`/twin`、`/settings`、顶栏/侧栏及 `document.title` 的英文国际化，消除硬编码中文。
- **`IB-33` & `B-04`**：新增 `useDialogFocusTrap.ts` 接入 `MobileBottomSheet`、`EdgePairingDrawer` 与 `TaskCenterDrawer`；新增 `skip-to-main-link -> #ia-main-content`；`CommandPalette.tsx` 跟踪 `resultsQuery`，空结果按 `Enter` 严格无操作且 `Esc` 关闭后恢复焦点。
- **`IB-34`**：`tokens-v4.css` 及核心样式表将亮/暗输入与控件描边对比度提升至 WCAG `>= 3:1`（Light `#8b816f` 3.81:1 / Dark `#7a7265` 3.50:1），并补齐清晰 `focus-visible` 焦点环。
- **`IB-37`**：收敛 `useConversation.ts` 与 `client.ts`：终止态最多执行 1 次收尾刷新（零 `setTimeout` 轮询），切会话/卸载立即 abort，仅在断线且仍生成中时启用有界指数退避（`2s -> 4s -> 8s -> 10s`）。
- **`B-05`**：逐项核查消费方后保留活跃的 `config.py` `portal_*` 与 `ai/eval` 导出，安全清理 `chat.css` 中零消费方的 `-247` 行历史残留规则。

---

## 二、验收实证

| 验证项 | 结果 |
| --- | --- |
| 前端 `typecheck` / `test` / `extension` / `build` | `tsc --noEmit` 0 错、`393/393 passed`、`5/5 passed`、`vite build` 0 错 |
| 后端隔离 PG 回归（`test_library_summary_api`、`test_w3_library_podcast_boundary`、`test_w3_routing_parity`、`test_architecture_boundaries`、`test_generic_tools_errors`、`test_product_boundary`、`test_podcasts`、`test_podcast_v5_model_resolution`、`test_w3a_topology_quota_podcast`、`test_v3_anti_fake_ai_live_counterfactual`） | 全绿（21 + 61 passed，1 opt-in live skipped） |
| `packages/codekit` + `packages/cli` 离线套件 | `177 passed, 0 failed` |
| CI 静态门禁（`test_ci_gate.py` + 阻断式 Ruff + 架构四层与 `<= 550` 行） | `11/11 OK`、`All checks passed!` |
| Gate 3 独立对抗式真机浏览器终验（`http://127.0.0.1:18769`，桌面 `1440×900` & 移动 `390×844`、亮/暗、中/英、纯键盘无鼠标、Figma 4 图逐屏对账） | 全部 8 组 PASS，**0 P0 / 0 P1 / 0 P2**（初测发现移动端 `/library` 顶栏 5 控件 P2，已移除冗余搜索按钮并复测确认 4 控件与 0 溢出） |

---

## 三、下一步（W4 · 真实评测与社招演示包）

W3 PR 合入 `dev` 且 CI 全绿后，从最新 `origin/dev` 切 `D:/agent-interview/.tmp/w4-worktree` 执行 **W4（`IB-20, IB-21, IB-22, IB-30` + `R01–R08` 最小探针 + 5 分钟现场演示 / 15 分钟白板架构稿）**；执行真实 LLM 评测前须先向用户确认 API 预算上限。W4 合入 `dev` 且 CI 全绿后，推进 `dev -> master` PR 与阿里云 ECS 发布验收。
