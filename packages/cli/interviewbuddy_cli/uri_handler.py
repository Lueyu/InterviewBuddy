"""Safe user-level `interviewbuddy://` custom URI scheme registration and allowlisted dispatcher."""
from __future__ import annotations

import os
import plistlib
import re
import shlex
import shutil
import subprocess
import sys
from contextlib import suppress
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from interviewbuddy_cli.keychain import KeychainStore
from interviewbuddy_cli.win_proc import resolve_silent_python_executable

URI_SCHEME = "interviewbuddy"
ALLOWED_URI_ACTIONS: frozenset[str] = frozenset({"reconnect", "status"})
_STRICT_SAFE_URI_RE = re.compile(r"^interviewbuddy://(reconnect|status)/?$", re.IGNORECASE)
_FORBIDDEN_URI_CHARS = frozenset({"\r", "\n", "\0", '"', "'", ";", "|", "&", "`", "$", "<", ">"})


def _should_mutate_live_os(register_os: bool | None) -> bool:
    """Avoid mutating host Registry / LaunchServices during pytest unless explicitly requested."""
    if register_os is not None:
        return bool(register_os)
    if os.environ.get("IB_FORCE_OS_REGISTER") == "1":
        return True
    if os.environ.get("PYTEST_CURRENT_TEST") or os.environ.get("IB_SKIP_OS_REGISTER") == "1":
        return False
    return True


