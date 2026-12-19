"""Static architecture & boundary tests for the 4-layer `scripts/rsi/` package."""
from __future__ import annotations

import ast
import importlib.util
import os
import shutil
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
RSI_PKG_DIR = REPO_ROOT / "scripts" / "rsi"
MAX_MODULE_LINES = 550
MAX_FACADE_LINES = 250

# Strict acyclic layer ordering: lower layer numbers MUST NEVER import higher layer numbers.
MODULE_LAYERS: dict[str, int] = {
    "client": 0,
    "ledger": 0,
    "classifiers": 1,
    "signals": 1,
    "triage_tracks": 2,
    "triage": 2,
    "gates": 3,
    "rollout": 4,
    "autopilot": 5,
    "cli": 6,
    "__init__": 7,
    "rsi_cli": 7,
}


def _iter_rsi_package_files() -> list[Path]:
    return sorted(
        p for p in RSI_PKG_DIR.glob("*.py")
        if p.is_file() and "__pycache__" not in p.parts
    )


def _extract_rsi_imports(py_file: Path) -> set[str]:
    tree = ast.parse(py_file.read_text(encoding="utf-8-sig"))
    deps: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            if node.module == "scripts.rsi":
                for alias in node.names:
                    deps.add(alias.name)
            elif node.module.startswith("scripts.rsi."):
                deps.add(node.module.split(".")[2])
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith("scripts.rsi."):
                    deps.add(alias.name.split(".")[2])
    deps.discard(py_file.stem)
    return deps


def test_rsi_package_files_respect_line_ceiling() -> None:
    oversized: list[str] = []
    for py_file in _iter_rsi_package_files():
        line_count = len(py_file.read_text(encoding="utf-8-sig").splitlines())
        if line_count > MAX_MODULE_LINES:
            oversized.append(f"{py_file.name}: {line_count} lines > {MAX_MODULE_LINES}")
    assert not oversized, "scripts/rsi modules exceeding 550-line ceiling:\n" + "\n".join(oversized)

    facade_lines = len((RSI_PKG_DIR / "rsi_cli.py").read_text(encoding="utf-8-sig").splitlines())
    assert facade_lines <= MAX_FACADE_LINES, f"rsi_cli.py facade must be <= {MAX_FACADE_LINES}L, got {facade_lines}L"


def test_rsi_package_zero_circular_imports_and_clean_layer_dag() -> None:
    graph: dict[str, set[str]] = {}
    layer_violations: list[str] = []

    for py_file in _iter_rsi_package_files():
        mod = py_file.stem
        deps = _extract_rsi_imports(py_file)
        graph[mod] = deps
        src_layer = MODULE_LAYERS.get(mod)
        if src_layer is not None and mod not in {"__init__", "rsi_cli"}:
            for dep in sorted(deps):
                dst_layer = MODULE_LAYERS.get(dep)
                if dst_layer is not None and dst_layer > src_layer:
                    layer_violations.append(f"{mod} (L{src_layer}) imports {dep} (L{dst_layer})")

    assert not layer_violations, "4-layer DAG violations in scripts/rsi:\n" + "\n".join(layer_violations)

    visiting: set[str] = set()
    visited: set[str] = set()
    cycles: list[list[str]] = []

    def _dfs(node: str, path: list[str]) -> None:
        visiting.add(node)
        for nxt in sorted(graph.get(node, ())):
            if nxt not in graph:
                continue
            if nxt in visiting:
                idx = path.index(nxt)
                cycles.append([*path[idx:], nxt])
            elif nxt not in visited:
                _dfs(nxt, [*path, nxt])
        visiting.remove(node)
        visited.add(node)

    for mod in sorted(graph):
        if mod not in visited:
            _dfs(mod, [mod])

    assert not cycles, f"Circular imports detected in scripts/rsi: {cycles}"


