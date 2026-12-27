"""Slice 1 tests for /chat/471: native multimodal direct passthrough (Option B), vision pre-check,
ephemeral media cleanup, trajectory base64 redaction, and short-query memory recall augmentation."""
from __future__ import annotations

import io
import json

import httpx
import pytest
from fastapi import BackgroundTasks, UploadFile
from PIL import Image
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker
from test_llm_stream_transport import DONE, Body, frame, install

from app.ai.harness.loop.trajectory import redact_trajectory_value
from app.api.v1 import study_chat as chat_api
from app.domains.study import chat as chat_worker
from app.domains.study.chat.ephemeral_media import peek_ephemeral_image_parts
from app.domains.study.chat.multimodal_intake import should_use_interview_extract
from app.domains.study.chat.turn_memory import _build_memory_recall_query
from app.models import ImportItem, ImportSession, StudyMessage, StudySession


def _make_jpeg(width: int, height: int, color: tuple[int, int, int] = (30, 90, 160)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (width, height), color=color).save(buf, format="JPEG", quality=85)
    return buf.getvalue()


def _sse_body(reply_text: str) -> Body:
    return Body([frame(reply_text), frame(finish="stop"), DONE])


def test_should_use_interview_extract_routing_matrix():
    # Everyday chat image + vague prompt -> native multimodal direct chat
    assert should_use_interview_extract(instruction="看下这个") is False
    assert should_use_interview_extract(instruction="帮我分析这份 JD 匹配度") is False
    assert should_use_interview_extract(instruction="") is False

    # Explicit interview extraction cues or skills -> structured staging
    assert should_use_interview_extract(instruction="带我学习面经问题") is True
    assert should_use_interview_extract(instruction="解析面经") is True
    assert should_use_interview_extract(instruction="看下这个", active_skills=["mianjing"]) is True
    assert should_use_interview_extract(instruction="看下这个", grill_intent=True) is True
    assert should_use_interview_extract(instruction="看下这个", import_mode="interview_extract") is True
    assert should_use_interview_extract(instruction="解析面经", import_mode="chat") is False


def test_redact_trajectory_value_strips_inline_base64_images():
    fake_b64 = "A" * 2000
    payload = [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "看下这个"},
                {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{fake_b64}", "detail": "auto"}},
            ],
        }
    ]
    redacted = redact_trajectory_value(payload)
    assert isinstance(redacted, list)
    url = redacted[0]["content"][1]["image_url"]["url"]
    assert url.startswith("data:image/jpeg;base64,[omitted_ephemeral_image len=")
    assert fake_b64 not in json.dumps(redacted)


def test_build_memory_recall_query_enriches_short_and_attachment_turns():
    class _Row:
        title = "高德 AI Agent 岗位匹配分析"
        context = {"topic": "Agent 架构 JD 匹配"}

    class _Msg:
        def __init__(self, role: str, content: str):
            self.role = role
            self.content = content

    turn = {
        "question": "看下这个",
        "row": _Row(),
        "coach": {
            "context_attachments": [
                {"kind": "document", "label": "gaode-jd.png", "content_preview": "负责 Agentic Coding 与 RAG 系统架构设计"}
            ]
        },
        "history": [_Msg("user", "看下这个"), _Msg("user", "我在准备上海 AI Agent 社招")],
    }
    q = _build_memory_recall_query(turn)
    assert "看下这个" in q
    assert "高德 AI Agent" in q
    assert "gaode-jd.png" in q
    assert "上海 AI Agent 社招" in q


