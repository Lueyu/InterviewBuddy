"""Docker CLI probe, WSL2 path translation, security flags, and container runner script."""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
import shutil
import subprocess
import sys
from typing import Any

from codekit.sandbox_types import SandboxConfig

SubprocRunner = Callable[..., Awaitable[tuple[int, str, str]]]

RUNNER_SOURCE = r'''
import contextlib
import errno
import io
import json
import os
import sys
import traceback

MARKER = "__CP_SANDBOX_JSON__:"

def _load_payload():
    g = globals()
    if "__SANDBOX_PAYLOAD__" in g and isinstance(g["__SANDBOX_PAYLOAD__"], dict):
        return g["__SANDBOX_PAYLOAD__"]
    with open("/work/payload.json", "r", encoding="utf-8") as f:
        return json.load(f)

def _truncate(text, limit):
    if not text:
        return ""
    return text if len(text) <= limit else text[:limit] + "\n...[truncated]"

def _is_resource_exc(exc):
    if isinstance(exc, (MemoryError, BlockingIOError)):
        return True
    if isinstance(exc, OSError) and getattr(exc, "errno", None) in (errno.EAGAIN, errno.ENOMEM):
        return True
    msg = str(exc).lower()
    return "resource temporarily unavailable" in msg or "can't start new thread" in msg

def _emit(result):
    sys.__stdout__.write("\n" + MARKER + json.dumps(result, ensure_ascii=False) + "\n")
    sys.__stdout__.flush()

def _run_single(code, req_stdin, max_out, result):
    out_buf, err_buf = io.StringIO(), io.StringIO()
    sys.stdin = io.StringIO(req_stdin)
    ns = {"__name__": "__main__"}
    try:
        compiled = compile(code, "<candidate>", "exec")
        with contextlib.redirect_stdout(out_buf), contextlib.redirect_stderr(err_buf):
            exec(compiled, ns, ns)
        result["ok"] = True
        result["passed_count"] = 1
    except SystemExit as exc:
        ec = exc.code
        result["ok"] = ec is None or ec == 0
        result["exit_code"] = 0 if result["ok"] else (ec if isinstance(ec, int) else 1)
        result["passed_count"] = 1 if result["ok"] else 0
        if not result["ok"]:
            err_buf.write(f"SystemExit: {ec}\n")
    except BaseException as exc:
        if _is_resource_exc(exc):
            result["resource_exceeded"] = True
        result["exit_code"] = 1
        err_buf.write(traceback.format_exc())
    result["total_count"] = 1
    result["stdout"] = _truncate(out_buf.getvalue(), max_out)
    result["stderr"] = _truncate(err_buf.getvalue(), max_out)
    _emit(result)

def main():
    sys.dont_write_bytecode = True
    payload = _load_payload()
    code = payload.get("code") or ""
    test_cases = payload.get("test_cases") or []
    max_out = int(payload.get("max_output_bytes") or 16384)
    if payload.get("has_repo_dir") and os.path.isdir("/repo"):
        if "/repo" not in sys.path:
            sys.path.insert(0, "/repo")
        if not payload.get("has_readonly_files"):
            os.chdir("/repo")
    if payload.get("has_readonly_files") and os.path.isdir("/work/files"):
        os.chdir("/work/files")
        if "/work/files" not in sys.path:
            sys.path.insert(0, "/work/files")
    result = {
        "ok": False, "resource_exceeded": False, "exit_code": 0,
        "stdout": "", "stderr": "", "passed_count": 0,
        "total_count": len(test_cases), "test_results": [],
    }
    if not test_cases:
        _run_single(code, payload.get("stdin") or "", max_out, result)
        return
    try:
        compiled = compile(code, "<candidate>", "exec")
    except BaseException as exc:
        err_text = traceback.format_exc()
        result["exit_code"] = 1
        result["stderr"] = _truncate(err_text, max_out)
        result["test_results"] = [
            {"name": tc.get("name") or f"case_{i+1}", "passed": False, "stdout": "", "stderr": err_text[:1000], "error": str(exc)}
            for i, tc in enumerate(test_cases)
        ]
        _emit(result)
        return
    expr_mode = any((tc.get("input_code") or tc.get("assert_expr")) for tc in test_cases)
    all_stdout, all_stderr = [], []
    base_ns = {"__name__": "__sandbox_module__"}
    if expr_mode:
        init_out, init_err = io.StringIO(), io.StringIO()
        sys.stdin = io.StringIO("")
        try:
            with contextlib.redirect_stdout(init_out), contextlib.redirect_stderr(init_err):
                exec(compiled, base_ns, base_ns)
            if init_out.getvalue():
                all_stdout.append(init_out.getvalue())
            if init_err.getvalue():
                all_stderr.append(init_err.getvalue())
        except BaseException as exc:
            if _is_resource_exc(exc):
                result["resource_exceeded"] = True
            err_text = traceback.format_exc()
            result["exit_code"] = 1
            result["stdout"] = _truncate(init_out.getvalue(), max_out)
            result["stderr"] = _truncate(init_err.getvalue() + err_text, max_out)
            result["test_results"] = [
                {"name": tc.get("name") or f"case_{i+1}", "passed": False, "stdout": "", "stderr": err_text[:1000], "error": str(exc)}
                for i, tc in enumerate(test_cases)
            ]
            _emit(result)
            return
    passed, case_results = 0, []
    for i, tc in enumerate(test_cases):
        cname = str(tc.get("name") or f"case_{i+1}")
        case_out, case_err = io.StringIO(), io.StringIO()
        case_ns = dict(base_ns) if expr_mode else {"__name__": "__main__"}
        sys.stdin = io.StringIO(str(tc.get("stdin") or ""))
        err_msg, case_ok = None, False
        try:
            with contextlib.redirect_stdout(case_out), contextlib.redirect_stderr(case_err):
                if not expr_mode:
                    exec(compiled, case_ns, case_ns)
                if tc.get("input_code"):
                    exec(compile(str(tc["input_code"]), f"<{cname}:input>", "exec"), case_ns, case_ns)
                if tc.get("assert_expr"):
                    if not bool(eval(compile(str(tc["assert_expr"]), f"<{cname}:assert>", "eval"), case_ns, case_ns)):
                        raise AssertionError(f"Assertion falsy: {tc['assert_expr']}")
            actual_out, expected_out = case_out.getvalue(), tc.get("expected_stdout")
            if expected_out is not None and actual_out.rstrip("\r\n") != str(expected_out).rstrip("\r\n"):
                err_msg = f"Expected stdout {expected_out!r}, got {actual_out!r}"
            else:
                case_ok = True
        except SystemExit as exc:
            if exc.code in (None, 0):
                actual_out, expected_out = case_out.getvalue(), tc.get("expected_stdout")
                case_ok = expected_out is None or actual_out.rstrip("\r\n") == str(expected_out).rstrip("\r\n")
                if not case_ok:
                    err_msg = f"Expected stdout {expected_out!r}, got {actual_out!r}"
            else:
                err_msg = f"SystemExit: {exc.code}"
                case_err.write(err_msg + "\n")
        except BaseException as exc:
            if _is_resource_exc(exc):
                result["resource_exceeded"] = True
            err_msg = f"{type(exc).__name__}: {exc}"
            case_err.write(traceback.format_exc())
        if case_ok:
            passed += 1
        out_s, err_s = case_out.getvalue(), case_err.getvalue()
        if out_s:
            all_stdout.append(out_s)
        if err_s:
            all_stderr.append(err_s)
        case_results.append({
            "name": cname, "passed": case_ok, "stdout": _truncate(out_s, 2048),
            "stderr": _truncate(err_s, 2048), "expected_stdout": tc.get("expected_stdout"), "error": err_msg,
        })
    result["passed_count"] = passed
    result["test_results"] = case_results
    result["ok"] = passed == len(test_cases) and not result["resource_exceeded"]
    result["exit_code"] = 0 if result["ok"] else 1
    result["stdout"] = _truncate("".join(all_stdout), max_out)
    result["stderr"] = _truncate("".join(all_stderr), max_out)
    _emit(result)

if __name__ == "__main__":
    main()
'''


