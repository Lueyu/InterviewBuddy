"""CLI curriculum commands (`import`, `generate`, `update`, `runners`, `tasks`, `claim`, `submit`) & MCP helpers."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from codekit.curriculum_html_shell import validate_explorable_lesson
from codekit.curriculum_tools import auto_reanchor_code_walkthroughs, sanitize_lesson_for_cloud_policy
from codekit.curriculum_validator import validate_curriculum_lesson
import httpx

from interviewbuddy_cli.curriculum_author import run_local_curriculum_author
from interviewbuddy_cli.curriculum_runners import detect_local_runners, set_local_runner_enabled
from interviewbuddy_cli.keychain import KeychainStore
from interviewbuddy_cli.local_policy import evaluate_edge_path_access, source_disclosure_allowed
from interviewbuddy_cli.state_db import load_config, load_device_policy


def load_curriculum_items_from_path(target: Path) -> list[dict[str, Any]]:
    """Load one JSON file or a sorted directory of JSON curriculum files into a flat lesson list."""
    resolved = target.expanduser().resolve()
    if not resolved.exists():
        raise FileNotFoundError(f"Path not found: {resolved}")

    files = sorted(resolved.glob("*.json")) if resolved.is_dir() else [resolved]
    if not files:
        raise ValueError(f"No .json curriculum files found in {resolved}")

    items: list[dict[str, Any]] = []
    for path in files:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict) and isinstance(raw.get("items"), list):
            for entry in raw["items"]:
                if not isinstance(entry, dict):
                    raise ValueError(f"Invalid item inside {path.name}: expected JSON object")
                items.append(entry)
        elif isinstance(raw, list):
            for entry in raw:
                if not isinstance(entry, dict):
                    raise ValueError(f"Invalid item inside {path.name}: expected JSON object")
                items.append(entry)
        elif isinstance(raw, dict):
            items.append(raw)
        else:
            raise ValueError(f"Invalid curriculum JSON in {path.name}: expected object or array")
    if not items:
        raise ValueError("Curriculum JSON contains zero lesson items.")
    return items


def push_curriculum_items(
    items: list[dict[str, Any]],
    *,
    server_url: str,
    auth_token: str | None = None,
    workspace_slug: str | None = None,
    http_client: httpx.Client | None = None,
) -> dict[str, Any]:
    """POST curriculum items in bounded batches (<=50) to `/api/v1/study/curriculum/import`."""
    base = server_url.rstrip("/")
    url = f"{base}/api/v1/study/curriculum/import"
    headers: dict[str, str] = {"Content-Type": "application/json"}
    if auth_token:
        headers["Authorization"] = f"Bearer {auth_token}"
    if workspace_slug:
        headers["X-Workspace"] = workspace_slug

    own_client = http_client is None
    client = http_client or httpx.Client(timeout=30.0)
    totals = {"imported": 0, "updated": 0, "unchanged": 0, "items": []}
    try:
        for i in range(0, len(items), 50):
            batch = items[i : i + 50]
            resp = client.post(url, json={"items": batch}, headers=headers)
            if resp.status_code >= 400:
                raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:400]}")
            data = resp.json()
            totals["imported"] += int(data.get("imported", 0))
            totals["updated"] += int(data.get("updated", 0))
            totals["unchanged"] += int(data.get("unchanged", 0))
            totals["items"].extend(data.get("items") or [])
    finally:
        if own_client:
            client.close()
    return totals


def _api_headers(token: str | None, workspace_slug: str | None = None) -> dict[str, str]:
    headers: dict[str, str] = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if workspace_slug:
        headers["X-Workspace"] = workspace_slug
    return headers


def dispatch_mcp_curriculum_tool(
    tool_name: str,
    args: dict[str, Any],
    *,
    ib_home: Path,
    http_client: httpx.Client | None = None,
) -> dict[str, Any]:
    """Handle Pull-A2A curriculum MCP tools (`ib_curriculum_list_tasks/claim_task/verify_and_submit`)."""
    cfg = load_config(ib_home)
    server_url = str(cfg.get("server_url") or "").rstrip("/")
    kc = KeychainStore(fallback_path=ib_home / ".credentials")
    tok = kc.get_secret("device_token") or ""
    if not server_url or not tok:
        return {"ok": False, "error_code": "DEVICE_UNPAIRED", "message": "CLI is not paired with an InterviewBuddy server."}

    own = http_client is None
    client = http_client or httpx.Client(base_url=server_url, timeout=30.0)
    headers = _api_headers(tok)
    try:
        if tool_name == "ib_curriculum_list_tasks":
            params: dict[str, Any] = {"limit": int(args.get("limit") or 20)}
            if args.get("status"):
                params["status"] = str(args["status"])
            r = client.get("/api/v1/study/curriculum/author-tasks", params=params, headers=headers)
            if r.status_code >= 400:
                return {"ok": False, "error_code": f"HTTP_{r.status_code}", "message": r.text[:300]}
            return {"ok": True, **r.json()}

        if tool_name == "ib_curriculum_claim_task":
            tid = int(args["task_id"])
            r = client.post(
                f"/api/v1/study/curriculum/author-tasks/{tid}/claim",
                json={
                    "claimed_by": str(args.get("agent_name") or "local_mcp_agent"),
                    "lease_seconds": int(args.get("lease_seconds") or 600),
                },
                headers=headers,
            )
            if r.status_code >= 400:
                return {"ok": False, "error_code": f"HTTP_{r.status_code}", "message": r.text[:300]}
            return r.json()

        if tool_name == "ib_curriculum_verify_and_submit":
            tid = int(args["task_id"])
            lesson = args.get("lesson")
            if not isinstance(lesson, dict):
                return {"ok": False, "error_code": "INVALID_LESSON", "message": "`lesson` must be a JSON object."}
            repo_root: Path | None = None
            policy = load_device_policy(ib_home)
            dec = evaluate_edge_path_access(policy, repo=args.get("repo") or lesson.get("source_repo"))
            if dec.allowed and dec.resolved_path is not None and dec.resolved_path.is_dir():
                repo_root = dec.resolved_path
            # Enforce local CLI source disclosure consent BEFORE transmitting over the wire (ADR 0013)
            local_disclosure = (
                False
                if repo_root is None
                else bool(source_disclosure_allowed(policy, repo_root, server_url=server_url, ib_home=ib_home))
            )
            is_html = (
                str(lesson.get("content_format") or "").strip() == "html_explorable"
                or (bool(lesson.get("body_html")) and not lesson.get("body_markdown"))
            )
            if is_html:
                outbound_lesson = sanitize_lesson_for_cloud_policy(lesson, source_disclosure_allowed=local_disclosure)
                local_val = validate_explorable_lesson(outbound_lesson)
                if not local_val["ok"]:
                    return {
                        "ok": False,
                        "error_code": "LOCAL_HTML_VALIDATION_FAILED",
                        "message": f"Local HTML validation failed with {len(local_val['errors'])} error(s).",
                        "validation": local_val,
                    }
            else:
                if repo_root is not None:
                    lesson, _ = auto_reanchor_code_walkthroughs(lesson, repo_root)
                    local_val = validate_curriculum_lesson(lesson, repo_root, mode="repo_lesson", check_disk=True)
                    if not local_val["ok"]:
                        return {
                            "ok": False,
                            "error_code": "LOCAL_DISK_VALIDATION_FAILED",
                            "message": f"Local disk validation failed with {len(local_val['errors'])} error(s).",
                            "validation": local_val,
                        }
                outbound_lesson = sanitize_lesson_for_cloud_policy(lesson, source_disclosure_allowed=local_disclosure)
            r = client.post(
                f"/api/v1/study/curriculum/author-tasks/{tid}/submit",
                json={
                    "lesson": outbound_lesson,
                    "stale_memory_proposals": list(args.get("stale_memory_proposals") or []),
                    "submitted_by": str(args.get("submitted_by") or "local_mcp_agent"),
                },
                headers=headers,
            )
            if r.status_code >= 400:
                return {"ok": False, "error_code": f"HTTP_{r.status_code}", "message": r.text[:300]}
            return r.json()
    finally:
        if own:
            client.close()
    return {"ok": False, "error_code": "UNKNOWN_TOOL", "message": f"Unsupported tool {tool_name}"}


def run_curriculum_cli_command(
    args: Any,
    ib_home: Path,
    *,
    server_url: str,
    auth_token: str | None,
    http_client: httpx.Client | None = None,
) -> tuple[int, dict[str, Any]]:
    """Execute `interviewbuddy curriculum <action>` and return `(exit_code, result_dict)`."""
    action = str(getattr(args, "curriculum_action", "") or "")
    target_server = (getattr(args, "server", None) or server_url or "http://127.0.0.1:8000").rstrip("/")
    token = getattr(args, "token", None) or auth_token
    ws_slug = getattr(args, "workspace", None)

    if action == "import":
        items = load_curriculum_items_from_path(Path(args.path))
        return 0, push_curriculum_items(
            items, server_url=target_server, auth_token=token or None, workspace_slug=ws_slug, http_client=http_client
        )

    if action == "runners":
        if getattr(args, "enable", None):
            return 0, set_local_runner_enabled(ib_home, str(args.enable), enabled=True)
        if getattr(args, "disable", None):
            return 0, set_local_runner_enabled(ib_home, str(args.disable), enabled=False)
        return 0, {"ok": True, "runners": detect_local_runners(ib_home)}

    if action in {"generate", "update"}:
        if getattr(args, "local", False):
            existing = None
            if action == "update" and getattr(args, "lesson_file", None):
                existing = json.loads(Path(args.lesson_file).read_text(encoding="utf-8"))
            res = asyncio.run(
                run_local_curriculum_author(
                    ib_home,
                    {
                        "mode": action,
                        "topic": getattr(args, "topic", "") or (existing.get("title") if isinstance(existing, dict) else ""),
                        "external_key": getattr(args, "external_key", None) or (existing.get("external_key") if isinstance(existing, dict) else None) or "lesson",
                        "source_repo": getattr(args, "repo", None),
                        "repo_path": getattr(args, "repo_path", None),
                        "runner_type": "cli_adapter" if getattr(args, "runner", "builtin") != "builtin" else "builtin",
                        "runner_id": getattr(args, "runner", "builtin"),
                        "user_instructions": getattr(args, "instructions", "") or "",
                        "existing_lesson": existing,
                        **({"content_format": args.content_format} if getattr(args, "content_format", None) else {}),
                    },
                    allow_unlisted_repo_path=True,
                    local_only=True,
                )
            )
            if getattr(args, "out", None) and isinstance(res.get("lesson"), dict):
                out_path = Path(args.out)
                out_path.parent.mkdir(parents=True, exist_ok=True)
                out_path.write_text(json.dumps(res["lesson"], ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            return (0 if res.get("ok") else 1), res

        own = http_client is None
        client = http_client or httpx.Client(base_url=target_server, timeout=30.0)
        try:
            body: dict[str, Any] = {
                "mode": action,
                "topic": getattr(args, "topic", "") or "",
                "external_key": getattr(args, "external_key", None),
                "note_id": getattr(args, "note_id", None),
                "source_repo": getattr(args, "repo", None),
                "runner_id": getattr(args, "runner", "builtin"),
                "runner_type": "builtin" if getattr(args, "runner", "builtin") == "builtin" else (
                    getattr(args, "runner", "builtin") if getattr(args, "runner", "builtin") in {"mcp_pull", "task_pack", "cloud_concept"} else "cli_adapter"
                ),
                "user_instructions": getattr(args, "instructions", "") or "",
                **({"content_format": args.content_format} if getattr(args, "content_format", None) else {}),
            }
            r = client.post("/api/v1/study/curriculum/author-tasks", json=body, headers=_api_headers(token, ws_slug))
            return (0 if r.status_code < 400 else 1), (r.json() if r.headers.get("content-type", "").startswith("application/json") else {"error": r.text[:400]})
        finally:
            if own:
                client.close()

    if action == "tasks":
        res = dispatch_mcp_curriculum_tool("ib_curriculum_list_tasks", {"status": getattr(args, "status", None)}, ib_home=ib_home, http_client=http_client)
        return (0 if res.get("ok") else 1), res

    if action == "claim":
        res = dispatch_mcp_curriculum_tool("ib_curriculum_claim_task", {"task_id": int(args.task_id), "agent_name": getattr(args, "agent", "cli_user")}, ib_home=ib_home, http_client=http_client)
        return (0 if res.get("ok") else 1), res

    if action == "submit":
        lesson_obj = json.loads(Path(args.path).read_text(encoding="utf-8"))
        res = dispatch_mcp_curriculum_tool(
            "ib_curriculum_verify_and_submit",
            {"task_id": int(args.task_id), "lesson": lesson_obj, "repo": getattr(args, "repo", None)},
            ib_home=ib_home,
            http_client=http_client,
        )
        return (0 if res.get("ok") else 1), res

    return 1, {"ok": False, "error": f"Unknown curriculum action: {action}"}


__all__ = [
    "dispatch_mcp_curriculum_tool",
    "load_curriculum_items_from_path",
    "push_curriculum_items",
    "run_curriculum_cli_command",
]
