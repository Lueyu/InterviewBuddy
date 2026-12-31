"""In-memory workspace sparse Pack Overlay cache, DB hydration, and human diff builder (domains layer)."""
from __future__ import annotations

import json
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.harness.contracts import PackContract
from app.ai.harness.registry import get_harness_registry
from app.ai.packs.overlay import (
    PACK_OVERLAY_EXPECTED_SCHEMA,
    PackOverlayPatch,
    assess_overlay_relaxation,
    build_mid_session_overlay_directive,
    is_overlay_empty,
    resolve_effective_loaded_pack,
    summarize_pack_overlay,
    validate_pack_overlay,
)
from app.ai.packs.resolver import resolve_pack_id_for_workspace
from app.ai.packs.schema import LoadedPack
from app.domains.authoring.validators import AuthoringValidationError
from app.models import Workspace
from app.platform.runtime.product_boundary import require_new_pack
from app.platform.workspace.authored_store import AuthoredDoc, get_authored_store

# Cache: (workspace_id, pack_id) -> (PackOverlayPatch, version, content_sha256)
_WS_PACK_OVERLAY_PATCHES: dict[tuple[int, str], tuple[PackOverlayPatch, int, str]] = {}


_HUMAN_LABELS_ZH: dict[str, str] = {
    "system_prompt": "面试官流派与风格", "system_prompt_append_zh": "中文面试官流派指令",
    "system_prompt_append_en": "英文面试官流派指令", "tools_disable": "工具权限裁剪",
    "workflows_disable": "工作流开关", "ui_capabilities": "界面能力开关",
    "ui_capabilities_patch": "界面能力开关", "tracks": "子轨与目标职级",
    "tracks_patch": "子轨与目标职级", "competencies": "能力域权重与目标分",
    "competencies_patch": "能力域权重与目标分", "rubrics": "评分标尺 Rubric",
    "rubrics_patch": "评分标尺 Rubric", "mastery_rubric": "精讲过关门槛",
    "mastery_rubric_patch": "精讲过关门槛", "grill_trees": "追问树扩展",
    "grill_trees_patch": "追问树扩展", "voice_mock": "语音模拟面蓝图",
    "voice_mock_blueprint_patch": "语音模拟面蓝图", "delivery_habits": "表达盯防习惯",
    "delivery_habits_patch": "表达盯防习惯", "asr_hotwords": "ASR 专业热词",
    "asr_hotwords_patch": "ASR 专业热词", "project_dimensions": "项目档案维度",
    "project_dimensions_override": "项目档案维度", "starter_bank": "种子题库调整",
    "starter_bank_additions": "种子题补充", "starter_bank_disable": "种子题停用",
    "curriculum_templates": "精讲卡片模板",
}


def human_overlay_label_zh(key: str) -> str:
    return _HUMAN_LABELS_ZH.get(str(key or "").strip(), "自定义配置项")


def evict_missing_workspace_overlays(workspace_id: int, present_pack_ids: set[str]) -> None:
    ws_id = int(workspace_id)
    for k in [k for k in _WS_PACK_OVERLAY_PATCHES if k[0] == ws_id and k[1] not in present_pack_ids]:
        _WS_PACK_OVERLAY_PATCHES.pop(k, None)


def clear_pack_overlay_cache() -> None:
    _WS_PACK_OVERLAY_PATCHES.clear()


def overlay_doc_path(pack_id: str) -> str:
    return f"packs/{pack_id}/overlay.json"


def set_cached_workspace_pack_overlay(
    workspace_id: int,
    pack_id: str,
    overlay: PackOverlayPatch | None,
    *,
    version: int = 0,
    content_sha256: str = "",
) -> None:
    key = (int(workspace_id), str(pack_id).strip())
    if overlay is None or is_overlay_empty(overlay):
        _WS_PACK_OVERLAY_PATCHES.pop(key, None)
    else:
        _WS_PACK_OVERLAY_PATCHES[key] = (overlay, int(version), str(content_sha256 or ""))


def get_cached_workspace_pack_overlay(workspace_id: int, pack_id: str) -> tuple[PackOverlayPatch, int] | None:
    hit = _WS_PACK_OVERLAY_PATCHES.get((int(workspace_id), str(pack_id).strip()))
    return (hit[0], hit[1]) if hit is not None else None


def get_official_base_pack(pack_id: str) -> LoadedPack | None:
    reg = get_harness_registry().packs
    if not reg.all() and not getattr(reg, "explicitly_cleared", False):
        try:
            reg.load_default_packs()
        except Exception:
            pass
    return reg.get_loaded(pack_id)


def hydrate_overlay_doc_into_cache(workspace_id: int, doc: AuthoredDoc) -> None:
    """Parse and cache one `packs/<pack_id>/overlay.json` document into memory (fail-safe)."""
    parts = doc.path.split("/")
    if len(parts) != 3 or parts[0] != "packs" or parts[2] != "overlay.json":
        return
    pid = parts[1]
    base = get_official_base_pack(pid)
    if base is None:
        return
    try:
        raw = json.loads(doc.content)
        if not isinstance(raw, dict):
            set_cached_workspace_pack_overlay(workspace_id, pid, None)
            return
        overlay = validate_pack_overlay(base, raw)
        set_cached_workspace_pack_overlay(
            workspace_id, pid, overlay, version=doc.version, content_sha256=doc.content_sha256,
        )
    except Exception:
        set_cached_workspace_pack_overlay(workspace_id, pid, None)
        return


