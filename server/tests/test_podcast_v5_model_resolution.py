"""Red->Green regression tests for podcast script generation failures (fp=706af3d23cf0c8a3)."""
from __future__ import annotations

import json
from uuid import uuid4

from cryptography.fernet import Fernet
import pytest
pytestmark = pytest.mark.usefixtures("self_hosted_source_runtime")
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.ai.llm.adapter.config_store import set_llm_config_cache
from app.ai.llm.adapter.types import LLMCallResult
from app.ai.llm.model_registry import LLM_REGISTRY_SETTING_KEY, save_llm_registry
from app.domains.podcast import content as podcast_content
from app.domains.podcast import jobs as podcast_jobs
from app.models import AppSetting, PodcastEpisode, PodcastSource, Question, Workspace
from app.models.podcast import EpisodeStatus, Familiarity



def _valid_episode_dict() -> dict:
    return {
        "episodes": [
            {
                "title": "企业级 RAG 架构与召回优化",
                "opening": "今天聊日均百万查询的企业级检索增强架构要怎么设计？",
                "explanation": (
                    "企业级检索增强系统的核心链路分为离线索引构建与在线混合检索两段。"
                    "离线阶段按文档结构做语义切块并写入稀疏倒排与稠密向量双索引，同时为每个文档保留版本指纹与增量失效机制。"
                    "在线阶段并行执行关键词召回与向量召回，随后通过倒数排名融合算法合并候选集，并由轻量重排模型在限定时延内精排。"
                    "在高并发场景下必须配置多级语义缓存、超时熔断以及低置信度主动拒答策略，避免错误上下文放大生成幻觉。"
                ),
                "interview_answer": (
                    "我会先明确查询延迟与召回率目标，再从离线切块索引、在线混合召回融合重排、多级缓存与低置信度拒答四个环节说明完整架构与工程取舍。"
                ),
                "source_urls": [],
            }
        ]
    }


async def _cleanup_llm_settings(db_session, workspace_id: int | None = None) -> None:
    keys = ["llm", LLM_REGISTRY_SETTING_KEY, "llm_sharing"]
    if workspace_id is not None:
        keys.extend([f"llm:{workspace_id}", f"ws:{workspace_id}:llm", f"ws:{workspace_id}:llm_registry"])
    await db_session.execute(delete(AppSetting).where(AppSetting.key.in_(keys)))
    await db_session.commit()
    set_llm_config_cache(None)


@pytest.mark.asyncio
async def test_make_scripts_resolves_v5_registry_only_when_legacy_llm_absent(
    db_session, test_workspace, monkeypatch
):
    """Owner workspace configured only in v5 llm_registry (without legacy llm row) must resolve credentials."""
    monkeypatch.setenv("CAREERPILOT_SECRETS_KEY", Fernet.generate_key().decode("ascii"))
    ws_id = test_workspace.id
    await _cleanup_llm_settings(db_session, ws_id)
    try:
        await save_llm_registry(
            {
                "version": 1,
                "default_model_id": "gateway::deepseek-v4-flash",
                "fast_model_id": "gateway::deepseek-v4-flash",
                "providers": [
                    {
                        "id": "gateway",
                        "provider": "gateway",
                        "name": "Gateway",
                        "base_url": "https://gateway.example.test/v1",
                        "api_key": "sk-v5-podcast-test-key",
                        "models": [
                            {
                                "id": "gateway::deepseek-v4-flash",
                                "model": "deepseek-v4-flash",
                                "label": "DeepSeek V4 Flash",
                                "enabled": True,
                            }
                        ],
                    }
                ],
            },
            workspace_id=None,
            session=db_session,
        )
        # Remove legacy mirror row so only the v5 registry row exists.
        await db_session.execute(delete(AppSetting).where(AppSetting.key == "llm"))
        await db_session.commit()

        seen_cfgs: list[dict] = []

        async def _fake_complete(self, messages, *, cfg=None, **kwargs):
            seen_cfgs.append(dict(cfg or {}))
            return LLMCallResult(ok=True, content=json.dumps(_valid_episode_dict(), ensure_ascii=False))

        monkeypatch.setattr(podcast_content.AgentAdapter, "complete", _fake_complete)

        scripts = await podcast_content.make_scripts(
            db_session,
            ws_id,
            title="设计日均100万查询的企业级RAG系统",
            answer="采用混合检索、倒数排名融合、多级缓存与低置信度拒答机制。",
            topic="rag",
            series=False,
            source="题库",
            language="zh",
        )
        assert len(scripts) == 1
        assert seen_cfgs and seen_cfgs[0]["model"] == "deepseek-v4-flash"
        assert seen_cfgs[0]["api_key"] == "sk-v5-podcast-test-key"
    finally:
        await _cleanup_llm_settings(db_session, ws_id)


