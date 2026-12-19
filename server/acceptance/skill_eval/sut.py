"""System Under Test (SUT) runners for Skill Eval: real prompt_composer + real Tool Schema + fixture ReAct loop + 3-tier NL Trigger.

Supports SkillOpt-compatible `--skill-file <path.md>` override so external Markdown skill instructions
can be evaluated directly against the exact production prompt & tool harness without touching runtime DBs.
"""
from __future__ import annotations

from collections.abc import Mapping
import asyncio
import json
import time
from typing import Any

from app.ai.harness.registry import ensure_plugins_bootstrapped
from app.ai.harness.tools import agent_tools_prompt, get_study_chat_native_tools
from app.ai.packs import resolve_pack_contract
from app.ai.llm.adapter.transport import build_transport_hooks, execute_transport_call
from app.ai.llm.adapter.types import LLMCallResult, normalize_messages
from app.ai.llm.dialect import resolve_dialect
from app.ai.llm.structured_output import run_structured_completion
from app.domains.study.blocks import block_prompt
from app.domains.study.builtin_skills import (
    build_multi_skill_directive,
    get_skill_spec,
    resolve_skill_alias,
    resolve_skills_primary_route,
)
from app.domains.study.grill_engine import (
    advance_grill_session_state,
    build_grill_turn_directive,
)
from app.domains.study.interview_workflow import ROLE_INSTRUCTIONS
from app.domains.study.teaching_strategy import teaching_prompt
from app.platform.i18n.generation import generation_message
from acceptance.skill_eval.schema import estimate_call_cost_cny


