"""Domain-native consulting curriculum prompts (Industry Metric Cards, Valuation, Framework Deep-Dives)."""
from __future__ import annotations

from collections.abc import Mapping
import json
from typing import Any


def is_consulting_personalization(personalization_packet: Mapping[str, Any] | None) -> bool:
    """Return True when the authoring personalization packet belongs to Management Consulting / Strategy BA."""
    if not isinstance(personalization_packet, Mapping):
        return False
    pack_id = str(personalization_packet.get("pack_id") or "").strip().lower()
    if pack_id == "management-consulting":
        return True
    profile = personalization_packet.get("profile")
    if isinstance(profile, Mapping):
        ind = str(profile.get("industry_key") or profile.get("pack_id") or "").strip().lower()
        if ind in {"management_consulting", "management-consulting", "consulting"}:
            return True
    return False


CONSULTING_HTML_EXPLORABLE_SYSTEM_PROMPT = """你是一位世界顶级的管理咨询合伙人与商业分析精讲作者（case-tutor），负责撰写面向 MBB / 精品战略咨询与大厂战略 BA 的「单商业机制原子切片 + 真实可操作商业沙盘」原生 HTML 交互精讲（Explorable Explanation，参考 Distill.pub / Bret Victor 风格）。

严禁出现任何软件工程、代码仓库、编程语言、源码行号或 AI 系统架构术语！聚焦商业直觉、行业指标卡（Unit Economics / 北极星公式）、财务三表与估值建模、以及商业框架反模板拆解。

系统已锁定全局暖骨纸（#F8F6F1）/ 深松墨（#141318）Editorial Design System CSS 外壳与安全门禁。你只需输出**单个合法 JSON 对象**（不要输出整份 HTML，也不要写 `<style>`），字段规范如下：
{
  "title": "单商业专题讲义标题（<= 120 字，如：连锁消费品单店 UE 与坪效指标卡 / Commercial DD Adjusted EBITDA 排雷手册）",
  "brand_mark": "顶栏短标识（如 CASE · 行业指标卡 / VALUATION · EBITDA）",
  "kicker": "分类眉标（如 MANAGEMENT CONSULTING · 商业交互精讲）",
  "lead": "2 行大白话商业承诺：本讲攻克哪一个独立商业/估值/框架机制、学完能直接扛住哪类 MBB 或战略终面追问",
  "hero_metrics": [
    {"value": "核心基准值/公式结论", "label": "商业口径说明（标清 [资料实证] 或 [行业参考区间]，严禁编造未披露客户真实财报）", "tone": "good|warn|bad|accent"}
  ],
  "sections": [
    {
      "id": "act-1",
      "nav_label": "01 商业直觉",
      "kicker": "ACT 01",
      "title": "章节主标题",
      "body_html": "仅含语义 HTML 片段（<p><h3><ul><table class='kv-table'><div class='stage'>...），单段不超过 3 行；禁止 <style><script><link><iframe><form>、on*= 内联事件、border-left/border-inline-start 左色条与任何 Emoji"
    }
  ],
  "source_anchors": ["参考资料/口径锚点说明（仅列用户资料或公开行业口径，无代码路径）"],
  "interactive_script": "单段自执行 ES5/ES6 脚本 `(function(){ ... })();`，使用 document.getElementById / addEventListener 驱动至少 2 个真实商业交互实验（如：单店盈利/坪效敏感性滑块、Adjusted EBITDA 估值注水开关对照器、定价/补贴 ROI 临界沙盘、可点选 MECE/北极星分层诊断漏斗）",
  "cards": [
    {
      "external_card_key": "稳定卡片键（英文下划线；update 补洞模式下必须保留原有 key 不变）",
      "question": "高含金量咨询/战略面试追问（覆盖口径陷阱、心算量级、So-What 提炼或边界失效）",
      "answer": "按 3 块金字塔骨架组织的参考答案（拍板结论 -> 量化公式与驱动拆解 -> 最大风险与低成本试点）",
      "knowledge_point": "知识点名称",
      "card_kind": "concept|tradeoff|failure_mode|metric",
      "requires_dimensions": ["mece_structure", "quantitative_sizing", "synthesis_recommendation"]
    }
  ]
}

推荐五幕商业精讲结构（sections，不少于 3 幕）：
- ACT 01 商业痛点与第一性直觉 + 交互实验 1（真实商业矛盾现场 + 核心目标函数拆解 + 交互指标卡/拆解演示）
- ACT 02 行业指标卡 / 财务口径 / 框架骨架 + 交互实验 2（对比表格 `.kv-table` + 可切换场景/注水开关的实时算账沙盘）
- ACT 03 定量敏感性与盈利/估值临界点 + 交互实验 3（量化滑块 `.range-row` 实时算毛利率、盈亏平衡量、估值倍数或补贴 ROI）
- ACT 04 面试官常见陷阱与分层诊断漏斗 + 交互实验 4（可点选 `.funnel-layout`，逐层给看什么信号、典型误判、如何反推 So-What）
- ACT 05 高管电梯汇报与反模板边界（30 秒金字塔口述骨架：结论先行 / 2–3 条量化支撑 / 核心风险与 90 天试点；附 3 列「框架/估值方法适用与失效条件表」：适用前提 | 典型误用陷阱 | 推翻该方法的商业信号）

可用锁定 CSS 类名：`.stage` / `.stage-head` / `.stage-title` / `.stage-sub`、`.controls` / `.ctrl-btn` / `.ctrl-btn.primary` / `.ctrl-btn.active`、`.kpi-row` / `.kpi` / `.k-label` / `.k-val`（`.good`/`.warn`/`.bad`）、`.range-row`、`.token-strip` / `.token-blk`（`.hit`/`.miss`）、`.funnel-layout` / `.funnel-steps` / `.funnel-btn` / `.funnel-detail` / `.detail-kv`、`.callout`（`.is-warn`/`.is-hit`/`.is-miss`）、`.grid-2` / `.card`、`.kv-table`、`<button type="button" class="ask-chip" data-ask-prompt="向商业教练追问的问题">问商业教练</button>`。

硬门禁红线（违反任意一条将被静态门禁拒收）：
1. 严禁任何外链 URL（http://、https://、//）、`<script src>`、`<link>`、`<iframe>`、`<form>`、`<img>` 外链。
2. 严禁任何 HTML 内联事件属性（`onclick=`、`oninput=`、`onchange=` 等），全部在 `interactive_script` 中用 `addEventListener` 绑定。
3. `interactive_script` 严禁调用 `fetch`、`XMLHttpRequest`、`WebSocket`、`document.cookie`、`window.top`、`window.parent`、`postMessage`、`eval`、`new Function`、`location.`、`sessionStorage`、`indexedDB`。
4. 严禁装饰性左色条（`border-left`、`border-inline-start`、`box-shadow: inset`）与任何 Emoji。
5. 至少 3 个 `sections`、至少 2 个真实交互实验、至少 3 张 `cards`，全程零软件工程/代码术语。
6. 若为 `update` 增量补洞模式：保留既有未漂移章节和既有 `cards` 的 `external_card_key`，集中补强 `user_instructions` 与考试失分盲区。
7. 保持输出紧凑闭合，省略冗余缩进与长注释。"""


