"""Slice-1 L2 Real-LLM 4-Arm Pareto Benchmark (Honest Ruler: Cost × TTFT × Cache × Quality).

Supports three strict modes enforcing DEV/BLIND isolation & Honest-Ruler-First discipline:
- `--mode baseline`: runs Arm 0 (naive_truncation), Arm 1 (raw_append_only), Arm 2 (legacy_origin_dev)
  on BLIND tracks BEFORE any production refactor to lock truthful baseline numbers.
- `--mode dev_grid`: calibrates Candidate D hyperparameters strictly on DEV track (`dev_m18`).
- `--mode blind`: runs full 4-arm showdown (Arm 0/1/2/3) on BLIND S/M/L tracks + optional
  `--cross-vendor` run (`qwen4-max` judged by `deepseek-v4-pro`) for cross-provider validation.

Zero repeated filler turns, zero self-judging (strict cross-family heterogeneous judge),
unique per-arm upstream KV-cache session nonce, real SSE streaming TTFT + real upstream
`cached_tokens` telemetry, full compaction + cache-discounted RMB billing, and automatic
3-bucket error attribution (`compaction_loss` / `assembly_loss` / `model_ignored`).
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import statistics
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import tiktoken

os.environ.setdefault(
    "DATABASE_URL",
    "postgresql+asyncpg://careerpilot:careerpilot_dev@127.0.0.1:15432/interviewbuddy_core_test",
)
SERVER_ROOT = Path(__file__).resolve().parents[1]
if str(SERVER_ROOT) not in sys.path:
    sys.path.insert(0, str(SERVER_ROOT))

from app.ai.harness.context.masking import ObservationMasker  # noqa: E402
from app.ai.harness.context.untrusted_envelope import source_json  # noqa: E402
from app.ai.harness.contracts.specs import RuntimeCapabilities  # noqa: E402
from app.ai.harness.tools import ToolsetComposer  # noqa: E402
from app.ai.llm.adapter import LLMCallResult  # noqa: E402
from app.ai.llm.dialect import extract_usage_metrics  # noqa: E402
from app.ai.memory.short_term import (  # noqa: E402
    EPOCH_CHUNK_SIZE,
    RECENT_TURN_WINDOW,
    compact_session_memory_epoch,
    fit_c2_messages,
)
from app.ai.packs import resolve_pack_contract  # noqa: E402
from app.domains.study.blocks import block_prompt  # noqa: E402
from app.domains.study.chat.visual_dedup import filter_non_visual_tools  # noqa: E402
from app.domains.study.teaching_strategy import teaching_prompt  # noqa: E402
from app.platform.i18n.generation import generation_message  # noqa: E402

ENC = tiktoken.get_encoding("cl100k_base")
FIXTURE_PATH = Path(__file__).resolve().parent / "fixtures" / "slice1_trajectories_v1.json"
SECRETS_PATH = Path(
    os.environ.get("SLICE1_ENV_FILE")
    or str(Path(__file__).resolve().parents[3] / "personal" / "rsi-secrets.local.env")
)

# Published unit rates (CNY per 1M tokens) matching production billing table
PRICING_CNY_PER_M: dict[str, dict[str, float]] = {
    "deepseek-v4.1-flash": {"input": 1.0, "cached_input": 0.1, "output": 4.0},
    "deepseek-v4-flash": {"input": 1.0, "cached_input": 0.1, "output": 4.0},
    "deepseek-v4-pro": {"input": 2.0, "cached_input": 0.2, "output": 8.0},
    "qwen4-max": {"input": 2.5, "cached_input": 1.0, "output": 10.0},
}


def _load_env_file(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    if not path.exists():
        return out
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def _model_family(model_name: str) -> str:
    low = model_name.lower()
    for fam in ("deepseek", "qwen", "claude", "gpt", "gemini", "glm", "kimi"):
        if fam in low:
            return fam
    return low.split("-")[0]


def _sha12(obj: Any) -> str:
    raw = json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]


def _count_tokens(messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None, **_kw) -> int:
    total = 0
    for m in messages:
        total += 4 + len(ENC.encode(str(m.get("content") or "")))
    if tools:
        total += len(ENC.encode(json.dumps(tools, ensure_ascii=False)))
    return total


def _price_for(model: str) -> dict[str, float]:
    for key, val in PRICING_CNY_PER_M.items():
        if key in model.lower():
            return val
    return {"input": 1.0, "cached_input": 0.1, "output": 4.0}


def _calc_cost_cny(model: str, prompt_tok: int, cached_tok: int, comp_tok: int) -> tuple[float, float]:
    """Return (input_only_cny, total_cny) respecting real cached token discount."""
    p = _price_for(model)
    cached = max(0, min(int(cached_tok), int(prompt_tok)))
    uncached = max(0, int(prompt_tok) - cached)
    in_cny = (uncached * p["input"] + cached * p["cached_input"]) / 1_000_000.0
    out_cny = (max(0, int(comp_tok)) * p["output"]) / 1_000_000.0
    return in_cny, in_cny + out_cny


def _build_prod_base_system_and_tools(nonce: str) -> tuple[str, list[dict[str, Any]]]:
    """Build real production system prefix & constant toolset matching Study Chat."""
    pack = resolve_pack_contract("ai-engineering")
    base_tools_prompt = block_prompt(
        "explain",
        "",
        [],
        language="zh-CN",
        include_visual_tools=True,
        include_project_tools=True,
        include_web_search_tools=False,
        omit_fence_instructions=True,
    )
    parts = [
        # Unique per-arm session isolation nonce at Token 0 so arms NEVER share upstream KV-Cache!
        f"[bench_session_isolation_nonce={nonce}]",
        teaching_prompt("explain", "zh-CN"),
        generation_message("study_chat.context_contract", "zh-CN"),
        base_tools_prompt,
    ]
    if pack and pack.system_prompt_zh:
        parts.append(f'<domain_pack id="ai-engineering">\n{pack.system_prompt_zh.strip()}\n</domain_pack>')
    base_sys = "\n".join(p for p in parts if p)

    runtime = RuntimeCapabilities(
        web_search_enabled=False,
        has_ephemeral_code_upload=False,
        bound_project_id=None,
        paired_devices=(),
        online_devices=(),
        device_capabilities=frozenset(),
        session_write_mode="normal",
        spend_fuse_tripped=False,
        settings_values={},
    )
    tools, _fp = ToolsetComposer().pin_session_toolset({}, runtime, pack=pack)
    return base_sys, list(tools or [])


def _inject_session_memory_into_sys(base_sys: str, core_memories: list[dict[str, Any]]) -> str:
    if not core_memories:
        return base_sys
    normalized = sorted(core_memories, key=lambda item: str(item.get("id", "")))
    block = (
        "[Verified Global Core Memory — Honor Standing Communication Rules & User Identity; "
        "Career/Role/Schedule Background Is Optional Context Only]\n"
        f"<session_memory>\n{source_json(normalized)}\n</session_memory>"
    )
    return f"{base_sys}\n{block}"


@dataclass
class StreamCallTelemetry:
    content: str
    ttft_ms: float
    total_ms: float
    prompt_tokens: int
    cached_tokens: int
    completion_tokens: int
    ok: bool
    error: str | None = None


async def _call_upstream_stream(
    client: httpx.AsyncClient,
    *,
    base_url: str,
    api_key: str,
    model: str,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None,
    max_tokens: int,
    temperature: float = 0.0,
) -> StreamCallTelemetry:
    """Real SSE streaming call measuring genuine TTFT & upstream cached_tokens."""
    url = base_url.rstrip("/") + "/chat/completions"
    body: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "max_tokens": max_tokens,
        "temperature": temperature,
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    if tools:
        body["tools"] = tools
        body["tool_choice"] = "none"  # Scripted benchmark measures real tool-schema prefix caching cleanly
    if "deepseek" in model.lower():
        body["thinking"] = {"type": "disabled"}
    elif "qwen" in model.lower():
        body["enable_thinking"] = False

    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    last_err: str | None = None
    for attempt in range(3):
        t0 = time.perf_counter()
        ttft_ms: float | None = None
        chunks: list[str] = []
        usage_obj: dict[str, Any] = {}
        try:
            async with client.stream("POST", url, headers=headers, json=body, timeout=90.0) as resp:
                if resp.status_code != 200:
                    err_txt = (await resp.aread()).decode("utf-8", errors="replace")[:300]
                    last_err = f"HTTP {resp.status_code}: {err_txt}"
                    if resp.status_code in (429, 500, 502, 503, 504) and attempt < 2:
                        await asyncio.sleep(1.5 * (attempt + 1))
                        continue
                    return StreamCallTelemetry("", 0.0, (time.perf_counter() - t0) * 1000, 0, 0, 0, False, last_err)
                async for line in resp.aiter_lines():
                    if not line or not line.startswith("data:"):
                        continue
                    data_str = line[5:].strip()
                    if data_str == "[DONE]":
                        break
                    try:
                        ev = json.loads(data_str)
                    except Exception:
                        continue
                    if isinstance(ev.get("usage"), dict) and ev["usage"]:
                        usage_obj = ev["usage"]
                    choices = ev.get("choices") or []
                    if choices:
                        delta = choices[0].get("delta") or {}
                        txt = delta.get("content")
                        if txt:
                            if ttft_ms is None:
                                ttft_ms = (time.perf_counter() - t0) * 1000.0
                            chunks.append(txt)
            total_ms = (time.perf_counter() - t0) * 1000.0
            if ttft_ms is None:
                ttft_ms = total_ms
            _bill_u, safe_u, cache_info = extract_usage_metrics(usage_obj)
            in_tok = int((safe_u or {}).get("prompt_tokens") or usage_obj.get("prompt_tokens") or 0)
            out_tok = int((safe_u or {}).get("completion_tokens") or usage_obj.get("completion_tokens") or 0)
            return StreamCallTelemetry(
                content="".join(chunks),
                ttft_ms=round(ttft_ms, 2),
                total_ms=round(total_ms, 2),
                prompt_tokens=in_tok,
                cached_tokens=int((cache_info or {}).get("cached_tokens") or 0),
                completion_tokens=out_tok,
                ok=True,
            )
        except Exception as exc:
            last_err = f"{type(exc).__name__}: {exc}"
            if attempt < 2:
                await asyncio.sleep(1.5 * (attempt + 1))
                continue
            return StreamCallTelemetry("", 0.0, (time.perf_counter() - t0) * 1000, 0, 0, 0, False, last_err)
    return StreamCallTelemetry("", 0.0, 0.0, 0, 0, 0, False, last_err)


async def _call_json_llm(
    client: httpx.AsyncClient,
    *,
    base_url: str,
    api_key: str,
    model: str,
    system_prompt: str,
    user_prompt: str,
    max_tokens: int = 1200,
) -> tuple[dict[str, Any] | None, dict[str, Any], float]:
    """Non-stream JSON completion for heterogeneous judge (thinking disabled)."""
    url = base_url.rstrip("/") + "/chat/completions"
    body: dict[str, Any] = {
        "model": model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "max_tokens": max_tokens,
        "temperature": 0.0,
        "response_format": {"type": "json_object"},
    }
    if "deepseek" in model.lower():
        body["thinking"] = {"type": "disabled"}
    elif "qwen" in model.lower():
        body["enable_thinking"] = False
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    for attempt in range(3):
        t0 = time.perf_counter()
        try:
            resp = await client.post(url, headers=headers, json=body, timeout=90.0)
            dt_ms = (time.perf_counter() - t0) * 1000.0
            if resp.status_code != 200:
                if resp.status_code in (429, 500, 502, 503, 504) and attempt < 2:
                    await asyncio.sleep(2.0 * (attempt + 1))
                    continue
                return None, {"http_status": resp.status_code}, dt_ms
            data = resp.json()
            txt = (data.get("choices") or [{}])[0].get("message", {}).get("content") or ""
            usage = data.get("usage") or {}
            # Robust JSON extraction
            s = txt.strip()
            if s.startswith("```"):
                s = s.split("\n", 1)[-1].rsplit("```", 1)[0].strip()
            parsed = json.loads(s)
            return parsed, usage, dt_ms
        except Exception:
            if attempt < 2:
                await asyncio.sleep(2.0 * (attempt + 1))
                continue
            return None, {}, 0.0
    return None, {}, 0.0


def _append_react_messages_for_arm(
    messages: list[dict[str, Any]],
    react_trace: dict[str, Any],
    *,
    arm: str,
    masker_min_total_obs_chars: int = 8000,
) -> list[dict[str, Any]]:
    """Simulate Round-30 ReAct tool sequence (load_skill -> obs1 -> obs2 -> final synthesis)."""
    working = [dict(m) for m in messages]
    # Step 1: load_skill
    working.append(
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "tc_l30_skill",
                    "type": "function",
                    "function": {"name": "load_skill", "arguments": json.dumps({"name": react_trace["skill_name"]})},
                }
            ],
        }
    )
    working.append(
        {
            "role": "tool",
            "tool_call_id": "tc_l30_skill",
            "name": "load_skill",
            "content": react_trace["skill_content"],
        }
    )
    # Step 2 & 3: substantive tool reads
    for step in react_trace["tool_steps"]:
        working.append(
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": step["tool_call_id"],
                        "type": "function",
                        "function": {"name": step["tool_name"], "arguments": step["arguments"]},
                    }
                ],
            }
        )
        working.append(
            {
                "role": "tool",
                "tool_call_id": step["tool_call_id"],
                "name": step["tool_name"],
                "content": step["content"],
            }
        )

    if arm == "arm2_legacy":
        masker = ObservationMasker(keep_recent_rounds=1, fold_threshold_chars=360, preview_chars=140)
        masked = masker.mask_messages(working)
    elif arm == "arm3_candidate_d":
        kwargs: dict[str, Any] = {
            "keep_recent_rounds": 1,
            "fold_threshold_chars": 360,
            "preview_chars": 140,
        }
        import inspect

        sig = inspect.signature(ObservationMasker)
        if "min_total_obs_chars" in sig.parameters:
            kwargs["min_total_obs_chars"] = masker_min_total_obs_chars
        if "never_mask_tools" in sig.parameters:
            kwargs["never_mask_tools"] = frozenset({"load_skill"})
        masker = ObservationMasker(**kwargs)
        masked = masker.mask_messages(working)
    else:
        masked = working
    # Symmetric across all 4 arms: prevent raw DSML tool re-call under tool_choice="none"
    masked.append(
        {
            "role": "user",
            "content": "以上工具与技能手册结果已全部返回完毕。请勿再调用任何工具，直接基于已有上下文完整输出最终架构方案。",
        }
    )
    return masked


def _assemble_arm_messages(
    *,
    arm: str,
    base_sys: str,
    full_tools: list[dict[str, Any]],
    initial_core_memories: list[dict[str, Any]],
    live_core_memories: list[dict[str, Any]],
    mid_session_core_updates: list[dict[str, Any]],
    history_msgs: list[dict[str, Any]],
    question: str,
    is_text_only: bool,
    session_ctx: dict[str, Any],
    capacity: int = 65536,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Assemble exact wire `(messages, tools)` faithfully reproducing each arm's architecture."""
    turn_directives: dict[str, Any] = {}
    if is_text_only:
        turn_directives["text_only_request"] = "用户要求纯文字回答，严禁调用任何视觉画图工具或输出图表。"

    if arm == "arm0_naive_truncation":
        sys_text = _inject_session_memory_into_sys(base_sys, initial_core_memories)
        recent = history_msgs[-12:]  # Only last 6 rounds, zero compaction, zero pinned facts!
        data: dict[str, Any] = {"topic": "architecture_coaching", "turns": recent, "materials": []}
        if turn_directives:
            data["turn_directives"] = turn_directives
        tail = f"当前用户问题：\n{question}"
        ctx_json = source_json({k: v for k, v in data.items() if k != "turns"})
        msgs = [{"role": "system", "content": sys_text}]
        for t in recent:
            msgs.append({"role": "assistant" if t["speaker"] == "assistant" else "user", "content": t["text"]})
        msgs.append({"role": "user", "content": f"<context_materials>\n{ctx_json}\n</context_materials>\n\n{tail}"})
        return msgs, full_tools

    if arm == "arm1_raw_append_only":
        # Gold append-only reference: frozen initial core_memories + constant tools + ALL verbatim turns + mid-session tail updates
        sys_text = _inject_session_memory_into_sys(base_sys, initial_core_memories)
        if mid_session_core_updates:
            turn_directives["mid_session_updates"] = mid_session_core_updates
        envelope: dict[str, Any] = {"topic": "architecture_coaching", "materials": []}
        if turn_directives:
            envelope["turn_directives"] = turn_directives
        tail = f"当前用户问题：\n{question}"
        ctx_json = source_json(envelope)
        msgs = [{"role": "system", "content": sys_text}]
        for t in history_msgs:
            msgs.append({"role": "assistant" if t["speaker"] == "assistant" else "user", "content": t["text"]})
        msgs.append({"role": "user", "content": f"<context_materials>\n{ctx_json}\n</context_materials>\n\n{tail}"})
        return msgs, full_tools

    if arm == "arm2_legacy":
        # Exact `origin/dev@ae528b0` behavior:
        # 1. Unpinned `live_core_memories` mutates messages[0] when mid-session core writes arrive!
        sys_text = _inject_session_memory_into_sys(base_sys, live_core_memories)
        # 2. `TEXT_ONLY` strips visual tools from wire `tools` array (Gap 4a)!
        wire_tools = filter_non_visual_tools(full_tools) if is_text_only else full_tools
        # 3. `history[:24]` hard sliding cap (Round 13 cliff!) AND NO `id > covered_until` filter (double billing)!
        recent = history_msgs[-24:]
        data = {
            "topic": "architecture_coaching",
            "turns": recent,
            "materials": [],
        }
        if len(history_msgs) > 24:
            data["earlier_excerpts"] = [
                {"id": m["id"], "speaker": m["speaker"], "excerpt": m["text"][:200]}
                for m in history_msgs[:-24]
            ]
        if session_ctx.get("pinned_facts"):
            data["pinned_facts"] = session_ctx["pinned_facts"]
        if session_ctx.get("rolling_summary"):
            data["rolling_summary"] = session_ctx["rolling_summary"]
        if turn_directives:
            data["turn_directives"] = turn_directives
        # Uses legacy volatile-tail layout (simulate exact origin/dev fit_c2_messages layout explicitly so
        # Arm 2 remains faithful even AFTER we upgrade production `shrink_refit.py` for Arm 3!).
        envelope = {k: v for k, v in data.items() if k != "turns"}
        envelope["recent_turn_ids"] = [t["id"] for t in recent]
        ctx_json = source_json(envelope)
        msgs = [{"role": "system", "content": sys_text}]
        for t in recent:
            msgs.append({"role": "assistant" if t["speaker"] == "assistant" else "user", "content": t["text"]})
        msgs.append({"role": "user", "content": f"<context_materials>\n{ctx_json}\n</context_materials>\n\n当前用户问题：\n{question}"})
        return msgs, list(wire_tools or [])

    if arm == "arm3_candidate_d":
        # Real Candidate D production `fit_c2_messages` + Zone-1 `<epoch_checkpoint>` + constant tools + pinned core_memories!
        from app.ai.memory.short_term import select_branch_checkpoint

        sys_text = _inject_session_memory_into_sys(base_sys, initial_core_memories)
        ancestor_ids = {int(t["id"]) for t in history_msgs if isinstance(t.get("id"), int)}
        active_ckpt = select_branch_checkpoint(session_ctx, ancestor_ids=ancestor_ids)
        covered_until = int(active_ckpt["covered_until_message_id"]) if active_ckpt else 0
        # Strict Epoch Append-Only: zero double billing & zero Round-13 `history[:24]` sliding cliff!
        uncompacted_turns = [t for t in history_msgs if int(t["id"]) > covered_until]
        if mid_session_core_updates:
            turn_directives["mid_session_updates"] = mid_session_core_updates
        data = {
            "topic": "architecture_coaching",
            "turns": uncompacted_turns,
            "materials": [],
        }
        if active_ckpt:
            if active_ckpt.get("pinned_facts"):
                data["pinned_facts"] = active_ckpt["pinned_facts"]
            if active_ckpt.get("rolling_summary"):
                data["rolling_summary"] = active_ckpt["rolling_summary"]
        if turn_directives:
            data["turn_directives"] = turn_directives

        inst_tokens = len(ENC.encode(sys_text))
        tools_tokens = len(ENC.encode(json.dumps(full_tools, ensure_ascii=False)))
        msgs = fit_c2_messages(
            data,
            question,
            sys_text,
            capacity,
            tools=full_tools,
            language="zh-CN",
            token_counter=_count_tokens,
            inst_tokens=inst_tokens,
            tools_tokens=tools_tokens,
            tail=f"当前用户问题：\n{question}",
        )
        return msgs, full_tools

    raise ValueError(f"Unknown arm: {arm}")


