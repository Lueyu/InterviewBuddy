"""Deterministic regression tests for pytest-xdist HarnessRegistry / PackRegistry isolation."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from app.ai.harness.context.assembler import compose_context_request
from app.ai.harness.registry import ensure_plugins_bootstrapped
from app.ai.packs import PackRegistry
from app.domains.authoring.pack_overlay_cache import get_official_base_pack
from app.entrypoints.capability_plugins import bootstrap_all_plugins


def test_bootstrap_all_plugins_reset_reloads_default_packs_and_clears_flag() -> None:
    ensure_plugins_bootstrapped(reset=True)
    try:
        reg = bootstrap_all_plugins(reset=True)
        ensured = ensure_plugins_bootstrapped()
        assert ensured is reg
        assert ensured.packs.explicitly_cleared is False
        assert ensured.packs.get_loaded("ai-engineering") is not None
        assert ensured.packs.get_loaded("management-consulting") is not None
        assert get_official_base_pack("management-consulting") is not None
    finally:
        ensure_plugins_bootstrapped(reset=True)


def test_compose_context_request_keeps_domain_pack_after_bootstrap_all_plugins_reset() -> None:
    ensure_plugins_bootstrapped(reset=True)
    try:
        bootstrap_all_plugins(reset=True)
        turn: dict[str, object] = {
            "action": "explain",
            "question": "外层闸门是怎么兜底的？",
            "history": [],
            "sources": [],
            "coach": {"mode": "auto"},
            "row": SimpleNamespace(id=10, workspace_id=1, context={"topic": "闸门"}),
            "reply": None,
        }
        compose_context_request(turn, {}, language="zh-CN")
        assert '<domain_pack id="ai-engineering">' in str(turn.get("instruction") or "")
    finally:
        ensure_plugins_bootstrapped(reset=True)


def test_explicit_packs_clear_contract_still_blocks_auto_reload() -> None:
    reg = ensure_plugins_bootstrapped(reset=True)
    try:
        reg.packs.clear()
        assert reg.packs.explicitly_cleared is True
        assert reg.packs.all() == ()
        assert get_official_base_pack("management-consulting") is None
        assert ensure_plugins_bootstrapped().packs.all() == ()
    finally:
        reg.packs.load_default_packs()


def test_pack3_restore_does_not_flip_empty_registry_to_explicitly_cleared(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from test_pack3_grill_and_memory import test_grill_rubric_pack_isolates_packs_and_falls_back_cleanly

    reg = ensure_plugins_bootstrapped(reset=True)
    fresh_empty = PackRegistry()
    assert fresh_empty.all() == ()
    assert fresh_empty.explicitly_cleared is False
    monkeypatch.setattr(reg, "packs", fresh_empty)

    test_grill_rubric_pack_isolates_packs_and_falls_back_cleanly(tmp_path)
    assert fresh_empty.explicitly_cleared is False