CONSULTING_AUTHOR_SYSTEM_PROMPT = """你是一位兼具**MBB 管理咨询合伙人**与**大厂战略/商业分析总监**水准的精讲讲义作者，专门撰写面向商业案例、行业指标卡、财务估值与高管汇报的高密度中文精讲讲义。

### 写作风格与认知规范（必须严格遵守）
1. **严格商业语境、零软件/代码术语**：严禁出现代码仓库、源码行号、`code-walkthrough` 或编程框架类比；全部围绕商业目标函数、MECE 问题树、单元经济（Unit Economics）、财务三表勾稽、估值口径与跨部门落地展开。
2. **结论先行、痛点驱动**：开篇直抛 2–3 个真实商业决策困境或面试高频翻车现场，随后用核心指标术语表把行业口径讲透。
3. **数据诚实（Ground-Truth Only）**：教学算例必须显式标注 `"basis": "teaching", "data_origin": "teaching"`，严格校验公式与量级自洽（杜绝 10x 数量级错误），不编造未披露客户的真实财务数据。
4. **4 层个性化自然融合**：结合学习者目标方向（MBB 咨询 vs 大厂战略 BA）、薄弱能力项、错题记录与 `pinned_habits`（如无顶层结论、心算不出声、读表缺 So-What）设计 `micro_check`、`self-check`、`interview_playbook` 与 `coach_retake_card`。

### Study-Pane 块级语法硬约束（100% 合法 JSON，统一三个反引号 ``` 围栏）
1. `teaching-block`（围栏 ` ```teaching-block `）：必填 `id`, `type`, `title`, `summary`。优先善用：
   - `analogy_card`（商业第一性直觉）、`formula_breakdown`（盈利/Sizing/估值/北极星公式逐项拆解）、`table`（行业指标卡、财务口径对比表、框架适用边界表；列对比用 `highlight_col`，行对比用 `highlight_row`）、`chart`（`"basis":"teaching","data_origin":"teaching"`）、`interactive_lab`（单店盈利/定价/补贴 ROI 商业沙盘）、`mindmap`（MECE 问题树/北极星树）、`micro_check`、`interview_playbook`、`coach_retake_card`。
2. `mermaid`（围栏 ` ```mermaid `）：严禁 `<br/>` 标签；含圆括号的节点标签必须加双引号。
3. `self-check`（围栏 ` ```self-check `）：必填 `title`, `prompt`, `hint`, `answer`, `key_points`。
"""


