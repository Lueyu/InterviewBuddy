"""Pydantic request schemas and dependency type aliases for study chat endpoints."""
from typing import Annotated, Any, Literal

from fastapi import Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_workspace
from app.db import get_session
from app.domains.study.interview_workflow import AgentRole
from app.models import Workspace

Db = Annotated[AsyncSession, Depends(get_session)]
Owner = Annotated[Workspace, Depends(get_workspace)]
PositiveId = Annotated[int, Field(gt=0)]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


Mode = Literal["auto", "flash", "strong"]


class StartSession(Input):
    project_id: PositiveId | None = None
    mode: Mode = "auto"
    source_type: Literal["free", "task", "question", "exam_question"] = "free"
    source_id: PositiveId | None = None
    topic: str = Field(default="", max_length=8000)
    title: str | None = Field(default=None, min_length=1, max_length=160)
    skill_id: PositiveId | None = None
    active_exam_id: PositiveId | None = None
    active_question_order: PositiveId | None = None
    import_id: PositiveId | None = None


class EditSession(Input):
    project_id: PositiveId | None = None
    mode: Mode | None = None
    active_mode: Literal["free", "interview", "mock", "voice_mock"] | None = None
    coach_feedback: Literal["on", "off"] | None = None
    title: str | None = Field(default=None, min_length=1, max_length=160)
    status: Literal["active", "ended"] | None = None
    active_exam_id: PositiveId | None = None
    active_question_order: PositiveId | None = None


class InterviewQuestionRequest(Input):
    pass


ReviewMode = Literal["direct", "socratic", "interviewer"]


class AuthorizedFolderFileIn(Input):
    model_config = ConfigDict(str_strip_whitespace=False)
    path: str = Field(min_length=1, max_length=320)
    content: str = Field(max_length=250000)


class AuthorizedFolderIn(Input):
    folder_name: str = Field(min_length=1, max_length=120)
    files: list[AuthorizedFolderFileIn] = Field(min_length=1, max_length=250)

    def mount(self, workspace_id: int, session_id: int) -> dict:
        from app.domains.study.authorized_folder import save_authorized_folder

        try:
            return save_authorized_folder(
                workspace_id, session_id, self.folder_name, [item.model_dump() for item in self.files],
            )
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc


class StudyCodeRefIn(Input):
    repo: str | None = Field(default=None, max_length=200)
    path: str = Field(min_length=1, max_length=320)
    symbol: str | None = Field(default=None, max_length=160)
    start_line: int | None = Field(default=None, ge=1, le=50_000)
    end_line: int | None = Field(default=None, ge=1, le=50_150)


class StudyTocItemIn(Input):
    id: str = Field(min_length=1, max_length=80)
    title: str = Field(min_length=1, max_length=120)


class StudyContextIn(Input):
    note_id: PositiveId
    active_section_id: str | None = Field(default=None, max_length=80)
    toc_outline: list[StudyTocItemIn] = Field(default_factory=list, max_length=24)
    selected_excerpt: str | None = Field(default=None, max_length=1200)
    code_ref: StudyCodeRefIn | None = None
    action: Literal["ask_excerpt", "explain_with_live_source", "ask_diagram_node"] | None = None


class QuestionPeekContextIn(Input):
    short_code: str = Field(min_length=1, max_length=64)
    title: str | None = Field(default=None, max_length=200)


class VoiceContextIn(Input):
    channel: Literal["voice_companion"] = "voice_companion"
    interrupted_message_id: PositiveId | None = None
    spoken_up_to: str | None = Field(default=None, max_length=600)
    spoken_sentence_index: int | None = Field(default=None, ge=0, le=500)
    total_sentences: int | None = Field(default=None, ge=1, le=500)


class NewMessage(Input):
    purpose: Literal["mock_question", "mock_answer", "mock_report"] | None = None
    workflow_run_id: str | None = Field(default=None, min_length=1, max_length=80)
    workflow_step: int | None = Field(default=None, ge=0)
    workflow_revision: int | None = Field(default=None, ge=0)
    agent_role: AgentRole | None = None
    agent_question_id: PositiveId | None = None
    mode: Mode | None = None
    parent_message_id: PositiveId | None = None
    revision_of: PositiveId | None = None
    request_id: str = Field(min_length=1, max_length=120)
    content: str = Field(min_length=1, max_length=8000)
    action: Literal[
        "explain", "simplify", "example", "project", "mechanism", "why",
        "diagram", "demo", "interview", "critique", "jd", "improve",
    ] = "explain"
    project_id: PositiveId | None = None
    exam_id: PositiveId | None = None
    exam_order_no: PositiveId | None = None
    viewport_exam_id: PositiveId | None = None
    review_mode: ReviewMode | None = None
    rubric_criterion: str | None = Field(default=None, max_length=200)
    study_context: StudyContextIn | None = None
    question_peek_context: QuestionPeekContextIn | None = None
    voice_context: VoiceContextIn | None = None
    model_id: str | None = Field(default=None, max_length=160)
    thinking_mode: Literal["auto", "enabled", "disabled"] | None = None
    active_skill: str | None = Field(default=None, max_length=64)
    active_skills: list[str] | None = None
    skill_params: dict | None = None
    skill_params_map: dict[str, dict] | None = None
    context_attachments: list[dict] | None = None
    authorized_folder: AuthorizedFolderIn | None = Field(default=None, exclude=True, repr=False)
    disable_nl_project_bind: bool = False

    def replay_signature(self) -> dict:
        from hashlib import sha256

        # Compare retries without copying the transient folder into StudyMessage.coach.
        signature = self.model_dump(exclude_none=True)
        if self.authorized_folder is not None:
            signature["folder_sha256"] = sha256(self.authorized_folder.model_dump_json().encode()).hexdigest()
        return signature


FeedbackReasonTag = Literal[
    "inaccurate",
    "off_topic",
    "too_slow",
    "bad_format",
    "context_lost",
    "ux_friction",
    "clear_explanation",
    "accurate_review",
    "great_visual",
    "practical_script",
]


class MessageFeedbackInput(Input):
    rating: Literal["up", "down"]
    reason_tag: FeedbackReasonTag | None = None
    note: str | None = Field(default=None, max_length=1000)
    trace_id: str | None = Field(default=None, max_length=128)
    route: str | None = Field(default=None, max_length=255)
    viewport: str | None = Field(default=None, max_length=32)
    context_summary: dict[str, Any] | None = None


class RetryMessage(Input):
    model_id: str | None = Field(default=None, max_length=160)
    thinking_mode: Literal["auto", "enabled", "disabled"] | None = None


class ImportStagingPatchReq(Input):
    active_index: int | None = Field(default=None, ge=0, le=50)
    mark_covered_index: int | None = Field(default=None, ge=0, le=50)
    toggle_item_id: PositiveId | None = None
    selected_to_save: bool | None = None
    select_all_new: bool | None = None
    skip_duplicates: bool | None = None
    show_commit_card: bool | None = None
    edits: dict[int, dict[str, str]] | None = None


class ImportStagingCommitReq(Input):
    item_ids: list[PositiveId] = Field(min_length=1, max_length=50)
    edits: dict[int, dict[str, str]] | None = None