def build_runner_script() -> str:
    """Return the isolated Python runner script executed inside cold/warm containers."""
    return RUNNER_SOURCE


def _decode_output(raw: bytes | None) -> str:
    if not raw:
        return ""
    if b"\x00" in raw:
        try:
            return raw.decode("utf-16-le", errors="replace").replace("\x00", "")
        except Exception:
            pass
    return raw.decode("utf-8", errors="replace")


def _truncate_str(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + "\n...[truncated]"


def build_security_flags(config: SandboxConfig) -> list[str]:
    """Construct mandatory container hardening flags (networkless, read-only rootfs, UID 65534, PID/mem caps)."""
    return [
        "--network=none",
        "--read-only",
        f"--pids-limit={config.pids_limit}",
        f"--memory={config.memory_limit}",
        f"--memory-swap={config.memory_limit}",
        f"--cpus={config.cpus}",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--user=65534:65534",
        f"--tmpfs=/tmp:rw,noexec,nosuid,size={config.tmpfs_size}",
        "--label=interviewbuddy.sandbox=true",
        "-e",
        "PYTHONDONTWRITEBYTECODE=1",
        "-e",
        "HOME=/tmp",
        "-e",
        "TMPDIR=/tmp",
    ]


def docker_cmd(config: SandboxConfig, backend: str | None, *args: str) -> list[str]:
    if backend == "wsl":
        return ["wsl", "-d", config.wsl_distro, "-e", "docker", *args]
    return ["docker", *args]


async def run_subproc(
    cmd: list[str],
    *,
    stdin_bytes: bytes | None = None,
    timeout: float = 5.0,
) -> tuple[int, str, str]:
    win_extra = (
        {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}
        if sys.platform == "win32"
        else {}
    )
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdin=asyncio.subprocess.PIPE if stdin_bytes is not None else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        **win_extra,
    )
    try:
        async with asyncio.timeout(timeout):
            out_b, err_b = await proc.communicate(input=stdin_bytes)
        return int(proc.returncode or 0), _decode_output(out_b), _decode_output(err_b)
    except BaseException:
        try:
            proc.kill()
        except ProcessLookupError:
            pass
        try:
            await asyncio.wait_for(proc.wait(), timeout=2.0)
        except Exception:
            pass
        raise


