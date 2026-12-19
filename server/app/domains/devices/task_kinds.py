"""Strict 9-kind DeviceTask taxonomy, Pydantic params/result validators, and secret scrubbing."""
from __future__ import annotations

from collections.abc import Mapping
from enum import Enum
from pathlib import PurePosixPath
import re
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.platform.security.chat_secret_guard import scrub_chat_secrets

if TYPE_CHECKING:
    from app.models.device import DeviceTask


def serialize_task(task: DeviceTask) -> dict[str, Any]:
    return {
        "id": task.id,
        "workspace_id": task.workspace_id,
        "account_id": task.account_id,
        "device_id": task.device_id,
        "kind": task.kind,
        "params": dict(task.params_json or {}),
        "status": task.status,
        "attempt": int(task.attempt or 0),
        "fencing_token": int(task.fencing_token or 0),
        "lease_token": task.lease_token,
        "lease_until": task.lease_until.isoformat() if task.lease_until else None,
        "progress": task.progress_json,
        "result": task.result_json,
        "error_message": task.error_message,
        "created_at": task.created_at.isoformat() if task.created_at else None,
        "expires_at": task.expires_at.isoformat() if task.expires_at else None,
        "updated_at": task.updated_at.isoformat() if task.updated_at else None,
    }


_REPO_ALIAS_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/@:-]{0,119}$")
_COMMAND_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_SAFE_URL_RE = re.compile(r"^(?:https?://[^\s<>'\"]+|ssh://[^\s<>'\"]+|git@[A-Za-z0-9._-]+:[^\s<>'\"]+)$", re.I)


class DeviceTaskKind(str, Enum):
    PROJECT_SCAN = "project.scan"
    PROJECT_REFRESH_CARD = "project.refresh_card"
    PROJECT_DEEP_DIVE = "project.deep_dive"
    PROJECT_GIT_DIGEST = "project.git_digest"
    SANDBOX_VERIFY_CODE = "sandbox.verify_code"
    SANDBOX_RUN_REPO_TESTS = "sandbox.run_repo_tests"
    PROFILE_PULL = "profile.pull"
    SOURCE_IMPORT_URL = "source.import_url"
    KNOWLEDGE_SEARCH = "knowledge.search"


DEVICE_TASK_KINDS: tuple[str, ...] = tuple(k.value for k in DeviceTaskKind)

DEVICE_TASK_STATUSES: frozenset[str] = frozenset(
    {
        "queued",
        "leased",
        "awaiting_local_approval",
        "awaiting_user_auth",
        "done",
        "failed",
        "rejected",
        "expired",
    }
)

ACTIVE_TASK_STATUSES: tuple[str, ...] = (
    "queued",
    "leased",
    "awaiting_local_approval",
    "awaiting_user_auth",
)


def _check_repo_alias(value: str) -> str:
    clean = str(value or "").strip()
    if not clean or ".." in clean or "\\" in clean or clean.startswith("/") or "\x00" in clean:
        raise ValueError(f"Invalid repo alias: {value!r}")
    if not _REPO_ALIAS_RE.fullmatch(clean):
        raise ValueError(f"Unsupported repo alias format: {value!r}")
    return clean


def _check_safe_rel_path(value: str) -> str:
    norm = str(value or "").strip().replace("\\", "/")
    if not norm or norm.startswith("/") or "\x00" in norm or ":" in norm:
        raise ValueError(f"Invalid relative path: {value!r}")
    parts = PurePosixPath(norm).parts
    if not parts or any(p in ("", ".", "..") for p in parts):
        raise ValueError(f"Path traversal rejected: {value!r}")
    return norm


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ProjectScanParams(_StrictModel):
    repo: str = Field(min_length=1, max_length=120)
    path: str | None = Field(default=None, max_length=240)

    @field_validator("repo")
    @classmethod
    def _val_repo(cls, v: str) -> str:
        return _check_repo_alias(v)

    @field_validator("path")
    @classmethod
    def _val_path(cls, v: str | None) -> str | None:
        return _check_safe_rel_path(v) if v is not None else None


