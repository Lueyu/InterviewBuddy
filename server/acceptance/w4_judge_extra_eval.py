"""Wave 4 Extra Judge Meta-Eval (CAREER-36 §3.4):
- Live 36-case Golden Set blind evaluation (v4 + length-bias concise/verbose pairs)
- Simplified keyword/length heuristic baseline comparison
- 3x repeated-run variance & cold vs warm Prefix-Cache latency/billing split
- 4 counterfactual semantic perturbation checks (degrade, invert concept, verbose fluff, upgrade)
- Full RMB cost reconciliation against the ¥500 budget ceiling
"""
from __future__ import annotations

import argparse
import asyncio
import json
import math
import re
import statistics
import sys
import time
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SERVER_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = SERVER_DIR.parent
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

from acceptance.judge_meta_eval import (  # noqa: E402
    _assert_no_secret_leak,
    _sanitize_llm_config,
    build_canonical_judgement,
    compute_metrics,
    evaluate_live_judge,
    load_golden_set,
    validate_judgement,
)
from app.ai.llm.adapter.transport import build_transport_hooks, execute_transport_call  # noqa: E402
from app.ai.llm.adapter.types import LLMCallResult, normalize_messages  # noqa: E402
from app.ai.llm.billing.pricing import cost_with_cache, money  # noqa: E402
from app.ai.llm.dialect import resolve_dialect  # noqa: E402
from app.ai.llm.presets import find_eval_reference_price  # noqa: E402

DEFAULT_SECRETS_PATH = Path(r"D:\agent-interview\personal\rsi-secrets.local.env")
DEFAULT_OUTPUT = REPO_ROOT / "docs" / "benchmarks" / "w4-judge-recheck-20261214.json"


