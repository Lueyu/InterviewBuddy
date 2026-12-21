"""3-step local-only git authentication ladder: existing local creds -> Device Flow -> local PAT (Spec §19.3)."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import json
import os
from pathlib import Path
import subprocess
import time
from typing import Any, Literal

import httpx

from interviewbuddy_cli.privacy_guard import scrub_outbound_text

GITHUB_DEVICE_CODE_URL = "https://github.com/login/device/code"
GITHUB_OAUTH_TOKEN_URL = "https://github.com/login/oauth/access_token"
GITHUB_DEVICE_CLIENT_ID = "Ov23liInterviewBuddyCLI"
DEFAULT_CREDENTIALS_PATH = Path.home() / ".interviewbuddy" / "credentials"

_PAT_CREATION_GUIDE: dict[str, tuple[str, str]] = {
    "github.com": ("https://github.com/settings/tokens?type=beta", "Fine-grained PAT: Contents (Read-only)"),
    "gitlab.com": ("https://gitlab.com/-/user_settings/personal_access_tokens", "Scope: read_repository"),
    "gitee.com": ("https://gitee.com/profile/personal_access_tokens", "权限：projects（只读）"),
    "gitcode.com": ("https://gitcode.com/setting/token-management", "权限：只读仓库内容"),
    "bitbucket.org": ("https://bitbucket.org/account/settings/app-passwords/", "Repositories: Read"),
    "codeberg.org": ("https://codeberg.org/user/settings/applications", "Read repository"),
}

CommandRunner = Callable[..., tuple[int, str, str]]
StatusCallback = Callable[[dict[str, Any]], None]
PatCallback = Callable[[dict[str, str]], str | None]


@dataclass(frozen=True)
class AuthResolution:
    """Authentication ladder outcome; `repr` masks token to prevent log leakage."""

    ok: bool
    host: str
    method: Literal["gh_cli", "git_credential", "saved_credentials", "ssh_local", "device_flow", "local_pat", "none"]
    status: Literal["authenticated", "awaiting_user_auth", "expired", "denied", "missing", "error"]
    token: str = ""
    message: str = ""
    verification_uri: str = ""
    user_code: str = ""

    def __repr__(self) -> str:
        tok_hint = f"len={len(self.token)}" if self.token else "empty"
        return f"AuthResolution(ok={self.ok}, host={self.host!r}, method={self.method!r}, status={self.status!r}, token=<{tok_hint}>)"


from interviewbuddy_cli.win_proc import subprocess_no_window_kwargs


def _default_runner(argv: list[str], *, input_text: str | None = None, timeout: float = 8.0) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(
            argv,
            input=input_text,
            capture_output=True,
            text=True,
            timeout=timeout,
            shell=False,
            check=False,
            **subprocess_no_window_kwargs(subprocess),
        )
        return proc.returncode, proc.stdout or "", proc.stderr or ""
    except (OSError, subprocess.SubprocessError) as exc:
        detail = scrub_outbound_text(str(exc)).strip()
        msg = f"{type(exc).__name__}: {detail[:240]}" if detail else type(exc).__name__
        return 1, "", msg


def load_saved_credentials(credentials_path: Path | None = None) -> dict[str, str]:
    """Load local `host -> token` entries from `~/.interviewbuddy/credentials`."""
    path = credentials_path or DEFAULT_CREDENTIALS_PATH
    if not path.exists():
        return {}
    out: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        raw = line.strip()
        if not raw or raw.startswith("#"):
            continue
        if raw.startswith("{"):
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    out.update({str(k).strip().lower(): str(v).strip() for k, v in parsed.items() if str(v).strip()})
            except Exception:
                continue
        elif "=" in raw:
            host, tok = raw.split("=", 1)
            if host.strip() and tok.strip():
                out[host.strip().lower()] = tok.strip()
    return out


def save_local_credential(
    host: str,
    token: str,
    *,
    credentials_path: Path | None = None,
    runner: CommandRunner | None = None,
    try_git_helper: bool = True,
) -> str:
    """Persist token locally via `git credential approve` or `0600` credentials file (never sent to cloud)."""
    clean_host = (host or "").strip().lower()
    clean_token = (token or "").strip()
    if not clean_host or not clean_token:
        raise ValueError("Host and token must be non-empty")

    run_fn = runner or _default_runner
    if try_git_helper:
        payload = f"protocol=https\nhost={clean_host}\nusername=x-access-token\npassword={clean_token}\n\n"
        rc, _out, _err = run_fn(["git", "credential", "approve"], input_text=payload, timeout=5.0)
        if rc == 0:
            return "git_credential"

    path = credentials_path or DEFAULT_CREDENTIALS_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    existing = load_saved_credentials(path)
    existing[clean_host] = clean_token
    lines = [f"{k}={v}" for k, v in sorted(existing.items())]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.chmod(path, 0o600)
    return "credentials_file"


def _try_step1_existing_credentials(
    host: str,
    *,
    is_ssh: bool,
    credentials_path: Path | None,
    runner: CommandRunner,
) -> AuthResolution | None:
    if is_ssh:
        rc, out, _err = runner(["ssh-add", "-l"], timeout=5.0)
        if rc == 0 and out.strip():
            return AuthResolution(ok=True, host=host, method="ssh_local", status="authenticated", message="使用本机 SSH Agent 凭据。")
        ssh_dir = Path.home() / ".ssh"
        if any((ssh_dir / name).exists() for name in ("id_ed25519", "id_rsa", "id_ecdsa")):
            return AuthResolution(ok=True, host=host, method="ssh_local", status="authenticated", message="使用本机 SSH 密钥。")
        return None

    # 1a. Try `gh auth token`
    if host == "github.com" or "github" in host:
        cmd = ["gh", "auth", "token"] if host == "github.com" else ["gh", "auth", "token", "--hostname", host]
        rc, out, _err = runner(cmd, timeout=5.0)
        tok = out.strip()
        if rc == 0 and tok:
            return AuthResolution(ok=True, host=host, method="gh_cli", status="authenticated", token=tok, message="已复用本机 gh CLI 凭据。")

    # 1b. Try `git credential fill`
    fill_input = f"protocol=https\nhost={host}\n\n"
    rc, out, _err = runner(["git", "credential", "fill"], input_text=fill_input, timeout=5.0)
    if rc == 0 and out:
        for line in out.splitlines():
            if line.startswith("password="):
                pw = line.split("=", 1)[1].strip()
                if pw:
                    return AuthResolution(ok=True, host=host, method="git_credential", status="authenticated", token=pw, message="已复用系统 Git Credential Helper 凭据。")

    # 1c. Try local 0600 ~/.interviewbuddy/credentials
    saved = load_saved_credentials(credentials_path)
    if saved.get(host):
        return AuthResolution(ok=True, host=host, method="saved_credentials", status="authenticated", token=saved[host], message="已复用本地 ~/.interviewbuddy/credentials 凭据。")
    return None


def _run_device_flow(
    host: str,
    *,
    client_id: str,
    scope: str,
    device_code_url: str,
    token_url: str,
    credentials_path: Path | None,
    runner: CommandRunner,
    transport: httpx.BaseTransport | None,
    status_callback: StatusCallback | None,
    sleep_fn: Callable[[float], None],
    clock_fn: Callable[[], float],
) -> AuthResolution:
    client_kwargs: dict[str, Any] = {"timeout": 15.0}
    if transport is not None:
        client_kwargs["transport"] = transport

    with httpx.Client(**client_kwargs) as client:
        code_resp = client.post(
            device_code_url,
            data={"client_id": client_id, "scope": scope},
            headers={"Accept": "application/json"},
        )
        if code_resp.status_code != 200:
            return AuthResolution(
                ok=False,
                host=host,
                method="device_flow",
                status="error",
                message=f"设备码请求失败（HTTP {code_resp.status_code}）。",
            )
        code_data = code_resp.json()
        device_code = str(code_data.get("device_code") or "")
        user_code = str(code_data.get("user_code") or "")
        verification_uri = str(code_data.get("verification_uri") or "")
        expires_in = max(1, int(code_data.get("expires_in") or 600))
        interval = max(1, int(code_data.get("interval") or 5))
        if not device_code or not user_code or not verification_uri:
            return AuthResolution(ok=False, host=host, method="device_flow", status="error", message="设备码响应缺少必要字段。")

        if status_callback is not None:
            status_callback({
                "status": "awaiting_user_auth",
                "host": host,
                "verification_uri": verification_uri,
                "user_code": user_code,
                "expires_in": expires_in,
            })

        deadline = clock_fn() + float(expires_in)
        while clock_fn() < deadline:
            tok_resp = client.post(
                token_url,
                data={
                    "client_id": client_id,
                    "device_code": device_code,
                    "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                },
                headers={"Accept": "application/json"},
            )
            if tok_resp.status_code != 200:
                return AuthResolution(ok=False, host=host, method="device_flow", status="error", message=f"设备码轮询失败（HTTP {tok_resp.status_code}）。")
            tok_data = tok_resp.json()
            access_token = str(tok_data.get("access_token") or "").strip()
            if access_token:
                save_local_credential(host, access_token, credentials_path=credentials_path, runner=runner)
                return AuthResolution(
                    ok=True,
                    host=host,
                    method="device_flow",
                    status="authenticated",
                    token=access_token,
                    verification_uri=verification_uri,
                    user_code=user_code,
                    message="设备码授权成功并已安全保存至本地。",
                )
            err = str(tok_data.get("error") or "")
            if err == "authorization_pending":
                sleep_fn(float(interval))
                continue
            if err == "slow_down":
                interval += 5
                sleep_fn(float(interval))
                continue
            if err == "expired_token":
                return AuthResolution(ok=False, host=host, method="device_flow", status="expired", verification_uri=verification_uri, user_code=user_code, message="设备码授权已过期，请重试。")
            if err == "access_denied":
                return AuthResolution(ok=False, host=host, method="device_flow", status="denied", verification_uri=verification_uri, user_code=user_code, message="用户取消了设备码授权。")
            return AuthResolution(ok=False, host=host, method="device_flow", status="error", message=f"设备码授权错误：{err or 'unknown'}")

    return AuthResolution(ok=False, host=host, method="device_flow", status="expired", message="设备码授权超时。")


def resolve_git_auth(
    host: str,
    *,
    is_ssh: bool = False,
    credentials_path: Path | None = None,
    runner: CommandRunner | None = None,
    transport: httpx.BaseTransport | None = None,
    status_callback: StatusCallback | None = None,
    pat_callback: PatCallback | None = None,
    github_client_id: str = GITHUB_DEVICE_CLIENT_ID,
    gitlab_client_id: str | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    clock_fn: Callable[[], float] = time.monotonic,
) -> AuthResolution:
    """Resolve local git credentials via 3-step ladder: existing local -> Device Flow -> local PAT."""
    clean_host = (host or "").strip().lower()
    run_fn = runner or _default_runner

    # Step 1: Zero-touch existing local credentials
    step1 = _try_step1_existing_credentials(clean_host, is_ssh=is_ssh, credentials_path=credentials_path, runner=run_fn)
    if step1 is not None:
        return step1
    if is_ssh:
        return AuthResolution(ok=False, host=clean_host, method="ssh_local", status="missing", message="未检测到本机可用 SSH 密钥或 SSH Agent。")

    # Step 2: OAuth Device Flow (GitHub built-in, GitLab optional when client_id configured)
    if clean_host == "github.com":
        step2 = _run_device_flow(
            clean_host,
            client_id=github_client_id,
            scope="repo",
            device_code_url=GITHUB_DEVICE_CODE_URL,
            token_url=GITHUB_OAUTH_TOKEN_URL,
            credentials_path=credentials_path,
            runner=run_fn,
            transport=transport,
            status_callback=status_callback,
            sleep_fn=sleep_fn,
            clock_fn=clock_fn,
        )
        if step2.ok or step2.status in ("expired", "denied"):
            return step2
    elif gitlab_client_id and ("gitlab" in clean_host):
        step2_gl = _run_device_flow(
            clean_host,
            client_id=gitlab_client_id,
            scope="read_repository",
            device_code_url=f"https://{clean_host}/oauth/authorize_device",
            token_url=f"https://{clean_host}/oauth/token",
            credentials_path=credentials_path,
            runner=run_fn,
            transport=transport,
            status_callback=status_callback,
            sleep_fn=sleep_fn,
            clock_fn=clock_fn,
        )
        if step2_gl.ok or step2_gl.status in ("expired", "denied"):
            return step2_gl

    # Step 3: Local-only PAT fallback (never sent to cloud)
    pat_url, min_scopes = _PAT_CREATION_GUIDE.get(
        clean_host,
        (f"https://{clean_host}/-/user_settings/personal_access_tokens", "Read-only repository scope"),
    )
    if pat_callback is not None:
        entered = (pat_callback({
            "host": clean_host,
            "pat_create_url": pat_url,
            "min_scopes": min_scopes,
            "guidance": f"请在本地输入 {clean_host} 的只读 Personal Access Token（绝不上传云端）。",
        }) or "").strip()
        if entered:
            save_local_credential(clean_host, entered, credentials_path=credentials_path, runner=run_fn)
            return AuthResolution(
                ok=True,
                host=clean_host,
                method="local_pat",
                status="authenticated",
                token=entered,
                message="已将本地 PAT 安全存储至本机凭据库。",
            )

    return AuthResolution(
        ok=False,
        host=clean_host,
        method="none",
        status="missing",
        message=f"需要本地授权或只读 PAT（创建地址：{pat_url}，最小权限：{min_scopes}）。",
    )


__all__ = [
    "AuthResolution",
    "DEFAULT_CREDENTIALS_PATH",
    "GITHUB_DEVICE_CLIENT_ID",
    "GITHUB_DEVICE_CODE_URL",
    "GITHUB_OAUTH_TOKEN_URL",
    "load_saved_credentials",
    "resolve_git_auth",
    "save_local_credential",
]
