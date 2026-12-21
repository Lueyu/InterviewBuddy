"""User-level OS autostart registration (Windows Task Scheduler, macOS LaunchAgents, Linux systemd user)."""
from __future__ import annotations

import getpass
import os
import plistlib
import shutil
import subprocess
import sys
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape as xml_escape

from interviewbuddy_cli.uri_handler import (
    ALLOWED_URI_ACTIONS,
    URI_SCHEME,
    _build_macos_applescript_uri_handler,
    _should_mutate_live_os,
    dispatch_uri_action,
    install_uri_handler,
    parse_safe_uri,
)
from interviewbuddy_cli.win_proc import resolve_silent_python_executable, subprocess_no_window_kwargs

WINDOWS_TASK_NAME = "InterviewBuddyEdgeDaemon"
MACOS_LAUNCHD_LABEL = "com.interviewbuddy.daemon"
LINUX_SYSTEMD_UNIT = "interviewbuddy-daemon.service"


def _resolve_windows_user_id() -> str:
    """Return `DOMAIN\\Username` (or username) so LogonTrigger registers under LeastPrivilege without admin."""
    user = (os.environ.get("USERNAME") or "").strip()
    if not user:
        with suppress(Exception):
            user = getpass.getuser().strip()
    domain = (os.environ.get("USERDOMAIN") or "").strip()
    if domain and user and "\\" not in user:
        return f"{domain}\\{user}"
    return user or "CURRENT_USER"


def _render_windows_task_xml(python_exe: str, ib_home: Path, *, user_id: str | None = None) -> str:
    cmd_xml = xml_escape(python_exe)
    args_xml = xml_escape(f'-m interviewbuddy_cli.main --ib-home "{ib_home}" daemon start --foreground')
    uid_xml = xml_escape(user_id or _resolve_windows_user_id())
    return (
        '<?xml version="1.0" encoding="UTF-16"?>\n'
        '<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">\n'
        "  <RegistrationInfo>\n"
        "    <Description>InterviewBuddy silent outbound Edge WebSocket daemon (user-level, no console).</Description>\n"
        "  </RegistrationInfo>\n"
        "  <Triggers>\n"
        "    <LogonTrigger>\n"
        "      <Enabled>true</Enabled>\n"
        f"      <UserId>{uid_xml}</UserId>\n"
        "    </LogonTrigger>\n"
        "  </Triggers>\n"
        "  <Principals>\n"
        '    <Principal id="Author">\n'
        f"      <UserId>{uid_xml}</UserId>\n"
        "      <LogonType>InteractiveToken</LogonType>\n"
        "      <RunLevel>LeastPrivilege</RunLevel>\n"
        "    </Principal>\n"
        "  </Principals>\n"
        "  <Settings>\n"
        "    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>\n"
        "    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>\n"
        "    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>\n"
        "    <AllowHardTerminate>true</AllowHardTerminate>\n"
        "    <StartWhenAvailable>true</StartWhenAvailable>\n"
        "    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>\n"
        "    <IdleSettings>\n"
        "      <StopOnIdleEnd>false</StopOnIdleEnd>\n"
        "      <RestartOnIdle>false</RestartOnIdle>\n"
        "    </IdleSettings>\n"
        "    <AllowStartOnDemand>true</AllowStartOnDemand>\n"
        "    <Enabled>true</Enabled>\n"
        "    <Hidden>true</Hidden>\n"
        "    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>\n"
        "    <RestartOnFailure>\n"
        "      <Interval>PT1M</Interval>\n"
        "      <Count>999</Count>\n"
        "    </RestartOnFailure>\n"
        "  </Settings>\n"
        '  <Actions Context="Author">\n'
        "    <Exec>\n"
        f"      <Command>{cmd_xml}</Command>\n"
        f"      <Arguments>{args_xml}</Arguments>\n"
        "    </Exec>\n"
        "  </Actions>\n"
        "</Task>\n"
    )


def _register_windows_hkcu_run(python_exe: str, ib_home: Path) -> bool:
    try:
        import winreg  # type: ignore[import-not-found]

        cmd = f'"{python_exe}" -m interviewbuddy_cli.main --ib-home "{ib_home}" daemon start'
        with winreg.CreateKeyEx(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Run",
            0,
            winreg.KEY_SET_VALUE,
        ) as key:
            winreg.SetValueEx(key, WINDOWS_TASK_NAME, 0, winreg.REG_SZ, cmd)
        return True
    except Exception:
        return False


