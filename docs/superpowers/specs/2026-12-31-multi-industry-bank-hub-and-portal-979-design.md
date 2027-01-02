# `agent-interview.icu` 979 题全量沉淀 & InterviewBuddy 多行业公开题库广场架构设计规格书

> 日期：2026-12-31  
> 状态：待用户签收（Spec + Figma Page 22）  
> Figma 基线页：`InterviewBuddy-v3` · `22 · Portal 979 & Multi-Industry Bank Hub`（`https://www.figma.com/design/rBHYgnWArsOJIXCivCmN87/InterviewBuddy-v3?node-id=530-2`）

---

## 1. 背景与物理约束（实测数据基线）

本设计同时解决两个耦合演进目标：
1. 将负责人云端账号（`https://interview-buddy.com`，工作空间 `personal`）中全部 **979 道精编面试题** 无损清洗、架构重构后沉淀至公开静态研习门户 **`https://agent-interview.icu/`**；
2. 彻底替代 InterviewBuddy 公开顶栏与页脚粗暴外链至 `agent-interview.icu` 的旧做法，升级为 **`interview-buddy.com/banks` 多行业公开题库广场**，并与工作台 `/library/questions` 打通**零 LLM、幂等、脱敏的 `ib-bank/v1` 便携题库包导入导出闭环**，为后续不同行业题库资源共享建立统一底座。

### 1.1 云端 979 题全量实测体检表（2026-12-31 只读全量拉取 `979 / 979` 题）

