"""InterviewBuddy local-first repository indexing, privacy redaction, and ProjectCard toolkit."""
from __future__ import annotations

from codekit.answerability import (
    TARGET_ANSWERABILITY_RATE,
    TARGET_QUESTION_COUNT,
    evaluate_answerability,
    generate_adversarial_questions,
)
from codekit.authorship import analyze_git_authorship
from codekit.card_builder import (
    MAX_CARD_BYTES,
    MAX_EXCERPT_LINES,
    build_deep_card,
    build_fast_card,
    validate_project_card_v1,
)
from codekit.consistency import detect_contradictions
from codekit.coverage import (
    AI_DEFAULT_DIMENSIONS,
    CONSULTING_DIMENSIONS,
    assess_coverage,
)
from codekit.curriculum_author_engine import (
    AuthorEngineTelemetry,
    AuthorLlmCallable,
    AuthorLlmReply,
    AuthorProgressCallback,
    author_curriculum_lesson,
)
from codekit.curriculum_blocks import parse_markdown_blocks
from codekit.curriculum_validator import (
    REDACTED_WALKTHROUGH_MARKER,
    auto_reanchor_code_walkthroughs,
    build_task_pack_markdown,
    detect_lesson_drift,
    merge_updated_sections,
    sanitize_lesson_for_cloud_policy,
    validate_curriculum_lesson,
)
from codekit.exec_readonly import (
    ALLOWED_BINARIES,
    ALLOWED_GIT_SUBCOMMANDS,
    run_readonly_command,
    validate_readonly_argv,
)
from codekit.fast_repo import (
    DEFAULT_TOOL_TIMEOUT_S,
    MAX_REPO_FILES,
    build_zero_index_repo_map,
    fast_grep_repo,
    git_hotspot_files,
    list_repo_safe_files,
)
from codekit.local_library import LocalLibraryIndex
from codekit.sandbox import (
    RUNNER_SOURCE,
    CodeTestCase,
    DockerSandbox,
    DockerWarmPool,
    SandboxConfig,
    SandboxExecRequest,
    SandboxExecResult,
    build_security_flags,
    docker_cmd,
    get_warm_pool,
    shutdown_warm_pool,
)
from codekit.sources import (
    CodeSourceProvider,
    EphemeralUploadProvider,
    LocalRepoSourceProvider,
    classify_path,
    extract_file_skeleton,
    extract_generic_skeleton,
    extract_python_skeleton,
    is_safe_source_path,
    redact_source,
    redact_value,
    visible_nuls,
)

__all__ = [
    "AI_DEFAULT_DIMENSIONS",
    "ALLOWED_BINARIES",
    "ALLOWED_GIT_SUBCOMMANDS",
    "CONSULTING_DIMENSIONS",
    "DEFAULT_TOOL_TIMEOUT_S",
    "MAX_CARD_BYTES",
    "MAX_EXCERPT_LINES",
    "MAX_REPO_FILES",
    "REDACTED_WALKTHROUGH_MARKER",
    "RUNNER_SOURCE",
    "TARGET_ANSWERABILITY_RATE",
    "TARGET_QUESTION_COUNT",
    "AuthorEngineTelemetry",
    "AuthorLlmCallable",
    "AuthorLlmReply",
    "AuthorProgressCallback",
    "CodeSourceProvider",
    "CodeTestCase",
    "DockerSandbox",
    "DockerWarmPool",
    "EphemeralUploadProvider",
    "LocalLibraryIndex",
    "LocalRepoSourceProvider",
    "SandboxConfig",
    "SandboxExecRequest",
    "SandboxExecResult",
    "analyze_git_authorship",
    "assess_coverage",
    "author_curriculum_lesson",
    "auto_reanchor_code_walkthroughs",
    "build_deep_card",
    "build_fast_card",
    "build_security_flags",
    "build_task_pack_markdown",
    "build_zero_index_repo_map",
    "classify_path",
    "detect_contradictions",
    "detect_lesson_drift",
    "docker_cmd",
    "evaluate_answerability",
    "extract_file_skeleton",
    "extract_generic_skeleton",
    "extract_python_skeleton",
    "fast_grep_repo",
    "generate_adversarial_questions",
    "get_warm_pool",
    "git_hotspot_files",
    "is_safe_source_path",
    "list_repo_safe_files",
    "merge_updated_sections",
    "parse_markdown_blocks",
    "redact_source",
    "redact_value",
    "run_readonly_command",
    "sanitize_lesson_for_cloud_policy",
    "shutdown_warm_pool",
    "validate_curriculum_lesson",
    "validate_project_card_v1",
    "validate_readonly_argv",
    "visible_nuls",
]