class DirectEvalLLMAdapter:
    """Standalone real-LLM adapter invoking production dialect + HTTP transport without DB billing."""

    def __init__(self) -> None:
        self.call_count = 0
        self.total_usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}

    async def complete(
        self,
        messages,
        *,
        cfg: dict[str, Any] | None = None,
        tools=None,
        tool_choice=None,
        json_mode: bool = False,
        response_format=None,
        timeout: float = 45.0,
        reasoning_effort: str | None = None,
        stream: bool = False,
        cache_prefix: bool = True,
        prompt_cache_key: str | None = None,
        **_extra: Any,
    ) -> LLMCallResult:
        assert cfg is not None
        wire_messages = normalize_messages(messages)
        headers = {"Authorization": f"Bearer {cfg['api_key']}"}
        payload: dict[str, Any] = {
            "model": cfg.get("model") or "",
            "messages": wire_messages,
            "temperature": float(cfg.get("temperature", 0.2)),
            "max_tokens": int(cfg.get("output_limit") or 2400),
        }
        dialect = resolve_dialect(cfg.get("provider"), cfg.get("model"))
        dialect.apply_request_options(
            payload,
            cfg=cfg,
            stream=stream,
            json_mode=json_mode,
            response_format=response_format,
            tools=tools,
            tool_choice=tool_choice,
            reasoning_effort=reasoning_effort,
            cache_prefix=cache_prefix,
            prompt_cache_key=prompt_cache_key,
        )
        outcome: dict[str, Any] = {}
        for attempt in range(3):
            t0 = time.perf_counter()
            t0_ref = [t0]
            call_meta = {"transport_events": []}
            rec_evt, rec_hdr = build_transport_hooks(call_meta, t0_ref)
            outcome_sink: dict[str, Any] = {}
            try:
                outcome = await execute_transport_call(
                    cfg=cfg,
                    headers=headers,
                    payload=payload,
                    tools=tools,
                    stream=stream,
                    timeout=max(timeout, 15.0),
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
                if outcome.get("ok") or attempt == 2:
                    break
                err_txt = str(outcome.get("error_info") or "").lower()
                if any(k in err_txt for k in ("429", "rate", "timeout", "dns", "connection", "502", "503", "504")):
                    await asyncio.sleep(0.8 * (attempt + 1))
                    continue
                break
            except Exception as exc:
                if attempt == 2:
                    raise
                if "OutboundPolicyError" in type(exc).__name__ or "Timeout" in type(exc).__name__:
                    await asyncio.sleep(0.8 * (attempt + 1))
                    continue
                raise
        self.call_count += 1
        usage = outcome.get("validated_usage") or {}
        if isinstance(usage, dict):
            for k in self.total_usage:
                self.total_usage[k] += int(usage.get(k) or 0)
        return LLMCallResult(
            ok=bool(outcome.get("ok")),
            content=outcome.get("content_out") or "",
            tool_calls=tuple(outcome.get("tool_calls_out") or ()),
            usage=usage,
            error=outcome.get("error_info"),
            finish_reason=call_meta.get("finish_reason"),
            meta=call_meta,
        )

    async def complete_structured(
        self,
        messages,
        schema,
        *,
        cfg: dict[str, Any] | None = None,
        repair_shots: int = 0,
        billing_scope=None,
        prompt_bundle: str | None = None,
        **kwargs: Any,
    ):
        return await run_structured_completion(
            self,
            messages,
            schema,
            cfg=cfg,
            repair_shots=repair_shots,
            billing_scope=billing_scope,
            prompt_bundle=prompt_bundle,
            **kwargs,
        )


def _default_fixture_gaps() -> list[dict[str, Any]]:
    return [
        {
            "domain": "distributed_systems",
            "name": "分布式系统与高可用",
            "estimated_level": 2.4,
            "target_level": 4.0,
            "gap": 1.6,
            "weak_topics": ["Raft Leader 选举与脑裂", "缓存击穿与热点 Key 治理", "幂等性与分布式事务"],
        },
        {
            "domain": "llm_rag_engineering",
            "name": "RAG 与 Agent 工程",
            "estimated_level": 2.8,
            "target_level": 4.2,
            "gap": 1.4,
            "weak_topics": ["混合检索 RRF 权重与 Rerank 延迟权衡", "ReAct 死循环与上下文预算管控"],
        },
    ]


def _execute_fixture_tool(
    name: str,
    arguments: dict[str, Any],
    fixture: Mapping[str, Any],
    visual_blocks: list[dict[str, Any]],
) -> dict[str, Any]:
    """Execute deterministic in-memory tool stub backed by case fixture (zero DB side effects)."""
    if name.startswith("render_"):
        block = {"tool": name, **arguments}
        visual_blocks.append(block)
        return {"status": "ok", "rendered": True, "tool": name, "title": arguments.get("title") or name}

    if name == "get_competency_gaps":
        gaps = fixture.get("competency_gaps") or _default_fixture_gaps()
        return {"status": "ok", "gaps": gaps}

    if name == "get_study_plan_status":
        plan = fixture.get("study_plan") or {"active": True, "daily_minutes": 60, "deadline_days": 14, "completed_today": 0}
        return {"status": "ok", "study_plan": plan}

    if name in ("memory_save", "memory_update", "memory_forget"):
        return {
            "status": "ok",
            "action": name,
            "saved": True,
            "mtype": arguments.get("mtype") or arguments.get("type") or "WorkingFocus",
            "tier": arguments.get("tier") or "short_term",
            "title": arguments.get("title") or "",
        }

    if name == "get_user_memory":
        mems = fixture.get("user_memories") or []
        return {"status": "ok", "memories": mems}

    if name == "get_project_dossier":
        if fixture.get("existing_projects") is not None:
            return {"status": "ok", "projects": fixture["existing_projects"]}
        dossier = fixture.get("project_dossier") or {
            "name": "PaymentGateway",
            "summary": "高并发异步支付与对账网关，基于 Saga 编排与 Fencing Token 防重。",
            "stack": ["Go", "Kafka", "PostgreSQL", "Redis"],
        }
        return {"status": "ok", "dossier": dossier}

    if name == "adjust_interviewer_pressure":
        return {
            "status": "ok",
            "ui_widget": "pressure_control",
            "mode": arguments.get("mode") or "realistic",
            "allow_interrupt": bool(arguments.get("allow_interrupt", False)),
        }

    if name == "upsert_study_plan":
        return {
            "status": "ok",
            "saved": True,
            "plan": {
                "deadline": arguments.get("deadline") or arguments.get("target_date") or "14d",
                "daily_minutes": arguments.get("daily_minutes") or 60,
                "focus_domains": arguments.get("focus_domains") or arguments.get("focus_topics") or [],
            },
        }

    if name == "manage_target_jd":
        return {
            "status": "ok",
            "action": arguments.get("action") or "upsert",
            "jd": fixture.get("target_jd") or {
                "role": arguments.get("role") or arguments.get("title") or "Senior AI Agent / Backend Engineer",
                "saved": True,
                "weights_updated": True,
            },
        }

    if name == "import_project":
        return {
            "status": "ok",
            "imported": True,
            "project_id": 42,
            "name": arguments.get("name") or arguments.get("repo_url") or "ImportedProject",
            "source_type": arguments.get("source_type") or "url_or_text",
            "memory_synced": True,
        }

    if name == "inspect_remote_repo":
        return {
            "status": "ok",
            "repo": fixture.get("remote_repo") or {
                "url": arguments.get("url") or arguments.get("repo_url") or "",
                "language": "Python / TypeScript",
                "stars": 128,
                "key_modules": ["agent/planner.py", "rag/hybrid_retriever.py", "eval/benchmark.py"],
                "readme_excerpt": "Production multi-agent workflow engine with hybrid BM25+vector retrieval and eval harness.",
            },
        }

    if name == "web_search":
        return {
            "status": "ok",
            "results": fixture.get("web_results") or [
                {"title": "Repository Overview", "snippet": "Public engineering repository details retrieved via search."}
            ],
        }

    if name == "list_recent_exams":
        return {
            "status": "ok",
            "exams": fixture.get("recent_exams") or [
                {"exam_id": 101, "title": "分布式与 RAG 诊断卷 #1", "score": 68, "weak_domains": ["distributed_systems", "llm_rag_engineering"]}
            ],
        }

    if name == "get_exam_detail":
        return {
            "status": "ok",
            "exam": fixture.get("exam_detail") or {
                "exam_id": arguments.get("exam_id") or 101,
                "score": 68,
                "missed_topics": ["Raft 脑裂与 Fencing Token", "RRF 权重与 Rerank P99 预算"],
            },
        }

    if name == "search_code":
        files = fixture.get("code_files") or {}
        query = str(arguments.get("query") or "").lower()
        hits = []
        for path, content in files.items():
            for idx, line in enumerate(str(content).splitlines(), start=1):
                if not query or query in line.lower() or query in path.lower():
                    hits.append({"path": path, "line": idx, "snippet": line[:160]})
                    if len(hits) >= 8:
                        break
        return {"status": "ok", "matches": hits[:8]}

    if name == "read_file_lines":
        files = fixture.get("code_files") or {}
        req_path = str(arguments.get("path") or "")
        start = max(1, int(arguments.get("start_line") or 1))
        end = int(arguments.get("end_line") or (start + 40))
        content = files.get(req_path)
        if content is None and files:
            # Best-effort suffix match for short relative paths
            for k, v in files.items():
                if k.endswith(req_path) or req_path.endswith(k):
                    req_path, content = k, v
                    break
        if content is None:
            return {"status": "error", "error_code": "file_not_found", "available_files": list(files.keys())}
        lines = str(content).splitlines()
        sliced = [f"{i}: {lines[i - 1]}" for i in range(start, min(len(lines), end) + 1)]
        return {"status": "ok", "path": req_path, "start_line": start, "end_line": min(len(lines), end), "content": "\n".join(sliced)}

    if name in ("search_bank", "search_knowledge"):
        items = fixture.get("bank_items") or [
            {"id": "q-101", "title": "高并发场景下 Redis 缓存击穿与分布式锁续期", "summary": "互斥锁+逻辑过期+看门狗续期与 Fencing Token"}
        ]
        return {"status": "ok", "items": items}

    return {"status": "ok", "tool": name, "accepted": True}


def build_skill_turn_prompt(
    *,
    skill_id: str,
    case: Mapping[str, Any],
    skill_override_text: str | None = None,
) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]] | None]:
    """Assemble production-faithful `(system_prompt, messages, openai_tools)` for a Skill case."""
    ensure_plugins_bootstrapped()
    lang_raw = str(case.get("language") or "zh-CN")
    language = "en" if lang_raw.lower().startswith("en") else "zh-CN"
    fixture = case.get("fixture") if isinstance(case.get("fixture"), Mapping) else {}
    pack_id = str(case.get("pack_id") or fixture.get("pack_id") or "ai-engineering")
    pack_contract = resolve_pack_contract(pack_id, industry_key=str(fixture.get("industry") or "") or None)
    pack_allows_code = True if pack_contract is None else bool((pack_contract.ui_capabilities or {}).get("repo_scan", True))

    canonical_id, alias_params = resolve_skill_alias(skill_id, pack_id=pack_id)
    effective_skill_id = canonical_id or skill_id
    spec = get_skill_spec(effective_skill_id, pack_id=pack_id)
    role, action, panel_intent = resolve_skills_primary_route([effective_skill_id], pack_id=pack_id)
    role = role or "coach"
    action = action or "explain"

    question = str(case.get("input") or "")
    has_bound_project = bool(fixture.get("project_dossier") or fixture.get("code_files"))
    raw_params = case.get("skill_params") if isinstance(case.get("skill_params"), Mapping) else {}
    skill_params: dict[str, Any] | None = {**alias_params, **{str(k): v for k, v in raw_params.items()}} or None

    grill_state: dict[str, Any] | None = None
    if effective_skill_id == "grill":
        existing_grill = fixture.get("grill_state") if isinstance(fixture.get("grill_state"), Mapping) else None
        grill_state = advance_grill_session_state(
            dict(existing_grill) if existing_grill else None,
            explicit_grill_invoked=(existing_grill is None),
            skill_params=skill_params,
            user_text=question,
            session_context=dict(fixture.get("session_context") or {}),
            project_id=1 if has_bound_project else None,
            project_name=str((fixture.get("project_dossier") or {}).get("name") or fixture.get("project_name") or ""),
            project_stack=" ".join(str(x) for x in ((fixture.get("project_dossier") or {}).get("stack") or [])),
            target_role=str(fixture.get("target_role") or "AI Agent / 后端工程师"),
            industry=str(fixture.get("industry") or ""),
            pack_id=pack_id,
            track_id=str(fixture.get("track_id") or "") or None,
        )

    tool_flags = {
        "include_project_tools": has_bound_project and pack_allows_code,
        "include_visual_tools": True,
        "include_web_search_tools": bool(fixture.get("web_search_enabled")),
    }
    # Match production `prompt_composer.py` system assembly
    use_visual_tools = bool(tool_flags["include_visual_tools"])
    raw_block_prompt = block_prompt(
        action,
        question,
        [],
        language=language,
        include_visual_tools=use_visual_tools,
        include_project_tools=tool_flags["include_project_tools"],
        omit_fence_instructions=use_visual_tools,
    )
    role_instr = ""
    role_entry = ROLE_INSTRUCTIONS.get(role)
    if isinstance(role_entry, Mapping):
        role_instr = str(role_entry.get(language) or role_entry.get("zh-CN") or "")
    elif isinstance(role_entry, str):
        role_instr = role_entry

    if skill_override_text is not None:
        skill_directive = skill_override_text.strip()
    elif effective_skill_id == "grill" and grill_state:
        skill_directive = build_grill_turn_directive(
            grill_state,
            has_project_evidence=has_bound_project,
            import_staging=fixture.get("import_staging") if isinstance(fixture.get("import_staging"), dict) else None,
            language=language,
            allow_code_tools=pack_allows_code,
        )
    else:
        skill_directive = build_multi_skill_directive(
            [effective_skill_id],
            {effective_skill_id: skill_params} if skill_params else None,
            None,
            language,
            pack_id=pack_id,
        )

    # Production tools prompt alignment
    tools_guidance = agent_tools_prompt(
        language,
        include_project_tools=tool_flags["include_project_tools"],
        include_web_search_tools=tool_flags["include_web_search_tools"],
    )

    output_lang = generation_message("study_chat.output_language", language)
    system_parts = [
        teaching_prompt(action, language),
        role_instr,
        raw_block_prompt,
        tools_guidance if tools_guidance not in raw_block_prompt else "",
        skill_directive,
        output_lang,
    ]
    if fixture.get("project_dossier"):
        system_parts.append(
            f"[Bound Project Dossier]\n{json.dumps(fixture['project_dossier'], ensure_ascii=False)}"
        )
    if fixture.get("code_files"):
        file_list = ", ".join(sorted(str(k) for k in fixture["code_files"].keys()))
        system_parts.append(f"[Bound Repository Files Available via `search_code`/`read_file_lines`]\n{file_list}")
    if fixture.get("user_memories"):
        system_parts.append(
            f"[Session Long-Term Memory]\n{json.dumps(fixture['user_memories'], ensure_ascii=False)}"
        )
    if spec is not None and panel_intent:
        system_parts.append(f"[Panel Intent: {panel_intent}]")

    system_prompt = "\n\n".join(p.strip() for p in system_parts if p and p.strip())

    # Assemble multi-turn messages (Q9=A pre-baked history snapshots)
    messages: list[dict[str, Any]] = [{"role": "system", "content": system_prompt}]
    for h in case.get("history") or []:
        if isinstance(h, Mapping) and h.get("role") in ("user", "assistant"):
            messages.append({"role": str(h["role"]), "content": str(h.get("content") or "")})
    messages.append({"role": "user", "content": question})

    # Constant generic tool schemas pinned per session
    allow_tools = (action not in ("interview", "interview_question", "notes")) or (effective_skill_id == "grill")
    openai_tools: list[dict[str, Any]] | None = None
    if allow_tools:
        openai_tools = get_study_chat_native_tools(
            include_project_tools=tool_flags["include_project_tools"],
            include_web_search_tools=tool_flags["include_web_search_tools"],
            pack=pack_contract,
        )
        if not openai_tools:
            openai_tools = None

    return system_prompt, messages, openai_tools


