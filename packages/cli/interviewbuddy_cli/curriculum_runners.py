"""Zero-RCE local whitelist registry for Push-A2A CLI curriculum authoring runners.

Security invariant:
- Cloud ONLY ever sends an opaque `runner_id` string (never executables, args, or shell snippets).
- All external CLI runners (`codex`, `claude`, `deepseek_harness`, or local custom entries in
  `~/.interviewbuddy/device.yaml`) are disabled by default until explicitly enabled locally.
- Every subprocess runs with `shell=False` and hard wall-clock timeout.
"""
from __future__ import annotations

import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from typing import Any

from interviewbuddy_cli.privacy_guard import check_privacy_blocklist, scrub_outbound_payload
from interviewbuddy_cli.state_db import ensure_ib_layout, load_device_policy, save_device_policy

_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)```", re.IGNORECASE)

_BUILTIN_CLI_TEMPLATES: dict[str, dict[str, Any]] = {
    "codex": {
        "label": "OpenAI Codex CLI (本机)",
        "binary": "codex",
        "args": ["exec", "-"],
        "prompt_via_stdin": True,
    },
    "claude": {
        "label": "Claude Code CLI (本机)",
        "binary": "claude",
        "args": ["-p", "--output-format", "text"],
        "prompt_via_stdin": True,
    },
    "deepseek_harness": {
        "label": "DeepSeek Harness CLI (本机)",
        "binary": "dsh",
        "args": ["-p"],
        "prompt_via_stdin": True,
    },
}


def _policy_runner_overrides(ib_home: Path) -> dict[str, dict[str, Any]]:
    policy = load_device_policy(ib_home)
    raw = policy.get("author_runners")
    if not isinstance(raw, dict):
        return {}
    out: dict[str, dict[str, Any]] = {}
    for k, v in raw.items():
        if isinstance(k, str) and k.strip() and isinstance(v, dict):
            out[k.strip()] = dict(v)
    return out


def detect_local_runners(ib_home: Path | str | None = None) -> list[dict[str, Any]]:
    """Detect built-in and local whitelisted CLI authoring runners without exposing local secrets."""
    resolved = ensure_ib_layout(ib_home)
    overrides = _policy_runner_overrides(resolved)
    runners: list[dict[str, Any]] = [
        {
            "runner_id": "builtin",
            "label": "InterviewBuddy 内置精讲引擎（本地 Edge）",
            "detected": True,
            "enabled": True,
            "kind": "builtin",
            "reason": "",
        }
    ]
    all_ids = list(_BUILTIN_CLI_TEMPLATES.keys()) + [
        rid for rid in overrides.keys() if rid not in _BUILTIN_CLI_TEMPLATES and rid != "builtin"
    ]
    for rid in all_ids:
        tpl = dict(_BUILTIN_CLI_TEMPLATES.get(rid) or {})
        ov = overrides.get(rid) or {}
        binary = str(ov.get("binary") or tpl.get("binary") or "").strip()
        label = str(ov.get("label") or tpl.get("label") or rid).strip()[:120]
        detected = bool(binary and shutil.which(binary))
        enabled = bool(ov.get("enabled", False))
        reason = ""
        if not detected:
            reason = f"未在本机 PATH 检测到 `{binary or rid}`。"
        elif not enabled:
            reason = f"默认关闭；如需允许云端触发，请在本机运行 `interviewbuddy curriculum runners --enable {rid}`。"
        runners.append({
            "runner_id": rid,
            "label": label,
            "detected": detected,
            "enabled": enabled,
            "kind": "cli_adapter",
            "reason": reason,
        })
    return runners


def export_agent_card_runners(ib_home: Path | str | None = None) -> list[dict[str, Any]]:
    """Return safe public runner metadata for Edge WSS `hello` Agent Card advertising."""
    return [
        {
            "runner_id": r["runner_id"],
            "label": r["label"],
            "detected": bool(r["detected"]),
            "enabled": bool(r["enabled"]),
            "reason": str(r.get("reason") or "")[:200],
        }
        for r in detect_local_runners(ib_home)
    ]


def set_local_runner_enabled(ib_home: Path | str | None, runner_id: str, *, enabled: bool) -> dict[str, Any]:
    """Explicitly enable or disable a local whitelisted CLI runner in `~/.interviewbuddy/device.yaml`."""
    resolved = ensure_ib_layout(ib_home)
    rid = (runner_id or "").strip()
    if not rid or rid == "builtin":
        raise ValueError("`builtin` runner is always enabled.")
    policy = load_device_policy(resolved)
    runners = dict(policy.get("author_runners") or {}) if isinstance(policy.get("author_runners"), dict) else {}
    if rid not in _BUILTIN_CLI_TEMPLATES and rid not in runners:
        raise ValueError(f"Unknown runner_id {rid!r}. Known templates: {', '.join(sorted(_BUILTIN_CLI_TEMPLATES))}")
    entry = dict(runners.get(rid) or {})
    entry["enabled"] = bool(enabled)
    runners[rid] = entry
    policy["author_runners"] = runners
    save_device_policy(resolved, policy)
    return {"ok": True, "runner_id": rid, "enabled": bool(enabled)}


def _extract_json_object(raw_text: str) -> dict[str, Any] | None:
    text = (raw_text or "").strip()
    if not text:
        return None
    cands = [text]
    for m in _JSON_FENCE_RE.finditer(text):
        inner = m.group(1).strip()
        if inner:
            cands.insert(0, inner)
    for cand in cands:
        try:
            parsed = json.loads(cand)
            if isinstance(parsed, dict):
                return parsed
        except ValueError:
            pass
        lo, hi = cand.find("{"), cand.rfind("}")
        if lo != -1 and hi > lo:
            try:
                parsed = json.loads(cand[lo : hi + 1])
                if isinstance(parsed, dict):
                    return parsed
            except ValueError:
                pass
    return None


def invoke_local_cli_runner(
    ib_home: Path | str,
    runner_id: str,
    prompt_text: str,
    *,
    cwd: Path,
    timeout_s: float = 420.0,
) -> dict[str, Any]:
    """Execute ONE locally-whitelisted, locally-enabled headless CLI runner with `shell=False`."""
    resolved = ensure_ib_layout(ib_home)
    chk = check_privacy_blocklist(cwd)
    if not chk.allowed:
        return {"ok": False, "error_code": "PRIVACY_BLOCKED", "error": chk.reason}

    rid = (runner_id or "").strip()
    overrides = _policy_runner_overrides(resolved)
    tpl = dict(_BUILTIN_CLI_TEMPLATES.get(rid) or {})
    ov = overrides.get(rid) or {}
    if not tpl and not ov:
        return {"ok": False, "error_code": "RUNNER_NOT_WHITELISTED", "error": f"Runner {rid!r} is not in local whitelist."}
    if not bool(ov.get("enabled", False)):
        return {
            "ok": False,
            "error_code": "RUNNER_DISABLED",
            "error": f"Local runner {rid!r} is disabled. Enable locally via `interviewbuddy curriculum runners --enable {rid}`.",
        }

    binary_name = str(ov.get("binary") or tpl.get("binary") or "").strip()
    binary_path = shutil.which(binary_name) if binary_name else None
    if not binary_path:
        return {"ok": False, "error_code": "RUNNER_NOT_FOUND", "error": f"Executable {binary_name!r} not found in PATH."}

    raw_args = ov.get("args") if isinstance(ov.get("args"), list) else tpl.get("args") or []
    prompt_via_stdin = bool(ov.get("prompt_via_stdin", tpl.get("prompt_via_stdin", True)))

    with tempfile.TemporaryDirectory(prefix="ib_cur_runner_") as tmpdir:
        prompt_file = Path(tmpdir) / "prompt.md"
        prompt_file.write_text(prompt_text, encoding="utf-8")
        argv = [binary_path] + [
            str(a).replace("{prompt_file}", str(prompt_file)) for a in raw_args if isinstance(a, str)
        ]
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
        try:
            proc = subprocess.run(
                argv,
                input=prompt_text if prompt_via_stdin else None,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                cwd=str(cwd),
                timeout=max(10.0, float(timeout_s)),
                shell=False,
                creationflags=creationflags,
            )
        except subprocess.TimeoutExpired:
            return {"ok": False, "error_code": "RUNNER_TIMEOUT", "error": f"Local runner {rid} exceeded {timeout_s}s timeout."}
        except OSError as exc:
            return {"ok": False, "error_code": "RUNNER_EXEC_ERROR", "error": scrub_outbound_payload(str(exc))[:300]}

    if proc.returncode != 0:
        err_tail = scrub_outbound_payload((proc.stderr or proc.stdout or "")[-600:])
        return {
            "ok": False,
            "error_code": "RUNNER_NONZERO_EXIT",
            "error": f"Runner {rid} exited with code {proc.returncode}: {err_tail}",
        }

    parsed = _extract_json_object(proc.stdout or "")
    if parsed is None:
        return {
            "ok": False,
            "error_code": "RUNNER_INVALID_JSON",
            "error": f"Runner {rid} output did not contain a valid JSON CurriculumLessonIn object.",
        }
    return {"ok": True, "payload": parsed, "runner_id": rid}


__all__ = [
    "detect_local_runners",
    "export_agent_card_runners",
    "invoke_local_cli_runner",
    "set_local_runner_enabled",
]