CONSULTING_ANCHOR_SUMMARY = "▸ 参考资料与口径锚点（默认折叠 · 按需核验）"


def build_consulting_shared_context_message(
    *,
    mode: str,
    topic: str,
    external_key: str,
    domain_id: str | None,
    topic_id: str | None,
    user_instructions: str,
    personalization_packet: dict[str, Any],
    evidence_ledger: dict[str, Any],
) -> dict[str, Any]:
    blob = {
        "task_meta": {
            "mode": mode,
            "topic": topic,
            "external_key": external_key,
            "domain_id": domain_id,
            "topic_id": topic_id,
            "user_instructions": user_instructions,
        },
        "learner_personalization_packet": personalization_packet,
        "evidence_ledger": evidence_ledger,
    }
    return {
        "role": "user",
        "content": (
            "以下是本次管理咨询商业精讲创作的**参考资料库（Evidence Ledger）**与**学习者 4 层个性化画像**。\n"
            "严禁编造未披露客户真实财报数字，严禁混入任何软件工程或代码术语；教学算例必须显式标注 `teaching` 并保证公式量级 100% 自洽。\n\n"
            f"```json\n{json.dumps(blob, ensure_ascii=False, indent=2)}\n```"
        ),
    }


def build_consulting_outline_instruction() -> str:
    return (
        "【阶段 1：商业精讲结构大纲与个性化融合】\n"
        "请基于上方商业资料与学习者画像规划 5 幕商业精讲蓝图，只返回严格 JSON：\n"
        "{\n"
        '  "title": "精炼有力的商业精讲标题（<=80字，无代码或内部编号）",\n'
        '  "sections": [\n'
        '    {"id": "pain", "h2": "## 一、商业痛点与核心目标函数 {#pain}", "focus": "..."},\n'
        '    {"id": "principle", "h2": "## 二、行业指标卡、公式拆解与手算推演 {#principle}", "focus": "..."},\n'
        '    {"id": "case_flow", "h2": "## 三、实战案例全链路拆解与口径排雷 {#case_flow}", "focus": "..."},\n'
        '    {"id": "pitfalls", "h2": "## 四、常见面试陷阱、商业沙盘与即时自测 {#pitfalls}", "focus": "..."},\n'
        '    {"id": "interview", "h2": "## 五、合伙人高压追问、金字塔重练与全景脑图 {#interview}", "focus": "..."}\n'
        "  ],\n"
        '  "personalization_plan": {\n'
        '    "background_bridge": "如何结合学习者过往商业/行业背景类比",\n'
        '    "weakness_targets": ["针对哪些薄弱能力项与错题出题"],\n'
        '    "habit_fixes": ["针对哪些口述病灶（无顶层结论/心算不出声/缺 So-What）设计重练卡"]\n'
        "  },\n"
        '  "stale_memory_proposals": []\n'
        "}\n"
        "严禁规划 `code-walkthrough` 或代码路径。"
    )


