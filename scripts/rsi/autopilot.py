"""Daily Automated RSI Flywheel Orchestrator (`python scripts/rsi/rsi_cli.py autopilot`)."""
from __future__ import annotations

import json
import re
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlencode, urlparse

from scripts.rsi.client import (
    DEFAULT_BLIND_DIR,
    DEFAULT_ECS_CONFIG_PATH,
    DEFAULT_LEDGER_PATH,
    DEFAULT_RUNS_DIR,
    _http_json,
    _resolve_owner_token,
    detect_remote_config,
    redact_obj,
    redact_text,
    resolve_workspace,
    safe_int,
)
from scripts.rsi.gates import verify_blind_holdout_integrity
from scripts.rsi.ledger import load_ledger, load_today_gate_spend_cny, summarize_ledger
from scripts.rsi.rollout import evaluate_rollout_health
from scripts.rsi.triage import TriageEngine

_UTC8 = timezone(timedelta(hours=8))
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_MENTION_RE = re.compile(r"@([A-Za-z0-9_\-])")

_SETUP_INSTRUCTIONS = [
    "在 GitHub Actions Settings -> Secrets and variables -> Actions 中配置：",
    "  - `RSI_OWNER_TOKEN`: Owner 只读/运维 API Token（与服务端 `API_TOKEN` 匹配，严禁提交到仓库）",
    "  - `RSI_BASE_URL`: 生产或测试后端地址（例如 `https://api.example.com` 或未备案直连 `https://<ip>:8443`）",
    "  - 可选 `RSI_WORKSPACE`: 默认工作区 slug；可选 `RSI_INSECURE_IP=true`（仅用于未备案直连 IP 自签证书）",
    "本地运行可将上述变量写入 gitignored `personal/rsi-secrets.local.env`，或用 `--input <pull.json>` 离线验收。",
]


def _validate_date_str(date_str: str | None, *, now_utc: datetime) -> str:
    if date_str is None:
        return now_utc.astimezone(_UTC8).strftime("%Y-%m-%d")
    cleaned = str(date_str).strip()
    if not _DATE_RE.fullmatch(cleaned):
        raise ValueError(f"Invalid --date format (expected YYYY-MM-DD): {cleaned!r}")
    return cleaned


def _sanitize_md_cell(value: Any, *, max_len: int = 120) -> str:
    """Escape untrusted telemetry/user feedback before rendering into Markdown/GitHub Issues."""
    text = redact_text(str(value if value is not None else ""), max_len=max_len * 2)
    text = re.sub(r"[\r\n\t]+", " ", text).strip()
    if len(text) > max_len:
        text = text[:max_len] + "…"
    text = _MENTION_RE.sub("@\u200b\\1", text)
    for src, dst in (("\\", "\\\\"), ("|", "\\|"), ("`", "\\`"), ("<", "&lt;"), (">", "&gt;"), ("[", "\\["), ("]", "\\]")):
        text = text.replace(src, dst)
    return text


def _render_unconfigured_markdown(report: Mapping[str, Any]) -> str:
    missing = report.get("missing_config") or []
    lines = [
        f"# InterviewBuddy RSI 每日飞轮巡检 · {_sanitize_md_cell(report.get('date_utc8'), max_len=24)} (`SKIPPED_UNCONFIGURED`)",
        "",
        "> 当前运行环境未配置远程 RSI 凭据/目标地址，已按安全策略优雅跳过拉取（退出码 0，无报错刷屏）。",
        "",
        "## 缺失配置项",
        *[f"- `{_sanitize_md_cell(item, max_len=140)}`" for item in missing],
        "",
        "## 配置指引",
        *_SETUP_INSTRUCTIONS,
        "",
    ]
    return "\n".join(lines)


def _render_error_markdown(report: Mapping[str, Any]) -> str:
    status = _sanitize_md_cell(report.get("status") or "PULL_ERROR", max_len=32)
    err_msg = _sanitize_md_cell(report.get("error") or "unknown error", max_len=320)
    blind = report.get("blind_holdout") or {}
    lines = [
        f"# InterviewBuddy RSI 每日飞轮异常 · {_sanitize_md_cell(report.get('date_utc8'), max_len=24)} (`{status}`)",
        "",
        f"> 本次自动巡检未能完成数据拉取/解析（退出码 `{report.get('exit_code', 1)}`），未生成待修队列。",
        "",
        f"- **错误摘要（已脱敏）**：{err_msg}",
        f"- **运行模式**：`{_sanitize_md_cell(report.get('mode'), max_len=32)}`",
        f"- **盲测集防火墙 (SHA-256)**：`{_sanitize_md_cell(blind.get('status') or ('VERIFIED' if blind.get('verified') else 'UNVERIFIED'), max_len=32)}`",
        "",
        "## 排查建议",
        "- 检查 `RSI_BASE_URL` 连通性、ECS 后端 `/healthz` 与 Owner Token 是否有效/未过期。",
        "- 如需本地复现，请使用 `python scripts/rsi/rsi_cli.py autopilot --input <pull.json> --dry-run`。",
        "",
    ]
    return "\n".join(lines)


