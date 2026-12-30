"""Static architecture boundary tests: DAG layering, file size <= 550L, package facades, and zero legacy services."""
from __future__ import annotations

import ast
from pathlib import Path

SERVER_ROOT = Path(__file__).resolve().parent.parent
APP_ROOT = SERVER_ROOT / "app"
TESTS_ROOT = SERVER_ROOT / "tests"
MAX_FILE_LINES = 550

FORBIDDEN_PREFIXES: dict[str, tuple[str, ...]] = {
    "platform": ("app.ai", "app.domains", "app.api", "app.entrypoints"),
    "ai": ("app.domains", "app.api", "app.entrypoints"),
    "domains": ("app.api", "app.entrypoints"),
}

MANAGED_TOP_PACKAGES = ("platform", "ai", "domains", "entrypoints")
ALLOWED_APP_ROOT_PY = {"__init__.py", "main.py", "config.py", "db.py"}


def _iter_managed_py_files() -> list[Path]:
    out: list[Path] = []
    for pkg in MANAGED_TOP_PACKAGES:
        base = APP_ROOT / pkg
        if base.exists():
            out.extend(p for p in base.rglob("*.py") if "__pycache__" not in p.parts)
    return sorted(out)


def _is_forbidden_module(mod: str, banned: tuple[str, ...]) -> bool:
    return any(mod == b or mod.startswith(f"{b}.") for b in banned)


def _resolve_relative_module(rel_path: Path, level: int, module: str | None) -> list[str]:
    """Resolve a relative `from ...` import against `rel_path` (relative to `app/`)."""
    parts = list(rel_path.with_suffix("").parts)
    pkg_parts = ["app", *parts[:-1]] if parts and parts[-1] == "__init__" else ["app", *parts[:-1]]
    trim = level - 1
    if trim > len(pkg_parts):
        return []
    base = pkg_parts[: len(pkg_parts) - trim]
    if module:
        return [".".join([*base, module])]
    return [".".join(base)]


def _const_str(node: ast.AST | None) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = _const_str(node.left), _const_str(node.right)
        if left is not None and right is not None:
            return left + right
    return None


def _resolve_dynamic_import_target(name: str, package: str | None) -> str | None:
    if not name:
        return None
    if not name.startswith("."):
        return name
    if not package:
        return None
    dots = len(name) - len(name.lstrip("."))
    rest = name[dots:]
    pkg_parts = [p for p in package.split(".") if p]
    trim = dots - 1
    if trim > len(pkg_parts):
        return None
    base = pkg_parts[: len(pkg_parts) - trim]
    return ".".join([*base, rest]) if rest else ".".join(base)