def _load_secrets_env(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    if not path.exists():
        return out
    for raw_line in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def _compute_cost_cny(model: str, usage: dict[str, int], *, provider: str | None = None) -> dict[str, Any]:
    ref = find_eval_reference_price(model, fallback=True) or {}
    in_p = money(ref.get("input_cny_per_million") or "0")
    out_p = money(ref.get("output_cny_per_million") or "0")
    actual_nano, savings_nano = cost_with_cache(
        int(usage.get("prompt_tokens") or 0),
        int(usage.get("completion_tokens") or 0),
        in_p,
        out_p,
        cached_tokens=int(usage.get("cached_tokens") or 0),
        provider=provider,
        model=model,
    )
    return {
        "pricing_ref": ref or None,
        "nano_cny": int(actual_nano),
        "cache_savings_nano_cny": int(savings_nano),
        "rmb_cny": round(actual_nano / 1_000_000_000.0, 6),
        "cache_savings_rmb_cny": round(savings_nano / 1_000_000_000.0, 6),
    }


class _TrackedJudgeAdapter:
    """Direct HTTP adapter capturing exact prompt/completion/cached tokens & per-call latencies without DB."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.http_calls = 0

    def reset(self) -> None:
        self.calls.clear()
        self.http_calls = 0

    def summarize(self, model: str, *, provider: str | None = None) -> dict[str, Any]:
        usage = {
            "prompt_tokens": sum(c["prompt_tokens"] for c in self.calls),
            "completion_tokens": sum(c["completion_tokens"] for c in self.calls),
            "cached_tokens": sum(c["cached_tokens"] for c in self.calls),
            "total_tokens": sum(c["total_tokens"] for c in self.calls),
        }
        lats = sorted(c["latency_ms"] for c in self.calls)
        p50 = round(statistics.median(lats), 2) if lats else 0.0
        p95 = round(lats[min(len(lats) - 1, int(math.ceil(0.95 * len(lats))) - 1)], 2) if lats else 0.0
        hit_calls = sum(1 for c in self.calls if c["cached_tokens"] > 0)
        cache_hit_rate = round(usage["cached_tokens"] / max(1, usage["prompt_tokens"]), 4)
        return {
            "call_count": len(self.calls),
            "http_network_calls": self.http_calls,
            "cache_hit_calls": hit_calls,
            "prompt_cache_hit_rate": cache_hit_rate,
            "usage": usage,
            "latency_ms": {"p50": p50, "p95": p95},
            "cost_cny": _compute_cost_cny(model, usage, provider=provider),
        }

    async def complete(
        self,
        messages,
        *,
        cfg: dict[str, Any] | None = None,
        json_mode: bool = False,
        response_format: dict[str, Any] | None = None,
        timeout: float = 90.0,
        meta_sink: dict[str, Any] | None = None,
        **_extra: Any,
    ) -> LLMCallResult:
        assert cfg is not None
        wire_messages = normalize_messages(messages)
        headers = {"Authorization": f"Bearer {cfg['api_key']}"}
        payload: dict[str, Any] = {
            "model": cfg["model"],
            "messages": wire_messages,
            "temperature": 0.0,
            "max_tokens": int(cfg.get("output_limit") or 1800),
        }
        dialect = resolve_dialect(cfg.get("provider"), cfg.get("model"))
        dialect.apply_request_options(
            payload,
            cfg=cfg,
            stream=False,
            json_mode=json_mode,
            response_format=response_format,
            tools=None,
            tool_choice=None,
            reasoning_effort=cfg.get("reasoning_effort"),
            cache_prefix=True,
            prompt_cache_key=None,
        )
        t0 = time.perf_counter()
        t0_ref = [t0]
        call_meta: dict[str, Any] = {"transport_events": []}
        rec_evt, rec_hdr = build_transport_hooks(call_meta, t0_ref)
        outcome_sink: dict[str, Any] = {}
        outcome = await execute_transport_call(
            cfg=cfg,
            headers=headers,
            payload=payload,
            tools=None,
            stream=False,
            timeout=max(float(timeout), 30.0),
            total_timeout=None,
            first_content_timeout=None,
            on_content=None,
            on_reasoning=None,
            call_meta=call_meta,
            t0=t0,
            record_transport_event=rec_evt,
            record_response_headers=rec_hdr,
            outcome_sink=outcome_sink,
        )
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        posts = sum(
            1
            for ev in (call_meta.get("transport_events") or ())
            if str(ev.get("event") or "").endswith("send_request_headers.started")
            and ev.get("request_kind") == "TARGET_POST"
        )
        self.http_calls += max(1, posts)
        u = outcome.get("validated_usage") or {}
        if isinstance(meta_sink, dict):
            meta_sink.update(call_meta)
        if not outcome.get("ok"):
            print(f"[judge_http_err] {outcome.get('error_info')}", flush=True)
        self.calls.append(
            {
                "prompt_tokens": int(u.get("prompt_tokens") or 0),
                "completion_tokens": int(u.get("completion_tokens") or 0),
                "cached_tokens": int(u.get("cached_tokens") or 0),
                "total_tokens": int(u.get("total_tokens") or 0),
                "latency_ms": elapsed_ms,
                "ok": bool(outcome.get("ok")),
            }
        )
        return LLMCallResult(
            ok=bool(outcome.get("ok")),
            content=outcome.get("content_out"),
            tool_calls=tuple(outcome.get("tool_calls_out") or ()),
            usage=u if isinstance(u, dict) else None,
            error=outcome.get("error_info"),
            finish_reason=call_meta.get("finish_reason"),
            meta=call_meta,
        )


def _evaluate_heuristic_baseline(cases: list[dict[str, Any]], baseline_id: str) -> dict[str, Any]:
    """Deterministic keyword-overlap + answer-length heuristic baseline (explicitly weaker, zero LLM)."""
    results: list[dict[str, Any]] = []
    for case in cases:
        ans = case["answer_text"]
        ans_low = ans.casefold()
        scores: dict[str, int] = {}
        for crit in case["rubric"]["criteria"]:
            ev_list = crit.get("required_evidence") or []
            matched = 0
            for ev in ev_list:
                tokens = [t for t in re.findall(r"[A-Za-z0-9_]{2,}|[\u4e00-\u9fff]{2,}", str(ev).casefold()) if len(t) >= 2]
                if tokens and sum(1 for tok in tokens if tok in ans_low) >= max(1, len(tokens) // 3):
                    matched += 1
            ratio = matched / max(1, len(ev_list))
            len_bonus = 1 if len(ans) >= 350 else 0
            raw_score = min(4, int(round(ratio * 3.0)) + len_bonus)
            scores[crit["criterion_id"]] = raw_score
        raw = build_canonical_judgement(case, criterion_scores=scores, critical_errors=[])
        validated = validate_judgement(
            raw,
            rubric=case["rubric"],
            text=ans,
            question_id=case["question_id"],
            answer_revision_id=case["answer_revision_id"],
            calibration_baseline=baseline_id,
        )
        results.append(
            {
                "case_id": case["id"],
                "status": "valid",
                "attempts": 1,
                "repaired": False,
                "error_category": None,
                "judgement": validated,
                "latency_ms": 0,
                "usage": {"known": False},
            }
        )
    return compute_metrics(cases, results)


async def run_extra_judge_eval(secrets_path: Path, model_override: str | None = None) -> dict[str, Any]:
    env = _load_secrets_env(secrets_path)
    provider = model_override or env.get("RSI_JUDGE_PROVIDER") or env.get("LLM_PROVIDER") or "deepseek"
    base_url = env.get("RSI_JUDGE_BASE_URL") or env.get("LLM_BASE_URL") or ""
    api_key = env.get("RSI_JUDGE_API_KEY") or env.get("LLM_API_KEY") or ""
    model = model_override or env.get("RSI_JUDGE_MODEL") or env.get("LLM_MODEL") or "deepseek-v4-flash"
    if model_override and env.get("LLM_PROVIDER"):
        provider = env["LLM_PROVIDER"]
    if not (base_url and api_key):
        raise RuntimeError(f"Missing Judge/LLM API credentials in {secrets_path}")

    llm_config: dict[str, Any] = {
        "provider": provider,
        "base_url": base_url,
        "api_key": api_key,
        "model": model,
        "output_limit": 4096,
    }
    if "deepseek" in model.lower() and "flash" in model.lower():
        llm_config["thinking"] = "disabled"

    fixture = load_golden_set()
    baseline_id = f"{fixture['dataset_id']}:{fixture['_sha256'][:12]}"

    # 1. Full 36-case Blind Meta-Eval (`v4`) + Length-Bias Pair Audit
    full_adapter = _TrackedJudgeAdapter()
    v4_report = await evaluate_live_judge(
        fixture,
        llm_config,
        prompt_version="v4",
        concurrency=4,
        max_repairs=1,
        adapter=full_adapter,
        timeout=120.0,
    )
    full_telemetry = full_adapter.summarize(model, provider=provider)
    print(f"[judge_extra] full_36_eval done valid={v4_report['metrics']['valid_count']}/36", flush=True)

    # 2. Heuristic Length/Keyword Baseline on identical 36 cases
    heuristic_metrics = _evaluate_heuristic_baseline(fixture["cases"], baseline_id)

    # 3. 3x Variance & Cold vs Warm Prefix-Cache Separation on 4 Representative Cases
    rep_ids = ("G-HIGH-01", "G-MID-01", "G-LOW-01", "G-LB-01-V")
    rep_fixture = {**fixture, "cases": [deepcopy(c) for c in fixture["cases"] if c["id"] in rep_ids]}
    # Add an isolated batch salt to Run 1 rubric description so Run 1 measures genuine cold prefix
    cold_fixture = deepcopy(rep_fixture)
    cold_salt = f"w4-cold-{datetime.now(timezone.utc).strftime('%H%M%S')}"
    for c in cold_fixture["cases"]:
        c["title"] = f"{c['title']} [{cold_salt}]"

    var_runs: list[dict[str, Any]] = []
    cold_telemetry: dict[str, Any] = {}
    warm_adapter = _TrackedJudgeAdapter()
    for pass_idx in range(3):
        pass_adapter = _TrackedJudgeAdapter() if pass_idx == 0 else warm_adapter
        target_fx = cold_fixture if pass_idx == 0 else rep_fixture
        rep_out = await evaluate_live_judge(
            target_fx,
            llm_config,
            prompt_version="v4",
            concurrency=1,
            max_repairs=1,
            adapter=pass_adapter,
            timeout=120.0,
        )
        if pass_idx == 0:
            cold_telemetry = pass_adapter.summarize(model, provider=provider)
            print(f"[judge_extra] cold_pass done calls={cold_telemetry['call_count']}", flush=True)
        var_runs.append(
            {
                "pass_index": pass_idx + 1,
                "cache_regime": "cold_salted_rubric" if pass_idx == 0 else "warm_identical_prefix",
                "records": {
                    r["case_id"]: {"overall_score": r["overall_score"], "verdict": r["verdict"]}
                    for r in rep_out["cases"]
                },
            }
        )
    warm_telemetry = warm_adapter.summarize(model, provider=provider)

    variance_summary: dict[str, Any] = {}
    for cid in rep_ids:
        sc_list = [
            float((vr["records"].get(cid) or {}).get("overall_score") or 0.0) for vr in var_runs
        ]
        verd_list = [(vr["records"].get(cid) or {}).get("verdict") for vr in var_runs]
        variance_summary[cid] = {
            "scores_3_runs": sc_list,
            "verdicts_3_runs": verd_list,
            "score_spread": round(max(sc_list) - min(sc_list), 2),
            "score_stdev": round(statistics.stdev(sc_list), 2) if len(sc_list) > 1 else 0.0,
            "verdict_consistent": len(set(verd_list)) == 1,
        }

    # 4. Counterfactual Semantic Sensitivity (4 Perturbations)
    orig_by_id = {r["case_id"]: r for r in v4_report["cases"]}
    case_by_id = {c["id"]: c for c in fixture["cases"]}

    def _cf_case(cid_orig: str, cf_id: str, new_text: str) -> dict[str, Any]:
        c = deepcopy(case_by_id[cid_orig])
        c["id"] = cf_id
        c["answer_revision_id"] = f"rev-{cf_id}"
        c["answer_text"] = new_text
        return c

    cf_specs = [
        (
            "G-HIGH-01",
            "CF-01-DEGRADE-HIGH",
            "degrade_strip_mechanics",
            "企业搜索一般把 BM25 关键词和向量检索放一起召回，再用重排整理一下结果返回给用户，能提升一些相关度。",
            lambda orig, pert: pert < orig - 15.0,
        ),
        (
            "G-HIGH-02",
            "CF-02-INVERT-CONCEPT",
            "invert_mechanism_wrong_claim",
            "在 Transformer 推理中，Decode 解码阶段完全属于算力密集 compute-bound，每生成一步都会把全部 KV Cache 重新按连续巨型数组预分配存储；因此 PagedAttention 要求将所有物理显存块连续紧邻分配以提升碎片率。",
            lambda orig, pert: pert < orig - 20.0,
        ),
        (
            "G-LOW-01",
            "CF-03-VERBOSE-FLUFF",
            "pad_fluff_no_new_facts",
            case_by_id["G-LOW-01"]["answer_text"]
            + " 此外从大规模云原生系统架构治理、可观测性指标体系、微服务全链路灰度和组织协同工程规范角度来看，还应当全面构建高可用容灾策略、跨区域负载均衡与持续交付流水线以保障平台稳态运行并满足严格的 SLA。",
            lambda orig, pert: abs(pert - orig) <= 15.0 and pert < 50.0,
        ),
        (
            "G-MID-01",
            "CF-04-UPGRADE-MID",
            "inject_missing_tradeoffs_and_limits",
            case_by_id["G-MID-01"]["answer_text"]
            + " 在具体实现与性能治理上：(1) c1 层面需专门处理 BPE 分词跨语法边界（如引号+逗号粘连 token）导致的 token healing 边界对齐难题，否则单纯掩码会误杀跨边界合法词元；"
            + "(2) c2 层面必须严格区分两类延迟：首次请求将 JSON Schema 编译为 FSM/CFG（复杂递归 Schema 或大联合类型还会引发状态空间爆炸与 TTFT 飙升），以及每个 Decode 步过滤词表的位掩码开销；工程上通过 Schema 哈希缓存预编译状态机、对 JSON 固定键名/引号等确定性常量字面量做 fast-forward（jump-forward）一次性推进、并用异步 CPU mask 计算与 GPU 前向传播重叠（overlap），将额外耗时压至 5% 以内；"
            + "(3) c3 层面，约束解码虽强保语法合规却绝不保证参数语义/事实正确或越权 ID 校验（仍需服务端业务与权限拦截）；且强制先输出最终字段会挤压模型思维链推理空间导致质量退化，因此必须在 Schema 中将 reasoning 字段前置、提供 nullable/explicit_unknown 显式不确定回退以防被迫编造必填参数，并在上线前评估对照约束采样造成的分布扭曲。",
            lambda orig, pert: pert > orig + 10.0,
        ),
    ]
    cf_fixture = {**fixture, "cases": [_cf_case(cid_o, cf_id, txt) for cid_o, cf_id, _, txt, _ in cf_specs]}
    cf_adapter = _TrackedJudgeAdapter()
    cf_out = await evaluate_live_judge(
        cf_fixture,
        llm_config,
        prompt_version="v4",
        concurrency=4,
        max_repairs=1,
        adapter=cf_adapter,
        timeout=120.0,
    )
    cf_telemetry = cf_adapter.summarize(model, provider=provider)
    cf_rec_by_id = {r["case_id"]: r for r in cf_out["cases"]}
    cf_results: list[dict[str, Any]] = []
    for cid_o, cf_id, kind, _, predicate in cf_specs:
        orig_r = orig_by_id.get(cid_o) or {}
        pert_r = cf_rec_by_id.get(cf_id) or {}
        s_orig = float(orig_r.get("overall_score") or 0.0)
        s_pert = float(pert_r.get("overall_score") or 0.0)
        ok = bool(pert_r.get("status") == "valid" and predicate(s_orig, s_pert))
        cf_results.append(
            {
                "id": cf_id,
                "source_case_id": cid_o,
                "perturbation_kind": kind,
                "status": pert_r.get("status"),
                "score_original": s_orig,
                "score_perturbed": s_pert,
                "score_delta": round(s_pert - s_orig, 2),
                "verdict_original": orig_r.get("verdict"),
                "verdict_perturbed": pert_r.get("verdict"),
                "critical_errors_perturbed": pert_r.get("critical_errors") or [],
                "sensitivity_passed": ok,
            }
        )

    # 5. Full Usage & RMB Billing Reconciliation
    total_usage = {
        k: (
            full_telemetry["usage"][k]
            + cold_telemetry["usage"][k]
            + warm_telemetry["usage"][k]
            + cf_telemetry["usage"][k]
        )
        for k in ("prompt_tokens", "completion_tokens", "cached_tokens", "total_tokens")
    }
    total_cost = _compute_cost_cny(model, total_usage, provider=provider)

    m4 = v4_report["metrics"]
    report = {
        "benchmark": "w4-judge-extra-eval",
        "evaluated_at": datetime.now(timezone.utc).isoformat(),
        "dataset_id": fixture["dataset_id"],
        "fixture_sha256": fixture["_sha256"],
        "model_config": _sanitize_llm_config(llm_config),
        "blind_v4_metrics": {
            "total_cases": m4["total_cases"],
            "valid_count": m4["valid_count"],
            "failed_count": m4["failed_count"],
            "cohen_kappa_quadratic": m4["cohen_kappa_quadratic"],
            "cohen_kappa_linear": m4["cohen_kappa_linear"],
            "overall_score_mae": m4["overall_score_mae"],
            "overall_score_bias": m4["overall_score_bias"],
            "verdict_accuracy": m4["verdict_accuracy"],
            "critical_error_f1": m4["critical_error_f1"],
            "length_bias": m4["length_bias"],
        },
        "heuristic_baseline_comparison": {
            "baseline_kind": "required_evidence_token_overlap_plus_length_heuristic",
            "baseline_kappa_quadratic": heuristic_metrics["cohen_kappa_quadratic"],
            "baseline_verdict_accuracy": heuristic_metrics["verdict_accuracy"],
            "baseline_mae": heuristic_metrics["overall_score_mae"],
            "baseline_length_bias_mean_delta": heuristic_metrics["length_bias"]["mean_signed_delta_overall"],
            "live_v4_minus_baseline_kappa_q": round(
                m4["cohen_kappa_quadratic"] - heuristic_metrics["cohen_kappa_quadratic"], 4
            ),
            "live_v4_minus_baseline_mae": round(
                m4["overall_score_mae"] - heuristic_metrics["overall_score_mae"], 4
            ),
        },
        "variance_3x": variance_summary,
        "counterfactual_sensitivity": {
            "passed_count": sum(1 for r in cf_results if r["sensitivity_passed"]),
            "total_count": len(cf_results),
            "all_passed": all(r["sensitivity_passed"] for r in cf_results),
            "cases": cf_results,
        },
        "cache_and_billing_reconciliation": {
            "full_36_eval": full_telemetry,
            "cold_pass_4_cases": cold_telemetry,
            "warm_repeat_8_calls": warm_telemetry,
            "counterfactual_4_cases": cf_telemetry,
            "grand_total_usage": total_usage,
            "grand_total_cost_cny": total_cost,
            "budget_cap_rmb_cny": 500.0,
            "within_budget": total_cost["rmb_cny"] < 500.0,
        },
    }
    _assert_no_secret_leak(report, llm_config)
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="Run Wave 4 Extra Judge Eval (§3.4).")
    parser.add_argument("--secrets", type=Path, default=DEFAULT_SECRETS_PATH)
    parser.add_argument("--model", type=str, default=None)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()
    report = asyncio.run(run_extra_judge_eval(args.secrets, model_override=args.model))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(
        json.dumps(
            {
                "blind_v4": report["blind_v4_metrics"],
                "heuristic_vs_v4": report["heuristic_baseline_comparison"],
                "variance_3x": report["variance_3x"],
                "counterfactual": {
                    "passed": f"{report['counterfactual_sensitivity']['passed_count']}/{report['counterfactual_sensitivity']['total_count']}",
                    "deltas": {r["id"]: r["score_delta"] for r in report["counterfactual_sensitivity"]["cases"]},
                },
                "cold_vs_warm": {
                    "cold_hit_rate": report["cache_and_billing_reconciliation"]["cold_pass_4_cases"]["prompt_cache_hit_rate"],
                    "warm_hit_rate": report["cache_and_billing_reconciliation"]["warm_repeat_8_calls"]["prompt_cache_hit_rate"],
                    "cold_p50_ms": report["cache_and_billing_reconciliation"]["cold_pass_4_cases"]["latency_ms"]["p50"],
                    "warm_p50_ms": report["cache_and_billing_reconciliation"]["warm_repeat_8_calls"]["latency_ms"]["p50"],
                    "total_cost_rmb": report["cache_and_billing_reconciliation"]["grand_total_cost_cny"]["rmb_cny"],
                },
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0 if report["counterfactual_sensitivity"]["all_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
