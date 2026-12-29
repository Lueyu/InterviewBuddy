"""Current bank practice must preserve numeric identity without opening reference material."""
from unittest.mock import AsyncMock

import pytest
from test_assessment_snapshot_review import fixture_question

from app.api.v1 import bank, exams
from app.domains.learning.exposure import exposed_families


@pytest.mark.asyncio
async def test_numeric_bank_practice_preserves_identity_without_reference_exposure(db_session, test_workspace, monkeypatch):
    question, _ = await fixture_question(db_session, test_workspace)
    question.answer_html = '<p>REFERENCE_MUST_NOT_BE_READ</p>'
    await db_session.commit()
    read_reference = AsyncMock(side_effect=AssertionError('Practice must not call reference detail'))
    monkeypatch.setattr(bank, 'bank_detail', read_reference)
    created = await exams.create_exam(
        exams.CreateExamReq(kind='bank_exam', question_ids=[question.id]),
        test_workspace, db_session,
    )
    assert len(created['questions']) == 1
    started = await exams.start_exam(created['id'], test_workspace, db_session)
    assert started['questions'][0]['short_code'] == question.short_code
    read_reference.assert_not_awaited()
    assert not await exposed_families(db_session, test_workspace.id)
