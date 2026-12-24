# 5 分钟编写自定义 Domain Pack（以管理咨询包为例）

InterviewBuddy 采用**两级插件架构**（参见 [ADR 0015](../docs/adr/0015-two-tier-plugins-declarative-packs-and-creation-mode.md)）：
- **Tier A**：仓内受信任 Python 能力插件（9 个一级插件，负责引擎、状态机与工具实现）。
- **Tier B（Domain Pack）**：位于 [`packs/`](./) 下的**纯声明式 JSON + Markdown 资产包**。系统在启动加载与运行时热重载时通过 [`server/app/ai/packs/schema.py`](../server/app/ai/packs/schema.py) 与 [`server/app/ai/packs/loader.py`](../server/app/ai/packs/loader.py) 执行 **fail-closed 严格校验**——任何未知字段、可执行代码扩展名、路径穿越或明文密钥都会在加载阶段被立即拒绝。

下面以仓内真实的管理咨询包 [`packs/management-consulting/`](./management-consulting/) 为蓝本，用 5 分钟拆解如何新增一个新行业 Pack。

---

## 1. 目录结构与必需文件

假设你要创建一个名为 `product-management` 的 Pack（标识须匹配正则 `^[a-z0-9][a-z0-9_-]{1,63}$`），目录结构如下（对照 [`packs/management-consulting/`](./management-consulting/)）：

```text
packs/<pack-id>/
├── pack.json                  # 必需：PackManifest（extra="forbid"，严禁未知键）
├── competencies.json          # 必需：PackCompetenciesFile（至少 1 个能力域）
├── starter_bank.json          # 必需：PackStarterBankFile（至少 1 道起始题）
├── rubrics/
│   └── *.json                 # 必需：至少 1 个 JSON（PackRubricFile）
├── grill_trees/
│   └── *.json                 # 必需：至少 1 个 JSON（PackGrillTree）
├── skills/                    # 若 pack.json 声明了 pack_skills，则必须存在对应的 <name>.md
│   └── <skill_name>.md
└── coaching/                  # 若 pack.json 配置了 twin_coaching，则按声明路径提供
    ├── delivery_habits.json   # DeliveryHabitsFile（1–24 条表达病灶）
    └── asr_hotwords.txt       # 每行一个热词（支持 # 注释，至少 1 个词条）
```

> **红线约束**：[`loader.py`](../server/app/ai/packs/loader.py) 会扫描整个 Pack 目录树，**禁止符号链接、路径逃逸、明文密钥（`scrub_chat_secrets`）以及任何可执行扩展名**（`.py`、`.pyc`、`.sh`、`.bash`、`.zsh`、`.ps1`、`.bat`、`.cmd`、`.js`、`.mjs`、`.cjs`、`.ts`、`.tsx`、`.exe`、`.dll`、`.so`、`.dylib`）。

---

## 2. `pack.json` 核心字段详解（对照 `PackManifest`）