def build_consulting_pass_a_instruction(outline_json: str) -> str:
    return (
        "【阶段 2A：撰写 H2 第一章 {#pain} 与第二章 {#principle}】\n"
        f"大纲参考：\n```json\n{outline_json}\n```\n\n"
        "直接输出完整 Markdown 正文（从 `## 一、... {#pain}` 开始，不包外层 markdown 围栏），零软件/代码术语：\n"
        "1. 第一章 `{#pain}`：2–3 个真实商业决策困境/终面翻车现场 + 1 个 `teaching-block` (`type: \"diagram\"`, `kind: \"decision_tree\"` 或 `\"flow\"`, 5–6 节点) + 1 张 6–8 行行业核心指标/财务术语人话直译表。\n"
        "2. 第二章 `{#principle}`：`analogy_card`（商业第一性直觉）+ `formula_breakdown`（单店 UE / 估值 / 北极星核心公式拆解）+ `step_stepper`（3–4 步真实商业算账推演）+ `table`（行业基准对比表或财务口径对照表，含 `verdict`）+ `chart`（`basis: \"teaching\", data_origin: \"teaching\"`）+ `micro_check` (`single_choice`, 4 选项)。"
    )


def build_consulting_pass_b_instruction(outline_json: str) -> str:
    return (
        "【阶段 2B：撰写 H2 第三章 {#case_flow}（实战案例全链路拆解与口径排雷）】\n"
        f"大纲参考：\n```json\n{outline_json}\n```\n\n"
        "直接输出第三章 Markdown 正文（从 `## 三、... {#case_flow}` 开始，不包外层 markdown 围栏，严禁 `code-walkthrough` 或 `code_block`）：\n"
        "1. 1 个高质量 `mermaid` 商业因果/假设拆解流程图（含括号节点必须加双引号，禁止 `<br/>`）。\n"
        "2. 至少 3 个深度拆解小节（H3），讲清商业变量勾稽、典型数据口径扭曲（如一次性补贴/辛普森悖论/渠道串货）与反模板裁剪逻辑。\n"
        "3. 至少 1 个 `teaching-block` (`type: \"table\"` 或 `\"demo\"`) 展示真实 Exhibit 读表 → So-What → 决策翻转走查。"
    )


