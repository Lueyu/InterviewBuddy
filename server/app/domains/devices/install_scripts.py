"""OS-specific verified installer scripts (`/install.ps1`, `/install.sh`), self-hosted CLI tarballs, & pairing one-liners."""
from __future__ import annotations

import importlib.util
import os
from pathlib import Path
from typing import Any

try:
    from app.domains.devices.cli_artifacts import (
        ARTIFACT_FILENAMES,
        CLI_ARTIFACTS_ENV_VAR,
        DEFAULT_CONTAINER_ARTIFACTS_DIR,
        MANIFEST_FILENAME,
        build_cli_artifacts_dir,
        build_local_package_tarball,
        clear_artifact_caches,
        compute_package_source_fingerprint,
        get_edge_bundle_manifest,
        load_verified_artifacts_from_dir,
        resolve_cli_artifacts_dir,
    )
except ImportError:
    _art_path = Path(__file__).resolve().with_name("cli_artifacts.py")
    _spec = importlib.util.spec_from_file_location("_ib_cli_artifacts", _art_path)
    if _spec is None or _spec.loader is None:
        raise
    _mod = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(_mod)
    ARTIFACT_FILENAMES = _mod.ARTIFACT_FILENAMES
    CLI_ARTIFACTS_ENV_VAR = _mod.CLI_ARTIFACTS_ENV_VAR
    DEFAULT_CONTAINER_ARTIFACTS_DIR = _mod.DEFAULT_CONTAINER_ARTIFACTS_DIR
    MANIFEST_FILENAME = _mod.MANIFEST_FILENAME
    build_cli_artifacts_dir = _mod.build_cli_artifacts_dir
    build_local_package_tarball = _mod.build_local_package_tarball
    clear_artifact_caches = _mod.clear_artifact_caches
    compute_package_source_fingerprint = _mod.compute_package_source_fingerprint
    get_edge_bundle_manifest = _mod.get_edge_bundle_manifest
    load_verified_artifacts_from_dir = _mod.load_verified_artifacts_from_dir
    resolve_cli_artifacts_dir = _mod.resolve_cli_artifacts_dir

DEFAULT_PUBLIC_ORIGIN = "http://127.0.0.1:8000"
EDGE_RECONNECT_COMMAND = "interviewbuddy up"
EDGE_WAKE_URI = "interviewbuddy://reconnect"
CLI_REGISTRY_PUBLISHED_ENV_VAR = "IB_CLI_REGISTRY_PUBLISHED"
CLI_PYPI_PUBLISHED_ENV_VAR = "IB_CLI_PYPI_PUBLISHED"
CLI_NPM_PUBLISHED_ENV_VAR = "IB_CLI_NPM_PUBLISHED"


def _is_truthy_env(var_name: str) -> bool:
    return os.environ.get(var_name, "").strip().lower() in {"1", "true", "yes"}


def is_cli_pypi_published() -> bool:
    """Only advertise PyPI/uv install commands after the PyPI packages are verified live."""
    return _is_truthy_env(CLI_PYPI_PUBLISHED_ENV_VAR) or _is_truthy_env(CLI_REGISTRY_PUBLISHED_ENV_VAR)


def is_cli_npm_published() -> bool:
    """Only advertise npm/npx install commands after the npm launcher is verified live."""
    return _is_truthy_env(CLI_NPM_PUBLISHED_ENV_VAR) or _is_truthy_env(CLI_REGISTRY_PUBLISHED_ENV_VAR)


def is_cli_registry_published() -> bool:
    """Only advertise public npm/PyPI commands after the packages are verified live."""
    return is_cli_pypi_published() or is_cli_npm_published()


def normalize_server_origin(raw_origin: str | None) -> str:
    cleaned = str(raw_origin or "").strip().rstrip("/")
    return cleaned or DEFAULT_PUBLIC_ORIGIN


