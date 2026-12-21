"""Tests for windowless silent daemon, user-level OS autostart, safe URI scheme, and `up` alias."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from interviewbuddy_cli import daemon_ws, host_integration, win_proc
from interviewbuddy_cli.daemon_lifecycle import start_daemon_background
from interviewbuddy_cli.host_integration import (
    dispatch_uri_action,
    install_daemon_autostart,
    install_uri_handler,
    parse_safe_uri,
)
from interviewbuddy_cli.keychain import KeychainStore
from interviewbuddy_cli.main import EIGHT_COMMAND_GROUPS, _normalize_legacy_argv, build_parser, main
from interviewbuddy_cli.state_db import ensure_ib_layout, save_config


def test_win_proc_prefers_pythonw_and_avoids_conflicting_detached_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_scripts = tmp_path / "Scripts"
    fake_scripts.mkdir()
    py_exe = fake_scripts / "python.exe"
    pyw_exe = fake_scripts / "pythonw.exe"
    py_exe.write_bytes(b"")
    pyw_exe.write_bytes(b"")

    monkeypatch.setattr(win_proc.sys, "platform", "win32")
    assert Path(win_proc.resolve_silent_python_executable(str(py_exe))) == pyw_exe

    fake_sub = SimpleNamespace(
        CREATE_NO_WINDOW=0x08000000,
        CREATE_NEW_PROCESS_GROUP=0x00000200,
        DETACHED_PROCESS=0x00000008,
    )
    flags = win_proc.win_background_daemon_flags(fake_sub)
    assert flags & fake_sub.CREATE_NO_WINDOW
    assert flags & fake_sub.CREATE_NEW_PROCESS_GROUP
    assert not (flags & fake_sub.DETACHED_PROCESS), "DETACHED_PROCESS conflicts with CREATE_NO_WINDOW on Win32"


def test_start_daemon_background_uses_windowless_flags_and_pythonw(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ib_home = ensure_ib_layout(tmp_path / "ib_home")
    save_config(ib_home, {"server_url": "https://interview-buddy.test", "device_id": 11})

    fake_scripts = tmp_path / "venv" / "Scripts"
    fake_scripts.mkdir(parents=True)
    py_exe = fake_scripts / "python.exe"
    pyw_exe = fake_scripts / "pythonw.exe"
    py_exe.write_bytes(b"")
    pyw_exe.write_bytes(b"")

    captured: dict[str, Any] = {}

    class _FakeProc:
        pid = 51515

    def _fake_popen(cmd: list[str], **kwargs: Any) -> _FakeProc:
        captured["cmd"] = list(cmd)
        captured["kwargs"] = dict(kwargs)
        return _FakeProc()

    monkeypatch.setattr(win_proc.sys, "platform", "win32")
    monkeypatch.setattr("interviewbuddy_cli.daemon_lifecycle.sys.platform", "win32")
    monkeypatch.setattr("interviewbuddy_cli.daemon_lifecycle.sys.executable", str(py_exe))
    monkeypatch.setattr(daemon_ws.subprocess, "Popen", _fake_popen)
    monkeypatch.setattr(daemon_ws, "_is_pid_running", lambda _pid: False)

    state = start_daemon_background(ib_home)
    assert state["pid"] == 51515
    assert Path(captured["cmd"][0]) == pyw_exe
    assert Path(state["silent_executable"]) == pyw_exe
    flags = int(captured["kwargs"].get("creationflags", 0))
    create_no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    detached = getattr(subprocess, "DETACHED_PROCESS", 0)
    if create_no_window:
        assert flags & create_no_window
    if detached:
        assert not (flags & detached)


def test_install_daemon_autostart_windows_xml_and_schtasks_registration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ib_home = ensure_ib_layout(tmp_path / "ib_home")
    invoked: list[list[str]] = []

    def _fake_run(argv: list[str], **_kw: Any) -> subprocess.CompletedProcess[str]:
        invoked.append(list(argv))
        return subprocess.CompletedProcess(argv, 0, stdout="SUCCESS", stderr="")

    monkeypatch.setattr(host_integration.sys, "platform", "win32")
    monkeypatch.setattr(win_proc.sys, "platform", "win32")
    monkeypatch.setattr(host_integration.shutil, "which", lambda cmd: cmd)
    res = install_daemon_autostart(ib_home, register_os=True, subprocess_mod=SimpleNamespace(run=_fake_run, CREATE_NO_WINDOW=0x08000000))

    assert res["ok"] is True
    assert res["registered"] is True
    assert res["backend"] == "windows_task_scheduler"
    xml_path = Path(res["artifact_path"])
    assert xml_path.is_file()
    xml_text = xml_path.read_text(encoding="utf-16")
    assert "<Hidden>true</Hidden>" in xml_text
    assert "<RunLevel>LeastPrivilege</RunLevel>" in xml_text
    assert "<LogonTrigger>" in xml_text
    assert "<UserId>" in xml_text
    assert "<ExecutionTimeLimit>PT0S</ExecutionTimeLimit>" in xml_text
    assert "<RestartOnFailure>" in xml_text
    assert invoked and "/Create" in invoked[0] and "/XML" in invoked[0]
    assert len(list((ib_home / "autostart").iterdir())) == 1

    # Failed schtasks under mocked subprocess_mod must NOT touch real winreg unless hkcu_run_writer is injected
    hkcu_calls: list[tuple[str, Path]] = []

    def _fail_run(argv: list[str], **_kw: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, 1, stdout="", stderr="Access is denied")

    res_fb = install_daemon_autostart(
        ib_home,
        register_os=True,
        subprocess_mod=SimpleNamespace(run=_fail_run, CREATE_NO_WINDOW=0x08000000),
        hkcu_run_writer=lambda exe, home: hkcu_calls.append((exe, home)) or True,
    )
    assert res_fb["registered"] is True
    assert res_fb["backend"] == "windows_hkcu_run"
    assert len(hkcu_calls) == 1

    # macOS AppleScript URI handler receives LaunchServices kAEGetURL via `on open location`
    apple_src = host_integration._build_macos_applescript_uri_handler("/usr/bin/python3", ib_home)
    assert "on open location this_URL" in apple_src
    assert "daemon uri-dispatch -- " in apple_src


def test_uri_scheme_strict_allowlist_and_fail_closed_dispatch(tmp_path: Path) -> None:
    ib_home = ensure_ib_layout(tmp_path / "ib_home")

    assert parse_safe_uri("interviewbuddy://reconnect") == (True, "reconnect", None)
    assert parse_safe_uri("interviewbuddy://status") == (True, "status", None)

    for bad_uri in (
        "interviewbuddy://exec?cmd=calc",
        "interviewbuddy://pair?code=123456",
        "interviewbuddy://reconnect?server=https://evil.example",
        "interviewbuddy://reconnect/extra/path",
        "interviewbuddy://reconnect#fragment",
        "interviewbuddy://user:pass@reconnect",
        "interviewbuddy://reconnect:8080",
        "interviewbuddy://policy/add/c:/windows",
        "interviewbuddy://reconnect;whoami",
        "interviewbuddy://reconnect&calc",
        "https://interview-buddy.com/reconnect",
        "interviewbuddy://" + "a" * 300,
    ):
        ok, _act, err = parse_safe_uri(bad_uri)
        assert ok is False, f"URI should have been rejected: {bad_uri}"
        assert err is not None

    # Unpaired host must fail closed without starting daemon
    started: list[Path] = []
    unpaired_res = dispatch_uri_action(
        "interviewbuddy://reconnect",
        ib_home,
        start_fn=lambda home, **_kw: started.append(home) or {"running": True},
    )
    assert unpaired_res["ok"] is False
    assert unpaired_res["error_code"] == "DEVICE_NOT_PAIRED"
    assert started == []

    # Paired host wakes cleanly via allowlisted URI
    kc = KeychainStore(fallback_path=ib_home / ".credentials")
    kc.set_secret("device_token", "ib_dev_test_token_123456")
    save_config(ib_home, {"server_url": "https://interview-buddy.test", "device_id": 22})
    paired_res = dispatch_uri_action(
        "interviewbuddy://reconnect",
        ib_home,
        start_fn=lambda home, **_kw: started.append(home) or {"running": True, "pid": 4321},
    )
    assert paired_res["ok"] is True
    assert paired_res["action"] == "reconnect"
    assert paired_res["daemon"]["pid"] == 4321
    assert started == [ib_home]


def test_up_and_reconnect_aliases_preserve_command_groups_and_pair_hooks_autostart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Aliases normalize transparently without altering top-level EIGHT_COMMAND_GROUPS
    assert _normalize_legacy_argv(["up"]) == (["daemon", "start"], None)
    assert _normalize_legacy_argv(["--ib-home", "/tmp/ib", "reconnect", "--restart"]) == (
        ["--ib-home", "/tmp/ib", "daemon", "start", "--restart"],
        None,
    )
    parser = build_parser()
    subparsers = [a for a in parser._actions if hasattr(a, "choices") and isinstance(a.choices, dict)]
    assert tuple(subparsers[0].choices.keys()) == EIGHT_COMMAND_GROUPS

    # `pair` calls autostart + URI handler by default, skipped when `--no-autostart` is set
    ib_home = tmp_path / "ib_pair"
    hooks: list[str] = []
    monkeypatch.setattr("interviewbuddy_cli.main_commands.install_daemon_autostart", lambda _h: hooks.append("autostart") or {"ok": True})
    monkeypatch.setattr("interviewbuddy_cli.main_commands.install_uri_handler", lambda _h: hooks.append("uri") or {"ok": True})

    def _pair_handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/api/v1/devices/pair/complete":
            return httpx.Response(
                200,
                json={
                    "device_id": 91,
                    "workspace_id": 1,
                    "name": "Win-Laptop",
                    "device_token": "ib_dev_pair_hook_token_123456",
                    "scopes": ["tasks:pull"],
                    "byok_sync_consented": False,
                },
            )
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(_pair_handler), base_url="http://127.0.0.1:8000")
    assert main(["--ib-home", str(ib_home), "pair", "123456", "--server", "http://127.0.0.1:8000"], http_client=client) == 0
    assert hooks == ["autostart", "uri"]

    hooks.clear()
    assert (
        main(
            ["--ib-home", str(ib_home), "pair", "123456", "--server", "http://127.0.0.1:8000", "--no-autostart"],
            http_client=client,
        )
        == 0
    )
    assert hooks == []

    # install_uri_handler runs safely in test env without mutating host registry
    uri_res = install_uri_handler(ib_home)
    assert uri_res["ok"] is True
    assert uri_res["scheme"] == "interviewbuddy"
    assert uri_res["registered"] is False