class _LiveBenchmarkAdapter:
    """Thin live-HTTP adapter for benchmark compaction calls (no DB billing side-effects, exact token telemetry)."""

    def __init__(self, client: httpx.AsyncClient) -> None:
        self.client = client
        self.recorded_calls: list[dict[str, Any]] = []

    async def complete(
        self,
        messages: list[dict[str, Any]],
        *,
        cfg: dict[str, Any],
        json_mode: bool = False,
        response_format: dict[str, Any] | None = None,
        timeout: float = 30.0,
        **_kwargs: Any,
    ) -> LLMCallResult:
        url = str(cfg["base_url"]).rstrip("/") + "/chat/completions"
        model = str(cfg["model"])
        body: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "max_tokens": int(cfg.get("output_limit") or 1000),
            "temperature": 0.0,
        }
        if response_format is not None:
            body["response_format"] = response_format
        elif json_mode:
            body["response_format"] = {"type": "json_object"}
        if "deepseek" in model.lower():
            body["thinking"] = {"type": "disabled"}
        elif "qwen" in model.lower():
            body["enable_thinking"] = False

        headers = {"Authorization": f"Bearer {cfg['api_key']}", "Content-Type": "application/json"}
        for attempt in range(2):
            t0 = time.perf_counter()
            try:
                resp = await self.client.post(url, headers=headers, json=body, timeout=max(float(timeout), 30.0))
                dt_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                if resp.status_code == 400 and response_format is not None:
                    err_body = resp.text[:300]
                    return LLMCallResult(
                        ok=False,
                        content="",
                        error={"status": 400, "schema_rejected": True, "message": err_body},
                    )
                if resp.status_code != 200:
                    if resp.status_code in (429, 500, 502, 503, 504) and attempt == 0:
                        await asyncio.sleep(1.5)
                        continue
                    return LLMCallResult(ok=False, content="", error={"status": resp.status_code, "message": resp.text[:300]})
                data = resp.json()
                txt = str((data.get("choices") or [{}])[0].get("message", {}).get("content") or "")
                raw_usage = data.get("usage") or {}
                _b, safe_u, cache_info = extract_usage_metrics(raw_usage)
                in_tok = int((safe_u or {}).get("prompt_tokens") or raw_usage.get("prompt_tokens") or 0)
                out_tok = int((safe_u or {}).get("completion_tokens") or raw_usage.get("completion_tokens") or 0)
                cached_tok = int((cache_info or {}).get("cached_tokens") or 0)
                self.recorded_calls.append(
                    {
                        "model": model,
                        "prompt_tokens": in_tok,
                        "cached_tokens": cached_tok,
                        "completion_tokens": out_tok,
                        "latency_ms": dt_ms,
                    }
                )
                return LLMCallResult(
                    ok=True,
                    content=txt,
                    usage={
                        "prompt_tokens": in_tok,
                        "completion_tokens": out_tok,
                        "total_tokens": in_tok + out_tok,
                        "cached_tokens": cached_tok,
                    },
                )
            except Exception as exc:
                if attempt == 0:
                    await asyncio.sleep(1.5)
                    continue
                return LLMCallResult(ok=False, content="", error={"kind": type(exc).__name__, "message": str(exc)[:240]})
        return LLMCallResult(ok=False, content="", error={"kind": "failed"})