def build_pairing_commands(*, pairing_code: str, server_origin: str | None = None) -> dict[str, Any]:
    """Build verified Windows PowerShell 5.1 (`;`) and POSIX (`&&`) install + pair + daemon commands.

    Both one-liners invoke the explicitly located installed executable path so a clean shell whose
    `PATH` does not contain `~/.local/bin` (or that has an older binary earlier on `PATH`) always
    runs the freshly installed CLI.
    """
    origin = normalize_server_origin(server_origin)
    code = str(pairing_code).strip()
    cli_pair = f"interviewbuddy pair {code} --server {origin}"
    cli_powershell = (
        f"irm {origin}/install.ps1 | iex; "
        f"if ($?) {{ "
        f"$IbBin = if ($env:IB_BIN_DIR) {{ $env:IB_BIN_DIR }} else {{ Join-Path $HOME '.local\\bin' }}; "
        f"$IbExe = Join-Path $IbBin 'interviewbuddy.cmd'; "
        f"Set-Alias -Name interviewbuddy -Value $IbExe; "
        f"interviewbuddy pair {code} --server {origin}; "
        f"if ($LASTEXITCODE -eq 0) {{ interviewbuddy daemon start }} "
        f"}}"
    )
    cli_posix = (
        f"curl -fsSL {origin}/install.sh | sh && "
        f'"${{IB_BIN_DIR:-$HOME/.local/bin}}"/interviewbuddy pair {code} --server {origin} && '
        f'"${{IB_BIN_DIR:-$HOME/.local/bin}}"/interviewbuddy daemon start'
    )
    pypi_live = is_cli_pypi_published()
    npm_live = is_cli_npm_published()
    out: dict[str, Any] = {
        "server_url": origin,
        "cli_command": cli_pair,
        "cli_command_powershell": cli_powershell,
        "cli_command_posix": cli_posix,
        "cli_reconnect_command": EDGE_RECONNECT_COMMAND,
        "wake_uri": EDGE_WAKE_URI,
        "registry_published": pypi_live or npm_live,
    }
    if npm_live:
        out["cli_command_npx"] = (
            f"npx -y interviewbuddy pair {code} --server {origin}\n"
            f"npx -y interviewbuddy up"
        )
    if pypi_live:
        out["cli_command_uvx"] = (
            f"uv tool install --upgrade interviewbuddy-cli\n"
            f"interviewbuddy pair {code} --server {origin}\n"
            f"interviewbuddy up"
        )
    return out


