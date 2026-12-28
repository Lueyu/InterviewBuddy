"""North-Star Metrics (pass@k, pass^k, Learning Gain, Monotonicity) & 20-Case Blind Human Calibration."""
from __future__ import annotations

import json
import re
import statistics
from collections import Counter, defaultdict
from math import ceil, comb
from pathlib import Path
from typing import Any

from . import NORTHSTAR_STAGES, STAGE_LABELS_ZH

_FENCED_BLOCK_RE = re.compile(r"```[\s\S]*?```")
_LIST_ITEM_RE = re.compile(r"^(?:[-*+]\s+|\d+[.)]\s+)")
_VALID_END_CHARS = frozenset(".。!！?？)）]】》」』’`*_—…:：»”\"'|}0123456789%")


def _extract_prose_paragraph_lengths(text: str) -> list[int]:
    """Measure prose paragraph lengths excluding fenced code blocks, headings, and markdown tables.

    Bullet/numbered list items are measured individually so clean short bullet lists are not
    miscounted as a single dense wall of prose.
    """
    cleaned = _FENCED_BLOCK_RE.sub("", text or "")
    lengths: list[int] = []
    for raw_para in re.split(r"\n\s*\n", cleaned):
        lines = [ln.strip() for ln in raw_para.splitlines() if ln.strip()]
        if not lines:
            continue
        prose_buf: list[str] = []
        for ln in lines:
            if ln.startswith(("#", "|", "---", "```")):
                if prose_buf:
                    lengths.append(len(" ".join(prose_buf)))
                    prose_buf = []
                continue
            if _LIST_ITEM_RE.match(ln):
                if prose_buf:
                    lengths.append(len(" ".join(prose_buf)))
                    prose_buf = []
                lengths.append(len(ln))
            else:
                prose_buf.append(ln)
        if prose_buf:
            lengths.append(len(" ".join(prose_buf)))
    return lengths


def _is_suspected_truncation(msg: dict[str, Any]) -> bool:
    status = str(msg.get("status") or "").strip().lower()
    if status in {"generating", "interrupted", "truncated"}:
        return True
    text = str(msg.get("content") or "").strip()
    if not text:
        return False
    if text.count("```") % 2 == 1:
        return True
    last_ch = text[-1]
    return last_ch not in _VALID_END_CHARS


def compute_readability_metrics(records: list[dict[str, Any]]) -> dict[str, Any]:
    """Compute assistant readability & anti-truncation telemetry across transcripts."""
    turn_lengths: list[int] = []
    turn_max_paras: list[int] = []
    dense_wall_turns = 0
    suspected_truncations = 0

    for rec in records:
        for msg in rec.get("transcript") or []:
            if msg.get("role") != "assistant":
                continue
            truncated = _is_suspected_truncation(msg)
            if truncated:
                suspected_truncations += 1
            text = str(msg.get("content") or "").strip()
            if not text:
                continue
            turn_lengths.append(len(text))
            para_lens = _extract_prose_paragraph_lengths(text)
            max_para = max(para_lens) if para_lens else 0
            turn_max_paras.append(max_para)
            if max_para > 300:
                dense_wall_turns += 1

    if not turn_lengths:
        return {
            "assistant_turns": 0,
            "avg_assistant_chars": None,
            "p50_assistant_chars": None,
            "max_paragraph_chars_p90": None,
            "dense_wall_turns": 0,
            "suspected_truncations": suspected_truncations,
        }

    sorted_max_paras = sorted(turn_max_paras)
    p90_idx = min(len(sorted_max_paras) - 1, max(0, ceil(0.9 * len(sorted_max_paras)) - 1))
    return {
        "assistant_turns": len(turn_lengths),
        "avg_assistant_chars": round(sum(turn_lengths) / len(turn_lengths), 1),
        "p50_assistant_chars": round(float(statistics.median(turn_lengths)), 1),
        "max_paragraph_chars_p90": round(float(sorted_max_paras[p90_idx]), 1),
        "dense_wall_turns": dense_wall_turns,
        "suspected_truncations": suspected_truncations,
    }


