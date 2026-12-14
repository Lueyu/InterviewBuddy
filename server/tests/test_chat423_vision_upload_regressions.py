"""Regression tests for /chat/423 multi-image upload, Local BYOK Vision inference, VARCHAR(120) error crash & lease heartbeat."""
from __future__ import annotations

import asyncio
import base64
import io
import json
from typing import Any

import httpx
import pytest
from httpx import ASGITransport, AsyncClient
from PIL import Image
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.ai.llm.adapter.types import model_supports_vision
from app.ai.llm.model_registry import resolve_effective_llm_config
from app.api.v1 import study_chat as chat_api
from app.domains.study import chat as chat_worker
from app.domains.study import import_extract as extract_mod
from app.domains.study import import_staging as staging_mod
from app.main import app
from app.models import StudyMessage
from app.platform.runtime.local_byok import (
    LOCAL_BYOK_HEADER,
    bind_local_byok,
    parse_local_byok_header,
)
from model_transport_fixtures import install_model_transport


def _make_jpeg_bytes(width: int, height: int, color: tuple[int, int, int] = (40, 120, 200)) -> bytes:
    buf = io.BytesIO()
    img = Image.new("RGB", (width, height), color=color)
    img.save(buf, format="JPEG", quality=85)
    return buf.getvalue()


def _encode_local_header(payload: dict[str, Any]) -> str:
    return base64.b64encode(json.dumps(payload).encode("utf-8")).decode("ascii")


@pytest.mark.asyncio
async def test_local_byok_custom_kimi_k3_infers_vision_capability(
    monkeypatch, db_session, test_workspace, enrolled_default_owner
):
    """Browser-local BYOK entry saved with vision=False for kimi-k3.1-pro MUST resolve vision=True."""
    hdr_val = _encode_local_header(
        {
            "llm": {
                "provider": "custom",
                "provider_id": "custom",
                "label": "自定义兼容 · kimi-k3.1-pro",
                "base_url": "https://gateway.invalid/v1",
                "model": "kimi-k3.1-pro",
                "model_id": "local::custom::kimi-k3.1-pro",
                "api_key": "sk-synthetic-kimi",
                "capabilities": {"vision": False, "native_pdf": False, "reasoning": False},
            }
        }
    )
    bundle = parse_local_byok_header(hdr_val)
    assert bundle is not None

    with bind_local_byok(bundle):
        cfg = await resolve_effective_llm_config(
            test_workspace.id,
            slot="fast",
            override_model_id="local::custom::kimi-k3.1-pro",
            is_owner=True,
            session=db_session,
        )
    assert cfg["model"] == "kimi-k3.1-pro"
    assert cfg["vision"] is True
    assert cfg["capabilities"]["vision"] is True
    assert model_supports_vision(cfg) is True

    # Non-vision model stays vision=False
    non_vis_bundle = parse_local_byok_header(
        _encode_local_header(
            {
                "llm": {
                    "provider": "deepseek",
                    "provider_id": "deepseek",
                    "base_url": "https://api.deepseek.com/v1",
                    "model": "deepseek-chat",
                    "api_key": "sk-synthetic-ds",
                    "capabilities": {"vision": False, "native_pdf": False, "reasoning": False},
                }
            }
        )
    )
    with bind_local_byok(non_vis_bundle):
        ds_cfg = await resolve_effective_llm_config(
            test_workspace.id,
            slot="primary",
            override_model_id="local::deepseek::deepseek-chat",
            is_owner=True,
            session=db_session,
        )
    assert ds_cfg["vision"] is False
    assert model_supports_vision(ds_cfg) is False

    # /api/v1/settings/models also returns vision=True for browser-local kimi-k3.1-pro
    headers = {
        "X-Api-Token": enrolled_default_owner,
        "X-Workspace": test_workspace.slug,
        LOCAL_BYOK_HEADER.decode("ascii"): hdr_val,
    }
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        res = await client.get("/api/v1/settings/models", headers=headers)
    assert res.status_code == 200
    kimi_entry = next(m for m in res.json()["models"] if m["id"] == "local::custom::kimi-k3.1-pro")
    assert kimi_entry["capabilities"]["vision"] is True