def _remove_windows_hkcu_run() -> None:
    try:
        import winreg  # type: ignore[import-not-found]

        with winreg.OpenKeyEx(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Run",
            0,
            winreg.KEY_SET_VALUE,
        ) as key:
            with suppress(FileNotFoundError, OSError):
                winreg.DeleteValue(key, WINDOWS_TASK_NAME)
    except Exception:
        pass


def _systemd_quote(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def install_daemon_autostart(
    ib_home: Path,
    *,
    register_os: bool | None = None,
    subprocess_mod: Any = subprocess,
    hkcu_run_writer: Callable[[str, Path], bool] | None = None,
) -> dict[str, Any]:
    """Write user-level autostart definition and register it with the host OS (no admin required)."""
    autostart_dir = ib_home / "autostart"
    autostart_dir.mkdir(parents=True, exist_ok=True)
    live_os = _should_mutate_live_os(register_os)

    if sys.platform == "win32":
        silent_py = resolve_silent_python_executable(sys.executable)
        for legacy in autostart_dir.glob("start-interviewbuddy-daemon.*"):
            with suppress(OSError):
                legacy.unlink()
        task_xml_path = autostart_dir / "interviewbuddy-daemon-task.xml"
        task_xml_path.write_text(_render_windows_task_xml(silent_py, ib_home), encoding="utf-16")
        registered = False
        backend = "artifact_only"
        error_msg: str | None = None
        if live_os:
            schtasks = shutil.which("schtasks") or "schtasks"
            try:
                proc = subprocess_mod.run(
                    [schtasks, "/Create", "/TN", WINDOWS_TASK_NAME, "/XML", str(task_xml_path), "/F"],
                    capture_output=True,
                    text=True,
                    timeout=15,
                    shell=False,
                    **subprocess_no_window_kwargs(subprocess_mod),
                )
                if proc.returncode == 0:
                    registered = True
                    backend = "windows_task_scheduler"
                else:
                    error_msg = (proc.stderr or proc.stdout or f"schtasks exited {proc.returncode}").strip()[:240]
            except (OSError, subprocess.SubprocessError) as exc:
                error_msg = str(exc)[:240]
            fallback_writer = hkcu_run_writer
            if fallback_writer is None and subprocess_mod is subprocess:
                fallback_writer = _register_windows_hkcu_run
            if not registered and fallback_writer is not None and fallback_writer(silent_py, ib_home):
                registered = True
                backend = "windows_hkcu_run"
        return {
            "ok": True,
            "platform": "windows",
            "artifact_path": str(task_xml_path),
            "executable": silent_py,
            "task_name": WINDOWS_TASK_NAME,
            "registered": registered,
            "backend": backend,
            **({"warning": error_msg} if error_msg and not registered else {}),
        }

    if sys.platform == "darwin":
        log_path = ib_home / "logs" / "daemon.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        plist_payload = {
            "Label": MACOS_LAUNCHD_LABEL,
            "ProgramArguments": [
                sys.executable,
                "-m",
                "interviewbuddy_cli.main",
                "--ib-home",
                str(ib_home),
                "daemon",
                "start",
                "--foreground",
            ],
            "RunAtLoad": True,
            "KeepAlive": True,
            "ThrottleInterval": 5,
            "StandardOutPath": str(log_path),
            "StandardErrorPath": str(log_path),
        }
        plist_path = autostart_dir / f"{MACOS_LAUNCHD_LABEL}.plist"
        plist_path.write_bytes(plistlib.dumps(plist_payload))
        registered = False
        backend = "artifact_only"
        user_plist = Path.home() / "Library" / "LaunchAgents" / f"{MACOS_LAUNCHD_LABEL}.plist"
        if live_os:
            with suppress(OSError, subprocess.SubprocessError):
                user_plist.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(plist_path, user_plist)
                uid = str(os.getuid())
                subprocess_mod.run(
                    ["launchctl", "bootout", f"gui/{uid}/{MACOS_LAUNCHD_LABEL}"],
                    capture_output=True,
                    text=True,
                    timeout=10,
                    shell=False,
                )
                proc = subprocess_mod.run(
                    ["launchctl", "bootstrap", f"gui/{uid}", str(user_plist)],
                    capture_output=True,
                    text=True,
                    timeout=10,
                    shell=False,
                )
                if proc.returncode == 0:
                    registered = True
                    backend = "macos_launchd"
        return {
            "ok": True,
            "platform": "macos",
            "artifact_path": str(plist_path),
            "registered_path": str(user_plist),
            "registered": registered,
            "backend": backend,
        }

    unit_path = autostart_dir / LINUX_SYSTEMD_UNIT
    exec_start = (
        f"{_systemd_quote(sys.executable)} -m interviewbuddy_cli.main "
        f"--ib-home {_systemd_quote(str(ib_home))} daemon start --foreground"
    )
    unit_path.write_text(
        f"""[Unit]
Description=InterviewBuddy Outbound Edge WebSocket Daemon
After=network-online.target

[Service]
ExecStart={exec_start}
Restart=always
RestartSec=3

[Install]
WantedBy=default.target
""",
        encoding="utf-8",
    )
    registered = False
    backend = "artifact_only"
    user_unit = Path.home() / ".config" / "systemd" / "user" / LINUX_SYSTEMD_UNIT
    if live_os:
        with suppress(OSError, subprocess.SubprocessError):
            user_unit.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(unit_path, user_unit)
            if shutil.which("systemctl"):
                subprocess_mod.run(
                    ["systemctl", "--user", "daemon-reload"],
                    capture_output=True,
                    text=True,
                    timeout=10,
                    shell=False,
                )
                proc = subprocess_mod.run(
                    ["systemctl", "--user", "enable", "--now", LINUX_SYSTEMD_UNIT],
                    capture_output=True,
                    text=True,
                    timeout=10,
                    shell=False,
                )
                if proc.returncode == 0:
                    registered = True
                    backend = "linux_systemd_user"
    return {
        "ok": True,
        "platform": "linux",
        "artifact_path": str(unit_path),
        "registered_path": str(user_unit),
        "registered": registered,
        "backend": backend,
    }