def render_install_ps1(*, server_origin: str | None = None) -> str:
    """Render pure Windows PowerShell 5.1 installer script (strictly zero `&&` or `||` tokens)."""
    origin = normalize_server_origin(server_origin)
    return f"""# InterviewBuddy v3 Host-Native Edge CLI Installer (Windows PowerShell 5.1+)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

$DefaultServer = '{origin}'
$ServerUrl = if ($env:IB_SERVER_URL) {{ $env:IB_SERVER_URL.TrimEnd('/') }} else {{ $DefaultServer }}
$IbHome = if ($env:IB_HOME) {{ $env:IB_HOME }} else {{ Join-Path $HOME '.interviewbuddy' }}
$VenvDir = Join-Path $IbHome 'venv'
$BinDir = if ($env:IB_BIN_DIR) {{ $env:IB_BIN_DIR }} else {{ Join-Path $HOME '.local\\bin' }}

New-Item -ItemType Directory -Force -Path $IbHome | Out-Null
New-Item -ItemType Directory -Force -Path $BinDir | Out-Null

$PythonExe = $null
$PrevEap = $ErrorActionPreference
$ErrorActionPreference = 'Continue'
if (Get-Command py -ErrorAction SilentlyContinue) {{
    & py -3.12 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 12) else 1)" *> $null
    if ($LASTEXITCODE -eq 0) {{
        $PythonExe = 'py'
        $PythonArgs = @('-3.12')
    }}
}}
if (-not $PythonExe -and (Get-Command python -ErrorAction SilentlyContinue)) {{
    & python -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 12) else 1)" *> $null
    if ($LASTEXITCODE -eq 0) {{
        $PythonExe = 'python'
        $PythonArgs = @()
    }}
}}
$ErrorActionPreference = $PrevEap
if (-not $PythonExe) {{
    throw 'Python 3.12+ is required to install interviewbuddy-cli. Install Python 3.12 from https://www.python.org/downloads/'
}}

$BasePythonPath = (& $PythonExe @PythonArgs -c "import sys; print(sys.executable)").Trim()
$VenvPython = Join-Path $VenvDir 'Scripts\\python.exe'
$UsedSystemSiteFallback = $false
if (-not (Test-Path $VenvPython)) {{
    $PrevEap = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    & $PythonExe @PythonArgs -m venv $VenvDir *> $null
    $VenvExit = $LASTEXITCODE
    $ErrorActionPreference = $PrevEap
    if ($VenvExit -ne 0) {{
        if (Test-Path $VenvDir) {{ Remove-Item -Recurse -Force $VenvDir }}
        & $PythonExe @PythonArgs -m venv --without-pip --system-site-packages $VenvDir
        if ($LASTEXITCODE -ne 0) {{
            throw 'Failed to create isolated InterviewBuddy virtual environment.'
        }}
        $UsedSystemSiteFallback = $true
    }}
}}

$CodekitSpec = $env:IB_CLI_CODEKIT_SPEC
$PackageSpec = $env:IB_CLI_PACKAGE_SPEC
if (-not $PackageSpec) {{
    $PkgsRoot = Join-Path $IbHome 'pkgs'
    New-Item -ItemType Directory -Force -Path $PkgsRoot | Out-Null
    $ManifestJson = Join-Path $PkgsRoot 'edge-bundle-manifest.json'
    $CkTar = Join-Path $PkgsRoot 'interviewbuddy-codekit.tar.gz'
    $CliTar = Join-Path $PkgsRoot 'interviewbuddy-cli.tar.gz'
    Invoke-WebRequest -Uri "$ServerUrl/downloads/edge-bundle-manifest.json" -OutFile $ManifestJson -UseBasicParsing
    Invoke-WebRequest -Uri "$ServerUrl/downloads/interviewbuddy-codekit.tar.gz" -OutFile $CkTar -UseBasicParsing
    Invoke-WebRequest -Uri "$ServerUrl/downloads/interviewbuddy-cli.tar.gz" -OutFile $CliTar -UseBasicParsing
    $ExtractPy = "import hashlib, json, pathlib, shutil, sys, tarfile; root = pathlib.Path(sys.argv[1]); manifest = json.loads(pathlib.Path(sys.argv[2]).read_text(encoding='utf-8'));`nfor name, tar_p in (('codekit', sys.argv[3]), ('cli', sys.argv[4])):`n    expected = str(manifest.get(name + '_tarball_sha256') or '').lower()`n    actual = hashlib.sha256(pathlib.Path(tar_p).read_bytes()).hexdigest().lower()`n    if len(expected) != 64 or actual != expected:`n        raise SystemExit('SHA-256 mismatch for ' + name + ': expected ' + expected + ', got ' + actual)`n    dst = root / name`n    if dst.exists(): shutil.rmtree(dst)`n    with tarfile.open(tar_p, 'r:gz') as tf: tf.extractall(root, filter='data')"
    & $PythonExe @PythonArgs -c $ExtractPy $PkgsRoot $ManifestJson $CkTar $CliTar
    if ($LASTEXITCODE -ne 0) {{
        throw 'Failed to verify or extract self-hosted InterviewBuddy CLI bundles.'
    }}
    $CodekitSpec = Join-Path $PkgsRoot 'codekit'
    $PackageSpec = Join-Path $PkgsRoot 'cli'
}}

$PipInstalled = $false
$PrevEap = $ErrorActionPreference
$ErrorActionPreference = 'Continue'
& $VenvPython -c "import ssl, ctypes" *> $null
$VenvDllOk = ($LASTEXITCODE -eq 0)
$ErrorActionPreference = $PrevEap

if ($VenvDllOk) {{
    $DepsReady = $false
    $PrevEap = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    & $VenvPython -c "import httpx, rich, pydantic, websockets" *> $null
    if ($LASTEXITCODE -eq 0) {{
        $DepsReady = $true
    }}
    $ErrorActionPreference = $PrevEap

    $PipArgs = @('-m', 'pip', 'install', '--disable-pip-version-check')
    if ($DepsReady -and -not $env:IB_PIP_FIND_LINKS) {{
        $PipArgs += @('--no-deps', '--force-reinstall')
    }} else {{
        $PipArgs += @('--upgrade', '--force-reinstall')
        if ($env:IB_PIP_FIND_LINKS) {{
            $PipArgs += @('--find-links', $env:IB_PIP_FIND_LINKS)
        }}
    }}
    if ($CodekitSpec) {{
        $PipArgs += @($CodekitSpec)
    }}
    $PipArgs += @($PackageSpec)
    $PrevEap = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    & $VenvPython @PipArgs
    $PipExit = $LASTEXITCODE
    if ($PipExit -ne 0 -and $DepsReady) {{
        $FallbackArgs = @('-m', 'pip', 'install', '--disable-pip-version-check', '--upgrade', '--force-reinstall')
        if ($CodekitSpec) {{ $FallbackArgs += @($CodekitSpec) }}
        $FallbackArgs += @($PackageSpec)
        & $VenvPython @FallbackArgs
        $PipExit = $LASTEXITCODE
    }}
    $ErrorActionPreference = $PrevEap
    if ($PipExit -eq 0) {{
        $PipInstalled = $true
    }}
}}

$TargetExe = Join-Path $VenvDir 'Scripts\\interviewbuddy.exe'
$ShimCmd = Join-Path $BinDir 'interviewbuddy.cmd'
if ($PipInstalled -and (Test-Path $TargetExe)) {{
    $ShimBody = "@echo off`r`n`"$TargetExe`" %*`r`n"
}} elseif (Test-Path $PackageSpec) {{
    $PyPaths = @((Resolve-Path $PackageSpec).Path)
    if ($CodekitSpec -and (Test-Path $CodekitSpec)) {{
        $PyPaths += @((Resolve-Path $CodekitSpec).Path)
    }}
    $JoinedPyPath = ($PyPaths -join ';')
    $ShimBody = "@echo off`r`nset `"PYTHONPATH=$JoinedPyPath;%PYTHONPATH%`"`r`n`"$BasePythonPath`" -m interviewbuddy_cli.main %*`r`n"
}} else {{
    throw "Failed to install package: $PackageSpec"
}}
Set-Content -LiteralPath $ShimCmd -Value $ShimBody -Encoding Ascii
if (-not (Test-Path $ShimCmd)) {{
    throw "Installed CLI shim missing: $ShimCmd"
}}

$FilteredPath = ($env:PATH -split ';') | Where-Object {{ $_ -ne '' -and $_ -ne $BinDir }}
$env:PATH = (@($BinDir) + @($FilteredPath)) -join ';'
Set-Alias -Name interviewbuddy -Value $ShimCmd

if ($env:IB_SKIP_USER_PATH -ne '1' -and -not $env:PYTEST_CURRENT_TEST) {{
    $PrevEap = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {{
        $UserPath = [Environment]::GetEnvironmentVariable('Path', 'User')
        $UserParts = @()
        if ($UserPath) {{
            $UserParts = @($UserPath -split ';' | Where-Object {{ $_ -ne '' }})
        }}
        $HasBin = $false
        foreach ($Part in $UserParts) {{
            if ($Part.TrimEnd('\\').ToLowerInvariant() -eq $BinDir.TrimEnd('\\').ToLowerInvariant()) {{
                $HasBin = $true
                break
            }}
        }}
        if (-not $HasBin) {{
            $NextUserPath = (@($BinDir) + $UserParts) -join ';'
            [Environment]::SetEnvironmentVariable('Path', $NextUserPath, 'User')
        }}
    }} catch {{
        # Non-fatal if restricted enterprise policy blocks User PATH updates
    }}
    $ErrorActionPreference = $PrevEap
}}

$PrevEap = $ErrorActionPreference
$ErrorActionPreference = 'Continue'
& $ShimCmd daemon install-uri-handler *> $null
$ErrorActionPreference = $PrevEap

Write-Host "[InterviewBuddy] Installed CLI -> $ShimCmd (server: $ServerUrl)" -ForegroundColor Green

if ($env:IB_PAIR_CODE) {{
    & $ShimCmd pair $env:IB_PAIR_CODE --server $ServerUrl
    if ($LASTEXITCODE -ne 0) {{
        throw 'Device pairing failed.'
    }}
    & $ShimCmd daemon restart
    if ($LASTEXITCODE -ne 0) {{
        throw 'Failed to start InterviewBuddy Edge daemon.'
    }}
}} else {{
    $PrevEap = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    $StatusJson = (& $ShimCmd daemon status 2>$null) -join "`n"
    $ErrorActionPreference = $PrevEap
    if ($StatusJson -match '"running"\\s*:\\s*true') {{
        Write-Host '[InterviewBuddy] Active daemon detected; restarting to apply updated CLI...' -ForegroundColor Cyan
        & $ShimCmd daemon restart | Out-Null
    }}
}}
"""