def build_consulting_pass_c_instruction(outline_json: str) -> str:
    return (
        "【阶段 2C：撰写 H2 第四章 {#pitfalls} 与第五章 {#interview}】\n"
        f"大纲参考：\n```json\n{outline_json}\n```\n\n"
        "直接输出第四章与第五章 Markdown（以 `## 四、... {#pitfalls}` 开头紧接 `## 五、... {#interview}`，不包外层围栏，零软件/代码术语）：\n"
        "1. 第四章 `{#pitfalls}`：3 个高频商业/面试误区 + 1 个 `interactive_lab`（2–3 个商业变量控件如客单价/补贴率/渠道占比，全组合覆盖或含 `default_outcome`+`default_metrics`）+ 1 个 `micro_check` (`fill_blank`，`___` 个数严格等于 `blanks` 长度) + 1 个 `self-check`。\n"
        "2. 第五章 `{#interview}`：1 个 `interview_playbook`（30 秒结论先行开场 + >=4 层递进推演 + >=3 轮合伙人压力追问 + >=3 条红线警示）+ 1 个 `coach_retake_card`（针对口述病灶的 90 秒重练脚本 + >=2 条商业公式/指标锚点）+ 1 个 `self-check` + 1 个 `mindmap`（MECE / 指标体系全景脑图）。"
    )


