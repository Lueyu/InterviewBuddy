"""开发遥测常量、时间窗口工具与单条诊断记录代码归因器。"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from app.models.system_diagnostic import SystemDiagnostic

_VALID_INCLUDE_SLICES = frozenset({
    "kpi", "funnel", "errors", "repairs", "models", "billing", "samples", "trajectory", "feedback",
})
_VALID_LAYERS = frozenset({"input", "raw_output", "validation", "context"})

_TEMPLATE_META: dict[str, dict[str, str]] = {
    "optimize_prompt": {
        "title": "Prompt 与 Schema 校验优化任务",
        "goal": (
            "请基于以下生产环境脱敏遥测与失败样本，分析导致 live_exam 首轮通过率下降或触发题库补齐的根因，"
            "并给出最小可验证的 Prompt 契约、前置规范化规则或分批参数改动方案（附 pytest 回归用例）。"
        ),
    },
    "fix_bug": {
        "title": "线上报错根因定位与修复任务",
        "goal": (
            "请结合以下报错分布、高频失败字段与 4 层复现快照，定位后端或模型适配层代码缺陷，"
            "说明触发链路并给出可直接落地的修复 Patch 与单元测试。"
        ),
    },
    "perf_review": {
        "title": "TTFT / P95 延迟与模型路由性能调优任务",
        "goal": (
            "请结合以下分模型 TTFT P50/P95、总耗时分布、截断率与重试轮次，识别主要延迟瓶颈，"
            "提出分批大小、output_limit、超时预算或模型路由优化建议。"
        ),
    },
    "billing_audit": {
        "title": "模型计费超额与 Token-Only 兜底审计任务",
        "goal": (
            "请结合以下 billing_overrun 记录与未定价模型 token_only 降级统计，检查预留估算系数、"
            "价格表覆盖缺口与日预算控制是否合理，给出精确调整建议。"
        ),
    },
}


def _window_start(days: int) -> datetime:
    return datetime.now(timezone.utc) - timedelta(days=days)


def _iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.isoformat()


def _rate(part: int, total: int) -> float | None:
    if total <= 0:
        return None
    return round(100.0 * part / total, 1)


def _estimate_tokens(text: str) -> int:
    """Fast deterministic token estimate for export preview."""
    if not text:
        return 0
    return max(1, len(text) // 3)


def _related_files_for_diagnostic(diag: SystemDiagnostic) -> list[str]:
    cat = diag.category or ""
    code = (diag.error_code or "").upper()
    summary = diag.summary or {}
    fields = [str(f) for f in (summary.get("failing_fields") or [])]

    files: list[str] = []
    if cat == SystemDiagnostic.CATEGORY_EXAM_GENERATION or "LIVE" in code:
        files.extend([
            "server/app/domains/assessment/exams/normalizer.py",
            "server/app/domains/assessment/exams/validator.py",
            "server/app/domains/assessment/live_tasks/runner.py",
        ])
        if any("blank" in f or "rubric" in f or "options" in f for f in fields):
            files.append("server/app/ai/llm/prompts/registry.py")
    elif cat == SystemDiagnostic.CATEGORY_STUDY_CHAT:
        files.extend([
            "server/app/ai/harness/loop/turn_runner.py",
            "server/app/ai/harness/loop/react.py",
            "server/app/ai/harness/loop/stream_runner.py",
        ])
    elif cat == SystemDiagnostic.CATEGORY_RAG_MISS:
        files.extend([
            "server/app/ai/rag/knowledge_v2.py",
            "server/app/ai/rag/pipeline.py",
            "server/app/ai/rag/query_rewriter.py",
        ])
    elif cat == SystemDiagnostic.CATEGORY_ROUTING_LOW_CONF:
        files.extend([
            "server/app/ai/harness/routing/router.py",
            "server/app/ai/harness/routing/intent_routing_v1.json",
        ])
    elif cat == SystemDiagnostic.CATEGORY_EXAM_SCORING:
        files.extend([
            "server/app/domains/assessment/worker/executor.py",
            "server/app/domains/assessment/grading/scorer.py",
            "server/app/ai/eval/rubric_judge.py",
        ])
    elif cat == SystemDiagnostic.CATEGORY_ONLINE_EVAL:
        files.extend([
            "server/app/ai/rsi/online_judge.py",
            "server/app/ai/harness/context/assembler.py",
        ])
    elif cat == SystemDiagnostic.CATEGORY_BILLING_OVERRUN or "BILLING" in code or "BUDGET" in code:
        files.append("server/app/ai/llm/billing/ledger.py")
    elif "LLM" in code:
        files.extend([
            "server/app/ai/llm/adapter/client.py",
            "server/app/ai/llm/dialect.py",
            "server/app/ai/llm/structured_output.py",
        ])
    else:
        files.extend([
            "server/app/platform/errors/http.py",
            "server/app/domains/assessment/live_tasks/runner.py",
        ])
    # Deduplicate preserving order
    return list(dict.fromkeys(files))


def _attribute_diagnostic(diag: SystemDiagnostic) -> dict[str, Any]:
    """Zero-LLM deterministic rule attribution for a single diagnostic incident."""
    summary = diag.summary or {}
    repro = diag.repro_payload or {}
    code = (diag.error_code or "").upper()
    finish_reasons = [str(x).lower() for x in (summary.get("finish_reasons") or [])]
    failing_fields = [str(x) for x in (summary.get("failing_fields") or [])]
    repairs = [str(x) for x in (summary.get("repairs_applied") or [])]
    llm_rounds = repro.get("llm_rounds") if isinstance(repro, dict) else []
    if not isinstance(llm_rounds, list):
        llm_rounds = []

    has_length_truncation = (
        any(r in ("length", "max_tokens", "output_truncated") for r in finish_reasons)
        or any(str(r.get("finish_reason") or "").lower() == "length" for r in llm_rounds if isinstance(r, dict))
    )

    if diag.category == SystemDiagnostic.CATEGORY_STUDY_CHAT:
        stop_reason = summary.get("stop_reason")
        if code.startswith("USER_FEEDBACK_"):
            return {
                "rule_id": "study_chat_user_negative_feedback",
                "severity": "warning",
                "headline": f"用户对 AI 教练回复点踩（{code}）",
                "cause": f"用户主动标记回复存在质量问题（reason_tag={summary.get('reason_tag') or 'unspecified'}）。",
                "suggestion": "结合 4 层上下文与检索来源提取为离线 RSI 回归用例，检查 Prompt 约束或 RAG 召回质量。",
                "related_files": _related_files_for_diagnostic(diag),
            }
        if stop_reason and stop_reason != "completed":
            return {
                "rule_id": "study_chat_react_budget_hit",
                "severity": "warning",
                "headline": f"ReAct 工具循环触发硬预算上限（stop_reason={stop_reason}）",
                "cause": f"本轮消耗 {summary.get('rounds_used', '?')} 轮 / {summary.get('tool_calls_executed', '?')} 次工具调用，未能自然收束。",
                "suggestion": "检查工具描述是否存在歧义导致重复调用，或通过 Tier 1 灰度微调 ReAct 轮数与输出截断预算。",
                "related_files": _related_files_for_diagnostic(diag),
            }

    if diag.category == SystemDiagnostic.CATEGORY_RAG_MISS:
        return {
            "rule_id": "rag_abstention_or_empty_recall",
            "severity": "warning",
            "headline": f"混合检索零命中或触发拒答门控（top_ce={summary.get('top_ce_score')}）",
            "cause": f"BM25={summary.get('bm25_candidates', 0)} / Dense={summary.get('dense_candidates', 0)} / Rerank通过={summary.get('rerank_passed', 0)}。",
            "suggestion": "检查查询改写、切块覆盖与 MIN_CE_ANSWERABLE_SCORE 阈值，并将该查询沉淀进 RAG 回归集。",
            "related_files": _related_files_for_diagnostic(diag),
        }

    if diag.category == SystemDiagnostic.CATEGORY_ROUTING_LOW_CONF:
        return {
            "rule_id": "routing_low_confidence_clarification",
            "severity": "warning",
            "headline": f"意图路由落入低置信澄清门控（confidence={summary.get('confidence')}）",
            "cause": f"来源={summary.get('source', 'unknown')}，候选意图存在竞争或置信度不足。",
            "suggestion": "将该口语表达加入路由评测集并补充确定性规则或优化 Flash 路由 Prompt 边界说明。",
            "related_files": _related_files_for_diagnostic(diag),
        }

    if diag.category == SystemDiagnostic.CATEGORY_EXAM_SCORING:
        return {
            "rule_id": "exam_scoring_pipeline_failure",
            "severity": "critical",
            "headline": f"评分流水线异常终止（{diag.error_code or diag.outcome}）",
            "cause": f"共 {summary.get('failed_step_count', '?')} 道题评分步骤失败或需人工复核。",
            "suggestion": "展开 validation 明细检查 JSON/引用校验失败原因，必要时收紧 Rubric Judge Prompt。",
            "related_files": _related_files_for_diagnostic(diag),
        }

    if diag.category == SystemDiagnostic.CATEGORY_BILLING_OVERRUN:
        overrun = summary.get("overrun_cny")
        return {
            "rule_id": "billing_overrun_settlement",
            "severity": "warning",
            "headline": f"实际费用超出预留额度（差额 ¥{overrun if overrun is not None else '?'}）",
            "cause": "流式响应实际消耗 token（含思考 token）高于保守预留估算，已如实结算并放行后续调用。",
            "suggestion": "如频繁出现，可适当调高对应模型的保守预留系数或区分 thinking 模型的预留上限。",
            "related_files": _related_files_for_diagnostic(diag),
        }

    if has_length_truncation:
        return {
            "rule_id": "output_truncated_length",
            "severity": "critical",
            "headline": "模型输出因 max_tokens / length 被截断，导致尾部 JSON 不完整",
            "cause": "reasoning/thinking 模型在思考阶段消耗了大量输出 token，留给 JSON 题目的预算不足。",
            "suggestion": "增大 batch output_limit 上限（如 12000+）或降低 BATCH_SIZE（如 3~4 题/批）。",
            "related_files": _related_files_for_diagnostic(diag),
        }

    if code in ("LLM_AUTH_INVALID", "LLM_INSUFFICIENT_BALANCE", "LLM_MODEL_NOT_FOUND"):
        return {
            "rule_id": "upstream_account_or_model_config",
            "severity": "critical",
            "headline": f"上游模型凭据或配置错误（{code}）",
            "cause": "上游网关拒绝鉴权、余额不足或模型名称不可用；系统已按策略拦截，未静默降级题库。",
            "suggestion": "在「设置 → 模型」中核对 API Key、Base URL 与模型名称。",
            "related_files": ["server/app/services/llm.py", "server/app/api/v1/settings.py"],
        }

    if any("placeholder_mismatch" in f for f in failing_fields):
        return {
            "rule_id": "fill_blank_placeholder_mismatch",
            "severity": "warning",
            "headline": "填空题占位符 {{blank_i}} 与 blanks 数组长度/序号不匹配",
            "cause": "模型在题干中遗漏占位符或使用了非连续编号，前置规范化无法无损对齐。",
            "suggestion": "在 LIVE_EXAM_FORMAT_EXAMPLES['fill_blank'] 强化 {{blank_0}}..{{blank_n-1}} 对齐示例，或增强前置检测。",
            "related_files": _related_files_for_diagnostic(diag),
        }

    if any("rubric_points" in f for f in failing_fields):
        return {
            "rule_id": "missing_or_invalid_rubric",
            "severity": "warning",
            "headline": "开放题/编码题缺少结构化 rubric_points 评分要点",
            "cause": "模型省略了 rubric_points 或未输出必填 title 字段，为保证评分质量已被严格校验拦截。",
            "suggestion": "强化 live-exam-prompts-v5 中 open/code 题型对 rubric_points 的必选约束与字段示例。",
            "related_files": _related_files_for_diagnostic(diag),
        }

    if any("options" in f or "answer_index" in f for f in failing_fields):
        return {
            "rule_id": "choice_options_or_answer_invalid",
            "severity": "warning",
            "headline": "选择题选项数量不足或答案索引越界",
            "cause": "模型生成的 options 少于 2 项或 answer_index 超出选项范围，被严格校验拦截。",
            "suggestion": "检查该模型是否支持 json_schema strict；否则在修复轮次反馈具体越界详情。",
            "related_files": _related_files_for_diagnostic(diag),
        }

    if diag.outcome == SystemDiagnostic.OUTCOME_BANK_FALLBACK_PASS:
        levels = summary.get("bank_fill_levels") or {}
        return {
            "rule_id": "seamless_bank_backfill_triggered",
            "severity": "warning",
            "headline": f"AI 出题未满额，已无感从审核题库补齐 {summary.get('bank_filled_count', 0)} 题",
            "cause": f"补齐层级分布：L1={levels.get('L1', 0)} / L2={levels.get('L2', 0)} / L3={levels.get('L3', 0)}；用户侧无感成功。",
            "suggestion": "展开 Layer 2 原始输出与 Layer 3 校验明细，检查被拒题目的共性字段错误以提升 AI 首轮通过率。",
            "related_files": _related_files_for_diagnostic(diag),
        }

    if repairs and diag.outcome in (SystemDiagnostic.OUTCOME_AI_FIRST_PASS, SystemDiagnostic.OUTCOME_AI_REPAIRED_PASS):
        return {
            "rule_id": "normalizer_repaired_pass",
            "severity": "healthy",
            "headline": f"前置规范化自动修复了 {len(repairs)} 处格式偏差并成功通过校验",
            "cause": f"触发修复规则：{', '.join(dict.fromkeys(repairs[:5]))}。",
            "suggestion": "无需立即改动代码；如某项别名修复占比过高，可在下一版 Prompt 中进一步收紧措辞。",
            "related_files": _related_files_for_diagnostic(diag),
        }

    return {
        "rule_id": "general_diagnostic",
        "severity": "warning" if diag.outcome == SystemDiagnostic.OUTCOME_FAILED else "healthy",
        "headline": f"{diag.category} · {diag.error_code or diag.outcome}",
        "cause": "已完整留存 4 层脱敏复现上下文，可导出给本地 Coding Agent 做进一步根因排查。",
        "suggestion": "勾选下方复现层并点击「复制为 Agent Prompt」，直接粘贴到本地代码 Agent 分析。",
        "related_files": _related_files_for_diagnostic(diag),
    }

