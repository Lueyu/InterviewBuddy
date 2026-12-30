"""GitHub, GitCode, ASR, and TTS credential/configuration endpoints for Settings API."""
from __future__ import annotations

import sys

from fastapi import APIRouter, Body, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.packs import require_pack_capability
from app.api.deps import get_workspace, require_local_owner
from app.api.v1.settings_llm import _hint
from app.config import get_settings
from app.db import get_session
from app.models import AppSetting, Workspace
from app.platform.asr import DEFAULT_ASR_BASE_URL, DEFAULT_ASR_MODEL, DEFAULT_ASR_PROVIDER
from app.platform.auth.secret_storage import open_setting, seal_setting
from app.platform.i18n.core import message as localized_message
from app.platform.repos.github_write import get_github_token, set_github_token_cache

router = APIRouter()


def _parent_attr(name: str, default):
    parent = sys.modules.get("app.api.v1.settings")
    return getattr(parent, name, default) if parent is not None else default


# --------------------------------------------------------------------------
# GitHub token: 设置页在线配置(AppSetting 'github' 优先, env 兜底)
# --------------------------------------------------------------------------
class GithubUpdate(BaseModel):
    token: str


async def _github_payload() -> dict:
    token = await _parent_attr("get_github_token", get_github_token)()
    cfg = _parent_attr("get_settings", get_settings)()
    if not token:
        return {"active": False, "token_hint": None, "source": "none", "writes_enabled": False}
    # 判断来源: DB 行存在 → db
    from app.db import SessionLocal

    async with SessionLocal() as s:
        row = (await s.execute(select(AppSetting).where(AppSetting.key == "github"))).scalar_one_or_none()
    return {
        "active": True,
        "writes_enabled": False,
        "token_hint": _parent_attr("_hint", _hint)(token),
        "source": "db" if row else "env",
        "target_repo": cfg.portal_target_repo,
        "base_branch": cfg.portal_base_branch,
        "content_dir": cfg.portal_content_dir,
    }


@router.get("/settings/github", dependencies=[Depends(require_local_owner)])
async def get_github():
    return await _parent_attr("_github_payload", _github_payload)()


@router.put("/settings/github", dependencies=[Depends(require_local_owner)])
async def update_github(body: GithubUpdate, session: AsyncSession = Depends(get_session)):
    token = body.token.strip()
    if not token:
        raise HTTPException(status_code=422, detail=localized_message("errors.enter_a_token"))
    row = (await session.execute(select(AppSetting).where(AppSetting.key == "github"))).scalar_one_or_none()
    if not row:
        row = AppSetting(key="github", value=seal_setting("github", {"token": token}))
        session.add(row)
    else:
        open_setting("github", row.value)
        row.value = seal_setting("github", {"token": token})
    await session.commit()
    _parent_attr("set_github_token_cache", set_github_token_cache)(None)
    return await _parent_attr("_github_payload", _github_payload)()


@router.delete("/settings/github", dependencies=[Depends(require_local_owner)])
async def reset_github(session: AsyncSession = Depends(get_session)):
    await session.execute(delete(AppSetting).where(AppSetting.key == "github"))
    await session.commit()
    _parent_attr("set_github_token_cache", set_github_token_cache)(None)
    return {"reset": True}