def uninstall_daemon_autostart(
    ib_home: Path,
    *,
    register_os: bool | None = None,
    subprocess_mod: Any = subprocess,
    hkcu_run_remover: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """Remove user-level OS autostart registration and local autostart artifact."""
    live_os = _should_mutate_live_os(register_os)
    removed_os = False
    if sys.platform == "win32":
        if live_os:
            schtasks = shutil.which("schtasks") or "schtasks"
            with suppress(OSError, subprocess.SubprocessError):
                proc = subprocess_mod.run(
                    [schtasks, "/Delete", "/TN", WINDOWS_TASK_NAME, "/F"],
                    capture_output=True,
                    text=True,
                    timeout=10,
                    shell=False,
                    **subprocess_no_window_kwargs(subprocess_mod),
                )
                removed_os = proc.returncode == 0
            remover = hkcu_run_remover
            if remover is None and subprocess_mod is subprocess:
                remover = _remove_windows_hkcu_run
            if remover is not None:
                remover()
        for f in (ib_home / "autostart").glob("*"):
            with suppress(OSError):
                f.unlink()
        return {"ok": True, "platform": "windows", "removed_os": removed_os}

    if sys.platform == "darwin":
        user_plist = Path.home() / "Library" / "LaunchAgents" / f"{MACOS_LAUNCHD_LABEL}.plist"
        if live_os:
            with suppress(OSError, subprocess.SubprocessError):
                uid = str(os.getuid())
                subprocess_mod.run(
                    ["launchctl", "bootout", f"gui/{uid}/{MACOS_LAUNCHD_LABEL}"],
                    capture_output=True,
                    text=True,
                    timeout=10,
                    shell=False,
                )
                if user_plist.exists():
                    user_plist.unlink()
                removed_os = True
        for f in (ib_home / "autostart").glob("*"):
            with suppress(OSError):
                f.unlink()
        return {"ok": True, "platform": "macos", "removed_os": removed_os}

    user_unit = Path.home() / ".config" / "systemd" / "user" / LINUX_SYSTEMD_UNIT
    if live_os:
        with suppress(OSError, subprocess.SubprocessError):
            if shutil.which("systemctl"):
                subprocess_mod.run(
                    ["systemctl", "--user", "disable", "--now", LINUX_SYSTEMD_UNIT],
                    capture_output=True,
                    text=True,
                    timeout=10,
                    shell=False,
                )
            if user_unit.exists():
                user_unit.unlink()
            removed_os = True
    for f in (ib_home / "autostart").glob("*"):
        with suppress(OSError):
            f.unlink()
    return {"ok": True, "platform": "linux", "removed_os": removed_os}


__all__ = [
    "ALLOWED_URI_ACTIONS",
    "LINUX_SYSTEMD_UNIT",
    "MACOS_LAUNCHD_LABEL",
    "URI_SCHEME",
    "WINDOWS_TASK_NAME",
    "_build_macos_applescript_uri_handler",
    "dispatch_uri_action",
    "install_daemon_autostart",
    "install_uri_handler",
    "parse_safe_uri",
    "uninstall_daemon_autostart",
]