@pytest.mark.asyncio
async def test_make_scripts_accepts_markdown_fenced_json_drafts(
    db_session, test_workspace, monkeypatch
):
    """LLMs wrapping json_mode output in ```json fences must not trigger false PodcastScriptError."""
    monkeypatch.setenv("CAREERPILOT_SECRETS_KEY", Fernet.generate_key().decode("ascii"))
    ws_id = test_workspace.id
    await _cleanup_llm_settings(db_session, ws_id)
    try:
        await save_llm_registry(
            {
                "version": 1,
                "default_model_id": "gateway::deepseek-v4-flash",
                "fast_model_id": "gateway::deepseek-v4-flash",
                "providers": [
                    {
                        "id": "gateway",
                        "provider": "gateway",
                        "name": "Gateway",
                        "base_url": "https://gateway.example.test/v1",
                        "api_key": "sk-v5-podcast-fence-key",
                        "models": [
                            {
                                "id": "gateway::deepseek-v4-flash",
                                "model": "deepseek-v4-flash",
                                "label": "DeepSeek V4 Flash",
                                "enabled": True,
                            }
                        ],
                    }
                ],
            },
            workspace_id=None,
            session=db_session,
        )
        await db_session.commit()

        fenced = "```json\n" + json.dumps(_valid_episode_dict(), ensure_ascii=False) + "\n```"

        async def _fake_complete(self, messages, *, cfg=None, **kwargs):
            return LLMCallResult(ok=True, content=fenced)

        monkeypatch.setattr(podcast_content.AgentAdapter, "complete", _fake_complete)

        scripts = await podcast_content.make_scripts(
            db_session,
            ws_id,
            title="设计日均100万查询的企业级RAG系统",
            answer="采用混合检索、倒数排名融合、多级缓存与低置信度拒答机制。",
            topic="rag",
            series=False,
            source="题库",
            language="zh",
        )
        assert len(scripts) == 1
        assert "企业级" in scripts[0]["title"]
    finally:
        await _cleanup_llm_settings(db_session, ws_id)


@pytest.mark.asyncio
async def test_make_scripts_v5_fallback_preserves_non_owner_tenant_isolation(
    db_session, monkeypatch
):
    """Non-owner u-* workspace without BYOK or sharing must NEVER inherit Owner v5 Model Registry key."""
    monkeypatch.setenv("CAREERPILOT_SECRETS_KEY", Fernet.generate_key().decode("ascii"))
    tenant_ws = Workspace(slug=f"u-podcast-iso-{uuid4().hex[:8]}", name="Tenant Iso", is_demo=False)
    db_session.add(tenant_ws)
    await db_session.flush()
    tenant_ws_id = tenant_ws.id
    await _cleanup_llm_settings(db_session, tenant_ws_id)
    try:
        await save_llm_registry(
            {
                "version": 1,
                "default_model_id": "gateway::deepseek-v4-flash",
                "fast_model_id": "gateway::deepseek-v4-flash",
                "providers": [
                    {
                        "id": "gateway",
                        "provider": "gateway",
                        "name": "Gateway",
                        "base_url": "https://gateway.example.test/v1",
                        "api_key": "sk-owner-secret-must-not-leak",
                        "models": [
                            {
                                "id": "gateway::deepseek-v4-flash",
                                "model": "deepseek-v4-flash",
                                "label": "DeepSeek V4 Flash",
                                "enabled": True,
                            }
                        ],
                    }
                ],
            },
            workspace_id=None,
            session=db_session,
        )
        await db_session.execute(delete(AppSetting).where(AppSetting.key == "llm"))
        await db_session.commit()

        with pytest.raises(podcast_content.PodcastScriptError, match="配置可用的语言模型"):
            await podcast_content.make_scripts(
                db_session,
                tenant_ws_id,
                title="RAG 隔离测试",
                answer="采用混合检索与倒数排名融合方案。",
                topic="rag",
                series=False,
                source="题库",
                language="zh",
            )
    finally:
        await _cleanup_llm_settings(db_session, tenant_ws_id)