@pytest.mark.asyncio
async def test_tall_jd_screenshot_uses_native_multimodal_direct_passthrough_without_import_session(
    monkeypatch, db_session, test_workspace
):
    """Uploading a 1080x7379 JD screenshot + '看下这个' passes tiled image_url directly to main Vision LLM,
    creates ZERO ImportSession/ImportItem rows, cleans ephemeral memory, and does not re-send images on turn 2."""
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(chat_worker, "SessionLocal", factory)
    monkeypatch.setattr(chat_api, "SessionLocal", factory, raising=False)

    vision_cfg = {
        "provider": "compatible",
        "base_url": "https://vision.invalid/v1",
        "api_key": "sk-vision-test",
        "model": "qwen4-max",
        "vision": True,
        "source": "byok",
        "override_applied": True,
    }

    async def _resolve_vision(*_args, **_kwargs):
        return dict(vision_cfg)

    monkeypatch.setattr(
        "app.domains.study.chat.multimodal_intake._resolve_active_chat_llm_cfg",
        _resolve_vision,
    )
    monkeypatch.setattr(chat_worker, "resolve_turn_llm_config", _resolve_vision)
    monkeypatch.setattr(chat_worker, "get_llm_config", _resolve_vision)

    sid = (await chat_api.create(chat_api.StartSession(), db_session, test_workspace))["id"]
    await db_session.commit()

    tall_bytes = _make_jpeg(1080, 7379)
    upload = UploadFile(filename="gaode_jd.jpg", file=io.BytesIO(tall_bytes))
    bg = BackgroundTasks()

    async def handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=_sse_body("这份 JD 的核心要求是 Agent 编排、RAG 检索与工程稳定性。"),
        )

    captured = install(monkeypatch, None, handler=handler)

    res = await chat_api.import_chat_materials(
        sid,
        bg,
        db_session,
        test_workspace,
        files=[upload],
        pasted_text="",
        instruction="看下这个",
        company="",
        level="",
        request_id="req-direct-vision-1",
        import_mode="auto",
    )
    assert res["import_pending"] is True
    assert len(bg.tasks) == 1

    task = bg.tasks[0]
    await task.func(*task.args, **task.kwargs)

    # Exactly ONE LLM call (main conversation), carrying tiled image_url parts directly!
    assert len(captured) == 1
    user_msg_wire = captured[0]["messages"][-1]
    assert user_msg_wire["role"] == "user"
    assert isinstance(user_msg_wire["content"], list)
    image_parts = [p for p in user_msg_wire["content"] if isinstance(p, dict) and p.get("type") == "image_url"]
    assert 2 <= len(image_parts) <= 4
    assert all(p["image_url"]["url"].startswith("data:image/jpeg;base64,") for p in image_parts)

    # Ephemeral media MUST be freed immediately after turn completion
    assert peek_ephemeral_image_parts(res["assistant_message_id"], 1) == []

    # Verify DB: ZERO ImportSession / ImportItem rows, NO interview_import staging, NO base64 persisted
    async with factory() as verify_db:
        imp_rows = (await verify_db.scalars(select(ImportSession).where(ImportSession.workspace_id == test_workspace.id))).all()
        item_rows = (await verify_db.scalars(select(ImportItem))).all()
        assert imp_rows == []
        assert item_rows == []

        srow = await verify_db.get(StudySession, sid)
        assert srow is not None
        assert "interview_import" not in (srow.context or {})
        assert srow.title.startswith("图片问答")

        umsg = await verify_db.get(StudyMessage, res["user_message_id"])
        amsg = await verify_db.get(StudyMessage, res["assistant_message_id"])
        assert umsg is not None and amsg is not None
        assert amsg.status == "completed"
        assert "JD" in amsg.content
        atts = (umsg.coach or {}).get("attachments") or []
        assert len(atts) == 1 and atts[0]["mode"] == "vision_direct"
        doc_parse = ((amsg.coach or {}).get("trace") or {}).get("document_parse") or {}
        assert doc_parse.get("parse_mode") == "vision_direct"
        assert doc_parse.get("questions_extracted") == 0
        assert "base64," not in json.dumps(amsg.coach or {}, ensure_ascii=False)
        assert "base64," not in json.dumps(umsg.coach or {}, ensure_ascii=False)


@pytest.mark.asyncio
async def test_direct_image_upload_on_text_only_model_returns_vision_model_required(
    monkeypatch, db_session, test_workspace
):
    """Uploading an image on a text-only model fails fast with error_kind='vision_model_required' and settings action."""
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(chat_worker, "SessionLocal", factory)
    monkeypatch.setattr(chat_api, "SessionLocal", factory, raising=False)

    async def _resolve_text_only(*_args, **_kwargs):
        return {
            "provider": "deepseek",
            "base_url": "https://api.deepseek.com/v1",
            "api_key": "sk-ds-test",
            "model": "deepseek-chat",
            "vision": False,
        }

    monkeypatch.setattr(
        "app.domains.study.chat.multimodal_intake._resolve_active_chat_llm_cfg",
        _resolve_text_only,
    )

    sid = (await chat_api.create(chat_api.StartSession(), db_session, test_workspace))["id"]
    await db_session.commit()

    upload = UploadFile(filename="shot.jpg", file=io.BytesIO(_make_jpeg(400, 300)))
    bg = BackgroundTasks()
    res = await chat_api.import_chat_materials(
        sid,
        bg,
        db_session,
        test_workspace,
        files=[upload],
        pasted_text="",
        instruction="看下这个",
        request_id="req-text-only-vision-1",
    )
    task = bg.tasks[0]
    await task.func(*task.args, **task.kwargs)

    async with factory() as verify_db:
        amsg = await verify_db.get(StudyMessage, res["assistant_message_id"])
        assert amsg is not None
        assert amsg.status == "failed"
        trace = (amsg.coach or {}).get("trace") or {}
        err_detail = (amsg.coach or {}).get("error_detail") or {}
        assert trace.get("error_kind") == "vision_model_required"
        assert err_detail.get("action", {}).get("type") == "open_model_settings"
        assert "deepseek-chat" in (err_detail.get("message") or "")


pytestmark = pytest.mark.usefixtures("mock_private_billing")
