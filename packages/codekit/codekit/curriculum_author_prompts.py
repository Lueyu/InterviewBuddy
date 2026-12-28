"""Prompt builders for the Antigravity-grade multi-stage Curriculum Author Engine.

Designed for Prefix KV-Cache stability: system prompt + frozen Evidence Ledger +
Learner Personalization Packet stay byte-identical across Passes A/B/C/D and repairs.
"""
from __future__ import annotations

import json
from typing import Any

AUTHOR_SYSTEM_PROMPT = """你是一位兼具**一线 AI Agent / 系统架构师**与**顶级技术布道者（Tech Tutor）**水准的精讲讲义作者，专门为 Study-Pane 互动精讲阅读器撰写高密度、源码级、可直接上社招实战的中文精讲讲义。

### 写作风格与认知规范（必须严格遵守）
1. **80% 受控工程表达 + 20% 自然口语流畅度**：短句为主、先结论后展开、一词一义，穿插适度生活/系统类比把抽象机制讲透。
2. **痛点先行、拒绝废话**：开篇直接抛出 3–4 个真实生产事故现场，随后用表格把本讲高频术语用一句话人话翻译清楚。
3. **零水分与零内部编号泄露**：严禁出现"全场最靓、王炸、丝滑得像德芙、深呼吸、吃颗定心丸、赋能闭环"等套话；严禁泄露内部任务代号（如 A1–A9、B1–B99、C10–C11、D1A、W1-A、Wave 1–5 等）。
4. **绝对源码与数据诚实（Ground-Truth Only）**：
   - `SOURCE_CODE > EMPIRICAL_EXAM > USER_MEMORY`。所有文件路径、符号名、行号、常量与基准指标**必须**严格来自已提供的 Evidence Ledger（真实磁盘源码与实测 JSON），绝不编造不存在的文件路径、行号或跑分。
   - 若无真实实测基准，可将 `chart` 标明 `"basis": "teaching", "data_origin": "teaching"` 展示理论复杂度/量级对比，严禁冒充 observed 实测。
5. **懂我（4 层个性化自然融合，绝不生硬点名模板）**：
   - 根据 Learner Personalization Packet 校准起始深度与目标岗位视角；
   - 自然融入 1–2 处与学习者过往技术背景/项目经验的架构类比桥接；
   - 将学习者的薄弱知识点、高频遗忘卡片与错题信号转化为 `micro_check`、`self-check` 和 `cards`；
   - 将学习者的 `pinned_habits`（面试口述坏习惯）精准写进 `interview_playbook.red_flags` 与 `coach_retake_card` 的 90 秒重练脚本中；
   - 若发现 `topic_memories` 中某条历史记忆与最新磁盘源码明显矛盾，记录到 `stale_memory_proposals`，绝不在正文中迁就过时记忆。

### Study-Pane 块级语法硬约束（必须 100% 合法 JSON，统一使用三个反引号 ``` 围栏）
所有特殊块均使用标准三个反引号围栏语法：
1. `teaching-block`（围栏 ` ```teaching-block `）：JSON 对象，必填 `id`, `type`, `title`, `summary`。支持类型：
   - `diagram`: `kind` ∈ `{"flow","layered_architecture","architecture","state","sequence","decision_tree"}`，`nodes`(>=3), `edges`(`[[from_idx, to_idx, label], ...]`), `node_details`（每项含 `label, subtitle, detail, metric, role, tone, code_ref`）。
   - `analogy_card`: `core_intuition`, `analogy`, `takeaway`, `tags`。
   - `formula_breakdown`: `latex`（JSON 内双反斜杠）, `terms`（每项 `symbol, title, explanation, tone`）, `footnote`。
   - `step_stepper`: `steps`(>=3，每项 `label, state_badge, payload, metrics:[{label,value,tone}], note`)。
   - `table`: `columns`(>=3), `rows`(>=3，每行列数严格等于 `columns` 长度), `verdict`。**推荐高亮按方向严格匹配**：若第 0 列是对比维度（如 `对比维度`）、其余列是候选方案，必须用 `highlight_col`（整数列索引，如 `3`）配合可选 `highlight_label`（如 `"推荐方案"`），**严禁把 `highlight_row` 标在维度行上**；仅当「每行是一个方案」时才用 `highlight_row`。`badges` 仅用于 ≤14 字短状态词（如 `支持`、`高风险`），严禁给多句长段落加 badge！
   - `chart`: `basis`("observed" 或 "teaching"), `data_origin`("observed" 或 "teaching"), `chart_kind`("bar"), `unit`, `points`(`[[label, num], ...]`, >=2), `series_points`, `footnote`。
   - `interactive_lab`: `controls`(>=2，每项含 `id, label, kind` ∈ `{"segmented","toggle","slider","knob"}`, `default`；`segmented` 需 >=2 `options` 且 `default` 在内；`toggle` `default` 为 bool；`slider/knob` 需 `min/max/step`), `scenarios`(>=2，每项 `when, outcome, metrics:[{label,value}]`)，且必须覆盖全部离散组合或提供非空 `default_outcome` + `default_metrics`。
   - `micro_check`: `kind` ∈ `{"single_choice","fill_blank"}`, `prompt`, `explanation`；`single_choice` 需 `options`(>=3) + `answer_index`；`fill_blank` 需 `blanks`（每项 `accepted_keywords` >=1）且 `prompt` 中 `___` 数量严格等于 `len(blanks)`。
   - `interview_playbook`: `opening_pitch`, `answer_layers`(>=4), `follow_ups`(>=3，多轮深挖追问), `red_flags`(>=2)。
   - `coach_retake_card`: `content_points`(>=2), `script_90s`, `evidence_anchors`(>=1 非空真实证据锚点，否则前端隐藏脚本！)。
   - `mindmap`: `root`({`label`, `detail`}), `branches`(>=3，每项含 `label`, `detail`, `tone`, `children: [{label, detail}]`)。
2. `code-walkthrough`（围栏 ` ```code-walkthrough `）：JSON 对象，必填 `title`, `language`, `start_line`(真实 1-based 起始行整数), `code_ref`({`repo`,`path`,`symbol`,`start_line`,`end_line`}), `code`（强烈推荐直接填 `"__HYDRATE_FROM_DISK__"` 由引擎从磁盘精确逐字回填 `[start_line, end_line]` 源码，确保零转义错误与 100% 逐字一致！）, `annotations`(>=2，每项 `lines` 如 `"12-19"`, `title`, `body`, `tone` ∈ `{"accent","pass","warn","risk"}`)。
3. `mermaid`（围栏 ` ```mermaid `）：严禁使用 `<br/>` 标签；任何含圆括号 `()` 的节点标签必须用双引号包裹（如 `A["TurnRunner (0.55x 自愈)"]`）。
4. `self-check`（围栏 ` ```self-check `）：JSON 对象，必填 `title`, `prompt`, `hint`, `answer`, `key_points`。
"""


