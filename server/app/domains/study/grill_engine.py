"""Grill 2.0 orthogonal engine: persistent session state machine backed by declarative Pack grill_trees."""
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any

from app.ai.harness.registry import get_harness_registry
from app.ai.packs.schema import PackGrillTree

_STALL_SIGNAL_RE = re.compile(
    r"(?:不知道|不太会|不会|卡住|卡壳|没想过|讲不清|说不清|不太熟|不熟|忘了|忘记|不懂|不太理解|帮我讲|教教我|怎么讲|怎么回答|给个思路|don't\s+know|not\s+sure|stuck|no\s+idea|explain\s+to\s+me)",
    re.I,
)
_NEXT_STAGE_RE = re.compile(
    r"(?:下一层|下一阶段|进下一层|进入设计层|进入工程层|进入复盘|直接复盘|出复盘卡|next\s+stage|next\s+layer|wrap\s+up|debrief)",
    re.I,
)
_EXIT_GRILL_RE = re.compile(
    r"(?:退出\s*grill|结束\s*grill|退出拷打|结束拷打|停止拷打|退出面试|回到自由对话|exit\s+grill|stop\s+grilling|quit\s+grill)",
    re.I,
)
_HINT_KEYWORD_EXPAND: dict[str, tuple[str, ...]] = {
    "ai_agent": ("ai agent", "agent", "llm", "大模型", "rag", "langgraph", "langchain", "mcp", "智能体"),
    "tech_ai_agent": ("ai agent", "agent", "llm", "大模型", "rag", "mcp", "智能体"),
    "backend_distributed": ("后端", "分布式", "架构", "并发", "数据库", "go", "java", "backend", "distributed", "sre"),
    "fullstack": ("全栈", "前端", "react", "vue", "typescript", "fullstack", "frontend"),
    "consulting_upgrade": ("管理咨询", "咨询", "mbb", "case", "mece", "pei", "consulting"),
    "tech_strategy_ba": ("战略", "商分", "商业分析", "strategy", "business analyst", "ba"),
}


@dataclass(frozen=True)
class GrillStageSpec:
    id: str
    label_zh: str
    label_en: str
    hint_zh: str
    hint_en: str
    probes: tuple[str, ...] = ()


@dataclass(frozen=True)
class GrillRubricPack:
    id: str
    label_zh: str
    label_en: str
    stages: tuple[GrillStageSpec, ...]
    rubric_zh: str
    rubric_en: str


_FALLBACK_PROJECT_PACK = GrillRubricPack(
    id="generic_project",
    label_zh="通用深度拷打树",
    label_en="General Deep-Dive Tree",
    stages=(
        GrillStageSpec("context", "1. 边界与目标", "1. Context & Goal", "核心痛点、约束条件与个人主导范围", "Core problem, constraints & ownership"),
        GrillStageSpec("decisions", "2. 方案与取舍", "2. Decisions & Trade-offs", "为何选择当前方案、放弃了哪些替代选项", "Alternatives rejected & trade-offs"),
        GrillStageSpec("execution", "3. 落地与边界", "3. Execution & Edge", "关键风险、失败兜底与量化结果归因", "Failure modes, mitigations & attribution"),
        GrillStageSpec("debrief", "4. 复盘卡", "4. Debrief", "总结稳固论据与防守盲区", "Summary of strengths & blindspots"),
    ),
    rubric_zh="沿着「边界与目标 → 方案取舍 → 落地与失效边界 → 防守盲区复盘」逐层追问，不放过空洞套话。",
    rubric_en="Probe across Context -> Trade-offs -> Failure Modes & Evidence -> Defense Blindspot Debrief.",
)

_FALLBACK_INTERVIEW_EXP_PACK = GrillRubricPack(
    id="interview_exp",
    label_zh="面经刷题 · 拷打教学闭环",
    label_en="Interview Exp · Grill & Mastery Loop",
    stages=(
        GrillStageSpec("probe", "1. 当场作答", "1. Probe", "先独立作答当前面经题，暴露真实盲区", "Attempt current question first"),
        GrillStageSpec("teach", "2. 拆解图示", "2. Visual Teach", "讲透核心思想与对比边界", "Explain core mental model + visual"),
        GrillStageSpec("retest", "3. 换角复测", "3. Retest", "换场景追问验证真掌握", "Fresh follow-up to confirm mastery"),
        GrillStageSpec("commit", "4. 选择入库", "4. Curate", "完成后自主勾选高价值题目入库", "Selectively commit worthy questions"),
    ),
    rubric_zh=(
        "每次聚焦当前 1 道面经题：先试答 → 卡壳时调 `render_visual` 讲透 → 换角复测 → "
        "调 `run_workflow(workflow='import', action='advance', ...)` 推进并在收尾开启勾选入库。"
    ),
    rubric_en=(
        "Focus on ONE question at a time: probe attempt -> teach with `render_visual` -> fresh retest -> "
        "call `run_workflow(workflow='import', action='advance', ...)`."
    ),
)