@pytest.mark.asyncio
async def test_publish_and_chat_import_failure_never_overflow_varchar_120(
    monkeypatch, db_session, test_workspace
):
    """Long 6-image parse error (>400 chars) must NOT raise DBAPIError; must persist truncated error + full error_detail."""
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(chat_worker, "SessionLocal", factory)
    monkeypatch.setattr(chat_api, "SessionLocal", factory)

    sid = (await chat_api.create(chat_api.StartSession(), db_session, test_workspace))["id"]
    user_msg = StudyMessage(
        session_id=sid,
        role="user",
        action="explain",
        content="带我学习面经问题",
        request_id="req-overflow-1",
        status="completed",
        coach={"import_pending": True, "attachments": [{"name": f"img_{i}.jpg", "kind": "image", "mode": "pending"} for i in range(6)]},
    )
    reply_msg = StudyMessage(
        session_id=sid,
        role="assistant",
        action="explain",
        content="",
        sources=[],
        request_id="req-overflow-1",
        status="generating",
        attempt=1,
        expires_at=chat_worker.lease_deadline(),
        coach={"trace": {"stage": "parsing_attachments", "calls": []}},
    )
    db_session.add_all([user_msg, reply_msg])
    await db_session.commit()

    huge_error = "；".join(
        [f"af9fce324255443e03cf6b2c6adc794{i}.jpg: 图片与扫描件请使用支持视觉理解的 Vision LLM 模型解析，或改用文本粘贴。" for i in range(6)]
    )
    assert len(huge_error) > 400

    async def _fail_parse(*_args, **_kwargs):
        from fastapi import HTTPException

        raise HTTPException(422, huge_error)

    monkeypatch.setattr(staging_mod, "parse_and_stage_chat_materials", _fail_parse)

    # Must NOT raise DBAPIError!
    await chat_api._process_chat_import_and_reply(
        ws_id=test_workspace.id,
        is_owner_ws=True,
        session_id=sid,
        user_msg_id=user_msg.id,
        reply_id=reply_msg.id,
        attempt=1,
        raw_items=[],
        pasted_text="",
        instruction="带我学习面经问题",
        company=None,
        level=None,
        model_id="local::custom::kimi-k3.1-pro",
        grill_intent=False,
        submitted_at=0.0,
        accepted_at=0.0,
        correlation_id=None,
        trace_id=None,
    )

    async with factory() as verify_db:
        saved_reply = await verify_db.get(StudyMessage, reply_msg.id)
        saved_user = await verify_db.get(StudyMessage, user_msg.id)
    assert saved_reply is not None
    assert saved_reply.status == "failed"
    assert saved_reply.error is not None
    assert len(saved_reply.error) <= 120
    assert saved_reply.coach["trace"]["error_kind"] == "import_parse_failed"
    err_detail = saved_reply.coach.get("error_detail")
    assert isinstance(err_detail, dict)
    assert huge_error[:60] in err_detail.get("message", "")
    assert err_detail.get("retryable") is False
    assert saved_user is not None
    assert saved_user.coach.get("import_pending") is False


