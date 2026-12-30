"""Regression tests for localized 404 exam-not-found error copy across locales."""
from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from app.api.v1 import exams_reports, exams_shared, study_chat_helpers
from app.platform.i18n.core import using_language


def _load_locale(name: str) -> dict[str, str]:
    root = Path(__file__).resolve().parents[1] / "app" / "locales"
    return json.loads((root / name).read_text(encoding="utf-8"))


def test_exam_not_found_key_exists_in_both_locales():
    zh = _load_locale("zh-CN.json")
    en = _load_locale("en.json")
    assert "errors.exam_not_found" in zh
    assert "errors.exam_not_found" in en
    assert zh["errors.exam_not_found"] != en["errors.exam_not_found"]
    assert "exam not found" not in zh["errors.exam_not_found"].lower()
    assert zh["errors.exam_not_found"].strip()
    assert en["errors.exam_not_found"].strip()


@pytest.mark.asyncio
async def test_get_own_exam_404_is_localized(db_session, test_workspace):
    with using_language("zh-CN"):
        with pytest.raises(HTTPException) as zh_exc:
            await exams_shared._get_own_exam(db_session, test_workspace, 99999999)
    assert zh_exc.value.status_code == 404
    assert "exam not found" not in str(zh_exc.value.detail).lower()
    assert "测评" in str(zh_exc.value.detail)

    with using_language("en"):
        with pytest.raises(HTTPException) as en_exc:
            await exams_shared._get_own_exam(db_session, test_workspace, 99999999)
    assert en_exc.value.status_code == 404
    assert en_exc.value.detail.startswith("Exam not found.")


@pytest.mark.asyncio
async def test_shadow_review_endpoints_404_are_localized(db_session, test_workspace, monkeypatch):
    monkeypatch.setattr(
        "app.domains.assessment.grading.shadow_service.run_shadow_exam_review",
        AsyncMock(side_effect=LookupError("exam_not_found")),
    )
    monkeypatch.setattr(
        "app.domains.assessment.grading.shadow_service.list_shadow_reviews",
        AsyncMock(side_effect=LookupError("exam_not_found")),
    )
    with using_language("zh-CN"):
        with pytest.raises(HTTPException) as create_exc:
            await exams_reports.create_shadow_review(99999999, ws=test_workspace, session=db_session)
        with pytest.raises(HTTPException) as list_exc:
            await exams_reports.get_shadow_reviews(99999999, ws=test_workspace, session=db_session)
    assert create_exc.value.status_code == 404
    assert list_exc.value.status_code == 404
    assert "exam not found" not in str(create_exc.value.detail).lower()
    assert "exam not found" not in str(list_exc.value.detail).lower()


@pytest.mark.asyncio
async def test_study_chat_check_exam_404_uses_catalog_without_keyerror(db_session, test_workspace):
    with using_language("zh-CN"):
        with pytest.raises(HTTPException) as exc:
            await study_chat_helpers.check_exam(db_session, test_workspace.id, 99999999)
    assert exc.value.status_code == 404
    assert "exam not found" not in str(exc.value.detail).lower()
