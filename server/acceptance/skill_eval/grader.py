"""Unified Skill Evaluation Grader CLI (Task Effectiveness & 11-Skill NL Trigger) + Failure-First Review Sheet generator.

Examples:
    python -m acceptance.skill_eval.grader --skill nl_trigger --version v1-baseline --max-cost-cny 200 --output baseline/nl_trigger_before.json
    python -m acceptance.skill_eval.grader --skill star --version v1-baseline --skill-file path/to/star.md --output baseline/star_before.json
"""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter
from collections.abc import Mapping
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
from typing import Any

SERVER_ROOT = Path(__file__).resolve().parents[2]
if str(SERVER_ROOT) not in sys.path:
    sys.path.insert(0, str(SERVER_ROOT))

from acceptance.skill_eval.judge import evaluate_with_user_judge, is_cross_family_pair  # noqa: E402
from acceptance.skill_eval.schema import (  # noqa: E402
    DEFAULT_SECRETS_PATH,
    SKILL_EVAL_REPORT_SCHEMA,
    BudgetTracker,
    grade_case_response,
    load_eval_cases,
    resolve_eval_llm_configs,
    sha256_lf_bytes,
    sha256_text,
)
from acceptance.skill_eval.sut import run_nl_trigger_sut, run_skill_task_sut  # noqa: E402
from app.domains.study.builtin_skills import SKILL_SPECS_BY_ID, get_skill_spec  # noqa: E402

ALLOWED_SKILL_IDS = tuple(SKILL_SPECS_BY_ID.keys())

SKILL_EVAL_ROOT = Path(__file__).resolve().parent


def _compute_nl_trigger_metrics(records: list[dict[str, Any]]) -> dict[str, Any]:
    positives = [r for r in records if r["expect_trigger"]]
    negatives = [r for r in records if not r["expect_trigger"]]
    tp = sum(1 for r in positives if r["predicted_skill"] == r["expected_skill"])
    fn_or_wrong = len(positives) - tp
    fp = sum(1 for r in negatives if r["predicted_skill"] is not None)
    tn = len(negatives) - fp
    # Wrong-skill fires on positive cases also hurt precision
    wrong_skill_pos = sum(
        1 for r in positives if r["predicted_skill"] is not None and r["predicted_skill"] != r["expected_skill"]
    )
    total_predicted_pos = tp + fp + wrong_skill_pos
    recall = (tp / len(positives)) if positives else 1.0
    precision = (tp / total_predicted_pos) if total_predicted_pos else 0.0
    fpr = (fp / len(negatives)) if negatives else 0.0
    f1 = (2 * precision * recall / (precision + recall)) if (precision + recall) > 0 else 0.0

    # Macro-F1 across all 11 skills
    per_skill: dict[str, dict[str, Any]] = {}
    f1s: list[float] = []
    for sid in ALLOWED_SKILL_IDS:
        s_pos = [r for r in positives if r["expected_skill"] == sid]
        s_tp = sum(1 for r in s_pos if r["predicted_skill"] == sid)
        s_fp = sum(1 for r in records if r["predicted_skill"] == sid and r["expected_skill"] != sid)
        s_neg_owned = [r for r in negatives if r.get("target_skill") == sid]
        s_neg_fp = sum(1 for r in s_neg_owned if r["predicted_skill"] is not None)
        s_rec = (s_tp / len(s_pos)) if s_pos else 1.0
        s_prec = (s_tp / (s_tp + s_fp)) if (s_tp + s_fp) > 0 else (1.0 if not s_pos else 0.0)
        s_f1 = (2 * s_prec * s_rec / (s_prec + s_rec)) if (s_prec + s_rec) > 0 else 0.0
        if s_pos:
            f1s.append(s_f1)
        per_skill[sid] = {
            "positives": len(s_pos),
            "tp": s_tp,
            "fp": s_fp,
            "recall": round(s_rec, 4),
            "precision": round(s_prec, 4),
            "f1": round(s_f1, 4),
            "owned_negatives": len(s_neg_owned),
            "owned_neg_fp": s_neg_fp,
            "owned_neg_fpr": round((s_neg_fp / len(s_neg_owned)) if s_neg_owned else 0.0, 4),
        }
    macro_f1 = sum(f1s) / len(f1s) if f1s else 0.0
    passed_cnt = sum(1 for r in records if r["passed"])
    latencies = [float(r.get("latency_ms") or 0.0) for r in records]
    tokens = [int(r.get("total_tokens") or 0) for r in records]
    tiers = dict(Counter(str(r.get("tier_used") or "unknown") for r in records))
    return {
        "count": len(records),
        "pass_count": passed_cnt,
        "pass_rate": round((passed_cnt / len(records)) if records else 0.0, 4),
        "avg_score": round((sum(float(r["score"]) for r in records) / len(records)) if records else 0.0, 4),
        "positive_count": len(positives),
        "negative_count": len(negatives),
        "tp": tp,
        "fn_or_wrong": fn_or_wrong,
        "fp": fp,
        "tn": tn,
        "positive_recall": round(recall, 4),
        "precision": round(precision, 4),
        "negative_fpr": round(fpr, 4),
        "micro_f1": round(f1, 4),
        "macro_f1": round(macro_f1, 4),
        "avg_latency_ms": round((sum(latencies) / len(latencies)) if latencies else 0.0, 2),
        "avg_tokens": round((sum(tokens) / len(tokens)) if tokens else 0.0, 2),
        "total_cost_cny": round(sum(float(r.get("cost_cny") or 0.0) for r in records), 6),
        "tier_breakdown": tiers,
        "per_skill": per_skill,
    }


