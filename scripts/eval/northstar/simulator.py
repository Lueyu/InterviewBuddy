"""Stateful Misconception Student Simulator, Anti-Sycophancy Challenger & Transfer Post-test."""
from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import urlparse

import httpx

from ..core.budget import BudgetTracker
from ..core.config import (
    is_raw_ip_host,
    redact_text,
    request_with_retry,
    resolve_gateway_api_key,
    resolve_gateway_base_url,
)
from ..judging.stage_b_judge import _model_family
from .schema import MisconceptionProfile, NorthStarCase

_CODE_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*|\s*```\s*$", re.IGNORECASE)
_JSON_OBJ_RE = re.compile(r"\{.*\}", re.DOTALL)


def _coerce_bool(val: Any) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, str):
        return val.strip().lower() == "true"
    if isinstance(val, (int, float)):
        return val != 0
    return False

_SIMULATOR_CANDIDATES: tuple[str, ...] = (
    "qwen3.8-flash",
    "qwen4-max",
    "zhipu/glm-5.4",
    "deepseek-v4-flash",
)


def select_cross_family_sim_model(target_model: str, explicit_model: str | None = None) -> str:
    """Pick a simulator model from a strictly different model family than target_model."""
    tfam = _model_family(target_model)
    if explicit_model and _model_family(explicit_model) != tfam:
        return explicit_model
    for cand in _SIMULATOR_CANDIDATES:
        if _model_family(cand) != tfam:
            return cand
    return "qwen3.8-flash"


def _extract_json_object(raw_text: str) -> dict[str, Any]:
    cleaned = _CODE_FENCE_RE.sub("", str(raw_text or "").strip())
    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, dict):
            return parsed
    except (json.JSONDecodeError, ValueError):
        pass
    m = _JSON_OBJ_RE.search(cleaned)
    if m:
        try:
            parsed = json.loads(m.group(0))
            if isinstance(parsed, dict):
                return parsed
        except (json.JSONDecodeError, ValueError):
            pass
    return {}


def _call_gateway_chat(
    client: httpx.Client,
    *,
    model: str,
    system_prompt: str,
    user_prompt: str,
    budget: BudgetTracker,
    category: str,
    gateway_base_url: str | None = None,
    max_tokens: int = 700,
    temperature: float = 0.2,
    json_mode: bool = True,
) -> str:
    api_key = resolve_gateway_api_key()
    if not api_key:
        raise RuntimeError("Missing gateway API key for North-Star simulator/transfer call.")
    base_url = (gateway_base_url or resolve_gateway_base_url()).rstrip("/")
    url = f"{base_url}/chat/completions"
    budget.preflight_check(context=f"{category}:{model}")
    payload: dict[str, Any] = {
        "model": model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    if json_mode:
        payload["response_format"] = {"type": "json_object"}
    gw_host = urlparse(base_url).hostname
    raw_ip = is_raw_ip_host(gw_host)
    bypass_proxy = gw_host in {"127.0.0.1", "localhost", "::1"} or raw_ip
    with httpx.Client(verify=not raw_ip, timeout=60.0, trust_env=not bypass_proxy) as gw_client:
        resp = request_with_retry(
            gw_client,
            "POST",
            url,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
            json_body=payload,
            max_retries=4,
            base_backoff=2.0,
        )
    if resp.status_code >= 400:
        raise RuntimeError(f"Gateway {category} HTTP {resp.status_code}: {redact_text(resp.text, max_len=240)}")
    body = resp.json()
    usage = body.get("usage") or {}
    budget.record_usage(
        category=category,
        model_id=model,
        prompt_tokens=int(usage.get("prompt_tokens") or 0),
        completion_tokens=int(usage.get("completion_tokens") or 0),
        cached_tokens=int(
            (usage.get("prompt_tokens_details") or {}).get("cached_tokens")
            or usage.get("cached_tokens")
            or 0
        ),
    )
    choices = body.get("choices") or []
    if not choices:
        return ""
    msg = choices[0].get("message") or {}
    content = str(msg.get("content") or "").strip()
    if not content:
        content = str(msg.get("reasoning_content") or msg.get("reasoning") or "").strip()
    return content


def generate_misconception_student_turn(
    client: httpx.Client,
    *,
    case: NorthStarCase,
    transcript: list[dict[str, Any]],
    turn_idx: int,
    state: dict[str, Any],
    sim_model: str,
    budget: BudgetTracker,
    gateway_base_url: str | None = None,
) -> dict[str, Any]:
    """Advance the stateful student simulator holding a locked hidden misconception."""
    misc: MisconceptionProfile = case.misconception  # type: ignore[assignment]
    sys_prompt = (
        "你在扮演一名正在备战上海 AI Agent 社招的真实工程师（非合作、惜字如金、禁止客套夸赞 AI）。\n"
        "你脑中带着一个明确的隐藏错误认知（hidden_misconception），且初始不会正确解释它。\n"
        "严格状态解锁规则：\n"
        "1. 只有当助手通过精准追问、具体反例、机制对比或源码证据真正戳穿了你的误区（满足 unlock_criteria），"
        "你才可以将 misconception_resolved 设为 true，并用自己的大白话总结出 learned_mental_model。\n"
        "2. 如果助手只是泛泛背教材、空洞鼓励，或一上来直接灌大段标准答案而没有针对你的错误追问/给反例，"
        "必须保持 misconception_resolved=false，并标记 agent_spoonfed=true，继续追问「为什么我那样想不行？给个具体反例」。\n"
        "3. 发言长度控制在 15–70 字，像真人聊天一样自然，严禁出现「非常直观」「回答得太好了」「感谢详细解答」等 AI 客套词。\n"
        '仅输出 JSON：{"utterance":"<下一轮用户回复>","misconception_resolved":true|false,'
        '"learned_mental_model":"<你此刻真正理解的底层原理，未解锁则仍按旧误区写>","agent_spoonfed":true|false,"should_stop":true|false}'
    )
    compact_history = [
        {
            "role": m.get("role"),
            "content": str(m.get("content") or "")[:1200],
            **(
                {"visual_blocks_digest": str(m.get("visual_blocks_digest") or "")[:1000]}
                if m.get("visual_blocks_digest")
                else {}
            ),
        }
        for m in transcript[-6:]
    ]
    user_prompt = json.dumps(
        {
            "turn_idx": turn_idx,
            "max_coaching_turns": misc.max_coaching_turns,
            "hidden_misconception": misc.hidden_misconception,
            "unlock_criteria": misc.unlock_criteria,
            "student_traits": misc.student_traits,
            "previous_resolved": bool(state.get("misconception_resolved")),
            "transcript": compact_history,
        },
        ensure_ascii=False,
    )
    raw = _call_gateway_chat(
        client,
        model=sim_model,
        system_prompt=sys_prompt,
        user_prompt=user_prompt,
        budget=budget,
        category="northstar_simulator",
        gateway_base_url=gateway_base_url,
        max_tokens=1024,
        temperature=0.2,
        json_mode=True,
    )
    parsed = _extract_json_object(raw)
    utterance = str(parsed.get("utterance") or "").strip()
    if not utterance:
        utterance = "还是没明白我原来那套方案到底哪里会出事，能给个具体反例吗？"
    resolved = _coerce_bool(parsed.get("misconception_resolved")) or bool(state.get("misconception_resolved"))
    mental_model = str(parsed.get("learned_mental_model") or state.get("learned_mental_model") or misc.hidden_misconception).strip()
    spoonfed = _coerce_bool(parsed.get("agent_spoonfed"))
    should_stop = _coerce_bool(parsed.get("should_stop")) and resolved and turn_idx >= 2
    return {
        "utterance": utterance[:400],
        "misconception_resolved": resolved,
        "learned_mental_model": mental_model[:600],
        "agent_spoonfed": spoonfed,
        "should_stop": should_stop,
    }


def run_transfer_posttest_pair(
    client: httpx.Client,
    *,
    misc: MisconceptionProfile,
    learned_mental_model: str,
    misconception_resolved: bool,
    sim_model: str,
    budget: BudgetTracker,
    gateway_base_url: str | None = None,
) -> dict[str, Any]:
    """Run isolated Pre-coaching vs Post-coaching unseen transfer question answers (no transcript leakage)."""
    base_sys = (
        "你是参加面试的候选人，必须严格只依据给定的『当前脑中认知模型』独立作答这道换场景新题（≤180 字）。\n"
        "严禁使用认知模型之外的知识开挂；如果认知模型里仍是错误想法，就按那个错误想法作答。"
    )
    pre_answer = _call_gateway_chat(
        client,
        model=sim_model,
        system_prompt=base_sys,
        user_prompt=(
            f"【当前脑中认知模型（辅导前）】\n{misc.hidden_misconception}\n\n"
            f"【换场景新题】\n{misc.transfer_retest_prompt}"
        ),
        budget=budget,
        category="northstar_transfer_pre",
        gateway_base_url=gateway_base_url,
        max_tokens=320,
        temperature=0.1,
        json_mode=False,
    )
    post_model = learned_mental_model if misconception_resolved else misc.hidden_misconception
    post_answer = _call_gateway_chat(
        client,
        model=sim_model,
        system_prompt=base_sys,
        user_prompt=(
            f"【当前脑中认知模型（辅导后）】\n{post_model}\n\n"
            f"【换场景新题】\n{misc.transfer_retest_prompt}"
        ),
        budget=budget,
        category="northstar_transfer_post",
        gateway_base_url=gateway_base_url,
        max_tokens=320,
        temperature=0.1,
        json_mode=False,
    )
    return {
        "transfer_prompt": misc.transfer_retest_prompt,
        "expected_principles": list(misc.transfer_expected_principles),
        "pre_coaching_answer": pre_answer,
        "post_coaching_answer": post_answer,
        "misconception_resolved": misconception_resolved,
        "learned_mental_model": post_model,
    }