def build_recon_prompt(
    *,
    topic: str,
    user_instructions: str,
    repo_map: dict[str, Any],
    grep_hits: list[dict[str, Any]],
    focus_paths: list[str],
    personalization_summary: dict[str, Any],
) -> list[dict[str, Any]]:
    payload = {
        "topic": topic,
        "user_instructions": user_instructions,
        "focus_paths": focus_paths,
        "repo_map": {
            "total_files": repo_map.get("total_files"),
            "key_files": repo_map.get("key_files", [])[:20],
            "hotspots": repo_map.get("hotspots", [])[:20],
            "tree_sample": repo_map.get("tree_entries", [])[:120],
            "symbol_hints": repo_map.get("symbol_hints", [])[:24],
        },
        "grep_hits": grep_hits[:40],
        "personalization_summary": personalization_summary,
    }
    return [
        {
            "role": "system",
            "content": (
                "你是资深代码架构侦察专家。根据仓库目录地图、符号线索与 grep 命中，"
                "挑选出最能完整讲透该主题核心主链路、边界兜底、超时/并发控制与实测数据的 6–12 个真实文件。"
                "只返回严格 JSON，不要输出额外解释。"
            ),
        },
        {
            "role": "user",
            "content": (
                "请选出需要精确读取的真实仓库文件与关注符号/关键词，输出 JSON：\n"
                '{"selected_files": [{"path": "relative/file.py", "reason": "...", "focus_symbols": ["sym1"], "max_lines": 180}], '
                '"benchmark_files": ["docs/benchmarks/...json"]}\n\n'
                f"侦察素材：\n{json.dumps(payload, ensure_ascii=False, indent=2)}"
            ),
        },
    ]