| 审计维度 | 实测数据 | 架构与工程影响 |
|---|---|---|
| 总题量 & 接口完整性 | **979 题**（0 拉取错误，原始 JSON 14.73 MB） | 相对当前 `.icu` 线上 64 题扩张 **15.3×**，旧单页内联架构（229 KB → 6–10 MB）物理不可行 |
| 来源构成 | `USER_PRIVATE` **764** / `PUBLIC_LICENSED` **157** / `GENERATED` **58** | 全部纳入账号沉淀范围，需统一脱敏规范与来源标注 |
| 题型分布（8 种） | `open` **825** / `behavioral` **68** / `coding` **46** / `code` **4** / `mcq` **12** / `multi_choice` **10** / `spot_bug` **8** / `fill_blank` **6** | 必须提供**双模态互动组件**：开放/手撕题走「30 秒口述骨架遮罩 + 连环追问」，36 道客观/填空/挑错题走「点选/填词即时判分」 |
| 解析体量与质量 | 空解析 **0**、缺 Rubric **0**、重复标题 **0**；中位数 **5,780 字**、最大 **8,494 字**、总字数 **5,584,700 字**；<200 字仅 **7 题**（均为 `mcq`/`multi_choice`/`fill_blank` 简明选项解析） | 信息密度极高，绝不能通过截断或走 LLM 重抽破坏结构化内容 |
| Mermaid 图表密度 | **961 / 979 题（98.2%）** 正文含 ` ```mermaid ` 架构图 | 旧 `portal/build.mjs` 会把它渲染成原始代码块，新版必须支持**暖宣纸 / 松烟深墨双主题自适应 Mermaid 渲染** |
| 9 大支柱归类 | 961 题已归 9 柱；**18 题**散落旧 topic（`memory`: 7 / `eval`: 6 / `turnfuse`: 5） | 构建管道确定性归一化：`memory → 七、RAG与记忆系统`、`eval → 四、评测`、`turnfuse → 三、Harness与框架选型` |
| 归一化后 9 柱精确分布 | 工程底子 **121** / LLM与Agent原理 **142** / Harness与选型 **131** / 评测 **97** / 线上工程化 **119** / 场景与取舍 **132** / RAG与记忆 **129** / LLM底层与推理 **69** / 算法与手撕 **39** | 合计精确 **979 题** |
| 脏企业来源 & 隐私体检 | 真实密钥 **0**、真实个人邮箱/手机号 **0**（3 处示例邮箱与 1 处 `13800138000` 均为代码/脱敏示例）；**182 题** `company` 含 `小红书面经` / `通用/多公司（作者为福报厂 22 届...）` 等未脱敏备注；正文仅 **1 题（`XHS-867`）** 提及；**961 题**含 `InterviewBuddy / AIDR` 案例段 | 强制跑确定性脱敏清洗器（剥离原帖作者线索，保留 `小红书` 作为真实招聘企业名），统一将工程实战段落标为公开「参考工程案例（InterviewBuddy / AIDR）」 |
| 旧 SEO 链接兼容 | 线上旧 `/questions/q-1/`..`/q-64/` 中 **63 / 64** 可按 `short_code` 精确映射，仅 `q-7`（`rag-007`）不在云端账号内 | 全量 979 题采用永久 `short_code` slug（如 `/questions/rag-001/`），同时为 `q-1`..`q-64` 生成零 JS 规范跳转页（`q-7` 跳转 `/questions/?q=增量索引`），保证 0 个 404 |

### 1.2 双环境运行拓扑约束（Topology-First）

| 载体 | 物理宿主 | 职责边界 | 严禁越界红线 |
|---|---|---|---|
| **`agent-interview.icu`** | 阿里云香港 OSS（`agent-interview-icu`，`oss-cn-hongkong`，免备案纯静态） | AI Agent 垂直 979 题深度研习门户 + SEO 流量入口 + `bundles/` 静态题库包 CDN 分发（含只读 CORS 白名单给 `interview-buddy.com`） | 零后端数据库、零登录态、不托管任何用户私有数据 |
| **`interview-buddy.com`** | 阿里云大陆 2vCPU/2GB Windows ECS + PostgreSQL | 公开 `/banks` 多行业共享广场（纯前端静态渲染 + 浏览器直拉 OSS 包）+ 登录后 `/library/questions` 无损分批事务导入与脱敏导出 | **严禁**让 2C2G ECS 扛大体积题库包下载带宽；**严禁**让大陆 ECS 后端在请求链路中同步拉取香港/海外 URL；**严禁**对已结构化 `.ib-bank.json` 走 LLM 重抽 |

---

## 2. 核心架构设计：双层静态主权 + 统一 `ib-bank/v1` 协议

```text
[负责人云端/本地账号 979 题] ──(导出 + 确定性清洗与隐私扫描)──► [ib-bank/v1 主源包]
                                                                    │
                 ┌──────────────────────────────────────────────────┴───────────────────────────────┐
                 ▼                                                                                  ▼
   [本仓 portal/ 静态构建器 (ECS 打包排除)]                                      [自动切片生成器 (1 全景 + 4 专项 + 管理咨询包)]
     ├─ 首页: 暖宣纸编辑导览 + 4 精选路线 + ⌘K 瞬搜                                   ├─ bundles/registry.json (~35 KB 轻量目录)
     ├─ /questions/: 轻索引 (~120 KB gzip) + 多维客户端秒筛 + 40题/页                  ├─ bundles/<slug>.ib-bank.json (结构化无损包)
     ├─ /questions/<slug>/: 979 独立静态精读页 (Mermaid + 遮罩 + 互动判题)              └─ bundles/<slug>-markdown.zip (分支柱精编笔记)
     ├─ /questions/q-1..64/: SEO 规范跳转页 + 原有 /paths /guides /labs /about /en                    │
     └─ 发布至香港 OSS (agent-interview-icu) ◄────────────────────────────────────────────────────────┘
                                                                                                      │ (浏览器直连下载 / 验签)
                                                                                                      ▼
                                                                      [interview-buddy.com/banks 多行业公开题库广场]
                                                                        ├─ 行业筛选: AI 工程 / 管理咨询 / 共建中行业槽位
                                                                        ├─ 在线样题预览 + 按支柱勾选子集 + 双格式下载
                                                                        ├─ AI 旗舰包内自然互链「去 agent-interview.icu 精读 ↗」
                                                                        └─ 「一键导入工作台」→ 浏览器直拉 JSON + SHA-256 校验
                                                                                             │
                                                                                             ▼ (POST /api/v1/bank/packs/import)
                                                                      [2C2G ECS 后端 · 零 LLM 幂等事务入库 (<1s)]
                                                                        ├─ 严格 Pydantic 校验 + XSS/注入清洗 + 单包 <=15 MB
                                                                        ├─ 按 content_hash + short_code 幂等去重
                                                                        ├─ 写入当前 workspace_id + generation_meta.pack_* 血缘
                                                                        └─ 对称能力: GET /api/v1/bank/export 脱敏导出共享包