def _compute_task_metrics(records: list[dict[str, Any]]) -> dict[str, Any]:
    cnt = len(records)
    if cnt == 0:
        return {"count": 0, "pass_count": 0, "pass_rate": 0.0, "avg_score": 0.0, "avg_latency_ms": 0.0, "avg_tokens": 0.0, "total_cost_cny": 0.0}
    pass_cnt = sum(1 for r in records if r["passed"])
    hard_pass_cnt = sum(1 for r in records if r.get("hard_passed", True))
    judge_avgs = [float(r["judge_avg"]) for r in records if r.get("judge_avg") is not None]
    thumbs = [
        float((r.get("judge") or {}).get("user_thumbs_up"))
        for r in records
        if isinstance(r.get("judge"), Mapping) and (r.get("judge") or {}).get("user_thumbs_up") is not None
    ]
    return {
        "count": cnt,
        "pass_count": pass_cnt,
        "pass_rate": round(pass_cnt / cnt, 4),
        "hard_pass_rate": round(hard_pass_cnt / cnt, 4),
        "avg_score": round(sum(float(r["score"]) for r in records) / cnt, 4),
        "avg_deterministic_score": round(sum(float(r.get("deterministic_score") or 0.0) for r in records) / cnt, 4),
        "avg_judge_score": round((sum(judge_avgs) / len(judge_avgs)) if judge_avgs else 0.0, 4),
        "avg_user_thumbs_up": round((sum(thumbs) / len(thumbs)) if thumbs else 0.0, 4),
        "avg_latency_ms": round(sum(float(r.get("latency_ms") or 0.0) for r in records) / cnt, 2),
        "avg_tokens": round(sum(int(r.get("total_tokens") or 0) for r in records) / cnt, 2),
        "total_cost_cny": round(sum(float(r.get("cost_cny") or 0.0) for r in records), 6),
    }


def _build_summary(skill: str, records: list[dict[str, Any]]) -> dict[str, Any]:
    fn = _compute_nl_trigger_metrics if skill == "nl_trigger" else _compute_task_metrics
    overall = fn(records)
    by_split: dict[str, Any] = {}
    for split in ("train", "val", "regression", "blind"):
        subset = [r for r in records if r.get("split") == split]
        if subset:
            by_split[split] = fn(subset)
    by_category: dict[str, Any] = {}
    cats = sorted({str(r.get("category") or "uncategorized") for r in records})
    for cat in cats:
        subset = [r for r in records if str(r.get("category") or "uncategorized") == cat]
        by_category[cat] = fn(subset)
    return {**overall, "by_split": by_split, "by_category": by_category}