def _tree_to_rubric_pack(tree: PackGrillTree) -> GrillRubricPack:
    return GrillRubricPack(
        id=tree.id,
        label_zh=tree.label_zh,
        label_en=tree.label_en,
        stages=tuple(
            GrillStageSpec(
                id=st.id,
                label_zh=st.label_zh,
                label_en=st.label_en,
                hint_zh=st.hint_zh,
                hint_en=st.hint_en,
                probes=tuple(st.probes),
            )
            for st in tree.stages
        ),
        rubric_zh=tree.rubric_zh,
        rubric_en=tree.rubric_en,
    )


def _ensure_pack_trees_loaded() -> Any:
    reg = get_harness_registry()
    if not reg.packs.all() and not getattr(reg.packs, "explicitly_cleared", False):
        try:
            reg.packs.load_default_packs()
        except Exception:
            pass
    return reg.packs


def _score_tree_match(
    tree: PackGrillTree,
    *,
    target: str,
    track_id: str,
    combined_text: str,
) -> int:
    score = 0
    if tree.target == target:
        score += 50
    elif target in ("project", "design", "answer") and tree.target in ("project", "general"):
        score += 20
    if track_id and track_id in tree.track_hints:
        score += 100
    low = combined_text.lower()
    for hint in tree.track_hints:
        h_low = hint.lower()
        if h_low and h_low in low:
            score += 30
        for kw in _HINT_KEYWORD_EXPAND.get(h_low, ()):
            if kw in low:
                score += 15
    return score


def normalize_grill_params(params: dict[str, Any] | None) -> dict[str, str]:
    raw = params if isinstance(params, dict) else {}
    raw_target = str(raw.get("target") or raw.get("focus") or "project").strip().lower()
    target_map = {
        "project": "project",
        "proj": "project",
        "interview_exp": "interview_exp",
        "interview": "interview_exp",
        "exp": "interview_exp",
        "experience": "interview_exp",
        "mianjing": "interview_exp",
        "面经": "interview_exp",
        "design": "design",
        "architecture": "design",
        "sysdesign": "design",
        "answer": "answer",
        "pei": "pei",
        "case": "case",
    }
    target = target_map.get(raw_target, "project")

    raw_intensity = str(raw.get("intensity") or "devil").strip().lower()
    intensity_map = {
        "deep": "deep",
        "standard": "deep",
        "strict": "deep",
        "devil": "devil",
        "hardcore": "devil",
        "stress": "devil",
    }
    intensity = intensity_map.get(raw_intensity, "devil")
    return {"target": target, "intensity": intensity}


def select_grill_rubric_pack(
    *,
    target: str = "project",
    target_role: str = "",
    industry: str = "",
    topic: str = "",
    project_stack: str = "",
    pack_id: str | None = None,
    track_id: str | None = None,
    workspace_id: int | None = None,
) -> GrillRubricPack:
    from app.ai.packs.overlay import resolve_effective_loaded_pack

    packs_reg = _ensure_pack_trees_loaded()
    loaded_pack = (
        resolve_effective_loaded_pack(pack_id, workspace_id=workspace_id, industry_key=industry, registry=packs_reg)
        if (pack_id or industry)
        else None
    )
    if loaded_pack is None:
        loaded_pack = packs_reg.get_default()

    candidate_trees: list[PackGrillTree] = []
    if loaded_pack is not None:
        candidate_trees.extend(loaded_pack.grill_trees)
    if not candidate_trees:
        candidate_trees.extend(packs_reg.get_grill_trees())

    combined = " ".join(p for p in (target_role, industry, topic, project_stack, track_id or "") if p).strip()
    if candidate_trees:
        if target == "interview_exp":
            exp_trees = [t for t in candidate_trees if t.target == "interview_exp" or "interview_exp" in t.id]
            if exp_trees:
                return _tree_to_rubric_pack(exp_trees[0])
            all_exp = [t for t in packs_reg.get_grill_trees() if t.target == "interview_exp" or "interview_exp" in t.id]
            if all_exp:
                return _tree_to_rubric_pack(all_exp[0])
        else:
            non_exp = [t for t in candidate_trees if t.target != "interview_exp"]
            pool = non_exp or candidate_trees
            best = max(
                pool,
                key=lambda tr: _score_tree_match(
                    tr,
                    target=target,
                    track_id=(track_id or "").strip().lower(),
                    combined_text=combined,
                ),
            )
            return _tree_to_rubric_pack(best)

    if target == "interview_exp":
        return _FALLBACK_INTERVIEW_EXP_PACK
    return _FALLBACK_PROJECT_PACK


