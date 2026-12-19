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
    "RUNNER_SOURCE",
    "TARGET_ANSWERABILITY_RATE",
    "TARGET_QUESTION_COUNT",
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
    "build_deep_card",
    "build_fast_card",
    "build_security_flags",
    "build_zero_index_repo_map",
    "classify_path",
    "detect_contradictions",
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
    "redact_source",
    "redact_value",
    "run_readonly_command",
    "shutdown_warm_pool",
    "validate_project_card_v1",
    "validate_readonly_argv",
    "visible_nuls",
]
