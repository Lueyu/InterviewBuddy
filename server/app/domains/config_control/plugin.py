"""Declarative Tier-A CapabilityPlugin registration for Config Control (`CONFIG_CONTROL_PLUGIN`)."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.harness.contracts import CapabilityPlugin, ResourceKind, SettingSpec
from app.ai.llm.model_registry import get_llm_registry, mask_llm_registry_for_api
from app.domains.config_control.cloud_source_policy import (
    get_cloud_source_transfer_setting_op,
    set_cloud_source_transfer_setting_op,
)
from app.domains.config_control.github_access import get_github_connection_status
from app.domains.config_control.llm_runtime import (
    budget_state,
    get_llm_runtime_config,
    update_llm_runtime_config,
)
from app.domains.config_control.receipts import setting_receipt
from app.domains.config_control.web_search_policy import (
    get_web_search_enabled_setting_op,
    set_web_search_enabled_setting_op,
)
from app.models import AuthAccount, User, Workspace, WorkspaceMember
from app.platform.asr import serialize_asr_settings


class WorkspaceItemModel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    slug: str
    name: str
    target_role: str
    target_level: str
    is_demo: bool = False


class WorkspaceDeleteArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    workspace_id: int | None = Field(default=None, gt=0)
    slug: str | None = Field(default=None, max_length=64)
    confirm_slug: str | None = Field(default=None, max_length=64)


def _ws_id(ctx: Any) -> int:
    return int(ctx.workspace_id)


async def _require_ws(session: AsyncSession, ctx: Any) -> Workspace:
    ws = await session.scalar(select(Workspace).where(Workspace.id == _ws_id(ctx)).with_for_update().execution_options(populate_existing=True))
    if ws is None:
        raise ValueError("工作区不存在。")
    return ws


async def get_output_budget_preset(session: AsyncSession, ctx: Any) -> str | None:
    ws = await session.get(Workspace, _ws_id(ctx))
    return budget_state(get_llm_runtime_config(ws))["output_budget_preset"]


async def set_output_budget_preset(session: AsyncSession, ctx: Any, value: Any) -> dict[str, Any]:
    ws = await _require_ws(session, ctx)
    # None can only come from a receipt restoring the previous inherited limit.
    preset = None if value is None else str(value).strip().lower()
    before, after = await update_llm_runtime_config(
        session, ws, output_budget_preset=preset, inherit_budget=preset is None,
    )
    old, new = budget_state(before), budget_state(after)
    return {
        "ok": True,
        "undo_state": {"before": old, "after": new},
        "before": old["output_budget_preset"],
        "after": new["output_budget_preset"],
        "value": new["output_budget_preset"],
        "summary": setting_receipt("llm_runtime.output_budget_preset", preset),
        "client_effects": [{"type": "refresh_context"}],
    }


async def get_thinking_mode(session: AsyncSession, ctx: Any) -> str:
    ws = await session.get(Workspace, _ws_id(ctx))
    return str(get_llm_runtime_config(ws).get("thinking_mode") or "auto")


async def set_thinking_mode(session: AsyncSession, ctx: Any, value: Any) -> dict[str, Any]:
    ws = await _require_ws(session, ctx)
    raw = "auto" if value is None else str(value).strip().lower()
    norm = {"on": "enabled", "off": "disabled"}.get(raw, raw)
    if norm not in ("auto", "enabled", "disabled"):
        raise ValueError("请选择自动、开启或关闭。")
    before, after = await update_llm_runtime_config(session, ws, thinking_mode=norm, scope="workspace")
    return {
        "ok": True,
        "before": before.get("thinking_mode"),
        "after": after.get("thinking_mode"),
        "value": after.get("thinking_mode"),
        "summary": setting_receipt("llm_runtime.thinking_mode", norm),
        "client_effects": [{"type": "refresh_context"}],
    }


async def get_max_output_tokens(session: AsyncSession, ctx: Any) -> int | None:
    ws = await session.get(Workspace, _ws_id(ctx))
    return get_llm_runtime_config(ws).get("max_output_tokens")


async def set_max_output_tokens(session: AsyncSession, ctx: Any, value: Any) -> dict[str, Any]:
    ws = await _require_ws(session, ctx)
    tok = None if value is None else int(value)
    clear_custom = tok is None and get_llm_runtime_config(ws)["max_output_tokens"] is not None
    before, after = await update_llm_runtime_config(
        session, ws, max_output_tokens=tok, inherit_budget=clear_custom,
    )
    return {
        "ok": True,
        "before": before["max_output_tokens"],
        "after": after["max_output_tokens"],
        "value": after["max_output_tokens"],
        "undo_state": {"before": budget_state(before), "after": budget_state(after)},
        "summary": setting_receipt("llm_runtime.max_output_tokens", tok),
        "client_effects": [{"type": "refresh_context"}],
    }


async def get_llm_provider_secret_status(session: AsyncSession, ctx: Any) -> dict[str, Any]:
    is_owner = bool(getattr(ctx, "is_owner", False))
    reg = await get_llm_registry(workspace_id=None if is_owner else _ws_id(ctx), session=session)
    masked = mask_llm_registry_for_api(reg)
    return {
        "configured": any(bool(p.get("has_key")) for p in masked.get("providers") or []),
        "default_model_id": masked.get("default_model_id"),
        "providers": [{"id": p.get("id"), "has_key": bool(p.get("has_key")), "key_hint": p.get("key_hint")} for p in masked.get("providers") or []],
    }


async def get_asr_provider_secret_status(session: AsyncSession, ctx: Any) -> dict[str, Any]:
    cfg = await serialize_asr_settings(session, _ws_id(ctx))
    return {"configured": bool(cfg.get("configured")), "provider": cfg.get("provider"), "model": cfg.get("model")}


async def get_github_pat_secret_status(session: AsyncSession, ctx: Any) -> dict[str, Any]:
    return await get_github_connection_status(
        session,
        workspace_id=_ws_id(ctx),
        account_id=getattr(ctx, "account_id", None),
        is_owner=bool(getattr(ctx, "is_owner", False)),
    )


async def get_ui_theme(session: AsyncSession, ctx: Any) -> str:
    ws = await session.get(Workspace, _ws_id(ctx))
    ui = ((ws.preferences or {}).get("ui") if ws is not None and isinstance(ws.preferences, dict) else None) or {}
    val = str(ui.get("theme") or "system").strip().lower()
    return val if val in ("light", "dark", "system") else "system"


async def set_ui_theme(session: AsyncSession, ctx: Any, value: Any) -> dict[str, Any]:
    ws = await _require_ws(session, ctx)
    prev = await get_ui_theme(session, ctx)
    norm = "system" if value is None else str(value).strip().lower()
    if norm not in ("light", "dark", "system"):
        raise ValueError("请选择浅色、深色或跟随系统。")
    prefs = dict(ws.preferences or {})
    ui = dict(prefs.get("ui") or {})
    ui["theme"] = norm
    prefs["ui"] = ui
    ws.preferences = prefs
    await session.flush()
    return {
        "ok": True,
        "before": prev,
        "after": norm,
        "value": norm,
        "summary": setting_receipt("ui.theme", norm),
        "client_effects": [{"type": "set_theme", "value": norm}],
    }


async def get_ui_locale(session: AsyncSession, ctx: Any) -> str:
    ws = await session.get(Workspace, _ws_id(ctx))
    ui = ((ws.preferences or {}).get("ui") if ws is not None and isinstance(ws.preferences, dict) else None) or {}
    val = str(ui.get("locale") or "zh-CN").strip()
    return "en" if val in ("en", "en-US") else "zh-CN"


async def set_ui_locale(session: AsyncSession, ctx: Any, value: Any) -> dict[str, Any]:
    ws = await _require_ws(session, ctx)
    prev = await get_ui_locale(session, ctx)
    raw = "zh-CN" if value is None else str(value).strip()
    if raw not in ("zh-CN", "en", "en-US"):
        raise ValueError("请选择中文或英文。")
    norm = "en" if raw in ("en", "en-US") else "zh-CN"
    prefs = dict(ws.preferences or {})
    ui = dict(prefs.get("ui") or {})
    ui["locale"] = norm
    prefs["ui"] = ui
    ws.preferences = prefs
    await session.flush()
    return {
        "ok": True,
        "before": prev,
        "after": norm,
        "value": norm,
        "summary": setting_receipt("ui.locale", norm),
        "client_effects": [{"type": "set_locale", "value": norm}],
    }


async def get_ui_sound(session: AsyncSession, ctx: Any) -> bool:
    ws = await session.get(Workspace, _ws_id(ctx))
    ui = ((ws.preferences or {}).get("ui") if ws is not None and isinstance(ws.preferences, dict) else None) or {}
    val = ui.get("sound")
    return True if val is None else bool(val)


async def set_ui_sound(session: AsyncSession, ctx: Any, value: Any) -> dict[str, Any]:
    ws = await _require_ws(session, ctx)
    prev = await get_ui_sound(session, ctx)
    norm = True if value is None else bool(value)
    prefs = dict(ws.preferences or {})
    ui = dict(prefs.get("ui") or {})
    ui["sound"] = norm
    prefs["ui"] = ui
    ws.preferences = prefs
    await session.flush()
    return {
        "ok": True,
        "before": prev,
        "after": norm,
        "value": norm,
        "summary": setting_receipt("ui.sound", norm),
        "client_effects": [{"type": "set_tactile_sound", "value": norm, "enabled": norm}],
    }


async def _find_account_and_user(session: AsyncSession, ctx: Any, ws: Workspace) -> tuple[AuthAccount | None, User | None]:
    acct: AuthAccount | None = None
    aid = getattr(ctx, "account_id", None)
    if aid is not None:
        acct = await session.get(AuthAccount, int(aid))
    if acct is None and ws.owner_account_id is not None:
        acct = await session.get(AuthAccount, ws.owner_account_id)
    if acct is None:
        acct = await session.scalar(select(AuthAccount).where(AuthAccount.workspace_id == ws.id).limit(1))
    user: User | None = None
    if acct is not None:
        user = await session.get(User, acct.user_id)
    if user is None:
        user = await session.scalar(
            select(User).join(WorkspaceMember, WorkspaceMember.user_id == User.id).where(WorkspaceMember.workspace_id == ws.id).limit(1)
        )
    return acct, user


async def get_account_display_name(session: AsyncSession, ctx: Any) -> str:
    ws = await session.get(Workspace, _ws_id(ctx))
    if ws is None:
        return ""
    acct, user = await _find_account_and_user(session, ctx, ws)
    return (user.display_name if user else None) or (acct.display_name if acct else "") or ""


async def set_account_display_name(session: AsyncSession, ctx: Any, value: Any) -> dict[str, Any]:
    ws = await _require_ws(session, ctx)
    acct, user = await _find_account_and_user(session, ctx, ws)
    if user is None and acct is None:
        raise ValueError("当前工作区未绑定账号或用户记录。")
    prev = (user.display_name if user else None) or (acct.display_name if acct else "")
    clean = str(value or "").strip()[:120]
    if not clean:
        raise ValueError("display_name 不能为空。")
    if user is not None:
        user.display_name = clean
    if acct is not None:
        acct.display_name = clean
    await session.flush()
    return {
        "ok": True,
        "before": prev,
        "after": clean,
        "value": clean,
        "summary": f"已将个人显示昵称修改为 {clean}",
        "client_effects": [{"type": "refresh_context"}],
    }


async def get_workspace_name(session: AsyncSession, ctx: Any) -> str:
    ws = await session.get(Workspace, _ws_id(ctx))
    return ws.name if ws else ""


async def set_workspace_name(session: AsyncSession, ctx: Any, value: Any) -> dict[str, Any]:
    ws = await _require_ws(session, ctx)
    prev = ws.name
    clean = str(value or "").strip()[:120]
    if not clean:
        raise ValueError("工作区名称不能为空。")
    ws.name = clean
    await session.flush()
    return {
        "ok": True,
        "before": prev,
        "after": clean,
        "value": clean,
        "summary": f"已将工作区名称修改为 {clean}",
        "client_effects": [{"type": "refresh_context"}],
    }


def _ws_view(ws: Workspace) -> dict[str, Any]:
    return {"id": ws.id, "slug": ws.slug, "name": ws.name, "target_role": ws.target_role, "target_level": ws.target_level, "is_demo": ws.is_demo}


async def list_workspaces_res(session: AsyncSession, ctx: Any, filters: dict[str, Any] | None = None, **_kw: Any) -> list[dict[str, Any]]:
    del filters
    ws = await session.get(Workspace, _ws_id(ctx))
    return [_ws_view(ws)] if ws is not None else []


async def get_workspace_res(session: AsyncSession, ctx: Any, resource_id: Any) -> dict[str, Any] | None:
    ws = await session.get(Workspace, _ws_id(ctx))
    if ws is None:
        return None
    if str(resource_id) in (str(ws.id), ws.slug):
        return _ws_view(ws)
    return None


async def delete_workspace_op(session: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
    del session, ctx, params
    raise ValueError("已取消多工作空间功能：每个账号仅保留单一专属数据空间，不支持删除空间。")


def _workspace_delete_confirm_phrase(params: Any) -> str:
    p = params if isinstance(params, dict) else {}
    raw_slug, raw_confirm = p.get("slug"), p.get("confirm_slug")
    if (raw_slug is not None and not str(raw_slug).strip()) or (raw_confirm is not None and not str(raw_confirm).strip()):
        return ""
    s1, s2 = str(raw_slug or "").strip(), str(raw_confirm or "").strip()
    if s1 and s2 and s1 != s2:
        return ""
    if s1 or s2:
        return s1 or s2
    wid = p.get("workspace_id")
    return f"DELETE workspace {wid}" if wid else "DELETE WORKSPACE"


CONFIG_CONTROL_PLUGIN = CapabilityPlugin(
    id="config_control",
    description="LLM runtime tuning, encrypted secret forms, UI theme/locale/sound, account & workspace lifecycle.",
    settings=(
        SettingSpec(
            path="llm_runtime.output_budget_preset",
            scope="workspace",
            value_model=Literal["concise", "standard", "detailed"],
            description=(
                "工作区输出篇幅档位 / Token上限档位（output budget：concise=4096 / standard=12288 / detailed=24576）。"
                "仅当用户明确要求修改工作区输出 Token 上限配置时使用；日常口语要求「说简单点/通俗点/详细点」"
                "应直接体现在回答风格中，切勿调用此项。读取时 null 表示沿用服务默认值，custom 表示自定义。"
                "精确上限请读写 llm_runtime.max_output_tokens。"
            ),
            risk="T1",
            getter=get_output_budget_preset,
            setter=set_output_budget_preset,
            ui_navigate="/settings?tab=models",
            synonyms=("输出篇幅档位", "Token上限档位", "output budget"),
        ),
        SettingSpec(
            path="llm_runtime.thinking_mode",
            scope="workspace",
            value_model=Literal["auto", "on", "off", "enabled", "disabled"],
            description="深度思考与推理模式开关（别名：深度思考、推理模式、thinking mode），支持 auto / on / off。",
            risk="T1",
            getter=get_thinking_mode,
            setter=set_thinking_mode,
            ui_navigate="/settings?tab=models",
            synonyms=("深度思考", "推理模式", "thinking mode"),
        ),
        SettingSpec(
            path="llm_runtime.max_output_tokens",
            scope="workspace",
            value_model=int | None,
            description=(
                "单轮输出上限（最大输出Token，max tokens），整数 512..32000 且不超过服务限制，null 清除自定义值。"
                "设置具体数值会替换 llm_runtime.output_budget_preset 的篇幅偏好。"
            ),
            risk="T1",
            getter=get_max_output_tokens,
            setter=set_max_output_tokens,
            ui_navigate="/settings?tab=models",
            synonyms=("最大输出Token", "Token上限", "max tokens", "max_tokens"),
        ),
        SettingSpec(
            path="llm.provider_secret",
            scope="workspace",
            value_model=str,
            description="大模型服务商 API Key 密钥配置（别名：模型密钥、API Key、大模型配置），仅安全表单写入。",
            risk="T1",
            getter=get_llm_provider_secret_status,
            setter=None,
            secret=True,
            secret_field="llm_api_key",
            ui_navigate="/settings?tab=models&focus=llm",
            synonyms=("模型密钥", "API Key", "大模型配置"),
        ),
        SettingSpec(
            path="asr.provider_secret",
            scope="workspace",
            value_model=str,
            description="云端语音转写 ASR 密钥与服务商配置（别名：语音转写密钥、ASR配置、语音识别），仅安全表单写入。",
            risk="T1",
            getter=get_asr_provider_secret_status,
            setter=None,
            secret=True,
            secret_field="asr_credentials",
            ui_navigate="/settings?tab=models&focus=asr",
            synonyms=("语音转写密钥", "ASR配置", "语音识别"),
        ),
        SettingSpec(
            path="github.pat_secret",
            scope="workspace",
            value_model=str,
            description="GitHub Personal Access Token 仓库授权密钥（别名：GitHub令牌、GitHub Token、仓库授权），仅安全表单写入。",
            risk="T1",
            getter=get_github_pat_secret_status,
            setter=None,
            secret=True,
            secret_field="github_pat",
            required_pack_capability="repo_scan",
            ui_navigate="/settings?tab=account",
            synonyms=("GitHub令牌", "GitHub Token", "仓库授权"),
        ),
        SettingSpec(
            path="ui.theme",
            scope="workspace",
            value_model=Literal["light", "dark", "system"],
            description="界面显示主题模式（别名：暗黑模式、深色模式、浅色模式、theme），支持 light / dark / system。",
            risk="T1",
            getter=get_ui_theme,
            setter=set_ui_theme,
            client_effect="set_theme",
            ui_navigate="/settings?tab=appearance",
            synonyms=("主题模式", "暗黑模式", "深色模式", "浅色模式", "theme"),
        ),
        SettingSpec(
            path="ui.locale",
            scope="workspace",
            value_model=Literal["zh-CN", "en", "en-US"],
            description="界面语言设置（别名：界面语言、中英文切换、language、locale），支持 zh-CN 与 en-US。",
            risk="T1",
            getter=get_ui_locale,
            setter=set_ui_locale,
            client_effect="set_locale",
            ui_navigate="/settings?tab=appearance",
            synonyms=("界面语言", "中英文切换", "language", "locale"),
        ),
        SettingSpec(
            path="ui.sound",
            scope="workspace",
            value_model=bool,
            description="按键反馈声音与触感音效开关（别名：按键反馈声音、按键音、打开声音、关闭音效、sound），收到开启/关闭音效诉求直接修改为 true/false。",
            risk="T1",
            getter=get_ui_sound,
            setter=set_ui_sound,
            client_effect="set_tactile_sound",
            ui_navigate="/settings?tab=appearance",
            synonyms=("按键反馈声音", "触感音效", "提示音", "按键声音", "sound"),
        ),
        SettingSpec(
            path="account.display_name",
            scope="account",
            value_model=str,
            description="账号个人显示昵称（别名：个人昵称、显示名称、display name），同步更新 User 与 AuthAccount；账号/密码修改页面位于 /settings?tab=account。",
            risk="T1",
            getter=get_account_display_name,
            setter=set_account_display_name,
            ui_navigate="/settings?tab=account",
            synonyms=("个人昵称", "显示名称", "display name", "账号密码入口"),
        ),
        SettingSpec(
            path="workspace.name",
            scope="workspace",
            value_model=str,
            description="当前工作区显示名称（别名：工作区名称、空间名字、workspace name）。",
            risk="T1",
            getter=get_workspace_name,
            setter=set_workspace_name,
            ui_navigate="/settings?tab=account",
            synonyms=("工作区名称", "空间名字", "workspace name"),
        ),
        SettingSpec(
            path="edge.allow_cloud_source_transfer",
            scope="workspace",
            value_model=bool,
            description=(
                "允许云端读本地源码（别名：源码上云、本机源码联动、cloud source transfer），"
                "授权后云端会话可通过本机在线 CLI 按需读取已授权源码切片（仅内存推理不落云端库，强制保留本机密钥黑名单与目录白名单）。"
            ),
            risk="T2",
            getter=get_cloud_source_transfer_setting_op,
            setter=set_cloud_source_transfer_setting_op,
            required_pack_capability="repo_scan",
            ui_navigate="/settings?tab=devices",
            synonyms=("源码上云", "本机源码联动", "允许云端读本地源码", "cloud source transfer"),
        ),
        SettingSpec(
            path="web_search.enabled",
            scope="workspace",
            value_model=bool,
            description=(
                "外部联网搜索开关（别名：联网搜索、网页搜索、外部文档搜索、打开联网、关闭联网、web search），"
                "控制对话教练是否允许按需调用外部联网搜索；立即对当前与新对话生效。"
            ),
            risk="T1",
            getter=get_web_search_enabled_setting_op,
            setter=set_web_search_enabled_setting_op,
            ui_navigate="/settings?tab=agent&focus=web_search",
            synonyms=("联网搜索", "外部搜索", "网页搜索", "打开联网", "关闭联网", "web search", "internet search"),
        ),
    ),
    resources=(
        ResourceKind(
            kind="workspace",
            description="查询当前账号专属空间的基本资料（单账号单空间，不支持新建或删除）。",
            item_model=WorkspaceItemModel,
            list_handler=list_workspaces_res,
            get_handler=get_workspace_res,
            ops={},
        ),
    ),
)