async def run_skill_task_sut(
    *,
    skill_id: str,
    case: Mapping[str, Any],
    target_cfg: dict[str, Any],
    skill_override_text: str | None = None,
    max_react_rounds: int = 6,
) -> dict[str, Any]:
    """Execute one Skill task-effectiveness case through bounded fixture ReAct loop (matching production prose accumulation)."""
    t0 = time.perf_counter()
    _sys_prompt, messages, openai_tools = build_skill_turn_prompt(
        skill_id=skill_id,
        case=case,
        skill_override_text=skill_override_text,
    )
    fixture = case.get("fixture") if isinstance(case.get("fixture"), Mapping) else {}
    adapter = DirectEvalLLMAdapter()
    tool_calls_log: list[dict[str, Any]] = []
    visual_blocks: list[dict[str, Any]] = []
    prose_parts: list[str] = []
    error_msg: str | None = None
    ended_on_tools = False

    def _record_prose(chunk: str) -> None:
        clean = (chunk or "").strip()
        if not clean:
            return
        if prose_parts and clean[:80] in prose_parts[-1]:
            return
        prose_parts.append(clean)

    for _round in range(max(1, max_react_rounds)):
        res = await adapter.complete(
            messages,
            cfg=target_cfg,
            tools=openai_tools,
            timeout=float(target_cfg.get("timeout") or 45.0),
            stream=False,
        )
        if not res.ok:
            error_msg = str(res.error or "llm_call_failed")
            ended_on_tools = False
            break
        _record_prose(res.content or "")
        if res.tool_calls:
            ended_on_tools = True
            assistant_tcs = []
            tool_obs_msgs = []
            for tc in res.tool_calls:
                raw_args = tc.arguments
                if isinstance(raw_args, str):
                    try:
                        parsed_args = json.loads(raw_args) if raw_args.strip() else {}
                    except Exception:
                        parsed_args = {"raw": raw_args}
                elif isinstance(raw_args, Mapping):
                    parsed_args = dict(raw_args)
                else:
                    parsed_args = {}
                obs = _execute_fixture_tool(tc.name, parsed_args, fixture, visual_blocks)
                tool_calls_log.append(
                    {
                        "name": tc.name,
                        "arguments": parsed_args,
                        "status": str(obs.get("status") or "ok"),
                    }
                )
                assistant_tcs.append(
                    {
                        "id": tc.id,
                        "type": "function",
                        "function": {"name": tc.name, "arguments": json.dumps(parsed_args, ensure_ascii=False)},
                    }
                )
                tool_obs_msgs.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc.id,
                        "content": json.dumps(obs, ensure_ascii=False)[:2400],
                    }
                )
            messages.append({"role": "assistant", "content": res.content or "", "tool_calls": assistant_tcs})
            messages.extend(tool_obs_msgs)
            continue
        ended_on_tools = False
        break

    # Final no-tools synthesis turn if loop ended on tool calls (matches production react.py budget-exhausted synthesis)
    if ended_on_tools and error_msg is None:
        synth = await adapter.complete(
            messages,
            cfg=target_cfg,
            tools=None,
            timeout=float(target_cfg.get("timeout") or 45.0),
            stream=False,
        )
        if synth.ok:
            _record_prose(synth.content or "")

    final_text = "\n\n".join(prose_parts).strip()

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    cost_cny = estimate_call_cost_cny(
        adapter.total_usage,
        provider=str(target_cfg.get("provider") or ""),
        base_url=str(target_cfg.get("base_url") or ""),
        model=str(target_cfg.get("model") or ""),
    )
    visual_text = "\n\n".join(json.dumps(b, ensure_ascii=False) for b in visual_blocks)
    return {
        "ok": error_msg is None and bool(final_text or visual_blocks),
        "error": error_msg,
        "text": final_text,
        "visual_text": visual_text,
        "visual_blocks": visual_blocks,
        "tool_calls": tool_calls_log,
        "latency_ms": elapsed_ms,
        "usage": dict(adapter.total_usage),
        "total_tokens": int(adapter.total_usage.get("total_tokens") or 0),
        "llm_calls": adapter.call_count,
        "cost_cny": cost_cny,
    }