class ProjectRefreshCardParams(_StrictModel):
    repo: str = Field(min_length=1, max_length=120)
    phase: Literal["fast", "deep"] = "deep"

    @field_validator("repo")
    @classmethod
    def _val_repo(cls, v: str) -> str:
        return _check_repo_alias(v)


class ProjectDeepDiveParams(_StrictModel):
    repo: str = Field(min_length=1, max_length=120)
    question: str = Field(min_length=2, max_length=800)
    entry_hint: str | None = Field(default=None, max_length=240)
    allow_excerpts: bool = False

    @field_validator("repo")
    @classmethod
    def _val_repo(cls, v: str) -> str:
        return _check_repo_alias(v)


class ProjectGitDigestParams(_StrictModel):
    repo: str = Field(min_length=1, max_length=120)
    since_sha: str | None = Field(default=None, max_length=64)
    argv: list[str] | None = Field(default=None, min_length=1, max_length=20)
    exec_mode: Literal["git_digest", "readonly_exec"] | None = None

    @field_validator("repo")
    @classmethod
    def _val_repo(cls, v: str) -> str:
        return _check_repo_alias(v)

    @field_validator("argv")
    @classmethod
    def _val_argv(cls, v: list[str] | None) -> list[str] | None:
        if v is None:
            return None
        clean = [str(tok) for tok in v]
        if any(not tok or len(tok) > 512 or "\x00" in tok for tok in clean):
            raise ValueError("Invalid token in readonly argv")
        try:
            from codekit.exec_readonly import validate_readonly_argv_syntax

            ok, reason = validate_readonly_argv_syntax(clean)
            if not ok:
                raise ValueError(reason or "Disallowed readonly argv")
        except ImportError:
            pass
        return clean


class SandboxTestCaseParam(_StrictModel):
    name: str = Field(default="case", max_length=120)
    input_code: str = Field(default="", max_length=16_000)
    stdin: str | None = Field(default=None, max_length=16_000)
    expected_stdout: str | None = Field(default=None, max_length=16_000)
    assert_expr: str | None = Field(default=None, max_length=4_000)


class SandboxVerifyCodeParams(_StrictModel):
    purpose: Literal["coding_question", "snippet_verify", "readonly_unittest"] = "snippet_verify"
    language: Literal["python"] = "python"
    code: str = Field(min_length=1, max_length=128_000)
    test_cases: list[SandboxTestCaseParam] = Field(default_factory=list, max_length=20)
    read_only_files: dict[str, str] | None = None
    timeout_seconds: float | None = Field(default=None, ge=0.5, le=15.0)
    stdin: str | None = Field(default=None, max_length=16_000)
    exam_id: int | None = Field(default=None, gt=0)
    order_no: int | None = Field(default=None, gt=0)

    @field_validator("read_only_files")
    @classmethod
    def _val_ro_files(cls, files: dict[str, str] | None) -> dict[str, str] | None:
        if not files:
            return files
        if len(files) > 16:
            raise ValueError("Too many read_only_files (max 16)")
        return {_check_safe_rel_path(k): str(v) for k, v in files.items()}


class SandboxRunRepoTestsParams(_StrictModel):
    repo: str = Field(min_length=1, max_length=120)
    command_key: str = Field(default="default", min_length=1, max_length=64)
    timeout_seconds: float | None = Field(default=None, ge=1.0, le=300.0)

    @field_validator("repo")
    @classmethod
    def _val_repo(cls, v: str) -> str:
        return _check_repo_alias(v)

    @field_validator("command_key")
    @classmethod
    def _val_cmd_key(cls, v: str) -> str:
        clean = str(v or "").strip()
        if not _COMMAND_KEY_RE.fullmatch(clean):
            raise ValueError(f"Invalid pre-registered command_key: {v!r}")
        return clean


