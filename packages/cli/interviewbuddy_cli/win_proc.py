"""Windows silent-process helpers to guarantee zero visible console popups."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Any


def resolve_silent_python_executable(python_exe: str | None = None) -> str:
    """Prefer sibling `pythonw.exe` on Windows so background daemons never allocate a console."""
    raw = str(python_exe or sys.executable)
    if sys.platform != "win32":
        return raw
    candidate = Path(raw)
    if candidate.name.lower() == "pythonw.exe":
        return str(candidate)
    pythonw = candidate.with_name("pythonw.exe")
    if pythonw.is_file():
        return str(pythonw)
    return raw


def win_no_window_flags(subprocess_mod: Any = subprocess) -> int:
    """Return CREATE_NO_WINDOW on Windows so short-lived child commands never flash conhost.exe."""
    if sys.platform != "win32":
        return 0
    return int(getattr(subprocess_mod, "CREATE_NO_WINDOW", 0))


def win_background_daemon_flags(subprocess_mod: Any = subprocess) -> int:
    """Return non-conflicting Windows flags for headless background daemons.

    Per Win32 CreateProcess rules, DETACHED_PROCESS and CREATE_NO_WINDOW conflict
    (DETACHED_PROCESS causes CREATE_NO_WINDOW to be ignored). Combining
    CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP with `pythonw.exe` keeps the daemon
    completely windowless and detached from terminal close events.
    """
    if sys.platform != "win32":
        return 0
    return int(getattr(subprocess_mod, "CREATE_NO_WINDOW", 0)) | int(
        getattr(subprocess_mod, "CREATE_NEW_PROCESS_GROUP", 0)
    )


def win_hidden_startupinfo(subprocess_mod: Any = subprocess) -> Any | None:
    """Return a hidden STARTUPINFO on Windows as defense-in-depth when `pythonw.exe` is unavailable."""
    if sys.platform != "win32":
        return None
    startupinfo_cls = getattr(subprocess_mod, "STARTUPINFO", None)
    startf_use = getattr(subprocess_mod, "STARTF_USESHOWWINDOW", 0)
    if startupinfo_cls is None or not startf_use:
        return None
    si = startupinfo_cls()
    si.dwFlags |= startf_use
    si.wShowWindow = int(getattr(subprocess_mod, "SW_HIDE", 0))
    return si


def subprocess_no_window_kwargs(subprocess_mod: Any = subprocess) -> dict[str, Any]:
    """Return extra keyword args ensuring child subprocesses stay windowless on Windows."""
    flags = win_no_window_flags(subprocess_mod)
    return {"creationflags": flags} if flags else {}


__all__ = [
    "resolve_silent_python_executable",
    "subprocess_no_window_kwargs",
    "win_background_daemon_flags",
    "win_hidden_startupinfo",
    "win_no_window_flags",
]
