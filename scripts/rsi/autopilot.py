"""Daily Automated RSI Flywheel Orchestrator (`python scripts/rsi/rsi_cli.py autopilot`)."""
from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from scripts.rsi.client import (
    DEFAULT_BLIND_DIR,
    DEFAULT_ECS_CONFIG_PATH,
    DEFAULT_LEDGER_PATH,
    DEFAULT_RUNS_DIR,
    _http_json,
    _resolve_owner_token,
    detect_remote_config,
)
from scripts.rsi.gates import verify_blind_holdout_integrity
from scripts.rsi.ledger import load_ledger, load_today_gate_spend_cny, summarize_ledger
from scripts.rsi.rollout import evaluate_rollout_health
from scripts.rsi.triage import TriageEngine

_UTC8 = timezone(timedelta(hours=8))

_SETUP_INSTRUCTIONS = [
    "在 GitHub Actions Settings -> Secrets and variables -> Actions 中配置：",
    "  - `RSI_OWNER_TOKEN`: Owner 只读/运维 API Token（与服务端 `API_TOKEN` 匹配，严禁提交到仓库）",
    "  - `RSI_BASE_URL`: 生产或测试后端地址（例如 `https://api.example.com` 或未备案直连 `https://<ip>:8443`）",
    "  - 可选 `RSI_WORKSPACE`: 默认工作区 slug；可选 `RSI_INSECURE_IP=true`（仅用于未备案直连 IP 自签证书）",
    "本地运行可将上述变量写入 gitignored `personal/rsi-secrets.local.env`，或用 `--input <pull.json>` 离线验收。",
]


def _render_unconfigured_markdown(report: Mapping[str, Any]) -> str:
    missing = report.get("missing_config") or []
    lines = [
        f"# InterviewBuddy RSI 每日飞轮巡检 · {report['date_utc8']} (`SKIPPED_UNCONFIGURED`)",
        "",
        "> 当前运行环境未配置远程 RSI 凭据/目标地址，已按安全策略优雅跳过拉取（退出码 0，无报错刷屏）。",
        "",
        "## 缺失配置项",
        *[f"- `{item}`" for item in missing],
        "",
        "## 配置指引",
        *_SETUP_INSTRUCTIONS,
        "",
    ]
    return "\n".join(lines)


