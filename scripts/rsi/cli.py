"""Clean argparse router & command handlers for the 4-layer InterviewBuddy RSI CLI."""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from scripts.rsi.autopilot import run_daily_autopilot
from scripts.rsi.classifiers import _TERMINAL_FEEDBACK_DB_STATUSES
from scripts.rsi.client import (
    DEFAULT_BLIND_DIR,
    DEFAULT_DEV_CASES_PATH,
    DEFAULT_ECS_CONFIG_PATH,
    DEFAULT_LEDGER_PATH,
    DEFAULT_RUNS_DIR,
    _http_json,
    _resolve_owner_token,
    discover_base_url,
    load_local_secrets_env,
    resolve_workspace,
)
from scripts.rsi.gates import (
    evaluate_track_a_bugfix_gate,
    extract_gate_passthrough,
    promote_bad_cases,
    run_track_b_ai_quality_gate,
)
from scripts.rsi.ledger import (
    append_ledger_entry,
    compute_cooldown_domains,
    load_ledger,
    load_queue_file,
    load_today_gate_spend_cny,
    mark_queue_item_completed,
    save_queue_file,
    summarize_ledger,
)
from scripts.rsi.rollout import create_experiment, evaluate_rollout_health, list_experiments, transition_experiment
from scripts.rsi.signals import resolve_latest_pull_bundle
from scripts.rsi.triage import (
    build_optimization_queue,
    pop_next_queue_item,
    triage_all,
    triage_error_clusters,
    triage_pull_bundle,
    triage_tool_call_clusters,
    triage_user_feedback,
)


def _configure_utf8_streams() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconf = getattr(stream, "reconfigure", None)
        if callable(reconf):
            try:
                reconf(encoding="utf-8", errors="replace")
            except Exception:
                pass