def _desktop_quote(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _applescript_escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def parse_safe_uri(raw_uri: str) -> tuple[bool, str, str | None]:
    """Validate an `interviewbuddy://` URI against strict CSRF-safe allowlist rules.

    Accepts ONLY `interviewbuddy://reconnect[/]` and `interviewbuddy://status[/]`;
    rejects query parameters, fragments, credentials, ports, subpaths, and shell metacharacters.
    """
    cleaned = str(raw_uri or "").strip()
    if not cleaned or len(cleaned) > 256:
        return False, "", "URI_INVALID_LENGTH"
    if any(ch in _FORBIDDEN_URI_CHARS for ch in cleaned):
        return False, "", "URI_FORBIDDEN_CHARACTERS"
    parsed = urlsplit(cleaned)
    if parsed.scheme.lower() != URI_SCHEME:
        return False, "", "URI_UNSUPPORTED_SCHEME"
    if parsed.query or parsed.fragment or parsed.username is not None or parsed.password is not None or parsed.port is not None:
        return False, "", "URI_PARAMETERS_FORBIDDEN"
    if parsed.path not in ("", "/"):
        return False, "", "URI_SUBPATH_FORBIDDEN"
    m = _STRICT_SAFE_URI_RE.match(cleaned)
    if not m:
        action = (parsed.netloc or parsed.path.lstrip("/")).strip().lower().strip("/")
        return False, action, "URI_ACTION_REJECTED"
    action = m.group(1).lower()
    if action not in ALLOWED_URI_ACTIONS:
        return False, action, "URI_ACTION_REJECTED"
    return True, action, None


def _build_macos_applescript_uri_handler(python_exe: str, ib_home: Path) -> str:
    """Build an AppleScript droplet script that receives macOS LaunchServices kAEGetURL events."""
    base_cmd = (
        f"{shlex.quote(python_exe)} -m interviewbuddy_cli.main "
        f"--ib-home {shlex.quote(str(ib_home))} daemon uri-dispatch -- "
    )
    escaped_cmd = _applescript_escape(base_cmd)
    return (
        "on open location this_URL\n"
        f'  do shell script "{escaped_cmd}" & quoted form of this_URL\n'
        "end open location\n"
    )


def install_uri_handler(
    ib_home: Path,
    *,
    register_os: bool | None = None,
    subprocess_mod: Any = subprocess,
) -> dict[str, Any]:
    """Register user-level `interviewbuddy://` protocol handler with zero admin privileges."""
    live_os = _should_mutate_live_os(register_os)
    if sys.platform == "win32":
        silent_py = resolve_silent_python_executable(sys.executable)
        command_str = f'"{silent_py}" -m interviewbuddy_cli.main --ib-home "{ib_home}" daemon uri-dispatch -- "%1"'
        registered = False
        warning: str | None = None
        if live_os:
            try:
                import winreg  # type: ignore[import-not-found]

                with winreg.CreateKeyEx(
                    winreg.HKEY_CURRENT_USER,
                    rf"Software\Classes\{URI_SCHEME}",
                    0,
                    winreg.KEY_SET_VALUE,
                ) as root_key:
                    winreg.SetValueEx(root_key, "", 0, winreg.REG_SZ, "URL:InterviewBuddy Edge Protocol")
                    winreg.SetValueEx(root_key, "URL Protocol", 0, winreg.REG_SZ, "")
                with winreg.CreateKeyEx(
                    winreg.HKEY_CURRENT_USER,
                    rf"Software\Classes\{URI_SCHEME}\shell\open\command",
                    0,
                    winreg.KEY_SET_VALUE,
                ) as cmd_key:
                    winreg.SetValueEx(cmd_key, "", 0, winreg.REG_SZ, command_str)
                registered = True
            except Exception as exc:
                warning = str(exc)[:240]
        return {
            "ok": True,
            "platform": "windows",
            "scheme": URI_SCHEME,
            "command": command_str,
            "registered": registered,
            **({"warning": warning} if warning else {}),
        }

    if sys.platform == "darwin":
        app_bundle = Path.home() / "Applications" / "InterviewBuddy Helper.app"
        registered = False
        warning: str | None = None
        if live_os:
            osacompile = shutil.which("osacompile")
            if osacompile:
                with suppress(OSError, subprocess.SubprocessError):
                    app_bundle.parent.mkdir(parents=True, exist_ok=True)
                    if app_bundle.exists():
                        shutil.rmtree(app_bundle, ignore_errors=True)
                    script_src = _build_macos_applescript_uri_handler(sys.executable, ib_home)
                    proc = subprocess_mod.run(
                        [osacompile, "-o", str(app_bundle), "-e", script_src],
                        capture_output=True,
                        text=True,
                        timeout=15,
                        shell=False,
                    )
                    plist_file = app_bundle / "Contents" / "Info.plist"
                    if proc.returncode == 0 and plist_file.is_file():
                        info = plistlib.loads(plist_file.read_bytes())
                        info["CFBundleIdentifier"] = "com.interviewbuddy.uri-helper"
                        info["CFBundleName"] = "InterviewBuddy Helper"
                        info["LSBackgroundOnly"] = True
                        info["CFBundleURLTypes"] = [
                            {"CFBundleURLName": "InterviewBuddy Edge Protocol", "CFBundleURLSchemes": [URI_SCHEME]}
                        ]
                        plist_file.write_bytes(plistlib.dumps(info))
                        lsreg = "/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister"
                        if Path(lsreg).is_file():
                            subprocess_mod.run([lsreg, "-f", str(app_bundle)], capture_output=True, timeout=10, shell=False)
                        registered = True
                    else:
                        warning = (proc.stderr or proc.stdout or "osacompile failed").strip()[:240]
            else:
                warning = "osacompile not available on this macOS host"
        return {
            "ok": True,
            "platform": "macos",
            "scheme": URI_SCHEME,
            "artifact_path": str(app_bundle),
            "registered": registered,
            **({"warning": warning} if warning else {}),
        }

    desktop_path = Path.home() / ".local" / "share" / "applications" / "interviewbuddy-uri.desktop"
    desktop_body = (
        "[Desktop Entry]\n"
        "Type=Application\n"
        "Name=InterviewBuddy Edge Reconnect\n"
        f"Exec={_desktop_quote(sys.executable)} -m interviewbuddy_cli.main --ib-home {_desktop_quote(str(ib_home))} daemon uri-dispatch -- %u\n"
        "Terminal=false\n"
        "NoDisplay=true\n"
        f"MimeType=x-scheme-handler/{URI_SCHEME};\n"
    )
    registered = False
    if live_os:
        with suppress(OSError, subprocess.SubprocessError):
            desktop_path.parent.mkdir(parents=True, exist_ok=True)
            desktop_path.write_text(desktop_body, encoding="utf-8")
            if shutil.which("xdg-mime"):
                proc = subprocess_mod.run(
                    ["xdg-mime", "default", desktop_path.name, f"x-scheme-handler/{URI_SCHEME}"],
                    capture_output=True,
                    text=True,
                    timeout=10,
                    shell=False,
                )
                registered = proc.returncode == 0
    return {
        "ok": True,
        "platform": "linux",
        "scheme": URI_SCHEME,
        "artifact_path": str(desktop_path),
        "registered": registered,
    }


def dispatch_uri_action(
    raw_uri: str,
    ib_home: Path,
    *,
    start_fn: Any = None,
    read_state_fn: Any = None,
) -> dict[str, Any]:
    """Execute a strictly allowlisted `interviewbuddy://` URI action without altering config or policy."""
    ok, action, err_code = parse_safe_uri(raw_uri)
    if not ok:
        return {"ok": False, "error_code": err_code or "URI_ACTION_REJECTED", "action": action}

    if read_state_fn is None or start_fn is None:
        from interviewbuddy_cli.daemon_lifecycle import read_daemon_state, start_daemon_background

        read_state_fn = read_state_fn or read_daemon_state
        start_fn = start_fn or start_daemon_background

    if action == "status":
        return {"ok": True, "action": "status", "daemon": read_state_fn(ib_home)}

    kc = KeychainStore(fallback_path=ib_home / ".credentials")
    token = (kc.get_secret("device_token") or "").strip()
    if not token:
        return {
            "ok": False,
            "action": "reconnect",
            "error_code": "DEVICE_NOT_PAIRED",
            "message": "Device is not paired yet. Pair in a trusted terminal first.",
        }

    daemon_state = start_fn(ib_home, force_restart=False)
    return {"ok": True, "action": "reconnect", "daemon": daemon_state}


__all__ = [
    "ALLOWED_URI_ACTIONS",
    "URI_SCHEME",
    "_build_macos_applescript_uri_handler",
    "dispatch_uri_action",
    "install_uri_handler",
    "parse_safe_uri",
]
