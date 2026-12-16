"""Fast verifier contracts. The companion test_retest_mapping_review uses real PG."""
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1 import retest_mappings as review
from app.models import Question, RetestCriterionMapping, Workspace


@pytest.mark.asyncio
async def test_mapping_review_hides_the_answer_and_requires_explicit_approval():
    ws = Workspace(id=41)
    question = Question(
        id=23, title="How do you rerank?", qtype="open", short_code="R",
        rubric={"points": ["Explain ranking"]}, answer_html="PRIVATE_ANSWER_SENTINEL",
    )
    session = AsyncMock(spec=AsyncSession)
    session.scalar.return_value = question
    session.scalars.return_value = Mock()
    session.scalars.return_value.all.return_value = []
    current = await review.get_review(question.id, ws, session)
    assert current["reviewable"] and current["criteria"][0]["behavior_key"] is None
    assert "PRIVATE_ANSWER_SENTINEL" not in str(current)
    assert "answer_html" not in current
    session.commit.assert_not_awaited()
    approval = dict(
        rubric_version=current["rubric_version"], behavior_key="retrieval.rank", behavior_version=1,
    )
    for invalid in ({}, {"confirm": "true"}, {"confirm": 1}):
        with pytest.raises(ValidationError):
            review.MappingReview(**approval, **invalid)
    with pytest.raises(HTTPException) as exc:
        await review.approve_review(23, "c1", review.MappingReview(**approval, confirm=False), ws, session)
    assert exc.value.status_code == 422
    session.add.assert_not_called()
    session.commit.assert_not_awaited()
    session.scalar.side_effect = [question, None, None]
    saved = await review.approve_review(23, "c1", review.MappingReview(**approval, confirm=True), ws, session)
    assert saved["behavior_key"] == "retrieval.rank"
    session.add.assert_called_once()
    session.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_revoke_exact_historical_mapping_when_current_rubric_is_unreviewable():
    ws = Workspace(id=41)
    question = Question(id=23, qtype="open", rubric={"review_required": True})
    historical = RetestCriterionMapping(
        workspace_id=41, question_id=23, criterion_id="c1", rubric_version="v-old",
        behavior_key="retrieval.rank", behavior_version=1,
    )
    session = AsyncMock(spec=AsyncSession)
    session.scalar.side_effect = [question, question, historical]
    session.scalars.return_value = Mock()
    session.scalars.return_value.all.return_value = [historical]
    current = await review.get_review(23, ws, session)
    assert not current["reviewable"] and current["criteria"] == []
    row, = current["historical_mappings"]
    assert row["rubric_version"] == "v-old"
    result = await review.revoke_review(23, row["criterion_id"], row["rubric_version"], ws, session)
    query = session.scalar.await_args.args[0]
    assert set(query.compile().params.values()) == {41, 23, "c1", "v-old"}
    session.delete.assert_awaited_once_with(historical)
    session.commit.assert_awaited_once()
    assert result.status_code == 204