```

### 2.1 `ib-bank/v1` 开放便携题库包协议（与 `PackStarterBankFile` 同源演进）

为了遵守「一概念只定义一次」，`ib-bank/v1` 严格兼容 [`server/app/ai/packs/schema.py`](file:///d:/agent-interview/server/app/ai/packs/schema.py) 中的 `PackStarterQuestionSpec`（含 `exhibit`、`options`、`blanks`、`code_snippet`、`rubric_points`），并扩展跨行业共享所需的元数据与防重指纹：

```json
{
  "schema_version": "ib-bank/v1",
  "pack": {
    "slug": "ai-agent-full-979",
    "version": "2026.12.31",
    "industry_key": "tech_ai",
    "industry_name_zh": "AI 工程",
    "industry_name_en": "Tech & AI Engineering",
    "pack_id": "ai-engineering",
    "title_zh": "AI Agent 社招全景题库（全量 979 题）",
    "title_en": "AI Agent Senior Interview Bank (979 Questions)",
    "summary_zh": "完整覆盖 9 大能力支柱与 8 种题型，附结构化原理图解、评分要点 Rubric 与参考工程案例。",
    "license": "CC-BY-NC-SA-4.0",
    "author": "InterviewBuddy Curated",
    "portal_url": "https://agent-interview.icu/questions/",
    "updated_at": "2026-12-31T00:00:00Z",
    "question_count": 979,
    "content_sha256": "<sha256-of-canonical-questions-array>",
    "taxonomy": [
      { "key": "一、工程底子", "count": 121 },
      { "key": "二、LLM与Agent原理", "count": 142 }
    ]
  },
  "questions": [
    {
      "short_code": "XHS-002",
      "slug": "xhs-002",
      "content_hash": "sha256:...",
      "title": "Agent Harness 的职责与边界怎么划分？",
      "qtype": "open",
      "topic": "三、Harness与框架选型",
      "skill_key": "agent",
      "difficulty": 4,
      "companies": ["字节跳动", "美团", "商汤科技"],
      "frequency_badge": "高频",
      "tags": ["三、Harness与框架选型", "核心100题", "自研Harness与框架选型"],
      "options": null,
      "answer_index": null,
      "answer_indices": null,
      "blanks": null,
      "code_snippet": null,
      "exhibit": null,
      "rubric": ["..."],
      "answer_markdown": "### 一、底层原理与机制拆解...",
      "summary_one_liner": "...",
      "oral_skeleton": ["1. ...", "2. ...", "3. ..."]
    }
  ]
}
```

### 2.2 确定性数据清洗与隐私门禁（`scripts/bank_sanitize.py`）

每次从个人账号导出公开包时强制运行自动化门禁（任一 P0 红线失败即阻断构建）：
1. **支柱归一化**：`memory → 七、RAG与记忆系统`、`eval → 四、评测`、`turnfuse → 三、Harness与框架选型`，断言 100% 落在 9 大标准支柱内。
2. **来源/企业字段脱敏清洗**：
   - 剥离原帖作者身份线索（`作者为福报厂 22 届校招...` → `大厂通用高频`）；
   - 将渠道型标记 `小红书面经` / `小红书面经(高频)` 归一为 `社招真实面经`（同时保留纯企业名 `小红书`）；
   - 统一全角/半角分隔符，拆分为结构化 `companies: string[]` + `frequency_badge`（`高频` / `真题` / `必考`）。
3. **正文卫生处理**：
   - 审查并清理 `XHS-867` 等正文中的渠道/博主字样；
   - 保留 961 题中的 `InterviewBuddy / AIDR` 实战案例段，并将标题中的第一人称私人措辞（如 `[本人项目]`）统一润色为公开可读的「参考工程案例（InterviewBuddy / AIDR）」；
   - 零放行扫描：拦截真实 `sk-`/`ghp_`/`AKIA` 密钥、非示例个人邮箱、非 `13800138000` 占位手机号。
4. **内容指纹**：按 `sha256(normalize(title) + "|" + qtype)` 生成稳定 `content_hash`，用于跨工作台幂等去重与包版本升级。

---

## 3. 双站信息架构与交互体验设计（对标 SOTA）

### 3.1 `agent-interview.icu`（979 题全量静态精读门户 · 本仓 `portal/`）

- **性能与体积硬预算**：
  - 首页 `/`：`< 90 KB`（暖宣纸编辑导览 + 4 精选路线卡片 + 9 支柱全景入口 + `⌘K` 全站瞬搜，不再内联 64 题全文）；
  - 目录页 `/questions/`：静态壳 `< 45 KB` + 轻量化 JSON 索引 `/data/questions-index.json`（含 979 题 `slug/code/title/topic/qtype/difficulty/companies/tags/summary/word_count`，gzip 后 **~110–140 KB**），支持毫秒级前端多维筛选（9 支柱 / 题型 / 难度 / 精选专题 / 本地掌握态）+ 40 题/页分页，单行整行可点；
  - 979 个独立精读页 `/questions/<slug>/`：全量静态 HTML（极致 SEO），按题型渲染对应交互：
    - **开放/行为/手撕题（943 题）**：顶部「30 秒口述骨架」磨砂遮罩自测卡 + 本机 `localStorage` 三态掌握标记（`已讲透` / `漏点待复测` / `未自测`）+ 结构化目录侧栏 + 高频连环追问折叠区；
    - **客观互动题（36 题：`mcq` / `multi_choice` / `fill_blank` / `spot_bug`）**：支持真实选项点选、多选提交、`{{blank_0}}` 填词核对与即时错因解析；
    - **961 题 Mermaid 图表**：仅在页面含 `mermaid` 代码块时懒加载本地自托管 `mermaid.min.js`（不依赖易被墙的海外 CDN），使用暖宣纸 / 松烟深墨双主题变量动态渲染 SVG，杜绝暗色模式白底块；
  - **90/10 极简引流纪律**：顶栏不放广告大按钮，仅在单题页末尾放置上下文纸签注（“答案读透了？结合你自己的代码开口练 3 分钟 →”）及右侧栏「导入本题到 InterviewBuddy」「下载单题 `.md`」。
  - **存量路由 100% 保留**：保留 `/paths/ai-agent-engineer-0-1/`、7 篇 `/guides/*`、2 篇 `/labs/*`、`/about/`、`/en/`（英文化导航外壳 + 原文中文说明），并为旧 `/questions/q-1/`..`/q-64/` 生成静态规范跳转页。

### 3.2 `interview-buddy.com/banks`（多行业公开题库广场）& `/library/questions`

- **入口替换**：将 [`PublicChrome.tsx`](file:///d:/agent-interview/web/src/public/PublicChrome.tsx#L267-L273) 与 [`PublicLandingPage.tsx`](file:///d:/agent-interview/web/src/public/PublicLandingPage.tsx#L788) 中硬链到 `agent-interview.icu` 的「题库」改为站内 `<Link to="/banks">`（`activeSection="banks"`），严格保持桌面 `1fr auto 1fr` 顶栏对齐不变量与 `1240px` 内容轨对齐。
- **行业分类与“主包 + 精选切包”目录（全部由主源自动构建，零重复维护）**：
  - **AI 工程（5 个可用包）**：① 全景 979 题旗舰包（附「去 `agent-interview.icu` 在线精读 ↗」）；② 核心高频 100 题冲刺包（100 题）；③ 手撕代码与线上排错专项包（58 题：`coding/code` 50 + `spot_bug` 8）；④ Agent/RAG 客观互动自测包（36 题）；⑤ 大厂社招高频面经精选包（清洗后真实企业高频子集）；
  - **管理咨询（1 个可用包）**：MBB / Strategy Case & PEI 实战包（直接打包 [`packs/management-consulting/starter_bank.json`](file:///d:/agent-interview/packs/management-consulting/starter_bank.json) 14 题，含 Exhibit 表格预览）；
  - **生态共建行业槽位**：后端与分布式、产品与商业、金融与量化（清晰标注「共建中」并引导导出共享或 PR 投稿，严禁塞假题）。
- **无损导入 & 脱敏导出接缝契约**：
  - **零后端外网拉取**：`/banks` 首页优先读前端内联的轻量 `registry` 快照秒开，并异步刷新 `https://agent-interview.icu/bundles/registry.json`（超时自动降级展示静态快照 + 重试）；用户点下载直接走 OSS；点「一键导入工作台」由**浏览器端**拉取 `.ib-bank.json` 并校验 `content_sha256`（未登录则跳转 `/login?next=/banks?import=<slug>` 登录后自动弹出导入抽屉），再调用：
    - `POST /api/v1/bank/packs/import?dry_run=true|false`：严格 `ib-bank/v1` Pydantic 校验（单包 `<= 15 MB`、题数 `<= 2,000`、HTML/Markdown XSS 消毒），按 `content_hash` + `short_code` 与当前工作空间幂等去重；`dry_run=true` 返回精确预检统计（`will_insert` / `will_skip` / 按支柱计数），`dry_run=false` 按 100 题/批事务写入 `workspace_id = ws.id` 并在 `generation_meta` 写入 `pack_slug`、`pack_version`、`content_hash`；
    - `GET /api/v1/bank/export?format=ib_bank_json|markdown_zip&scope=...`：复用同一套脱敏管道，供任意登录用户在 `/library/questions` 将已勾选/当前筛选/自有题库一键导出为可共享的 `.ib-bank.json` 或按支柱分卷 `.zip`（强剥离考试记录、记忆、简历与隐私凭据）。
  - **工作台 `/library/questions` 集成**：工具栏新增「从广场导入 / 导出题库包」入口，打开单层右侧抽屉（**零嵌套弹窗**），内部以双 Tab 切换「导入结构化包（拖入 `.ib-bank.json`、直接粘贴 AI 输出 JSON 并自动剥离 Markdown 代码围栏，或直选广场包 + 幂等预检）」与「脱敏导出共享包」，与现有「粘贴零散面经（LLM 抽取）」清晰分流。
  - **BYO-AI 行业题库生成简易指导（用户签收追加需求）**：在 `/banks` 公开题库广场底部共建区与 `/library/questions` 导入抽屉内，均内置极简 3 步引导——① 输入/快捷选择目标行业、岗位方向与题数（如 `产品经理 / 金融投行 / 生物医药 / 20 题`）；② **一键复制完整结构化 Prompt**（直接贴入用户自己的 ChatGPT / Claude / Gemini / DeepSeek 等任意 AI，严格约束输出合法 `ib-bank/v1` 纯 JSON、多题型分布、Markdown 解析与 `rubric`）；③ **直接粘贴 AI 生成的 JSON 或上传 `.ib-bank.json`** 一键预检导入自己的工作台，并支持脱敏导出分享给同行业同行。

---

## 4. Figma 签收与全局协调性自审（Gate 1）

Figma 页面：`InterviewBuddy-v3` → `22 · Portal 979 & Multi-Industry Bank Hub`（`node-id=530-2`），共 7 张完整可编辑画板（100% 绑定 `Color` Light/Dark 变量、零截图拼贴、零未定义字体）：
- `01` (`530:3`)：`agent-interview.icu` 979 题大厅（Desktop 1440px · Day）
- `02A / 02B` (`530:194`, `530:307`)：`agent-interview.icu` 单题精读与互动自测页（Desktop 1440px · Day & Night）
- `03A / 03B` (`531:43`, `531:210`)：`interview-buddy.com/banks` 多行业公开题库广场（Desktop 1440px · Day & Night）
- `04` (`531:377`)：`/library/questions` 导入/脱敏导出双轨抽屉 + 5 视图边界状态矩阵（Empty / Loading / Importing / OSS Degraded / Demo Read-Only）
- `05A / 05B / 05C` (`532:67`)：移动端真机扣栏套件（`360×680` Android Day `.icu` 979 题大厅 & `/banks` 广场 + `390×700` iPhone Night 子集导入底抽屉）

### 10 项反 AI-Slop 预交付核查表

| # | 核查项 | 状态 | 证据说明 |
|---|---|---|---|
| 1 | 禁止列表左侧装饰色条 | **Pass** | 全站列表、卡片、抽屉均为纯细线/留白排版，0 条装饰色条 |
| 2 | 禁止重复废话提示 | **Pass** | 仅保留非显而易见的约束说明（如 `localStorage` 边界、零 LLM 耗时、幂等跳过规则） |
| 3 | 禁止嵌套弹窗 | **Pass** | 样题预览与支柱子集选择采用原地展开卡；导入/导出合并为单抽屉双 Tab |
| 4 | 文案说人话 & 动作明确按钮 | **Pass** | 按钮均为具体结果动词（`一键导入到工作台`、`确认导入 157 道新题`、`导出 .ib-bank.json`），0 个泛化 `确定` |
| 5 | 清理页面杂元素 | **Pass** | 顶栏 `<= 5` 项；`.icu` 90/10 极简引流无广告横幅；移动端仅 2 层 Chrome（88px，内容占比 87%） |
| 6 | 醒目标签仅留给异常/待处理 | **Pass** | 仅 `待复测` 使用朱砂红提示；常规行业/支柱/已归档标签统一低饱和静音态 |
| 7 | 媒体/图表尺寸占位防位移 | **Pass** | SpotDoodle 与 Mermaid 容器均预留固定 `aspect-ratio`/最小高度占位，CLS = 0 |
| 8 | 单主操作整行可点 | **Pass** | `.icu` 桌面端与 `360×680` 移动端题目行均为整行 `<a>` 可点区域，无尾随小查看按钮 |
| 9 | 成熟应用心智模型 | **Pass** | 对标 LeetCode Study Plan（专题切片）× HuggingFace Datasets（公开包卡片/校验）× Raycast（一键安装） |
| 10 | 单页唯一同构骨架屏 | **Pass** | 在 Frame `04` 明确锁定 1:1 匹配 2 列卡片与行高的单一骨架结构 |

---

## 5. 诚实代价清单（Reversible Trade-Off Ledger）

| 刻意放弃 / 暂缓的能力 | 当前阶段够用的事实依据 | 什么量化条件下推翻重做 |
|---|---|---|
| **暂不做站内多租户 UGC 社区发帖/点赞/审核后台** | 当前真实可用行业为 2 个（AI 工程 + 管理咨询），2C2G 单机 ECS 承担 UGC 存储、反垃圾与版权审核的边际运维债远高于收益；声明式 PR/静态注册表 + 站内脱敏导出文件互传已能零摩擦流转 | 外部社区贡献者月度提交新行业题库包 **`>= 10` 个**，或单月独立非官方作者 **`>= 5` 人** 时，将 `registry.json` 升级为 DB 托管 + 审核队列（`ib-bank/v1` Schema 100% 向前兼容） |
| **暂不机翻 979 题全部 558 万字正文为英文** | 979 题均为中国大陆社招高频工程深度中文解析，直译 558 万字 API 费用高、技术术语易失真；`/en/` 保留英文化外壳与说明即可服务海外检索与浏览 | 英文自然流量连续 3 个月占比 **`>= 25%`** 或海外付费/注册转化明确需求时，优先只精译「核心 100 题」 |
| **采用工作空间私有副本导入而非跨租户共享引用表** | 979 题完整副本每工作空间仅占 Postgres ~6 MB（JSONB/TOAST 压缩后 ~1.8 MB），500 活跃工作空间总占用仍 `< 1 GB`，却能让用户自由编辑、加注、删改且零侵入现有考卷/RAG/错题本查询 | 活跃导入大包工作空间数 **`>= 500`** 且数据库体积逼近 ECS 磁盘 60% 时，将 `answer_html` 抽离为按 `content_hash` 去重的内容寻址只读正文表（Copy-on-Write） |
| **Mermaid 采用客户端自托管懒加载而非构建期无头浏览器预渲染 961 张 SVG** | 在构建期用 Puppeteer 渲染 961 张双主题 SVG（1,922 张）会让单次本地构建耗时拉长 5–10 分钟且 OSS 上传量增至数千小文件；单题页懒加载一份自托管 `mermaid.min.js`（gzip ~150 KB 强缓存）即可毫秒级渲染并无缝响应日/夜切换 | 当需要无 JS 环境（如 RSS / 爬虫纯图文快照）直接呈现完整架构图时，再把 Mermaid 迁移至构建期按 `hash` 增量缓存的离线 SVG 编译器 |

---

## 6. 交付切片计划（待本次签收后进入实施）

- **Slice 1（先让 979 题上线 `agent-interview.icu`）**：
  1. 编写统一 `ib-bank/v1` 清洗导出脚本 + 自动化卫生/隐私门禁测试，产出全量 979 题包、4 个自动切片专项包、管理咨询包、`registry.json` 与分卷 Markdown `.zip`；
  2. 在本仓重建 `portal/`（ECS 部署自动排除），完成轻索引目录、979 独立静态精读页、36 互动题判题、双主题 Mermaid、旧 `q-1..q-64` SEO 跳转及原有 `/paths /guides /labs /about /en` 完整回归；
  3. 本地预览 + Playwright 桌面/移动（`360×680` & `390×700`）真机实测验收，获你授权后发布至香港 OSS `agent-interview-icu` 及 `bundles/`。
- **Slice 2（落地 InterviewBuddy 多行业广场与无损导入导出闭环）**：
  1. 基于 `origin/dev` 切独立工作分支，后端实现 `ib-bank/v1` 校验、`POST /api/v1/bank/packs/import`（含 `dry_run` 与分批幂等事务入库）及 `GET /api/v1/bank/export`（脱敏导出 `.ib-bank.json` / `.md.zip`）；
  2. 前端实现 `/banks` 多行业公开题库广场（替换 `PublicChrome` / `PublicLandingPage` 粗暴外链，含 OSS 降级兜底与未登录导入续接）+ `/library/questions` 导入/脱敏导出双轨抽屉；
  3. 跑全链路单测、集成测试与桌面/移动端真机 `measure-ui.cjs` 验收，验收通过后提交 PR。
