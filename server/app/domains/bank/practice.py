"""Practice classification and the bank's public predicates for scoped question access."""

from app.platform.workspace.visibility import (
    PRIVATE_LIBRARY_ORIGINS,
    allow_shared_public_bank_clause,
    bank_list_question_clause,
    is_shared_public_bank_allowed,
    private_library_question_clause,
    study_review_question_clause,
    visible_question_workspace_clause,
)

__all__ = [
    "PRIVATE_LIBRARY_ORIGINS",
    "allow_shared_public_bank_clause",
    "bank_list_question_clause",
    "is_bank_practice_snapshot",
    "is_private_library_question",
    "is_shared_public_bank_allowed",
    "private_library_question_clause",
    "study_review_question_clause",
    "visible_question_workspace_clause",
]


def is_private_library_question(question, workspace_id):
    meta = question.generation_meta or {}
    return (question.workspace_id == workspace_id
            and meta.get('assessment_use') == 'PRACTICE_ONLY'
            and meta.get('origin') in PRIVATE_LIBRARY_ORIGINS)


def is_bank_practice_snapshot(snapshot):
    return any(snapshot.get(key) is True for key in ('experienced_bank_practice', 'bank_practice'))