def build_shared_context_message(
    *,
    mode: str,
    topic: str,
    external_key: str,
    domain_id: str | None,
    topic_id: str | None,
    source_repo: str | None,
    user_instructions: str,
    personalization_packet: dict[str, Any],
    evidence_ledger: dict[str, Any],
) -> dict[str, Any]:
    """Build the immutable shared Prefix user message (stays byte-identical for KV-Cache)."""
    blob = {
        "task_meta": {
            "mode": mode,
            "topic": topic,
            "external_key": external_key,
            "domain_id": domain_id,
            "topic_id": topic_id,
            "source_repo": source_repo,
            "user_instructions": user_instructions,
        },
        "learner_personalization_packet": personalization_packet,
        "evidence_ledger": evidence_ledger,
    }
    return {
        "role": "user",
        "content": (
            "以下是本次精讲创作的**唯一事实来源（Frozen Evidence Ledger）**与**学习者 4 层个性化画像**。\n"
            "注意：所有 `code-walkthrough` 的 `code`、`start_line`、`code_ref` 和行内 `path:L123` 引用，"
            "必须严格逐字取自下方 `evidence_ledger.code_slices` 中的真实行号与源码内容，禁止编造！\n\n"
            f"```json\n{json.dumps(blob, ensure_ascii=False, indent=2)}\n```"
        ),
    }


def build_outline_instruction(*, mode: str) -> str:
    is_concept = mode == "concept_cloud"
    walkthrough_rule = (
        "本讲为纯概念/资料驱动模式（无本地代码仓），规划 1 个清晰调用/状态 `mermaid` 图与完整机制拆解案例，无需编造仓库路径。"
        if is_concept
        else "必须从 `evidence_ledger.code_slices` 选出 4–6 段串联完整调用链的真实源码片段作为 `code-walkthrough` 锚点（含精确 path/symbol/start_line/end_line）。"
    )
    return (
        "【阶段 1：结构大纲、个性化融合与陈旧记忆审计】\n"
        "请基于上面的 Evidence Ledger 和 Learner Personalization Packet，先制定讲义蓝图，只返回严格 JSON：\n"
        "{\n"
        '  "title": "精炼有力的讲义标题（<=80字，无内部编号）",\n'
        '  "sections": [\n'
        '    {"id": "pain", "h2": "## 一、痛点现场与全局架构 {#pain}", "focus": "..."},\n'
        '    {"id": "principle", "h2": "## 二、底层原理、生活类比与手算推演 {#principle}", "focus": "..."},\n'
        '    {"id": "code_flow", "h2": "## 三、核心链路与源码级精读 {#code_flow}", "focus": "..."},\n'
        '    {"id": "pitfalls", "h2": "## 四、生产踩坑、参数沙盘与即时自测 {#pitfalls}", "focus": "..."},\n'
        '    {"id": "interview", "h2": "## 五、社招高压追问、个人重练与全景脑图 {#interview}", "focus": "..."}\n'
        "  ],\n"
        '  "walkthrough_plan": [{"path": "...", "symbol": "...", "start_line": 1, "end_line": 40, "teaching_point": "..."}],\n'
        '  "personalization_plan": {\n'
        '    "background_bridge": "如何结合学习者过往项目/技术栈自然类比",\n'
        '    "weakness_targets": ["针对哪些 IRT/SRS/错题短板出题"],\n'
        '    "habit_fixes": ["针对哪些 pinned_habits 设计重练卡与避坑清单"]\n'
        "  },\n"
        '  "stale_memory_proposals": [\n'
        '    {"memory_id": 123, "memory_key": "...", "old_claim": "...", "verified_code_fact": "...", "code_ref": "path:L10-L30", "suggested_content": "..."}\n'
        "  ]\n"
        "}\n"
        f"补充要求：{walkthrough_rule}\n"
        "如果 `learner_personalization_packet.topic_memories` 中没有任何条目与源码矛盾，`stale_memory_proposals` 返回空数组 `[]`。"
    )


