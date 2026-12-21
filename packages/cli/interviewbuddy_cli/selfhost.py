"""T2 self-hosted loopback bootstrap (`interviewbuddy selfhost up / down / status`)."""
from __future__ import annotations

import base64
import os
import secrets
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import time
import webbrowser
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from interviewbuddy_cli.keychain import KeychainStore
from interviewbuddy_cli.state_db import ensure_ib_layout, load_config, save_config

LOOPBACK_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "localhost", "::1"})
_SENSITIVE_KEYS: frozenset[str] = frozenset(
    {"API_TOKEN", "POSTGRES_PASSWORD", "DATABASE_URL", "INTERVIEWBUDDY_SECRETS_KEY", "device_token"}
)


def validate_loopback_url(url: str, *, label: str = "url") -> str:
    """Validate that a self-hosted service URL uses HTTP(S) on a loopback address."""
    cleaned = url.strip().rstrip("/")
    parsed = urlsplit(cleaned)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError(f"Invalid {label}: {url!r}")
    host = (parsed.hostname or "").lower()
    if host not in LOOPBACK_HOSTS:
        raise ValueError(
            f"Self-hosted {label} must bind to a loopback host (127.0.0.1/localhost/::1), got {host!r}"
        )
    return cleaned


def _parse_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        if key:
            values[key] = val
    return values


def _restrict_private_path(path: Path) -> None:
    if os.name == "nt":
        shell = shutil.which("pwsh") or shutil.which("powershell.exe")
        if shell is None:
            sys_root = os.environ.get("SystemRoot")
            if sys_root:
                candidate = Path(sys_root) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
                if candidate.is_file():
                    shell = str(candidate)
        if shell is None:
            raise RuntimeError("Private self-host env ACL requires PowerShell on Windows")
        script = r"""
$ErrorActionPreference = 'Stop'
Import-Module (Join-Path $PSHOME 'Modules/Microsoft.PowerShell.Security/Microsoft.PowerShell.Security.psd1')
$path = $env:INTERVIEWBUDDY_PRIVATE_PATH
$sid = [Security.Principal.WindowsIdentity]::GetCurrent().User
$item = Get-Item -LiteralPath $path
$info = if ($item.PSIsContainer) { [IO.DirectoryInfo]::new($path) } else { [IO.FileInfo]::new($path) }
$acl = if ($PSVersionTable.PSEdition -eq 'Core') { [IO.FileSystemAclExtensions]::GetAccessControl($info, [Security.AccessControl.AccessControlSections]::Access) } else { $info.GetAccessControl([Security.AccessControl.AccessControlSections]::Access) }
$acl.SetAccessRuleProtection($true, $false)
foreach ($old in @($acl.GetAccessRules($true, $false, [Security.Principal.SecurityIdentifier]))) { $acl.RemoveAccessRuleSpecific($old) }
$rule = if ($item.PSIsContainer) {
    [Security.AccessControl.FileSystemAccessRule]::new($sid, 'FullControl', 'ContainerInherit,ObjectInherit', 'None', 'Allow')
} else { [Security.AccessControl.FileSystemAccessRule]::new($sid, 'FullControl', 'Allow') }
$acl.AddAccessRule($rule)
if ($PSVersionTable.PSEdition -eq 'Core') { [IO.FileSystemAclExtensions]::SetAccessControl($info, $acl) } else { $info.SetAccessControl($acl) }
$actual = Get-Acl -LiteralPath $path
$rules = @($actual.GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier]))
if (-not $actual.AreAccessRulesProtected -or $actual.GetOwner([Security.Principal.SecurityIdentifier]).Value -ne $sid.Value -or $rules.Count -ne 1 -or $rules[0].IdentityReference.Value -ne $sid.Value -or $rules[0].IsInherited -or $rules[0].AccessControlType -ne 'Allow' -or $rules[0].FileSystemRights -ne 'FullControl') { throw 'Private self-host env ACL could not be verified' }
"""
        env = dict(os.environ, INTERVIEWBUDDY_PRIVATE_PATH=str(path.resolve()))
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        res = subprocess.run(
            [shell, "-NoProfile", "-NonInteractive", "-Command", script],
            env=env,
            capture_output=True,
            creationflags=creationflags,
            shell=False,
        )
        if res.returncode != 0:
            raise RuntimeError("Private self-host env ACL could not be verified")
    else:
        os.chmod(path, 0o700 if path.is_dir() else 0o600)
        if stat.S_IMODE(path.stat().st_mode) & 0o077:
            raise RuntimeError("Private self-host env permissions could not be verified")