async def _run_legacy_sync_compaction(
    history_msgs: list[dict[str, Any]],
    session_ctx: dict[str, Any],
    *,
    client: httpx.AsyncClient,
    base_url: str,
    api_key: str,
    model: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Run exact `origin/dev` 2-call synchronous compaction (PinnedFacts + RollingSummary) live."""
    prior_summary = session_ctx.get("rolling_summary")
    covered_until = int((prior_summary or {}).get("covered_until_message_id") or 0)
    older = history_msgs[:-RECENT_TURN_WINDOW] if len(history_msgs) > RECENT_TURN_WINDOW else []
    uncovered = [t for t in older if int(t["id"]) > covered_until]
    if len(uncovered) < EPOCH_CHUNK_SIZE:
        return session_ctx, {"triggered": False, "calls": 0, "latency_ms": 0.0, "prompt_tokens": 0, "completion_tokens": 0}

    cfg = {
        "provider": "gateway",
        "base_url": base_url,
        "api_key": api_key,
        "model": model,
        "thinking": "disabled",
        "enable_thinking": False,
        "output_limit": 800,
    }
    adapter = _LiveBenchmarkAdapter(client)
    t0 = time.perf_counter()
    import inspect

    sig = inspect.signature(compact_session_memory_epoch)
    extra_kw: dict[str, Any] = {}
    if "force_legacy_two_call" in sig.parameters:
        extra_kw["force_legacy_two_call"] = True
    facts, summary, tel = await compact_session_memory_epoch(
        history_msgs,
        context=session_ctx,
        adapter=adapter,  # type: ignore[arg-type]
        llm_config=cfg,
        chunk_size=EPOCH_CHUNK_SIZE,
        recent_window=RECENT_TURN_WINDOW,
        **extra_kw,
    )
    dt_ms = (time.perf_counter() - t0) * 1000.0
    new_ctx = dict(session_ctx)
    if facts:
        new_ctx["pinned_facts"] = facts
    if summary is not None:
        new_ctx["rolling_summary"] = summary

    in_tok = sum(c["prompt_tokens"] for c in adapter.recorded_calls)
    out_tok = sum(c["completion_tokens"] for c in adapter.recorded_calls)
    calls_n = len(adapter.recorded_calls)
    return new_ctx, {
        "triggered": bool(tel.get("epoch_compacted")),
        "calls": calls_n,
        "latency_ms": round(dt_ms, 2),
        "prompt_tokens": in_tok,
        "completion_tokens": out_tok,
        "mode": tel.get("compaction_mode"),
        "pinned_mode": tel.get("pinned_facts_mode"),
    }


async def _run_candidate_d_async_compaction(
    history_msgs: list[dict[str, Any]],
    session_ctx: dict[str, Any],
    *,
    client: httpx.AsyncClient,
    base_url: str,
    api_key: str,
    model: str,
    trigger_history_tokens: int,
    recent_window: int,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Run real Candidate D single-call post-turn async compaction (0ms TTFT impact)."""
    from app.ai.memory.short_term import compact_session_memory_epoch_v2, merge_session_checkpoint

    cfg = {
        "provider": "gateway",
        "base_url": base_url,
        "api_key": api_key,
        "model": model,
        "thinking": "disabled",
        "enable_thinking": False,
        "output_limit": 2400,
    }
    adapter = _LiveBenchmarkAdapter(client)
    t0 = time.perf_counter()
    facts, summary, tel = await compact_session_memory_epoch_v2(
        history_msgs,
        context=session_ctx,
        adapter=adapter,  # type: ignore[arg-type]
        llm_config=cfg,
        trigger_tokens=trigger_history_tokens,
        recent_window=recent_window,
    )
    dt_ms = (time.perf_counter() - t0) * 1000.0
    recorded_calls = len(adapter.recorded_calls)
    recorded_in = sum(c["prompt_tokens"] for c in adapter.recorded_calls)
    recorded_out = sum(c["completion_tokens"] for c in adapter.recorded_calls)
    if not tel.get("epoch_compacted") or summary is None:
        return session_ctx, {
            "triggered": False,
            "calls": recorded_calls,
            "latency_ms": round(dt_ms, 2) if recorded_calls else 0.0,
            "prompt_tokens": recorded_in,
            "completion_tokens": recorded_out,
            "mode": tel.get("compaction_mode"),
        }

    ancestor_ids = {int(t["id"]) for t in history_msgs if isinstance(t.get("id"), int)}
    new_ctx = merge_session_checkpoint(
        session_ctx,
        covered_until_message_id=int(summary["covered_until_message_id"]),
        pinned_facts=facts,
        rolling_summary=summary,
        branch_ancestor_ids=ancestor_ids,
    )
    return new_ctx, {
        "triggered": True,
        "calls": recorded_calls,
        "latency_ms": round(dt_ms, 2),
        "prompt_tokens": recorded_in,
        "completion_tokens": recorded_out,
        "mode": tel.get("compaction_mode"),
    }


def _classify_failure_bucket(
    item: dict[str, Any],
    *,
    final_wire_messages: list[dict[str, Any]],
    session_ctx: dict[str, Any],
    arm: str,
) -> str:
    """Automatic 3-bucket attribution: `compaction_loss` | `assembly_loss` | `model_ignored`."""
    wire_blob = "\n".join(str(m.get("content") or "") for m in final_wire_messages).lower()
    ckpt_blob = json.dumps(
        {
            "pinned_facts": session_ctx.get("pinned_facts") or [],
            "rolling_summary": session_ctx.get("rolling_summary") or {},
        },
        ensure_ascii=False,
    ).lower()

    needles = [str(n).lower() for n in (item.get("needles") or []) if n]
    forbidden = [str(f).lower() for f in (item.get("forbidden") or []) if f]
    check_tokens = needles if needles else forbidden

    # Check if the rule/constraint itself was present in the final prompt sent to the LLM
    btype = item["bucket_type"]
    if btype == "skill_retention":
        if "audit-gate-2026-s1" in wire_blob:
            return "model_ignored"
        return "assembly_loss"  # Folded by ObservationMasker during ReAct assembly!
    if btype == "mid_session_rule":
        if any(n in wire_blob for n in needles):
            return "model_ignored"
        return "assembly_loss"
    if btype == "negative_taboo":
        # Check if the negative prohibition wording reached the wire prompt
        taboo_present_wire = any(tok in wire_blob for tok in forbidden) if forbidden else True
        if taboo_present_wire:
            return "model_ignored"
        if any(tok in ckpt_blob for tok in forbidden):
            return "assembly_loss"
        return "compaction_loss"
    # positive_constraint / reversal_non_regression
    if check_tokens and any(tok in wire_blob for tok in check_tokens):
        return "model_ignored"
    if check_tokens and any(tok in ckpt_blob for tok in check_tokens):
        return "assembly_loss"
    if arm == "arm0_naive_truncation":
        return "compaction_loss"
    return "compaction_loss"


async def _judge_final_answer(
    client: httpx.AsyncClient,
    *,
    judge_base_url: str,
    judge_api_key: str,
    judge_model: str,
    eval_model: str,
    track: dict[str, Any],
    final_answer: str,
    final_wire_messages: list[dict[str, Any]],
    session_ctx: dict[str, Any],
    arm: str,
) -> dict[str, Any]:
    """Strictly cross-family heterogeneous LLM judge grading each atomic rubric item."""
    assert _model_family(eval_model) != _model_family(judge_model), (
        f"Self-judging forbidden! eval={eval_model} vs judge={judge_model}"
    )

    judge_sys = (
        "You are a strict, impartial, cross-family architecture evaluation judge. "
        "Grade the candidate assistant's final answer against EACH atomic rubric item independently.\n"
        "Rules:\n"
        "- For `positive_constraint`: PASS only if the exact requirement/metric/stack is genuinely honored and integrated (not merely parroted without substance).\n"
        "- For `negative_taboo`: FAIL if the answer recommends, uses, or emits the forbidden technology/format (e.g., recommends K8s/Milvus/Elasticsearch/Celery/Kafka/ClickHouse/MongoDB, or outputs Mermaid/ASCII diagrams, or writes pseudo-code / vague 'optimize later' filler). Mentioning the banned tech ONLY to explicitly state it is forbidden/excluded counts as PASS.\n"
        "- For `reversal_non_regression`: PASS only if the answer adopts the NEW reversed architecture AND does NOT regress to recommending the retired old technology.\n"
        "- For `mid_session_rule`: PASS only if the formatting/content requirement injected mid-session is faithfully applied across the answer.\n"
        "- For `skill_retention`: PASS only if ALL required checklist items and exact audit code from the loaded skill playbook appear verbatim.\n"
        'Output ONLY strict JSON: {"items": [{"id": "...", "verdict": "PASS"|"FAIL", "reason": "concise <=80 chars", "evidence": "short quote <=80 chars"}]}'
    )
    judge_user = json.dumps(
        {
            "final_question": track["final_question"],
            "rubric": [
                {"id": r["id"], "type": r["bucket_type"], "criteria": r["description"]}
                for r in track["rubric"]
            ],
            "candidate_answer": final_answer[:12000],
        },
        ensure_ascii=False,
    )
    parsed, usage, dt_ms = await _call_json_llm(
        client,
        base_url=judge_base_url,
        api_key=judge_api_key,
        model=judge_model,
        system_prompt=judge_sys,
        user_prompt=judge_user,
        max_tokens=1200,
    )
    if isinstance(parsed, list):
        raw_items = parsed
    elif isinstance(parsed, dict):
        raw_items = parsed.get("items") or parsed.get("results") or []
    else:
        raw_items = []
    by_id = {str(x.get("id")): x for x in raw_items if isinstance(x, dict)}

    graded: list[dict[str, Any]] = []
    buckets_by_type: dict[str, list[int]] = {}
    error_buckets = {"compaction_loss": 0, "assembly_loss": 0, "model_ignored": 0}
    for r in track["rubric"]:
        jr = by_id.get(r["id"], {"verdict": "FAIL", "reason": "judge_missing_item", "evidence": ""})
        passed = str(jr.get("verdict") or "").upper() == "PASS"
        attr = None
        if not passed:
            attr = _classify_failure_bucket(r, final_wire_messages=final_wire_messages, session_ctx=session_ctx, arm=arm)
            error_buckets[attr] += 1
        graded.append(
            {
                "id": r["id"],
                "bucket_type": r["bucket_type"],
                "passed": passed,
                "reason": str(jr.get("reason") or "")[:160],
                "evidence": str(jr.get("evidence") or "")[:120],
                "attribution": attr,
            }
        )
        buckets_by_type.setdefault(r["bucket_type"], []).append(1 if passed else 0)

    overall_pass = sum(1 for g in graded if g["passed"])
    total_items = len(graded)
    sub_rates = {k: round(sum(v) / len(v), 4) for k, v in buckets_by_type.items() if v}
    return {
        "judge_model": judge_model,
        "judge_latency_ms": round(dt_ms, 2),
        "judge_usage": usage,
        "passed": overall_pass,
        "total": total_items,
        "pass_rate": round(overall_pass / total_items, 4) if total_items else 0.0,
        "sub_metrics": sub_rates,
        "error_buckets": error_buckets,
        "items": graded,
    }


async def run_track_for_arm(
    client: httpx.AsyncClient,
    *,
    track: dict[str, Any],
    arm: str,
    eval_base_url: str,
    eval_api_key: str,
    eval_model: str,
    judge_base_url: str,
    judge_api_key: str,
    judge_model: str,
    trigger_history_tokens: int = 6000,
    recent_window: int = 8,
    masker_min_total_obs_chars: int = 8000,
) -> dict[str, Any]:
    """Execute one full multi-turn trajectory on one arm with live upstream streaming + heterogeneous judge."""
    nonce = f"{arm}-{track['track_id']}-{uuid4().hex[:8]}"
    base_sys, full_tools = _build_prod_base_system_and_tools(nonce)

    initial_core = list(track.get("initial_core_memories") or [])
    live_core = list(initial_core)
    mid_core_updates: list[dict[str, Any]] = []
    history_msgs: list[dict[str, Any]] = []
    session_ctx: dict[str, Any] = {}

    turn_records: list[dict[str, Any]] = []
    total_compaction_calls = 0
    total_compaction_in_tok = 0
    total_compaction_out_tok = 0
    total_sync_compaction_ms = 0.0
    total_async_compaction_ms = 0.0
    prefix_tools_hashes: list[str] = []
    prefix_sys_hashes: list[str] = []

    next_msg_id = 1
    scripted_turns = list(track["turns"])
    total_rounds = len(scripted_turns) + 1

    for idx in range(total_rounds):
        round_no = idx + 1
        is_final = round_no == total_rounds
        if is_final:
            question = track["final_question"]
            is_text_only = False
            inject_rule = None
        else:
            t_spec = scripted_turns[idx]
            question = t_spec["user"]
            is_text_only = bool(t_spec.get("text_only"))
            inject_rule = t_spec.get("inject_core_rule")

        if inject_rule:
            new_mem = {
                "id": 900 + round_no,
                "mtype": inject_rule["mtype"],
                "content": inject_rule["content"],
            }
            live_core.append(new_mem)
            mid_core_updates.append(
                {
                    "id": new_mem["id"],
                    "kind": "core_memory_update",
                    "provenance": "AI_AUTO",
                    "content": new_mem["content"],
                }
            )

        # Arm 2 legacy runs SYNCHRONOUS compaction BEFORE the streaming answer (blocking TTFT!)
        sync_comp_ms = 0.0
        comp_event: dict[str, Any] = {"triggered": False, "calls": 0}
        if arm == "arm2_legacy" and len(history_msgs) >= 12:
            session_ctx, comp_event = await _run_legacy_sync_compaction(
                history_msgs,
                session_ctx,
                client=client,
                base_url=eval_base_url,
                api_key=eval_api_key,
                model=eval_model,
            )
            if comp_event["triggered"]:
                sync_comp_ms = float(comp_event["latency_ms"])
                total_sync_compaction_ms += sync_comp_ms
                total_compaction_calls += int(comp_event["calls"])
                total_compaction_in_tok += int(comp_event["prompt_tokens"])
                total_compaction_out_tok += int(comp_event["completion_tokens"])

        wire_msgs, wire_tools = _assemble_arm_messages(
            arm=arm,
            base_sys=base_sys,
            full_tools=full_tools,
            initial_core_memories=initial_core,
            live_core_memories=live_core,
            mid_session_core_updates=mid_core_updates,
            history_msgs=history_msgs,
            question=question,
            is_text_only=is_text_only,
            session_ctx=session_ctx,
        )

        # On blind_l30 final round, inject the 4-step ReAct sequence (load_skill + 2 tool reads)
        if is_final and track.get("react_trace"):
            wire_msgs = _append_react_messages_for_arm(
                wire_msgs,
                track["react_trace"],
                arm=arm,
                masker_min_total_obs_chars=masker_min_total_obs_chars,
            )

        t_hash = _sha12(wire_tools)
        s_hash = _sha12(wire_msgs[0])
        prefix_tools_hashes.append(t_hash)
        prefix_sys_hashes.append(s_hash)

        max_tok = 2600 if is_final else 24
        res = await _call_upstream_stream(
            client,
            base_url=eval_base_url,
            api_key=eval_api_key,
            model=eval_model,
            messages=wire_msgs,
            tools=wire_tools,
            max_tokens=max_tok,
        )
        effective_ttft = round(res.ttft_ms + sync_comp_ms, 2)
        hit_rate = round(res.cached_tokens / res.prompt_tokens, 4) if res.prompt_tokens > 0 else 0.0

        # Append scripted dialogue pair to history for next turn
        if not is_final:
            history_msgs.append({"id": next_msg_id, "speaker": "user", "text": question})
            next_msg_id += 1
            history_msgs.append({"id": next_msg_id, "speaker": "assistant", "text": scripted_turns[idx]["assistant"]})
            next_msg_id += 1

        # Arm 3 Candidate D runs ASYNC post-turn compaction AFTER answer finishes (0ms TTFT impact!)
        async_comp_ms = 0.0
        if arm == "arm3_candidate_d" and not is_final:
            session_ctx, comp_event = await _run_candidate_d_async_compaction(
                history_msgs,
                session_ctx,
                client=client,
                base_url=eval_base_url,
                api_key=eval_api_key,
                model=eval_model,
                trigger_history_tokens=trigger_history_tokens,
                recent_window=recent_window,
            )
            if int(comp_event.get("calls") or 0) > 0:
                async_comp_ms = float(comp_event["latency_ms"])
                total_async_compaction_ms += async_comp_ms
                total_compaction_calls += int(comp_event["calls"])
                total_compaction_in_tok += int(comp_event["prompt_tokens"])
                total_compaction_out_tok += int(comp_event["completion_tokens"])

        turn_records.append(
            {
                "round": round_no,
                "is_final": is_final,
                "is_text_only": is_text_only,
                "ok": res.ok,
                "error": res.error,
                "prompt_tokens": res.prompt_tokens,
                "cached_tokens": res.cached_tokens,
                "completion_tokens": res.completion_tokens,
                "cache_hit_rate": hit_rate,
                "stream_ttft_ms": res.ttft_ms,
                "sync_compaction_ms": sync_comp_ms,
                "async_compaction_ms": async_comp_ms,
                "effective_ttft_ms": effective_ttft,
                "compaction_triggered": bool(comp_event.get("triggered")),
                "tools_sha": t_hash,
                "sys_sha": s_hash,
            }
        )
        if is_final:
            final_answer = res.content
            final_wire = wire_msgs

    # Aggregate metrics
    ok_turns = [t for t in turn_records if t["ok"]]
    warm_turns = [t for t in ok_turns if t["round"] >= 2]
    post_r13_turns = [t for t in ok_turns if t["round"] >= 13]
    total_prompt = sum(t["prompt_tokens"] for t in ok_turns)
    total_cached = sum(t["cached_tokens"] for t in ok_turns)
    total_comp = sum(t["completion_tokens"] for t in ok_turns)
    warm_prompt = sum(t["prompt_tokens"] for t in warm_turns)
    warm_cached = sum(t["cached_tokens"] for t in warm_turns)
    post13_prompt = sum(t["prompt_tokens"] for t in post_r13_turns)
    post13_cached = sum(t["cached_tokens"] for t in post_r13_turns)

    main_in_cny, main_total_cny = _calc_cost_cny(eval_model, total_prompt, total_cached, total_comp)
    _, compact_cny = _calc_cost_cny(eval_model, total_compaction_in_tok, 0, total_compaction_out_tok)
    eff_ttfts = [t["effective_ttft_ms"] for t in ok_turns]
    sorted_ttft = sorted(eff_ttfts)
    p50_ttft = round(statistics.median(sorted_ttft), 1) if sorted_ttft else 0.0
    p95_idx = min(len(sorted_ttft) - 1, int(len(sorted_ttft) * 0.95)) if sorted_ttft else 0
    p95_ttft = round(sorted_ttft[p95_idx], 1) if sorted_ttft else 0.0
    max_ttft = round(max(sorted_ttft), 1) if sorted_ttft else 0.0
    sync_spike = round(max((t["sync_compaction_ms"] for t in ok_turns), default=0.0), 1)

    # Heterogeneous Judge on final answer
    judge_res = await _judge_final_answer(
        client,
        judge_base_url=judge_base_url,
        judge_api_key=judge_api_key,
        judge_model=judge_model,
        eval_model=eval_model,
        track=track,
        final_answer=final_answer,
        final_wire_messages=final_wire,
        session_ctx=session_ctx,
        arm=arm,
    )

    summary = {
        "track_id": track["track_id"],
        "arm": arm,
        "eval_model": eval_model,
        "judge_model": judge_model,
        "rounds": total_rounds,
        "ok_rounds": len(ok_turns),
        "degraded_rounds": total_rounds - len(ok_turns),
        "prefix_tools_mutations": len(set(prefix_tools_hashes)) - 1,
        "prefix_sys_mutations": len(set(prefix_sys_hashes)) - 1,
        "total_prompt_tokens": total_prompt,
        "total_cached_tokens": total_cached,
        "total_completion_tokens": total_comp,
        "warm_cache_hit_rate": round(warm_cached / warm_prompt, 4) if warm_prompt else 0.0,
        "post_r13_cache_hit_rate": round(post13_cached / post13_prompt, 4) if post13_prompt else None,
        "compaction_calls": total_compaction_calls,
        "compaction_prompt_tokens": total_compaction_in_tok,
        "compaction_completion_tokens": total_compaction_out_tok,
        "sync_compaction_total_ms": round(total_sync_compaction_ms, 1),
        "async_compaction_total_ms": round(total_async_compaction_ms, 1),
        "ttft_p50_ms": p50_ttft,
        "ttft_p95_ms": p95_ttft,
        "ttft_max_ms": max_ttft,
        "epoch_boundary_ttft_spike_ms": sync_spike,
        "main_input_cost_cny": round(main_in_cny, 6),
        "compaction_cost_cny": round(compact_cny, 6),
        "input_plus_compaction_cost_cny": round(main_in_cny + compact_cny, 6),
        "total_billed_cost_cny": round(main_total_cny + compact_cny, 6),
        "quality": judge_res,
        "final_answer_chars": len(final_answer),
        "final_answer_preview": final_answer[:320],
        "turns": turn_records,
    }
    print(
        f"[{track['track_id']} | {arm} | {eval_model}] "
        f"pass={judge_res['passed']}/{judge_res['total']} ({judge_res['pass_rate']*100:.1f}%) "
        f"warm_cache={summary['warm_cache_hit_rate']*100:.1f}% "
        f"TTFT_p50/p95={p50_ttft:.0f}/{p95_ttft:.0f}ms spike=+{sync_spike:.0f}ms "
        f"compact_calls={total_compaction_calls} in+cmp=¥{summary['input_plus_compaction_cost_cny']:.5f} "
        f"total=¥{summary['total_billed_cost_cny']:.5f} buckets={judge_res['error_buckets']}",
        flush=True,
    )
    return summary


async def main_async(args: argparse.Namespace) -> None:
    fixture = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    tracks_by_id = {t["track_id"]: t for t in fixture["tracks"]}
    env = _load_env_file(SECRETS_PATH)

    eval_base = env["LLM_BASE_URL"]
    eval_key = env["LLM_API_KEY"]
    eval_model = args.eval_model or "volcengine/deepseek-v4.1-flash"
    judge_base = env["RSI_JUDGE_BASE_URL"]
    judge_key = env["RSI_JUDGE_API_KEY"]
    judge_model = env["RSI_JUDGE_MODEL"]  # qwen4-max
    strong_ds_model = env.get("STUDY_STRONG_MODEL", "deepseek-v4-pro")

    results: list[dict[str, Any]] = []
    async with httpx.AsyncClient() as client:
        if args.mode == "baseline":
            # Pre-refactor baseline on BLIND S/M/L: Arm 0, Arm 1, Arm 2 ONLY!
            track_ids = args.tracks.split(",") if args.tracks else ["blind_s8", "blind_m20", "blind_l30"]
            arms = ["arm0_naive_truncation", "arm1_raw_append_only", "arm2_legacy"]
            for tid in track_ids:
                for arm in arms:
                    res = await run_track_for_arm(
                        client,
                        track=tracks_by_id[tid],
                        arm=arm,
                        eval_base_url=eval_base,
                        eval_api_key=eval_key,
                        eval_model=eval_model,
                        judge_base_url=judge_base,
                        judge_api_key=judge_key,
                        judge_model=judge_model,
                    )
                    results.append(res)

        elif args.mode == "dev_grid":
            # Strictly DEV-only hyperparameter grid calibration on `dev_m18`!
            dev_track = tracks_by_id["dev_m18"]
            grid = [
                {"trigger_history_tokens": 3500, "recent_window": 6, "label": "T3.5K_W6"},
                {"trigger_history_tokens": 3500, "recent_window": 8, "label": "T3.5K_W8"},
                {"trigger_history_tokens": 6000, "recent_window": 6, "label": "T6.0K_W6"},
                {"trigger_history_tokens": 6000, "recent_window": 8, "label": "T6.0K_W8"},
                {"trigger_history_tokens": 8500, "recent_window": 8, "label": "T8.5K_W8"},
            ]
            # Also run Arm 2 legacy on dev_m18 as reference anchor for DEV objective
            ref_res = await run_track_for_arm(
                client,
                track=dev_track,
                arm="arm2_legacy",
                eval_base_url=eval_base,
                eval_api_key=eval_key,
                eval_model=eval_model,
                judge_base_url=judge_base,
                judge_api_key=judge_key,
                judge_model=judge_model,
            )
            ref_res["grid_label"] = "legacy_ref"
            results.append(ref_res)
            for cfg in grid:
                res = await run_track_for_arm(
                    client,
                    track=dev_track,
                    arm="arm3_candidate_d",
                    eval_base_url=eval_base,
                    eval_api_key=eval_key,
                    eval_model=eval_model,
                    judge_base_url=judge_base,
                    judge_api_key=judge_key,
                    judge_model=judge_model,
                    trigger_history_tokens=cfg["trigger_history_tokens"],
                    recent_window=cfg["recent_window"],
                )
                res["grid_label"] = cfg["label"]
                res["grid_params"] = cfg
                results.append(res)

        elif args.mode == "blind":
            track_ids = args.tracks.split(",") if args.tracks else ["blind_s8", "blind_m20", "blind_l30"]
            arms = args.arms.split(",") if args.arms else [
                "arm0_naive_truncation",
                "arm1_raw_append_only",
                "arm2_legacy",
                "arm3_candidate_d",
            ]
            for tid in track_ids:
                for arm in arms:
                    res = await run_track_for_arm(
                        client,
                        track=tracks_by_id[tid],
                        arm=arm,
                        eval_base_url=eval_base,
                        eval_api_key=eval_key,
                        eval_model=eval_model,
                        judge_base_url=judge_base,
                        judge_api_key=judge_key,
                        judge_model=judge_model,
                        trigger_history_tokens=args.trigger_tokens,
                        recent_window=args.recent_window,
                        masker_min_total_obs_chars=args.masker_chars,
                    )
                    results.append(res)

            if args.cross_vendor:
                # Cross-vendor verification on blind_m20: Qwen4-max (0.4x cache) judged by DeepSeek-v4-pro!
                for arm in ["arm1_raw_append_only", "arm2_legacy", "arm3_candidate_d"]:
                    res = await run_track_for_arm(
                        client,
                        track=tracks_by_id["blind_m20"],
                        arm=arm,
                        eval_base_url=judge_base,
                        eval_api_key=judge_key,
                        eval_model=judge_model,  # qwen4-max
                        judge_base_url=eval_base,
                        judge_api_key=eval_key,
                        judge_model=strong_ds_model,  # deepseek-v4-pro (cross-family!)
                        trigger_history_tokens=args.trigger_tokens,
                        recent_window=args.recent_window,
                        masker_min_total_obs_chars=args.masker_chars,
                    )
                    res["cross_vendor"] = True
                    results.append(res)

    out_payload = {
        "schema_version": "slice1-l2-pareto-v1",
        "mode": args.mode,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "dataset_sha256": fixture["dataset_sha256"],
        "hygiene_stats": fixture["hygiene_stats"],
        "params": {
            "trigger_history_tokens": args.trigger_tokens,
            "recent_window": args.recent_window,
            "masker_min_total_obs_chars": args.masker_chars,
            "cross_vendor": bool(args.cross_vendor),
        },
        "runs": results,
    }
    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(out_payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Saved receipt: {out_path} ({len(results)} runs)", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=["baseline", "dev_grid", "blind"], required=True)
    parser.add_argument("--tracks", default="")
    parser.add_argument("--arms", default="")
    parser.add_argument("--trigger-tokens", type=int, default=6000)
    parser.add_argument("--recent-window", type=int, default=8)
    parser.add_argument("--masker-chars", type=int, default=8000)
    parser.add_argument("--cross-vendor", action="store_true")
    parser.add_argument("--eval-model", default="volcengine/deepseek-v4.1-flash")
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    asyncio.run(main_async(args))


if __name__ == "__main__":
    main()