def _find_rubric_pack_by_id(
    rubric_pack_id: str, *, pack_id: str | None = None, workspace_id: int | None = None,
) -> GrillRubricPack:
    from app.ai.packs.overlay import resolve_effective_loaded_pack

    packs_reg = _ensure_pack_trees_loaded()
    trees: list[PackGrillTree] = []
    if pack_id:
        eff = resolve_effective_loaded_pack(pack_id, workspace_id=workspace_id, registry=packs_reg)
        trees.extend(eff.grill_trees if eff is not None else packs_reg.get_grill_trees(pack_id))
    trees.extend(packs_reg.get_grill_trees())
    for tree in trees:
        if tree.id == rubric_pack_id:
            return _tree_to_rubric_pack(tree)
    if rubric_pack_id == _FALLBACK_INTERVIEW_EXP_PACK.id:
        return _FALLBACK_INTERVIEW_EXP_PACK
    return _FALLBACK_PROJECT_PACK


def is_grill_exit_request(text: str) -> bool:
    return bool(_EXIT_GRILL_RE.search(text or ""))


def is_user_stalled(text: str) -> bool:
    return bool(_STALL_SIGNAL_RE.search(text or ""))


def advance_grill_session_state(
    existing_state: dict[str, Any] | None,
    *,
    explicit_grill_invoked: bool,
    skill_params: dict[str, Any] | None,
    user_text: str,
    session_context: dict[str, Any] | None,
    project_id: int | None = None,
    project_name: str | None = None,
    project_stack: str = "",
    target_role: str = "",
    industry: str = "",
    pack_id: str | None = None,
    track_id: str | None = None,
    workspace_id: int | None = None,
) -> dict[str, Any] | None:
    """Compute the persisted Grill 2.0 session state for the current turn."""
    ctx = session_context if isinstance(session_context, dict) else {}
    prev = dict(existing_state) if isinstance(existing_state, dict) else None
    has_import_staging = bool(
        isinstance(ctx.get("interview_import"), dict) and (ctx["interview_import"].get("items") or [])
    )

    if is_grill_exit_request(user_text):
        if prev:
            prev["active"] = False
            return prev
        return None

    if not explicit_grill_invoked and not (prev and prev.get("active")):
        return prev

    norm = normalize_grill_params(
        skill_params if explicit_grill_invoked else (prev or skill_params)
    )
    target = norm["target"]
    if explicit_grill_invoked and has_import_staging and not (skill_params or {}).get("target") and not (skill_params or {}).get("focus"):
        target = "interview_exp"
    elif (not explicit_grill_invoked) and prev and prev.get("target"):
        target = str(prev["target"])

    intensity = norm["intensity"]
    topic = str(ctx.get("topic") or "")
    role_str = target_role or str(ctx.get("target_role") or "")
    ind_str = industry or str(ctx.get("industry") or "")
    effective_pack_id = pack_id or (str(prev.get("pack_id")) if prev and prev.get("pack_id") else None) or ctx.get("pinned_pack_id")
    pack = select_grill_rubric_pack(
        target=target,
        target_role=role_str,
        industry=ind_str,
        topic=topic,
        project_stack=project_stack,
        pack_id=str(effective_pack_id) if effective_pack_id else None,
        track_id=track_id,
        workspace_id=workspace_id,
    )

    is_fresh = explicit_grill_invoked or not prev or not prev.get("active") or prev.get("target") != target
    stage_idx = 0 if is_fresh else int(prev.get("current_stage_index") or 0)
    round_in_stage = 1 if is_fresh else int(prev.get("round_in_stage") or 0) + 1
    total_rounds = 1 if is_fresh else int(prev.get("total_rounds") or 0) + 1
    stall_count = 0 if is_fresh else int(prev.get("stall_count") or 0)

    stalled_now = (not is_fresh) and is_user_stalled(user_text)
    if stalled_now:
        stall_count += 1
    elif not is_fresh:
        if _NEXT_STAGE_RE.search(user_text or ""):
            if stage_idx < len(pack.stages) - 1:
                stage_idx += 1
                round_in_stage = 1
        elif target != "interview_exp" and len((user_text or "").strip()) >= 45 and round_in_stage >= 3:
            if stage_idx < len(pack.stages) - 1:
                stage_idx += 1
                round_in_stage = 1

    stage_idx = max(0, min(len(pack.stages) - 1, stage_idx))

    questions_progress = None
    import_id = None
    if has_import_staging:
        imp = ctx["interview_import"]
        items = imp.get("items") or []
        import_id = imp.get("import_id")
        passed = sum(1 for it in items if isinstance(it, dict) and it.get("teach_status") == "covered")
        questions_progress = {
            "passed": passed,
            "total": len(items),
            "current_index": int(imp.get("active_index") or 0),
            "source_label": imp.get("source_label") or "",
            "notes_count": len(imp.get("interview_notes") or []),
        }

    return {
        "active": True,
        "target": target,
        "intensity": intensity,
        "pack_id": effective_pack_id,
        **({"workspace_id": workspace_id} if workspace_id is not None else {}),
        "rubric_pack_id": pack.id,
        "rubric_pack_label_zh": pack.label_zh,
        "rubric_pack_label_en": pack.label_en,
        "stages": [
            {
                "id": st.id,
                "label_zh": st.label_zh,
                "label_en": st.label_en,
                "hint_zh": st.hint_zh,
                "hint_en": st.hint_en,
            }
            for st in pack.stages
        ],
        "current_stage_index": stage_idx,
        "round_in_stage": round_in_stage,
        "total_rounds": total_rounds,
        "stall_count": stall_count,
        "stalled_this_turn": stalled_now,
        "project_id": project_id if project_id is not None else (prev.get("project_id") if prev else ctx.get("project_id")),
        "project_name": project_name or (prev.get("project_name") if prev else None),
        "import_id": import_id,
        "questions_progress": questions_progress,
    }