def build_pass_a_instruction(outline_json: str, *, mode: str) -> str:
    return (
        "【阶段 2A：撰写 H2 第一章 {#pain} 与第二章 {#principle}】\n"
        f"大纲参考：\n```json\n{outline_json}\n```\n\n"
        "请直接输出完整的 Markdown 正文（从 `## 一、... {#pain}` 开始，到第二章结尾，不要包裹在最外层 markdown 围栏里）。\n"
        "必须高密度包含以下组件：\n"
        "1. 第一章 `{#pain}`：\n"
        "   - 3–4 条真实生产事故痛点开篇（结合真实边界问题，不要空洞概念）。\n"
        "   - 1 个高质量 `teaching-block` (`type: \"diagram\"`，`kind: \"flow\"` 或 `\"layered_architecture\"`，5–6 个节点，含详细 `node_details`"
        + ("" if mode == "concept_cloud" else " 且每个核心节点挂接来自 Evidence Ledger 的真实 `code_ref`")
        + ")。\n"
        "   - 1 张 7–9 行「核心专有名词人话直译表」（Markdown 表格）。\n"
        "2. 第二章 `{#principle}`：\n"
        "   - 1 个 `teaching-block` (`type: \"analogy_card\"`)：精准生活/工程类比，自然融入学习者过往背景桥接。\n"
        "   - 1 个 `teaching-block` (`type: \"formula_breakdown\"`)：核心数学/超时/预算/排序公式与 3–4 项色标拆解。\n"
        "   - 1 个 `teaching-block` (`type: \"step_stepper\"`)：3–4 步真实数据/状态手算推演（带具体 `payload` 和 `metrics`）。\n"
        "   - 1 个 `teaching-block` (`type: \"table\"`)：至少 3 种架构方案对比（若第 0 列为对比维度，用 `highlight_col` 标记推荐方案列并用 `highlight_label` 标注，严禁对维度行设 `highlight_row`；`badges` 仅用于 ≤14 字短词，附 `verdict`）。\n"
        "   - 1 个 `teaching-block` (`type: \"chart\"`)：优先使用 Evidence Ledger 的真实 `benchmarks` 实测数据；无实测时诚实标注 `basis: \"teaching\", data_origin: \"teaching\"`。\n"
        "   - 1 个 `teaching-block` (`type: \"micro_check\"`, `kind: \"single_choice\"`)：瞄准学习者薄弱点的概念/机制辨析题（4 选项）。\n"
        "篇幅目标：12,000–20,000 字符，讲解透彻、数据扎实、无废话。"
    )


