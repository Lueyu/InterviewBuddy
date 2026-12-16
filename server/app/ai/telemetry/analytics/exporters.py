"""面向外部 Coding Agent 的脱敏诊断复现包批量与单条导出器。"""
from __future__ import annotations

from app.ai.telemetry.analytics.queries import get_diagnostic_detail, list_diagnostics
from datetime import datetime, timezone
import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.telemetry.analytics.aggregations import build_diagnostics_analytics
from app.ai.telemetry.analytics.attribution import (
    _TEMPLATE_META,
    _VALID_INCLUDE_SLICES,
    _VALID_LAYERS,
    _attribute_diagnostic,
    _estimate_tokens,
    _iso,
    _window_start,
)
from app.ai.telemetry.diagnostics import redact_sensitive_payload, redact_sensitive_text
from app.models.system_diagnostic import SystemDiagnostic

async def export_diagnostics_bundle(
    session: AsyncSession,
    *,
    ops_summary_data: dict[str, Any],
    fmt: str = "markdown",
    days: int = 14,
    include: str | None = None,
    template: str = "optimize_prompt",
    model: str | None = None,
    category: str | None = None,
    include_eval: bool = False,
) -> tuple[str, str, str]:
    """Generate a redacted, self-contained Markdown prompt pack or JSON bundle for an external Coding Agent."""
    slices = (
        {s.strip().lower() for s in include.split(",") if s.strip().lower() in _VALID_INCLUDE_SLICES}
        if include
        else set(_VALID_INCLUDE_SLICES)
    )
    if not slices:
        slices = set(_VALID_INCLUDE_SLICES)

    analytics = await build_diagnostics_analytics(
        session, days=days, model=model, category=category, include_eval=include_eval
    )
    sample_list = await list_diagnostics(
        session,
        days=days,
        model=model,
        category=category,
        limit=12,
        offset=0,
        include_eval=include_eval,
    )
    # Hydrate up to 5 non-first-pass samples with compact repro excerpts
    sample_details: list[dict[str, Any]] = []
    if "samples" in slices:
        interesting = [
            it for it in sample_list["items"]
            if it["outcome"] in (SystemDiagnostic.OUTCOME_FAILED, SystemDiagnostic.OUTCOME_BANK_FALLBACK_PASS)
        ][:5]
        if not interesting:
            interesting = sample_list["items"][:3]
        for it in interesting:
            detail = await get_diagnostic_detail(session, it["id"], include_eval=include_eval)
            if detail:
                repro = detail.get("repro_payload") or {}
                compact_repro = {
                    "model_summary": (repro.get("input") or {}).get("model_summary") if isinstance(repro, dict) else None,
                    "validation_failures": [
                        v for v in (repro.get("validation") or [])
                        if isinstance(v, dict) and not v.get("passed")
                    ][:4] if isinstance(repro, dict) else [],
                    "bank_backfill": repro.get("bank_backfill") if isinstance(repro, dict) else None,
                    "error": repro.get("error") if isinstance(repro, dict) else None,
                }
                sample_details.append({
                    "id": detail["id"],
                    "created_at": detail["created_at"],
                    "category": detail["category"],
                    "outcome": detail["outcome"],
                    "error_code": detail["error_code"],
                    "model": detail["model"],
                    "prompt_bundle_version": detail["prompt_bundle_version"],
                    "duration_ms": detail["duration_ms"],
                    "ttft_ms": detail["ttft_ms"],
                    "user_action": detail["user_action"],
                    "summary": detail["summary"],
                    "attribution": detail["attribution"],
                    "repro_excerpt": compact_repro,
                })

    date_tag = datetime.now(timezone.utc).strftime("%Y%m%d")
    tpl = _TEMPLATE_META.get(template, _TEMPLATE_META["optimize_prompt"])

    bundle_obj: dict[str, Any] = {
        "schema": "interviewbuddy.dev_telemetry_bundle.v1",
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "window_days": days,
        "filters": {"model": model or "all", "category": category or "all"},
        "template": template,
        "redacted": True,
    }
    if "kpi" in slices:
        bundle_obj["performance_kpi"] = {
            "agent": ops_summary_data.get("agent"),
            "quality": ops_summary_data.get("quality"),
            "engine": ops_summary_data.get("engine"),
        }
    if "funnel" in slices:
        bundle_obj["exam_funnel"] = analytics["exam_funnel"]
    if "errors" in slices:
        bundle_obj["top_error_codes"] = analytics["top_error_codes"]
        bundle_obj["top_failing_fields"] = analytics["top_failing_fields"]
    if "repairs" in slices:
        bundle_obj["top_repairs_applied"] = analytics["top_repairs_applied"]
    if "models" in slices:
        bundle_obj["by_model"] = analytics["by_model"]
        bundle_obj["by_prompt_version"] = analytics["by_prompt_version"]
    if "billing" in slices:
        bundle_obj["billing_overruns"] = analytics["billing_overruns"]
    if "trajectory" in slices and isinstance(ops_summary_data, dict) and ops_summary_data.get("trajectory") is not None:
        bundle_obj["trajectory"] = ops_summary_data.get("trajectory")
    if "feedback" in slices and isinstance(ops_summary_data, dict) and ops_summary_data.get("feedback") is not None:
        bundle_obj["feedback"] = ops_summary_data.get("feedback")
    if "samples" in slices:
        bundle_obj["samples"] = sample_details
    bundle_obj["auto_insights"] = analytics["auto_insights"]

    safe_bundle = redact_sensitive_payload(bundle_obj)

    if fmt == "json":
        text = json.dumps(safe_bundle, ensure_ascii=False, indent=2)
        return text, "application/json; charset=utf-8", f"interviewbuddy-telemetry-{date_tag}.json"

    # Markdown Agent-Ready Prompt Pack
    lines: list[str] = [
        f"# InterviewBuddy 开发者遥测诊断导出包（{tpl['title']}）",
        "",
        f"> 导出时间：{safe_bundle['exported_at']} · 统计窗口：最近 {days} 天 · 脱敏状态：已脱敏（无 API Key / Token）",
        "",
        "## 给本地 Coding Agent 的任务指令",
        tpl["goal"],
        "",
        "### 关键源码定位",
        "- `server/app/domains/assessment/exams/` & `live_tasks/`（Live Exam Prompt 契约、前置规范化、严格校验、3 级无感题库补齐）",
        "- `server/app/domains/study/chat/` & `server/app/ai/harness/`（受限 ReAct 循环、混合意图路由、条件状态图与 OTel 轨迹）",
        "- `server/app/ai/rag/`（Hybrid RAG v2 父子切块、BM25 + HNSW + Rerank 与拒答门控）",
        "- `server/app/ai/llm/billing/ledger.py` & `prompts/registry.py`（模型计费、Prompt 版本指纹与 Hash）",
        "",
        "## 规则引擎自动诊断结论（Zero-LLM）",
    ]
    for ins in analytics["auto_insights"]:
        lines.append(f"- **[{ins['badge']}] {ins['headline']}**（{ins['impact']}）：{ins['detail']}")

    if "kpi" in slices:
        ag = (ops_summary_data.get("agent") or {}) if isinstance(ops_summary_data, dict) else {}
        lat = ag.get("latency_ms") or {}
        ttft = ag.get("ttft_ms") or {}
        tok = ag.get("tokens") or {}
        cache = ag.get("cache") or {}
        cache_pct = round(float(cache.get("hit_rate")) * 100.0, 1) if cache.get("hit_rate") is not None else None
        lines.extend([
            "",
            "## 核心性能指标（AgentMetric）",
            f"- 总调用数：{ag.get('calls', 0)} · 成功率：{ag.get('ok_rate')}%",
            f"- TTFT：P50={ttft.get('p50')}ms / P95={ttft.get('p95')}ms",
            f"- 总耗时：P50={lat.get('p50')}ms / P95={lat.get('p95')}ms / P99={lat.get('p99')}ms / Avg={lat.get('avg')}ms",
            f"- Token：total={tok.get('total', 0)}（prompt={tok.get('prompt', 0)}, completion={tok.get('completion', 0)}, cached={cache.get('cached_tokens', 0)}）",
            f"- Prefix KV-Cache：命中率={cache_pct}% · 节省=¥{cache.get('savings_cny', 0)}",
            f"- 费用（配置单价）：¥{ag.get('configured_cost_cny', 0)}（未定价调用：{ag.get('unknown_cost_calls', 0)}）",
        ])

    if "trajectory" in slices and isinstance(ops_summary_data, dict) and isinstance(ops_summary_data.get("trajectory"), dict):
        tr = ops_summary_data["trajectory"]
        react_tr = tr.get("react") or {}
        rag_tr = tr.get("rag") or {}
        hitl_tr = tr.get("hitl") or {}
        lines.extend([
            "",
            "## Agent 轨迹与工具效率（TraceSpan + HITL）",
            f"- ReAct：回合={react_tr.get('turns', 0)} · 平均轮数={react_tr.get('avg_rounds')} · 预算撞墙率={react_tr.get('budget_hit_rate')}% · 终止分布={react_tr.get('stop_reasons')}",
            f"- RAG：查询={rag_tr.get('calls', 0)} · 空召回率={rag_tr.get('empty_rate')}% · 拒答率={rag_tr.get('abstention_rate')}% · 改写率={rag_tr.get('rewrite_rate')}%",
            f"- 路由分布：{tr.get('router_tiers')} · 澄清率={tr.get('clarification_rate')}%",
            f"- 自愈重试（STATUS_HEALED）：{tr.get('self_heal_count', 0)} · 滚动压缩次数：{tr.get('compactions', 0)}",
            f"- HITL 提案：总={hitl_tr.get('total', 0)} · 批准率={hitl_tr.get('approval_rate')}% · 状态={hitl_tr.get('by_status')}",
        ])

    if "feedback" in slices and isinstance(ops_summary_data, dict) and isinstance(ops_summary_data.get("feedback"), dict):
        fb = ops_summary_data["feedback"]
        lines.extend([
            "",
            "## 用户显式与隐式反馈（Reward Signal）",
            f"- 显式反馈：赞={fb.get('up', 0)} · 踩={fb.get('down', 0)} · 好评率={fb.get('positive_rate')}% · 高频点踩原因={fb.get('top_reason_tags')}",
            f"- 隐式负反馈：{fb.get('implicit_negative')}",
        ])

    if "funnel" in slices:
        ef = analytics["exam_funnel"]
        bl = ef["bank_levels"]
        lines.extend([
            "",
            "## AI 实时出卷质量漏斗",
            f"- 总出卷任务：{ef['total']} · 首轮 AI 通过：{ef['ai_first_pass']}（{ef['first_pass_rate']}%）",
            f"- 自动补题通过：{ef['ai_repair_pass']} · 无感题库补齐：{ef['bank_fallback_pass']}（{ef['bank_fallback_rate']}%） · 最终失败：{ef['failed']}",
            f"- 题目来源：AI 产出 {ef['total_ai_questions']} 题 vs 题库无感补齐 {ef['total_bank_questions']} 题（L1={bl['L1']}, L2={bl['L2']}, L3={bl['L3']}）",
        ])

    if "errors" in slices:
        lines.extend(["", "## 高频报错与校验失败字段"])
        if analytics["top_error_codes"]:
            lines.append("**Top Error Codes:**")
            for ec in analytics["top_error_codes"][:8]:
                lines.append(f"- `{ec['code']}`: {ec['count']} 次（{ec['pct']}%）")
        if analytics["top_failing_fields"]:
            lines.append("**Top Failing Schema/Rubric Fields:**")
            for ff in analytics["top_failing_fields"][:8]:
                lines.append(f"- `{ff['field']}`: {ff['count']} 次（{ff['pct']}%）")

    if "repairs" in slices and analytics["top_repairs_applied"]:
        lines.extend(["", "## 前置规范化自动修复 Top 统计"])
        for rep in analytics["top_repairs_applied"][:8]:
            lines.append(f"- `{rep['repair']}`: {rep['count']} 次（{rep['pct']}%）")

    if "models" in slices and analytics["by_model"]:
        lines.extend([
            "",
            "## 分模型质量矩阵",
            "| Model | Total | AI首轮通过率 | 题库补齐率 | 失败 | Avg TTFT | Avg Latency | Top Error |",
            "|---|---:|---:|---:|---:|---:|---:|---|",
        ])
        for m in analytics["by_model"]:
            lines.append(
                f"| `{m['model']}` | {m['total']} | {m['first_pass_rate']}% | {m['bank_fallback_rate']}% "
                f"| {m['failed']} | {m['avg_ttft_ms']}ms | {m['avg_duration_ms']}ms | `{m['top_error_code'] or '-'}` |"
            )

    if "billing" in slices and analytics["billing_overruns"]["count"] > 0:
        bo = analytics["billing_overruns"]
        lines.extend([
            "",
            "## 计费超额记录（billing_overrun）",
            f"- 次数：{bo['count']} · 累计超额：¥{bo['total_overrun_cny']} · 单次最大超额：¥{bo['max_overrun_cny']}",
        ])

    if "samples" in slices and sample_details:
        lines.extend(["", "## 代表性失败 / 补齐复现样本（脱敏）"])
        for sp in sample_details:
            lines.extend([
                f"### Diagnostic #{sp['id']} · `{sp['error_code'] or sp['outcome']}` ({sp['model'] or 'unknown'})",
                f"- 时间：{sp['created_at']} · 分类：{sp['category']} · 结果：{sp['outcome']} · 用户处置：{sp['user_action'] or 'active'}",
                f"- 规则初诊：{sp['attribution']['headline']}",
                "```json",
                json.dumps(sp["repro_excerpt"], ensure_ascii=False, indent=2),
                "```",
            ])

    md_text = redact_sensitive_text("\n".join(lines) + "\n")
    return md_text, "text/markdown; charset=utf-8", f"interviewbuddy-agent-brief-{date_tag}.md"