def render_review_sheet_markdown(report: Mapping[str, Any]) -> str:
    """Generate failure-first human audit sheet (`review_sheet.md`) per Q15=A."""
    skill = str(report.get("skill") or "unknown")
    summary = report.get("summary") or {}
    cases = list(report.get("cases") or [])
    # Sort: failed first -> val/regression before train -> lowest score first
    split_rank = {"val": 0, "regression": 1, "train": 2, "blind": 3}
    ordered = sorted(
        cases,
        key=lambda c: (
            1 if c.get("passed") else 0,
            split_rank.get(str(c.get("split") or "train"), 9),
            float(c.get("score") or 0.0),
            str(c.get("id") or ""),
        ),
    )

    lines = [
        f"# 人工审核清单 (Review Sheet) — `/{skill}` (`{report.get('skill_version')}`)",
        "",
        "> 排序策略：**基线失败 / 低分用例置顶**，其次按 `val` → `regression` → `train` 排列，方便你在 1 小时内优先审定高风险与验证集 ground truth。",
        "",
        "## 基线总览",
        f"- **总用例数**: `{summary.get('count', 0)}` | **通过率**: `{float(summary.get('pass_rate', 0.0)):.1%}` | **平均分**: `{float(summary.get('avg_score', 0.0)):.4f}`",
        f"- **Target Model**: `{report.get('target_model')}` | **Judge Model**: `{report.get('judge_model')}` | **费用**: `¥{float(summary.get('total_cost_cny', 0.0)):.4f}`",
    ]
    if skill == "nl_trigger":
        lines.append(
            f"- **NL 触发指标**: Positive Recall = `{float(summary.get('positive_recall', 0.0)):.1%}`, "
            f"Negative FPR = `{float(summary.get('negative_fpr', 0.0)):.1%}`, "
            f"Macro-F1 = `{float(summary.get('macro_f1', 0.0)):.4f}`"
        )
        val_s = (summary.get("by_split") or {}).get("val") or {}
        if val_s:
            lines.append(
                f"- **Val 集核心指标**: Positive Recall = `{float(val_s.get('positive_recall', 0.0)):.1%}`, "
                f"Negative FPR = `{float(val_s.get('negative_fpr', 0.0)):.1%}`, "
                f"Macro-F1 = `{float(val_s.get('macro_f1', 0.0)):.4f}`"
            )
    else:
        lines.append(
            f"- **硬约束通过率**: `{float(summary.get('hard_pass_rate', 0.0)):.1%}` | "
            f"**用户裁判均分**: `{float(summary.get('avg_judge_score', 0.0)):.2f}/5.0` | "
            f"**模拟用户好评度**: `{float(summary.get('avg_user_thumbs_up', 0.0)):.2f}/5.0`"
        )

    lines.extend(["", "## 按分层汇总", "| Split | Count | Pass Rate | Avg Score | Extra |", "| --- | ---: | ---: | ---: | --- |"])
    for sp, bucket in (summary.get("by_split") or {}).items():
        if skill == "nl_trigger":
            extra = f"Recall={bucket.get('positive_recall', 0):.1%}, FPR={bucket.get('negative_fpr', 0):.1%}, MacroF1={bucket.get('macro_f1', 0):.3f}"
        else:
            extra = f"Hard={bucket.get('hard_pass_rate', 0):.1%}, Judge={bucket.get('avg_judge_score', 0):.2f}/5, ThumbsUp={bucket.get('avg_user_thumbs_up', 0):.2f}/5"
        lines.append(f"| `{sp}` | {bucket.get('count', 0)} | {float(bucket.get('pass_rate', 0)):.1%} | {float(bucket.get('avg_score', 0)):.3f} | {extra} |")

    failed_list = [c for c in ordered if not c.get("passed")]
    passed_list = [c for c in ordered if c.get("passed")]
    lines.extend(["", f"## 优先审核：失败与低分用例 ({len(failed_list)} 条)"])
    if not failed_list:
        lines.append("- 本次基线无失败用例，请重点抽查 `val` 与 `regression` 集的 checks 严格度是否过松。")
    for c in failed_list:
        lines.append(f"### ❌ `{c['id']}` (`{c.get('split')}` / `{c.get('category')}`) — Score `{float(c.get('score', 0)):.3f}`")
        lines.append(f"- **用户输入**: {str(c.get('input') or '')[:260]}")
        if skill == "nl_trigger":
            lines.append(
                f"- **期望 vs 实际**: expected=`{c.get('expected_skill')}` (`expect_trigger={c.get('expect_trigger')}`) "
                f"| predicted=`{c.get('predicted_skill')}` (tier=`{c.get('tier_used')}`, conf=`{c.get('confidence')}`, vec=`{c.get('top_vector_skill')}:{c.get('top_vector_score')}`)"
            )
            lines.append(f"- **原因**: {c.get('rationale')}")
        else:
            failed_chks = [f"{k['type']}({k['detail']})" for k in (c.get("checks") or []) if not k.get("passed")]
            tools = [tc.get("name") for tc in (c.get("tool_calls") or [])]
            lines.append(f"- **调用工具**: `{tools}` | **失败 Checks**: `{'; '.join(failed_chks) or 'none'}`")
            judge = c.get("judge") or {}
            if judge:
                lines.append(
                    f"- **裁判打分**: 完成度={judge.get('task_completion')}, 清晰可用={judge.get('clarity_actionability')}, "
                    f"好评度={judge.get('user_thumbs_up')}, 技能专项={judge.get('skill_specific_score')} — {judge.get('rationale')}"
                )
            preview = str(c.get("response_preview") or "").replace("\n", " ")[:240]
            lines.append(f"- **回复摘要**: {preview}")
        lines.append("")

    lines.extend([f"## 已通过用例抽检表 ({len(passed_list)} 条，按分数从低到高)"])
    if skill == "nl_trigger":
        lines.append("| ID | Split | Category | Expected | Predicted | Tier | Conf | Input (截断) |")
        lines.append("| --- | --- | --- | --- | --- | --- | ---: | --- |")
        for c in passed_list:
            inp_short = str(c.get("input") or "").replace("|", "\\|").replace("\n", " ")[:60]
            lines.append(
                f"| `{c['id']}` | `{c.get('split')}` | `{c.get('category')}` | `{c.get('expected_skill')}` | "
                f"`{c.get('predicted_skill')}` | `{c.get('tier_used')}` | {float(c.get('confidence') or 0):.2f} | {inp_short} |"
            )
    else:
        lines.append("| ID | Split | Category | Score | Judge | ThumbsUp | Tools | Input (截断) |")
        lines.append("| --- | --- | --- | ---: | ---: | ---: | --- | --- |")
        for c in passed_list:
            j = c.get("judge") or {}
            tools = ",".join(tc.get("name", "") for tc in (c.get("tool_calls") or [])) or "-"
            inp_short = str(c.get("input") or "").replace("|", "\\|").replace("\n", " ")[:55]
            lines.append(
                f"| `{c['id']}` | `{c.get('split')}` | `{c.get('category')}` | {float(c.get('score') or 0):.3f} | "
                f"{float(c.get('judge_avg') or 0):.2f} | {j.get('user_thumbs_up', '-')}/5 | `{tools}` | {inp_short} |"
            )
    return "\n".join(lines) + "\n"