def render_daily_markdown(report: Mapping[str, Any]) -> str:
    """Render concise, injection-safe Chinese Markdown digest for `.agent-runs/rsi/daily/<YYYY-MM-DD>.md`."""
    status = str(report.get("status") or "UNKNOWN")
    if status == "SKIPPED_UNCONFIGURED":
        return _render_unconfigured_markdown(report)
    if status in {"PULL_ERROR", "INPUT_ERROR"}:
        return _render_error_markdown(report)

    triage = report.get("triage") or {}
    ing = triage.get("ingestion") or {}
    budget = triage.get("budget") or {}
    rollout = report.get("rollout") or {}
    blind = report.get("blind_holdout") or {}
    ledger = report.get("ledger_summary") or {}
    track_a = triage.get("track_a_bugfix") or []
    track_b = triage.get("track_b_ai_quality") or []
    cooldowns = (triage.get("cooldowns") or {}).get("domains") or {}
    blind_state = _sanitize_md_cell(blind.get("status") or ("VERIFIED" if blind.get("verified") else "UNVERIFIED"), max_len=32)

    lines = [
        f"# InterviewBuddy RSI 每日飞轮诊断 · {_sanitize_md_cell(report.get('date_utc8'), max_len=24)} (`{_sanitize_md_cell(status, max_len=40)}`)",
        "",
        f"- **发布版本 (Release SHA)**：`{_sanitize_md_cell(report.get('current_release_sha') or 'unknown', max_len=48)}`",
        f"- **运行模式**：`{_sanitize_md_cell(report.get('mode'), max_len=32)}`（数据来源：`{_sanitize_md_cell(report.get('source_bundle') or 'live', max_len=140)}`）",
        f"- **Watchdog 状态**：`{_sanitize_md_cell(rollout.get('watchdog_status', 'IDLE'), max_len=24)}`（活跃实验 `{rollout.get('active_experiments_count', 0)}` / 越线 `{rollout.get('breached_count', 0)}`）",
        f"- **盲测集防火墙 (SHA-256)**：`{blind_state}`（`{_sanitize_md_cell(blind.get('reason') or 'manifest ok', max_len=80)}`）",
        f"- **今日门禁预算 (UTC+8)**：`¥{float(budget.get('spent_today_cny') or 0.0):.2f} / ¥{float(budget.get('daily_budget_cny') or 200.0):.2f}`（剩余 `¥{float(budget.get('remaining_budget_cny') or 0.0):.2f}`）",
        "",
        "## 四层飞轮态势总览",
        "| 层级 | 核心指标 | 状态 |",
        "| --- | --- | --- |",
        f"| Layer 1 · 统一信号摄入 | 总信号 `{ing.get('total_signals', 0)}` · 有效 `{ing.get('actionable_signals', 0)}` · 过滤噪声 `{ing.get('filtered_noise_signals', 0)}` | {_sanitize_md_cell(ing.get('by_source') or {}, max_len=120)} |",
        f"| Layer 2 · 防抖分诊引擎 | Track A `{triage.get('track_a_total', 0)}` · Track B `{triage.get('track_b_total', 0)}` · 冷却域 `{len(cooldowns)}` | {_sanitize_md_cell(list(cooldowns.keys()), max_len=100)} |",
        f"| Layer 3 · 双轨防作弊门禁 | 账本累计 `{ledger.get('total_runs', 0)}` 次 (`KEEP={ledger.get('by_verdict', {}).get('KEEP', 0)}`) | `{blind_state}` |",
        f"| Layer 4 · 灰度与 Watchdog | 活跃 `{rollout.get('active_experiments_count', 0)}` · 可推进 `{rollout.get('ready_to_promote_count', 0)}` · 需回滚 `{rollout.get('breached_count', 0)}` | `{_sanitize_md_cell(rollout.get('watchdog_status', 'IDLE'), max_len=24)}` |",
        "",
        "## Track A · 确定性工程修复队列（红绿门禁 + CI 绿灯后可自动合入 `dev`）",
    ]
    if track_a:
        lines.extend(["| # | 候选 ID | 来源 | 分类 | 频次 | 优先级 | 摘要 |", "| --- | --- | --- | --- | --- | --- | --- |"])
        for idx, item in enumerate(track_a, start=1):
            lines.append(
                f"| {idx} | `{_sanitize_md_cell(item.get('candidate_id'), max_len=64)}` | `{_sanitize_md_cell(item.get('source'), max_len=32)}` | "
                f"`{_sanitize_md_cell(item.get('verdict_class'), max_len=40)}` | {item.get('occurrence_count', 1)} | {item.get('priority_score', 0)} | "
                f"{_sanitize_md_cell(item.get('summary'), max_len=120)} |"
            )
    else:
        lines.append("- 今日无待处理的确定性工程 Bug 候选。")

    recent_prior = triage.get("recent_prior_release") or []
    if recent_prior:
        lines.extend([
            "",
            "## 近期前版未修复告警（72h 内前版出现，新发布尚未复现）",
            "| # | 候选 ID | 来源 | 分类 | 前版 SHA | 频次 | 摘要 |",
            "| --- | --- | --- | --- | --- | --- | --- |",
        ])
        for idx, item in enumerate(recent_prior, start=1):
            shas = ",".join(str(s) for s in (item.get("release_shas") or [])[:2]) or "-"
            lines.append(
                f"| {idx} | `{_sanitize_md_cell(item.get('candidate_id'), max_len=64)}` | `{_sanitize_md_cell(item.get('source'), max_len=32)}` | "
                f"`{_sanitize_md_cell(item.get('verdict_class'), max_len=40)}` | `{_sanitize_md_cell(shas, max_len=32)}` | "
                f"{safe_int(item.get('occurrence_count'), 1)} | {_sanitize_md_cell(item.get('summary'), max_len=120)} |"
            )

    lines.extend(["", "## Track B · AI 质量优化提案（需真模型 Dev + SHA-256 盲测门禁 + 人工审批）"])
    if track_b:
        lines.extend(["| # | 候选 ID | 领域 | 层级 | 样本数 | 优先级 | 门禁资格 | 摘要 |", "| --- | --- | --- | --- | --- | --- | --- | --- |"])
        for idx, item in enumerate(track_b, start=1):
            if item.get("blind_blocked"):
                b_state = "盲测未校验暂停"
            elif item.get("budget_blocked"):
                b_state = "预算耗尽暂停"
            else:
                b_state = "可立项"
            lines.append(
                f"| {idx} | `{_sanitize_md_cell(item.get('candidate_id'), max_len=64)}` | `{_sanitize_md_cell(item.get('target_domain'), max_len=24)}` | "
                f"`{_sanitize_md_cell(item.get('recommended_tier'), max_len=24)}` | {item.get('occurrence_count', 1)} | {item.get('priority_score', 0)} | "
                f"{b_state} | {_sanitize_md_cell(item.get('summary'), max_len=120)} |"
            )
    else:
        lines.append("- 今日无待立项的 AI 质量优化候选（或对应领域已处于防抖冷却中）。")

    lines.extend(["", "## Watchdog 与灰度实验建议"])
    evals = rollout.get("evaluations") or []
    if evals:
        lines.extend(["| 实验 | 层级 | 当前阶段 | 灰度样本 | 建议动作 | 说明 |", "| --- | --- | --- | --- | --- | --- |"])
        for ev in evals:
            detail = "; ".join(str(x) for x in (ev.get("reasons") or ev.get("warnings") or ["guardrails_ok"]))
            lines.append(
                f"| `{_sanitize_md_cell(ev.get('slug'), max_len=64)}` | `{_sanitize_md_cell(ev.get('tier'), max_len=24)}` | "
                f"`{_sanitize_md_cell(ev.get('status'), max_len=24)}` | {ev.get('canary_calls', 0)} | "
                f"**{_sanitize_md_cell(ev.get('recommendation'), max_len=24)}** → `{_sanitize_md_cell(ev.get('recommended_next_status'), max_len=24)}` | "
                f"{_sanitize_md_cell(detail, max_len=140)} |"
            )
    else:
        lines.append("- 当前无运行中的灰度/观测期实验（Watchdog 处于 `IDLE`）。")
    if rollout.get("global_warnings"):
        lines.extend(["", "### 全局告警", *[f"- `{_sanitize_md_cell(w, max_len=140)}`" for w in rollout["global_warnings"]]])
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

    safe_report = redact_obj(report)
    safe_report["digest_json_path"] = str(json_path)
    safe_report["digest_markdown_path"] = str(md_path)
    markdown = render_daily_markdown(safe_report)
    json_path.write_text(json.dumps(safe_report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    md_path.write_text(markdown, encoding="utf-8")
    if github_summary_path is not None:
        github_summary_path.parent.mkdir(parents=True, exist_ok=True)
        with github_summary_path.open("a", encoding="utf-8", newline="\n") as fh:
            fh.write(render_github_summary(safe_report) + "\n")
    return safe_report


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
    day_utc8 = _validate_date_str(date_str, now_utc=now_utc)
    effective_dry_run = dry_run or mode == "dry-run"
    resolved_ws = resolve_workspace(workspace)
    ledger_entries = load_ledger(ledger_path)
    ledger_summary = summarize_ledger(ledger_entries)
    blind_status = verify_blind_holdout_integrity(blind_dir)
    resolved_spend_log = spend_log_path or (runs_dir / "gate_spend.jsonl")
    spent_today = load_today_gate_spend_cny(resolved_spend_log, now=now_utc)

    source_bundle_str: str | None = None
    bundle: dict[str, Any] | None = None

    if input_path is not None:
        try:
            loaded = json.loads(input_path.read_text(encoding="utf-8-sig", errors="replace"))
            if not isinstance(loaded, dict):
                raise ValueError(f"Expected JSON object in pull bundle, got {type(loaded).__name__}")
            bundle = loaded
            source_bundle_str = str(input_path)
        except (OSError, json.JSONDecodeError, ValueError) as exc:
            err_receipt: dict[str, Any] = {
                "schema": "interviewbuddy.rsi_daily_autopilot.v1",
                "status": "INPUT_ERROR",
                "exit_code": 1,
                "date_utc8": day_utc8,
                "generated_at": now_utc.isoformat(),
                "mode": mode,
                "dry_run": effective_dry_run,
                "error": redact_text(f"{type(exc).__name__}: {exc}", max_len=400),
                "ledger_summary": ledger_summary,
                "blind_holdout": blind_status,
                "actionable_count": 0,
            }
            return _write_outputs(err_receipt, runs_dir=runs_dir, github_summary_path=github_summary_path)
    else:
        cfg = detect_remote_config(explicit_base_url=base_url, token_env=token_env, ecs_config_path=ecs_config_path)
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
            bundle = _http_json(
                "GET", pull_url, token=token, workspace=resolved_ws, timeout=45, ecs_config_path=ecs_config_path
            )
        except Exception as exc:
            raw_err = f"{type(exc).__name__}: {exc}".replace(target_base, "[REDACTED_BASE_URL]")
            parsed_target = urlparse(target_base)
            for host_tok in (parsed_target.netloc, parsed_target.hostname):
                if host_tok:
                    raw_err = re.sub(re.escape(host_tok), "[REDACTED_HOST]", raw_err, flags=re.IGNORECASE)
            err_receipt = {
                "schema": "interviewbuddy.rsi_daily_autopilot.v1",
                "status": "PULL_ERROR",
                "exit_code": 1,
                "date_utc8": day_utc8,
                "generated_at": now_utc.isoformat(),
                "mode": mode,
                "dry_run": effective_dry_run,
                "error": redact_text(raw_err, max_len=400),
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
            pull_file.write_text(json.dumps(redact_obj(bundle), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            source_bundle_str = str(pull_file)
        else:
            source_bundle_str = "live-dry-run"

    assert bundle is not None
    engine = TriageEngine(ledger_entries, daily_budget_cny=daily_budget_cny, spent_today_cny=spent_today)
    triage_result = engine.triage_all(bundle, top_k=top_k, blind_verified=bool(blind_status["verified"]))
    rollout_health = evaluate_rollout_health(bundle.get("rsi_overview"), now=now_utc)
    if blind_status.get("status") == "HASH_MISMATCH":
        rollout_health["global_warnings"].append("blind_holdout_unverified:HASH_MISMATCH")
        if rollout_health["watchdog_status"] in {"IDLE", "HEALTHY"}:
            rollout_health["watchdog_status"] = "WARNING"

    watchdog_breached = rollout_health["watchdog_status"] == "BREACHED"
    actionable_count = int(triage_result["track_a_total"]) + int(triage_result["track_b_total"])
    if watchdog_breached:
        status = "WATCHDOG_BREACHED"
    elif blind_status.get("status") == "HASH_MISMATCH":
        status = "BLIND_HOLDOUT_MISMATCH"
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