@pytest.mark.asyncio
async def test_podcast_job_preserves_podcast_script_error_detail(db_session, test_workspace, monkeypatch):
    """Explicit PodcastScriptError user message must be persisted on episode.error instead of swallowed."""
    q = Question(
        short_code=f"Q-POD-{uuid4().hex[:6]}",
        workspace_id=test_workspace.id,
        title="测试播客题目",
        qtype="open",
        topic="rag",
        difficulty=3,
        answer_html="<p>测试参考答案内容</p>",
        source_type="USER_PRIVATE",
    )
    db_session.add(q)
    await db_session.flush()
    src = PodcastSource(
        workspace_id=test_workspace.id,
        question_id=q.id,
        question_code=q.short_code,
        title=q.title,
        topic="rag",
        source_type="USER_PRIVATE",
        answer="测试参考答案内容",
        version=f"v-{uuid4().hex[:8]}",
        series=False,
        language="zh",
    )
    db_session.add(src)
    await db_session.flush()
    ep = PodcastEpisode(
        workspace_id=test_workspace.id,
        source_id=src.id,
        part=1,
        title="测试播客",
        status=EpisodeStatus.GENERATING,
        familiarity=Familiarity.UNMARKED,
    )
    db_session.add(ep)
    await db_session.commit()
    ep_id = ep.id

    async def _fail_scripts(*args, **kwargs):
        raise podcast_content.PodcastScriptError("模型长时间没有生成播客正文，请重试或调低讲稿长度。")

    monkeypatch.setattr(
        podcast_jobs, "SessionLocal", async_sessionmaker(db_session.bind, expire_on_commit=False)
    )
    monkeypatch.setattr(podcast_content, "make_scripts", _fail_scripts)
    processed = await podcast_jobs.process_next()
    assert processed is True

    db_session.expire_all()
    refreshed = await db_session.get(PodcastEpisode, ep_id)
    assert refreshed is not None
    assert refreshed.status == EpisodeStatus.SCRIPT_FAILED
    assert refreshed.error == "模型长时间没有生成播客正文，请重试或调低讲稿长度。"


@pytest.mark.asyncio
async def test_make_scripts_accepts_more_than_12_source_urls_extra_fields_and_prose_wrapped_json(
    db_session, test_workspace, monkeypatch
):
    """Real bank questions (e.g. rag-001) have 14-26 URLs; schema must not crash at >12 or benign extra keys."""
    monkeypatch.setenv("CAREERPILOT_SECRETS_KEY", Fernet.generate_key().decode("ascii"))
    ws_id = test_workspace.id
    await _cleanup_llm_settings(db_session, ws_id)
    try:
        await save_llm_registry(
            {
                "version": 1,
                "default_model_id": "gateway::kimi-k3.1-pro",
                "fast_model_id": "gateway::deepseek-v4-flash",
                "providers": [
                    {
                        "id": "gateway",
                        "provider": "gateway",
                        "name": "Gateway",
                        "base_url": "https://gateway.example.test/v1",
                        "api_key": "sk-v5-podcast-urls-key",
                        "models": [
                            {
                                "id": "gateway::kimi-k3.1-pro",
                                "model": "kimi-k3.1-pro",
                                "label": "Kimi K3.1 Pro",
                                "enabled": True,
                                "capabilities": {"reasoning": True},
                            }
                        ],
                    }
                ],
            },
            workspace_id=None,
            session=db_session,
        )
        await db_session.commit()

        urls = [f"https://docs.example.com/rag/ref-{i}" for i in range(1, 27)]
        answer = "参考资料：" + "\n".join(urls)
        payload = _valid_episode_dict()
        payload["episodes"][0]["source_urls"] = urls
        payload["episodes"][0]["summary_note"] = "benign extra field should be ignored"
        wrapped = "以下是按要求生成的讲稿：\n```json\n" + json.dumps(payload, ensure_ascii=False) + "\n```"

        seen_calls: list[dict] = []

        async def _fake_complete(self, messages, *, cfg=None, **kwargs):
            seen_calls.append({"cfg": dict(cfg or {}), **kwargs})
            return LLMCallResult(ok=True, content=wrapped)

        monkeypatch.setattr(podcast_content.AgentAdapter, "complete", _fake_complete)

        scripts = await podcast_content.make_scripts(
            db_session,
            ws_id,
            title="设计日均100万查询的企业级RAG系统",
            answer=answer,
            topic="rag",
            series=False,
            source="题库",
            language="zh",
        )
        assert len(scripts) == 1
        assert all(u in scripts[0]["script"] for u in urls)
        assert seen_calls[0]["cfg"]["output_limit"] >= 16000
        assert seen_calls[0]["cfg"]["thinking"] == "disabled"
        assert seen_calls[0]["timeout"] == seen_calls[0]["total_timeout"]

        # Invented URL not present in answer must still be rejected.
        bad_payload = _valid_episode_dict()
        bad_payload["episodes"][0]["source_urls"] = ["https://evil.example.com/hallucinated"]

        async def _fake_bad(self, messages, *, cfg=None, **kwargs):
            return LLMCallResult(ok=True, content=json.dumps(bad_payload, ensure_ascii=False))

        monkeypatch.setattr(podcast_content.AgentAdapter, "complete", _fake_bad)
        with pytest.raises(podcast_content.PodcastScriptError, match="引用与素材不符"):
            await podcast_content.make_scripts(
                db_session,
                ws_id,
                title="设计日均100万查询的企业级RAG系统",
                answer=answer,
                topic="rag",
                series=False,
                source="题库",
                language="zh",
            )
    finally:
        await _cleanup_llm_settings(db_session, ws_id)


