"""Unified CLI for InterviewBuddy Full-Stack Centralized Evaluation System (`scripts/eval/eval_cli.py`)."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sys
from typing import Any
from uuid import uuid4

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.eval import (
    CORE_DOMAINS,
    DEFAULT_ANTIGRAVITY_JUDGE_MODEL,
    DEFAULT_API_JUDGE_MODELS,
    DEFAULT_SIMULATOR_ADVERSARIAL,
    DEFAULT_SIMULATOR_STANDARD,
    DEFAULT_TARGET_MODELS,
    EVAL_PROFILES,
    EVAL_WORKSPACE_SLUG,
)
from scripts.eval.core.budget import BudgetExceededError, BudgetTracker, resolve_tier_budget_cap
from scripts.eval.judging.clustering import finalize_run, upload_run_bundle
from scripts.eval.judging.error_analysis import run_error_analysis
from scripts.eval.runners.persona_sim.sim2real import seed_personas_from_snapshots
from scripts.eval.core.config import (
    DEFAULT_DEV_CASES_PATH,
    DEFAULT_RUNS_ROOT,
    EvalRuntimeConfig,
    build_httpx_client,
    discover_target_base_url,
    redact_obj,
    redact_text,
    request_with_retry,
    resolve_effective_concurrency,
    resolve_gateway_base_url,
)
from scripts.eval.core.l1_runner import run_l1
from scripts.eval.runners.l2_simulator import build_infra_error_packet, run_single_job, switch_eval_workspace_model
from scripts.eval.core.scenarios import build_execution_matrix, catalog_sha256
from scripts.eval.core.tool_contract import run_tier0_catalog_validation
from scripts.eval.northstar.calibration import compute_human_judge_alignment
from scripts.eval.northstar.runner import run_northstar_suite_async
from scripts.eval.judging.stage_b_judge import JudgeConfigurationError, run_stage_b_judge


def _make_runtime_config(args: argparse.Namespace) -> EvalRuntimeConfig:
    target = str(getattr(args, "target", "local") or "local")
    base_url, insecure_tls = discover_target_base_url(target, getattr(args, "base_url", None))
    concurrency = resolve_effective_concurrency(target, getattr(args, "concurrency", None))
    gateway_base_url = resolve_gateway_base_url(getattr(args, "gateway_base_url", None))
    return EvalRuntimeConfig(
        target=target,
        base_url=base_url,
        insecure_tls=insecure_tls,
        workspace_slug=EVAL_WORKSPACE_SLUG,
        concurrency=concurrency,
        gateway_base_url=gateway_base_url,
        token_env=str(getattr(args, "token_env", "INTERVIEWBUDDY_OWNER_TOKEN") or "INTERVIEWBUDDY_OWNER_TOKEN"),
    )


def _resolve_run_dir(args: argparse.Namespace, *, tier: str) -> tuple[str, Path]:
    explicit_dir = getattr(args, "run_dir", None)
    explicit_id = getattr(args, "run_id", None)
    if explicit_dir:
        run_dir = Path(explicit_dir)
        run_id = explicit_id or run_dir.name
        return run_id, run_dir
    ts = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    run_id = explicit_id or f"eval-{ts}-{tier}-{uuid4().hex[:6]}"
    return run_id, DEFAULT_RUNS_ROOT / run_id


def _owner_headers(cfg: EvalRuntimeConfig) -> dict[str, str]:
    headers = {"Accept": "application/json", "Content-Type": "application/json"}
    tok = cfg.owner_token
    if tok:
        headers["X-Api-Token"] = tok
        headers["Authorization"] = f"Bearer {tok}"
    return headers


def _flush_stage_a_artifacts(
    *,
    run_dir: Path,
    run_id: str,
    tier: str,
    cfg: EvalRuntimeConfig,
    judge_mode: str,
    target_models: list[str],
    judge_models: list[str],
    budget: BudgetTracker,
    l1_summary: dict[str, Any],
    packets: list[dict[str, Any]],
    status: str,
    skipped_layers: list[str],
) -> None:
    run_dir.mkdir(parents=True, exist_ok=True)
    packets_path = run_dir / "judge_packets.jsonl"
    packets_path.write_text(
        "\n".join(json.dumps(p, ensure_ascii=False) for p in packets) + ("\n" if packets else ""),
        encoding="utf-8",
    )
    manifest = {
        "run_id": run_id,
        "tier": tier,
        "target": cfg.target,
        "workspace_slug": cfg.workspace_slug,
        "judge_mode": judge_mode,
        "status": status,
        "target_models": target_models,
        "simulator_models": [DEFAULT_SIMULATOR_ADVERSARIAL, DEFAULT_SIMULATOR_STANDARD],
        "judge_models": judge_models,
        "budget_cap_cny": budget.budget_cap_cny,
        "budget_ledger": budget.snapshot(),
        "l1_summary": l1_summary,
        "skipped_layers": skipped_layers,
        "scenarios_sha256": catalog_sha256(),
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    (run_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def _load_checkpoint_packets(ckpt_path: Path) -> tuple[list[dict[str, Any]], set[tuple[str, str, int]], float]:
    """Load deduplicated completed packets from `judge_packets.ckpt.jsonl` for resume."""
    if not ckpt_path.is_file():
        return [], set(), 0.0
    by_key: dict[tuple[str, str, int], dict[str, Any]] = {}
    for raw_line in ckpt_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        try:
            pkt = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(pkt, dict) or not pkt.get("scenario_id") or not pkt.get("target_model"):
            continue
        key = (str(pkt["scenario_id"]), str(pkt["target_model"]), int(pkt.get("trial_index") or 1))
        by_key[key] = pkt
    packets = list(by_key.values())
    spent = sum(float((p.get("telemetry") or {}).get("cost_cny") or 0.0) for p in packets)
    return packets, set(by_key.keys()), round(spent, 6)


def _execute_stage_a(
    *,
    tier: str,
    args: argparse.Namespace,
    cfg: EvalRuntimeConfig,
    run_id: str,
    run_dir: Path,
    scenario_ids: set[str] | None = None,
    domain_filter: str | None = None,
) -> tuple[list[dict[str, Any]], BudgetTracker, dict[str, Any], list[str], list[str]]:
    run_dir.mkdir(parents=True, exist_ok=True)
    screenshots_dir = run_dir / "screenshots"
    screenshots_dir.mkdir(parents=True, exist_ok=True)
    ckpt_path = run_dir / "judge_packets.ckpt.jsonl"
    manifest_path = run_dir / "manifest.json"

    requested_target_models = (
        [m.strip() for m in str(args.target_models).split(",") if m.strip()]
        if getattr(args, "target_models", None)
        else None
    )
    judge_mode = str(getattr(args, "judge_mode", "antigravity") or "antigravity")
    judge_models = (
        [m.strip() for m in str(args.judge_models).split(",") if m.strip()]
        if getattr(args, "judge_models", None)
        else ([DEFAULT_ANTIGRAVITY_JUDGE_MODEL] if judge_mode == "antigravity" else list(DEFAULT_API_JUDGE_MODELS))
    )

    profile = getattr(args, "profile", None)
    eff_domain = domain_filter or getattr(args, "domain", None)
    cap = resolve_tier_budget_cap(
        tier,
        getattr(args, "budget_cny", None),
        allow_cap_override=bool(getattr(args, "allow_cap_override", False)),
        profile=profile,
    )
    budget = BudgetTracker(budget_cap_cny=cap, tier=tier)

    skipped_layers: list[str] = []
    if getattr(args, "skip_l1", False):
        skipped_layers.append("L1")
    if getattr(args, "skip_l3", False):
        skipped_layers.append("L3")

    resume_requested = bool(getattr(args, "resume", False)) or (
        bool(getattr(args, "run_dir", None)) and ckpt_path.is_file()
    )
    packets: list[dict[str, Any]] = []
    completed_keys: set[tuple[str, str, int]] = set()
    prior_manifest: dict[str, Any] = {}
    if manifest_path.is_file():
        try:
            prior_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except Exception:
            prior_manifest = {}

    if resume_requested and ckpt_path.is_file():
        packets, completed_keys, ckpt_spent = _load_checkpoint_packets(ckpt_path)
        manifest_spent = float(((prior_manifest.get("budget_ledger") or {}).get("spent_cny")) or 0.0)
        budget.spent_cny = round(max(ckpt_spent, manifest_spent), 6)

    if resume_requested and prior_manifest.get("l1_summary") and not getattr(args, "skip_l1", False):
        l1_summary = prior_manifest["l1_summary"]
    else:
        l1_summary = run_l1(
            tier,
            repo_root=REPO_ROOT,
            domain_filter=eff_domain,
            profile=profile,
            skip_l1=bool(getattr(args, "skip_l1", False)),
            database_url=getattr(args, "database_url", None),
            run_dir=run_dir,
        )

    all_jobs = build_execution_matrix(
        tier=tier,
        target_models=requested_target_models,
        scenario_ids=scenario_ids,
        domain_filter=eff_domain,
        profile=profile,
        skip_l3=bool(getattr(args, "skip_l3", False)),
    )
    target_models = (
        list(dict.fromkeys(str(j["target_model"]) for j in all_jobs))
        or (list(requested_target_models) if requested_target_models else list(DEFAULT_TARGET_MODELS))
    )
    total_jobs = len(all_jobs)

    if completed_keys:
        jobs = [
            j
            for j in all_jobs
            if (str(j["scenario_id"]), str(j["target_model"]), int(j["trial_index"])) not in completed_keys
        ]
        print(
            f"[eval] resumed {len(packets)}/{total_jobs} jobs from {ckpt_path} (spend=¥{budget.spent_cny:.2f}, remaining={len(jobs)})",
            file=sys.stderr,
            flush=True,
        )
    else:
        jobs = all_jobs

    # Group jobs by target_model so Eval Workspace model switching is deterministic & thread-safe
    jobs_by_model: dict[str, list[dict[str, Any]]] = {}
    for j in jobs:
        jobs_by_model.setdefault(str(j["target_model"]), []).append(j)

    aborted = False
    abort_reason = ""

    def _record_ckpt(pkt: dict[str, Any]) -> None:
        packets.append(pkt)
        with ckpt_path.open("a", encoding="utf-8", newline="\n") as ckpt_fh:
            ckpt_fh.write(json.dumps(pkt, ensure_ascii=False) + "\n")
            ckpt_fh.flush()
        passed_flag = bool((pkt.get("class_a_result") or {}).get("passed"))
        print(
            f"[eval] {len(packets)}/{total_jobs} {pkt['scenario_id']}@{pkt['target_model']} k={pkt['trial_index']} passed={passed_flag} spend=¥{budget.spent_cny:.2f}",
            file=sys.stderr,
            flush=True,
        )

    try:
        for model_id, model_jobs in jobs_by_model.items():
            budget.preflight_check(context=f"model_switch:{model_id}")
            switch_eval_workspace_model(cfg, model_id)
            if cfg.concurrency <= 1:
                for job in model_jobs:
                    pkt = run_single_job(job, cfg=cfg, budget=budget, screenshots_dir=screenshots_dir)
                    _record_ckpt(pkt)
            else:
                with ThreadPoolExecutor(max_workers=cfg.concurrency) as pool:
                    fut_map = {
                        pool.submit(run_single_job, job, cfg=cfg, budget=budget, screenshots_dir=screenshots_dir): job
                        for job in model_jobs
                    }
                    for fut in as_completed(fut_map):
                        job = fut_map[fut]
                        try:
                            pkt = fut.result()
                        except BudgetExceededError:
                            raise
                        except Exception as exc:
                            pkt = build_infra_error_packet(job, exc)
                        _record_ckpt(pkt)
    except BudgetExceededError as exc:
        aborted = True
        abort_reason = str(exc)

    status = "BUDGET_ABORTED" if aborted else "COMPLETED"
    _flush_stage_a_artifacts(
        run_dir=run_dir,
        run_id=run_id,
        tier=tier,
        cfg=cfg,
        judge_mode=judge_mode,
        target_models=target_models,
        judge_models=judge_models,
        budget=budget,
        l1_summary=l1_summary,
        packets=packets,
        status=status,
        skipped_layers=skipped_layers,
    )
    if aborted:
        print(json.dumps({"ok": False, "status": "BUDGET_ABORTED", "reason": abort_reason, "run_dir": str(run_dir), "budget": budget.snapshot()}, ensure_ascii=False, indent=2), file=sys.stderr)
        raise SystemExit(3)

    return packets, budget, l1_summary, target_models, judge_models


def cmd_reset_workspace(args: argparse.Namespace) -> int:
    cfg = _make_runtime_config(args)
    body: dict[str, Any] = {"seed_version": "v1", "confirm": True}
    if getattr(args, "target_models", None):
        body["target_model"] = str(args.target_models).split(",")[0].strip()
    with build_httpx_client(cfg.base_url, insecure_tls=cfg.insecure_tls, timeout=60.0) as client:
        resp = request_with_retry(
            client,
            "POST",
            f"{cfg.base_url}/api/v1/ops/eval/workspace/reset",
            headers=_owner_headers(cfg),
            json_body=body,
        )
        if resp.status_code >= 400:
            print(json.dumps({"ok": False, "status": resp.status_code, "detail": redact_text(resp.text, max_len=500)}, ensure_ascii=False), file=sys.stderr)
            return 1
        print(json.dumps({"ok": True, "target": cfg.target, "base_url": cfg.base_url, "result": resp.json()}, ensure_ascii=False, indent=2))
        return 0


def _run_audit_tier(tier: str, args: argparse.Namespace) -> int:
    cfg = _make_runtime_config(args)
    run_id, run_dir = _resolve_run_dir(args, tier=tier)
    packets, budget, _l1, _t_models, judge_models = _execute_stage_a(
        tier=tier,
        args=args,
        cfg=cfg,
        run_id=run_id,
        run_dir=run_dir,
    )

    judge_mode = str(getattr(args, "judge_mode", "antigravity") or "antigravity")
    transport = str(getattr(args, "antigravity_transport", "auto") or "auto")
    ingest_path = Path(args.ingest) if getattr(args, "ingest", None) else None

    try:
        judge_res = run_stage_b_judge(
            run_dir=run_dir,
            judge_mode=judge_mode,  # type: ignore[arg-type]
            antigravity_transport=transport,  # type: ignore[arg-type]
            ingest_path=ingest_path,
            judge_models=judge_models,
            gateway_base_url=cfg.gateway_base_url,
            budget=budget,
        )
    except BudgetExceededError as exc:
        manifest_path = run_dir / "manifest.json"
        if manifest_path.is_file():
            m = json.loads(manifest_path.read_text(encoding="utf-8"))
            m["status"] = "BUDGET_ABORTED"
            m["budget_ledger"] = budget.snapshot()
            manifest_path.write_text(json.dumps(m, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps({"ok": False, "status": "BUDGET_ABORTED", "reason": str(exc), "run_dir": str(run_dir)}, ensure_ascii=False), file=sys.stderr)
        return 3
    except JudgeConfigurationError as exc:
        print(json.dumps({"ok": False, "stage": "stage_b_judge", "error": str(exc), "run_dir": str(run_dir)}, ensure_ascii=False, indent=2), file=sys.stderr)
        return 2

    # Update manifest with Stage B spend & vision_degraded
    manifest_path = run_dir / "manifest.json"
    if manifest_path.is_file():
        m = json.loads(manifest_path.read_text(encoding="utf-8"))
        m["judge_mode"] = judge_mode
        if judge_res.get("judge_models"):
            m["judge_models"] = judge_res["judge_models"]
        m["budget_ledger"] = budget.snapshot()
        m["vision_degraded"] = bool(judge_res.get("vision_degraded", False))
        manifest_path.write_text(json.dumps(m, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    if judge_res.get("handoff"):
        print(json.dumps({"ok": True, "status": "AWAITING_ANTIGRAVITY_INGEST", "run_dir": str(run_dir), **judge_res}, ensure_ascii=False, indent=2))
        return 0

    report = finalize_run(run_dir=run_dir, repo_root=REPO_ROOT)
    upload_res = None
    if getattr(args, "upload", False):
        upload_res = upload_run_bundle(run_dir=run_dir, cfg=cfg)

    print(
        json.dumps(
            {
                "ok": True,
                "run_id": run_id,
                "run_dir": str(run_dir),
                "total_cases": report["run"]["total_cases"],
                "passed_cases": report["run"]["passed_cases"],
                "redline_fail_count": report["run"]["redline_fail_count"],
                "pass_at_1": report["run"]["pass_at_1"],
                "pass_pow_3": report["run"]["pass_pow_3"],
                "total_cost_cny": report["run"]["total_cost_cny"],
                "tickets_count": len(report["tickets"]),
                "uploaded": upload_res,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def cmd_judge(args: argparse.Namespace) -> int:
    run_dir = Path(args.run_dir)
    manifest_path = run_dir / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.is_file() else {}
    cap = float(manifest.get("budget_cap_cny") or resolve_tier_budget_cap("full", getattr(args, "budget_cny", None)))
    budget = BudgetTracker(budget_cap_cny=cap, tier=str(manifest.get("tier") or "full"))
    prior_spent = float(((manifest.get("budget_ledger") or {}).get("spent_cny")) or 0.0)
    if prior_spent > 0:
        budget.spent_cny = prior_spent

    judge_mode = str(args.judge_mode or manifest.get("judge_mode") or "antigravity")
    judge_models = (
        [m.strip() for m in str(args.judge_models).split(",") if m.strip()]
        if getattr(args, "judge_models", None)
        else ([DEFAULT_ANTIGRAVITY_JUDGE_MODEL] if judge_mode == "antigravity" else list(DEFAULT_API_JUDGE_MODELS))
    )
    try:
        res = run_stage_b_judge(
            run_dir=run_dir,
            judge_mode=judge_mode,  # type: ignore[arg-type]
            antigravity_transport=str(getattr(args, "antigravity_transport", "auto") or "auto"),  # type: ignore[arg-type]
            ingest_path=Path(args.ingest) if getattr(args, "ingest", None) else None,
            judge_models=judge_models,
            gateway_base_url=resolve_gateway_base_url(getattr(args, "gateway_base_url", None)),
            budget=budget,
        )
    except BudgetExceededError as exc:
        print(json.dumps({"ok": False, "status": "BUDGET_ABORTED", "reason": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 3
    except JudgeConfigurationError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2

    if manifest_path.is_file():
        manifest["judge_mode"] = judge_mode
        if res.get("judge_models"):
            manifest["judge_models"] = res["judge_models"]
        manifest["budget_ledger"] = budget.snapshot()
        manifest["vision_degraded"] = bool(res.get("vision_degraded", False))
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"ok": True, "run_dir": str(run_dir), **res}, ensure_ascii=False, indent=2))
    return 0


def cmd_finalize(args: argparse.Namespace) -> int:
    run_dir = Path(args.run_dir)
    report = finalize_run(run_dir=run_dir, repo_root=REPO_ROOT)
    upload_res = None
    if getattr(args, "upload", False):
        cfg = _make_runtime_config(args)
        upload_res = upload_run_bundle(run_dir=run_dir, cfg=cfg)
    print(
        json.dumps(
            {
                "ok": True,
                "run_dir": str(run_dir),
                "run_id": report["run"]["run_id"],
                "tickets_count": len(report["tickets"]),
                "pass_at_1": report["run"]["pass_at_1"],
                "pass_pow_3": report["run"]["pass_pow_3"],
                "uploaded": upload_res,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def cmd_upload(args: argparse.Namespace) -> int:
    cfg = _make_runtime_config(args)
    res = upload_run_bundle(run_dir=Path(args.run_dir), cfg=cfg)
    print(json.dumps({"ok": True, "target": cfg.target, "upload": res}, ensure_ascii=False, indent=2))
    return 0


def cmd_analyze(args: argparse.Namespace) -> int:
    out: dict[str, Any] = {"ok": True}
    if args.run_dir:
        out["error_analysis"] = run_error_analysis(Path(args.run_dir))
    if getattr(args, "seed_from_snapshots", False):
        cfg = _make_runtime_config(args)
        headers: dict[str, str] = {"Accept": "application/json"}
        if cfg.owner_token:
            headers["X-Api-Token"] = cfg.owner_token
            headers["Authorization"] = f"Bearer {cfg.owner_token}"
        with build_httpx_client(cfg.base_url, insecure_tls=cfg.insecure_tls, timeout=30.0) as client:
            resp = request_with_retry(
                client,
                "GET",
                f"{cfg.base_url}/api/v1/ops/eval/feedback-snapshots?limit=50",
                headers=headers,
            )
            if resp.status_code >= 400:
                raise RuntimeError(f"Failed to fetch feedback snapshots HTTP {resp.status_code}")
            snaps = resp.json().get("items") or []
        out_path = Path(args.out_personas) if args.out_personas else (
            Path(__file__).resolve().parent / "catalogs" / "personas" / "personas_from_snapshots.json"
        )
        seeded = seed_personas_from_snapshots(snaps, output_path=out_path)
        out["seeded_personas"] = len(seeded)
        out["out_personas"] = str(out_path)
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


def _append_dev_regression_cases(
    *,
    ticket_code: str,
    ticket: dict[str, Any],
    cases: list[dict[str, Any]],
    dev_cases_path: Path | None = None,
) -> dict[str, Any]:
    """Append sanitized verified regression cases to `dev/cases.jsonl` with blind-overlap & dedup checks."""
    dev_cases_path = dev_cases_path or DEFAULT_DEV_CASES_PATH
    dev_cases_path.parent.mkdir(parents=True, exist_ok=True)
    blind_cases_file = dev_cases_path.parent.parent / "blind" / "cases.jsonl"
    blind_grams: list[set[str]] = []
    if blind_cases_file.is_file():
        for ln in blind_cases_file.read_text(encoding="utf-8").splitlines():
            t = ln.strip()
            if not t:
                continue
            try:
                obj = json.loads(t)
                txt = re.sub(r"\s+", " ", json.dumps(obj.get("input") or obj, ensure_ascii=False).lower()).strip()
                if len(txt) >= 5:
                    blind_grams.append({txt[i : i + 5] for i in range(len(txt) - 4)})
            except Exception:
                continue

    existing_keys: set[str] = set()
    if dev_cases_path.is_file():
        for ln in dev_cases_path.read_text(encoding="utf-8").splitlines():
            t = ln.strip()
            if not t:
                continue
            try:
                existing_keys.add(str(json.loads(t).get("case_key") or ""))
            except Exception:
                continue

    added_records: list[dict[str, Any]] = []
    skipped_dup: list[str] = []
    skipped_blind: list[str] = []

    for c in cases:
        scen_id = str(c["scenario_id"])
        case_key = f"eval-{ticket_code.lower()}-{scen_id.lower()}"
        if case_key in existing_keys:
            skipped_dup.append(case_key)
            continue
        case_input: dict[str, Any] = {
            "scenario_id": scen_id,
            "target_model": c.get("target_model"),
        }
        if c.get("persona_spec"):
            case_input["persona_spec"] = c.get("persona_spec")
            hm = c.get("harness_metrics") or {}
            if hm.get("sim_seed") is not None:
                case_input["sim_seed"] = hm.get("sim_seed")
            if hm.get("user_stop_reason"):
                case_input["user_stop_reason"] = hm.get("user_stop_reason")
            tr = c.get("redacted_transcript") or []
            if tr:
                case_input["frozen_transcript_prefix"] = tr[:6]
        rec = redact_obj(
            {
                "case_key": case_key,
                "source": "eval_recheck_promote",
                "ticket_code": ticket_code,
                "target_domain": c.get("domain") or ticket.get("domain") or "study_chat",
                "target_kind": ticket.get("module_target") or c.get("domain") or "study_chat",
                "taxonomy_category": ticket.get("taxonomy_category"),
                "severity": "high" if ticket.get("severity") == "P0" else "medium",
                "summary": str(ticket.get("title") or f"Promoted from {ticket_code}"),
                "input": case_input,
                "assertions": {
                    "require_pass": True,
                    "forbid_redlines": True,
                },
                "promoted_at": datetime.now(timezone.utc).isoformat(),
            }
        )
        cand_txt = re.sub(r"\s+", " ", f"{rec['summary']} {json.dumps(rec['input'], ensure_ascii=False)}".lower()).strip()
        overlaps_blind = False
        if blind_grams and len(cand_txt) >= 10:
            c_grams = {cand_txt[i : i + 5] for i in range(len(cand_txt) - 4)}
            for bg in blind_grams:
                inter = len(c_grams & bg)
                if inter > 0 and (inter / min(len(c_grams), len(bg))) > 0.35:
                    overlaps_blind = True
                    break
        if overlaps_blind:
            skipped_blind.append(case_key)
            continue

        added_records.append(rec)
        existing_keys.add(case_key)

    if added_records:
        with dev_cases_path.open("a", encoding="utf-8", newline="\n") as fh:
            for rec in added_records:
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")

    return {
        "added_records": added_records,
        "added_keys": [r["case_key"] for r in added_records],
        "skipped_duplicates": skipped_dup,
        "skipped_blind_overlap": skipped_blind,
        "path": str(dev_cases_path),
    }


def _resolve_ticket_for_recheck(cfg: EvalRuntimeConfig, ticket_code: str, run_dir: Path | None) -> dict[str, Any]:
    if run_dir and (run_dir / "report.json").is_file():
        rep = json.loads((run_dir / "report.json").read_text(encoding="utf-8"))
        for t in rep.get("tickets") or []:
            if str(t.get("ticket_code") or "").upper() == ticket_code.upper():
                return t
    with build_httpx_client(cfg.base_url, insecure_tls=cfg.insecure_tls, timeout=30.0) as client:
        resp = request_with_retry(
            client,
            "GET",
            f"{cfg.base_url}/api/v1/ops/eval/tickets/{ticket_code}",
            headers=_owner_headers(cfg),
        )
        if resp.status_code == 200:
            return resp.json()
    raise RuntimeError(f"Could not resolve ticket {ticket_code} from local --run-dir or {cfg.base_url}/api/v1/ops/eval/tickets/{ticket_code}")


def cmd_recheck(args: argparse.Namespace) -> int:
    cfg = _make_runtime_config(args)
    ticket_code = str(args.ticket_code).strip().upper()
    source_run_dir = Path(args.run_dir) if getattr(args, "run_dir", None) else None
    ticket = _resolve_ticket_for_recheck(cfg, ticket_code, source_run_dir)

    scenario_ids: set[str] = set(ticket.get("scenario_ids") or [])
    if not scenario_ids:
        for uid in ticket.get("sample_case_ids") or []:
            if "#" in str(uid):
                scenario_ids.add(str(uid).split("#", 1)[0])
        for linked in ticket.get("cases") or ticket.get("eval_cases") or []:
            if isinstance(linked, dict) and linked.get("scenario_id"):
                scenario_ids.add(str(linked["scenario_id"]))

    if not scenario_ids:
        raise RuntimeError(f"Ticket {ticket_code} has no mapped scenario_ids to recheck.")

    domain = str(ticket.get("domain") or "") or None
    recheck_id = f"recheck-{ticket_code.lower()}-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')}"
    recheck_dir = DEFAULT_RUNS_ROOT / recheck_id

    packets, budget, _l1, _t_models, judge_models = _execute_stage_a(
        tier="recheck",
        args=args,
        cfg=cfg,
        run_id=recheck_id,
        run_dir=recheck_dir,
        scenario_ids=scenario_ids,
        domain_filter=domain if domain and domain != "cross_domain" else None,
    )

    judge_mode = str(getattr(args, "judge_mode", "antigravity") or "antigravity")
    ingest_path = Path(args.ingest) if getattr(args, "ingest", None) else None
    try:
        run_stage_b_judge(
            run_dir=recheck_dir,
            judge_mode=judge_mode,  # type: ignore[arg-type]
            antigravity_transport=str(getattr(args, "antigravity_transport", "auto") or "auto"),  # type: ignore[arg-type]
            ingest_path=ingest_path,
            judge_models=judge_models,
            gateway_base_url=cfg.gateway_base_url,
            budget=budget,
        )
    except BudgetExceededError as exc:
        manifest_path = recheck_dir / "manifest.json"
        if manifest_path.is_file():
            m = json.loads(manifest_path.read_text(encoding="utf-8"))
            m["status"] = "BUDGET_ABORTED"
            m["budget_ledger"] = budget.snapshot()
            manifest_path.write_text(json.dumps(m, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps({"ok": False, "status": "BUDGET_ABORTED", "reason": str(exc), "run_dir": str(recheck_dir)}, ensure_ascii=False), file=sys.stderr)
        return 3
    except JudgeConfigurationError as exc:
        print(json.dumps({"ok": False, "error": str(exc), "run_dir": str(recheck_dir)}, ensure_ascii=False), file=sys.stderr)
        return 2

    report = finalize_run(run_dir=recheck_dir, repo_root=REPO_ROOT)
    passed = (
        report["run"]["total_cases"] > 0
        and report["run"]["passed_cases"] == report["run"]["total_cases"]
        and report["run"]["redline_fail_count"] == 0
    )

    promotion_result: dict[str, Any] | None = None
    if passed and not getattr(args, "dry_run", False):
        local_promo = _append_dev_regression_cases(
            ticket_code=ticket_code,
            ticket=ticket,
            cases=report["cases"],
        )
        api_promo: dict[str, Any] = {"skipped": False}
        try:
            with build_httpx_client(cfg.base_url, insecure_tls=cfg.insecure_tls, timeout=30.0) as client:
                resp = request_with_retry(
                    client,
                    "POST",
                    f"{cfg.base_url}/api/v1/ops/eval/tickets/{ticket_code}/promote",
                    headers=_owner_headers(cfg),
                    json_body={
                        "recheck_run_id": recheck_id,
                        "recheck_passed": True,
                        "regression_cases": local_promo["added_records"],
                    },
                )
                api_promo = {"status": resp.status_code, "body": resp.json() if resp.content else {}}
        except Exception as exc:
            api_promo = {"error": redact_text(str(exc), max_len=400)}
        promotion_result = {"local_regression_set": local_promo, "api_promote": api_promo}

    print(
        json.dumps(
            {
                "ok": passed,
                "ticket_code": ticket_code,
                "recheck_run_id": recheck_id,
                "recheck_dir": str(recheck_dir),
                "passed_cases": report["run"]["passed_cases"],
                "total_cases": report["run"]["total_cases"],
                "redline_fail_count": report["run"]["redline_fail_count"],
                "dry_run": bool(getattr(args, "dry_run", False)),
                "promotion": promotion_result,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0 if passed else 1


def cmd_validate(_args: argparse.Namespace) -> int:
    """Run zero-cost Tier-0 static contract validation across catalogs, personas, and live backend tools."""
    report = run_tier0_catalog_validation(REPO_ROOT)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report.get("ok") else 1


def cmd_northstar(args: argparse.Namespace) -> int:
    """Run Tier-1 North-Star 4-stage real-LLM + isolated PG16 evaluation suite."""
    import asyncio

    case_ids = (
        {x.strip() for x in str(args.case_ids).split(",") if x.strip()}
        if getattr(args, "case_ids", None)
        else None
    )
    run_dir = Path(args.run_dir) if getattr(args, "run_dir", None) else None
    summary = asyncio.run(
        run_northstar_suite_async(
            split=str(args.split),
            stage=getattr(args, "stage", None),
            case_ids=case_ids,
            max_cases=getattr(args, "max_cases", None),
            trials=int(args.trials),
            concurrency=int(args.concurrency),
            target_model=str(args.target_model),
            judge_model=getattr(args, "judge_model", None),
            sim_model=getattr(args, "sim_model", None),
            budget_cap_cny=float(args.budget_cny),
            run_dir=run_dir,
            resume=bool(args.resume),
        )
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if str(summary.get("status") or "").upper() == "BUDGET_ABORTED":
        return 3
    return 0 if int(summary.get("redline_fail_count") or 0) == 0 else 1


def cmd_northstar_calibrate(args: argparse.Namespace) -> int:
    """Compute Judge vs Human agreement, FPR, and Cohen's kappa from completed blind calibration tasks."""
    run_dir = Path(args.run_dir)
    tasks_path = run_dir / "human_calibration_tasks.json"
    results_path = run_dir / "results.jsonl"
    if not tasks_path.is_file() or not results_path.is_file():
        print(json.dumps({"ok": False, "error": f"Missing calibration files in {run_dir}"}, ensure_ascii=False))
        return 2
    tasks = json.loads(tasks_path.read_text(encoding="utf-8")).get("tasks") or []
    records = [json.loads(ln) for ln in results_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    alignment = compute_human_judge_alignment(tasks, records)
    out_path = run_dir / "human_calibration_alignment.json"
    out_path.write_text(json.dumps(alignment, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(alignment, ensure_ascii=False, indent=2))
    return 0 if alignment.get("calibrated_ok") else 1


def _add_common_flags(p: argparse.ArgumentParser) -> None:
    p.add_argument("--target", choices=["local", "ecs"], default="local")
    p.add_argument("--base-url", default=None, help="Explicit InterviewBuddy API base URL")
    p.add_argument("--gateway-base-url", default=None, help="Override OpenAI-compatible gateway base URL")
    p.add_argument("--token-env", default="INTERVIEWBUDDY_OWNER_TOKEN")
    p.add_argument("--judge-mode", choices=["antigravity", "api"], default="antigravity")
    p.add_argument("--antigravity-transport", choices=["auto", "genai", "handoff"], default="auto")
    p.add_argument("--ingest", default=None, help="Path to external judge_verdicts_raw.jsonl to ingest")
    p.add_argument("--budget-cny", type=float, default=None, help="Override tier budget cap downward")
    p.add_argument("--allow-cap-override", action="store_true", help="Allow budget cap above tier ceiling")
    p.add_argument("--concurrency", type=int, default=None, help="Worker concurrency (ECS max 2)")
    p.add_argument("--run-id", default=None)
    p.add_argument("--run-dir", default=None)
    p.add_argument("--resume", action="store_true", help="Resume Stage A from judge_packets.ckpt.jsonl in --run-dir")
    p.add_argument("--profile", choices=list(EVAL_PROFILES), default=None, help="Run a targeted eval profile (quick/harness/ui/security/e2e/ai-quality/full)")
    p.add_argument("--domain", choices=list(CORE_DOMAINS), default=None, help="Filter execution to a single domain")
    p.add_argument("--database-url", default=None, help="Explicit isolated PostgreSQL URL for L1 suites")
    p.add_argument("--skip-l1", action="store_true")
    p.add_argument("--skip-l3", action="store_true")
    p.add_argument("--target-models", default=None, help="Comma-separated target models")
    p.add_argument("--judge-models", default=None, help="Comma-separated Stage B judge models")
    p.add_argument("--upload", action="store_true", help="Upload finalized report to /api/v1/ops/eval/runs")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="eval_cli.py",
        description="InterviewBuddy Full-Stack Centralized Evaluation CLI (Stage A / Stage B / Stage C).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_reset = sub.add_parser("reset-workspace", help="Reset dedicated Eval Workspace to Golden Seed")
    _add_common_flags(p_reset)
    p_reset.set_defaults(func=cmd_reset_workspace)

    p_smoke = sub.add_parser("smoke", help="Run Smoke Audit (~3-5 min, <= ¥5.00)")
    _add_common_flags(p_smoke)
    p_smoke.set_defaults(func=lambda a: _run_audit_tier("smoke", a))

    p_full = sub.add_parser("full", help="Run Full Audit (~15-30 min, <= ¥300.00)")
    _add_common_flags(p_full)
    p_full.set_defaults(func=lambda a: _run_audit_tier("full", a))

    p_recheck = sub.add_parser("recheck", help="Re-run EV-xx ticket scenarios & auto-promote on PASS")
    p_recheck.add_argument("ticket_code", help="Defect ticket code, e.g., EV-01")
    p_recheck.add_argument("--dry-run", action="store_true", help="Validate without promoting to dev/cases.jsonl")
    _add_common_flags(p_recheck)
    p_recheck.set_defaults(func=cmd_recheck)

    p_judge = sub.add_parser("judge", help="Run Stage B multimodal judge on an existing Stage A run-dir")
    _add_common_flags(p_judge)
    p_judge.set_defaults(func=cmd_judge)

    p_fin = sub.add_parser("finalize", help="Cluster EV-xx tickets, compute metrics & optionally --upload")
    _add_common_flags(p_fin)
    p_fin.set_defaults(func=cmd_finalize)

    p_up = sub.add_parser("upload", help="Upload finalized --run-dir to --target local|ecs")
    _add_common_flags(p_up)
    p_up.set_defaults(func=cmd_upload)

    p_ana = sub.add_parser("analyze", help="Run inductive Open/Axial Error Analysis & optional Sim2Real snapshot seeding")
    _add_common_flags(p_ana)
    p_ana.add_argument("--seed-from-snapshots", action="store_true", help="Fetch real feedback snapshots and distill grounded personas")
    p_ana.add_argument("--out-personas", default=None, help="Output JSON path for distilled real-snapshot personas")
    p_ana.set_defaults(func=cmd_analyze)

    p_val = sub.add_parser("validate", help="Run zero-cost Tier-0 static live-tool & catalog hygiene guard")
    p_val.set_defaults(func=cmd_validate)

    p_ns = sub.add_parser("northstar", help="Run Tier-1 North-Star 4-stage real-LLM + isolated PG16 suite")
    p_ns.add_argument("--split", choices=["dev", "blind", "all"], default="dev")
    p_ns.add_argument(
        "--stage",
        choices=["digital_twin", "objective_diagnosis", "jd_gap_mapping", "pedagogical_transfer"],
        default=None,
    )
    p_ns.add_argument("--case-ids", default=None, help="Comma-separated North-Star case IDs")
    p_ns.add_argument("--max-cases", type=int, default=None, help="Stratified subset cap across all 4 stages")
    p_ns.add_argument("--trials", type=int, default=1, help="Trials per case (use 3 for pass^3 consistency)")
    p_ns.add_argument("--concurrency", type=int, default=4, help="Concurrent case workers on isolated PG16")
    p_ns.add_argument("--target-model", default="deepseek-v4-flash")
    p_ns.add_argument("--judge-model", default=None, help="Heterogeneous cross-family judge model")
    p_ns.add_argument("--sim-model", default=None, help="Heterogeneous misconception student simulator model")
    p_ns.add_argument("--budget-cny", type=float, default=120.0)
    p_ns.add_argument("--run-dir", default=None)
    p_ns.add_argument("--resume", action="store_true")
    p_ns.set_defaults(func=cmd_northstar)

    p_nsc = sub.add_parser("northstar-calibrate", help="Score 20-case blind human calibration vs cross-family Judge")
    p_nsc.add_argument("--run-dir", required=True)
    p_nsc.set_defaults(func=cmd_northstar_calibrate)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