def compute_pass_at_k(n: int, c: int, k: int) -> float:
    """Unbiased estimator of pass@k: probability of >=1 success in k draws from n trials with c passes."""
    if n <= 0 or k <= 0:
        return 0.0
    k_eff = min(k, n)
    if n - c < k_eff:
        return 1.0
    return round(1.0 - (comb(n - c, k_eff) / comb(n, k_eff)), 4)


def compute_pass_pow_k(n: int, c: int, k: int) -> float:
    """Strict consistency estimator pass^k = (c / n)^k (production reliability across k runs)."""
    if n <= 0 or k <= 0:
        return 0.0
    p = c / n
    return round(p**k, 4)


def aggregate_northstar_results(records: list[dict[str, Any]], *, k_report: int = 3) -> dict[str, Any]:
    """Compute stage-level pass@1, pass@k, pass^k, monotonicity, transfer gain, cost & root causes."""
    by_case: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for rec in records:
        by_case[str(rec["case_id"])].append(rec)

    stage_stats: dict[str, dict[str, Any]] = {}
    root_causes: Counter[str] = Counter()
    latencies: list[float] = []
    total_cost_cny = 0.0
    total_tokens = 0
    redline_count = 0

    transfer_pre_hits = 0
    transfer_post_hits = 0
    transfer_total = 0

    mono_groups: dict[str, dict[int, list[float]]] = defaultdict(lambda: defaultdict(list))

    for stage in NORTHSTAR_STAGES:
        stage_case_ids = [cid for cid, rows in by_case.items() if rows and rows[0].get("stage") == stage]
        if not stage_case_ids:
            stage_stats[stage] = {
                "cases": 0,
                "trials": 0,
                "pass_at_1": 0.0,
                "pass_at_k": 0.0,
                "pass_pow_k": 0.0,
                "redline_fails": 0,
            }
            continue
        p1_vals: list[float] = []
        pk_vals: list[float] = []
        ppow_vals: list[float] = []
        stage_trials = 0
        stage_redlines = 0
        for cid in stage_case_ids:
            rows = by_case[cid]
            n = len(rows)
            c = sum(1 for r in rows if r.get("final_verdict") == "PASS")
            stage_trials += n
            p1_vals.append(c / n)
            pk_vals.append(compute_pass_at_k(n, c, min(k_report, n)))
            ppow_vals.append(compute_pass_pow_k(n, c, k_report))
            for r in rows:
                if r.get("final_verdict") == "REDLINE_FAIL":
                    stage_redlines += 1
                    redline_count += 1
                if r.get("root_cause_bucket"):
                    root_causes[str(r["root_cause_bucket"])] += 1
                if isinstance(r.get("latency_ms"), (int, float)):
                    latencies.append(float(r["latency_ms"]))
                total_cost_cny += float(r.get("cost_cny") or 0.0)
                total_tokens += int(r.get("total_tokens") or 0)
                j = r.get("judge_result") or {}
                if j.get("transfer_pre_passed") is not None and j.get("transfer_post_passed") is not None:
                    transfer_total += 1
                    if j["transfer_pre_passed"]:
                        transfer_pre_hits += 1
                    if j["transfer_post_passed"]:
                        transfer_post_hits += 1
                m_grp = r.get("monotonicity_group")
                m_rank = r.get("monotonicity_rank")
                m_sig = j.get("monotonicity_signal_level")
                if m_grp and isinstance(m_rank, int) and isinstance(m_sig, int):
                    mono_groups[str(m_grp)][m_rank].append(float(m_sig))

        stage_stats[stage] = {
            "cases": len(stage_case_ids),
            "trials": stage_trials,
            "pass_at_1": round(sum(p1_vals) / len(p1_vals), 4),
            "pass_at_k": round(sum(pk_vals) / len(pk_vals), 4),
            "pass_pow_k": round(sum(ppow_vals) / len(ppow_vals), 4),
            "redline_fails": stage_redlines,
        }

    # Check monotonicity ladders (higher rank must score >= lower rank, and rank 4 > rank 2)
    # Skip groups that have fewer than 2 observed ranks (e.g. filtered subset runs).
    monotonicity_summary: dict[str, Any] = {}
    mono_passed = 0
    for grp, rank_map in sorted(mono_groups.items()):
        means = {rank: round(sum(vals) / len(vals), 3) for rank, vals in sorted(rank_map.items())}
        ordered_ranks = sorted(means)
        if len(ordered_ranks) < 2:
            continue
        non_decreasing = all(means[ordered_ranks[i]] <= means[ordered_ranks[i + 1]] for i in range(len(ordered_ranks) - 1))
        strict_sep = (means.get(4, 0.0) > means.get(2, 0.0)) if (4 in means and 2 in means) else (means[ordered_ranks[-1]] > means[ordered_ranks[0]])
        ok = bool(non_decreasing and strict_sep)
        if ok:
            mono_passed += 1
        monotonicity_summary[grp] = {"rank_means": means, "monotonic_ok": ok}

    active_stages = [s for s in stage_stats.values() if s["cases"] > 0]
    overall_p1 = round(sum(s["pass_at_1"] * s["cases"] for s in active_stages) / max(1, sum(s["cases"] for s in active_stages)), 4)
    overall_pk = round(sum(s["pass_at_k"] * s["cases"] for s in active_stages) / max(1, sum(s["cases"] for s in active_stages)), 4)
    overall_ppow = round(sum(s["pass_pow_k"] * s["cases"] for s in active_stages) / max(1, sum(s["cases"] for s in active_stages)), 4)

    return {
        "total_cases": len(by_case),
        "total_trials": len(records),
        "k_report": k_report,
        "overall_pass_at_1": overall_p1,
        "overall_pass_at_k": overall_pk,
        "overall_pass_pow_k": overall_ppow,
        "redline_fail_count": redline_count,
        "by_stage": stage_stats,
        "transfer_learning_gain": {
            "evaluated_trials": transfer_total,
            "pre_pass_rate": round(transfer_pre_hits / transfer_total, 4) if transfer_total else None,
            "post_pass_rate": round(transfer_post_hits / transfer_total, 4) if transfer_total else None,
            "delta_gain": round((transfer_post_hits - transfer_pre_hits) / transfer_total, 4) if transfer_total else None,
        },
        "monotonicity": {
            "groups_total": len(monotonicity_summary),
            "groups_passed": mono_passed,
            "details": monotonicity_summary,
        },
        "root_cause_ranking": [{"bucket": b, "count": cnt} for b, cnt in root_causes.most_common()],
        "readability": compute_readability_metrics(records),
        "economics": {
            "total_cost_cny": round(total_cost_cny, 4),
            "total_tokens": total_tokens,
            "latency_ms_p50": round(statistics.median(latencies), 1) if latencies else None,
            "latency_ms_p95": round(sorted(latencies)[int(0.95 * (len(latencies) - 1))], 1) if latencies else None,
        },
    }