@pytest.mark.asyncio
async def test_multi_image_limit_20_and_batched_vision_processes_all_images_without_dropping_beyond_4(
    monkeypatch, mock_private_billing
):
    """Scheme A: up to 20 files allowed; 10 images processed across 3 batches (4+4+2) with zero silent drop."""
    assert extract_mod.MAX_CHAT_IMPORT_FILES == 20

    batch_sizes: list[int] = []
    call_idx = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal call_idx
        body = json.loads(request.content)
        user_parts = body["messages"][1]["content"]
        img_parts = [p for p in user_parts if p.get("type") == "image_url"]
        batch_sizes.append(len(img_parts))
        call_idx += 1
        idx = call_idx
        questions = [
            {"title": f"批次{idx}面试题A：如何设计高可用 Agent 执行循环？", "skill_key": "agent", "confidence": 0.92},
            {"title": f"批次{idx}面试题B：RAG 混合检索如何评测召回率？", "skill_key": "rag", "confidence": 0.9},
        ]
        return httpx.Response(
            200,
            json={
                "id": f"chatcmpl-batch-{idx}",
                "model": body["model"],
                "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": json.dumps({"questions": questions, "interview_notes": [f"批次{idx}备注"]})}}],
                "usage": {"prompt_tokens": 500, "completion_tokens": 120, "total_tokens": 620},
            },
        )

    install_model_transport(monkeypatch, httpx.MockTransport(handler))
    images = [(f"shot_{i:02d}.jpg", _make_jpeg_bytes(320, 240, (i * 20 % 255, 100, 150))) for i in range(10)]
    cfg = {
        "provider": "custom",
        "base_url": "https://gateway.invalid/v1",
        "model": "kimi-k3.1-pro",
        "api_key": "sk-synthetic",
        "vision": True,
    }
    questions, meta, notes = await extract_mod.extract_questions_via_vision(images, cfg=cfg, return_notes=True)
    assert sorted(batch_sizes) == [2, 4, 4], f"Expected 3 batches of 4+4+2, got {batch_sizes}"
    assert questions is not None
    assert len(questions) == 6
    assert len(meta) == 10
    assert all(m["mode"] == "vision" for m in meta)
    assert len(notes) == 3


def test_prepare_vision_image_resizes_oversized_phone_photo_and_tall_screenshot():
    """Oversized 4500x3400 (>15MP) phone photo and 1080x8000 tall screenshot are resized/tiled instead of rejected."""
    huge_photo = _make_jpeg_bytes(4500, 3400)
    ok, prepared_list, dims, err = extract_mod.prepare_vision_images("phone_48mp.jpg", huge_photo)
    assert ok is True, f"Expected oversized phone photo to be auto-resized, got error={err}"
    assert dims == (4500, 3400)
    assert len(prepared_list) == 1
    out_bytes, out_mime = prepared_list[0]
    assert out_mime == "image/jpeg"
    with Image.open(io.BytesIO(out_bytes)) as resized:
        assert max(resized.size) <= 2048

    tall_shot = _make_jpeg_bytes(1080, 8000)
    ok2, tall_list, dims2, err2 = extract_mod.prepare_vision_images("long_screenshot.jpg", tall_shot)
    assert ok2 is True, f"Expected tall screenshot to be sliced cleanly, got error={err2}"
    assert dims2 == (1080, 8000)
    assert 2 <= len(tall_list) <= 4
    for tile_bytes, _mime in tall_list:
        with Image.open(io.BytesIO(tile_bytes)) as tile:
            assert tile.size[0] >= 800
            assert tile.size[1] <= 3200