class ProfilePullParams(_StrictModel):
    paths: list[str] = Field(default_factory=list, max_length=50)

    @field_validator("paths")
    @classmethod
    def _val_paths(cls, values: list[str]) -> list[str]:
        return [_check_safe_rel_path(p) for p in values]


class SourceImportUrlParams(_StrictModel):
    url: str = Field(min_length=4, max_length=2048)
    focus_path: str | None = Field(default=None, max_length=320)
    branch: str | None = Field(default=None, max_length=120)

    @field_validator("url")
    @classmethod
    def _val_url(cls, raw: str) -> str:
        clean = str(raw or "").strip()
        low = clean.lower()
        if low.startswith(("file://", "ext::", "javascript:", "data:")):
            raise ValueError("Forbidden URL scheme for source.import_url")
        if any(ch in clean for ch in (";", "|", "&", "`", "$", "\n", "\r", "\x00")):
            raise ValueError("Unsafe characters in source.import_url")
        if not _SAFE_URL_RE.fullmatch(clean):
            raise ValueError(f"Unsupported repository/archive URL: {raw!r}")
        return clean

    @field_validator("focus_path")
    @classmethod
    def _val_focus(cls, v: str | None) -> str | None:
        return _check_safe_rel_path(v) if v is not None else None


class KnowledgeSliceSpec(_StrictModel):
    path: str = Field(min_length=1, max_length=320)
    start_line: int = Field(default=1, ge=1, le=50_000)
    end_line: int = Field(default=80, ge=1, le=50_150)

    @field_validator("path")
    @classmethod
    def _val_path(cls, v: str) -> str:
        return _check_safe_rel_path(v)


class KnowledgeSearchParams(_StrictModel):
    query: str = Field(default="", max_length=400)
    repo: str | None = Field(default=None, max_length=120)
    collection: str | None = Field(default=None, max_length=120)
    top_k: int = Field(default=8, ge=1, le=50)
    op: Literal["library_search", "list_tree", "read_skeletons", "read_slices", "search_text"] = "library_search"
    path: str = Field(default="", max_length=320)
    paths: list[str] = Field(default_factory=list, max_length=20)
    slices: list[KnowledgeSliceSpec] = Field(default_factory=list, max_length=12)
    path_prefix: str = Field(default="", max_length=240)
    max_depth: int = Field(default=3, ge=1, le=8)
    limit: int = Field(default=30, ge=1, le=500)

    @field_validator("repo")
    @classmethod
    def _val_repo(cls, v: str | None) -> str | None:
        return _check_repo_alias(v) if v is not None else None

    @field_validator("collection")
    @classmethod
    def _val_coll(cls, v: str | None) -> str | None:
        return _check_repo_alias(v) if v is not None else None

    @field_validator("path", "path_prefix")
    @classmethod
    def _val_opt_path(cls, v: str) -> str:
        return _check_safe_rel_path(v) if v else ""

    @field_validator("paths")
    @classmethod
    def _val_paths(cls, values: list[str]) -> list[str]:
        return [_check_safe_rel_path(p) for p in values]

    @model_validator(mode="after")
    def _val_op_requirements(self) -> KnowledgeSearchParams:
        if self.op in ("library_search", "search_text") and not (self.query or "").strip():
            raise ValueError(f"knowledge.search op={self.op} requires non-empty query")
        if self.op == "read_skeletons" and not self.paths:
            raise ValueError("knowledge.search op=read_skeletons requires paths")
        if self.op == "read_slices" and not self.slices:
            raise ValueError("knowledge.search op=read_slices requires slices")
        return self