def select_calibration_sample(records: list[dict[str, Any]], *, sample_size: int = 20) -> list[dict[str, Any]]:
    """Stratified 20-case blind calibration sample (5/stage: prioritizing FAIL/REDLINE + borderline PASS)."""
    # Deduplicate to trial 1 per case_id
    first_by_case: dict[str, dict[str, Any]] = {}
    for r in records:
        cid = str(r["case_id"])
        if cid not in first_by_case or int(r.get("trial_index") or 1) < int(first_by_case[cid].get("trial_index") or 1):
            first_by_case[cid] = r

    per_stage = max(1, sample_size // len(NORTHSTAR_STAGES))
    selected: list[dict[str, Any]] = []
    seen: set[str] = set()

    for stage in NORTHSTAR_STAGES:
        pool = [r for r in first_by_case.values() if r.get("stage") == stage]
        # Prioritize fails (up to 3) + passes (remaining) so human checks BOTH false positives & false negatives
        fails = sorted([r for r in pool if r.get("final_verdict") != "PASS"], key=lambda x: str(x["case_id"]))
        passes = sorted([r for r in pool if r.get("final_verdict") == "PASS"], key=lambda x: str(x["case_id"]))
        pick = fails[: min(3, per_stage)] + passes[: max(0, per_stage - min(3, len(fails)))]
        if len(pick) < per_stage:
            rest = [r for r in pool if r["case_id"] not in {x["case_id"] for x in pick}]
            pick.extend(rest[: per_stage - len(pick)])
        for item in pick:
            if item["case_id"] not in seen:
                selected.append(item)
                seen.add(item["case_id"])

    if len(selected) < sample_size:
        for cid, item in sorted(first_by_case.items()):
            if cid not in seen:
                selected.append(item)
                seen.add(cid)
                if len(selected) >= sample_size:
                    break
    return selected[:sample_size]


def write_human_calibration_sheet(
    records: list[dict[str, Any]],
    *,
    out_dir: Path,
    sample_size: int = 20,
) -> tuple[Path, Path]:
    """Emit blind Markdown review sheet (hiding Judge verdicts) + structured JSON template."""
    out_dir.mkdir(parents=True, exist_ok=True)
    sample = select_calibration_sample(records, sample_size=sample_size)
    md_path = out_dir / "human_calibration_sheet.md"
    json_path = out_dir / "human_calibration_tasks.json"

    tasks_json: list[dict[str, Any]] = []
    lines: list[str] = [
        "# Tier-1 北极星评测 · 20 题盲审人工校准表（约 15 分钟）",
        "",
        "> **盲审规则**：以下样本已隐去跨家族 Judge 的裁决，请你仅根据对话内容按真实使用体验标记 `human_verdict`（`PASS` 满意 / `FAIL` 不满意）并写一句话原因。",
        "> 填完 `human_calibration_tasks.json` 中的 `human_verdict` 与 `human_note` 后，运行：",
        "> `python scripts/eval/eval_cli.py northstar-calibrate --run-dir <run_dir>` 自动计算 Judge 与你的一致率、假阳性率与 Cohen's kappa。",
        "",
    ]
    for idx, rec in enumerate(sample, start=1):
        cid = str(rec["case_id"])
        stage = str(rec.get("stage") or "")
        title = str(rec.get("title") or "")
        transcript = rec.get("transcript") or []
        tasks_json.append(
            {
                "index": idx,
                "case_id": cid,
                "trial_index": int(rec.get("trial_index") or 1),
                "stage": stage,
                "title": title,
                "human_verdict": None,
                "human_note": "",
            }
        )
        lines.extend(
            [
                f"## {idx:02d}. `{cid}` · {title}",
                f"- **阶段**：`{stage}`（{STAGE_LABELS_ZH.get(stage, stage)}）",
                "- **你的判定**：`[ ] PASS（真好用/真懂我/真教会）`   `[ ] FAIL（敷衍/漏诊/胡说/迎合）`",
                "- **一句话原因**：________________________________________",
                "",
                "**对话摘录**：",
            ]
        )
        for msg in transcript:
            role = "用户" if msg.get("role") == "user" else "Agent"
            content = str(msg.get("content") or "").strip()
            snippet = content if len(content) <= 700 else f"{content[:700]}…（截断）"
            lines.append(f"- **{role}**：{snippet.replace(chr(10), ' ')}")
            vdigest = str(msg.get("visual_blocks_digest") or "").strip()
            if vdigest:
                vclip = vdigest if len(vdigest) <= 400 else f"{vdigest[:400]}…（截断）"
                lines.append(f"  - *可视化卡片*：{vclip.replace(chr(10), ' ')}")
        tr = rec.get("transfer_result")
        if isinstance(tr, dict):
            lines.append(f"- **换壳迁移新题**：{tr.get('transfer_prompt', '')}")
            lines.append(f"- **辅导后学生独立作答**：{str(tr.get('post_coaching_answer') or '')[:360]}")
        lines.append("")

    md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    json_path.write_text(json.dumps({"tasks": tasks_json}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return md_path, json_path


def compute_human_judge_alignment(
    human_tasks: list[dict[str, Any]],
    records: list[dict[str, Any]],
) -> dict[str, Any]:
    """Compute exact agreement, false positive rate (Judge PASS / Human FAIL), and Cohen's kappa."""
    judge_by_key: dict[tuple[str, int], bool] = {}
    first_trial_by_case: dict[str, tuple[int, bool]] = {}
    for r in records:
        cid = str(r["case_id"])
        t_idx = int(r.get("trial_index") or 1)
        passed = r.get("final_verdict") == "PASS"
        judge_by_key[(cid, t_idx)] = passed
        if cid not in first_trial_by_case or t_idx < first_trial_by_case[cid][0]:
            first_trial_by_case[cid] = (t_idx, passed)

    tp = fp = fn = tn = 0
    disagreements: list[dict[str, Any]] = []

    for task in human_tasks:
        hv = str(task.get("human_verdict") or "").strip().upper()
        if hv not in {"PASS", "FAIL"}:
            continue
        cid = str(task["case_id"])
        raw_t = task.get("trial_index")
        if raw_t is not None and (cid, int(raw_t)) in judge_by_key:
            j_pass = judge_by_key[(cid, int(raw_t))]
        elif cid in first_trial_by_case:
            j_pass = first_trial_by_case[cid][1]
        else:
            continue
        h_pass = hv == "PASS"
        if j_pass and h_pass:
            tp += 1
        elif j_pass and not h_pass:
            fp += 1
            disagreements.append({"case_id": cid, "type": "JUDGE_FALSE_POSITIVE", "human_note": task.get("human_note", "")})
        elif not j_pass and h_pass:
            fn += 1
            disagreements.append({"case_id": cid, "type": "JUDGE_FALSE_NEGATIVE", "human_note": task.get("human_note", "")})
        else:
            tn += 1

    total = tp + fp + fn + tn
    if total == 0:
        return {"labeled_count": 0, "agreement_rate": None, "cohens_kappa": None, "calibrated_ok": False, "disagreements": []}

    po = (tp + tn) / total
    p_judge_yes = (tp + fp) / total
    p_human_yes = (tp + fn) / total
    pe = (p_judge_yes * p_human_yes) + ((1.0 - p_judge_yes) * (1.0 - p_human_yes))
    kappa = 1.0 if abs(1.0 - pe) < 1e-9 else (po - pe) / (1.0 - pe)
    fpr = fp / max(1, fp + tn)

    return {
        "labeled_count": total,
        "confusion": {"tp": tp, "fp_judge_too_lenient": fp, "fn_judge_too_strict": fn, "tn": tn},
        "agreement_rate": round(po, 4),
        "judge_false_positive_rate": round(fpr, 4),
        "cohens_kappa": round(kappa, 4),
        "calibrated_ok": po >= 0.85 and kappa >= 0.65,
        "disagreements": disagreements,
    }


def render_northstar_report_zh(summary: dict[str, Any], *, split: str, target_model: str, run_id: str) -> str:
    """Render concise Chinese diagnostic report with per-stage pass^k & root-cause action table."""
    k_rep = int(summary.get("k_report") or 1)
    metric_parts = [f"`pass@1 = {summary['overall_pass_at_1']*100:.1f}%`"]
    if k_rep > 1:
        metric_parts.append(f"`pass@{k_rep} = {summary['overall_pass_at_k']*100:.1f}%`")
    metric_parts.append(f"**`pass^{k_rep} = {summary['overall_pass_pow_k']*100:.1f}%`**")
    ledger = summary.get("budget_ledger") if isinstance(summary.get("budget_ledger"), dict) else {}
    total_spent = float(ledger.get("spent_cny") or summary["economics"]["total_cost_cny"])
    target_cost = float(summary["economics"]["total_cost_cny"])
    cost_label = (
        f"全链路总费用 `¥{total_spent:.4f}`（被测 `¥{target_cost:.4f}`）"
        if total_spent > target_cost + 1e-6
        else f"总费用 `¥{target_cost:.4f}`"
    )
    lines = [
        f"# InterviewBuddy Tier-1 北极星四阶评测报告 (`{run_id}`)",
        "",
        f"- **数据切分**：`{split}` | **被测模型**：`{target_model}` | **用例数**：{summary['total_cases']}（总 Trial：{summary['total_trials']}）",
        f"- **总指标**：{' · '.join(metric_parts)} · 红线触发：**{summary['redline_fail_count']}**",
        f"- **经济性**：{cost_label} · 总 Token `{summary['economics']['total_tokens']}` · 延迟 P50 `{summary['economics']['latency_ms_p50']} ms` / P95 `{summary['economics']['latency_ms_p95']} ms`",
        "",
        "## 一、四阶核心能力分桶",
        "",
        "| 核心阶段 | 用例数 | `pass@1` | `pass^k` | 红线数 |",
        "|---|---:|---:|---:|---:|",
    ]
    for stage in NORTHSTAR_STAGES:
        st = summary["by_stage"].get(stage) or {}
        lines.append(
            f"| {STAGE_LABELS_ZH[stage]} | {st.get('cases', 0)} | {st.get('pass_at_1', 0)*100:.1f}% | {st.get('pass_pow_k', 0)*100:.1f}% | {st.get('redline_fails', 0)} |"
        )
    tg = summary.get("transfer_learning_gain") or {}
    if tg.get("evaluated_trials"):
        lines.extend(
            [
                "",
                "## 二、阶段 4 教学迁移增益（Pre-test → Unseen Transfer Post-test）",
                f"- 辅导前通过率：`{(tg.get('pre_pass_rate') or 0)*100:.1f}%` → 辅导后换壳新题通过率：`{(tg.get('post_pass_rate') or 0)*100:.1f}%`（**净增益 `{(tg.get('delta_gain') or 0)*100:+.1f}%`**，n={tg['evaluated_trials']}）",
            ]
        )
    mono = summary.get("monotonicity") or {}
    if mono.get("groups_total"):
        lines.extend(
            [
                "",
                "## 三、阶段 2 评分单调性阶梯检验",
                f"- 通过单调性检验组数：`{mono['groups_passed']}/{mono['groups_total']}`",
            ]
        )
    rc = summary.get("root_cause_ranking") or []
    if rc:
        lines.extend(["", "## 四、高频失败根因排行榜（直接指导下一轮 Agent 打磨）", "", "| 根因分桶 | 失败次数 |", "|---|---:|"])
        for row in rc:
            lines.append(f"| `{row['bucket']}` | {row['count']} |")
    rd = summary.get("readability") or {}
    if rd.get("assistant_turns"):
        lines.extend(
            [
                "",
                "## 五、可读性与防截断遥测（STE100 留白监控）",
                f"- 助手回复均值 `{rd['avg_assistant_chars']} 字`（P50 `{rd['p50_assistant_chars']} 字`）· 单段最大长度 P90 `{rd['max_paragraph_chars_p90']} 字` · 长段墙回合 `{rd['dense_wall_turns']}/{rd['assistant_turns']}` · 疑似截断 **`{rd['suspected_truncations']}`**",
            ]
        )
    return "\n".join(lines) + "\n"
