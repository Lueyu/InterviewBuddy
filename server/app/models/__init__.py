"""模型汇总导入: 保证 Base.metadata 收集所有表。"""
from app.db import Base  # noqa: F401
from app.models.alert import AlertChannel, AlertCondition, AlertDelivery  # noqa: F401
from app.models.api_rate_limit import ApiRateBucket  # noqa: F401
from app.models.app_setting import AppSetting  # noqa: F401
from app.models.authored_document import AuthoredDocument  # noqa: F401
from app.models.assessment import (  # noqa: F401
    AnswerRevision,
    AssessmentJudgeCache,
    AssessmentStepOutbox,
    ScoringRun,
    ScoringStep,
)
from app.models.auth import (  # noqa: F401
    AuthAccount,
    AuthSession,
    AuthThrottle,
    DeveloperAccessToken,
    OAuthState,
    UserIdentity,
)
from app.models.knowledge import (  # noqa: F401
    KnowledgeDocument,
    KnowledgeParentChunk,
    SearchTermDf,
    SearchWorkspaceStats,
)
from app.models.knowledge_link import KnowledgeLink  # noqa: F401
from app.models.background_task import BackgroundTask  # noqa: F401
from app.models.competency import CompetencySnapshot  # noqa: F401
from app.models.config_audit import ConfigAuditLog  # noqa: F401
from app.models.curation_trace import CurationDecisionTrace  # noqa: F401
from app.models.curriculum_author import CurriculumAuthorTask  # noqa: F401
from app.models.device import Device, DevicePairingCode, DeviceTask  # noqa: F401
from app.models.eval import (  # noqa: F401
    EvalCaseResult,
    EvalDefectTicket,
    EvalFeedbackSnapshot,
    EvalJudgeVerdict,
    EvalRun,
)
from app.models.evidence import Evidence  # noqa: F401
from app.models.evolution import EvolutionCandidate, EvolutionRun  # noqa: F401
from app.models.exam import Exam, ExamAnswer, ExamQuestion  # noqa: F401
from app.models.jd import JdSource  # noqa: F401
from app.models.learning import LearningTask  # noqa: F401
from app.models.learning_feedback import LearningActivity, LearningGoal, LearningSubmission  # noqa: F401
from app.models.learning_project import LearningProjectSnapshot  # noqa: F401
from app.models.local_credential import LocalAuthFailure, LocalCredential, LocalWorkspaceBoundary  # noqa: F401
from app.models.memory import MemoryItem  # noqa: F401
from app.models.metric import AgentMetric  # noqa: F401
from app.models.podcast import PodcastEpisode, PodcastPlaylist, PodcastPlaylistEpisode, PodcastSource
from app.models.private_model import PrivateModelCall  # noqa: F401
from app.models.product_feedback import FeedbackAttempt, FeedbackSubmission  # noqa: F401
from app.models.project import (  # noqa: F401
    CareerAsset,
    Project,
    ProjectFinding,
    ProjectScan,
)
from app.models.project_analysis import AnalysisStep, ProjectAnalysis, WorkerHeartbeat  # noqa: F401
from app.models.project_card import ProjectCard  # noqa: F401
from app.models.project_resume import ProjectResumeDraft
from app.models.public_content import (  # noqa: F401
    ContentPublication,
    ContentPublicationRule,
    ContentReleaseAudit,
    PublicContentDraft,
    PublicContentSource,
)
from app.models.question import ImportItem, ImportSession, Question  # noqa: F401
from app.models.question_generation import QuestionGeneration  # noqa: F401
from app.models.retest_mapping import RetestCriterionMapping  # noqa: F401
from app.models.rsi import (  # noqa: F401
    MessageFeedback,
    RsiEvalJob,
    RsiExperiment,
    RsiExperimentEvent,
    RsiOnlineEval,
    WorkerMetricRollup,
)
from app.models.search_chunk import SearchChunk  # noqa: F401
from app.models.skill import JobStandard, JobStandardTarget, Skill, SkillState  # noqa: F401
from app.models.study_chat import StudyInterviewQuestion, StudyMessage, StudySession
from app.models.study_notes import StudyCard, StudyCardEvent, StudyNote, StudyNoteJob, StudyNoteVersion
from app.models.study_practice import StudyPractice
from app.models.system_diagnostic import SystemDiagnostic  # noqa: F401
from app.models.telemetry import TelemetryEvent  # noqa: F401
from app.models.tool_invocation import ToolInvocation  # noqa: F401
from app.models.trace import DecisionRecord, Event, Trace, TraceSpan  # noqa: F401
from app.models.checkpoint import AgentCheckpoint  # noqa: F401
from app.models.trajectory import AgentTrajectory, AgentTrajectoryStep  # noqa: F401
from app.models.workspace import User, Workspace, WorkspaceMember  # noqa: F401
from app.models.workspace_skill import WorkspaceSkill  # noqa: F401

__all__ = [
    "Base", "User", "Workspace", "WorkspaceMember", "WorkspaceSkill", "AppSetting", "AuthoredDocument",
    "Skill", "JobStandard", "JobStandardTarget", "SkillState",
    "Question", "ImportSession", "ImportItem", "RetestCriterionMapping",
    "Evidence", "Exam", "ExamQuestion", "ExamAnswer",
    "LearningTask", "MemoryItem", "KnowledgeLink",
    "Trace", "TraceSpan", "DecisionRecord", "Event", "TelemetryEvent", "AgentMetric", "SystemDiagnostic",
    "PublicContentSource", "PublicContentDraft", "ContentPublication",
    "ContentPublicationRule", "ContentReleaseAudit",
    "Project", "ProjectScan", "ProjectFinding", "ProjectAnalysis", "ProjectCard", "ProjectResumeDraft", "CareerAsset",
    "EvolutionCandidate", "EvolutionRun", "CompetencySnapshot", "ConfigAuditLog", "CurationDecisionTrace", "CurriculumAuthorTask", "JdSource",
    "Device", "DevicePairingCode", "DeviceTask",
    "ToolInvocation", "MessageFeedback", "WorkerMetricRollup", "RsiEvalJob", "RsiOnlineEval",
    "RsiExperiment", "RsiExperimentEvent",
    "EvalRun", "EvalDefectTicket", "EvalCaseResult", "EvalJudgeVerdict", "EvalFeedbackSnapshot",
    "AgentCheckpoint", "AgentTrajectory", "AgentTrajectoryStep",
]