def resolve_selfhost_env_path(
    env_file: Path | str | None = None,
    *,
    ib_home: Path | str | None = None,
) -> Path:
    if env_file is not None:
        return Path(env_file).expanduser().resolve()
    return ensure_ib_layout(ib_home) / ".env.selfhost"


def ensure_selfhost_env(
    env_file: Path | str,
    *,
    hardened: bool = False,
    pg_port: int = 5432,
    api_port: int = 8000,
    web_port: int = 5173,
) -> dict[str, str]:
    """Idempotently create an ACL-protected loopback `.env.selfhost`, preserving any existing file."""
    target = Path(env_file).expanduser().resolve()
    if target.exists():
        return _parse_env_file(target)

    target.parent.mkdir(parents=True, exist_ok=True)
    api_token = secrets.token_urlsafe(32)
    pg_password = secrets.token_hex(24)
    secrets_key = base64.urlsafe_b64encode(secrets.token_bytes(32)).decode("ascii")
    security_profile = "hardened" if hardened else "oss_local"
    db_url = f"postgresql+asyncpg://careerpilot:{pg_password}@postgres:5432/careerpilot"
    body = (
        f"DEPLOYMENT_PROFILE=self_hosted\n"
        f"APP_SECURITY_PROFILE={security_profile}\n"
        f"API_TOKEN={api_token}\n"
        f"POSTGRES_PASSWORD={pg_password}\n"
        f"DATABASE_URL={db_url}\n"
        f"INTERVIEWBUDDY_SECRETS_KEY={secrets_key}\n"
        f"PG_HOST_PORT=127.0.0.1:{int(pg_port)}\n"
        f"API_HOST_PORT=127.0.0.1:{int(api_port)}\n"
        f"WEB_HOST_PORT=127.0.0.1:{int(web_port)}\n"
    )

    staging = Path(tempfile.mkdtemp(prefix=".selfhost-env-", dir=target.parent))
    temp_file = staging / ".env.selfhost"
    try:
        _restrict_private_path(staging)
        fd = os.open(temp_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        os.close(fd)
        _restrict_private_path(temp_file)
        with temp_file.open("w", encoding="utf-8", newline="\n") as handle:
            handle.write(body)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.link(temp_file, target)
        except FileExistsError:
            pass
    finally:
        temp_file.unlink(missing_ok=True)
        staging.rmdir()

    return _parse_env_file(target)


def find_compose_file(project_dir: Path | str | None = None) -> Path:
    if project_dir is not None:
        candidate = Path(project_dir).expanduser().resolve() / "docker-compose.yml"
        if candidate.is_file():
            return candidate
        raise FileNotFoundError(f"docker-compose.yml not found in {project_dir}")
    for base in (Path.cwd().resolve(), *Path.cwd().resolve().parents, Path(__file__).resolve().parents[3]):
        candidate = base / "docker-compose.yml"
        if candidate.is_file():
            return candidate
    raise FileNotFoundError("Could not locate docker-compose.yml; pass --project-dir")


def _run_subprocess(
    argv: list[str],
    *,
    env: Mapping[str, str] | None = None,
    cwd: Path | None = None,
) -> tuple[int, str, str]:
    merged_env = dict(os.environ)
    if env:
        merged_env.update(env)
    from interviewbuddy_cli.win_proc import subprocess_no_window_kwargs

    proc = subprocess.run(
        argv,
        cwd=str(cwd) if cwd else None,
        env=merged_env,
        capture_output=True,
        text=True,
        shell=False,
        **subprocess_no_window_kwargs(subprocess),
    )
    return proc.returncode, proc.stdout, proc.stderr


def _spawn_detached_agent(ib_home: Path, _server_url: str) -> int:
    log_path = ib_home / "logs" / "agent.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    from interviewbuddy_cli.win_proc import (
        resolve_silent_python_executable,
        win_background_daemon_flags,
        win_hidden_startupinfo,
    )

    silent_exe = resolve_silent_python_executable(sys.executable)
    cmd = [silent_exe, "-m", "interviewbuddy_cli.main", "--ib-home", str(ib_home), "daemon", "start", "--foreground"]
    kwargs: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "shell": False,
        "close_fds": True,
    }
    if sys.platform == "win32":
        kwargs["creationflags"] = win_background_daemon_flags(subprocess)
        hidden_si = win_hidden_startupinfo(subprocess)
        if hidden_si is not None:
            kwargs["startupinfo"] = hidden_si
    else:
        kwargs["start_new_session"] = True
    with log_path.open("a", encoding="utf-8") as log_handle:
        kwargs["stdout"] = log_handle
        kwargs["stderr"] = log_handle
        proc = subprocess.Popen(cmd, **kwargs)
    return int(proc.pid)


