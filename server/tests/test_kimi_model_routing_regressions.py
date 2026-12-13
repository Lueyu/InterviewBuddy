"""Regressions for per-turn model override & multi-model registry routing (Kimi -> DeepSeek hijack)."""
from __future__ import annotations

import base64
import io
import json
from uuid import uuid4

from fastapi import BackgroundTasks, UploadFile
import httpx
import pytest
pytestmark = pytest.mark.usefixtures("self_hosted_source_runtime")
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import async_sessionmaker

from app import db as db_mod
from app.ai.llm import adapter as llm_adapter
from app.ai.llm.model_registry import resolve_effective_llm_config, save_llm_registry
from app.api.v1 import study_chat as chat_api
from app.config import get_settings
from app.domains.study import chat as chat_worker
from app.domains.study.import_staging import parse_and_stage_chat_materials
from app.models import AppSetting, StudyMessage, StudySession, Workspace
from app.platform.auth.local_credentials import AuthenticatedPrincipal
from app.platform.auth.secret_storage import seal_setting
from test_llm_stream_transport import Body, DONE, frame, install

TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+ip1sAAAAASUVORK5CYII="
)



def _stream_ok(text: str = "这是 Kimi 的真实回复。") -> httpx.Response:
    return httpx.Response(
        200,
        headers={"content-type": "text/event-stream"},
        stream=Body([frame(text) + frame(finish="stop") + DONE]),
    )


@pytest.mark.asyncio
async def test_selected_kimi_matching_default_model_id_not_hijacked_by_study_flash_or_strong(
    monkeypatch, db_session, test_workspace, secrets_key, mock_private_billing
):
    """When kimi-k3.1-pro is default_model_id in llm_registry, selecting it must NOT be overwritten by .env study_flash_model/study_strong_model."""
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(chat_worker, "SessionLocal", factory)
    monkeypatch.setattr(db_mod, "SessionLocal", factory)

    settings = get_settings().model_copy(
        update={
            "llm_provider": "deepseek",
            "llm_base_url": "https://deepseek.example/v1",
            "llm_model": "deepseek-chat",
            "llm_api_key": "sk-test-env-deepseek",
            "study_flash_model": "deepseek-chat",
            "study_strong_provider": "deepseek",
            "study_strong_base_url": "https://deepseek.example/v1",
            "study_strong_model": "deepseek-reasoner",
            "study_strong_api_key": "sk-test-env-deepseek-strong",
        }
    )
    monkeypatch.setattr(chat_worker, "get_settings", lambda: settings)

    await db_session.execute(delete(AppSetting).where(AppSetting.key.in_(["llm", "llm_registry"])))
    await db_session.commit()

    await save_llm_registry(
        {
            "version": 2,
            "default_model_id": "gateway::kimi-k3.1-pro",
            "fast_model_id": "gateway::deepseek-chat",
            "providers": [
                {
                    "id": "gateway",
                    "provider": "openai",
                    "name": "Gateway",
                    "base_url": "https://gateway.example/v1",
                    "api_key": "sk-test-gateway-key",
                    "models": [
                        {
                            "id": "gateway::kimi-k3.1-pro",
                            "model": "kimi-k3.1-pro",
                            "label": "kimi-k3.1-pro",
                            "enabled": True,
                            "capabilities": {"vision": True, "native_pdf": True, "reasoning": True},
                        },
                        {
                            "id": "gateway::deepseek-chat",
                            "model": "deepseek-chat",
                            "label": "deepseek-chat",
                            "enabled": True,
                            "capabilities": {"vision": False, "native_pdf": False, "reasoning": False},
                        },
                    ],
                }
            ],
        },
        workspace_id=None,
        session=db_session,
    )

    seen_models: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        seen_models.append(body["model"])
        return _stream_ok("收到，我用 kimi-k3.1-pro 来讲解。")

    install(monkeypatch, Body([]), handler=handler)

    try:
        sid = (await chat_api.create(chat_api.StartSession(topic="Kimi Default"), db_session, test_workspace))["id"]
        # 1) Flash-intent turn with model_id == default_model_id
        ticket1 = await chat_api.send(
            sid,
            chat_api.NewMessage(
                request_id=f"kimi-flash-{uuid4().hex}",
                content="什么是注意力缩放因子？",
                model_id="gateway::kimi-k3.1-pro",
            ),
            BackgroundTasks(),
            db_session,
            test_workspace,
        )
        await chat_worker.generate_reply(ticket1["assistant_message_id"], ticket1["attempt"])

        # 2) Strong-intent turn with model_id == default_model_id
        ticket2 = await chat_api.send(
            sid,
            chat_api.NewMessage(
                request_id=f"kimi-strong-{uuid4().hex}",
                content="在线上高并发环境下，既要保证吞吐又要控制尾延迟，如何排查故障窗口并设计幂等恢复架构？",
                model_id="gateway::kimi-k3.1-pro",
            ),
            BackgroundTasks(),
            db_session,
            test_workspace,
        )
        await chat_worker.generate_reply(ticket2["assistant_message_id"], ticket2["attempt"])

        assert seen_models == ["kimi-k3.1-pro", "kimi-k3.1-pro"], f"Expected kimi-k3.1-pro, got {seen_models}"
        msg1 = await db_session.get(StudyMessage, ticket1["assistant_message_id"])
        msg2 = await db_session.get(StudyMessage, ticket2["assistant_message_id"])
        assert msg1 is not None and msg1.model == "kimi-k3.1-pro"
        assert msg2 is not None and msg2.model == "kimi-k3.1-pro"
        assert (msg1.coach or {}).get("trace", {}).get("model_override_applied") == "gateway::kimi-k3.1-pro"
        assert (msg2.coach or {}).get("trace", {}).get("model_override_applied") == "gateway::kimi-k3.1-pro"
    finally:
        await db_session.execute(delete(AppSetting).where(AppSetting.key.in_(["llm", "llm_registry"])))
        await db_session.commit()


