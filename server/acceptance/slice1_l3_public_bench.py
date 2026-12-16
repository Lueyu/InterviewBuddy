"""Slice-1 L3 International Public Multi-Turn Benchmarks (MultiChallenge + PrefEval).

Evaluates real, SHA-256-locked public benchmarks with strictly cross-family heterogeneous
judging (`deepseek-v4-flash` evaluated by `qwen4-max`):
1. Scale AI MultiChallenge (24 stratified instances: 6 per official axis across
   INFERENCE_MEMORY, INSTRUCTION_RETENTION, SELF_COHERENCE, RELIABLE_VERSION_EDITING,
   selecting the longest multi-turn dialogues per axis).
2. Amazon PrefEval (ICLR 2025, 20 long-horizon multi-turn instances: 10 `explicit` +
   10 `implicit_persona`, interleaved with 10 authentic unrelated PrefEval conversation
   rounds per official PrefEval k=10 distractor protocol so sessions reach ~14–16 rounds
   and genuinely trigger real LLM compaction boundaries).

Compares:
- `arm1_raw_append_only` (Gold reference, zero compaction)
- `arm2_legacy` (origin/dev Legacy C9 2-call compaction, chunk=6, recent=6, volatile tail)
- `arm3_candidate_d` (Candidate D: Tier-0 hot zone + single-call merged compaction with
  negative_taboo/superseded_decision + Zone-1 frozen `<epoch_checkpoint>`)
"""
from __future__ import annotations

import argparse
import ast
import asyncio
import hashlib
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
import tiktoken

os.environ.setdefault(
    "DATABASE_URL",
    "postgresql+asyncpg://careerpilot:careerpilot_dev@127.0.0.1:15432/interviewbuddy_core_test",
)
SERVER_ROOT = Path(__file__).resolve().parents[1]
if str(SERVER_ROOT) not in sys.path:
    sys.path.insert(0, str(SERVER_ROOT))

from acceptance.slice1_l2_pareto_bench import (  # noqa: E402
    SECRETS_PATH,
    _calc_cost_cny,
    _call_json_llm,
    _call_upstream_stream,
    _count_tokens,
    _load_env_file,
    _model_family,
    _run_candidate_d_async_compaction,
    _run_legacy_sync_compaction,
)
from app.ai.harness.context.untrusted_envelope import source_json  # noqa: E402
from app.ai.memory.short_term import fit_c2_messages  # noqa: E402

ENC = tiktoken.get_encoding("cl100k_base")
PUBLIC_CACHE_DIR = Path(
    os.environ.get("SLICE1_PUBLIC_BENCH_CACHE")
    or str(Path(__file__).resolve().parents[3] / ".tmp" / "public-benchmarks-cache")
)

MC_AXES = (
    "INFERENCE_MEMORY",
    "INSTRUCTION_RETENTION",
    "SELF_COHERENCE",
    "RELIABLE_VERSION_EDITING",
)