def build_grill_turn_directive(
    grill_state: dict[str, Any],
    *,
    has_project_evidence: bool = False,
    allow_code_tools: bool = True,
    import_staging: dict[str, Any] | None = None,
    language: str = "zh-CN",
) -> str:
    """Build the dynamic, stage-aware Grill 2.0 directive for the current turn."""
    is_en = str(language or "zh-CN").lower().startswith("en")
    rubric_pack_id = str(grill_state.get("rubric_pack_id") or "generic_project")
    pack_id = str(grill_state.get("pack_id") or "") or None
    ws_id_raw = grill_state.get("workspace_id")
    ws_id = int(ws_id_raw) if isinstance(ws_id_raw, int) and not isinstance(ws_id_raw, bool) else None
    pack = _find_rubric_pack_by_id(rubric_pack_id, pack_id=pack_id, workspace_id=ws_id)

    idx = max(0, min(len(pack.stages) - 1, int(grill_state.get("current_stage_index") or 0)))
    cur_stage = pack.stages[idx]
    deep = grill_state.get("intensity") == "deep"
    intensity = ("Deep probe" if deep else "Devil's advocate") if is_en else ("逐层深挖" if deep else "高压追问")
    stalled = bool(grill_state.get("stalled_this_turn"))
    round_no = int(grill_state.get("round_in_stage") or 1)

    parts: list[str] = []
    if is_en:
        parts.append(
            f"[Active Skill: /grill 2.0 | Target={grill_state.get('target')} | Intensity={intensity} | "
            f"Rubric={pack.label_en} | Stage={cur_stage.label_en} (Round {round_no})]"
        )
        parts.append(pack.rubric_en)
        parts.append(
            f"Current Stage Focus ({cur_stage.label_en}): {cur_stage.hint_en}. "
            + (f"Suggested probes: {' | '.join(cur_stage.probes[:6])}. " if cur_stage.probes else "")
            + "Start with 1-2 concrete questions. Do not print the skill header, IDs or machine codes. Never accept vague claims without mechanisms, trade-offs, or ownership."
        )
        if stalled:
            code_hint = (
                "(1) If a project is bound, read actual code via `code_search_text`/`code_read_slices`/`query_resources(kind='project')` "
                "and show a real snippet via `render_visual(kind='code_block', ...)`; "
                if allow_code_tools
                else "(1) Check `query_resources(kind='project')` for verified project facts; "
            )
            parts.append(
                "[STALL DETECTED -> VISUAL TEACH & RETEST LOOP]: The candidate is stuck or explicitly asked for help. "
                f"{code_hint}(2) Call `render_visual(kind='diagram'|'table', ...)` to clarify the structure/trade-off visually; "
                "(3) Immediately end with ONE concrete 60-second re-test question from a fresh angle to verify real mastery."
            )
        elif has_project_evidence:
            evidence_tools = (
                "`query_resources(kind='project')`, `code_search_text`, `code_read_slices`"
                if allow_code_tools
                else "`query_resources(kind='project')`"
            )
            parts.append(
                f"A real project is bound: ground your follow-ups in actual modules/facts using {evidence_tools}, "
                "and invoke `render_visual` whenever visual anchoring sharpens understanding."
            )
        parts.append(
            "[CAPABILITY MEMORY PROTOCOL]: Whenever the candidate either (a) exposes a concrete blindspot, "
            "(b) demonstrates clear mastery on a re-test, or (c) clarifies a real project trade-off/ownership decision, "
            "proactively call `propose_resource_change(kind='memory', op='create', ...)` with high-signal concise facts (`KnowledgeGapSignal` / `ProjectDecision` / `Feedback`). "
            "Never save generic logs or vague praise."
        )
    else:
        parts.append(
            f"[技能激活：/grill 2.0 | 对象={grill_state.get('target')} | 烈度={intensity} | "
            f"考纲={pack.label_zh} | 当前阶段={cur_stage.label_zh}（本层第 {round_no} 轮）]"
        )
        parts.append(pack.rubric_zh)
        parts.append(
            f"当前阶段重点（{cur_stage.label_zh}）：{cur_stage.hint_zh}。"
            + (f"参考追问方向：{'；'.join(cur_stage.probes[:6])}。" if cur_stage.probes else "")
            + "直接提出 1–2 个尖锐追问，勿复述技能参数、内部编号或错误码。先引用用户原话点出薄弱/漏答点再追问，不放过空洞套话。"
        )
        if stalled:
            code_hint = (
                "若已绑定项目代码，先用 `code_search_text` / `code_read_slices` / `query_resources(kind='project')` 定位真实源码并用 `render_visual(kind='code_block', ...)` 亮出代码证据；"
                if allow_code_tools
                else "若已绑定项目档案，先用 `query_resources(kind='project')` 核对真实事实；"
            )
            parts.append(
                "【检测到用户卡壳/求助 → 触发「可视化拆解 + 当场复测」闭环】：\n"
                "1. 先精准点出卡壳的本质缺口；\n"
                f"2. **必须辅以视觉工具帮助理解**：优先调用 `render_visual`（画 `diagram` 架构/决策边界图或 `table` 对比矩阵）；{code_hint}\n"
                "3. 讲透后**立刻换一个角度或要求 60 秒压缩复述**，当场检验用户是否真正消化，而非停留在“看懂了”。"
            )
        elif has_project_evidence:
            evidence_tools = (
                "`query_resources(kind='project')` / `code_search_text` / `code_read_slices`"
                if allow_code_tools
                else "`query_resources(kind='project')`"
            )
            parts.append(
                f"【已绑定真实项目】：追问前可调用 {evidence_tools} 核对真实项目事实，"
                "必要时用 `render_visual` 辅助用户理清架构与取舍。"
            )
        parts.append(
            "【实时能力记忆沉淀规则】：当本轮对话出现以下高价值信号之一时，主动调用 `propose_resource_change(kind='memory', op='create', ...)` 记录：\n"
            "- 暴露明确的能力盲区/薄弱点 → `mtype='KnowledgeGapSignal'`（写明具体卡点与场景）\n"
            "- 通过复测证明某项能力已掌握/进步 → `mtype='Feedback'`（使用同一 `slot_key` 覆盖旧短板，形成能力演进）\n"
            "- 明确个人项目归属或核心决策权衡/代价 → `mtype='ProjectDecision'`\n"
            "严禁记录“完成了某次练习”之类的流水账或空洞夸奖。"
        )

    if isinstance(import_staging, dict) and import_staging.get("interview_notes"):
        notes_preview = "；".join(str(n)[:100] for n in (import_staging.get("interview_notes") or [])[:4])
        if notes_preview:
            parts.append(
                f"【原面经面试官风格与备忘（可用于模拟真实节奏）】：{notes_preview}"
                if not is_en
                else f"[Original Interview Notes / Pace]: {notes_preview}"
            )

    return "\n\n".join(parts)