@pytest.mark.asyncio
async def test_owner_v5_registry_takes_precedence_over_stale_legacy_ws_llm(
    db_session, test_workspace, monkeypatch
):
    """A stale pre-v5 ws:<id>:llm row must NOT shadow Owner's active global v5 llm_registry."""
    from app.ai.llm.model_registry import resolve_effective_llm_config
    from app.platform.auth.secret_storage import seal_setting

    monkeypatch.setenv("CAREERPILOT_SECRETS_KEY", Fernet.generate_key().decode("ascii"))
    ws_id = test_workspace.id
    await _cleanup_llm_settings(db_session, ws_id)
    try:
        # Simulate pre-v5 stale workspace legacy row.
        db_session.add(
            AppSetting(
                key=f"ws:{ws_id}:llm",
                value=seal_setting(
                    f"ws:{ws_id}:llm",
                    {
                        "provider": "deepseek",
                        "base_url": "https://api.deepseek.com",
                        "api_key": "sk-stale-legacy-deepseek-key",
                        "model": "deepseek-chat",
                    },
                ),
            )
        )
        # Active global v5 registry configured by Owner.
        await save_llm_registry(
            {
                "version": 1,
                "default_model_id": "gateway::kimi-k3.1-pro",
                "fast_model_id": "gateway::deepseek-v4-flash",
                "providers": [
                    {
                        "id": "gateway",
                        "provider": "gateway",
                        "name": "Gateway",
                        "base_url": "https://gateway.example.test/v1",
                        "api_key": "sk-active-owner-v5-key",
                        "models": [
                            {
                                "id": "gateway::kimi-k3.1-pro",
                                "model": "kimi-k3.1-pro",
                                "label": "Kimi K3.1 Pro",
                                "enabled": True,
                                "capabilities": {"reasoning": True},
                            },
                            {
                                "id": "gateway::deepseek-v4-flash",
                                "model": "deepseek-v4-flash",
                                "label": "DeepSeek V4 Flash",
                                "enabled": True,
                            },
                        ],
                    }
                ],
            },
            workspace_id=None,
            session=db_session,
        )
        await db_session.commit()

        eff = await resolve_effective_llm_config(ws_id, slot="primary", is_owner=True, session=db_session)
        assert eff is not None
        assert eff["model"] == "kimi-k3.1-pro"
        assert eff["api_key"] == "sk-active-owner-v5-key"

        seen_cfgs: list[dict] = []

        async def _fake_complete(self, messages, *, cfg=None, **kwargs):
            seen_cfgs.append(dict(cfg or {}))
            return LLMCallResult(ok=True, content=json.dumps(_valid_episode_dict(), ensure_ascii=False))

        monkeypatch.setattr(podcast_content.AgentAdapter, "complete", _fake_complete)
        scripts = await podcast_content.make_scripts(
            db_session,
            ws_id,
            title="设计日均100万查询的企业级RAG系统",
            answer="采用混合检索与倒数排名融合方案。",
            topic="rag",
            series=False,
            source="题库",
            language="zh",
        )
        assert len(scripts) == 1
        assert seen_cfgs[0]["model"] == "kimi-k3.1-pro"
        assert seen_cfgs[0]["api_key"] == "sk-active-owner-v5-key"
    finally:
        await _cleanup_llm_settings(db_session, ws_id)
