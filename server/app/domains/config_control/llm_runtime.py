"""Workspace & session-scoped lightweight LLM runtime parameters (thinking mode & output token budget)."""
from __future__ import annotations

from typing import Any

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models import StudySession, Workspace

VALID_THINKING_MODES: frozenset[str] = frozenset({"auto", "enabled", "disabled"})
OUTPUT_BUDGET_PRESETS: dict[str, int] = {
    "concise": 4096,
    "standard": 24576,
    "detailed": 32000,
}
MIN_OUTPUT_TOKENS = 512
MAX_RUNTIME_OUTPUT_TOKENS = 32000


def _server_hard_cap(server_budget: int | None = None) -> int:
    raw = get_settings().study_output_budget if server_budget is None else server_budget
    return max(0, min(int(raw), MAX_RUNTIME_OUTPUT_TOKENS))


def _normalize_runtime_dict(raw: Any, *, server_budget: int | None = None) -> dict[str, Any]:
    cap = _server_hard_cap(server_budget)
    data = raw if isinstance(raw, dict) else {}
    thinking = str(data.get("thinking_mode") or "auto").strip().lower()
    if thinking not in VALID_THINKING_MODES:
        thinking = "auto"
    preset = str(data.get("output_budget_preset") or "").strip().lower()
    explicit = data.get("max_output_tokens")
    if type(explicit) is int and explicit >= MIN_OUTPUT_TOKENS:
        preset = "custom"
        effective_tokens = min(explicit, cap)
    else:
        explicit = None
        effective_tokens = min(OUTPUT_BUDGET_PRESETS.get(preset, cap), cap)
        if preset not in OUTPUT_BUDGET_PRESETS:
            preset = ""
    return {
        "thinking_mode": thinking,
        # A standard label is the form default. Only a user-selected preset limits a turn.
        "output_budget_preset": preset or "standard",
        "budget_inherited": not preset,
        "max_output_tokens": explicit,
        "effective_max_output_tokens": effective_tokens,
        "server_hard_cap": cap,
    }


def get_llm_runtime_config(
    ws: Workspace | None,
    study_session: StudySession | None = None,
    *,
    server_budget: int | None = None,
) -> dict[str, Any]:
    ws_prefs = (getattr(ws, "preferences", None) or {}) if ws is not None else {}
    ws_raw = ws_prefs.get("llm_runtime") if isinstance(ws_prefs, dict) else None
    sess_ctx = (getattr(study_session, "context", None) or {}) if study_session is not None else {}
    sess_raw = sess_ctx.get("llm_runtime") if isinstance(sess_ctx, dict) else None
    out = _merge_runtime(ws_raw, sess_raw, server_budget)
    out["scope"] = "session" if isinstance(sess_raw, dict) and sess_raw else "workspace"
    return out


_BUDGET_FIELDS = ("output_budget_preset", "max_output_tokens")


def _merge_runtime(workspace: Any, overrides: Any, server_budget: int | None) -> dict[str, Any]:
    merged = dict(workspace) if isinstance(workspace, dict) else {}
    if isinstance(overrides, dict):
        merged.update({key: value for key, value in overrides.items() if value is not None})
        if str(overrides.get("output_budget_preset") or "").strip().lower() in OUTPUT_BUDGET_PRESETS:
            merged["max_output_tokens"] = overrides.get("max_output_tokens")
    return _normalize_runtime_dict(merged, server_budget=server_budget)


def budget_state(config: dict[str, Any]) -> dict[str, Any]:
    return {key: None if config.get("budget_inherited") else config[key] for key in _BUDGET_FIELDS}


def runtime_undo_target(ws: Workspace, path: str, before: dict, after: dict) -> tuple[str, Any]:
    """Choose the existing setter that restores both budget fields in one write."""
    current = get_llm_runtime_config(ws)
    key = path.removeprefix("llm_runtime.")
    previous = before.get("setting_state")
    if "setting_state" in after:
        matches = after["setting_state"] == budget_state(current)
    else:
        matches = key in current and "value" in after and current[key] == after["value"]
    if not matches:
        raise HTTPException(409, "这项偏好后来又改过，请先核对最新设置。")
    if previous is None:
        old = before.get("value")
        if key in _BUDGET_FIELDS and old in ("custom", None):
            raise HTTPException(409, "旧记录缺少原来的篇幅或上限，请在模型设置中手动调整。")
        return path, old
    if previous.get("max_output_tokens") is not None:
        return "llm_runtime.max_output_tokens", previous["max_output_tokens"]
    return "llm_runtime.output_budget_preset", previous["output_budget_preset"]