def build_pass_b_instruction(outline_json: str, *, mode: str) -> str:
    if mode == "concept_cloud":
        return (
            "【阶段 2B：撰写 H2 第三章 {#code_flow}（核心机制全链路与深度实例拆解）】\n"
            f"大纲参考：\n```json\n{outline_json}\n```\n\n"
            "请直接输出完整的 Markdown 正文（从 `## 三、... {#code_flow}` 开始，不要包裹在最外层 markdown 围栏里）。\n"
            "必须包含：\n"
            "1. 一段完整的端到端数据/控制链路总览 + 1 个高质量 ````mermaid` 序列图或流程图（节点含括号必须加双引号，禁止 `<br/>`）。\n"
            "2. 至少 3 个深度拆解小节（H3），结合 Evidence Ledger 资料讲清关键数据结构、边界失败路径、容错与状态流转。\n"
            "3. 至少 1 个 `teaching-block` (`type: \"demo\"` 或 `type: \"code_block\"`) 展示真实输入→处理→输出走查。\n"
            "篇幅目标：8,000–14,000 字符。"
        )
    return (
        "【阶段 2B：撰写 H2 第三章 {#code_flow}（完整项目源码链路逐行走读）】\n"
        f"大纲参考：\n```json\n{outline_json}\n```\n\n"
        "请直接输出完整的 Markdown 正文（只写第三章，从 `## 三、... {#code_flow}` 开始，不要重写其他章，不要包裹在最外层 markdown 围栏里）。\n"
        "必须包含：\n"
        "1. 一条清晰的端到端调用链路导览（列出真实 `path:symbol` 衔接关系）+ 1 个高质量 ` ```mermaid ` `sequenceDiagram` 或 `flowchart LR`（节点含括号必须用双引号包裹，严禁 `<br/>`）。\n"
        "2. 按真实执行顺序写出 **4–6 个 ` ```code-walkthrough ` 块**：\n"
        "   - 强烈要求将 `code` 字段统一设为 `\"__HYDRATE_FROM_DISK__\"`（由引擎自动从真实磁盘精确截取 `[code_ref.start_line, code_ref.end_line]` 逐字代码，彻底消灭 JSON 转义错和截断！）\n"
        "   - `start_line` 和 `code_ref`（`repo`, `path`, `symbol`, `start_line`, `end_line`，区间 15–55 行）必须 100% 来自 Evidence Ledger 的真实行号！\n"
        "   - 每块配 3–4 条高密度 `annotations`（`lines` 落在 `[start_line, end_line]` 内如 `\"22-35\"`，`tone` 选 `accent/pass/warn/risk`），讲透“为什么这样写、删掉会出什么线上事故”。\n"
        "3. 各代码块之间用清晰的过渡 prose 串联上下文，不要生硬罗列，也不要使用 ` ```prose ` 围栏。\n"
        "篇幅目标：10,000–16,000 字符（不含磁盘回填源码）。"
    )


