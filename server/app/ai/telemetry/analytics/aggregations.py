"""开发遥测零 LLM 确定性聚合看板、漏斗、错误分布与自动洞察（`/dev/telemetry`）。"""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from app.ai.telemetry.analytics.attribution import (
    _iso,
    _rate,
    _window_start,
)
from app.models.system_diagnostic import SystemDiagnostic


async def build_diagnostics_analytics(
    session: AsyncSession,
    *,
    days: int = 14,
    model: str | None = None,
    category: str | None = None,
    include_eval: bool = False,
) -> dict[str, Any]:
    """Compute funnel, top failing fields/repairs, model matrix, billing overruns & Zero-LLM auto insights."""
    cutoff = _window_start(days)
    stmt = (
        select(SystemDiagnostic)
        .options(defer(SystemDiagnostic.repro_payload))
        .where(SystemDiagnostic.created_at >= cutoff)
    )
    if not include_eval:
        stmt = stmt.where(SystemDiagnostic.is_eval.is_(False))
    if model and model.strip() and model.strip().lower() != "all":
        stmt = stmt.where(SystemDiagnostic.model == model.strip())
    if category and category.strip() and category.strip().lower() != "all":
        stmt = stmt.where(SystemDiagnostic.category == category.strip())
    stmt = stmt.order_by(SystemDiagnostic.created_at.desc()).limit(5000)
    rows = list((await session.scalars(stmt)).all())

    exam_rows = [r for r in rows if r.category == SystemDiagnostic.CATEGORY_EXAM_GENERATION]
    billing_rows = [r for r in rows if r.category == SystemDiagnostic.CATEGORY_BILLING_OVERRUN]

    # Exam quality funnel
    first_pass = sum(1 for r in exam_rows if r.outcome == SystemDiagnostic.OUTCOME_AI_FIRST_PASS)
    repair_pass = sum(
        1 for r in exam_rows if r.outcome in (SystemDiagnostic.OUTCOME_AI_REPAIRED_PASS, "ai_repair_pass")
    )
    bank_pass = sum(1 for r in exam_rows if r.outcome == SystemDiagnostic.OUTCOME_BANK_FALLBACK_PASS)
    exam_failed = sum(1 for r in exam_rows if r.outcome == SystemDiagnostic.OUTCOME_FAILED)
    exam_total = len(exam_rows)

    total_ai_q = 0
    total_bank_q = 0
    bank_levels = {"L1": 0, "L2": 0, "L3": 0}
    daily_buckets: dict[str, dict[str, int]] = defaultdict(
        lambda: {"ai_first_pass": 0, "ai_repair_pass": 0, "bank_fallback_pass": 0, "failed": 0, "total": 0}
    )

    error_code_counter: Counter[str] = Counter()
    error_code_latest: dict[str, str] = {}
    failing_field_counter: Counter[str] = Counter()
    repair_counter: Counter[str] = Counter()
    finish_reason_counter: Counter[str] = Counter()
    user_action_counter: Counter[str] = Counter()
    category_counter: Counter[str] = Counter()

    by_model_map: dict[str, dict[str, Any]] = defaultdict(
        lambda: {
            "total": 0,
            "exam_total": 0,
            "ai_first_pass": 0,
            "ai_repair_pass": 0,
            "bank_fallback_pass": 0,
            "failed": 0,
            "dur_sum": 0,
            "dur_n": 0,
            "ttft_sum": 0,
            "ttft_n": 0,
            "errors": Counter(),
        }
    )
    by_prompt_map: dict[str, dict[str, int]] = defaultdict(
        lambda: {"total": 0, "ai_first_pass": 0, "ai_repair_pass": 0, "bank_fallback_pass": 0, "failed": 0}
    )

    for r in rows:
        category_counter[r.category] += 1
        user_action_counter[r.user_action or "active"] += 1
        summary = r.summary if isinstance(r.summary, dict) else {}

        if r.error_code:
            occ = max(1, int(summary.get("occurrence_count") or 1))
            error_code_counter[r.error_code] += occ
            iso_ts = _iso(r.created_at) or ""
            if r.error_code not in error_code_latest or iso_ts > error_code_latest[r.error_code]:
                error_code_latest[r.error_code] = iso_ts

        for f in summary.get("failing_fields") or []:
            if isinstance(f, str) and f.strip():
                failing_field_counter[f.strip()] += 1
        for rep in summary.get("repairs_applied") or []:
            if isinstance(rep, str) and rep.strip():
                repair_counter[rep.strip()] += 1
        for fr in summary.get("finish_reasons") or []:
            if isinstance(fr, str) and fr.strip():
                finish_reason_counter[fr.strip().lower()] += 1

        m_key = r.model or "unknown"
        mb = by_model_map[m_key]
        mb["total"] += 1
        if r.duration_ms is not None:
            mb["dur_sum"] += int(r.duration_ms)
            mb["dur_n"] += 1
        if r.ttft_ms is not None:
            mb["ttft_sum"] += int(r.ttft_ms)
            mb["ttft_n"] += 1
        if r.error_code:
            mb["errors"][r.error_code] += 1

        if r.category == SystemDiagnostic.CATEGORY_EXAM_GENERATION:
            mb["exam_total"] += 1
            norm_out = "ai_repair_pass" if r.outcome == SystemDiagnostic.OUTCOME_AI_REPAIRED_PASS else r.outcome
            if norm_out == SystemDiagnostic.OUTCOME_AI_FIRST_PASS:
                mb["ai_first_pass"] += 1
            elif norm_out == "ai_repair_pass":
                mb["ai_repair_pass"] += 1
            elif norm_out == SystemDiagnostic.OUTCOME_BANK_FALLBACK_PASS:
                mb["bank_fallback_pass"] += 1
            elif norm_out == SystemDiagnostic.OUTCOME_FAILED:
                mb["failed"] += 1

            total_ai_q += int(summary.get("ai_total_count") or 0)
            total_bank_q += int(summary.get("bank_filled_count") or 0)
            lv = summary.get("bank_fill_levels") if isinstance(summary.get("bank_fill_levels"), dict) else {}
            for k in ("L1", "L2", "L3"):
                bank_levels[k] += int(lv.get(k) or 0)

            day_key = (_iso(r.created_at) or "")[:10]
            if day_key:
                db = daily_buckets[day_key]
                db["total"] += 1
                if norm_out in db:
                    db[norm_out] += 1

            pv = r.prompt_bundle_version or "unversioned"
            pb = by_prompt_map[pv]
            pb["total"] += 1
            if norm_out in pb:
                pb[norm_out] += 1
        elif r.outcome == SystemDiagnostic.OUTCOME_FAILED:
            mb["failed"] += 1

    total_errors_n = sum(error_code_counter.values())
    total_fields_n = sum(failing_field_counter.values())
    total_repairs_n = sum(repair_counter.values())

    top_error_codes = [
        {
            "code": code,
            "count": int(cnt),
            "pct": _rate(cnt, total_errors_n),
            "latest_at": error_code_latest.get(code),
        }
        for code, cnt in error_code_counter.most_common(12)
    ]
    top_failing_fields = [
        {"field": field, "count": int(cnt), "pct": _rate(cnt, total_fields_n)}
        for field, cnt in failing_field_counter.most_common(12)
    ]
    top_repairs_applied = [
        {"repair": rep, "count": int(cnt), "pct": _rate(cnt, total_repairs_n)}
        for rep, cnt in repair_counter.most_common(12)
    ]

    by_model = []
    for m_name, b in sorted(by_model_map.items(), key=lambda kv: -kv[1]["total"])[:12]:
        ex_t = b["exam_total"]
        top_err = b["errors"].most_common(1)[0][0] if b["errors"] else None
        by_model.append({
            "model": m_name,
            "total": b["total"],
            "exam_total": ex_t,
            "ai_first_pass": b["ai_first_pass"],
            "ai_repair_pass": b["ai_repair_pass"],
            "bank_fallback_pass": b["bank_fallback_pass"],
            "failed": b["failed"],
            "first_pass_rate": _rate(b["ai_first_pass"], ex_t),
            "bank_fallback_rate": _rate(b["bank_fallback_pass"], ex_t),
            "avg_duration_ms": int(b["dur_sum"] / b["dur_n"]) if b["dur_n"] else None,
            "avg_ttft_ms": int(b["ttft_sum"] / b["ttft_n"]) if b["ttft_n"] else None,
            "top_error_code": top_err,
        })

    by_prompt_version = [
        {
            "prompt_bundle_version": pv,
            "total": b["total"],
            "ai_first_pass": b["ai_first_pass"],
            "ai_repair_pass": b["ai_repair_pass"],
            "bank_fallback_pass": b["bank_fallback_pass"],
            "failed": b["failed"],
            "first_pass_rate": _rate(b["ai_first_pass"], b["total"]),
            "bank_fallback_rate": _rate(b["bank_fallback_pass"], b["total"]),
        }
        for pv, b in sorted(by_prompt_map.items(), key=lambda kv: -kv[1]["total"])[:10]
    ]

    overrun_amounts = [
        float((r.summary or {}).get("overrun_cny") or 0.0)
        for r in billing_rows
        if isinstance(r.summary, dict)
    ]
    billing_overruns = {
        "count": len(billing_rows),
        "total_overrun_cny": round(sum(overrun_amounts), 6),
        "max_overrun_cny": round(max(overrun_amounts), 6) if overrun_amounts else 0.0,
        "recent": [
            {
                "id": r.id,
                "created_at": _iso(r.created_at),
                "model": r.model,
                "provider": r.provider,
                "overrun_cny": (r.summary or {}).get("overrun_cny"),
                "reserved_cny": (r.summary or {}).get("reserved_cny"),
                "actual_cny": (r.summary or {}).get("actual_cny"),
            }
            for r in billing_rows[:8]
        ],
    }

    exam_funnel = {
        "total": exam_total,
        "ai_first_pass": first_pass,
        "ai_repair_pass": repair_pass,
        "bank_fallback_pass": bank_pass,
        "failed": exam_failed,
        "first_pass_rate": _rate(first_pass, exam_total),
        "effective_success_rate": _rate(first_pass + repair_pass + bank_pass, exam_total),
        "bank_fallback_rate": _rate(bank_pass, exam_total),
        "total_ai_questions": total_ai_q,
        "total_bank_questions": total_bank_q,
        "bank_levels": bank_levels,
        "daily_trend": [
            {"date": day, **vals}
            for day, vals in sorted(daily_buckets.items())
        ],
    }

    # Zero-LLM deterministic auto-insights
    auto_insights: list[dict[str, Any]] = []
    length_trunc_n = finish_reason_counter.get("length", 0) + finish_reason_counter.get("max_tokens", 0)
    if length_trunc_n > 0:
        auto_insights.append({
            "id": "truncation_detected",
            "severity": "critical",
            "badge": "CRITICAL",
            "impact": f"{length_trunc_n} 次截断",
            "headline": "检测到模型输出被 length / max_tokens 截断",
            "detail": (
                f"近 {days} 天有 {length_trunc_n} 次出题轮次因输出长度上限截断，易引发 JSON 尾部缺失与校验失败。"
                "建议提高 output_limit 上限或进一步缩小单批题量。"
            ),
            "evidence_tag": f"finish_reason=length ({length_trunc_n})",
            "filter_hint": {"category": "exam_generation"},
            "related_files": ["server/app/domains/assessment/jobs.py"],
        })

    if top_failing_fields:
        top_f = top_failing_fields[0]
        if top_f["count"] >= 2 or (exam_total > 0 and (exam_failed + bank_pass) > 0):
            auto_insights.append({
                "id": "top_failing_field",
                "severity": "critical" if top_f["count"] >= 5 else "warning",
                "badge": "CRITICAL" if top_f["count"] >= 5 else "WARNING",
                "impact": f"占失败字段 {top_f['pct'] or 0}%",
                "headline": f"高频校验失败字段：{top_f['field']}（{top_f['count']} 次）",
                "detail": (
                    "导出相关样本给本地 Coding Agent，可直接针对该字段补充 Prompt 示例或无损前置规范化映射。"
                ),
                "evidence_tag": f"{top_f['field']} × {top_f['count']}",
                "filter_hint": {"category": "exam_generation", "search": top_f["field"].split(":")[0]},
                "related_files": [
                    "server/app/domains/assessment/exams/generator.py",
                    "server/app/ai/prompts/registry.py",
                ],
            })

    if exam_total > 0 and (exam_funnel["bank_fallback_rate"] or 0) >= 15.0:
        auto_insights.append({
            "id": "bank_fallback_rate_elevated",
            "severity": "warning",
            "badge": "WARNING",
            "impact": f"补齐率 {exam_funnel['bank_fallback_rate']}%",
            "headline": f"无感题库补齐触发偏高（{bank_pass}/{exam_total} 次试卷）",
            "detail": (
                f"虽已无感保障用户成功开考（L1={bank_levels['L1']} / L2={bank_levels['L2']} / L3={bank_levels['L3']}），"
                "但说明上游 AI 出题仍存在较多校验拒收，建议排查具体失败样本。"
            ),
            "evidence_tag": f"bank_fallback_pass={bank_pass}",
            "filter_hint": {"category": "exam_generation", "outcome": "bank_fallback_pass"},
            "related_files": ["server/app/domains/assessment/exams/generator.py", "server/app/domains/assessment/jobs.py"],
        })

    if billing_overruns["count"] > 0:
        auto_insights.append({
            "id": "billing_overrun_observed",
            "severity": "warning",
            "badge": "WARNING",
            "impact": f"{billing_overruns['count']} 次 · ¥{billing_overruns['total_overrun_cny']:.4f}",
            "headline": f"记录到 {billing_overruns['count']} 次实际费用超出预留估算",
            "detail": (
                "已移除全站熔断并如实结算，未中断用户体验。建议导出计费审计包，复核高频超额模型的预留估算系数。"
            ),
            "evidence_tag": f"billing_overrun × {billing_overruns['count']}",
            "filter_hint": {"category": "billing_overrun"},
            "related_files": ["server/app/ai/llm/billing/ledger.py"],
        })

    if top_repairs_applied:
        top_r = top_repairs_applied[0]
        auto_insights.append({
            "id": "normalizer_rescues",
            "severity": "healthy",
            "badge": "HEALTHY",
            "impact": f"自动修复 {total_repairs_n} 处",
            "headline": f"前置规范化已无损拦截 {total_repairs_n} 处无害格式漂移",
            "detail": (
                f"最常见自动修复为 `{top_r['repair']}`（{top_r['count']} 次），有效避免了不必要的整轮重试。"
            ),
            "evidence_tag": f"{top_r['repair']} × {top_r['count']}",
            "filter_hint": {"category": "exam_generation"},
            "related_files": ["server/app/domains/assessment/exams/generator.py"],
        })

    if not any(i["severity"] in ("critical", "warning") for i in auto_insights):
        auto_insights.insert(0, {
            "id": "baseline_healthy",
            "severity": "healthy",
            "badge": "HEALTHY",
            "impact": f"{len(rows)} 条诊断记录",
            "headline": (
                "当前时间窗内未发现高优异常热点"
                if rows
                else "诊断库已就绪，等待采集新运行数据"
            ),
            "detail": (
                "所有 4 层复现快照（脱敏入参、64KB 原始输出、逐题校验 diff、用户处置状态）均在后台自动留存。"
            ),
            "evidence_tag": f"window={days}d",
            "filter_hint": {},
            "related_files": ["server/app/ai/telemetry/diagnostics.py"],
        })

    available_models = sorted({r.model for r in rows if r.model})

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "window_days": days,
        "total_diagnostics": len(rows),
        "categories": dict(category_counter),
        "user_actions": dict(user_action_counter),
        "available_models": available_models,
        "exam_funnel": exam_funnel,
        "top_error_codes": top_error_codes,
        "top_failing_fields": top_failing_fields,
        "top_repairs_applied": top_repairs_applied,
        "finish_reasons": [
            {"name": k, "count": int(v)}
            for k, v in finish_reason_counter.most_common(8)
        ],
        "by_model": by_model,
        "by_prompt_version": by_prompt_version,
        "billing_overruns": billing_overruns,
        "auto_insights": auto_insights[:6],
    }

