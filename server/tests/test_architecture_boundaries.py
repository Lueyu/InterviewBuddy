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


def test_acyclic_layer_dependencies() -> None:
    violations: list[str] = []
    for py_file in _iter_managed_py_files():
        rel = py_file.relative_to(APP_ROOT)
        top_layer = rel.parts[0]
        banned = FORBIDDEN_PREFIXES.get(top_layer, ())
        if not banned:
            continue
        tree = ast.parse(py_file.read_text(encoding="utf-8-sig"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                mod = node.module
                if any(mod == b or mod.startswith(f"{b}.") for b in banned):
                    violations.append(f"{rel} imports forbidden {mod}")
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    mod = alias.name
                    if any(mod == b or mod.startswith(f"{b}.") for b in banned):
                        violations.append(f"{rel} imports forbidden {mod}")
    assert not violations, "Layer dependency violations:\n" + "\n".join(violations)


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
    )
    still_present = [str(p.relative_to(APP_ROOT)) for p in removed_modules if p.exists()]
    assert not still_present, f"Legacy tool/trigger modules must be removed: {still_present}"