async def check_image(
    config: SandboxConfig,
    backend: str,
    *,
    runner: SubprocRunner = run_subproc,
) -> bool:
    try:
        rc, out, _ = await runner(
            docker_cmd(config, backend, "images", "-q", config.image),
            timeout=4.0,
        )
        return rc == 0 and bool(out.strip())
    except Exception:
        return False


async def probe_docker_daemon(
    config: SandboxConfig,
    *,
    runner: SubprocRunner = run_subproc,
) -> tuple[str, dict[str, Any]]:
    """Probe native Docker daemon or WSL2 Docker daemon on Windows."""
    errors: list[str] = []
    if shutil.which("docker"):
        try:
            rc, out, err = await runner(["docker", "info", "--format", "{{.ServerVersion}}"], timeout=4.0)
            ver = out.strip()
            if rc == 0 and ver:
                img_ok = await check_image(config, "native", runner=runner)
                return "native", {
                    "docker_available": True,
                    "transport": "native",
                    "server_version": ver,
                    "image": config.image,
                    "image_available": img_ok,
                    "error": None,
                }
            errors.append(f"native: {err.strip() or f'rc={rc}'}")
        except Exception as exc:
            errors.append(f"native: {exc or type(exc).__name__}")
    else:
        errors.append("native: docker binary not found")

    if sys.platform == "win32" and shutil.which("wsl"):
        try:
            rc, out, err = await runner(
                ["wsl", "-d", config.wsl_distro, "-e", "docker", "info", "--format", "{{.ServerVersion}}"],
                timeout=15.0,
            )
            ver = out.strip()
            if rc == 0 and ver:
                img_ok = await check_image(config, "wsl", runner=runner)
                return "wsl", {
                    "docker_available": True,
                    "transport": f"wsl:{config.wsl_distro}",
                    "server_version": ver,
                    "image": config.image,
                    "image_available": img_ok,
                    "error": None,
                }
            errors.append(f"wsl({config.wsl_distro}): {err.strip() or f'rc={rc}'}")
        except Exception as exc:
            errors.append(f"wsl({config.wsl_distro}): {exc or type(exc).__name__}")

    return "unavailable", {
        "docker_available": False,
        "transport": "unavailable",
        "server_version": None,
        "image": config.image,
        "image_available": False,
        "error": "; ".join(errors) or "Docker daemon unreachable",
    }