PARAM_VALIDATORS: dict[DeviceTaskKind, type[BaseModel]] = {
    DeviceTaskKind.PROJECT_SCAN: ProjectScanParams,
    DeviceTaskKind.PROJECT_REFRESH_CARD: ProjectRefreshCardParams,
    DeviceTaskKind.PROJECT_DEEP_DIVE: ProjectDeepDiveParams,
    DeviceTaskKind.PROJECT_GIT_DIGEST: ProjectGitDigestParams,
    DeviceTaskKind.SANDBOX_VERIFY_CODE: SandboxVerifyCodeParams,
    DeviceTaskKind.SANDBOX_RUN_REPO_TESTS: SandboxRunRepoTestsParams,
    DeviceTaskKind.PROFILE_PULL: ProfilePullParams,
    DeviceTaskKind.SOURCE_IMPORT_URL: SourceImportUrlParams,
    DeviceTaskKind.KNOWLEDGE_SEARCH: KnowledgeSearchParams,
}


class _BaseResult(_StrictModel):
    model_config = ConfigDict(extra="allow")


class ProjectCardTaskResult(_BaseResult):
    card_id: str | None = None
    project_card: dict[str, Any] | None = None
    commit_sha: str | None = None
    summary: str = ""


class ProjectDeepDiveResult(_BaseResult):
    summary: str = ""
    call_chain: list[str] = Field(default_factory=list)
    evidence: list[dict[str, Any]] = Field(default_factory=list)
    unknowns: list[str] = Field(default_factory=list)


class ProjectGitDigestResult(_BaseResult):
    latest_sha: str = ""
    summary: str = ""
    changed_files: list[str] = Field(default_factory=list)
    behind: bool = False


class SandboxTaskResult(_BaseResult):
    ok: bool = False
    status: str = "unknown"
    stdout: str = ""
    stderr: str = ""
    passed_count: int = 0
    total_count: int = 0
    test_results: list[dict[str, Any]] = Field(default_factory=list)


class ProfilePullResult(_BaseResult):
    docs: list[dict[str, Any]] = Field(default_factory=list)
    diff_preview: list[dict[str, Any]] = Field(default_factory=list)
    summary: str = ""


class KnowledgeSearchResult(_BaseResult):
    hits: list[dict[str, Any]] = Field(default_factory=list)
    entries: list[dict[str, Any]] = Field(default_factory=list)
    skeletons: list[dict[str, Any]] = Field(default_factory=list)
    slices: list[dict[str, Any]] = Field(default_factory=list)
    matches: list[dict[str, Any]] = Field(default_factory=list)
    summary: str = ""
    excerpts_allowed: bool = False


RESULT_VALIDATORS: dict[DeviceTaskKind, type[BaseModel]] = {
    DeviceTaskKind.PROJECT_SCAN: ProjectCardTaskResult,
    DeviceTaskKind.PROJECT_REFRESH_CARD: ProjectCardTaskResult,
    DeviceTaskKind.PROJECT_DEEP_DIVE: ProjectDeepDiveResult,
    DeviceTaskKind.PROJECT_GIT_DIGEST: ProjectGitDigestResult,
    DeviceTaskKind.SANDBOX_VERIFY_CODE: SandboxTaskResult,
    DeviceTaskKind.SANDBOX_RUN_REPO_TESTS: SandboxTaskResult,
    DeviceTaskKind.PROFILE_PULL: ProfilePullResult,
    DeviceTaskKind.SOURCE_IMPORT_URL: ProjectCardTaskResult,
    DeviceTaskKind.KNOWLEDGE_SEARCH: KnowledgeSearchResult,
}


def parse_task_kind(raw_kind: str | DeviceTaskKind) -> DeviceTaskKind:
    if isinstance(raw_kind, DeviceTaskKind):
        return raw_kind
    try:
        return DeviceTaskKind(str(raw_kind).strip())
    except ValueError as exc:
        raise ValueError(f"Unsupported device task kind: {raw_kind!r}") from exc


def validate_task_params(raw_kind: str | DeviceTaskKind, params: Mapping[str, Any] | None) -> dict[str, Any]:
    kind = parse_task_kind(raw_kind)
    model_cls = PARAM_VALIDATORS[kind]
    parsed = model_cls.model_validate(dict(params or {}))
    return parsed.model_dump(mode="json")