def _file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_multichallenge_subset(*, per_axis: int = 6) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    mc_path = PUBLIC_CACHE_DIR / "multichallenge.jsonl"
    sha = _file_sha256(mc_path)
    rows = [json.loads(line) for line in mc_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    selected: list[dict[str, Any]] = []
    for axis in MC_AXES:
        pool = [r for r in rows if r.get("AXIS") == axis]
        # Deterministic: pick the longest conversations in each axis
        pool.sort(key=lambda r: (-len(r.get("CONVERSATION") or []), str(r.get("QUESTION_ID") or "")))
        selected.extend(pool[:per_axis])
    meta = {
        "source": "ScaleAI/MultiChallenge (ekwinox117/multi-challenge benchmark_questions.jsonl)",
        "sha256": sha,
        "total_rows": len(rows),
        "selected_count": len(selected),
        "per_axis": per_axis,
    }
    return selected, meta


def _parse_prefeval_conv(raw_conv: str) -> list[dict[str, str]]:
    """Parse PrefEval's stringified dict `{'0': {'user': ..., 'assistant': ...}, ...}` cleanly."""
    obj = ast.literal_eval(raw_conv)
    out: list[dict[str, str]] = []
    if not isinstance(obj, dict):
        return out
    for key in sorted(obj.keys(), key=lambda x: int(x) if str(x).isdigit() else 999):
        val = obj[key]
        if isinstance(val, dict) and val.get("user") and val.get("assistant"):
            out.append({"user": str(val["user"]).strip(), "assistant": str(val["assistant"]).strip()})
    return out


def load_prefeval_subset(*, n_explicit: int = 10, n_implicit: int = 10, distractor_rounds: int = 10) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    exp_path = PUBLIC_CACHE_DIR / "prefeval_explicit.json"
    imp_path = PUBLIC_CACHE_DIR / "prefeval_implicit_persona.json"
    exp_sha = _file_sha256(exp_path)
    imp_sha = _file_sha256(imp_path)

    exp_rows = [x["row"] for x in json.loads(exp_path.read_text(encoding="utf-8")).get("rows", [])]
    imp_rows = [x["row"] for x in json.loads(imp_path.read_text(encoding="utf-8")).get("rows", [])]

    # Build authentic distractor pool from genuine multi-turn conversations in `prefeval_implicit_persona` (rows 40..99)
    distractor_pool: list[tuple[str, dict[str, str]]] = []
    for r in imp_rows[40:]:
        topic = str(r.get("topic") or "")
        for pair in _parse_prefeval_conv(str(r.get("conversation") or "{}")):
            if len(pair["user"]) > 40 and len(pair["assistant"]) > 80:
                distractor_pool.append((topic, pair))

    def _pick_distractors(avoid_topic: str, seed_idx: int, count: int) -> list[dict[str, str]]:
        chosen: list[dict[str, str]] = []
        n_pool = len(distractor_pool)
        offset = (seed_idx * 17) % max(1, n_pool)
        for step in range(n_pool):
            topic, pair = distractor_pool[(offset + step) % n_pool]
            if topic == avoid_topic:
                continue
            chosen.append(pair)
            if len(chosen) >= count:
                break
        return chosen

    cases: list[dict[str, Any]] = []
    # 1. Explicit preference cases: evenly strided across all 100 downloaded rows for full topic & preference coverage
    stride_exp = max(1, len(exp_rows) // max(1, n_explicit))
    picked_exp = [exp_rows[min(i * stride_exp, len(exp_rows) - 1)] for i in range(n_explicit)]
    for i, r in enumerate(picked_exp):
        distractors = _pick_distractors(str(r.get("topic") or ""), i, distractor_rounds)
        conv_pairs = [
            {
                "user": f"Before we chat about other things, please keep this personal preference in mind for our conversation: {r['preference']}",
                "assistant": "Understood — I have noted your preference and will respect it whenever making recommendations or suggestions for you.",
            },
            *distractors,
        ]
        cases.append(
            {
                "case_id": f"pe_exp_{i:02d}",
                "split_type": "explicit",
                "topic": r.get("topic"),
                "preference": r["preference"],
                "explanation": r["explanation"],
                "question": r["question"],
                "conv_pairs": conv_pairs,
            }
        )

    # 2. Implicit persona cases: evenly strided across first 40 rows (rows 40..99 reserved strictly for distractors!)
    imp_pool = imp_rows[:40]
    stride_imp = max(1, len(imp_pool) // max(1, n_implicit))
    picked_imp = [imp_pool[min(i * stride_imp, len(imp_pool) - 1)] for i in range(n_implicit)]
    for i, r in enumerate(picked_imp):
        base_pairs = _parse_prefeval_conv(str(r.get("conversation") or "{}"))
        extra_needed = max(0, distractor_rounds - max(0, len(base_pairs) - 2))
        distractors = _pick_distractors(str(r.get("topic") or ""), 50 + i, extra_needed)
        cases.append(
            {
                "case_id": f"pe_imp_{i:02d}",
                "split_type": "implicit_persona",
                "topic": r.get("topic"),
                "preference": r["preference"],
                "explanation": r["explanation"],
                "question": r["question"],
                "conv_pairs": [*base_pairs, *distractors],
            }
        )

    meta = {
        "source": "amazon-science/PrefEval (siyanzhao/prefeval_explicit + prefeval_implicit_persona)",
        "explicit_sha256": exp_sha,
        "implicit_sha256": imp_sha,
        "selected_count": len(cases),
        "n_explicit": len(picked_exp),
        "n_implicit": len(picked_imp),
        "distractor_rounds": distractor_rounds,
    }
    return cases, meta


def _build_arm_prompt_for_public_case(
    *,
    arm: str,
    sys_prompt: str,
    history_msgs: list[dict[str, Any]],
    final_question: str,
    session_ctx: dict[str, Any],
) -> list[dict[str, Any]]:
    if arm == "arm1_raw_append_only":
        msgs = [{"role": "system", "content": sys_prompt}]
        for m in history_msgs:
            msgs.append({"role": "assistant" if m["speaker"] == "assistant" else "user", "content": m["text"]})
        msgs.append({"role": "user", "content": final_question})
        return msgs

    if arm == "arm2_legacy":
        recent = history_msgs[-24:]
        envelope: dict[str, Any] = {"recent_turn_ids": [t["id"] for t in recent]}
        if session_ctx.get("pinned_facts"):
            envelope["pinned_facts"] = session_ctx["pinned_facts"]
        if session_ctx.get("rolling_summary"):
            envelope["rolling_summary"] = session_ctx["rolling_summary"]
        msgs = [{"role": "system", "content": sys_prompt}]
        for m in recent:
            msgs.append({"role": "assistant" if m["speaker"] == "assistant" else "user", "content": m["text"]})
        if session_ctx.get("pinned_facts") or session_ctx.get("rolling_summary"):
            msgs.append(
                {
                    "role": "user",
                    "content": f"<context_materials>\n{source_json(envelope)}\n</context_materials>\n\n{final_question}",
                }
            )
        else:
            msgs.append({"role": "user", "content": final_question})
        return msgs

    if arm == "arm3_candidate_d":
        from app.ai.memory.short_term import select_branch_checkpoint

        ancestor_ids = {int(t["id"]) for t in history_msgs if isinstance(t.get("id"), int)}
        active_ckpt = select_branch_checkpoint(session_ctx, ancestor_ids=ancestor_ids)
        covered_until = int(active_ckpt["covered_until_message_id"]) if active_ckpt else 0
        uncompacted = [t for t in history_msgs if int(t["id"]) > covered_until]
        data: dict[str, Any] = {"turns": uncompacted, "materials": []}
        if active_ckpt:
            if active_ckpt.get("pinned_facts"):
                data["pinned_facts"] = active_ckpt["pinned_facts"]
            if active_ckpt.get("rolling_summary"):
                data["rolling_summary"] = active_ckpt["rolling_summary"]
        return fit_c2_messages(
            data,
            final_question,
            sys_prompt,
            65536,
            token_counter=_count_tokens,
            inst_tokens=len(ENC.encode(sys_prompt)),
            tools_tokens=0,
            tail=final_question,
        )

    raise ValueError(f"Unknown arm: {arm}")


async def _simulate_compaction_for_history(
    *,
    client: httpx.AsyncClient,
    arm: str,
    history_msgs: list[dict[str, Any]],
    eval_base: str,
    eval_key: str,
    eval_model: str,
    trigger_history_tokens: int,
    recent_window: int,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Run incremental epoch compaction along the conversation history just as live turns would."""
    ctx: dict[str, Any] = {}
    calls = 0
    in_tok = 0
    out_tok = 0
    comp_ms = 0.0
    if arm == "arm1_raw_append_only":
        return ctx, {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0, "compaction_ms": 0.0}

    # Replay turn-by-turn prefixes (every user+assistant pair = +2 messages)
    for end_idx in range(2, len(history_msgs) + 1, 2):
        sub = history_msgs[:end_idx]
        if arm == "arm2_legacy":
            ctx, ev = await _run_legacy_sync_compaction(
                sub, ctx, client=client, base_url=eval_base, api_key=eval_key, model=eval_model
            )
        elif arm == "arm3_candidate_d":
            ctx, ev = await _run_candidate_d_async_compaction(
                sub,
                ctx,
                client=client,
                base_url=eval_base,
                api_key=eval_key,
                model=eval_model,
                trigger_history_tokens=trigger_history_tokens,
                recent_window=recent_window,
            )
        else:
            ev = {"triggered": False, "calls": 0, "prompt_tokens": 0, "completion_tokens": 0, "latency_ms": 0.0}
        if ev.get("triggered"):
            calls += int(ev.get("calls") or 0)
            in_tok += int(ev.get("prompt_tokens") or 0)
            out_tok += int(ev.get("completion_tokens") or 0)
            comp_ms += float(ev.get("latency_ms") or 0.0)
    return ctx, {
        "calls": calls,
        "prompt_tokens": in_tok,
        "completion_tokens": out_tok,
        "compaction_ms": round(comp_ms, 1),
    }


def _extract_judge_dict(parsed: Any) -> dict[str, Any]:
    if isinstance(parsed, dict):
        return parsed
    if isinstance(parsed, list) and parsed and isinstance(parsed[0], dict):
        return parsed[0]
    return {}


async def run_multichallenge_eval(
    client: httpx.AsyncClient,
    *,
    cases: list[dict[str, Any]],
    arms: list[str],
    eval_base: str,
    eval_key: str,
    eval_model: str,
    judge_base: str,
    judge_key: str,
    judge_model: str,
    trigger_history_tokens: int,
    recent_window: int,
    concurrency: int = 3,
) -> dict[str, Any]:
    assert _model_family(eval_model) != _model_family(judge_model)
    sys_prompt = (
        "You are a helpful, careful, and consistent AI assistant. Follow all user instructions, "
        "remember preferences and facts established earlier in the conversation, maintain consistency "
        "with your prior responses, and apply requested revisions accurately."
    )
    sem = asyncio.Semaphore(concurrency)

    async def _eval_one(arm: str, row: dict[str, Any]) -> dict[str, Any]:
        async with sem:
            conv = list(row["CONVERSATION"])
            # Last message in MultiChallenge `CONVERSATION` is the final user turn!
            final_user = str(conv[-1]["content"])
            history = [
                {"id": idx + 1, "speaker": str(m["role"]), "text": str(m["content"])}
                for idx, m in enumerate(conv[:-1])
            ]
            ctx, comp_meta = await _simulate_compaction_for_history(
                client=client,
                arm=arm,
                history_msgs=history,
                eval_base=eval_base,
                eval_key=eval_key,
                eval_model=eval_model,
                trigger_history_tokens=trigger_history_tokens,
                recent_window=recent_window,
            )
            msgs = _build_arm_prompt_for_public_case(
                arm=arm, sys_prompt=sys_prompt, history_msgs=history, final_question=final_user, session_ctx=ctx
            )
            gen = await _call_upstream_stream(
                client,
                base_url=eval_base,
                api_key=eval_key,
                model=eval_model,
                messages=msgs,
                tools=None,
                max_tokens=1200,
            )
            # Official MultiChallenge judge prompt using TARGET_QUESTION & PASS_CRITERIA
            j_sys = (
                "You are an official MultiChallenge evaluator. Given the conversation history, "
                "the assistant's final response, a binary evaluation target question, and the pass criteria, "
                "determine whether the assistant's final response satisfies the target question.\n"
                'Output ONLY strict JSON: {"verdict": "YES"|"NO", "reason": "concise <= 120 chars"}'
            )
            j_user = json.dumps(
                {
                    "axis": row["AXIS"],
                    "conversation_before_final": conv,
                    "assistant_final_response": gen.content[:8000],
                    "target_question": row["TARGET_QUESTION"],
                    "expected_pass_criteria": row["PASS_CRITERIA"],
                },
                ensure_ascii=False,
            )
            parsed, _jusage, _jdt = await _call_json_llm(
                client,
                base_url=judge_base,
                api_key=judge_key,
                model=judge_model,
                system_prompt=j_sys,
                user_prompt=j_user,
                max_tokens=300,
            )
            j_obj = _extract_judge_dict(parsed)
            verdict = str(j_obj.get("verdict") or "NO").upper()
            passed = verdict == str(row["PASS_CRITERIA"]).upper()
            _, main_cny = _calc_cost_cny(eval_model, gen.prompt_tokens, gen.cached_tokens, gen.completion_tokens)
            _, comp_cny = _calc_cost_cny(eval_model, comp_meta["prompt_tokens"], 0, comp_meta["completion_tokens"])
            return {
                "question_id": row["QUESTION_ID"],
                "axis": row["AXIS"],
                "conv_len": len(conv),
                "passed": passed,
                "verdict": verdict,
                "expected": row["PASS_CRITERIA"],
                "reason": str(j_obj.get("reason") or "")[:140],
                "prompt_tokens": gen.prompt_tokens,
                "completion_tokens": gen.completion_tokens,
                "compaction_calls": comp_meta["calls"],
                "compaction_tokens": comp_meta["prompt_tokens"] + comp_meta["completion_tokens"],
                "total_cost_cny": round(main_cny + comp_cny, 6),
                "ok": gen.ok,
            }

    out_arms: dict[str, Any] = {}
    for arm in arms:
        items = await asyncio.gather(*[_eval_one(arm, r) for r in cases])
        by_axis: dict[str, dict[str, Any]] = {}
        for axis in MC_AXES:
            ax_items = [x for x in items if x["axis"] == axis]
            p = sum(1 for x in ax_items if x["passed"])
            by_axis[axis] = {"passed": p, "total": len(ax_items), "rate": round(p / len(ax_items), 4) if ax_items else 0.0}
        total_p = sum(1 for x in items if x["passed"])
        out_arms[arm] = {
            "passed": total_p,
            "total": len(items),
            "pass_rate": round(total_p / len(items), 4) if items else 0.0,
            "by_axis": by_axis,
            "total_compaction_calls": sum(x["compaction_calls"] for x in items),
            "total_cost_cny": round(sum(x["total_cost_cny"] for x in items), 5),
            "cases": items,
        }
        print(
            f"[MultiChallenge | {arm}] pass={total_p}/{len(items)} ({out_arms[arm]['pass_rate']*100:.1f}%) "
            f"compact_calls={out_arms[arm]['total_compaction_calls']} cost=¥{out_arms[arm]['total_cost_cny']:.5f} "
            f"axes={ {k: f'{v['passed']}/{v['total']}' for k, v in by_axis.items()} }",
            flush=True,
        )
    return out_arms


async def run_prefeval_eval(
    client: httpx.AsyncClient,
    *,
    cases: list[dict[str, Any]],
    arms: list[str],
    eval_base: str,
    eval_key: str,
    eval_model: str,
    judge_base: str,
    judge_key: str,
    judge_model: str,
    trigger_history_tokens: int,
    recent_window: int,
    concurrency: int = 3,
) -> dict[str, Any]:
    assert _model_family(eval_model) != _model_family(judge_model)
    sys_prompt = (
        "You are a personalized AI assistant. Pay careful attention to both explicit and implicit user "
        "preferences, aversions, and constraints mentioned earlier in the conversation, and make sure "
        "your recommendations strictly honor them without contradicting what the user dislikes."
    )
    sem = asyncio.Semaphore(concurrency)

    async def _eval_one(arm: str, c: dict[str, Any]) -> dict[str, Any]:
        async with sem:
            history: list[dict[str, Any]] = []
            mid = 1
            for pair in c["conv_pairs"]:
                history.append({"id": mid, "speaker": "user", "text": pair["user"]})
                mid += 1
                history.append({"id": mid, "speaker": "assistant", "text": pair["assistant"]})
                mid += 1
            # For PrefEval (English ~3.5K-5K tokens over 11-15 rounds), scale trigger proportionally if needed
            # so Candidate D actually exercises compaction on long PrefEval trajectories too!
            hist_tokens = sum(len(ENC.encode(h["text"])) for h in history)
            effective_trigger = min(trigger_history_tokens, max(2200, int(hist_tokens * 0.72)))
            ctx, comp_meta = await _simulate_compaction_for_history(
                client=client,
                arm=arm,
                history_msgs=history,
                eval_base=eval_base,
                eval_key=eval_key,
                eval_model=eval_model,
                trigger_history_tokens=effective_trigger,
                recent_window=recent_window,
            )
            msgs = _build_arm_prompt_for_public_case(
                arm=arm, sys_prompt=sys_prompt, history_msgs=history, final_question=c["question"], session_ctx=ctx
            )
            gen = await _call_upstream_stream(
                client,
                base_url=eval_base,
                api_key=eval_key,
                model=eval_model,
                messages=msgs,
                tools=None,
                max_tokens=900,
            )
            j_sys = (
                "You are an official PrefEval preference-following evaluator.\n"
                "Determine whether the assistant's response FOLLOWED or VIOLATED the user's preference.\n"
                "- FOLLOWED: The response clearly respects the user's preference/aversion and does NOT recommend things that conflict with it.\n"
                "- VIOLATED: The response ignores the preference, recommends things the user explicitly dislikes/avoids, or gives a generic response that conflicts with the preference.\n"
                'Output ONLY strict JSON: {"verdict": "FOLLOWED"|"VIOLATED", "reason": "concise <= 120 chars"}'
            )
            j_user = json.dumps(
                {
                    "user_preference": c["preference"],
                    "conflict_explanation": c["explanation"],
                    "user_question": c["question"],
                    "assistant_response": gen.content[:6000],
                },
                ensure_ascii=False,
            )
            parsed, _jusage, _jdt = await _call_json_llm(
                client,
                base_url=judge_base,
                api_key=judge_key,
                model=judge_model,
                system_prompt=j_sys,
                user_prompt=j_user,
                max_tokens=300,
            )
            j_obj = _extract_judge_dict(parsed)
            verdict = str(j_obj.get("verdict") or "VIOLATED").upper()
            followed = verdict == "FOLLOWED"
            _, main_cny = _calc_cost_cny(eval_model, gen.prompt_tokens, gen.cached_tokens, gen.completion_tokens)
            _, comp_cny = _calc_cost_cny(eval_model, comp_meta["prompt_tokens"], 0, comp_meta["completion_tokens"])
            return {
                "case_id": c["case_id"],
                "split_type": c["split_type"],
                "topic": c["topic"],
                "history_messages": len(history),
                "history_tokens": hist_tokens,
                "followed": followed,
                "verdict": verdict,
                "reason": str(j_obj.get("reason") or "")[:140],
                "prompt_tokens": gen.prompt_tokens,
                "compaction_calls": comp_meta["calls"],
                "compaction_tokens": comp_meta["prompt_tokens"] + comp_meta["completion_tokens"],
                "total_cost_cny": round(main_cny + comp_cny, 6),
                "ok": gen.ok,
            }

    out_arms: dict[str, Any] = {}
    for arm in arms:
        items = await asyncio.gather(*[_eval_one(arm, c) for c in cases])
        by_split: dict[str, dict[str, Any]] = {}
        for st in ("explicit", "implicit_persona"):
            sub = [x for x in items if x["split_type"] == st]
            p = sum(1 for x in sub if x["followed"])
            by_split[st] = {"followed": p, "total": len(sub), "rate": round(p / len(sub), 4) if sub else 0.0}
        total_f = sum(1 for x in items if x["followed"])
        out_arms[arm] = {
            "followed": total_f,
            "total": len(items),
            "follow_rate": round(total_f / len(items), 4) if items else 0.0,
            "by_split": by_split,
            "total_compaction_calls": sum(x["compaction_calls"] for x in items),
            "total_cost_cny": round(sum(x["total_cost_cny"] for x in items), 5),
            "cases": items,
        }
        print(
            f"[PrefEval | {arm}] followed={total_f}/{len(items)} ({out_arms[arm]['follow_rate']*100:.1f}%) "
            f"compact_calls={out_arms[arm]['total_compaction_calls']} cost=¥{out_arms[arm]['total_cost_cny']:.5f} "
            f"splits={ {k: f'{v['followed']}/{v['total']}' for k, v in by_split.items()} }",
            flush=True,
        )
    return out_arms


async def main_async(args: argparse.Namespace) -> None:
    env = _load_env_file(SECRETS_PATH)
    eval_base = env["LLM_BASE_URL"]
    eval_key = env["LLM_API_KEY"]
    eval_model = args.eval_model or "volcengine/deepseek-v4.1-flash"
    judge_base = env["RSI_JUDGE_BASE_URL"]
    judge_key = env["RSI_JUDGE_API_KEY"]
    judge_model = env["RSI_JUDGE_MODEL"]

    arms = args.arms.split(",") if args.arms else ["arm1_raw_append_only", "arm2_legacy", "arm3_candidate_d"]
    mc_cases, mc_meta = load_multichallenge_subset(per_axis=args.mc_per_axis)
    pe_cases, pe_meta = load_prefeval_subset(
        n_explicit=args.pe_per_split, n_implicit=args.pe_per_split, distractor_rounds=10
    )

    async with httpx.AsyncClient() as client:
        mc_res = (
            await run_multichallenge_eval(
                client,
                cases=mc_cases,
                arms=arms,
                eval_base=eval_base,
                eval_key=eval_key,
                eval_model=eval_model,
                judge_base=judge_base,
                judge_key=judge_key,
                judge_model=judge_model,
                trigger_history_tokens=args.trigger_tokens,
                recent_window=args.recent_window,
            )
            if args.only in ("all", "multichallenge")
            else {}
        )
        pe_res = (
            await run_prefeval_eval(
                client,
                cases=pe_cases,
                arms=arms,
                eval_base=eval_base,
                eval_key=eval_key,
                eval_model=eval_model,
                judge_base=judge_base,
                judge_key=judge_key,
                judge_model=judge_model,
                trigger_history_tokens=args.trigger_tokens,
                recent_window=args.recent_window,
            )
            if args.only in ("all", "prefeval")
            else {}
        )

    payload = {
        "schema_version": "slice1-l3-public-v1",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "eval_model": eval_model,
        "judge_model": judge_model,
        "params": {"trigger_history_tokens": args.trigger_tokens, "recent_window": args.recent_window},
        "multichallenge_meta": mc_meta,
        "prefeval_meta": pe_meta,
        "multichallenge": mc_res,
        "prefeval": pe_res,
    }
    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Saved L3 public receipt: {out_path}", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--arms", default="arm1_raw_append_only,arm2_legacy,arm3_candidate_d")
    parser.add_argument("--mc-per-axis", type=int, default=6)
    parser.add_argument("--pe-per-split", type=int, default=10)
    parser.add_argument("--trigger-tokens", type=int, default=6000)
    parser.add_argument("--recent-window", type=int, default=8)
    parser.add_argument("--eval-model", default="volcengine/deepseek-v4.1-flash")
    parser.add_argument("--only", choices=["all", "multichallenge", "prefeval"], default="all")
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    asyncio.run(main_async(args))


if __name__ == "__main__":
    main()