@pytest.mark.asyncio
async def test_owner_global_kimi_override_not_shadowed_by_legacy_workspace_deepseek(
    monkeypatch, db_session, test_workspace, secrets_key, mock_private_billing
):
    """Owner global llm_registry kimi-k3.1-pro must resolve for chat & vision even if stale ws:<id>:llm has deepseek-chat."""
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(chat_worker, "SessionLocal", factory)
    monkeypatch.setattr(db_mod, "SessionLocal", factory)

    ws_legacy_key = f"ws:{test_workspace.id}:llm"
    await db_session.execute(
        delete(AppSetting).where(AppSetting.key.in_(["llm", "llm_registry", ws_legacy_key]))
    )
    db_session.add(
        AppSetting(
            key=ws_legacy_key,
            value=seal_setting(
                ws_legacy_key,
                {
                    "provider": "deepseek",
                    "base_url": "https://deepseek.example/v1",
                    "model": "deepseek-chat",
                    "api_key": "sk-test-legacy-ws-deepseek",
                },
            ),
        )
    )
    await db_session.commit()

    await save_llm_registry(
        {
            "version": 2,
            "default_model_id": "moonshot::kimi-k3.1-pro",
            "providers": [
                {
                    "id": "moonshot",
                    "provider": "openai",
                    "name": "Moonshot",
                    "base_url": "https://kimi.example/v1",
                    "api_key": "sk-test-kimi-global",
                    "models": [
                        {
                            "id": "moonshot::kimi-k3.1-pro",
                            "model": "kimi-k3.1-pro",
                            "label": "kimi-k3.1-pro",
                            "enabled": True,
                            "capabilities": {"vision": True, "native_pdf": True, "reasoning": True},
                        }
                    ],
                }
            ],
        },
        workspace_id=None,
        session=db_session,
    )

    try:
        # 1) Direct registry resolution must find global kimi override instead of ws legacy deepseek
        resolved = await resolve_effective_llm_config(
            test_workspace.id,
            slot="primary",
            override_model_id="moonshot::kimi-k3.1-pro",
            is_owner=True,
            session=db_session,
        )
        assert resolved["model"] == "kimi-k3.1-pro"
        assert resolved["model_id"] == "moonshot::kimi-k3.1-pro"
        assert resolved["vision"] is True

        # 2) Non-owner with sharing disabled MUST NOT access owner's unshared global kimi
        non_owner_resolved = await resolve_effective_llm_config(
            test_workspace.id,
            slot="primary",
            override_model_id="moonshot::kimi-k3.1-pro",
            is_owner=False,
            session=db_session,
        )
        assert non_owner_resolved["model"] == "deepseek-chat"
        assert non_owner_resolved["source"] == "byok"

        # 3) Vision import must use kimi-k3.1-pro (parse_mode == vision), not fall back to OCR
        sid = (await chat_api.create(chat_api.StartSession(topic="Import Kimi"), db_session, test_workspace))["id"]
        study_row = await db_session.get(StudySession, sid)
        assert study_row is not None

        seen_vision_models: list[str] = []

        async def vision_handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content)
            seen_vision_models.append(body["model"])
            return httpx.Response(
                200,
                json={
                    "id": "vlm-kimi",
                    "choices": [
                        {
                            "index": 0,
                            "message": {
                                "role": "assistant",
                                "content": json.dumps(
                                    {"questions": [{"title": "Agent 评测怎么设计", "skill_key": "eval", "confidence": 0.95}]},
                                    ensure_ascii=False,
                                ),
                            },
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {"prompt_tokens": 1200, "completion_tokens": 40, "total_tokens": 1240},
                },
            )

        install(monkeypatch, Body([]), handler=vision_handler)
        staging = await parse_and_stage_chat_materials(
            db_session,
            test_workspace,
            study_row,
            raw_items=[("面经截图.png", TINY_PNG)],
            model_id="moonshot::kimi-k3.1-pro",
            is_owner=True,
        )
        assert seen_vision_models == ["kimi-k3.1-pro"]
        assert staging["parse_mode"] == "vision"
    finally:
        await db_session.execute(
            delete(AppSetting).where(AppSetting.key.in_(["llm", "llm_registry", ws_legacy_key]))
        )
        await db_session.commit()


@pytest.mark.asyncio
async def test_import_materials_uses_principal_is_owner_for_custom_owner_slug(
    monkeypatch, db_session, secrets_key, mock_private_billing
):
    """Owner with custom workspace slug (e.g. 'lueyu' != default_workspace_slug) must resolve global kimi for vision & reply."""
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(chat_api, "SessionLocal", factory)
    monkeypatch.setattr(chat_worker, "SessionLocal", factory)
    monkeypatch.setattr(db_mod, "SessionLocal", factory)

    custom_ws = Workspace(slug=f"lueyu-{uuid4().hex[:6]}", name="Lueyu Personal", is_demo=False)
    db_session.add(custom_ws)
    await db_session.commit()
    await db_session.refresh(custom_ws)
    custom_ws._auth_principal = AuthenticatedPrincipal(
        credential_id="owner-test",
        generation="1",
        kind="OWNER",
        workspace_id=None,
    )

    settings = get_settings().model_copy(
        update={
            "default_workspace_slug": "personal",
            "llm_provider": "deepseek",
            "llm_base_url": "https://deepseek.example/v1",
            "llm_model": "deepseek-chat",
            "llm_api_key": "sk-test-env-deepseek",
            "study_flash_model": "deepseek-chat",
            "study_strong_model": "",
        }
    )
    monkeypatch.setattr(chat_worker, "get_settings", lambda: settings)
    monkeypatch.setattr(llm_adapter, "get_settings", lambda: settings)

    await db_session.execute(delete(AppSetting).where(AppSetting.key.in_(["llm", "llm_registry"])))
    await db_session.commit()
    await save_llm_registry(
        {
            "version": 2,
            "default_model_id": "moonshot::kimi-k3.1-pro",
            "providers": [
                {
                    "id": "moonshot",
                    "provider": "openai",
                    "name": "Moonshot",
                    "base_url": "https://kimi.example/v1",
                    "api_key": "sk-test-kimi-owner",
                    "models": [
                        {
                            "id": "moonshot::kimi-k3.1-pro",
                            "model": "kimi-k3.1-pro",
                            "label": "kimi-k3.1-pro",
                            "enabled": True,
                            "capabilities": {"vision": True, "native_pdf": True, "reasoning": True},
                        }
                    ],
                }
            ],
        },
        workspace_id=None,
        session=db_session,
    )
    # Overwrite legacy `llm` to simulate stale deepseek-chat fallback
    legacy_row = await db_session.get(AppSetting, "llm")
    if legacy_row is not None:
        legacy_row.value = seal_setting(
            "llm",
            {
                "provider": "deepseek",
                "base_url": "https://deepseek.example/v1",
                "model": "deepseek-chat",
                "api_key": "sk-test-legacy-deepseek",
            },
        )
        await db_session.commit()

    seen_calls: list[tuple[bool, str]] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        is_stream = bool(body.get("stream"))
        seen_calls.append((is_stream, body["model"]))
        if is_stream:
            return _stream_ok("已用 kimi-k3.1-pro 提取并整理好面经题目。")
        return httpx.Response(
            200,
            json={
                "id": "vlm-owner",
                "choices": [
                    {
                        "index": 0,
                        "message": {
                            "role": "assistant",
                            "content": json.dumps(
                                {"questions": [{"title": "多 Agent 上下文隔离怎么做", "skill_key": "agent", "confidence": 0.93}]},
                                ensure_ascii=False,
                            ),
                        },
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 1200, "completion_tokens": 50, "total_tokens": 1250},
            },
        )

    install(monkeypatch, Body([]), handler=handler)

    try:
        sid = (await chat_api.create(chat_api.StartSession(topic="导入面经"), db_session, custom_ws))["id"]
        upload = UploadFile(filename="面经.png", file=io.BytesIO(TINY_PNG))
        tasks = BackgroundTasks()
        resp = await chat_api.import_chat_materials(
            sid,
            tasks,
            db_session,
            custom_ws,
            files=[upload],
            instruction="导入面经",
            model_id="moonshot::kimi-k3.1-pro",
            request_id=f"imp-owner-{uuid4().hex}",
        )
        for task in tasks.tasks:
            await task.func(*task.args, **task.kwargs)

        assert seen_calls == [(False, "kimi-k3.1-pro"), (True, "kimi-k3.1-pro")], f"Unexpected calls: {seen_calls}"
        reply = await db_session.get(StudyMessage, resp["assistant_message_id"])
        assert reply is not None
        assert reply.status == "completed"
        assert reply.model == "kimi-k3.1-pro"
        session_row = await db_session.get(StudySession, sid)
        assert session_row is not None
        assert ((session_row.context or {}).get("interview_import") or {}).get("parse_mode") == "vision"
    finally:
        await db_session.execute(delete(AppSetting).where(AppSetting.key.in_(["llm", "llm_registry"])))
        await db_session.commit()


@pytest.mark.asyncio
async def test_v2_registry_default_model_honored_when_model_id_omitted_and_on_retry(
    monkeypatch, db_session, test_workspace, secrets_key, mock_private_billing
):
    """Explicit v2 llm_registry default must not be hijacked by study_flash_model when model_id is omitted, and retry must honor a newly selected model_id."""
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(chat_worker, "SessionLocal", factory)
    monkeypatch.setattr(db_mod, "SessionLocal", factory)

    settings = get_settings().model_copy(
        update={
            "llm_provider": "deepseek",
            "llm_base_url": "https://deepseek.example/v1",
            "llm_model": "deepseek-chat",
            "llm_api_key": "sk-test-env-deepseek",
            "study_flash_model": "deepseek-chat",
            "study_strong_model": "",
        }
    )
    monkeypatch.setattr(chat_worker, "get_settings", lambda: settings)

    await db_session.execute(delete(AppSetting).where(AppSetting.key.in_(["llm", "llm_registry"])))
    await db_session.commit()
    await save_llm_registry(
        {
            "version": 2,
            "default_model_id": "gateway::kimi-k3.1-pro",
            "providers": [
                {
                    "id": "gateway",
                    "provider": "openai",
                    "name": "Gateway",
                    "base_url": "https://gateway.example/v1",
                    "api_key": "sk-test-gateway",
                    "models": [
                        {
                            "id": "gateway::kimi-k3.1-pro",
                            "model": "kimi-k3.1-pro",
                            "label": "kimi-k3.1-pro",
                            "enabled": True,
                            "capabilities": {"vision": True, "native_pdf": True, "reasoning": True},
                        },
                        {
                            "id": "gateway::deepseek-chat",
                            "model": "deepseek-chat",
                            "label": "deepseek-chat",
                            "enabled": True,
                            "capabilities": {"vision": False, "native_pdf": False, "reasoning": False},
                        },
                    ],
                }
            ],
        },
        workspace_id=None,
        session=db_session,
    )

    seen_models: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        seen_models.append(body["model"])
        return _stream_ok("回复成功。")

    install(monkeypatch, Body([]), handler=handler)

    try:
        # 1) Omitting model_id still honors v2 llm_registry default (kimi-k3.1-pro), not study_flash_model (deepseek-chat)
        sid = (await chat_api.create(chat_api.StartSession(topic="Omitted Model"), db_session, test_workspace))["id"]
        ticket = await chat_api.send(
            sid,
            chat_api.NewMessage(request_id=f"omit-{uuid4().hex}", content="解释一下 KV Cache。"),
            BackgroundTasks(),
            db_session,
            test_workspace,
        )
        await chat_worker.generate_reply(ticket["assistant_message_id"], ticket["attempt"])
        assert seen_models == ["kimi-k3.1-pro"]

        # 2) Retry with newly selected model_id switches from old deepseek-chat to kimi-k3.1-pro
        sid2 = (await chat_api.create(chat_api.StartSession(topic="Retry Switch"), db_session, test_workspace))["id"]
        t2 = await chat_api.send(
            sid2,
            chat_api.NewMessage(
                request_id=f"retry-orig-{uuid4().hex}",
                content="讲一下 RAG 召回评估指标。",
                model_id="gateway::deepseek-chat",
            ),
            BackgroundTasks(),
            db_session,
            test_workspace,
        )
        msg = await db_session.get(StudyMessage, t2["assistant_message_id"])
        assert msg is not None
        msg.status = "failed"
        msg.error = "timeout"
        msg.expires_at = None
        await db_session.commit()

        retry_tasks = BackgroundTasks()
        retried = await chat_api.retry(
            sid2,
            msg.id,
            retry_tasks,
            db_session,
            test_workspace,
            body=chat_api.RetryMessage(model_id="gateway::kimi-k3.1-pro"),
        )
        await chat_worker.generate_reply(retried["assistant_message_id"], retried["attempt"])

        assert seen_models == ["kimi-k3.1-pro", "kimi-k3.1-pro"]
        await db_session.refresh(msg)
        assert msg.model == "kimi-k3.1-pro"
        assert (msg.coach or {}).get("model_id") == "gateway::kimi-k3.1-pro"
    finally:
        await db_session.execute(delete(AppSetting).where(AppSetting.key.in_(["llm", "llm_registry"])))
        await db_session.commit()
