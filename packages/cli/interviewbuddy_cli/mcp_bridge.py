"""Local MCP configuration writer (`mcp install`) & stdio JSON-RPC bridge (`mcp serve`)."""
from __future__ import annotations

import io
import json
import sys
from pathlib import Path
from typing import Any, Literal, TextIO

import httpx
from codekit.fast_repo import fast_grep_repo

from interviewbuddy_cli.keychain import KeychainStore
from interviewbuddy_cli.local_policy import evaluate_edge_path_access
from interviewbuddy_cli.privacy_guard import (
    PRIVACY_BLOCKLIST_ERROR_CODE,
    check_privacy_blocklist,
    scrub_outbound_payload,
)
from interviewbuddy_cli.state_db import ensure_ib_layout, load_config, load_device_policy


def install_mcp_config(
    *,
    ib_home: Path | str | None = None,
    client: Literal["claude", "cursor"] = "claude",
    target_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Write zero-secret `.mcp.json` (and `.cursor/mcp.json` when client=='cursor') for local IDE/CLI agents."""
    resolved_home = ensure_ib_layout(ib_home)
    root = Path(target_dir or Path.cwd()).expanduser().resolve()
    chk = check_privacy_blocklist(root)
    if not chk.allowed:
        raise PermissionError(chk.reason)
    root.mkdir(parents=True, exist_ok=True)

    server_spec = {
        "command": sys.executable,
        "args": ["-m", "interviewbuddy_cli.main", "--ib-home", str(resolved_home), "mcp", "serve"],
    }

    target_file = (root / ".cursor" / "mcp.json") if client == "cursor" else (root / ".mcp.json")
    target_file.parent.mkdir(parents=True, exist_ok=True)

    existing: dict[str, Any] = {}
    if target_file.is_file():
        try:
            loaded = json.loads(target_file.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                existing = loaded
        except ValueError:
            existing = {}

    servers = dict(existing.get("mcpServers") or {}) if isinstance(existing.get("mcpServers"), dict) else {}
    servers["interviewbuddy"] = server_spec
    existing["mcpServers"] = servers
    target_file.write_text(json.dumps(existing, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # For Cursor, also mirror root `.mcp.json` if not present so both Cursor & Claude Code discover it cleanly
    written = [str(target_file)]
    if client == "cursor":
        dot_mcp = root / ".mcp.json"
        if not dot_mcp.is_file():
            dot_mcp.write_text(json.dumps({"mcpServers": {"interviewbuddy": server_spec}}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            written.append(str(dot_mcp))

    return {
        "ok": True,
        "client": client,
        "config_path": str(target_file),
        "written_paths": written,
        "server_name": "interviewbuddy",
    }


_MCP_TOOLS: list[dict[str, Any]] = [
    {
        "name": "ib_search_local_code",
        "description": "Fast <=300ms SQLite FTS5 & symbol lookup across locally authorized InterviewBuddy workspaces.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "repo": {"type": "string"},
                "limit": {"type": "integer", "default": 15},
            },
            "required": ["query"],
        },
    },
    {
        "name": "ib_read_local_slice",
        "description": "Read a secret-scrubbed bounded source slice (<=150 lines) from an authorized local repository.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "repo": {"type": "string"},
                "start_line": {"type": "integer", "default": 1},
                "end_line": {"type": "integer", "default": 60},
            },
            "required": ["path"],
        },
    },
    {
        "name": "ib_list_twin_cards",
        "description": "Fetch synced Digital Twin ProjectCard summaries from the paired InterviewBuddy server.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "ib_curriculum_list_tasks",
        "description": "List queued or active A2A curriculum authoring tasks from the paired InterviewBuddy workspace.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "status": {"type": "string", "description": "Optional status filter (QUEUED, CLAIMED, RUNNING, COMPLETED)."},
                "limit": {"type": "integer", "default": 20},
            },
        },
    },
    {
        "name": "ib_curriculum_claim_task",
        "description": "Atomically claim a queued A2A curriculum authoring task and receive its full 4-layer personalization packet and existing lesson snapshot.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "integer"},
                "agent_name": {"type": "string", "default": "local_mcp_agent"},
                "lease_seconds": {"type": "integer", "default": 600},
            },
            "required": ["task_id"],
        },
    },
    {
        "name": "ib_curriculum_verify_and_submit",
        "description": "Validate a curriculum lesson JSON verbatim against the local repository on disk, privacy-sanitize it, and submit it to complete an A2A curriculum task.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "integer"},
                "lesson": {"type": "object", "description": "CurriculumLessonIn JSON object."},
                "repo": {"type": "string", "description": "Optional local repo alias for disk verbatim validation."},
                "stale_memory_proposals": {"type": "array", "items": {"type": "object"}},
                "submitted_by": {"type": "string", "default": "local_mcp_agent"},
            },
            "required": ["task_id", "lesson"],
        },
    },
]


def handle_mcp_rpc_message(msg: dict[str, Any], *, ib_home: Path) -> dict[str, Any] | None:
    method = str(msg.get("method") or "")
    req_id = msg.get("id")
    if method.startswith("notifications/"):
        return None
    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "interviewbuddy-mcp", "version": "0.3.0"},
            },
        }
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": _MCP_TOOLS}}
    if method == "tools/call":
        params = msg.get("params") or {}
        t_name = str(params.get("name") or "")
        args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
        payload = _dispatch_mcp_tool(t_name, args, ib_home=ib_home)
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "content": [{"type": "text", "text": json.dumps(scrub_outbound_payload(payload), ensure_ascii=False)}],
                "isError": not bool(payload.get("ok", True)),
            },
        }
    if req_id is not None:
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Method not found: {method}"}}
    return None


def _dispatch_mcp_tool(tool_name: str, args: dict[str, Any], *, ib_home: Path) -> dict[str, Any]:
    policy = load_device_policy(ib_home)
    if tool_name == "ib_search_local_code":
        dec = evaluate_edge_path_access(policy, repo=args.get("repo"))
        if not dec.allowed or dec.resolved_path is None:
            return {"ok": False, "error_code": dec.error_code or PRIVACY_BLOCKLIST_ERROR_CODE, "message": dec.message}
        res = fast_grep_repo(
            dec.resolved_path,
            str(args.get("query") or ""),
            limit=int(args.get("limit") or 15),
            allowed=lambda p: check_privacy_blocklist(p).allowed,
        )
        if not res.get("ok"):
            return scrub_outbound_payload(
                {
                    "ok": False,
                    "error_code": str(res.get("error_code") or "SEARCH_FAILED"),
                    "message": str(res.get("message") or "Search failed"),
                }
            )
        hits = list(res.get("matches") or ())
        return {"ok": True, "matches": scrub_outbound_payload(hits)}

    if tool_name == "ib_read_local_slice":
        dec = evaluate_edge_path_access(policy, repo=args.get("repo"), path=str(args.get("path") or ""))
        if not dec.allowed or dec.resolved_path is None:
            return {"ok": False, "error_code": dec.error_code or PRIVACY_BLOCKLIST_ERROR_CODE, "message": dec.message}
        if not dec.resolved_path.is_file():
            return {"ok": False, "error_code": "FILE_NOT_FOUND", "message": f"File not found: {args.get('path')}"}
        lines = dec.resolved_path.read_text(encoding="utf-8", errors="replace").splitlines()
        lo = max(1, int(args.get("start_line") or 1))
        hi = min(len(lines), max(lo, int(args.get("end_line") or (lo + 59))), lo + 149)
        return {
            "ok": True,
            "path": str(args.get("path")),
            "start_line": lo,
            "end_line": hi,
            "content": scrub_outbound_payload("\n".join(lines[lo - 1 : hi])),
        }

    if tool_name == "ib_list_twin_cards":
        cfg = load_config(ib_home)
        server_url = str(cfg.get("server_url") or "").rstrip("/")
        kc = KeychainStore(fallback_path=ib_home / ".credentials")
        tok = kc.get_secret("device_token") or ""
        if not server_url or not tok:
            return {"ok": True, "source": "local_unpaired", "items": []}
        try:
            with httpx.Client(base_url=server_url, timeout=10.0) as http:
                r = http.get("/api/v1/project-cards", headers={"Authorization": f"Bearer {tok}"})
                if r.status_code == 200:
                    return {"ok": True, "source": "cloud", **r.json()}
        except Exception:
            pass
        return {"ok": True, "source": "offline_fallback", "items": []}

    if tool_name in {"ib_curriculum_list_tasks", "ib_curriculum_claim_task", "ib_curriculum_verify_and_submit"}:
        from interviewbuddy_cli.curriculum import dispatch_mcp_curriculum_tool

        return dispatch_mcp_curriculum_tool(tool_name, args, ib_home=ib_home)

    return {"ok": False, "error_code": "UNKNOWN_TOOL", "message": f"Unknown MCP tool: {tool_name}"}


def run_mcp_stdio_server(
    *,
    ib_home: Path | str | None = None,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
) -> int:
    resolved_home = ensure_ib_layout(ib_home)
    in_stream = stdin or io.TextIOWrapper(sys.stdin.buffer, encoding="utf-8")
    out_stream = stdout or io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", write_through=True)
    for raw_line in in_stream:
        line = raw_line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if not isinstance(msg, dict):
            continue
        reply = handle_mcp_rpc_message(msg, ib_home=resolved_home)
        if reply is not None:
            out_stream.write(json.dumps(reply, ensure_ascii=False) + "\n")
            out_stream.flush()
    return 0


__all__ = ["handle_mcp_rpc_message", "install_mcp_config", "run_mcp_stdio_server"]