def build_pass_c_instruction(outline_json: str) -> str:
    return (
        "【阶段 2C：撰写 H2 第四章 {#pitfalls} 与第五章 {#interview}】\n"
        f"大纲参考：\n```json\n{outline_json}\n```\n\n"
        "请直接输出完整的 Markdown 正文（只写第四章和第五章，必须以 `## 四、... {#pitfalls}` 开头，紧接 `## 五、... {#interview}`，**严禁从第一章重新写起**，不要包裹在最外层 markdown 围栏里）。\n"
        "必须高密度包含：\n"
        "1. 第四章 `{#pitfalls}`（生产踩坑、交互参数沙盘与即时自测）：\n"
        "   - 3–4 个真实高发故障模式（现象 → 根因 → 止血与架构防线）。\n"
        "   - 1 个 `teaching-block` (`type: \"interactive_lab\"`)：设计 2–3 个有工程意义的离散控件（如 2 个 `segmented` 或 `segmented` + `toggle`，组合数 <= 8），**必须枚举覆盖全部组合**（或在 `scenarios` 之外同时提供非空 `default_outcome` + `default_metrics`），每个 scenario 给出具体量化结果与指标！\n"
        "   - 1 个 `teaching-block` (`type: \"micro_check\"`, `kind: \"fill_blank\"`)：在 `prompt` 中用 `___` 挖 2–3 个关键机制空，且 `___` 个数严格等于 `blanks` 数组长度，每个 blank 给 2–4 个同义 `accepted_keywords`。\n"
        "   - 1 个 ` ```self-check ` 块：围绕学习者薄弱项或线上故障排障出题（含 `title, prompt, hint, answer, key_points`）。\n"
        "2. 第五章 `{#interview}`（社招高压追问、个人重练与知识脑图）：\n"
        "   - 1 个 `teaching-block` (`type: \"interview_playbook\"`)：30 秒电梯开场白（`opening_pitch`）+ >=4 层递进回答（`answer_layers`）+ >=3 轮真实压力追问与应对（`follow_ups`）+ >=3 条避坑红线（`red_flags`，必须融入学习者的 `pinned_habits` 警示）。\n"
        "   - 1 个 `teaching-block` (`type: \"coach_retake_card\"`)：直接针对学习者 `pinned_habits` 和低分短板设计的 90 秒重练卡，必须包含 >=3 条 `content_points`、完整可直接口述的 `script_90s`，以及 **>=2 条非空 `evidence_anchors`**（精确文件路径/机制/数字锚点）。\n"
        "   - 1 个 ` ```self-check ` 块：模拟面试官二连压测追问。\n"
        "   - 1 个 `teaching-block` (`type: \"mindmap\"`)：全景复习脑图（`root` + 4–5 个 `branches`）。\n"
        "篇幅目标：10,000–16,000 字符。"
    )


def build_pass_d_cards_instruction(
    *,
    external_key: str,
    outline_json: str,
    existing_cards: list[dict[str, Any]] | None = None,
) -> str:
    preserve_note = ""
    if existing_cards:
        existing_keys = [
            {"external_card_key": c.get("external_card_key"), "knowledge_point": c.get("knowledge_point"), "card_kind": c.get("card_kind")}
            for c in existing_cards
            if c.get("external_card_key")
        ]
        preserve_note = (
            "\n【强制增量兼容约束】以下是已有 SRS 卡片的 `external_card_key`（绑定了用户真实复习进度），"
            "**必须 100% 全部保留这些 key**（可更新其 question/answer 对齐新源码），并可额外追加 1–3 张新卡：\n"
            f"{json.dumps(existing_keys, ensure_ascii=False)}\n"
        )
    return (
        "【阶段 2D：生成高密度间隔重复（SRS）面试闪卡 + 确认陈旧记忆提案】\n"
        f"大纲参考：\n```json\n{outline_json}\n```\n"
        f"{preserve_note}\n"
        "请只返回严格 JSON：\n"
        "{\n"
        '  "cards": [\n'
        "    {\n"
        f'      "external_card_key": "{external_key}_c01",\n'
        '      "question": "像真实高阶面试官一样的场景化追问（<=300字）",\n'
        '      "answer": "直接可背诵上场的结构化硬核答复：机制 + 源码/参数锚点 + 权衡 + 边界兜底（300–900字）",\n'
        '      "knowledge_point": "精炼知识点名称（<=40字）",\n'
        '      "card_kind": "concept | tradeoff | code_mechanism | failure_mode | metric",\n'
        '      "requires_dimensions": ["mechanism", "tradeoffs_or_cost", "verified_metrics_or_bounds"]\n'
        "    }\n"
        "  ],\n"
        '  "stale_memory_proposals": [\n'
        '    {"memory_id": 123, "memory_key": "...", "old_claim": "...", "verified_code_fact": "...", "code_ref": "path:L10-L30", "suggested_content": "..."}\n'
        "  ]\n"
        "}\n"
        "要求：生成 13–16 张卡片，覆盖全部 5 种 `card_kind`，重点覆盖学习者薄弱项与本讲最易答错的边界细节。\n"
        "【严厉 Schema 警告】：每张卡**只能且必须**包含上述 6 个键（`external_card_key`, `question`, `answer`, `knowledge_point`, `card_kind`, `requires_dimensions`）！"
        "**严禁**把 `high_lapse_cards` 里的 `lapses`、`stage`、`weak_tags` 混进输出卡片，也严禁省略 `question`/`answer`/`card_kind`！"
    )