@pytest.mark.asyncio
async def test_chat_import_background_task_runs_lease_heartbeat_during_parse(
    monkeypatch, db_session, test_workspace
):
    """_process_chat_import_and_reply must run _keep_generation_lease during parsing so >30s Vision won't expire."""
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(chat_worker, "SessionLocal", factory)
    monkeypatch.setattr(chat_api, "SessionLocal", factory)

    sid = (await chat_api.create(chat_api.StartSession(), db_session, test_workspace))["id"]
    user_msg = StudyMessage(
        session_id=sid,
        role="user",
        action="explain",
        content="解析面经",
        request_id="req-hb-1",
        status="completed",
        coach={"import_pending": True},
    )
    reply_msg = StudyMessage(
        session_id=sid,
        role="assistant",
        action="explain",
        content="",
        sources=[],
        request_id="req-hb-1",
        status="generating",
        attempt=1,
        expires_at=chat_worker.lease_deadline(),
        coach={"trace": {"stage": "parsing_attachments", "calls": []}},
    )
    db_session.add_all([user_msg, reply_msg])
    await db_session.commit()

    heartbeat_started = asyncio.Event()
    heartbeat_cancelled = False

    async def _fake_heartbeat(message_id, attempt, stop_at):
        nonlocal heartbeat_cancelled
        assert message_id == reply_msg.id
        assert attempt == 1
        heartbeat_started.set()
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            heartbeat_cancelled = True
            raise

    async def _slow_parse(*_args, **_kwargs):
        await asyncio.wait_for(heartbeat_started.wait(), timeout=2.0)
        return {
            "import_id": 1,
            "source_label": "shot.jpg",
            "parse_mode": "vision",
            "attachments": [{"name": "shot.jpg", "kind": "image", "mode": "vision"}],
            "items": [{"item_id": 1, "title": "测试题", "teach_status": "teaching"}],
            "interview_notes": [],
        }

    async def _noop_generate(*_args, **_kwargs):
        return None

    monkeypatch.setattr(chat_worker, "_keep_generation_lease", _fake_heartbeat)
    monkeypatch.setattr(staging_mod, "parse_and_stage_chat_materials", _slow_parse)
    monkeypatch.setattr(chat_api, "generate_reply", _noop_generate)

    await chat_api._process_chat_import_and_reply(
        ws_id=test_workspace.id,
        is_owner_ws=True,
        session_id=sid,
        user_msg_id=user_msg.id,
        reply_id=reply_msg.id,
        attempt=1,
        raw_items=[("shot.jpg", _make_jpeg_bytes(100, 100))],
        pasted_text="",
        instruction="解析面经",
        company=None,
        level=None,
        model_id="local::custom::kimi-k3.1-pro",
        grill_intent=False,
        submitted_at=0.0,
        accepted_at=0.0,
        correlation_id=None,
        trace_id=None,
    )
    assert heartbeat_started.is_set()
    assert heartbeat_cancelled is True


@pytest.mark.asyncio
async def test_batched_vision_partial_failure_survives_and_21_files_rejected(
    monkeypatch, db_session, test_workspace, enrolled_default_owner
):
    """If 1 Vision batch hits 429 while another succeeds, partial questions survive; >20 files returns HTTP 400."""
    call_count = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        body = json.loads(request.content)
        if call_count == 2:
            return httpx.Response(429, json={"error": {"message": "rate limit exceeded", "type": "rate_limit_error"}})
        return httpx.Response(
            200,
            json={
                "id": f"chatcmpl-partial-{call_count}",
                "model": body["model"],
                "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": json.dumps({"questions": [{"title": "如何防止 Agent 死循环与预算失控？", "skill_key": "agent", "confidence": 0.91}]})}}],
                "usage": {"prompt_tokens": 400, "completion_tokens": 80, "total_tokens": 480},
            },
        )

    install_model_transport(monkeypatch, httpx.MockTransport(handler))
    images = [(f"p_{i}.jpg", _make_jpeg_bytes(200, 200)) for i in range(6)]
    cfg = {
        "provider": "custom",
        "base_url": "https://gateway.invalid/v1",
        "model": "kimi-k3.1-pro",
        "api_key": "sk-synthetic",
        "vision": True,
    }
    questions, meta, _notes = await extract_mod.extract_questions_via_vision(images, cfg=cfg, return_notes=True)
    assert questions is not None and len(questions) == 1
    assert any(m["mode"] == "vision" for m in meta)
    assert any(m["mode"] == "vision_failed" for m in meta)

    # HTTP endpoint rejects 21 files with 400
    sid = (await chat_api.create(chat_api.StartSession(), db_session, test_workspace))["id"]
    await db_session.commit()
    headers = {"X-Api-Token": enrolled_default_owner, "X-Workspace": test_workspace.slug}
    files_payload = [("files", (f"f_{i}.jpg", _make_jpeg_bytes(40, 40), "image/jpeg")) for i in range(21)]
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        res = await client.post(f"/api/v1/study/sessions/{sid}/import-materials", headers=headers, files=files_payload)
    assert res.status_code == 400
    assert "20" in res.text


pytestmark = pytest.mark.usefixtures("mock_private_billing")
