"""Regression tests: author_cloud_runner must wire real TurnFuse timeout settings."""
from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from app.ai.harness.loop.turn_fuse import DEFAULT_STREAM_IDLE_TIMEOUT_SECONDS, TurnFuse
from app.config import MAX_STUDY_TIMEOUT_SECONDS, Settings
from app.domains.study.curriculum import author_cloud_runner as acr
from app.models.curriculum_author import CurriculumAuthorTask


class _FakeDbSession:
    def __init__(self, task: Any, ws: Any) -> None:
        self._task = task
        self._ws = ws

    async def __aenter__(self) -> _FakeDbSession:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        return None

    async def scalar(self, *_args: Any, **_kwargs: Any) -> Any:
        return self._task

    async def get(self, *_args: Any, **_kwargs: Any) -> Any:
        return self._ws

    async def commit(self) -> None:
        return None


async def _capture_outer_fuse(monkeypatch: pytest.MonkeyPatch, settings_obj: Any) -> TurnFuse:
    task = SimpleNamespace(
        id=42,
        workspace_id=7,
        status=CurriculumAuthorTask.STATUS_QUEUED,
        started_at=None,
        claimed_by=None,
        content_format="markdown",
        topic="KV-Cache",
        external_key="kv_cache_cfg_test",
        domain_id="ai",
        topic_id="t1",
        order_no=1,
        source_repo=None,
        user_instructions="",
        personalization_snapshot_json={},
        error_code=None,
        error_message=None,
        validation_json=None,
        result_json=None,
        finished_at=None,
    )
    ws = SimpleNamespace(id=7, slug="test-ws", is_demo=False)
    captured: list[TurnFuse] = []

    async def _fake_rag(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        return {"sources": [], "linked_context": []}

    async def _fake_author(**kwargs: Any) -> dict[str, Any]:
        captured.append(kwargs["fuse"])
        return {
            "ok": False,
            "generation_mode": "real_llm",
            "error": "stop after capture",
            "lesson": None,
            "validation": {"ok": False, "errors": ["stop"]},
            "stale_memory_proposals": [],
            "telemetry": {},
        }

    async def _fake_caller(_messages: Any, _max_tokens: Any = None) -> Any:
        raise AssertionError("llm_caller should not be invoked by fake author")

    monkeypatch.setattr(acr._app_db, "SessionLocal", lambda: _FakeDbSession(task, ws))
    monkeypatch.setattr(acr, "retrieve_library_hybrid", _fake_rag)
    monkeypatch.setattr(acr, "author_curriculum_lesson", _fake_author)
    monkeypatch.setattr(acr, "publish_author_task_event", lambda *_a, **_kw: None)
    monkeypatch.setattr(acr, "serialize_author_task", lambda _t: {})
    monkeypatch.setattr(acr, "get_settings", lambda: settings_obj)

    await acr.execute_cloud_concept_task(42, 7, llm_caller_override=_fake_caller)
    assert len(captured) == 1
    return captured[0]


@pytest.mark.asyncio
async def test_cloud_author_uses_real_settings_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    """Real Settings defaults give wall=study_timeout_seconds (1800) and idle=study_first_content_timeout_seconds (180)."""
    clean_settings = Settings(_env_file=None)
    fuse = await _capture_outer_fuse(monkeypatch, clean_settings)

    assert fuse.remaining_wall_seconds() == pytest.approx(float(clean_settings.study_timeout_seconds), abs=2.0)
    assert fuse.stream_idle_timeout == pytest.approx(float(clean_settings.study_first_content_timeout_seconds), abs=0.1)


@pytest.mark.asyncio
async def test_cloud_author_honors_custom_study_timeout_and_idle_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    custom = SimpleNamespace(
        study_timeout_seconds=420,
        study_first_content_timeout_seconds=240,
    )
    fuse = await _capture_outer_fuse(monkeypatch, custom)

    assert fuse.remaining_wall_seconds() == pytest.approx(420.0, abs=2.0)
    assert fuse.stream_idle_timeout == pytest.approx(240.0, abs=0.1)


@pytest.mark.asyncio
async def test_cloud_author_ignores_nonexistent_legacy_timeout_attrs(monkeypatch: pytest.MonkeyPatch) -> None:
    """Legacy nonexistent attribute names must no longer influence TurnFuse timeouts."""
    settings_with_legacy = SimpleNamespace(
        study_timeout_seconds=500,
        study_first_content_timeout_seconds=150,
        study_generation_timeout_seconds=111,
        study_stream_idle_timeout_seconds=22,
    )
    fuse = await _capture_outer_fuse(monkeypatch, settings_with_legacy)

    assert fuse.remaining_wall_seconds() == pytest.approx(500.0, abs=2.0)
    assert fuse.stream_idle_timeout == pytest.approx(150.0, abs=0.1)


@pytest.mark.asyncio
async def test_cloud_author_fallbacks_and_bounds(monkeypatch: pytest.MonkeyPatch) -> None:
    """Missing/zero attrs fall back cleanly, oversized wall clamps to MAX, small wall is honored."""
    fuse_missing = await _capture_outer_fuse(monkeypatch, SimpleNamespace())
    assert fuse_missing.remaining_wall_seconds() == pytest.approx(float(MAX_STUDY_TIMEOUT_SECONDS), abs=2.0)
    assert fuse_missing.stream_idle_timeout == pytest.approx(DEFAULT_STREAM_IDLE_TIMEOUT_SECONDS, abs=0.1)

    fuse_zero = await _capture_outer_fuse(
        monkeypatch,
        SimpleNamespace(study_timeout_seconds=0, study_first_content_timeout_seconds=0),
    )
    assert fuse_zero.remaining_wall_seconds() == pytest.approx(float(MAX_STUDY_TIMEOUT_SECONDS), abs=2.0)
    assert fuse_zero.stream_idle_timeout == pytest.approx(DEFAULT_STREAM_IDLE_TIMEOUT_SECONDS, abs=0.1)

    fuse_over = await _capture_outer_fuse(
        monkeypatch,
        SimpleNamespace(study_timeout_seconds=MAX_STUDY_TIMEOUT_SECONDS + 900, study_first_content_timeout_seconds=180),
    )
    assert fuse_over.remaining_wall_seconds() == pytest.approx(float(MAX_STUDY_TIMEOUT_SECONDS), abs=2.0)

    fuse_small = await _capture_outer_fuse(
        monkeypatch,
        SimpleNamespace(study_timeout_seconds=30, study_first_content_timeout_seconds=180),
    )
    assert fuse_small.remaining_wall_seconds() == pytest.approx(30.0, abs=2.0)
    assert fuse_small.effective_stream_idle_timeout() <= 30.0