def build_mcp_instructions(server_url: str) -> tuple[dict[str, str], str]:
    base = server_url.rstrip("/")
    http_url = f"{base}/mcp"
    stdio_cmd = "python -m app.entrypoints.mcp_stdio --client-name claude-code-local"
    claude_http_cmd = (
        f'claude mcp add --transport http interviewbuddy {http_url} '
        '--header "Authorization: Bearer <ib_mcp_token>"'
    )
    text = (
        "MCP setup (mint scoped token via Web Settings or POST /api/v1/mcp/tokens):\n"
        f"  - Local stdio : {stdio_cmd}\n"
        f"  - Stream HTTP : {http_url}\n"
        f"  - Claude Code : {claude_http_cmd}"
    )
    return {"stdio": stdio_cmd, "http_url": http_url, "claude_http_command": claude_http_cmd}, text


def _port_from_url(url: str, default_port: int) -> int:
    parsed = urlsplit(url)
    return int(parsed.port or default_port)


def _derive_web_url(web_url: str | None, env_values: Mapping[str, str]) -> str:
    if web_url is not None:
        return validate_loopback_url(web_url, label="web_url")
    host_port = (env_values.get("WEB_HOST_PORT") or "127.0.0.1:5173").strip()
    if ":" in host_port:
        host, port = host_port.rsplit(":", 1)
        if host in LOOPBACK_HOSTS:
            return validate_loopback_url(f"http://{host}:{port}", label="web_url")
    return "http://127.0.0.1:5173"


def _compose_env(env_values: Mapping[str, str], *, hardened: bool) -> dict[str, str]:
    security_profile = "hardened" if hardened else (env_values.get("APP_SECURITY_PROFILE") or "oss_local")
    return {
        "DEPLOYMENT_PROFILE": "self_hosted",
        "APP_SECURITY_PROFILE": security_profile,
    }


def _wait_for_readyz(http: httpx.Client, base: str, wait_seconds: float) -> None:
    deadline = time.monotonic() + max(0.5, wait_seconds)
    while time.monotonic() <= deadline:
        try:
            resp = http.get("/readyz")
            if resp.status_code == 200 and resp.json().get("ok"):
                return
        except Exception:
            pass
        time.sleep(0.2)
    raise RuntimeError(f"Self-hosted server did not become ready at {base}/readyz")


def _initiate_pairing_code(http: httpx.Client, api_token: str) -> str:
    headers = {"X-API-Token": api_token}
    resp = http.post("/api/v1/devices/pair/start", headers=headers, json={"byok_sync_consented": False})
    if resp.status_code == 404:
        http.post("/api/v1/settings/workspaces/personal", headers=headers).raise_for_status()
        resp = http.post("/api/v1/devices/pair/start", headers=headers, json={"byok_sync_consented": False})
    resp.raise_for_status()
    code = str(resp.json().get("pairing_code") or "").strip()
    if not code:
        raise RuntimeError("Server returned an empty pairing_code from /api/v1/devices/pair/start")
    return code