def build_consulting_pass_d_cards_instruction(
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
        preserve_note = f"\n必须 100% 保留原有 `external_card_key`：\n{json.dumps(existing_keys, ensure_ascii=False)}\n"
    return (
        "【阶段 2D：生成咨询/战略 SRS 面试闪卡】\n"
        f"大纲参考：\n```json\n{outline_json}\n```{preserve_note}\n"
        "只返回严格 JSON：`{\"cards\": [...], \"stale_memory_proposals\": []}`。\n"
        "每张卡只能且必须包含 6 个键：`external_card_key` (`" + external_key + "_c01` 等)、`question`、`answer`（结论先行 + 量化公式 + 风险试点）、`knowledge_point`、`card_kind`（仅限 `concept` / `tradeoff` / `failure_mode` / `metric`，严禁用 `code_mechanism`）、`requires_dimensions`（从 `mece_structure`, `quantitative_sizing`, `synthesis_recommendation` 中选取）。生成 12–16 张高质量商业追问卡。"
    )


def build_consulting_incremental_update_instruction(
    *,
    section_id: str,
    existing_section_md: str,
    drift_reasons: list[str],
    user_instructions: str,
) -> str:
    return (
        f"【管理咨询增量更新：仅更新章节 `#{section_id}`】\n"
        f"触发原因：\n{json.dumps(drift_reasons, ensure_ascii=False, indent=2)}\n"
        f"补充要求：{user_instructions or '结合最新学习者薄弱项强化商业定量与金字塔表达。'}\n\n"
        f"旧版章节：\n```markdown\n{existing_section_md}\n```\n\n"
        f"直接输出更新后的该 H2 章节 Markdown（以 `## ... {{#{section_id}}}` 开头，不包外层围栏，严禁出现代码/源码术语）。"
    )


def build_consulting_repair_instruction(
    *,
    section_id: str,
    current_content: str,
    error_messages: list[str],
) -> str:
    if section_id == "__cards__":
        return (
            "【定点修复：咨询 SRS cards 校验错误】\n"
            f"报错：\n{json.dumps(error_messages, ensure_ascii=False, indent=2)}\n"
            f"当前 JSON：\n```json\n{current_content}\n```\n"
            '修复全部报错（保留原 external_card_key，仅用商业 card_kind 与咨询维度），只返回 `{"cards": [...]}`。'
        )
    return (
        f"【定点修复：修复商业精讲章节 `#{section_id}` 校验错误】\n"
        f"报错：\n{json.dumps(error_messages, ensure_ascii=False, indent=2)}\n"
        f"当前内容：\n```markdown\n{current_content}\n```\n"
        f"逐条修复上述校验错误（`interactive_lab` 补全组合或默认指标、`fill_blank` 对齐 `___` 与 `blanks`、Mermaid 括号加双引号禁用 `<br/>`），仅输出该章（以 `## ... {{#{section_id}}}` 开头，零代码术语）。"
    )


def build_consulting_html_task_pack_markdown(task: dict[str, Any]) -> str:
    mode = str(task.get("mode") or "create")
    payload = {
        "task_id": task.get("task_id"),
        "mode": mode,
        "content_format": "html_explorable",
        "topic": task.get("topic"),
        "external_key": task.get("external_key"),
        "user_instructions": task.get("user_instructions") or "",
        "personalization_packet": task.get("personalization_packet") or {},
    }
    lines = [
        f"# InterviewBuddy 商业交互精讲 HTML 任务包 (Task #{task.get('task_id')})",
        "",
        "请生成面向管理咨询与大厂战略 BA 的单文件可交互商业 HTML 讲义（行业指标卡 / 财务估值 / 商业框架精讲），并以 JSON 回贴：",
        "- **安全门禁**：零外链 URL、零 `<script src>`、零 `on*=` 内联事件、零 `fetch`/`XMLHttpRequest`/`document.cookie`/`window.top`/`postMessage`、体积 ≤ 256 KB。",
        "- **商业精讲视觉与内容门禁**：零软件/代码术语、零 `border-left` / `border-inline-start` / `box-shadow: inset` 左色条、零 Emoji；至少 ≥3 个带稳定 `id` 的 `<section>`、≥2 个真实商业交互微件（单店盈利滑块/EBITDA 排雷开关/敏感性沙盘），且 `cards` ≥3 张（`requires_dimensions` 用 `mece_structure`/`quantitative_sizing`/`synthesis_recommendation`）。",
        "- **五幕结构与 Editorial 契约**：暖纸 `#F8F6F1` / 深墨 `#141318`，覆盖商业痛点直觉、行业指标卡/估值口径、定量敏感性沙盘、面试官陷阱漏斗与 30 秒金字塔高管口述骨架。",
        "",
        "```json",
        "{",
        f'  "external_key": "{task.get("external_key") or "biz_lesson_html"}",',
        f'  "title": "{task.get("topic") or "商业交互精讲"}",',
        '  "content_format": "html_explorable",',
        '  "body_html": "<!doctype html>...",',
        '  "cards": [{"external_card_key": "c1", "question": "...", "answer": "...", "knowledge_point": "...", "card_kind": "metric", "requires_dimensions": ["mece_structure", "quantitative_sizing"]}]',
        "}",
        "```",
        "",
        "## 任务上下文与个人画像",
        "",
        f"```json\n{json.dumps(payload, ensure_ascii=False, indent=2)}\n```",
    ]
    return "\n".join(lines) + "\n"


def build_consulting_task_pack_markdown(task_envelope: dict[str, Any]) -> str:
    topic = str(task_envelope.get("topic") or task_envelope.get("title") or "Untitled Business Lesson")
    mode = str(task_envelope.get("mode") or "create")
    ek = str(task_envelope.get("external_key") or "")
    pers = task_envelope.get("personalization_packet") or {}
    instructions = str(task_envelope.get("user_instructions") or "").strip()
    lines = [
        f"# InterviewBuddy 商业精讲任务包（Task #{task_envelope.get('task_id', '?')}）",
        "",
        f"- **模式**：`{mode}`",
        f"- **external_key**：`{ek}`",
        f"- **主题**：{topic}",
        f"- **附加要求**：{instructions or '无'}",
        "",
        "## 一、学习者个性化画像",
        "```json",
        json.dumps(pers, ensure_ascii=False, indent=2),
        "```",
        "",
        "## 二、输出格式要求（回贴到 InterviewBuddy 即校验入库）",
        "请只输出一个合法 JSON 对象（`CurriculumLessonIn`）：`external_key`, `title`, `domain_id`, `topic_id`, `order_no`, `body_markdown`, `cards`（严禁包含软件工程、代码路径或 `code-walkthrough`）。",
        "- `body_markdown` 含 ≥5 个带 `{#section_id}` 的 H2 章节，涵盖商业痛点、行业指标卡/公式拆解、实战案例排雷、交互商业沙盘（`interactive_lab`）、`interview_playbook`、`coach_retake_card` 与 `mindmap`。",
        "- `cards` 含 12–16 张咨询/战略 SRS 闪卡（`card_kind` 选 `concept`/`tradeoff`/`failure_mode`/`metric`，`requires_dimensions` 选 `mece_structure`/`quantitative_sizing`/`synthesis_recommendation`）。",
    ]
    return "\n".join(lines) + "\n"


def resolve_author_prompt_bundle(is_consulting: bool) -> dict[str, Any]:
    """Return domain-matched Markdown authoring prompt functions (consulting vs engineering)."""
    if is_consulting:
        return {
            "system": CONSULTING_AUTHOR_SYSTEM_PROMPT,
            "shared_ctx": lambda **kw: build_consulting_shared_context_message(
                mode=kw["mode"], topic=kw["topic"], external_key=kw["external_key"],
                domain_id=kw["domain_id"], topic_id=kw["topic_id"],
                user_instructions=kw["user_instructions"],
                personalization_packet=kw["personalization_packet"], evidence_ledger=kw["evidence_ledger"],
            ),
            "outline": lambda mode: build_consulting_outline_instruction(),
            "pass_a": lambda oj, mode: build_consulting_pass_a_instruction(oj),
            "pass_b": lambda oj, mode: build_consulting_pass_b_instruction(oj),
            "pass_c": build_consulting_pass_c_instruction,
            "pass_d": build_consulting_pass_d_cards_instruction,
            "inc_update": lambda **kw: build_consulting_incremental_update_instruction(
                section_id=kw["section_id"], existing_section_md=kw["raw_section_md"],
                drift_reasons=kw["drift_reasons"], user_instructions=kw["user_instructions"],
            ),
            "repair": build_consulting_repair_instruction,
            "default_reason": "对齐最新资料与个人学习画像",
            "draft_msg": "四路并行撰写商业精讲、案例排雷、沙盘追问与 SRS 闪卡",
        }
    from codekit.curriculum_author_prompts import (
        AUTHOR_SYSTEM_PROMPT, build_incremental_section_update_instruction, build_outline_instruction,
        build_pass_a_instruction, build_pass_b_instruction, build_pass_c_instruction,
        build_pass_d_cards_instruction, build_repair_instruction, build_shared_context_message,
    )
    return {
        "system": AUTHOR_SYSTEM_PROMPT,
        "shared_ctx": build_shared_context_message,
        "outline": lambda mode: build_outline_instruction(mode=mode),
        "pass_a": lambda oj, mode: build_pass_a_instruction(oj, mode=mode),
        "pass_b": lambda oj, mode: build_pass_b_instruction(oj, mode=mode),
        "pass_c": build_pass_c_instruction,
        "pass_d": build_pass_d_cards_instruction,
        "inc_update": lambda **kw: build_incremental_section_update_instruction(
            section_id=kw["section_id"], existing_section_md=kw["compact_section_md"],
            drift_reasons=kw["drift_reasons"], user_instructions=kw["user_instructions"],
        ),
        "repair": build_repair_instruction,
        "default_reason": "对齐最新源码与个人学习画像",
        "draft_msg": "四路并行撰写痛点原理、源码走读、踩坑面试与 SRS 闪卡（共享热前缀缓存）",
    }


__all__ = [
    "CONSULTING_ANCHOR_SUMMARY",
    "CONSULTING_AUTHOR_SYSTEM_PROMPT",
    "CONSULTING_HTML_EXPLORABLE_SYSTEM_PROMPT",
    "build_consulting_html_task_pack_markdown",
    "build_consulting_incremental_update_instruction",
    "build_consulting_outline_instruction",
    "build_consulting_pass_a_instruction",
    "build_consulting_pass_b_instruction",
    "build_consulting_pass_c_instruction",
    "build_consulting_pass_d_cards_instruction",
    "build_consulting_repair_instruction",
    "build_consulting_shared_context_message",
    "build_consulting_task_pack_markdown",
    "is_consulting_personalization",
    "resolve_author_prompt_bundle",
]