def test_rsi_cli_loads_cleanly_via_spec_from_file_location() -> None:
    cli_path = RSI_PKG_DIR / "rsi_cli.py"
    spec = importlib.util.spec_from_file_location("rsi_cli_boundary_probe", cli_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    for required_symbol in (
        "main",
        "build_parser",
        "TriageEngine",
        "SignalEnvelope",
        "ingest_pull_bundle",
        "is_ai_quality_bad_case",
        "resolve_workspace",
        "triage_all",
        "triage_pull_bundle",
        "triage_error_clusters",
        "triage_tool_call_clusters",
        "triage_user_feedback",
        "run_daily_autopilot",
        "evaluate_rollout_health",
        "promote_bad_cases",
        "load_ledger",
        "append_ledger_entry",
    ):
        assert hasattr(mod, required_symbol), f"Missing backward-compatible export: {required_symbol}"


def test_adr_0023_workflow_and_windows_scheduler_script_hardening(tmp_path: Path) -> None:
    assert (REPO_ROOT / "docs" / "adr" / "0023-sota-rsi-daily-flywheel.md").is_file()
    assert not (REPO_ROOT / "docs" / "adr" / "0014-sota-rsi-daily-flywheel.md").exists()
    adr_readme = (REPO_ROOT / "docs" / "adr" / "README.md").read_text(encoding="utf-8")
    assert "0023-sota-rsi-daily-flywheel.md" in adr_readme

    workflow_path = REPO_ROOT / ".github" / "workflows" / "daily-rsi-flywheel.yml"
    assert workflow_path.is_file()
    wf_text = workflow_path.read_text(encoding="utf-8")
    assert 'cron: "0 19 * * *"' in wf_text
    assert "workflow_dispatch:" in wf_text
    assert "github.event_name == 'workflow_dispatch' && format('{0}', inputs.fail_on_watchdog_breach) || 'true'" in wf_text
    assert "BLIND_HOLDOUT_MISMATCH" in wf_text
    assert "^[1-9][0-9]?$" in wf_text
    assert "CRASH_ERROR" in wf_text
    assert "github.paginate" in wf_text
    assert "!iss.pull_request" in wf_text
    assert "maxBodyLen = 60000" in wf_text
    assert 'exit "$RSI_EXIT_CODE"' in wf_text
    assert "exit ${{ steps.autopilot.outputs.exit_code }}" not in wf_text

    ps_script = REPO_ROOT / "deploy" / "ops" / "register-daily-rsi-task.ps1"
    assert ps_script.is_file()
    assert "try { [Console]::OutputEncoding" in ps_script.read_text(encoding="utf-8")
    shell = shutil.which("powershell") or shutil.which("pwsh")
    if shell and os.name == "nt":
        # Normal repo DryRun
        proc = subprocess.run(
            [shell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ps_script), "-DryRun"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert proc.returncode == 0, proc.stderr
        assert "DRY_RUN=REGISTER" in proc.stdout
        assert "InterviewBuddy-Daily-RSI-Flywheel" in proc.stdout

        # Spaced + apostrophe repo path DryRun
        weird_repo = tmp_path / "O'Brien Space Dir"
        (weird_repo / "scripts" / "rsi").mkdir(parents=True)
        (weird_repo / "scripts" / "rsi" / "rsi_cli.py").write_text("# stub\n", encoding="utf-8")
        proc_space = subprocess.run(
            [
                shell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ps_script),
                "-RepoDir", str(weird_repo), "-PythonExe", "python.exe", "-StartTime", "04:15", "-Days", "14", "-DryRun",
            ],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert proc_space.returncode == 0, proc_space.stderr
        assert "O'Brien Space Dir" in proc_space.stdout
        assert "DAYS=14" in proc_space.stdout

        # Invalid StartTime rejected by ValidatePattern
        proc_bad = subprocess.run(
            [shell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ps_script), "-StartTime", "99:99", "-DryRun"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert proc_bad.returncode != 0


def test_gate_passthrough_top_level_flags_synced_with_cli_parser() -> None:
    """Ensure `_TOP_LEVEL_VALUE_FLAGS` in `gates.py` stays synced with global value flags in `cli.build_parser()`."""
    from scripts.rsi.cli import build_parser
    from scripts.rsi.gates import _TOP_LEVEL_VALUE_FLAGS

    parser = build_parser()
    parser_value_flags = {
        opt
        for action in parser._actions
        if action.option_strings and action.nargs != 0 and "--help" not in action.option_strings
        for opt in action.option_strings
    }
    assert _TOP_LEVEL_VALUE_FLAGS == parser_value_flags
