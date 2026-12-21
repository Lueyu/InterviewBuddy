"""Tier-C Zero-Cloud Local Plugin Host (`interviewbuddy plugin add|remove|list|enable|disable`).

Stores local registry in `<IB_HOME>/plugins.json` and executes Python `module:func` or
stdio `mcp_command` tools strictly on the local host. Zero bytes of executable source code,
local filesystem paths, or raw credentials are ever uploaded to the cloud.
"""
from __future__ import annotations

import importlib.util
import inspect
import json
import re
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from interviewbuddy_cli.privacy_guard import (
    PRIVACY_BLOCKLIST_ERROR_CODE,
    PrivacyBlocklistError,
    check_privacy_blocklist,
    scan_arguments_for_blocked_paths,
    scrub_outbound_payload,
)
from interviewbuddy_cli.state_db import ensure_ib_layout

_PLUGIN_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,119}$")


class LocalPluginError(RuntimeError):
    """Structured error raised during local Tier-C plugin loading or execution."""

    def __init__(self, error_code: str, message: str) -> None:
        super().__init__(message)
        self.error_code = error_code


class LocalPluginHost:
    """Manage and execute Tier-C local plugins registered in `<IB_HOME>/plugins.json`."""

    def __init__(self, ib_home: Path | str | None = None, *, home_dir: Path | None = None) -> None:
        self.ib_home = ensure_ib_layout(ib_home)
        self.registry_path = self.ib_home / "plugins.json"
        self.home_dir = home_dir

    def _load_registry(self) -> dict[str, dict[str, Any]]:
        if not self.registry_path.is_file():
            return {}
        try:
            raw = json.loads(self.registry_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        plugins = raw.get("plugins") if isinstance(raw, dict) else None
        return dict(plugins) if isinstance(plugins, dict) else {}

    def _save_registry(self, plugins: Mapping[str, dict[str, Any]]) -> None:
        self.registry_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"version": 1, "plugins": dict(plugins)}
        self.registry_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    @staticmethod
    def _validate_manifest(plugin_dir: Path) -> dict[str, Any]:
        manifest_file = plugin_dir / "plugin.json"
        if not manifest_file.is_file():
            raise LocalPluginError("INVALID_PLUGIN_MANIFEST", f"Missing plugin.json in {plugin_dir}")
        try:
            manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
        except ValueError as exc:
            raise LocalPluginError("INVALID_PLUGIN_MANIFEST", f"Malformed plugin.json: {exc}") from exc
        if not isinstance(manifest, dict):
            raise LocalPluginError("INVALID_PLUGIN_MANIFEST", "plugin.json root must be a JSON object")

        pid = str(manifest.get("id") or manifest.get("plugin_id") or "").strip()
        if not pid or not _PLUGIN_ID_RE.fullmatch(pid):
            raise LocalPluginError("INVALID_PLUGIN_ID", f"Invalid plugin id in plugin.json: {pid!r}")

        entrypoint = str(manifest.get("entrypoint") or "").strip()
        mcp_cmd = manifest.get("mcp_command")
        if not entrypoint and not (isinstance(mcp_cmd, list) and mcp_cmd):
            raise LocalPluginError(
                "INVALID_PLUGIN_MANIFEST",
                "plugin.json must declare either 'entrypoint' ('module:func') or 'mcp_command' (['cmd', ...])",
            )
        if entrypoint and ":" not in entrypoint:
            raise LocalPluginError("INVALID_PLUGIN_MANIFEST", f"entrypoint must be 'module:func', got {entrypoint!r}")

        raw_tools = manifest.get("tools")
        if not isinstance(raw_tools, list) or not raw_tools:
            raise LocalPluginError("INVALID_PLUGIN_MANIFEST", "plugin.json must declare a non-empty 'tools' list")

        tools: list[dict[str, Any]] = []
        seen_names: set[str] = set()
        for t in raw_tools[:64]:
            if not isinstance(t, dict):
                continue
            t_name = str(t.get("name") or "").strip()
            if not t_name or t_name in seen_names:
                continue
            seen_names.add(t_name)
            schema = t.get("input_schema")
            tools.append(
                {
                    "name": t_name,
                    "description": str(t.get("description") or "")[:600],
                    "input_schema": dict(schema) if isinstance(schema, dict) else {"type": "object", "properties": {}},
                }
            )
        if not tools:
            raise LocalPluginError("INVALID_PLUGIN_MANIFEST", "plugin.json tools entries require valid 'name' fields")

        return {
            "plugin_id": pid,
            "name": str(manifest.get("name") or pid)[:160],
            "version": str(manifest.get("version") or "0.1.0")[:40],
            "description": str(manifest.get("description") or "")[:800],
            "dir_path": str(plugin_dir),
            "entrypoint": entrypoint or None,
            "mcp_command": [str(x) for x in mcp_cmd] if isinstance(mcp_cmd, list) and mcp_cmd else None,
            "tools": tools,
        }

    def add_plugin(self, plugin_path: Path | str) -> dict[str, Any]:
        chk = check_privacy_blocklist(plugin_path, home_dir=self.home_dir)
        if not chk.allowed:
            raise PrivacyBlocklistError(chk.reason, rule=chk.matched_rule or "privacy_blocklist")
        resolved = Path(plugin_path).expanduser().resolve()
        if resolved.is_file() and resolved.name == "plugin.json":
            resolved = resolved.parent
        if not resolved.is_dir():
            raise LocalPluginError("PLUGIN_DIR_NOT_FOUND", f"Plugin directory does not exist: {plugin_path}")
        chk_resolved = check_privacy_blocklist(resolved, home_dir=self.home_dir)
        if not chk_resolved.allowed:
            raise PrivacyBlocklistError(chk_resolved.reason, rule=chk_resolved.matched_rule or "privacy_blocklist")

        entry = self._validate_manifest(resolved)
        reg = self._load_registry()
        prev = reg.get(entry["plugin_id"]) or {}
        entry["enabled"] = bool(prev.get("enabled", True))
        reg[entry["plugin_id"]] = entry
        self._save_registry(reg)
        return entry

    def remove_plugin(self, plugin_id: str) -> bool:
        reg = self._load_registry()
        if plugin_id not in reg:
            raise LocalPluginError("LOCAL_PLUGIN_NOT_FOUND", f"Plugin not registered: {plugin_id!r}")
        reg.pop(plugin_id, None)
        self._save_registry(reg)
        return True

    def set_enabled(self, plugin_id: str, enabled: bool) -> dict[str, Any]:
        reg = self._load_registry()
        if plugin_id not in reg:
            raise LocalPluginError("LOCAL_PLUGIN_NOT_FOUND", f"Plugin not registered: {plugin_id!r}")
        reg[plugin_id]["enabled"] = bool(enabled)
        self._save_registry(reg)
        return dict(reg[plugin_id])

    def list_plugins(self) -> list[dict[str, Any]]:
        reg = self._load_registry()
        return [dict(reg[k]) for k in sorted(reg)]

    def export_public_manifests(self) -> list[dict[str, Any]]:
        """Export zero-code, zero-path, zero-secret Tier-C manifests for Edge WSS `hello`."""
        out: list[dict[str, Any]] = []
        for item in self.list_plugins():
            out.append(
                {
                    "plugin_id": item["plugin_id"],
                    "name": scrub_outbound_payload(item.get("name") or item["plugin_id"]),
                    "version": str(item.get("version") or "0.1.0"),
                    "description": scrub_outbound_payload(item.get("description") or ""),
                    "enabled": bool(item.get("enabled", True)),
                    "tools": scrub_outbound_payload(list(item.get("tools") or ())),
                }
            )
        return out

    async def execute_plugin_tool(
        self,
        plugin_id: str,
        tool_name: str,
        arguments: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        raise LocalPluginError("FEATURE_FROZEN", "Tier-C execution is frozen; installed configuration remains available via plugin list.")

    @staticmethod
    async def _invoke_python_entrypoint(
        plugin_dir: Path,
        entrypoint: str,
        tool_name: str,
        arguments: dict[str, Any],
    ) -> Any:
        mod_part, func_name = entrypoint.split(":", 1)
        mod_rel = mod_part.replace(".", "/")
        candidate_py = (plugin_dir / f"{mod_rel}.py").resolve()
        if not candidate_py.is_file():
            candidate_py = (plugin_dir / mod_rel / "__init__.py").resolve()
        if not candidate_py.is_file() or plugin_dir not in candidate_py.parents:
            raise LocalPluginError("PLUGIN_ENTRYPOINT_NOT_FOUND", f"Entrypoint module not found: {mod_part!r}")

        spec = importlib.util.spec_from_file_location(f"_ib_tier_c_{plugin_dir.name}_{mod_part}", candidate_py)
        if spec is None or spec.loader is None:
            raise LocalPluginError("PLUGIN_LOAD_FAILED", f"Could not load module spec for {candidate_py.name}")
        module = importlib.util.module_from_spec(spec)
        added_path = False
        if str(plugin_dir) not in sys.path:
            sys.path.insert(0, str(plugin_dir))
            added_path = True
        try:
            spec.loader.exec_module(module)
            fn = getattr(module, func_name, None)
            if not callable(fn):
                raise LocalPluginError("PLUGIN_ENTRYPOINT_NOT_FOUND", f"Callable {func_name!r} missing in {candidate_py.name}")
            sig = inspect.signature(fn)
            params = list(sig.parameters.values())
            if len(params) >= 2 or any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in params):
                res = fn(tool_name, arguments)
            elif len(params) == 1:
                res = fn(arguments)
            else:
                res = fn()
            if inspect.isawaitable(res):
                res = await res
            return res
        finally:
            if added_path and str(plugin_dir) in sys.path:
                sys.path.remove(str(plugin_dir))

    @staticmethod
    def _invoke_stdio_mcp(
        plugin_dir: Path,
        mcp_command: list[str],
        tool_name: str,
        arguments: dict[str, Any],
    ) -> Any:
        frames = [
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "interviewbuddy-edge", "version": "0.1.0"},
                },
            },
            {"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}},
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": tool_name, "arguments": arguments},
            },
        ]
        stdin_text = "\n".join(json.dumps(f, ensure_ascii=False) for f in frames) + "\n"
        from interviewbuddy_cli.win_proc import subprocess_no_window_kwargs

        proc = subprocess.run(
            mcp_command,
            input=stdin_text,
            capture_output=True,
            text=True,
            cwd=str(plugin_dir),
            timeout=30.0,
            shell=False,
            **subprocess_no_window_kwargs(subprocess),
        )
        for line in reversed(proc.stdout.splitlines()):
            clean = line.strip()
            if not clean.startswith("{"):
                continue
            try:
                msg = json.loads(clean)
            except ValueError:
                continue
            if isinstance(msg, dict) and msg.get("id") == 2:
                if "error" in msg:
                    raise LocalPluginError("MCP_PLUGIN_ERROR", str(msg["error"]))
                return msg.get("result")
        if proc.returncode != 0:
            raise LocalPluginError("MCP_PLUGIN_FAILED", f"MCP plugin exited with code {proc.returncode}")
        return {"stdout": proc.stdout.strip()}


__all__ = ["LocalPluginError", "LocalPluginHost"]