async def run_nl_trigger_sut(
    *,
    case: Mapping[str, Any],
    flash_cfg: dict[str, Any],
) -> dict[str, Any]:
    """Legacy NL trigger shim returning slash-command match only (NL cue trigger removed in W2-B)."""
    del flash_cfg
    text = str(case.get("input") or "").strip()
    pred = None
    if text.startswith("/"):
        ensure_plugins_bootstrapped()
        cmd = text[1:].split()[0].lower()
        canonical, _ = resolve_skill_alias(cmd)
        if canonical is not None:
            pred = canonical
    return {
        "predicted_skill": pred,
        "triggered": pred is not None,
        "tier_used": "slash_only",
        "confidence": 1.0 if pred else 0.0,
        "matched_rule_id": f"slash:{pred}" if pred else None,
        "rationale": "Explicit /command skill activation only.",
        "top_vector_skill": None,
        "top_vector_score": 0.0,
        "second_vector_score": 0.0,
        "latency_ms": 0.0,
        "usage": {},
        "total_tokens": 0,
        "llm_calls": 0,
        "cost_cny": 0.0,
    }


__all__ = [
    "DirectEvalLLMAdapter",
    "build_skill_turn_prompt",
    "run_nl_trigger_sut",
    "run_skill_task_sut",
]