def render_install_sh(*, server_origin: str | None = None) -> str:
    """Render POSIX `sh`/`bash` installer script for macOS & Linux."""
    origin = normalize_server_origin(server_origin)
    return f"""#!/usr/bin/env sh
# InterviewBuddy v3 Host-Native Edge CLI Installer (POSIX sh / bash / zsh)
set -eu

DEFAULT_SERVER="{origin}"
SERVER_URL="${{IB_SERVER_URL:-$DEFAULT_SERVER}}"
IB_HOME_DIR="${{IB_HOME:-$HOME/.interviewbuddy}}"
VENV_DIR="$IB_HOME_DIR/venv"
BIN_DIR="${{IB_BIN_DIR:-$HOME/.local/bin}}"

mkdir -p "$IB_HOME_DIR" "$BIN_DIR"

PYTHON_BIN=""
for candidate in python3.12 python3 python; do
    if command -v "$candidate" >/dev/null 2>&1; then
        if "$candidate" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 12) else 1)' >/dev/null 2>&1; then
            PYTHON_BIN="$candidate"
            break
        fi
    fi
done

if [ -z "$PYTHON_BIN" ]; then
    echo "Error: Python 3.12+ is required to install interviewbuddy-cli." >&2
    exit 1
fi

if [ ! -x "$VENV_DIR/bin/python" ]; then
    "$PYTHON_BIN" -m venv "$VENV_DIR"
fi

if [ -n "${{IB_CLI_PACKAGE_SPEC:-}}" ]; then
    if [ -n "${{IB_CLI_CODEKIT_SPEC:-}}" ]; then
        "$VENV_DIR/bin/python" -m pip install --disable-pip-version-check --upgrade "$IB_CLI_CODEKIT_SPEC" "$IB_CLI_PACKAGE_SPEC"
    else
        "$VENV_DIR/bin/python" -m pip install --disable-pip-version-check --upgrade "$IB_CLI_PACKAGE_SPEC"
    fi
else
    PKGS_DIR="$IB_HOME_DIR/pkgs"
    mkdir -p "$PKGS_DIR"
    curl -fsSL "$SERVER_URL/downloads/edge-bundle-manifest.json" -o "$PKGS_DIR/edge-bundle-manifest.json"
    curl -fsSL "$SERVER_URL/downloads/interviewbuddy-codekit.tar.gz" -o "$PKGS_DIR/interviewbuddy-codekit.tar.gz"
    curl -fsSL "$SERVER_URL/downloads/interviewbuddy-cli.tar.gz" -o "$PKGS_DIR/interviewbuddy-cli.tar.gz"
    "$PYTHON_BIN" -c 'import hashlib, json, pathlib, shutil, sys, tarfile; root = pathlib.Path(sys.argv[1]); manifest = json.loads(pathlib.Path(sys.argv[2]).read_text(encoding="utf-8"));
for name, tar_p in (("codekit", sys.argv[3]), ("cli", sys.argv[4])):
    expected = str(manifest.get(name + "_tarball_sha256") or "").lower()
    actual = hashlib.sha256(pathlib.Path(tar_p).read_bytes()).hexdigest().lower()
    if len(expected) != 64 or actual != expected:
        raise SystemExit("SHA-256 mismatch for " + name + ": expected " + expected + ", got " + actual)
    dst = root / name
    if dst.exists(): shutil.rmtree(dst)
    with tarfile.open(tar_p, "r:gz") as tf: tf.extractall(root, filter="data")' "$PKGS_DIR" "$PKGS_DIR/edge-bundle-manifest.json" "$PKGS_DIR/interviewbuddy-codekit.tar.gz" "$PKGS_DIR/interviewbuddy-cli.tar.gz"
    if "$VENV_DIR/bin/python" -c "import httpx, rich, pydantic, websockets" >/dev/null 2>&1; then
        "$VENV_DIR/bin/python" -m pip install --disable-pip-version-check --no-deps --force-reinstall "$PKGS_DIR/codekit" "$PKGS_DIR/cli" || \
        "$VENV_DIR/bin/python" -m pip install --disable-pip-version-check --upgrade --force-reinstall "$PKGS_DIR/codekit" "$PKGS_DIR/cli"
    else
        "$VENV_DIR/bin/python" -m pip install --disable-pip-version-check --upgrade --force-reinstall "$PKGS_DIR/codekit" "$PKGS_DIR/cli"
    fi
fi

INSTALLED_BIN="$BIN_DIR/interviewbuddy"
ln -sf "$VENV_DIR/bin/interviewbuddy" "$INSTALLED_BIN"
if [ ! -x "$INSTALLED_BIN" ]; then
    INSTALLED_BIN="$VENV_DIR/bin/interviewbuddy"
fi
if [ ! -x "$INSTALLED_BIN" ]; then
    echo "Error: installed interviewbuddy executable not found at $BIN_DIR/interviewbuddy." >&2
    exit 1
fi

printf '[InterviewBuddy] Installed CLI -> %s (server: %s)\\n' "$INSTALLED_BIN" "$SERVER_URL"
"$INSTALLED_BIN" daemon install-uri-handler >/dev/null 2>&1 || true
case ":${{PATH:-}}:" in
    *":$BIN_DIR:"*) ;;
    *) printf '[InterviewBuddy] Tip: add %s to your shell PATH, or invoke "%s" directly.\\n' "$BIN_DIR" "$INSTALLED_BIN" ;;
esac

if [ -n "${{IB_PAIR_CODE:-}}" ]; then
    "$INSTALLED_BIN" pair "$IB_PAIR_CODE" --server "$SERVER_URL" && "$INSTALLED_BIN" daemon restart
else
    if "$INSTALLED_BIN" daemon status 2>/dev/null | grep -Eq '"running"[[:space:]]*:[[:space:]]*true'; then
        printf '[InterviewBuddy] Active daemon detected; restarting to apply updated CLI...\\n'
        "$INSTALLED_BIN" daemon restart >/dev/null 2>&1 || true
    fi
fi
"""


__all__ = [
    "ARTIFACT_FILENAMES",
    "CLI_ARTIFACTS_ENV_VAR",
    "CLI_NPM_PUBLISHED_ENV_VAR",
    "CLI_PYPI_PUBLISHED_ENV_VAR",
    "CLI_REGISTRY_PUBLISHED_ENV_VAR",
    "DEFAULT_CONTAINER_ARTIFACTS_DIR",
    "DEFAULT_PUBLIC_ORIGIN",
    "EDGE_RECONNECT_COMMAND",
    "EDGE_WAKE_URI",
    "MANIFEST_FILENAME",
    "build_cli_artifacts_dir",
    "build_local_package_tarball",
    "build_pairing_commands",
    "clear_artifact_caches",
    "compute_package_source_fingerprint",
    "get_edge_bundle_manifest",
    "is_cli_npm_published",
    "is_cli_pypi_published",
    "is_cli_registry_published",
    "load_verified_artifacts_from_dir",
    "normalize_server_origin",
    "render_install_ps1",
    "render_install_sh",
    "resolve_cli_artifacts_dir",
]