def scrub_payload_secrets(value: Any, detected_kinds: set[str] | None = None) -> Any:
    """Recursively scrub raw secrets/tokens across task result, progress, and error payloads."""
    if isinstance(value, str):
        res = scrub_chat_secrets(value)
        if res.redacted and detected_kinds is not None:
            detected_kinds.update(res.detected_kinds)
        return res.scrubbed_text
    if isinstance(value, list):
        return [scrub_payload_secrets(item, detected_kinds) for item in value]
    if isinstance(value, dict):
        return {str(k): scrub_payload_secrets(v, detected_kinds) for k, v in value.items()}
    return value


def validate_and_scrub_task_result(
    raw_kind: str | DeviceTaskKind, result: Mapping[str, Any] | None
) -> tuple[dict[str, Any], tuple[str, ...]]:
    kind = parse_task_kind(raw_kind)
    model_cls = RESULT_VALIDATORS[kind]
    parsed = model_cls.model_validate(dict(result or {}))
    dumped = parsed.model_dump(mode="json")
    detected: set[str] = set()
    scrubbed = scrub_payload_secrets(dumped, detected)
    if detected and isinstance(scrubbed, dict):
        scrubbed["scrubbed_secret_kinds"] = sorted(detected)
    return (scrubbed if isinstance(scrubbed, dict) else {}), tuple(sorted(detected))


_REPO_SCAN_TASK_KINDS = frozenset({
    DeviceTaskKind.PROJECT_SCAN.value,
    DeviceTaskKind.PROJECT_REFRESH_CARD.value,
    DeviceTaskKind.PROJECT_DEEP_DIVE.value,
    DeviceTaskKind.PROJECT_GIT_DIGEST.value,
    DeviceTaskKind.SOURCE_IMPORT_URL.value,
})
_SANDBOX_TASK_KINDS = frozenset({
    DeviceTaskKind.SANDBOX_VERIFY_CODE.value,
    DeviceTaskKind.SANDBOX_RUN_REPO_TESTS.value,
})
_CODE_KNOWLEDGE_OPS = frozenset({
    "list_tree",
    "read_skeletons",
    "read_slices",
    "search_text",
})


def required_capability_for_device_task(
    kind: str | DeviceTaskKind,
    params: Mapping[str, Any] | None = None,
) -> str | None:
    """Return the declarative Pack capability required for a DeviceTask kind+params, or None if pack-agnostic."""
    clean_kind = kind.value if isinstance(kind, DeviceTaskKind) else str(kind or "").strip()
    if clean_kind in _SANDBOX_TASK_KINDS:
        return "sandbox"
    if clean_kind in _REPO_SCAN_TASK_KINDS:
        return "repo_scan"
    if clean_kind == DeviceTaskKind.KNOWLEDGE_SEARCH.value:
        op = str((params or {}).get("op") or "").strip() if isinstance(params, Mapping) else ""
        if op in _CODE_KNOWLEDGE_OPS:
            return "repo_scan"
    return None


def required_capability_for_device_task_payload(payload: Mapping[str, Any]) -> str | None:
    """PolicyEngine hook mapping `device_task.create` args payload to its required Pack capability."""
    raw_params = payload.get("params")
    return required_capability_for_device_task(
        str(payload.get("kind") or ""),
        raw_params if isinstance(raw_params, Mapping) else None,
    )


__all__ = [
    "ACTIVE_TASK_STATUSES",
    "DEVICE_TASK_KINDS",
    "DEVICE_TASK_STATUSES",
    "DeviceTaskKind",
    "KnowledgeSearchParams",
    "ProfilePullParams",
    "ProjectDeepDiveParams",
    "ProjectGitDigestParams",
    "ProjectRefreshCardParams",
    "ProjectScanParams",
    "SandboxRunRepoTestsParams",
    "SandboxVerifyCodeParams",
    "SourceImportUrlParams",
    "parse_task_kind",
    "required_capability_for_device_task",
    "required_capability_for_device_task_payload",
    "scrub_payload_secrets",
    "validate_and_scrub_task_result",
    "validate_task_params",
]