def run_selfhost_up(
    *,
    server_url: str = "http://127.0.0.1:8000",
    web_url: str | None = None,
    ib_home: Path | str | None = None,
    env_file: Path | str | None = None,
    project_dir: Path | str | None = None,
    pairing_code: str | None = None,
    hardened: bool = False,
    start_agent: bool = True,
    open_browser: bool = False,
    device_name: str | None = None,
    compose_runner: Callable[[], None] | None = None,
    command_runner: Callable[..., tuple[int, str, str]] | None = None,
    agent_starter: Callable[[Path, str], Any] | None = None,
    browser_opener: Callable[[str], Any] | None = None,
    client: httpx.Client | None = None,
    keychain: KeychainStore | None = None,
    wait_seconds: float = 60.0,
) -> dict[str, Any]:
    """Bootstrap self-hosted stack, wait for /readyz, pair host CLI, start agent, and print MCP setup."""
    base = validate_loopback_url(server_url, label="server_url")
    if web_url is not None:
        validate_loopback_url(web_url, label="web_url")

    root = ensure_ib_layout(ib_home)
    env_path = resolve_selfhost_env_path(env_file, ib_home=root)
    env_existed = env_path.exists()
    env_values = ensure_selfhost_env(
        env_path,
        hardened=hardened,
        api_port=_port_from_url(base, 8000),
        web_port=_port_from_url(web_url, 5173) if web_url else 5173,
    )
    resolved_web = _derive_web_url(web_url, env_values)

    if compose_runner is not None:
        compose_runner()
    else:
        compose_file = find_compose_file(project_dir)
        runner = command_runner or _run_subprocess
        rc, _out, err = runner(
            ["docker", "compose", "--env-file", str(env_path), "-f", str(compose_file), "up", "-d", "--build"],
            env=_compose_env(env_values, hardened=hardened),
            cwd=compose_file.parent,
        )
        if rc != 0:
            raise RuntimeError(f"docker compose up failed (exit {rc}): {err.strip()}")

    own_client = client is None
    http = client or httpx.Client(base_url=base, timeout=10.0)
    try:
        _wait_for_readyz(http, base, wait_seconds)

        code = (pairing_code or "").strip()
        if not code:
            api_token = (env_values.get("API_TOKEN") or os.environ.get("API_TOKEN") or "").strip()
            if not api_token:
                raise RuntimeError("Missing API_TOKEN or pairing_code to initiate self-host device pairing")
            code = _initiate_pairing_code(http, api_token)

        target_name = (device_name or socket.gethostname() or "SelfHost-Local").strip()[:120]
        r_pair = http.post(
            "/api/v1/devices/pair/complete",
            json={"code": code, "device_name": target_name, "client_type": "cli", "capabilities": ["codekit", "git"]},
        )
        r_pair.raise_for_status()
        paired_raw = r_pair.json()

        kc = keychain or KeychainStore(fallback_path=root / ".credentials")
        kc.set_secret("device_token", paired_raw["device_token"])
        cfg = load_config(root)
        save_config(
            root,
            {
                **cfg,
                "server_url": base,
                "device_id": paired_raw["device_id"],
                "device_name": paired_raw["name"],
                "workspace_id": paired_raw.get("workspace_id"),
                "byok_sync_enabled": bool(paired_raw.get("byok_sync_consented")),
            },
        )
        sanitized_device = {k: v for k, v in paired_raw.items() if k not in _SENSITIVE_KEYS}

        agent_started = False
        agent_pid: int | None = None
        if start_agent:
            starter = agent_starter or _spawn_detached_agent
            started_ref = starter(root, base)
            agent_started = True
            if isinstance(started_ref, int):
                agent_pid = started_ref
            elif hasattr(started_ref, "pid") and isinstance(started_ref.pid, int):
                agent_pid = started_ref.pid

        onboarding_url = f"{resolved_web}/onboarding"
        browser_opened = False
        if open_browser:
            opener = browser_opener or webbrowser.open
            opener(onboarding_url)
            browser_opened = True

        mcp_meta, mcp_instructions = build_mcp_instructions(base)
        return {
            "ok": True,
            "server_url": base,
            "web_url": resolved_web,
            "onboarding_url": onboarding_url,
            "env_file": str(env_path),
            "env_created": not env_existed,
            "security_profile": "hardened" if hardened else (env_values.get("APP_SECURITY_PROFILE") or "oss_local"),
            "paired": True,
            "device": sanitized_device,
            "agent_started": agent_started,
            "agent_pid": agent_pid,
            "browser_opened": browser_opened,
            "mcp": {"mcp_stdio": mcp_meta["stdio"], **mcp_meta},
            "mcp_instructions": mcp_instructions,
        }
    finally:
        if own_client:
            http.close()