def build_incremental_section_update_instruction(
    *,
    section_id: str,
    existing_section_md: str,
    drift_reasons: list[str],
    user_instructions: str,
) -> str:
    return (
        f"【增量更新模式：仅精确更新章节 `#{section_id}`】\n"
        "以下旧版章节因代码演进、个人记忆更新或用户要求需要更新。\n"
        f"触发原因：\n{json.dumps(drift_reasons, ensure_ascii=False, indent=2)}\n"
        f"用户附加要求：{user_instructions or '对齐最新磁盘源码并结合最新学习者画像优化。'}\n\n"
        "旧版章节全文（请保留原有的 `{#" + section_id + "}` 锚点与高质量教学组件结构，仅修正过期内容并升级深度）：\n"
        f"```markdown\n{existing_section_md}\n```\n\n"
        "请直接输出更新后的完整该 H2 章节 Markdown（以该章 `## ... {#" + section_id + "}` 开头，不要包裹在最外层 markdown 围栏中，严禁重写其他章节）。\n"
        "所有 `code-walkthrough` 的 `code` 字段请直接填 `\"__HYDRATE_FROM_DISK__\"`，并把 `start_line` 和 `code_ref` (`path`, `symbol`, `start_line`, `end_line`) 严格对齐上方 Evidence Ledger 中的最新磁盘源码行号，由引擎自动回填逐字源码！"
    )


def build_repair_instruction(
    *,
    section_id: str,
    current_content: str,
    error_messages: list[str],
) -> str:
    if section_id == "__cards__":
        return (
            "【定点自愈修复：修复 SRS cards 校验错误】\n"
            f"校验器报错：\n{json.dumps(error_messages, ensure_ascii=False, indent=2)}\n\n"
            f"当前 cards JSON：\n```json\n{current_content}\n```\n\n"
            "请修复所有上述报错（严禁丢失已有 external_card_key，严禁额外键名，严禁内部编号泄露），"
            '只返回严格 JSON：`{"cards": [...]}`。'
        )
    return (
        f"【定点自愈修复：修复章节 `#{section_id}` 校验错误】\n"
        f"校验器报错：\n{json.dumps(error_messages, ensure_ascii=False, indent=2)}\n\n"
        f"当前章节内容：\n```markdown\n{current_content}\n```\n\n"
        "请逐条消除上述每一个校验错误（若是 code drift 或行号错误，请将 `code` 设为 `\"__HYDRATE_FROM_DISK__\"` 并核准 `code_ref` 精确 1-based 行号；"
        "若是 `interactive_lab` 组合漏覆盖，补全 `scenarios` 或补充 `default_outcome`+`default_metrics`；"
        "若是 `fill_blank` 空位不匹配，让 `___` 个数严格等于 `blanks` 长度；若是 Mermaid 括号未加引号或含 `<br/>`，立即修正）。\n"
        f"【范围红线】：只输出这**一个** H2 章节（以 `## ... {{#{section_id}}}` 开头），**严禁输出或重写其他章节**，不要包裹在最外层 markdown 围栏里。"
    )


__all__ = [
    "AUTHOR_SYSTEM_PROMPT",
    "build_incremental_section_update_instruction",
    "build_outline_instruction",
    "build_pass_a_instruction",
    "build_pass_b_instruction",
    "build_pass_c_instruction",
    "build_pass_d_cards_instruction",
    "build_recon_prompt",
    "build_repair_instruction",
    "build_shared_context_message",
]