# GitCode project reads use the selected workspace's credential. The personal
# installation continues to support its existing GITCODE_TOKEN fallback.
@router.get("/settings/gitcode")
async def get_gitcode_read_settings(
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    require_pack_capability(ws, "repo_scan")
    row = await session.get(AppSetting, f"gitcode:{ws.id}")
    value = open_setting(f"gitcode:{ws.id}", row.value) if row else {}
    return {"active": bool(value.get("token")), "writes_enabled": False}


@router.put("/settings/gitcode")
async def update_gitcode_read_settings(
    body: GithubUpdate,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    require_pack_capability(ws, "repo_scan")
    token = body.token.strip()
    if not token or len(token) > 2048 or any(not 33 <= ord(ch) <= 126 for ch in token):
        raise HTTPException(422, localized_message("errors.invalid_gitcode_token_format"))
    key = f"gitcode:{ws.id}"
    row = await session.get(AppSetting, key)
    if row is None:
        session.add(AppSetting(key=key, value=seal_setting(key, {"token": token})))
    else:
        open_setting(key, row.value)
        row.value = seal_setting(key, {"token": token})
    await session.commit()
    return {"active": True, "writes_enabled": False}


@router.delete("/settings/gitcode")
async def reset_gitcode_read_settings(
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    require_pack_capability(ws, "repo_scan")
    await session.execute(delete(AppSetting).where(AppSetting.key == f"gitcode:{ws.id}"))
    await session.commit()
    return {"active": False, "writes_enabled": False}


class AsrUpdate(BaseModel):
    provider: str = DEFAULT_ASR_PROVIDER
    base_url: str = DEFAULT_ASR_BASE_URL
    model: str = DEFAULT_ASR_MODEL
    api_key: str | None = None


@router.get("/settings/asr")
async def get_asr_settings(
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    from app.platform.asr import serialize_asr_settings

    return await serialize_asr_settings(session, ws.id)


@router.put("/settings/asr")
async def update_asr_settings(
    body: AsrUpdate,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    from app.platform.asr import AsrError, save_workspace_asr_settings
    from app.platform.runtime.profile import get_profile_defaults

    if ws.is_demo or ws.slug == "demo":
        raise HTTPException(403, {"code": "DEMO_READ_ONLY", "message": "演示工作区仅支持只读浏览。"})
    if not get_profile_defaults().allows_cloud_byok_persistence:
        raise HTTPException(
            status_code=400,
            detail={
                "code": "CLOUD_BYOK_STORAGE_DISABLED",
                "message": "云端不存储个人语音 API Key，请在本机浏览器中保存语音模型配置。",
            },
        )

    try:
        return await save_workspace_asr_settings(
            session,
            ws.id,
            provider=body.provider,
            base_url=body.base_url,
            model=body.model,
            api_key=body.api_key,
        )
    except AsrError as exc:
        raise HTTPException(exc.status_code, {"code": exc.code, "message": exc.message}) from exc


@router.delete("/settings/asr")
async def reset_asr_settings(
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    if ws.is_demo or ws.slug == "demo":
        raise HTTPException(403, {"code": "DEMO_READ_ONLY", "message": "演示工作区仅支持只读浏览。"})
    from app.platform.asr import reset_workspace_asr_settings

    return await reset_workspace_asr_settings(session, ws.id)


@router.post("/settings/asr/test")
async def test_asr_settings(
    body: AsrUpdate | None = Body(default=None),
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    if ws.is_demo or ws.slug == "demo":
        raise HTTPException(403, {"code": "DEMO_READ_ONLY", "message": "演示工作区不支持外部语音测试。"})
    from app.platform.asr import AsrError, resolve_asr_config, resolve_reused_asr_key, test_asr_connection

    cfg = await resolve_asr_config(session, ws.id)
    try:
        if body is not None:
            fields = body.model_fields_set
            next_provider = body.provider if ("provider" in fields and body.provider) else str(cfg.get("provider") or "")
            next_url = body.base_url if ("base_url" in fields and body.base_url) else str(cfg.get("base_url") or "")
            eff_key = resolve_reused_asr_key(cfg, provider=next_provider, base_url=next_url, supplied_key=body.api_key)
            cfg = {
                **cfg,
                "provider": next_provider,
                "base_url": next_url,
                "model": body.model if ("model" in fields and body.model) else cfg.get("model"),
                "api_key": eff_key,
            }
        return await test_asr_connection(cfg)
    except AsrError as exc:
        raise HTTPException(exc.status_code, {"code": exc.code, "message": exc.message}) from exc


class TtsUpdate(BaseModel):
    provider: str = "minimax"
    base_url: str = "https://api.minimaxi.com/v1/t2a_v2"
    model: str = "speech-2.8-turbo"
    voice: str = "male-qn-jingying"
    voice_secondary: str = "female-shaonv"
    instructions: str = ""
    api_key: str | None = None
    sample_text: str | None = None


@router.get("/settings/tts")
async def get_tts_settings(
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    from app.platform.tts import serialize_tts_settings

    return await serialize_tts_settings(session, ws.id)


@router.put("/settings/tts")
async def update_tts_settings(
    body: TtsUpdate,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    from app.platform.runtime.profile import get_profile_defaults

    if ws.is_demo or ws.slug == "demo":
        raise HTTPException(403, {"code": "DEMO_READ_ONLY", "message": "演示工作区仅支持只读浏览。"})
    if not get_profile_defaults().allows_cloud_byok_persistence:
        raise HTTPException(
            status_code=400,
            detail={
                "code": "CLOUD_BYOK_STORAGE_DISABLED",
                "message": "云端不存储个人语音 API Key，请在本机浏览器中保存语音模型配置。",
            },
        )
    from app.platform.tts import TtsError, save_workspace_tts_settings

    try:
        return await save_workspace_tts_settings(
            session,
            ws.id,
            provider=body.provider,
            base_url=body.base_url,
            model=body.model,
            voice=body.voice,
            voice_secondary=body.voice_secondary,
            instructions=body.instructions,
            api_key=body.api_key,
        )
    except TtsError as exc:
        raise HTTPException(exc.status_code, {"code": exc.code, "message": exc.message}) from exc


@router.delete("/settings/tts")
async def reset_tts_settings(
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    if ws.is_demo or ws.slug == "demo":
        raise HTTPException(403, {"code": "DEMO_READ_ONLY", "message": "演示工作区仅支持只读浏览。"})
    from app.platform.tts import reset_workspace_tts_settings

    return await reset_workspace_tts_settings(session, ws.id)


@router.post("/settings/tts/test")
async def test_tts_settings(
    body: TtsUpdate | None = Body(default=None),
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    if ws.is_demo or ws.slug == "demo":
        raise HTTPException(403, {"code": "DEMO_READ_ONLY", "message": "演示工作区不支持试听或外部调用。"})
    from app.platform.tts import TtsError, resolve_reused_tts_key, resolve_workspace_tts_config, test_tts_connection

    cfg = await resolve_workspace_tts_config(session, ws.id)
    sample_text = "你好，这是 InterviewBuddy 真人播客音色试听，祝你面试顺利。"
    voice_override: str | None = None
    try:
        if body is not None:
            fields = body.model_fields_set
            next_provider = body.provider if ("provider" in fields and body.provider) else str(cfg.get("provider") or "")
            next_url = body.base_url if ("base_url" in fields and body.base_url) else str(cfg.get("base_url") or "")
            eff_key = resolve_reused_tts_key(cfg, provider=next_provider, base_url=next_url, supplied_key=body.api_key)
            cfg = {
                **cfg,
                "provider": next_provider,
                "base_url": next_url,
                "model": body.model if ("model" in fields and body.model) else cfg.get("model"),
                "voice": body.voice if ("voice" in fields and body.voice) else cfg.get("voice"),
                "voice_secondary": (
                    body.voice_secondary if ("voice_secondary" in fields and body.voice_secondary) else cfg.get("voice_secondary")
                ),
                "instructions": body.instructions if "instructions" in fields else cfg.get("instructions", ""),
                "api_key": eff_key,
            }
            if body.sample_text and body.sample_text.strip():
                sample_text = body.sample_text.strip()[:120]
            if "voice" in fields and body.voice and body.voice.strip():
                voice_override = body.voice.strip()
        return await test_tts_connection(cfg, sample_text=sample_text, voice=voice_override)
    except TtsError as exc:
        raise HTTPException(exc.status_code, {"code": exc.code, "message": exc.message}) from exc