async def to_mount_path(
    config: SandboxConfig,
    backend: str | None,
    host_dir: str,
    *,
    runner: SubprocRunner = run_subproc,
) -> str:
    if backend != "wsl":
        return host_dir
    rc, out, err = await runner(
        ["wsl", "-d", config.wsl_distro, "-e", "wslpath", "-u", host_dir],
        timeout=4.0,
    )
    converted = out.strip()
    if rc == 0 and converted:
        return converted
    raise RuntimeError(f"wslpath conversion failed for {host_dir}: {err}")


async def force_kill_and_remove(
    config: SandboxConfig,
    backend: str | None,
    container_name: str,
    *,
    runner: SubprocRunner = run_subproc,
) -> bool:
    if backend not in ("native", "wsl") or not container_name:
        return True
    try:
        await runner(docker_cmd(config, backend, "kill", container_name), timeout=10.0)
    except Exception:
        pass  # rm -f still terminates the container and confirms removal.
    return await force_remove_container(config, backend, container_name, runner=runner)


async def force_remove_container(
    config: SandboxConfig,
    backend: str | None,
    container_name: str,
    *,
    runner: SubprocRunner = run_subproc,
) -> bool:
    if backend not in ("native", "wsl") or not container_name:
        return True
    cmd = docker_cmd(config, backend, "rm", "-f", container_name)
    try:
        # Docker --rm may start deleting the container between kill and rm.
        # Require confirmation within the original cleanup deadline.
        async with asyncio.timeout(10.0):
            for delay in (0, 0.05, 0.1, 0.2, 0.4, 0.8):
                if delay:
                    await asyncio.sleep(delay)
                rc, _out, err = await runner(cmd, timeout=10.0)
                message = err.lower()
                if rc == 0 or "no such container" in message:
                    return True
                if "removal of container" not in message or "already in progress" not in message:
                    return False
    except Exception:
        return False
    return False


async def reap_labeled_containers(
    config: SandboxConfig,
    backend: str | None,
    *,
    name_prefix: str | None = None,
    runner: SubprocRunner = run_subproc,
) -> int:
    if backend not in ("native", "wsl"):
        return 0
    args = ["ps", "-aq", "--filter", "label=interviewbuddy.sandbox=true"]
    if name_prefix:
        args.extend(["--filter", f"name={name_prefix}"])
    try:
        rc, out, _ = await runner(docker_cmd(config, backend, *args), timeout=5.0)
    except Exception:
        return 0
    if rc != 0:
        return 0
    ids = [line.strip() for line in out.splitlines() if line.strip()]
    if not ids:
        return 0
    try:
        await runner(docker_cmd(config, backend, "rm", "-f", *ids), timeout=8.0)
    except Exception:
        pass
    return len(ids)


__all__ = [
    "RUNNER_SOURCE",
    "SubprocRunner",
    "_decode_output",
    "_truncate_str",
    "build_runner_script",
    "build_security_flags",
    "check_image",
    "docker_cmd",
    "force_kill_and_remove",
    "force_remove_container",
    "probe_docker_daemon",
    "reap_labeled_containers",
    "run_subproc",
    "to_mount_path",
]