def find_layer_violations(source: str, rel_path: Path) -> list[str]:
    """Return static, relative, and literal dynamic (`importlib.import_module` / `__import__`) DAG violations."""
    if not rel_path.parts:
        return []
    top_layer = rel_path.parts[0]
    banned = FORBIDDEN_PREFIXES.get(top_layer, ())
    if not banned:
        return []

    tree = ast.parse(source)
    importlib_aliases: set[str] = {"importlib"}
    import_module_aliases: set[str] = set()
    builtins_aliases: set[str] = {"builtins"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "importlib":
                    importlib_aliases.add(alias.asname or alias.name)
                elif alias.name == "builtins":
                    builtins_aliases.add(alias.asname or alias.name)
        elif isinstance(node, ast.ImportFrom) and node.level == 0:
            if node.module == "importlib":
                for alias in node.names:
                    if alias.name == "import_module":
                        import_module_aliases.add(alias.asname or alias.name)

    violations: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            if node.level > 0:
                if node.module:
                    for resolved in _resolve_relative_module(rel_path, node.level, node.module):
                        if _is_forbidden_module(resolved, banned):
                            violations.append(f"{rel_path}:{node.lineno} relative-imports forbidden {resolved}")
                else:
                    bases = _resolve_relative_module(rel_path, node.level, None)
                    for base in bases:
                        for alias in node.names:
                            resolved = f"{base}.{alias.name}" if base else alias.name
                            if _is_forbidden_module(resolved, banned):
                                violations.append(f"{rel_path}:{node.lineno} relative-imports forbidden {resolved}")
            elif node.module and _is_forbidden_module(node.module, banned):
                violations.append(f"{rel_path}:{node.lineno} imports forbidden {node.module}")
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if _is_forbidden_module(alias.name, banned):
                    violations.append(f"{rel_path}:{node.lineno} imports forbidden {alias.name}")
        elif isinstance(node, ast.Call):
            fn = node.func
            is_import_module = (
                (isinstance(fn, ast.Attribute) and fn.attr == "import_module"
                 and isinstance(fn.value, ast.Name) and fn.value.id in importlib_aliases)
                or (isinstance(fn, ast.Name) and fn.id in import_module_aliases)
            )
            is_dunder_import = (
                (isinstance(fn, ast.Name) and fn.id == "__import__")
                or (isinstance(fn, ast.Attribute) and fn.attr == "__import__"
                    and isinstance(fn.value, ast.Name) and fn.value.id in builtins_aliases)
            )
            if not (is_import_module or is_dunder_import):
                continue
            target_arg = node.args[0] if node.args else next(
                (kw.value for kw in node.keywords if kw.arg == "name"), None
            )
            pkg_arg = (
                node.args[1] if (is_import_module and len(node.args) >= 2)
                else next((kw.value for kw in node.keywords if kw.arg == "package"), None)
                if is_import_module else None
            )
            raw_target = _const_str(target_arg)
            raw_pkg = _const_str(pkg_arg)
            resolved = _resolve_dynamic_import_target(raw_target or "", raw_pkg)
            if resolved and _is_forbidden_module(resolved, banned):
                kind = "import_module" if is_import_module else "__import__"
                violations.append(f"{rel_path}:{node.lineno} dynamically ({kind}) imports forbidden {resolved}")
    return violations


def test_acyclic_layer_dependencies() -> None:
    violations: list[str] = []
    for py_file in _iter_managed_py_files():
        rel = py_file.relative_to(APP_ROOT)
        violations.extend(find_layer_violations(py_file.read_text(encoding="utf-8-sig"), rel))
    assert not violations, "Layer dependency violations:\n" + "\n".join(violations)


def test_layer_checker_catches_literal_dynamic_and_relative_reverse_imports() -> None:
    """Negative unit tests proving reverse dynamic and relative imports are blocked (IB-19)."""
    bad_cases = [
        (Path("ai/eval/rubric_judge.py"), 'import importlib\nimportlib.import_module("app.domains.assessment.grading.cache")\n'),
        (Path("ai/harness/registry/bootstrap.py"), 'from importlib import import_module as im\nim("app.entrypoints.capability_plugins")\n'),
        (Path("ai/harness/tools/registry.py"), '__import__("app.entrypoints.agent_tools_catalog")\n'),
        (Path("domains/assessment/exam_hooks.py"), 'import builtins\nbuiltins.__import__(name="app.entrypoints.exam_hooks_catalog")\n'),
        (Path("ai/eval/rubric_judge.py"), 'from ...domains.assessment.grading import cache\n'),
        (Path("ai/eval/rubric_judge.py"), 'from ... import entrypoints\n'),
        (Path("domains/assessment/exam_hooks.py"), 'from ...api.v1 import exams\n'),
        (Path("ai/eval/rubric_judge.py"), 'import importlib\nimportlib.import_module(".grading.cache", package="app.domains.assessment")\n'),
        (Path("platform/runtime/probe.py"), 'import importlib\nimportlib.import_module("app.ai" + ".harness.registry")\n'),
    ]
    for rel, src in bad_cases:
        found = find_layer_violations(src, rel)
        assert found, f"Expected violation for {rel} with:\n{src}"

    good_cases = [
        (Path("ai/harness/tools/registry.py"), 'import importlib\nimportlib.import_module("app.ai.harness.subagents.project_deep_dive")\n'),
        (Path("ai/eval/rubric_judge.py"), 'from ...platform.errors import build_error_object\n'),
        (Path("domains/podcast/jobs.py"), 'from importlib import import_module\nimport_module("app.domains.podcast.content")\n'),
    ]
    for rel, src in good_cases:
        found = find_layer_violations(src, rel)
        assert not found, f"Unexpected violation for {rel}: {found}"


def test_managed_files_respect_line_ceiling() -> None:
    oversized: list[str] = []
    for py_file in _iter_managed_py_files():
        line_count = len(py_file.read_text(encoding="utf-8-sig").splitlines())
        if line_count > MAX_FILE_LINES:
            oversized.append(f"{py_file.relative_to(APP_ROOT)}: {line_count} lines > {MAX_FILE_LINES}")
    assert not oversized, "Files exceeding 550-line ceiling:\n" + "\n".join(oversized)


def test_subpackage_init_has_docstring_and_all() -> None:
    missing: list[str] = []
    for pkg in MANAGED_TOP_PACKAGES:
        base = APP_ROOT / pkg
        if not base.exists():
            continue
        for init_file in sorted(base.rglob("__init__.py")):
            sibling_pys = [p for p in init_file.parent.glob("*.py") if p.name != "__init__.py"]
            child_pkgs = [d for d in init_file.parent.iterdir() if d.is_dir() and (d / "__init__.py").exists()]
            if not sibling_pys and not child_pkgs:
                continue
            tree = ast.parse(init_file.read_text(encoding="utf-8-sig"))
            if not ast.get_docstring(tree):
                missing.append(f"{init_file.relative_to(APP_ROOT)} missing module docstring")
            has_all = any(
                isinstance(n, ast.Assign)
                and any(isinstance(t, ast.Name) and t.id == "__all__" for t in n.targets)
                for n in tree.body
            )
            if not has_all:
                missing.append(f"{init_file.relative_to(APP_ROOT)} missing explicit __all__")
    assert not missing, "Package facade contract violations:\n" + "\n".join(missing)


def test_legacy_services_dissolved_and_root_clean() -> None:
    assert not (APP_ROOT / "services").exists(), "Legacy app/services directory must not exist"
    root_py_names = {p.name for p in APP_ROOT.glob("*.py")}
    disallowed = sorted(root_py_names - ALLOWED_APP_ROOT_PY)
    assert not disallowed, f"Disallowed Python files at app/ root: {disallowed}"

    legacy_refs: list[str] = []
    for root in (APP_ROOT, TESTS_ROOT):
        for py_file in sorted(root.rglob("*.py")):
            if "__pycache__" in py_file.parts or py_file.name == "test_architecture_boundaries.py":
                continue
            txt = py_file.read_text(encoding="utf-8-sig")
            if "app.services" in txt:
                legacy_refs.append(str(py_file.relative_to(SERVER_ROOT)))
    assert not legacy_refs, "Residual 'app.services' references found:\n" + "\n".join(legacy_refs)


def test_deployment_profile_confined_to_platform_runtime(monkeypatch) -> None:
    from app.platform.runtime import DeploymentProfile, get_deployment_profile

    assert DeploymentProfile is not None
    monkeypatch.delenv("DEPLOYMENT_PROFILE", raising=False)
    assert get_deployment_profile() == "cloud"
    monkeypatch.setenv("DEPLOYMENT_PROFILE", "self_hosted")
    assert get_deployment_profile() == "self_hosted"
    monkeypatch.setenv("DEPLOYMENT_PROFILE", "invalid_mode")
    try:
        get_deployment_profile()
    except ValueError:
        pass
    else:
        raise AssertionError("Expected ValueError for invalid DEPLOYMENT_PROFILE")

    env_violations: list[str] = []
    call_violations: list[str] = []
    restricted_layers = {"ai", "domains", "api", "entrypoints"}

    for py_file in sorted(APP_ROOT.rglob("*.py")):
        if "__pycache__" in py_file.parts:
            continue
        rel = py_file.relative_to(APP_ROOT)
        if rel.parts[:2] == ("platform", "runtime"):
            continue
        src = py_file.read_text(encoding="utf-8-sig")
        if "DEPLOYMENT_PROFILE" in src:
            env_violations.append(f"{rel} references DEPLOYMENT_PROFILE outside app/platform/runtime/")
        tree = ast.parse(src)
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and "DEPLOYMENT_PROFILE" in node.value:
                env_violations.append(f"{rel}:{node.lineno} literal references DEPLOYMENT_PROFILE")
            elif isinstance(node, ast.Attribute) and node.attr == "deployment_profile":
                env_violations.append(f"{rel}:{node.lineno} accesses .deployment_profile")
            if len(rel.parts) == 1 or rel.parts[0] in restricted_layers:
                if isinstance(node, ast.ImportFrom) and node.module and any(
                    a.name == "get_deployment_profile" for a in node.names
                ):
                    call_violations.append(f"{rel}:{node.lineno} imports get_deployment_profile")
                elif isinstance(node, ast.Name) and node.id == "get_deployment_profile":
                    call_violations.append(f"{rel}:{node.lineno} references get_deployment_profile")

    assert not env_violations, "DEPLOYMENT_PROFILE boundary violations:\n" + "\n".join(env_violations)
    assert not call_violations, "Business/API/AI layers must not branch on get_deployment_profile:\n" + "\n".join(
        call_violations
    )


def test_app_runtime_mode_banned_across_server_and_web() -> None:
    repo_root = SERVER_ROOT.parent
    scan_roots = (APP_ROOT, repo_root / "web" / "src")
    hits: list[str] = []
    for root in scan_roots:
        if not root.exists():
            continue
        for file_path in sorted(root.rglob("*")):
            if not file_path.is_file() or "__pycache__" in file_path.parts:
                continue
            if file_path.suffix not in {".py", ".ts", ".tsx", ".js", ".jsx", ".mjs"}:
                continue
            txt = file_path.read_text(encoding="utf-8-sig")
            if "APP_RUNTIME_MODE" in txt:
                hits.append(str(file_path.relative_to(repo_root)))
    assert not hits, "Deprecated APP_RUNTIME_MODE must not appear in server/app or web/src:\n" + "\n".join(hits)


def test_no_cue_gating_regexes_in_study_capacity() -> None:
    cap_path = APP_ROOT / "domains" / "study" / "chat" / "capacity.py"
    src = cap_path.read_text(encoding="utf-8-sig")
    tree = ast.parse(src)

    cue_names: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "select_turn_tool_flags":
            cue_names.append(f"function:{node.name}")
        elif isinstance(node, ast.Name) and node.id.endswith("_CUE_RE"):
            cue_names.append(f"var:{node.id}")
    assert not cue_names, f"Cue-gating regexes or select_turn_tool_flags still exist in capacity.py: {cue_names}"

    removed_modules = (
        APP_ROOT / "domains" / "study" / "skill_trigger.py",
        APP_ROOT / "domains" / "study" / "skill_trigger_spec.py",
        APP_ROOT / "domains" / "study" / "chat" / "nl_skill_turn.py",
        APP_ROOT / "domains" / "study" / "agent_tools" / "read_tools.py",
        APP_ROOT / "domains" / "study" / "agent_tools" / "v5_coach_tools.py",
        APP_ROOT / "domains" / "study" / "agent_tools" / "import_tools.py",
        APP_ROOT / "domains" / "study" / "agent_tools" / "external_tools.py",
        APP_ROOT / "domains" / "study" / "agent_tools" / "external_repo.py",
        APP_ROOT / "domains" / "study" / "agent_tools" / "folder_tools.py",
        APP_ROOT / "domains" / "study" / "agent_tools" / "exam_tools.py",
        APP_ROOT / "domains" / "study" / "agent_tools" / "note_proposal.py",
        APP_ROOT / "domains" / "study" / "agent_tools" / "config_tools",
        APP_ROOT / "domains" / "learning" / "autonomous_memory_tools.py",
        APP_ROOT / "domains" / "learning" / "hitl_proposals.py",
        APP_ROOT / "domains" / "study" / "chat" / "orchestrator.py",
        APP_ROOT / "domains" / "study" / "chat" / "prompt_composer.py",
        APP_ROOT / "domains" / "study" / "chat" / "streaming.py",
        APP_ROOT / "domains" / "study" / "chat" / "tool_fit.py",
        APP_ROOT / "domains" / "study" / "chat" / "post_turn.py",
        APP_ROOT / "domains" / "study" / "chat" / "otel_persistence.py",
        APP_ROOT / "domains" / "study" / "chat" / "visual_dedup.py",
        APP_ROOT / "platform" / "repos" / "gitcode_read.py",
        APP_ROOT / "platform" / "repos" / "transport.py",
        APP_ROOT / "ai" / "llm" / "adapter" / "replay_service.py",
        APP_ROOT / "domains" / "study" / "voice_companion.py",
        APP_ROOT / "domains" / "study" / "voice_companion_notes.py",
        APP_ROOT / "domains" / "study" / "voice_mock_grounding.py",
        APP_ROOT / "domains" / "study" / "voice_mock_ops.py",
        APP_ROOT / "domains" / "study" / "voice_mock_report.py",
        APP_ROOT / "domains" / "study" / "voice_mock_sync.py",
        APP_ROOT / "domains" / "study" / "voice_mock_workflow.py",
        APP_ROOT / "domains" / "study" / "voice_report_evidence.py",
        APP_ROOT / "domains" / "study" / "voice_session.py",
    )
    still_present = [str(p.relative_to(APP_ROOT)) for p in removed_modules if p.exists()]
    assert not still_present, f"Legacy tool/trigger modules must be removed: {still_present}"
    cli_removed = SERVER_ROOT.parent / "packages" / "cli" / "interviewbuddy_cli" / "research_declarations.py"
    assert not cli_removed.exists(), "Retired CLI text-shredder research_declarations.py must remain removed"


def _collect_forbidden_imports(targets: list[Path], banned: tuple[str, ...], *, allowlist: frozenset[Path] = frozenset()) -> list[str]:
    violations: list[str] = []
    for py_file in targets:
        if not py_file.exists() or "__pycache__" in py_file.parts:
            continue
        rel = py_file.relative_to(APP_ROOT)
        if rel in allowlist:
            continue
        tree = ast.parse(py_file.read_text(encoding="utf-8-sig"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                if node.level > 0:
                    for resolved in _resolve_relative_module(rel, node.level, node.module):
                        if _is_forbidden_module(resolved, banned):
                            violations.append(f"{rel}:{node.lineno} relative-imports forbidden module {resolved}")
                elif node.module and _is_forbidden_module(node.module, banned):
                    violations.append(f"{rel}:{node.lineno} imports forbidden module {node.module}")
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if _is_forbidden_module(alias.name, banned):
                        violations.append(f"{rel}:{node.lineno} imports forbidden module {alias.name}")
    return violations


def test_harness_context_and_memory_post_turn_have_no_orm_imports() -> None:
    """Zero-ORM modules in ai/primitives, ai/harness/{context,contracts,tools,loop}, ai/memory, and ai/telemetry/chat_* (zero exemptions)."""
    primitives_targets = sorted((APP_ROOT / "ai" / "primitives").rglob("*.py"))
    context_targets = sorted((APP_ROOT / "ai" / "harness" / "context").rglob("*.py"))
    targets = [
        *primitives_targets,
        *context_targets,
        APP_ROOT / "ai" / "memory" / "ports.py",
        APP_ROOT / "ai" / "memory" / "post_turn.py",
        APP_ROOT / "ai" / "memory" / "recall_gate.py",
        APP_ROOT / "ai" / "harness" / "contracts" / "ports.py",
        APP_ROOT / "ai" / "harness" / "loop" / "termination.py",
        APP_ROOT / "ai" / "harness" / "loop" / "turn_fuse.py",
        APP_ROOT / "ai" / "harness" / "loop" / "checkpointer.py",
        APP_ROOT / "ai" / "harness" / "loop" / "turn_runner.py",
        APP_ROOT / "ai" / "harness" / "loop" / "stream_runner.py",
        APP_ROOT / "ai" / "harness" / "loop" / "react_executor.py",
        APP_ROOT / "ai" / "harness" / "subagents" / "runtime.py",
        APP_ROOT / "ai" / "harness" / "subagents" / "tree_budget.py",
        APP_ROOT / "ai" / "harness" / "tools" / "visual_blocks.py",
        APP_ROOT / "ai" / "telemetry" / "chat_trace.py",
        APP_ROOT / "ai" / "telemetry" / "chat_span_builders.py",
    ]
    violations = _collect_forbidden_imports(targets, ("app.models", "app.db"))
    assert not violations, "Wave 1/2 zero-ORM boundary violations:\n" + "\n".join(violations)
    sqlalchemy_violations = _collect_forbidden_imports(
        [
            *primitives_targets,
            *context_targets,
            APP_ROOT / "ai" / "harness" / "contracts" / "ports.py",
            APP_ROOT / "ai" / "harness" / "loop" / "turn_fuse.py",
            APP_ROOT / "ai" / "memory" / "recall_gate.py",
        ],
        ("sqlalchemy",),
    )
    assert not sqlalchemy_violations, "ai/harness/context & contracts/ports SQLAlchemy violations:\n" + "\n".join(
        sqlalchemy_violations
    )


def test_telemetry_chat_modules_have_no_upward_ai_imports() -> None:
    """ai/telemetry/chat_* must never upward-import app.ai.rag or app.ai.harness."""
    targets = [
        APP_ROOT / "ai" / "telemetry" / "chat_trace.py",
        APP_ROOT / "ai" / "telemetry" / "chat_span_builders.py",
    ]
    violations = _collect_forbidden_imports(targets, ("app.ai.rag", "app.ai.harness"))
    assert not violations, "Telemetry upward AI import violations:\n" + "\n".join(violations)


def test_ai_internal_subpackage_dag() -> None:
    """Enforce acyclic internal boundaries inside app/ai: pure leaf primitives, llm !-> harness, memory core !-> harness."""
    primitives_files = sorted((APP_ROOT / "ai" / "primitives").rglob("*.py"))
    assert primitives_files, "app/ai/primitives must exist"
    prim_violations = _collect_forbidden_imports(
        primitives_files,
        ("app.ai.harness", "app.ai.llm", "app.ai.memory", "app.ai.rag", "app.ai.packs", "app.ai.rsi", "app.ai.telemetry", "app.ai.eval"),
    )
    assert not prim_violations, "app/ai/primitives must stay a pure leaf package:\n" + "\n".join(prim_violations)

    llm_files = sorted((APP_ROOT / "ai" / "llm").rglob("*.py"))
    llm_violations = _collect_forbidden_imports(llm_files, ("app.ai.harness",))
    assert not llm_violations, "app/ai/llm must never upward-import app.ai.harness:\n" + "\n".join(llm_violations)

    dreaming_hitl_allowlist = frozenset({
        Path("ai/memory/long_term/dreaming.py"),
        Path("ai/memory/long_term/dream_batch.py"),
        Path("ai/memory/long_term/dream_induction.py"),
    })
    memory_files = sorted((APP_ROOT / "ai" / "memory").rglob("*.py"))
    mem_violations = _collect_forbidden_imports(memory_files, ("app.ai.harness",), allowlist=dreaming_hitl_allowlist)
    assert not mem_violations, "app/ai/memory core must never upward-import app.ai.harness:\n" + "\n".join(mem_violations)


def test_domains_use_harness_context_facade() -> None:
    """domains/** must not bypass app.ai.harness.{tools,loop} facades for toolset/react internals."""
    banned = ("app.ai.harness.tools.toolset", "app.ai.harness.loop.react")
    targets = sorted((APP_ROOT / "domains").rglob("*.py"))
    violations = _collect_forbidden_imports(targets, banned)
    assert not violations, "Domain facade bypass violations:\n" + "\n".join(violations)


def test_cli_package_file_size_ratchet() -> None:
    """Enforce <= 550L on every CLI module with zero legacy exemptions."""
    cli_root = SERVER_ROOT.parent / "packages" / "cli" / "interviewbuddy_cli"
    assert cli_root.is_dir(), f"CLI package root missing: {cli_root}"

    oversized: list[str] = []
    for py_file in sorted(cli_root.rglob("*.py")):
        if "__pycache__" in py_file.parts:
            continue
        rel = py_file.relative_to(cli_root).as_posix()
        line_count = len(py_file.read_text(encoding="utf-8-sig").splitlines())
        if line_count > MAX_FILE_LINES:
            oversized.append(f"{rel}: {line_count} lines > {MAX_FILE_LINES}")
    assert not oversized, "CLI files exceeding line ceiling:\n" + "\n".join(oversized)


def test_codekit_package_file_size_ratchet() -> None:
    """Enforce <= 550L on every codekit module with zero legacy exemptions."""
    codekit_root = SERVER_ROOT.parent / "packages" / "codekit" / "codekit"
    assert codekit_root.is_dir(), f"Codekit package root missing: {codekit_root}"

    scanned = 0
    oversized: list[str] = []
    for py_file in sorted(codekit_root.rglob("*.py")):
        if "__pycache__" in py_file.parts:
            continue
        scanned += 1
        rel = py_file.relative_to(codekit_root).as_posix()
        line_count = len(py_file.read_text(encoding="utf-8-sig").splitlines())
        if line_count > MAX_FILE_LINES:
            oversized.append(f"{rel}: {line_count} lines > {MAX_FILE_LINES}")
    assert scanned > 0, f"No codekit Python files discovered under {codekit_root}"
    assert not oversized, "Codekit files exceeding line ceiling:\n" + "\n".join(oversized)


def test_api_v1_file_size_ratchet() -> None:
    """Enforce <= 550L on every server/app/api/v1 module with zero legacy exemptions."""
    api_v1_root = APP_ROOT / "api" / "v1"
    assert api_v1_root.is_dir(), f"API v1 root missing: {api_v1_root}"

    oversized: list[str] = []
    for py_file in sorted(api_v1_root.rglob("*.py")):
        if "__pycache__" in py_file.parts:
            continue
        rel = py_file.relative_to(api_v1_root).as_posix()
        line_count = len(py_file.read_text(encoding="utf-8-sig").splitlines())
        if line_count > MAX_FILE_LINES:
            oversized.append(f"{rel}: {line_count} lines > {MAX_FILE_LINES}")
    assert not oversized, "API v1 files exceeding line ceiling:\n" + "\n".join(oversized)


def test_curriculum_author_uses_turn_fuse_without_magic_caps() -> None:
    """Enforce Outer-Fuse-Only on curriculum authoring: no hardcoded max_tokens or bespoke timeouts."""
    cloud_runner = APP_ROOT / "domains" / "study" / "curriculum" / "author_cloud_runner.py"
    codekit_root = SERVER_ROOT.parent / "packages" / "codekit" / "codekit"
    html_author = codekit_root / "curriculum_html_author.py"
    md_author = codekit_root / "curriculum_author_engine.py"

    cloud_src = cloud_runner.read_text(encoding="utf-8-sig")
    assert "TurnFuse" in cloud_src, "author_cloud_runner.py must govern authoring with outer TurnFuse"

    violations: list[str] = []
    for path in (cloud_runner, html_author, md_author):
        tree = ast.parse(path.read_text(encoding="utf-8-sig"))
        rel = path.relative_to(SERVER_ROOT.parent).as_posix()
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            fn_name = (
                node.func.id
                if isinstance(node.func, ast.Name)
                else (node.func.attr if isinstance(node.func, ast.Attribute) else "")
            )
            for kw in node.keywords:
                if kw.arg == "max_tokens" and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, int) and not isinstance(kw.value.value, bool):
                    violations.append(f"{rel}:{node.lineno} hardcodes max_tokens={kw.value.value}")
                if path == cloud_runner and fn_name == "complete" and kw.arg in ("timeout", "total_timeout", "first_content_timeout"):
                    if isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, (int, float)):
                        violations.append(f"{rel}:{node.lineno} hardcodes {kw.arg}={kw.value.value} outside TurnFuse")
            if fn_name in ("call_llm", "_invoke", "llm_caller") and len(node.args) >= 2:
                arg2 = node.args[1]
                if isinstance(arg2, ast.Constant) and isinstance(arg2.value, int) and not isinstance(arg2.value, bool):
                    violations.append(f"{rel}:{node.lineno} passes hardcoded max_tokens={arg2.value} to {fn_name}()")
    assert not violations, "Curriculum authoring magic caps violate Outer-Fuse-Only:\n" + "\n".join(violations)