def _dump(payload: Any) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def _read_json_file(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8-sig", errors="replace"))
    if not isinstance(data, dict):
        raise SystemExit(f"Expected JSON object in {path}, got {type(data).__name__}")
    return data


def cmd_pull(args: argparse.Namespace) -> int:
    base_url = discover_base_url(args.base_url)
    token = _resolve_owner_token(args.token_env)
    workspace = resolve_workspace(args.workspace)
    cursor_path = args.runs_dir / "cursor.json"
    since = args.since
    if since is None and not args.no_cursor and cursor_path.is_file():
        try:
            since = json.loads(cursor_path.read_text(encoding="utf-8-sig", errors="replace")).get("next_cursor")
        except Exception:
            since = None

    params: dict[str, Any] = {"days": args.days, "limit": args.limit}
    if since:
        params["since"] = since
    bundle = _http_json("GET", f"{base_url}/api/v1/ops/rsi/pull?{urlencode(params)}", token=token, workspace=workspace)

    pulls_dir = args.runs_dir / "pulls"
    pulls_dir.mkdir(parents=True, exist_ok=True)
    out_path = args.output or (pulls_dir / f"pull-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}.json")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(bundle, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    if bundle.get("next_cursor") and not args.no_cursor:
        cursor_path.parent.mkdir(parents=True, exist_ok=True)
        cursor_path.write_text(
            json.dumps({"next_cursor": bundle["next_cursor"], "updated_at": datetime.now(timezone.utc).isoformat()}, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    user_fb = bundle.get("user_feedback") or []
    pending_fb = [i for i in user_fb if isinstance(i, Mapping) and str(i.get("status") or "NEW").upper() not in _TERMINAL_FEEDBACK_DB_STATUSES]
    tool_sum = bundle.get("tool_reliability_summary") if isinstance(bundle.get("tool_reliability_summary"), Mapping) else {}
    _dump({
        "ok": True,
        "saved_to": str(out_path),
        "bad_case_count": len(bundle.get("bad_cases") or []),
        "error_cluster_count": len(bundle.get("error_clusters") or []),
        "tool_call_cluster_count": len(bundle.get("tool_call_clusters") or []),
        "tool_actionable_first_pass_rate": tool_sum.get("actionable_first_pass_rate"),
        "user_feedback_count": len(user_fb),
        "pending_user_feedback_count": len(pending_fb),
        "next_cursor": bundle.get("next_cursor"),
        "current_release_sha": bundle.get("current_release_sha"),
    })
    return 0


def _run_triage_cmd(args: argparse.Namespace, fn, **extra_kwargs: Any) -> int:
    input_path = resolve_latest_pull_bundle(args.input, args.runs_dir)
    bundle = _read_json_file(input_path)
    result = fn(bundle, ledger_entries=load_ledger(args.ledger), top_k=args.top_k, **extra_kwargs)
    result["source_bundle"] = str(input_path)
    _dump(result)
    return 0


def cmd_triage(args: argparse.Namespace) -> int:
    return _run_triage_cmd(args, triage_pull_bundle, distinct_domains=bool(getattr(args, "distinct_domains", False)))


def cmd_triage_errors(args: argparse.Namespace) -> int:
    return _run_triage_cmd(args, triage_error_clusters, include_noise=bool(args.include_noise))


def cmd_triage_tools(args: argparse.Namespace) -> int:
    return _run_triage_cmd(args, triage_tool_call_clusters, include_expected=bool(args.include_expected))


def cmd_triage_feedback(args: argparse.Namespace) -> int:
    return _run_triage_cmd(args, triage_user_feedback, include_resolved=bool(args.include_resolved))


def cmd_triage_all(args: argparse.Namespace) -> int:
    spend_log = args.spend_log or (args.runs_dir / "gate_spend.jsonl")
    return _run_triage_cmd(
        args,
        triage_all,
        daily_budget_cny=args.daily_budget_cny,
        spent_today_cny=load_today_gate_spend_cny(spend_log),
    )


def cmd_feedback(args: argparse.Namespace) -> int:
    base_url, token, workspace = discover_base_url(args.base_url), _resolve_owner_token(args.token_env), resolve_workspace(args.workspace)
    if args.feedback_action == "list":
        params = urlencode({"status": args.status, "limit": args.limit})
        _dump(_http_json("GET", f"{base_url}/api/v1/ops/eval/feedback-snapshots?{params}", token=token, workspace=workspace))
        return 0
    if args.feedback_action == "resolve":
        body: dict[str, Any] = {"status": args.status}
        if args.run_id:
            body["resolved_run_id"] = args.run_id
        if args.branch:
            body["resolved_branch"] = args.branch
        if args.note:
            body["resolved_note"] = args.note
        updated = [
            _http_json("PATCH", f"{base_url}/api/v1/ops/eval/feedback-snapshots/{int(sid)}", token=token, workspace=workspace, body=body)
            for sid in dict.fromkeys(args.snapshot_id)
        ]
        _dump({"ok": True, "updated": updated})
        return 0
    return 1


def cmd_bugfix_gate(args: argparse.Namespace) -> int:
    result = evaluate_track_a_bugfix_gate(
        fingerprint=args.fingerprint,
        evidence_file=args.evidence_file,
        repro_before_exit=args.repro_before_exit,
        repro_before_tests=args.repro_before_tests,
        repro_cmd=args.repro_cmd,
        regression_cmd=args.regression_cmd,
        web_check=bool(args.web_check),
        diff_base=args.diff_base,
        diff_files=args.diff_file,
    )
    encoded = json.dumps(result, ensure_ascii=False, indent=2)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(encoded + "\n", encoding="utf-8")
    print(encoded)
    return 0 if result["keep"] else 2


def cmd_promote_badcase(args: argparse.Namespace) -> int:
    bundle = _read_json_file(args.input)
    only_keys = set(args.case_key) if args.case_key else None
    _dump(promote_bad_cases(bundle.get("bad_cases") or [], dev_cases_path=args.dev_cases, only_case_keys=only_keys))
    return 0


def cmd_gate(args: argparse.Namespace) -> int:
    return run_track_b_ai_quality_gate(args.gate_args)


def cmd_experiment(args: argparse.Namespace) -> int:
    base_url, token, workspace = discover_base_url(args.base_url), _resolve_owner_token(args.token_env), resolve_workspace(args.workspace)
    if args.exp_action == "list":
        _dump(list_experiments(base_url=base_url, token=token, workspace=workspace))
        return 0
    if args.exp_action == "create":
        payload = _read_json_file(args.payload_file)
        _dump(create_experiment(payload, base_url=base_url, token=token, workspace=workspace))
        return 0
    if args.exp_action == "transition":
        _dump(
            transition_experiment(
                args.exp_id,
                args.target_status,
                reason=args.reason,
                confirm=bool(args.confirm),
                base_url=base_url,
                token=token,
                workspace=workspace,
            )
        )
        return 0
    return 1


def cmd_rollout_check(args: argparse.Namespace) -> int:
    input_path = resolve_latest_pull_bundle(args.input, args.runs_dir)
    bundle = _read_json_file(input_path)
    health = evaluate_rollout_health(bundle.get("rsi_overview"))
    health["source_bundle"] = str(input_path)
    _dump(health)
    return 3 if (args.fail_on_breach and health["watchdog_status"] == "BREACHED") else 0


def cmd_queue(args: argparse.Namespace) -> int:
    queue_path = args.queue_file or (args.runs_dir / "queue.json")
    spend_log = args.spend_log or (args.runs_dir / "gate_spend.jsonl")
    ledger = load_ledger(args.ledger)

    if args.queue_action == "init":
        input_path = resolve_latest_pull_bundle(args.input, args.runs_dir)
        q = build_optimization_queue(
            _read_json_file(input_path),
            ledger_entries=ledger,
            max_items=args.max_items,
            daily_budget_cny=args.daily_budget_cny,
            source_bundle=str(input_path),
        )
        save_queue_file(queue_path, q)
        _dump(q)
        return 0

    if not queue_path.is_file():
        raise SystemExit(f"Queue file not found: {queue_path}. Run `rsi_cli.py queue init` first.")
    q = load_queue_file(queue_path)

    if args.queue_action == "next":
        res = pop_next_queue_item(q, ledger_entries=ledger, spent_today_cny=load_today_gate_spend_cny(spend_log))
        save_queue_file(queue_path, q)
        _dump(res)
        return 0 if res["status"] == "READY" else 2

    if args.queue_action == "complete":
        updated = mark_queue_item_completed(
            q,
            item_index=args.item_index,
            verdict=args.verdict,
            branch=args.branch or "",
            report_path=args.report or "",
            cost_cny=args.cost_cny or 0.0,
            notes=args.notes or "",
        )
        save_queue_file(queue_path, q)
        _dump(updated)
        return 0

    spent = load_today_gate_spend_cny(spend_log)
    cap = float(q.get("daily_budget_cny") or 200.0)
    by_status = Counter(str(i.get("status") or "") for i in (q.get("items") or []))
    _dump({
        "batch_id": q.get("batch_id"),
        "queue_file": str(queue_path),
        "total_items": len(q.get("items") or []),
        "by_status": dict(by_status),
        "spent_today_cny": spent,
        "remaining_budget_cny": round(max(0.0, cap - spent), 4),
        "items": q.get("items") or [],
    })
    return 0


def cmd_ledger(args: argparse.Namespace) -> int:
    if args.ledger_action == "append":
        metrics = json.loads(args.metrics_json) if args.metrics_json else {}
        rec = append_ledger_entry(
            {
                "run_id": args.run_id,
                "tier": args.tier,
                "target_domain": args.domain,
                "hypothesis": args.hypothesis,
                "branch": args.branch,
                "verdict": args.verdict,
                "release_sha": args.release_sha,
                "experiment_id": args.experiment_id,
                "error_fingerprint": args.error_fingerprint,
                "feedback_ids": list(args.feedback_id or []),
                "metrics": metrics,
                "notes": args.notes or "",
            },
            ledger_path=args.ledger,
        )
        _dump(rec)
        return 0

    entries = load_ledger(args.ledger)
    if args.ledger_action == "check-cooldown":
        cooldowns = compute_cooldown_domains(entries)
        dom = args.domain.strip().lower()
        in_cd = dom in cooldowns
        _dump({"domain": dom, "in_cooldown": in_cd, "reason": cooldowns.get(dom)})
        return 2 if in_cd else 0

    _dump(summarize_ledger(entries))
    return 0


def cmd_autopilot(args: argparse.Namespace) -> int:
    report = run_daily_autopilot(
        mode=args.mode,
        days=args.days,
        limit=args.limit,
        top_k=args.top_k,
        daily_budget_cny=args.daily_budget_cny,
        input_path=args.input,
        base_url=args.base_url,
        token_env=args.token_env,
        workspace=resolve_workspace(args.workspace),
        runs_dir=args.runs_dir,
        ledger_path=args.ledger,
        spend_log_path=args.spend_log,
        blind_dir=args.blind_dir,
        ecs_config_path=args.ecs_config,
        github_summary_path=args.github_summary,
        fail_on_watchdog_breach=bool(args.fail_on_watchdog_breach),
        dry_run=bool(args.dry_run),
        date_str=args.date,
    )
    _dump(report)
    return int(report.get("exit_code", 0))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="InterviewBuddy 4-Layer Zero-Secret RSI CLI")
    parser.add_argument("--base-url", default=None)
    parser.add_argument("--token-env", default="INTERVIEWBUDDY_OWNER_TOKEN")
    parser.add_argument("--workspace", default=None)
    parser.add_argument("--runs-dir", type=Path, default=DEFAULT_RUNS_DIR)
    parser.add_argument("--ledger", type=Path, default=DEFAULT_LEDGER_PATH)
    sub = parser.add_subparsers(dest="command", required=True)

    p_pull = sub.add_parser("pull", help="Pull redacted telemetry & bad cases incrementally")
    p_pull.add_argument("--days", type=int, default=14)
    p_pull.add_argument("--limit", type=int, default=50)
    p_pull.add_argument("--since", default=None)
    p_pull.add_argument("--no-cursor", action="store_true")
    p_pull.add_argument("--output", type=Path, default=None)
    p_pull.set_defaults(func=cmd_pull)

    p_tri = sub.add_parser("triage", help="Cluster bad cases and propose Top-K hypotheses")
    p_tri.add_argument("--input", type=Path, default=None)
    p_tri.add_argument("--top-k", type=int, default=3)
    p_tri.add_argument("--distinct-domains", action="store_true")
    p_tri.set_defaults(func=cmd_triage)

    p_te = sub.add_parser("triage-errors", help="Classify system error clusters into real bugs vs noise")
    p_te.add_argument("--input", type=Path, default=None)
    p_te.add_argument("--top-k", type=int, default=5)
    p_te.add_argument("--include-noise", action="store_true")
    p_te.set_defaults(func=cmd_triage_errors)

    p_tt = sub.add_parser("triage-tools", help="Classify tool call failures vs expected guards")
    p_tt.add_argument("--input", type=Path, default=None)
    p_tt.add_argument("--top-k", type=int, default=5)
    p_tt.add_argument("--include-expected", action="store_true")
    p_tt.set_defaults(func=cmd_triage_tools)

    p_tf = sub.add_parser("triage-feedback", help="Incrementally triage user suggestions & chat feedback")
    p_tf.add_argument("--input", type=Path, default=None)
    p_tf.add_argument("--top-k", type=int, default=10)
    p_tf.add_argument("--include-resolved", action="store_true")
    p_tf.set_defaults(func=cmd_triage_feedback)

    p_ta = sub.add_parser("triage-all", help="Unified 4-track triage separating Track A vs Track B")
    p_ta.add_argument("--input", type=Path, default=None)
    p_ta.add_argument("--top-k", type=int, default=5)
    p_ta.add_argument("--daily-budget-cny", type=float, default=200.0)
    p_ta.add_argument("--spend-log", type=Path, default=None)
    p_ta.set_defaults(func=cmd_triage_all)

    p_auto = sub.add_parser("autopilot", help="Run daily automated 4-layer RSI flywheel")
    p_auto.add_argument("--mode", default="daily", choices=["daily", "daily-digest", "dry-run"])
    p_auto.add_argument("--days", type=int, default=7)
    p_auto.add_argument("--limit", type=int, default=50)
    p_auto.add_argument("--top-k", type=int, default=5)
    p_auto.add_argument("--daily-budget-cny", type=float, default=200.0)
    p_auto.add_argument("--input", type=Path, default=None)
    p_auto.add_argument("--spend-log", type=Path, default=None)
    p_auto.add_argument("--blind-dir", type=Path, default=DEFAULT_BLIND_DIR)
    p_auto.add_argument("--ecs-config", type=Path, default=DEFAULT_ECS_CONFIG_PATH)
    p_auto.add_argument("--github-summary", type=Path, default=None)
    p_auto.add_argument("--fail-on-watchdog-breach", action="store_true")
    p_auto.add_argument("--dry-run", action="store_true")
    p_auto.add_argument("--date", default=None)
    p_auto.add_argument("--no-local-secrets", action="store_true")
    p_auto.set_defaults(func=cmd_autopilot)

    p_fb = sub.add_parser("feedback", help="List or resolve user feedback snapshots")
    fb_sub = p_fb.add_subparsers(dest="feedback_action", required=True)
    p_fbl = fb_sub.add_parser("list")
    p_fbl.add_argument("--status", default="NEW")
    p_fbl.add_argument("--limit", type=int, default=50)
    p_fbr = fb_sub.add_parser("resolve")
    p_fbr.add_argument("--snapshot-id", type=int, action="append", required=True)
    p_fbr.add_argument("--status", default="RESOLVED", choices=["NEW", "TRIAGED", "IN_PROGRESS", "RESOLVED", "PROMOTED", "DISMISSED"])
    p_fbr.add_argument("--run-id", default=None)
    p_fbr.add_argument("--branch", default=None)
    p_fbr.add_argument("--note", default=None)
    p_fb.set_defaults(func=cmd_feedback)

    p_bg = sub.add_parser("bugfix-gate", help="Run Track A deterministic Red->Green gate")
    p_bg.add_argument("--fingerprint", default="")
    p_bg.add_argument("--evidence-file", type=Path, default=None)
    p_bg.add_argument("--repro-before-exit", type=int, default=None)
    p_bg.add_argument("--repro-before-tests", type=int, default=1)
    p_bg.add_argument("--repro-cmd", default=None)
    p_bg.add_argument("--regression-cmd", default=None)
    p_bg.add_argument("--web-check", action="store_true")
    p_bg.add_argument("--diff-base", default=None)
    p_bg.add_argument("--diff-file", action="append", default=None)
    p_bg.add_argument("--output", type=Path, default=None)
    p_bg.set_defaults(func=cmd_bugfix_gate)

    p_q = sub.add_parser("queue", help="Manage serial multi-domain RSI batch optimization queue")
    p_q.add_argument("--queue-file", type=Path, default=None)
    p_q.add_argument("--spend-log", type=Path, default=None)
    q_sub = p_q.add_subparsers(dest="queue_action", required=True)
    p_qi = q_sub.add_parser("init")
    p_qi.add_argument("--input", type=Path, default=None)
    p_qi.add_argument("--max-items", type=int, default=5)
    p_qi.add_argument("--daily-budget-cny", type=float, default=200.0)
    q_sub.add_parser("next")
    q_sub.add_parser("status")
    p_qc = q_sub.add_parser("complete")
    p_qc.add_argument("--item-index", type=int, required=True)
    p_qc.add_argument("--verdict", required=True, choices=["KEEP", "DISCARDED", "NOT_ELIGIBLE", "BUDGET_EXCEEDED", "ROLLED_BACK"])
    p_qc.add_argument("--branch", default="")
    p_qc.add_argument("--report", default="")
    p_qc.add_argument("--cost-cny", type=float, default=0.0)
    p_qc.add_argument("--notes", default="")
    p_q.set_defaults(func=cmd_queue)

    p_prom = sub.add_parser("promote-badcase", help="Promote redacted bad cases into dev cases.jsonl")
    p_prom.add_argument("--input", type=Path, required=True)
    p_prom.add_argument("--case-key", action="append", default=None)
    p_prom.add_argument("--dev-cases", type=Path, default=DEFAULT_DEV_CASES_PATH)
    p_prom.set_defaults(func=cmd_promote_badcase)

    p_gate = sub.add_parser("gate", help="Delegate Track B AI quality gate to rsi_gate.py")
    p_gate.add_argument("gate_args", nargs=argparse.REMAINDER)
    p_gate.set_defaults(func=cmd_gate)

    p_exp = sub.add_parser("experiment", help="Manage RSI experiments via /api/v1/ops/rsi/experiments")
    exp_sub = p_exp.add_subparsers(dest="exp_action", required=True)
    exp_sub.add_parser("list")
    p_ec = exp_sub.add_parser("create")
    p_ec.add_argument("--payload-file", type=Path, required=True)
    p_et = exp_sub.add_parser("transition")
    p_et.add_argument("--exp-id", type=int, required=True)
    p_et.add_argument("--target-status", required=True)
    p_et.add_argument("--reason", default=None)
    p_et.add_argument("--confirm", action="store_true")
    p_exp.set_defaults(func=cmd_experiment)

    p_rc = sub.add_parser("rollout-check", help="Evaluate Canary/Soak rollout health & Watchdog recommendations")
    p_rc.add_argument("--input", type=Path, default=None)
    p_rc.add_argument("--fail-on-breach", action="store_true")
    p_rc.set_defaults(func=cmd_rollout_check)

    p_led = sub.add_parser("ledger", help="Manage Git Experiment Ledger (docs/rsi/ledger.jsonl)")
    led_sub = p_led.add_subparsers(dest="ledger_action", required=True)
    led_sub.add_parser("summary")
    p_lc = led_sub.add_parser("check-cooldown")
    p_lc.add_argument("--domain", required=True)
    p_la = led_sub.add_parser("append")
    p_la.add_argument("--run-id", required=True)
    p_la.add_argument("--tier", required=True, choices=["tier1_config", "tier2_release", "tier2_bugfix", "tier2_feedback"])
    p_la.add_argument("--domain", required=True)
    p_la.add_argument("--hypothesis", required=True)
    p_la.add_argument("--branch", default="")
    p_la.add_argument("--verdict", required=True, choices=["KEEP", "DISCARDED", "NOT_ELIGIBLE", "BUDGET_EXCEEDED", "ROLLED_BACK"])
    p_la.add_argument("--release-sha", default=None)
    p_la.add_argument("--experiment-id", type=int, default=None)
    p_la.add_argument("--error-fingerprint", default=None)
    p_la.add_argument("--feedback-id", action="append", default=None)
    p_la.add_argument("--metrics-json", default=None)
    p_la.add_argument("--notes", default="")
    p_led.set_defaults(func=cmd_ledger)

    return parser


def main(argv: list[str] | None = None) -> int:
    _configure_utf8_streams()
    parser = build_parser()
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    gate_split = extract_gate_passthrough(raw_argv)
    if gate_split is not None:
        args = parser.parse_args(gate_split[0])
        args.gate_args = gate_split[1]
    else:
        args = parser.parse_args(raw_argv)
    if not getattr(args, "no_local_secrets", False):
        load_local_secrets_env()
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