def resolve_workspace_pack_overlay_contract(workspace_id: int, pack_id: str | None) -> PackContract | None:
    if not pack_id:
        return None
    clean = str(pack_id).strip()
    if (int(workspace_id), clean) not in _WS_PACK_OVERLAY_PATCHES:
        return None
    eff = resolve_effective_loaded_pack(clean, workspace_id=int(workspace_id))
    return eff.contract if eff is not None else None


async def resolve_bound_base_pack(
    session: AsyncSession,
    workspace_id: int,
    requested_pack_id: str | None = None,
) -> tuple[Workspace | None, LoadedPack]:
    ws = await session.get(Workspace, int(workspace_id))
    bound_pack_id = resolve_pack_id_for_workspace(ws) if ws is not None else (requested_pack_id or "ai-engineering")
    clean_req = str(requested_pack_id or "").strip()
    target_id = bound_pack_id if clean_req in ("", "active", "current", "default") else clean_req
    if ws is not None and target_id != bound_pack_id:
        raise AuthoringValidationError(
            "PACK_BINDING_LOCKED",
            f"当前工作区已绑定官方职业包 {bound_pack_id!r}，/pack Overlay 仅可定制已绑定包，不可跨方向写入 {target_id!r}。",
            expected_schema={"pack_id": bound_pack_id},
            suggestions=[f"请将 pack_id 设为 {bound_pack_id!r} 或省略（默认使用当前绑定包）。"],
        )
    require_new_pack(target_id)
    base = get_official_base_pack(target_id)
    if base is None:
        raise AuthoringValidationError(
            "PACK_NOT_FOUND",
            f"未找到官方职业包 {target_id!r}。",
            expected_schema=PACK_OVERLAY_EXPECTED_SCHEMA,
            suggestions=["请确认工作区绑定的是受支持的官方职业包（ai-engineering 或 management-consulting）。"],
        )
    return ws, base


def serialize_overlay_json(overlay: PackOverlayPatch) -> str:
    raw = overlay.model_dump(mode="json", exclude_defaults=True)
    raw["schema_version"] = 1
    raw["base_pack_id"] = overlay.base_pack_id
    if overlay.updated_note.strip():
        raw["updated_note"] = overlay.updated_note.strip()
    return json.dumps(raw, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def parse_existing_overlay(base: LoadedPack, doc: AuthoredDoc | None) -> PackOverlayPatch | None:
    if doc is None or not (doc.content or "").strip():
        return None
    try:
        parsed = json.loads(doc.content)
        if isinstance(parsed, dict):
            return validate_pack_overlay(base, parsed)
    except Exception:
        return None
    return None


def build_overlay_human_diff(
    base: LoadedPack,
    before_ov: PackOverlayPatch | None,
    after_ov: PackOverlayPatch | None,
    *,
    path: str,
    op_name: str,
) -> list[dict[str, str]]:
    before_badges = {b["key"]: b["label_zh"] for b in summarize_pack_overlay(base, before_ov)}
    after_badges = {b["key"]: b["label_zh"] for b in summarize_pack_overlay(base, after_ov)}
    fields: list[dict[str, str]] = [
        {"label": "目标职业包", "before": base.manifest.name_zh, "after": f"{base.manifest.name_zh} ({path})"},
    ]
    for key in list(dict.fromkeys([*before_badges.keys(), *after_badges.keys()])):
        if key == "custom_relaxed_rubric":
            continue
        b_txt = before_badges.get(key, "官方默认")
        a_txt = after_badges.get(key, "恢复官方默认")
        if b_txt != a_txt:
            fields.append({"label": f"定制项 · {human_overlay_label_zh(key)}", "before": b_txt, "after": a_txt})
    relaxed, reasons = assess_overlay_relaxation(base, after_ov)
    if relaxed:
        fields.append({
            "label": "⚠️ L1 护栏提示（自定义宽松口径）",
            "before": "官方严苛口径",
            "after": "；".join(reasons) + "（将在战力报告与过关评估中标注「自定义宽松口径」）",
        })
    if op_name == "reset" and len(fields) == 1:
        fields.append({"label": "恢复范围", "before": "当前自定义补丁", "after": "官方默认配置"})
    return fields


async def sync_and_diff_live_pack_overlay(
    session: AsyncSession,
    workspace_id: int,
    pack_id: str,
    sess_ctx: dict[str, Any],
) -> tuple[str | None, str | None]:
    """Sync live DB overlay into cache and return `(sha_to_pin, mid_session_notice)` without breaking KV-Cache."""
    base = get_official_base_pack(pack_id)
    if base is None:
        return None, None
    doc = await get_authored_store(session).get(int(workspace_id), overlay_doc_path(base.manifest.id))
    ov = parse_existing_overlay(base, doc)
    live_sha = doc.content_sha256 if (ov is not None and doc is not None) else ""
    live_ver = doc.version if (ov is not None and doc is not None) else 0
    set_cached_workspace_pack_overlay(int(workspace_id), base.manifest.id, ov, version=live_ver, content_sha256=live_sha)
    if "pinned_pack_overlay_sha" not in sess_ctx:
        return live_sha, None
    if str(sess_ctx.get("pinned_pack_overlay_sha") or "") != live_sha:
        return None, build_mid_session_overlay_directive(base, ov, live_ver)
    return None, None


__all__ = [
    "build_overlay_human_diff", "clear_pack_overlay_cache", "evict_missing_workspace_overlays",
    "get_cached_workspace_pack_overlay", "get_official_base_pack", "human_overlay_label_zh",
    "hydrate_overlay_doc_into_cache", "overlay_doc_path", "parse_existing_overlay",
    "resolve_bound_base_pack", "resolve_workspace_pack_overlay_contract", "serialize_overlay_json",
    "set_cached_workspace_pack_overlay", "sync_and_diff_live_pack_overlay",
]