def render_daily_markdown(report: Mapping[str, Any]) -> str:
    """Render concise Chinese Markdown diagnostic digest for `.agent-runs/rsi/daily/<YYYY-MM-DD>.md`."""
    status = str(report.get("status") or "UNKNOWN")
    if status == "SKIPPED_UNCONFIGURED":
        return _render_unconfigured_markdown(report)

    triage = report.get("triage") or {}
    ing = triage.get("ingestion") or {}
    budget = triage.get("budget") or {}
    rollout = report.get("rollout") or {}
    blind = report.get("blind_holdout") or {}
    ledger = report.get("ledger_summary") or {}
    track_a = triage.get("track_a_bugfix") or []
    track_b = triage.get("track_b_ai_quality") or []
    cooldowns = (triage.get("cooldowns") or {}).get("domains") or {}

    lines = [
        f"# InterviewBuddy RSI 每日飞轮诊断 · {report['date_utc8']} (`{status}`)",
        "",
        f"- **发布版本 (Release SHA)**：`{report.get('current_release_sha') or 'unknown'}`",
        f"- **运行模式**：`{report.get('mode')}`（数据来源：`{report.get('source_bundle') or 'live'}`）",
        f"- **Watchdog 状态**：`{rollout.get('watchdog_status', 'IDLE')}`（活跃实验 `{rollout.get('active_experiments_count', 0)}` / 越线 `{rollout.get('breached_count', 0)}`）",
        f"- **盲测集防火墙 (SHA-256)**：`{'VERIFIED' if blind.get('verified') else 'UNVERIFIED'}`（`{blind.get('reason') or 'manifest ok'}`）",
        f"- **今日门禁预算 (UTC+8)**：`¥{budget.get('spent_today_cny', 0.0):.2f} / ¥{budget.get('daily_budget_cny', 200.0):.2f}`（剩余 `¥{budget.get('remaining_budget_cny', 200.0):.2f}`）",
        "",
        "## 四层飞轮态势总览",
        "| 层级 | 核心指标 | 状态 |",
        "| --- | --- | --- |",
        f"| Layer 1 · 统一信号摄入 | 总信号 `{ing.get('total_signals', 0)}` · 有效 `{ing.get('actionable_signals', 0)}` · 过滤噪声 `{ing.get('filtered_noise_signals', 0)}` | `{ing.get('by_source') or {}}` |",
        f"| Layer 2 · 防抖分诊引擎 | Track A `{triage.get('track_a_total', 0)}` · Track B `{triage.get('track_b_total', 0)}` · 冷却域 `{len(cooldowns)}` | `cooldown={list(cooldowns.keys())}` |",
        f"| Layer 3 · 双轨防作弊门禁 | 账本累计 `{ledger.get('total_runs', 0)}` 次 (`KEEP={ledger.get('by_verdict', {}).get('KEEP', 0)}`) | `blind={'OK' if blind.get('verified') else 'FAIL'}` |",
        f"| Layer 4 · 灰度与 Watchdog | 活跃 `{rollout.get('active_experiments_count', 0)}` · 可推进 `{rollout.get('ready_to_promote_count', 0)}` · 需回滚 `{rollout.get('breached_count', 0)}` | `{rollout.get('watchdog_status', 'IDLE')}` |",
        "",
        "## Track A · 确定性工程修复队列（红绿门禁 + CI 绿灯后可自动合入 `dev`）",
    ]
    if track_a:
        lines.extend([
            "| # | 候选 ID | 来源 | 分类 | 频次 | 优先级 | 摘要 |",
            "| --- | --- | --- | --- | --- | --- | --- |",
        ])
        for idx, item in enumerate(track_a, start=1):
            summary = str(item.get("summary") or "").replace("|", "\\|")[:120]
            lines.append(
                f"| {idx} | `{item['candidate_id']}` | `{item['source']}` | `{item['verdict_class']}` | "
                f"{item.get('occurrence_count', 1)} | {item.get('priority_score', 0)} | {summary} |"
            )
    else:
        lines.append("- 今日无待处理的确定性工程 Bug 候选。")

    lines.extend([
        "",
        "## Track B · AI 质量优化提案（需真模型 Dev + SHA-256 盲测门禁 + 人工审批）",
    ])
    if track_b:
        lines.extend([
            "| # | 候选 ID | 领域 | 层级 | 样本数 | 优先级 | 预算状态 | 摘要 |",
            "| --- | --- | --- | --- | --- | --- | --- | --- |",
        ])
        for idx, item in enumerate(track_b, start=1):
            b_state = "预算耗尽暂停" if item.get("budget_blocked") else "可立项"
            summary = str(item.get("summary") or "").replace("|", "\\|")[:120]
            lines.append(
                f"| {idx} | `{item['candidate_id']}` | `{item['target_domain']}` | `{item['recommended_tier']}` | "
                f"{item.get('occurrence_count', 1)} | {item.get('priority_score', 0)} | {b_state} | {summary} |"
            )
    else:
        lines.append("- 今日无待立项的 AI 质量优化候选（或对应领域已处于防抖冷却中）。")

    lines.extend(["", "## Watchdog 与灰度实验建议"])
    evals = rollout.get("evaluations") or []
    if evals:
        lines.extend([
            "| 实验 | 层级 | 当前阶段 | 灰度样本 | 建议动作 | 说明 |",
            "| --- | --- | --- | --- | --- | --- |",
        ])
        for ev in evals:
            detail = "; ".join(ev.get("reasons") or ev.get("warnings") or ["guardrails_ok"])
            lines.append(
                f"| `{ev.get('slug')}` | `{ev.get('tier')}` | `{ev.get('status')}` | {ev.get('canary_calls', 0)} | "
                f"**{ev.get('recommendation')}** → `{ev.get('recommended_next_status')}` | {detail} |"
            )
    else:
        lines.append("- 当前无运行中的灰度/观测期实验（Watchdog 处于 `IDLE`）。")
    if rollout.get("global_warnings"):
        lines.extend(["", "### 全局告警", *[f"- `{w}`" for w in rollout["global_warnings"]]])
    lines.append("")
    return "\n".join(lines)


def render_github_summary(report: Mapping[str, Any]) -> str:
    """Render concise GitHub Actions Job Summary table."""
    return render_daily_markdown(report)


def _write_outputs(
    report: dict[str, Any],
    *,
    runs_dir: Path,
    github_summary_path: Path | None,
) -> dict[str, Any]:
    daily_dir = runs_dir / "daily"
    daily_dir.mkdir(parents=True, exist_ok=True)
    date_str = str(report["date_utc8"])
    json_path = daily_dir / f"{date_str}.json"
    md_path = daily_dir / f"{date_str}.md"
    markdown = render_daily_markdown(report)
    report["digest_json_path"] = str(json_path)
    report["digest_markdown_path"] = str(md_path)
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    md_path.write_text(markdown, encoding="utf-8")
    if github_summary_path is not None:
        github_summary_path.parent.mkdir(parents=True, exist_ok=True)
        with github_summary_path.open("a", encoding="utf-8", newline="\n") as fh:
            fh.write(render_github_summary(report) + "\n")
    return report