def undo_runtime_edit(raw: dict | None, before: dict, after: dict) -> dict:
    """Undo a form edit without rolling back unrelated settings changed since then."""
    current = _normalize_runtime_dict(raw)
    if not after or any(key not in snapshot for snapshot in (before, after) for key in (*_BUDGET_FIELDS, "thinking_mode")):
        raise HTTPException(409, "这条旧记录缺少完整的设置，请在模型设置中手动调整。")
    restored = dict(raw or {})
    if before["thinking_mode"] != after["thinking_mode"]:
        if current["thinking_mode"] != after["thinking_mode"]:
            raise HTTPException(409, "这项偏好后来又改过，请先核对最新设置。")
        restored["thinking_mode"] = before["thinking_mode"]
    if budget_state(before) != budget_state(after):
        if budget_state(current) != budget_state(after):
            raise HTTPException(409, "这项偏好后来又改过，请先核对最新设置。")
        restored.update(budget_state(before))
    return restored


def resolve_effective_turn_runtime(
    ws_prefs: dict[str, Any] | None,
    session_ctx: dict[str, Any] | None,
    *,
    server_budget: int,
) -> dict[str, Any]:
    ws_raw = (ws_prefs or {}).get("llm_runtime") if isinstance(ws_prefs, dict) else None
    sess_raw = (session_ctx or {}).get("llm_runtime") if isinstance(session_ctx, dict) else None
    norm = _merge_runtime(ws_raw, sess_raw, server_budget)
    norm["override_active"] = norm["thinking_mode"] != "auto" or not norm["budget_inherited"]
    return norm


async def update_llm_runtime_config(
    session: AsyncSession,
    ws: Workspace,
    *,
    thinking_mode: str | None = None,
    output_budget_preset: str | None = None,
    max_output_tokens: int | None = None,
    inherit_budget: bool = False,
    study_session: StudySession | None = None,
    scope: str = "workspace",
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Update workspace or session runtime token/thinking settings. Returns (before, after)."""
    cap = _server_hard_cap()
    target_is_session = scope == "session" and study_session is not None
    if target_is_session:
        before = _normalize_runtime_dict((study_session.context or {}).get("llm_runtime"), server_budget=cap)
        cur = dict((study_session.context or {}).get("llm_runtime") or {})
    else:
        before = _normalize_runtime_dict((ws.preferences or {}).get("llm_runtime"), server_budget=cap)
        cur = dict((ws.preferences or {}).get("llm_runtime") or {})

    if thinking_mode is not None:
        t_clean = thinking_mode.strip().lower()
        if t_clean not in VALID_THINKING_MODES:
            raise ValueError(f"thinking_mode 仅支持 {', '.join(sorted(VALID_THINKING_MODES))}。")
        cur["thinking_mode"] = t_clean

    if inherit_budget:
        cur.pop("output_budget_preset", None)
        cur["max_output_tokens"] = None
    if output_budget_preset is not None:
        p_clean = output_budget_preset.strip().lower()
        if p_clean not in OUTPUT_BUDGET_PRESETS:
            raise ValueError(f"output_budget_preset 仅支持 {', '.join(OUTPUT_BUDGET_PRESETS.keys())}。")
        cur["output_budget_preset"] = p_clean
        cur["max_output_tokens"] = None

    if max_output_tokens is not None:
        if max_output_tokens < MIN_OUTPUT_TOKENS or max_output_tokens > cap:
            raise ValueError(f"max_output_tokens 须在 {MIN_OUTPUT_TOKENS} 到 {cap} 之间。")
        cur["max_output_tokens"] = int(max_output_tokens)
        cur["output_budget_preset"] = "custom"

    if target_is_session:
        assert study_session is not None
        study_session.context = {**(study_session.context or {}), "llm_runtime": cur}
    else:
        ws.preferences = {**(ws.preferences or {}), "llm_runtime": cur}
    await session.flush()
    after = _normalize_runtime_dict(cur, server_budget=cap)
    after["scope"] = "session" if target_is_session else "workspace"
    before["scope"] = after["scope"]
    return before, after