`PackManifest`（定义于 [`server/app/ai/packs/schema.py`](../server/app/ai/packs/schema.py#L191-L262)）设置了 `ConfigDict(extra="forbid")`。下面结合 [`packs/management-consulting/pack.json`](./management-consulting/pack.json) 逐段说明：

### 2.1 基础身份与方向轨（`tracks`）

```json
{
  "id": "management-consulting",
  "version": "1.0.0",
  "name_zh": "管理咨询",
  "name_en": "Management Consulting",
  "description_zh": "面向管理咨询（MBB / 精品战略咨询）与大厂战略 / 商业分析（Strategy & BA）的 Case Study、商业量化、Exhibit 解读与 PEI 深度面试训练包。",
  "description_en": "Strategy & Management Consulting, MECE Case Structuring, Market Sizing & Executive Synthesis pack for consulting and Strategy & BA interviews.",
  "industry_key": "management_consulting",
  "legacy_industry_aliases": ["consulting", "finance_consulting"],
  "default_practical_format": "case_proposal",
  "is_default": false,
  "tracks": [
    {
      "id": "consulting_upgrade",
      "name_zh": "管理咨询（MBB / 精品战略咨询）",
      "name_en": "Management Consulting (MBB / Boutique Strategy)",
      "description_zh": "聚焦 MECE 案例树、假设驱动推演、Commercial Sizing 心算、Exhibit 图表解读、金字塔汇报（Synthesis）与 PEI 领导力追问。",
      "description_en": "MECE issue trees, hypothesis-driven sizing, exhibit interpretation, pyramid synthesis, and PEI leadership probing.",
      "default_level": "senior_3_5",
      "role_suggestions": [{ "zh": "管理咨询顾问", "en": "Management Consultant" }],
      "focus_directions": ["MECE 商业案例拆解", "市场规模测算 (Sizing)"]
    }
  ]
}
```

- `default_practical_format`：仅允许 `"code"` 或 `"case_proposal"`。
- `is_default`：整个 `packs/` 目录至多允许 **1 个** Pack 设为 `true`（当前为 `ai-engineering`）；自己新增的 Pack 必须设为 `false`。
- `tracks[].id` 必须匹配 `^[a-z0-9][a-z0-9_-]{0,63}$` 且在 `tracks` 内唯一。

### 2.2 工具裁剪、工作流与 UI 能力开关

非软件工程行业不需要 `code_*`、`run_readonly_command` 与 `sandbox_run`。`management-consulting/pack.json` 通过白名单把会话工具从 15+ 个精确裁剪为 **12 个**（11 个核心工具 + 可选 `web_search`；未配置联网搜索源时运行时实际暴露 11 个）：

```json
{
  "allowed_tools": [
    "describe_capabilities", "get_settings", "propose_settings_patch",
    "query_resources", "get_resource", "propose_resource_change",
    "run_workflow", "load_skill", "render_visual", "ui_navigate",
    "search_knowledge", "web_search"
  ],
  "workflows": [
    "exam", "grill", "mock", "import", "ingest",
    "case", "project_intake", "voice_mock"
  ],
  "pack_skills": ["case", "pei"],
  "ui_capabilities": {
    "code_ide": false,
    "repo_scan": false,
    "docker_sandbox": false,
    "sandbox": false,
    "case_exhibit": true,
    "pptx_redaction": true,
    "voice_asr": true,
    "online_podcast": true
  },
  "project_dimensions": [
    "问题定义", "假设树", "分析方法", "关键发现", "建议与落地", "客户影响", "个人角色"
  ],
  "settings_defaults": {
    "exam.practical_format": "case_proposal"
  },
  "system_prompt_zh": "你正在担任管理咨询主考官与案例教练……",
  "system_prompt_en": "You are acting as a Management Consulting interviewer/coach..."
}
```

- `allowed_tools` 必须是 `VALID_TIER_A_TOOL_NAMES`（定义于 [`server/app/ai/harness/contracts/specs.py`](../server/app/ai/harness/contracts/specs.py#L26-L52)）的子集，包含未知工具名会直接报错。
- 可选字段 `allowed_settings` 与 `allowed_resources` 为 `null`（或不填）时放行全部注册表项；传入列表则进一步收窄 `PolicyEngine` 准入范围。
- `pack_skills` 里的每个名字（如 `"case"`、` "pei"`）都必须在 `skills/<name>.md` 下存在同名 Markdown 文件，且文件顶部 YAML Frontmatter 的 `name` 字段必须与文件名严格一致（见 [`packs/management-consulting/skills/case.md`](./management-consulting/skills/case.md)）。

### 2.3 数字分身与语音模拟面契约（`twin_coaching`，可选）

```json
{
  "twin_coaching": {
    "primary_evidence_kinds": ["redacted_deck_slice", "sizing_sheet", "user_statement"],
    "delivery_habits_file": "coaching/delivery_habits.json",
    "asr_hotwords_file": "coaching/asr_hotwords.txt",
    "interviewer_reply_max_chars": 250,
    "voice_mock_blueprint": {
      "duration_options_minutes": [15, 30, 45],
      "default_duration_minutes": 30,
      "min_questions": 8,
      "per_question_probe_safety_cap": 6,
      "safety_max_turns": 30,
      "calibration_question_count": 2,
      "supports_inline_exhibit": true,
      "agenda_blocks": [
        { "id": "pei_deep_dive", "title_zh": "PEI 个人领导力与归因深挖", "title_en": "PEI Leadership & Individual Ownership", "target_minutes": 10 },
        { "id": "case_with_exhibit", "title_zh": "结构化 Case 与 Exhibit 定量推演", "title_en": "Structured Case & Exhibit Quantitative Synthesis", "target_minutes": 20 }
      ]
    }
  }
}
```

- `default_duration_minutes` 必须包含在 `duration_options_minutes`（范围 `5..120`）中。
- `interviewer_reply_max_chars` 合法范围为 `40..600`。
- **强约束**：若 `supports_inline_exhibit` 设为 `true`，`starter_bank.json` 中**必须至少存在一道同时包含 `exhibit`（`type` 为 `"table"` 或 `"chart"`）与 `answer_key` 的 Case 题**，否则 `load_pack_dir()` 会 fail-closed 拒绝加载。

---

## 3. 配套 4 类声明式资产文件格式

1. **`competencies.json`**（[`packs/management-consulting/competencies.json`](./management-consulting/competencies.json)）：`{"version": "1.0.0", "domains": [...]}`，每条 domain 须有非空 `key`（或 `id`）与名称（`name_zh`/`name_en`/`name`）。
2. **`rubrics/*.json`**（[`packs/management-consulting/rubrics/consulting_rubrics.json`](./management-consulting/rubrics/consulting_rubrics.json)）：`{"version": "1.0.0", "rubrics": [...]}`，跨文件 `rubric.id` 不得重复。
3. **`grill_trees/*.json`**（[`packs/management-consulting/grill_trees/consulting_case_tree.json`](./management-consulting/grill_trees/consulting_case_tree.json)）：单文件对应一棵 `PackGrillTree`，必填 `id`、`label_zh`、`label_en`、`stages`（非空列表）、`rubric_zh`、`rubric_en`，跨文件 `tree.id` 不得重复。
4. **`starter_bank.json`**（[`packs/management-consulting/starter_bank.json`](./management-consulting/starter_bank.json)）：`{"version": "1.0.0", "questions": [...]}`，至少 1 题；每题可选附 `exhibit`（`type: "table"` 需 `>=2` 列且每行长度与 `columns` 一致；`type: "chart"` 需非空 `points`）与 `answer_key`。

---

## 4. 校验你的 Pack（在 `server/` 目录执行）

新增或修改 `packs/<your-pack-id>/` 后，在提交 PR 前务必运行真实加载校验与测试门禁：

```shell
cd server
# 1) 校验单个自定义 Pack 目录（替换为你的目录名）
python -c "from pathlib import Path; from app.ai.packs.loader import load_pack_dir; p = load_pack_dir(Path('../packs/management-consulting')); print('OK:', p.manifest.id, 'rubrics=', len(p.rubrics), 'trees=', len(p.grill_trees), 'questions=', len(p.starter_bank.questions))"

# 2) 校验全量 packs/ 目录无 ID 冲突与多默认包冲突
python -c "from pathlib import Path; from app.ai.packs.loader import load_packs_from_dir; packs = load_packs_from_dir(Path('../packs')); print('Loaded packs:', [p.manifest.id for p in packs])"

# 3) 运行 Pack 与工具面契约测试
python run_isolated_tests.py tests/test_packs_loader_and_toolset.py tests/test_w4c_consulting_pack_and_pptx.py -q
```

---

## 5. 运行时路径：工作区「创造模式」（无需提 PR 即可试用）

如果你只想在自己的工作区里快速定制个人专精 Pack 或 Skill，无需改动仓内 `packs/` 目录：在对话中让教练调用 `propose_resource_change(kind="pack", op="create", ...)` 或 `kind="skill"` 即可。系统会通过 [`server/app/domains/authoring/validators.py`](../server/app/domains/authoring/validators.py) 执行与上文完全一致的 `PackManifest` / `load_pack_dir` / 密钥检查，校验失败会返回结构化 `expected_schema` 供 Agent 自纠错；通过后生成 Before/After Diff 审批卡（`T2`），在 Web UI 批准后写入当前工作区的 `AuthoredStore` 并热加载生效。