def run_daily_autopilot(
    *,
    mode: str = "daily",
    days: int = 7,
    limit: int = 50,
    top_k: int = 5,
    daily_budget_cny: float = 200.0,
    input_path: Path | None = None,
    base_url: str | None = None,
    token_env: str = "INTERVIEWBUDDY_OWNER_TOKEN",
    workspace: str | None = None,
    runs_dir: Path = DEFAULT_RUNS_DIR,
    ledger_path: Path = DEFAULT_LEDGER_PATH,
    spend_log_path: Path | None = None,
    blind_dir: Path = DEFAULT_BLIND_DIR,
    ecs_config_path: Path = DEFAULT_ECS_CONFIG_PATH,
    github_summary_path: Path | None = None,
    fail_on_watchdog_breach: bool = False,
    dry_run: bool = False,
    date_str: str | None = None,
) -> dict[str, Any]:
    """Execute one daily automated RSI flywheel pass (pull -> unified triage -> watchdog -> digest)."""
    now_utc = datetime.now(timezone.utc)
    day_utc8 = date_str or now_utc.astimezone(_UTC8).strftime("%Y-%m-%d")
    effective_dry_run = dry_run or mode == "dry-run"
    ledger_entries = load_ledger(ledger_path)
    ledger_summary = summarize_ledger(ledger_entries)
    blind_status = verify_blind_holdout_integrity(blind_dir)
    resolved_spend_log = spend_log_path or (runs_dir / "gate_spend.jsonl")
    spent_today = load_today_gate_spend_cny(resolved_spend_log, now=now_utc)

    source_bundle_str: str | None = None
    bundle: dict[str, Any] | None = None

    if input_path is not None:
        bundle = json.loads(input_path.read_text(encoding="utf-8"))
        source_bundle_str = str(input_path)
    else:
        cfg = detect_remote_config(
            explicit_base_url=base_url,
            token_env=token_env,
            ecs_config_path=ecs_config_path,
        )
        if not cfg["configured"]:
            receipt: dict[str, Any] = {
                "schema": "interviewbuddy.rsi_daily_autopilot.v1",
                "status": "SKIPPED_UNCONFIGURED",
                "exit_code": 0,
                "date_utc8": day_utc8,
                "generated_at": now_utc.isoformat(),
                "mode": mode,
                "dry_run": effective_dry_run,
                "missing_config": cfg["missing"],
                "setup_instructions": _SETUP_INSTRUCTIONS,
                "ledger_summary": ledger_summary,
                "blind_holdout": blind_status,
                "actionable_count": 0,
            }
            return _write_outputs(receipt, runs_dir=runs_dir, github_summary_path=github_summary_path)

        token = _resolve_owner_token(token_env)
        target_base = str(cfg["resolved_url"])
        params = urlencode({"days": days, "limit": limit})
        pull_url = f"{target_base}/api/v1/ops/rsi/pull?{params}"
        try:
            bundle = _http_json("GET", pull_url, token=token, workspace=workspace, timeout=45)
        except Exception as exc:
            err_receipt: dict[str, Any] = {
                "schema": "interviewbuddy.rsi_daily_autopilot.v1",
                "status": "PULL_ERROR",
                "exit_code": 1,
                "date_utc8": day_utc8,
                "generated_at": now_utc.isoformat(),
                "mode": mode,
                "dry_run": effective_dry_run,
                "error": f"{type(exc).__name__}: {str(exc)[:400]}",
                "ledger_summary": ledger_summary,
                "blind_holdout": blind_status,
                "actionable_count": 0,
            }
            return _write_outputs(err_receipt, runs_dir=runs_dir, github_summary_path=github_summary_path)

        if not effective_dry_run:
            pulls_dir = runs_dir / "pulls"
            pulls_dir.mkdir(parents=True, exist_ok=True)
            ts_slug = now_utc.strftime("%Y%m%dT%H%M%SZ")
            pull_file = pulls_dir / f"pull-{ts_slug}.json"
            pull_file.write_text(json.dumps(bundle, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            source_bundle_str = str(pull_file)
        else:
            source_bundle_str = f"live-dry-run:{target_base}"

    assert bundle is not None
    engine = TriageEngine(
        ledger_entries,
        daily_budget_cny=daily_budget_cny,
        spent_today_cny=spent_today,
    )
    triage_result = engine.triage_all(bundle, top_k=top_k)
    rollout_health = evaluate_rollout_health(bundle.get("rsi_overview"), now=now_utc)

    watchdog_breached = rollout_health["watchdog_status"] == "BREACHED"
    actionable_count = int(triage_result["track_a_total"]) + int(triage_result["track_b_total"])
    if watchdog_breached:
        status = "WATCHDOG_BREACHED"
    elif actionable_count > 0:
        status = "ACTIONABLE_CANDIDATES_FOUND"
    else:
        status = "HEALTHY_NO_ACTION"

    exit_code = 3 if (fail_on_watchdog_breach and watchdog_breached) else 0
    report: dict[str, Any] = {
        "schema": "interviewbuddy.rsi_daily_autopilot.v1",
        "status": status,
        "exit_code": exit_code,
        "date_utc8": day_utc8,
        "generated_at": now_utc.isoformat(),
        "mode": mode,
        "dry_run": effective_dry_run,
        "source_bundle": source_bundle_str,
        "current_release_sha": bundle.get("current_release_sha"),
        "actionable_count": actionable_count,
        "track_a_count": triage_result["track_a_total"],
        "track_b_count": triage_result["track_b_total"],
        "triage": triage_result,
        "rollout": rollout_health,
        "blind_holdout": blind_status,
        "ledger_summary": ledger_summary,
    }
    return _write_outputs(report, runs_dir=runs_dir, github_summary_path=github_summary_path)