async def export_single_diagnostic(
    session: AsyncSession,
    diag_id: int,
    *,
    fmt: str = "markdown",
    layers: str | None = None,
    include_similar: bool = True,
    include_prompt: bool = True,
    include_eval: bool = False,
) -> tuple[str, str, str] | None:
    """Export one diagnostic record as Agent-Ready Markdown, redacted JSON, or a runnable pytest scaffold."""
    detail = await get_diagnostic_detail(session, diag_id, include_eval=include_eval)
    if detail is None:
        return None

    selected_layers = (
        {s.strip().lower() for s in layers.split(",") if s.strip().lower() in _VALID_LAYERS}
        if layers
        else set(_VALID_LAYERS)
    )
    if not selected_layers:
        selected_layers = set(_VALID_LAYERS)

    repro = detail.get("repro_payload") if isinstance(detail.get("repro_payload"), dict) else {}
    filtered_repro: dict[str, Any] = {}
    if "input" in selected_layers and "input" in repro:
        filtered_repro["input"] = repro["input"]
    if "raw_output" in selected_layers and "llm_rounds" in repro:
        filtered_repro["llm_rounds"] = repro["llm_rounds"]
    if "validation" in selected_layers:
        if "validation" in repro:
            filtered_repro["validation"] = repro["validation"]
        if "bank_backfill" in repro:
            filtered_repro["bank_backfill"] = repro["bank_backfill"]
    if "context" in selected_layers:
        for k in ("stages", "thinking_log", "error", "client_error"):
            if k in repro:
                filtered_repro[k] = repro[k]
        # Preserve any non-exam repro fields (e.g. billing_overrun / api_error payload)
        for k, v in repro.items():
            if k not in ("input", "llm_rounds", "validation", "bank_backfill", "stages", "thinking_log", "error", "client_error"):
                filtered_repro[k] = v

    if fmt == "json":
        obj = {
            "schema": "interviewbuddy.dev_diagnostic_repro.v1",
            "id": detail["id"],
            "created_at": detail["created_at"],
            "category": detail["category"],
            "outcome": detail["outcome"],
            "error_code": detail["error_code"],
            "provider": detail["provider"],
            "model": detail["model"],
            "prompt_bundle_version": detail["prompt_bundle_version"],
            "duration_ms": detail["duration_ms"],
            "ttft_ms": detail["ttft_ms"],
            "user_action": detail["user_action"],
            "similar_count_14d": detail["similar_count_14d"] if include_similar else None,
            "attribution": detail["attribution"],
            "summary": detail["summary"],
            "layers": sorted(selected_layers),
            "repro_payload": filtered_repro,
        }
        text = json.dumps(redact_sensitive_payload(obj), ensure_ascii=False, indent=2)
        return text, "application/json; charset=utf-8", f"diag-{diag_id}-repro.json"

    if fmt == "pytest":
        failed_items = [
            v.get("raw_item")
            for v in (repro.get("validation") or [])
            if isinstance(v, dict) and not v.get("passed") and isinstance(v.get("raw_item"), dict)
        ]
        sample_item = failed_items[0] if failed_items else {"format": "single_choice", "title": "TODO: paste raw item"}
        py_src = (
            f'"""Auto-exported regression test from InterviewBuddy Diagnostic #{diag_id} ({detail.get("error_code") or detail.get("outcome")})."""\n'
            "from types import SimpleNamespace\n\n"
            "from app.domains.assessment.exams import (\n"
            "    InterviewExamConfig,\n"
            "    normalize_live_question_item,\n"
            "    validate_and_build_live_question_detailed,\n"
            ")\n\n\n"
            f"def test_regression_diag_{diag_id}():\n"
            f"    raw_item = {json.dumps(redact_sensitive_payload(sample_item), ensure_ascii=False, indent=4)}\n"
            "    cfg = InterviewExamConfig(\n"
            '        mode="practice",\n'
            '        source="ai_live",\n'
            f'        topic={json.dumps((detail.get("summary") or {}).get("topic") or "AI Engineering", ensure_ascii=False)},\n'
            '        question_types=["single_choice", "multi_choice", "fill_blank", "spot_bug", "open", "code"],\n'
            "        difficulty=3,\n"
            "    )\n"
            '    skill = SimpleNamespace(id=1, key="ai-eng", name="AI Engineering")\n'
            "    normalized, repairs = normalize_live_question_item(raw_item)\n"
            "    outcome = validate_and_build_live_question_detailed(\n"
            "        raw_item,\n"
            "        live_generation=True,\n"
            "        workspace_id=1,\n"
            "        skill=skill,\n"
            "        config=cfg,\n"
            f'        model_name={json.dumps(detail.get("model") or "unknown")},\n'
            "    )\n"
            "    # Inspect repairs and adjust assertion according to expected fix (accept or reject)\n"
            "    assert normalized is not None\n"
            "    assert outcome.error_message is None, f'Validation failed: {outcome.error_message} (repairs={repairs})'\n"
        )
        return redact_sensitive_text(py_src), "text/x-python; charset=utf-8", f"test_diag_{diag_id}_repro.py"

    # Default: Markdown single-incident repro prompt pack
    attr = detail["attribution"]
    lines = [
        f"# InterviewBuddy 单条故障 4 层复现包 · Diagnostic #{detail['id']}",
        "",
        f"- **错误码 / 结果**：`{detail['error_code'] or detail['outcome']}`（category=`{detail['category']}` / severity=`{detail['severity']}`）",
        f"- **时间**：{detail['created_at']} · **模型**：`{detail['provider'] or '-'}` / `{detail['model'] or '-'}`",
        f"- **Prompt 版本**：`{detail['prompt_bundle_version'] or '-'}` · **耗时 / TTFT**：{detail['duration_ms']}ms / {detail['ttft_ms']}ms",
        f"- **用户侧处置**：`{detail['user_action'] or 'active'}`（后台完整留存）",
    ]
    if include_similar:
        lines.append(f"- **近 14 天同类频次**：{detail['similar_count_14d']} 次")
    lines.extend([
        "",
        "## 规则引擎初诊（Zero-LLM）",
        f"- **结论**：{attr['headline']}",
        f"- **根因分析**：{attr['cause']}",
        f"- **建议方向**：{attr['suggestion']}",
        "- **关联源码**：" + ", ".join(f"`{f}`" for f in attr.get("related_files") or []),
    ])
    if include_prompt:
        lines.extend([
            "",
            "## 给本地 Coding Agent 的指令",
            "请基于以下脱敏 4 层复现数据，分析问题触发链，判断应该通过优化 Prompt、扩展前置无损规范化，还是修复服务端逻辑解决，并直接给出最小 Patch 与 pytest 回归测试。",
        ])
    lines.extend([
        "",
        "## 摘要（Summary）",
        "```json",
        json.dumps(detail["summary"], ensure_ascii=False, indent=2),
        "```",
        "",
        f"## 复现载荷（已选层级：{', '.join(sorted(selected_layers))}）",
        "```json",
        json.dumps(filtered_repro, ensure_ascii=False, indent=2),
        "```",
    ])
    md_text = redact_sensitive_text("\n".join(lines) + "\n")
    return md_text, "text/markdown; charset=utf-8", f"diag-{diag_id}-agent-repro.md"