async def run_grader(
    *,
    skill: str,
    version: str,
    cases_path: Path,
    split: str = "all",
    skill_file: Path | None = None,
    max_cost_cny: float = 200.0,
    concurrency: int = 6,
    limit: int | None = None,
    secrets_path: Path = DEFAULT_SECRETS_PATH,
    target_model: str | None = None,
    judge_model: str | None = None,
) -> dict[str, Any]:
    cases = load_eval_cases(cases_path, split=split)
    if limit is not None and limit > 0:
        cases = cases[:limit]

    target_cfg, judge_cfg = resolve_eval_llm_configs(
        secrets_path=secrets_path,
        target_model_override=target_model,
        judge_model_override=judge_model,
    )
    if not (target_cfg.get("api_key") and target_cfg.get("base_url") and target_cfg.get("model")):
        raise RuntimeError("Missing real LLM credentials (LLM_BASE_URL / LLM_API_KEY / LLM_MODEL).")
    if skill != "nl_trigger" and not (judge_cfg.get("api_key") and judge_cfg.get("base_url") and judge_cfg.get("model")):
        raise RuntimeError("Missing cross-family judge credentials (RSI_JUDGE_*).")

    skill_override_text: str | None = None
    skill_file_sha: str | None = None
    if skill_file is not None:
        skill_override_text = skill_file.read_text(encoding="utf-8-sig")
        skill_file_sha = sha256_text(skill_override_text)
    elif skill != "nl_trigger":
        spec = get_skill_spec(skill)
        if spec is not None:
            skill_file_sha = sha256_text(spec.directive_zh + "\n---\n" + spec.directive_en)

    budget = BudgetTracker(max_cost_cny=max_cost_cny)
    sem = asyncio.Semaphore(max(1, int(concurrency)))
    aborted_for_budget = False

    async def _eval_one(case: dict[str, Any]) -> dict[str, Any] | None:
        nonlocal aborted_for_budget
        if budget.exceeded():
            aborted_for_budget = True
            return None
        async with sem:
            if budget.exceeded():
                aborted_for_budget = True
                return None
            if skill == "nl_trigger":
                flash_cfg = {**target_cfg, "output_limit": 120, "thinking": "disabled", "timeout": 12.0}
                sut_out = await run_nl_trigger_sut(case=case, flash_cfg=flash_cfg)
                budget.record(sut_out["cost_cny"], calls=sut_out["llm_calls"])
                expected_trigger = bool(case.get("expect_trigger"))
                expected_skill = case.get("expected_skill") if expected_trigger else None
                predicted_skill = sut_out["predicted_skill"]
                passed = (predicted_skill == expected_skill)
                return {
                    "id": case["id"],
                    "split": case.get("split", "train"),
                    "category": case.get("category", "uncategorized"),
                    "target_skill": case.get("target_skill"),
                    "input": case["input"],
                    "expect_trigger": expected_trigger,
                    "expected_skill": expected_skill,
                    "predicted_skill": predicted_skill,
                    "passed": passed,
                    "score": 1.0 if passed else 0.0,
                    "tier_used": sut_out["tier_used"],
                    "confidence": sut_out["confidence"],
                    "matched_rule_id": sut_out["matched_rule_id"],
                    "rationale": sut_out["rationale"],
                    "top_vector_skill": sut_out["top_vector_skill"],
                    "top_vector_score": sut_out["top_vector_score"],
                    "latency_ms": sut_out["latency_ms"],
                    "total_tokens": sut_out["total_tokens"],
                    "llm_calls": sut_out["llm_calls"],
                    "cost_cny": sut_out["cost_cny"],
                }

            sut_out = await run_skill_task_sut(
                skill_id=skill,
                case=case,
                target_cfg=target_cfg,
                skill_override_text=skill_override_text,
            )
            budget.record(sut_out["cost_cny"], calls=sut_out["llm_calls"])
            judge_dict: dict[str, Any] | None = None
            judge_cost = 0.0
            judge_usage: dict[str, int] = {}
            needs_judge = any(
                isinstance(ch, Mapping) and ch.get("type") == "llm_rubric"
                for ch in (case.get("checks") or [])
            )
            if needs_judge and sut_out["ok"] and not budget.exceeded():
                judge_dict, judge_cost, judge_usage = await evaluate_with_user_judge(
                    skill_id=skill,
                    case=case,
                    response=sut_out,
                    judge_cfg=judge_cfg,
                )
                budget.record(judge_cost, calls=1)

            outcome = grade_case_response(sut_out, case, judge_result=judge_dict)
            total_case_cost = round(sut_out["cost_cny"] + judge_cost, 6)
            total_case_tokens = int(sut_out["total_tokens"]) + int(judge_usage.get("total_tokens") or 0)
            return {
                "id": case["id"],
                "split": case.get("split", "train"),
                "category": case.get("category", "uncategorized"),
                "input": case["input"],
                "passed": outcome.passed,
                "hard_passed": outcome.hard_passed,
                "score": outcome.score,
                "deterministic_score": outcome.deterministic_score,
                "judge_avg": outcome.judge_avg,
                "judge": judge_dict,
                "checks": outcome.checks,
                "tool_calls": sut_out["tool_calls"],
                "response_preview": (sut_out["text"] or "")[:500],
                "error": sut_out["error"],
                "latency_ms": sut_out["latency_ms"],
                "total_tokens": total_case_tokens,
                "llm_calls": sut_out["llm_calls"] + (1 if judge_dict is not None else 0),
                "cost_cny": total_case_cost,
            }

    raw_results = await asyncio.gather(*(_eval_one(c) for c in cases))
    records = [r for r in raw_results if r is not None]
    summary = _build_summary(skill, records)
    failed_cases = [
        {"id": r["id"], "split": r["split"], "category": r["category"], "score": r["score"]}
        for r in sorted(records, key=lambda x: float(x["score"]))
        if not r["passed"]
    ]
    return {
        "schema_version": SKILL_EVAL_REPORT_SCHEMA,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "skill": skill,
        "skill_version": version,
        "skill_file": str(skill_file) if skill_file else "builtin_skills.py",
        "skill_file_sha256": skill_file_sha,
        "dataset_path": str(cases_path),
        "dataset_sha256": sha256_lf_bytes(cases_path),
        "split_filter": split,
        "real_llm_only": True,
        "target_model": target_cfg.get("model"),
        "judge_model": None if skill == "nl_trigger" else judge_cfg.get("model"),
        "cross_family_verified": True if skill == "nl_trigger" else is_cross_family_pair(target_cfg.get("model"), judge_cfg.get("model")),
        "budget_cap_cny": max_cost_cny,
        "budget_aborted": aborted_for_budget,
        "total_llm_calls": budget.llm_calls,
        "summary": summary,
        "failed_cases": failed_cases,
        "cases": records,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run SkillOpt-ready Skill Eval grader.")
    parser.add_argument("--skill", required=True, choices=["nl_trigger", *ALLOWED_SKILL_IDS])
    parser.add_argument("--version", default="v1-baseline")
    parser.add_argument("--cases", type=Path, default=None)
    parser.add_argument("--split", default="all", choices=["all", "train", "val", "regression", "blind"])
    parser.add_argument("--skill-file", type=Path, default=None, help="Optional Markdown file overriding builtin skill directive (SkillOpt hook).")
    parser.add_argument("--max-cost-cny", type=float, default=200.0)
    parser.add_argument("--concurrency", type=int, default=6)
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--target-model", default=None)
    parser.add_argument("--judge-model", default=None)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--review-sheet", type=Path, default=None)
    args = parser.parse_args(argv)

    cases_path = args.cases or (SKILL_EVAL_ROOT / args.skill / "eval_cases.json")
    report = asyncio.run(
        run_grader(
            skill=args.skill,
            version=args.version,
            cases_path=cases_path,
            split=args.split,
            skill_file=args.skill_file,
            max_cost_cny=args.max_cost_cny,
            concurrency=args.concurrency,
            limit=args.limit,
            target_model=args.target_model,
            judge_model=args.judge_model,
        )
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    review_path = args.review_sheet or (SKILL_EVAL_ROOT / args.skill / "review_sheet.md")
    review_path.parent.mkdir(parents=True, exist_ok=True)
    review_path.write_text(render_review_sheet_markdown(report), encoding="utf-8")

    s = report["summary"]
    print(
        f"[{args.skill} | {args.version}] count={s.get('count')} pass={s.get('pass_rate', 0):.1%} "
        f"avg_score={s.get('avg_score', 0):.4f} cost=¥{s.get('total_cost_cny', 0):.4f} "
        f"report={args.output} review={review_path}"
    )
    if args.skill == "nl_trigger":
        val_s = (s.get("by_split") or {}).get("val") or s
        print(
            f"  [NL Trigger val] recall={val_s.get('positive_recall', 0):.1%} "
            f"fpr={val_s.get('negative_fpr', 0):.1%} macro_f1={val_s.get('macro_f1', 0):.4f} "
            f"tiers={s.get('tier_breakdown')}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
