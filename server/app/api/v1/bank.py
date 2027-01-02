"""面经库 API: 题库浏览 + 导入流水线(解析→审核→入题库)。"""
from __future__ import annotations

import time

from fastapi import APIRouter

from app.ai.primitives.untrusted_envelope import SOURCE_AUTHORITY_CONTRACT, source_json, source_review
from app.ai.llm.adapter import AgentAdapter, prompt_messages
from app.api.v1.bank_browse import (
    SKILL_TOPIC,
    TOPIC_SKILL,
    MergeReq,
    QuestionUpdate,
    _own_question,
    _skill_map,
    _with_visible_study_session,
    bank_detail,
    generate_question_answer,
    list_bank,
    list_experienced_bank,
    list_interview_sets,
    merge_question,
    update_question,
)
from app.api.v1.bank_browse import router as _browse_router
from app.api.v1.bank_import_extract import (
    BANK_IMPORT_EXTRACT_SYSTEM,
    SKILL_KEYS,
    SKILL_KEYWORDS,
    _extract_questions,
    _fill_answers,
    _guess_skill,
    _import_review,
    _item_view,
    _owned_import,
    _parse_llm_questions,
    _unique_trace_code,
)
from app.api.v1.bank_import_review import (
    InterviewPaperRequest,
    InterviewSetRequest,
    _approve_locked_import,
    _find_import_duplicate,
    approve_import,
    create_interview_paper,
    create_interview_set,
    regenerate_item_answer,
    reject_import_item,
    review_import_item,
)
from app.api.v1.bank_import_review import router as _import_review_router
from app.api.v1.bank_imports import (
    _BG_IMPORT_TASKS,
    IMPORT_STEPS,
    ApproveItemReq,
    StartImportReq,
    _process_import,
    _start_import_session,
    import_status,
    pending_imports,
    shutdown_import_tasks,
    start_import,
    start_import_upload,
)
from app.api.v1.bank_imports import router as _imports_router
from app.api.v1.bank_packs import (
    PackImportRequest,
    export_bank_pack,
    import_bank_pack,
    import_bank_pack_upload,
)
from app.api.v1.bank_packs import router as _packs_router
from app.db import SessionLocal
from app.domains.bank import review_actions
from app.domains.bank.answer_gen import generate_answer
from app.domains.bank.import_text import extract_structured_questions as _extract_structured_questions
from app.domains.bank.import_text import read_json
from app.domains.bank.rewrite import rewrite_interview_questions
from app.domains.project.context import PROFILE_LABELS, project_profile
from app.platform.documents.text_extract import MAX_FILE_BYTES, MAX_TEXT_CHARS, extract_many_async

router = APIRouter()
router.include_router(_packs_router)
router.include_router(_browse_router)
router.include_router(_imports_router)
router.include_router(_import_review_router)

__all__ = [
    "AgentAdapter",
    "ApproveItemReq",
    "BANK_IMPORT_EXTRACT_SYSTEM",
    "IMPORT_STEPS",
    "InterviewPaperRequest",
    "InterviewSetRequest",
    "MAX_FILE_BYTES",
    "MAX_TEXT_CHARS",
    "MergeReq",
    "PackImportRequest",
    "PROFILE_LABELS",
    "QuestionUpdate",
    "SKILL_KEYWORDS",
    "SKILL_KEYS",
    "SKILL_TOPIC",
    "SOURCE_AUTHORITY_CONTRACT",
    "SessionLocal",
    "StartImportReq",
    "TOPIC_SKILL",
    "_BG_IMPORT_TASKS",
    "_approve_locked_import",
    "_extract_questions",
    "_extract_structured_questions",
    "_fill_answers",
    "_find_import_duplicate",
    "_guess_skill",
    "_import_review",
    "_item_view",
    "_own_question",
    "_owned_import",
    "_parse_llm_questions",
    "_process_import",
    "_skill_map",
    "_start_import_session",
    "_unique_trace_code",
    "_with_visible_study_session",
    "approve_import",
    "bank_detail",
    "create_interview_paper",
    "create_interview_set",
    "export_bank_pack",
    "extract_many_async",
    "generate_answer",
    "generate_question_answer",
    "import_bank_pack",
    "import_bank_pack_upload",
    "import_status",
    "list_bank",
    "list_experienced_bank",
    "list_interview_sets",
    "merge_question",
    "pending_imports",
    "project_profile",
    "prompt_messages",
    "read_json",
    "regenerate_item_answer",
    "reject_import_item",
    "review_actions",
    "review_import_item",
    "rewrite_interview_questions",
    "router",
    "shutdown_import_tasks",
    "source_json",
    "source_review",
    "start_import",
    "start_import_upload",
    "time",
    "update_question",
]