def run_selfhost_down(
    *,
    env_file: Path | str | None = None,
    ib_home: Path | str | None = None,
    project_dir: Path | str | None = None,
    remove_volumes: bool = False,
    command_runner: Callable[..., tuple[int, str, str]] | None = None,
) -> dict[str, Any]:
    """Stop self-hosted Docker Compose services while preserving volumes unless requested."""
    root = ensure_ib_layout(ib_home)
    env_path = resolve_selfhost_env_path(env_file, ib_home=root)
    compose_file = find_compose_file(project_dir)
    argv = ["docker", "compose"]
    if env_path.is_file():
        argv.extend(["--env-file", str(env_path)])
    argv.extend(["-f", str(compose_file), "down"])
    if remove_volumes:
        argv.append("-v")
    runner = command_runner or _run_subprocess
    rc, _out, err = runner(argv, cwd=compose_file.parent)
    if rc != 0:
        raise RuntimeError(f"docker compose down failed (exit {rc}): {err.strip()}")
    return {
        "ok": True,
        "action": "down",
        "env_file": str(env_path),
        "removed_volumes": remove_volumes,
    }


def run_selfhost_status(
    *,
    server_url: str = "http://127.0.0.1:8000",
    web_url: str | None = None,
    env_file: Path | str | None = None,
    ib_home: Path | str | None = None,
    project_dir: Path | str | None = None,
    client: httpx.Client | None = None,
    keychain: KeychainStore | None = None,
    command_runner: Callable[..., tuple[int, str, str]] | None = None,
) -> dict[str, Any]:
    """Inspect self-hosted Compose, API readiness, pairing status, and MCP endpoints without echoing secrets."""
    base = validate_loopback_url(server_url, label="server_url")
    root = ensure_ib_layout(ib_home)
    env_path = resolve_selfhost_env_path(env_file, ib_home=root)
    env_values = _parse_env_file(env_path) if env_path.is_file() else {}
    resolved_web = _derive_web_url(web_url, env_values)

    cfg = load_config(root)
    kc = keychain or KeychainStore(fallback_path=root / ".credentials")
    has_device_token = bool(kc.get_secret("device_token"))

    ready = False
    ready_payload: dict[str, Any] | None = None
    own_client = client is None
    http = client or httpx.Client(base_url=base, timeout=3.0)
    try:
        try:
            resp = http.get("/readyz")
            ready = resp.status_code == 200 and bool(resp.json().get("ok"))
            ready_payload = resp.json() if resp.headers.get("content-type", "").startswith("application/json") else None
        except Exception:
            ready = False
    finally:
        if own_client:
            http.close()

    compose_services: str | None = None
    try:
        compose_file = find_compose_file(project_dir)
        argv = ["docker", "compose"]
        if env_path.is_file():
            argv.extend(["--env-file", str(env_path)])
        argv.extend(["-f", str(compose_file), "ps", "--format", "json"])
        runner = command_runner or _run_subprocess
        rc, out, _err = runner(argv, cwd=compose_file.parent)
        if rc == 0:
            compose_services = out.strip()
    except FileNotFoundError:
        pass

    mcp_meta, mcp_instructions = build_mcp_instructions(base)
    return {
        "ok": ready,
        "ready": ready,
        "readiness": ready_payload,
        "server_url": base,
        "web_url": resolved_web,
        "env_file": str(env_path),
        "env_configured": env_path.is_file(),
        "security_profile": env_values.get("APP_SECURITY_PROFILE") or "oss_local",
        "paired": bool(cfg.get("device_id") and has_device_token),
        "device_id": cfg.get("device_id"),
        "device_name": cfg.get("device_name") or "",
        "compose_services": compose_services,
        "mcp": mcp_meta,
        "mcp_instructions": mcp_instructions,
    }


__all__ = [
    "LOOPBACK_HOSTS",
    "build_mcp_instructions",
    "ensure_selfhost_env",
    "find_compose_file",
    "resolve_selfhost_env_path",
    "run_selfhost_down",
    "run_selfhost_status",
    "run_selfhost_up",
    "validate_loopback_url",
]
