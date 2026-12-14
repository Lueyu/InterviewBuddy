"""多租户工作空间题目可见性与共享题库隔离谓词（#133）。"""
from sqlalchemy import or_, select

from app.models import Question
from app.models.question import SOURCE_PRIVATE, STUDY_CHAT_REVIEW_META

PRIVATE_LIBRARY_ORIGINS = ('library_import', 'library_example', 'library_starter', 'hitl_practice')


def allow_shared_public_bank_clause(workspace_id):
    """Return SQL `EXISTS` predicate: True ONLY for `demo` or unowned/owner-`personal` workspaces.

    Registered user workspaces (`u-*` / non-owner `AuthAccount`) and brand-new secondary
    account workspaces never mix in legacy `workspace_id IS NULL` seed rows.
    """
    from app.config import get_settings
    from app.models.auth import AuthAccount
    from app.models.workspace import Workspace

    default_slug = get_settings().default_workspace_slug
    owner_acct_exists = select(AuthAccount.id).where(
        AuthAccount.id == Workspace.owner_account_id,
        AuthAccount.is_owner.is_(True),
    ).exists()
    non_owner_bound = select(AuthAccount.id).where(
        or_(AuthAccount.workspace_id == Workspace.id, AuthAccount.id == Workspace.owner_account_id),
        AuthAccount.is_owner.is_(False),
    ).exists()
    return select(Workspace.id).where(
        Workspace.id == workspace_id,
        or_(
            Workspace.is_demo.is_(True),
            (
                ~Workspace.slug.like("u-%")
                & ~non_owner_bound
                & or_(
                    Workspace.owner_account_id.is_(None),
                    (Workspace.slug == default_slug) & owner_acct_exists,
                )
            ),
        ),
    ).exists()


async def is_shared_public_bank_allowed(session, workspace_id: int) -> bool:
    return bool(await session.scalar(select(allow_shared_public_bank_clause(workspace_id))))


def visible_question_workspace_clause(workspace_id, *, mine: bool = False):
    own_clause = Question.workspace_id == workspace_id
    if mine:
        return own_clause
    shared_null_clause = (
        Question.workspace_id.is_(None)
        & Question.source_type.is_distinct_from(SOURCE_PRIVATE)
        & allow_shared_public_bank_clause(workspace_id)
    )
    return own_clause | shared_null_clause


def private_library_question_clause(workspace_id):
    return (Question.workspace_id == workspace_id) & (
        Question.generation_meta['assessment_use'].as_string() == 'PRACTICE_ONLY'
    ) & Question.generation_meta['origin'].as_string().in_(PRIVATE_LIBRARY_ORIGINS)


def study_review_question_clause(workspace_id):
    return (Question.workspace_id == workspace_id) & Question.generation_meta.contains(STUDY_CHAT_REVIEW_META)


def bank_list_question_clause(workspace_id, *, mine=False):
    workspace_filter = visible_question_workspace_clause(workspace_id, mine=mine)
    return workspace_filter & Question.canonical_question_id.is_(None) & (
        Question.generation_meta["assessment_use"].as_string().is_distinct_from("PRACTICE_ONLY")
        | study_review_question_clause(workspace_id)
        | private_library_question_clause(workspace_id)
    )
