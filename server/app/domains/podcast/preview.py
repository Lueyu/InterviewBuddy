"""Generate once. A short-lived receipt binds the exact script to the workspace and reviewed context."""
from __future__ import annotations

import hmac
import json
import secrets
from time import time
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.llm.adapter.types import prompt_messages
from app.ai.llm.workspace_resolver import (
    build_generation_provenance,
    extract_usage_total_tokens,
    resolve_workspace_llm_adapter,
)
from app.config import get_settings
from app.models import Question
from app.platform.auth.security import auth_digest

_LOCAL_NONCE = secrets.token_hex(32)


class CommutePodcastSynthesizeArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    topic: str = Field(default="", max_length=160)
    host_mode: Literal["single", "dual"] = "dual"
    question_ids: list[int] = Field(default_factory=list, max_length=4)
    series: bool = False
    language: Literal["zh", "en", "bilingual"] = "zh"
    confirm_save_question: bool = False


class InvalidPreview(ValueError):
    """Preview missing, modified, expired or no longer grounded in the same evidence."""


class _Receipt(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expires_at: int
    tokens_used: int = Field(ge=0)
    model_id: str | None
    degraded_reason: str | None
    signature: str = Field(pattern=r"^[0-9a-f]{64}$")


class CommutePreview(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=512)
    script: str = Field(min_length=1, max_length=80000)
    draft_receipt: _Receipt

    def verify(self, context: list[Any]) -> dict[str, Any]:
        receipt = self.draft_receipt
        metadata = receipt.model_dump(exclude={"signature"})
        expected = _signature(context, self.title, self.script, metadata)
        if time() >= receipt.expires_at or not hmac.compare_digest(receipt.signature, expected):
            raise InvalidPreview
        # Preserve generation provenance. Confirming a draft consumes no additional tokens.
        prov = build_generation_provenance(
            active=receipt.tokens_used > 0, tokens_used=receipt.tokens_used,
            model_id=receipt.model_id, degraded_reason=receipt.degraded_reason,
        )
        return {**prov, "tokens_used": 0}


def _signature(context: list[Any], title: str, script: str, metadata: dict[str, Any]) -> str:
    cfg = get_settings()
    # An unconfigured local installation has no shared signing secret across restarts.
    shared = len((cfg.auth_session_secret or "").strip()) >= 32 or (cfg.api_token or "").strip()
    payload = [context, title, script, metadata, "" if shared else _LOCAL_NONCE]
    return auth_digest("commute-preview-v1", json.dumps(payload, sort_keys=True, ensure_ascii=True))


def issue_receipt(context: list[Any], title: str, script: str, prov: dict[str, Any]) -> dict[str, Any]:
    metadata = {key: prov[key] for key in ("tokens_used", "model_id", "degraded_reason")}
    metadata["expires_at"] = int(time()) + 1800
    return {**metadata, "signature": _signature(context, title, script, metadata)}


class _CommuteDialogueTurn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    speaker: str = Field(min_length=1, max_length=64)
    line: str = Field(min_length=4, max_length=2400)


class _CommutePodcastDraftEnvelope(BaseModel):
    model_config = ConfigDict(extra="forbid")

    episode_title: str = Field(min_length=2, max_length=240)
    turns: list[_CommuteDialogueTurn] = Field(min_length=2, max_length=28)
    closing_interview_answer: str = Field(min_length=10, max_length=3200)


def _render_degraded_podcast_script(title: str, host_mode: str, facts: list[str]) -> str:
    fact_line = "；".join(facts[:3]) or f"围绕「{title}」梳理架构链路、边界条件与取舍代价"
    if host_mode == "dual":
        return (
            f"面试官老陈：通勤路上我们来快速复盘一下「{title}」。如果当场追问核心边界，最容易漏掉哪一点？\n\n"
            f"架构教练小林：[离线降级讲稿] 结合当前工作区证据（{fact_line}），作答时要先抛结论，再交代异常窗口与兜底策略。\n\n"
            f"面试示范回答：在我的工程实践里，针对「{title}」，核心结论是围绕真实证据控制延迟与一致性代价，并用监控与降级锁死故障半径。"
        )
    return (
        f"[离线降级单人讲稿] 今天通勤我们聚焦「{title}」。核心复盘依据：{fact_line}。"
        f"面试作答时请坚持结论先行，讲清关键模块职责、性能指标口径与失效兜底。"
    )


async def generate_script(
    session: AsyncSession, ctx: Any, params: CommutePodcastSynthesizeArgs,
    ws_id: int, eff_topic: str, q_row: Question | None, evidence_facts: list[str],
) -> tuple[str, str, dict[str, Any]]:
    clean_topic = params.topic.strip()
    lang = params.language
    resolved_llm = await resolve_workspace_llm_adapter(
        session,
        ws_id,
        llm_adapter=getattr(ctx, "llm_adapter", None),
        llm_config=getattr(ctx, "llm_config", None),
    )

    ep_title = clean_topic or (q_row.title if q_row is not None else eff_topic)
    script_text: str | None = None
    tokens_used = 0
    degraded_reason = resolved_llm.degraded_reason

    if resolved_llm.active and resolved_llm.adapter is not None:
        mode_desc = (
            "双人对谈模式（speaker 交替使用「面试官老陈」与「架构教练小林」，在追问与拆解中把薄弱点讲透）"
            if params.host_mode == "dual"
            else "单人深度伴学口播模式（speaker 统一为「架构教练小林」，分段循序渐进讲清因果）"
        )
        sys_prompt = (
            f"你是 InterviewBuddy 通勤播客总编。请基于候选人的薄弱专题与真实项目/错题证据，创作一期自然口语化的通勤播客讲稿：{mode_desc}。\n"
            "铁律：口播严禁包含 Markdown 代码块或表格，把机制与取舍讲成耳朵一听就懂的口语，并在 closing_interview_answer 给出一段第一人称考场满分示范回答。"
            "只输出符合 Schema 的 JSON。"
        )
        u_payload = {
            "topic": ep_title,
            "host_mode": params.host_mode,
            "language": lang,
            "question_title": q_row.title if q_row is not None else eff_topic,
            "reference_answer": ((q_row.answer_html if q_row is not None else "") or "")[:1600],
            "workspace_weak_evidence": evidence_facts[:6],
        }
        res = await resolved_llm.adapter.complete_structured(
            prompt_messages(sys_prompt, json.dumps(u_payload, ensure_ascii=False, indent=2)),
            _CommutePodcastDraftEnvelope,
            repair_shots=1,
            max_tokens=3072,
            span_name="podcast:commute_synthesize",
            session=session,
        )
        if res.ok and res.parsed is not None:
            ep_title = (res.parsed.episode_title.strip() or ep_title)[:180]
            lines = [f"{t.speaker.strip()}：{t.line.strip()}" for t in res.parsed.turns if t.line.strip()]
            lines.append(f"考场示范回答：{res.parsed.closing_interview_answer.strip()}")
            script_text = "\n\n".join(lines)
            tokens_used = extract_usage_total_tokens(res.usage, fallback_if_ok=1)
        else:
            degraded_reason = "LLM_UPSTREAM_UNAVAILABLE"

    used_llm = script_text is not None and tokens_used > 0
    if not script_text:
        script_text = _render_degraded_podcast_script(ep_title, params.host_mode, evidence_facts)

    prov = build_generation_provenance(
        active=used_llm,
        tokens_used=tokens_used,
        model_id=resolved_llm.model_id,
        degraded_reason=None if used_llm else degraded_reason,
    )
    return ep_title, script_text, prov
