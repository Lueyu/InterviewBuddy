"""InterviewBuddy v3 host-native CLI (`pair`, `daemon`, `agent`, `policy`, `research`, `plugin`, `byok`, `mcp`, `selfhost`)."""
from __future__ import annotations

import argparse
from importlib import metadata as importlib_metadata
import json
from pathlib import Path
import sys
from typing import Sequence

import httpx

from interviewbuddy_cli.grill import push_project_card
from interviewbuddy_cli.main_commands import (
    _cmd_agent,
    _cmd_byok,
    _cmd_curriculum,
    _cmd_daemon,
    _cmd_mcp,
    _cmd_model,
    _cmd_pair,
    _cmd_plugin,
    _cmd_policy,
    _cmd_research,
    _cmd_selfhost,
    _load_auth,
    console,
)
from interviewbuddy_cli.selfhost import (  # noqa: F401
    run_selfhost_down,
    run_selfhost_status,
    run_selfhost_up,
)
from interviewbuddy_cli.state_db import ensure_ib_layout

CLI_COMMAND_GROUPS: tuple[str, ...] = (
    "pair",
    "daemon",
    "model",
    "agent",
    "policy",
    "research",
    "plugin",
    "byok",
    "mcp",
    "selfhost",
    "curriculum",
)
EIGHT_COMMAND_GROUPS: tuple[str, ...] = CLI_COMMAND_GROUPS


def _cli_version() -> str:
    try:
        return importlib_metadata.version("interviewbuddy-cli")
    except Exception:
        return "0.1.0"


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="interviewbuddy", description="InterviewBuddy v3 Host-Native Edge CLI")
    p.add_argument("--version", action="version", version=f"%(prog)s {_cli_version()}")
    p.add_argument("--ib-home", default=None, help="Override IB_HOME data directory")
    sub = p.add_subparsers(dest="command", required=True)

    # 1. pair
    p_pair = sub.add_parser("pair", help="Pair this host with a 6-digit pairing code")
    p_pair.add_argument("code_pos", nargs="?", default=None)
    p_pair.add_argument("--code", dest="code_opt", default=None)
    p_pair.add_argument("--server", default=None)
    p_pair.add_argument("--name", default=None)
    p_pair.add_argument(
        "--no-autostart",
        action="store_true",
        help="Skip registering user-level silent autostart and one-click wake URI handler",
    )

    # 2. daemon
    p_daemon = sub.add_parser("daemon", help="Manage outbound persistent Edge WebSocket daemon")
    daemon_sub = p_daemon.add_subparsers(dest="daemon_action", required=True)
    p_d_start = daemon_sub.add_parser("start", help="Start outbound Edge WebSocket daemon (auto-restarts stale process)")
    p_d_start.add_argument("--foreground", action="store_true")
    p_d_start.add_argument("--once", action="store_true")
    p_d_start.add_argument("--restart", action="store_true", help="Force restart if daemon is already running")
    daemon_sub.add_parser("stop", help="Stop background Edge WebSocket daemon")
    daemon_sub.add_parser("restart", help="Stop and restart background Edge WebSocket daemon cleanly")
    p_d_up = daemon_sub.add_parser("upgrade", help="Same-origin SHA-256 verified CLI+codekit self-upgrade")
    p_d_up.add_argument("--force", action="store_true", help="Force reinstall even if fingerprints match or cooldown active")
    p_d_up.add_argument("--no-restart", action="store_true", help="Skip automatic daemon restart after upgrade")
    daemon_sub.add_parser("status", help="Inspect Edge WebSocket daemon status")
    daemon_sub.add_parser("install-autostart", help="Register user-level silent OS autostart (no admin required)")
    daemon_sub.add_parser("uninstall-autostart", help="Remove user-level OS autostart registration")
    daemon_sub.add_parser("install-uri-handler", help="Register user-level interviewbuddy:// one-click reconnect handler")
    p_d_uri = daemon_sub.add_parser("uri-dispatch", help="Handle an allowlisted interviewbuddy:// URI invocation")
    p_d_uri.add_argument("uri", help="URI to dispatch (only reconnect and status are permitted)")

    # 2b. model (guided local-only model setup)
    p_model = sub.add_parser("model", help="Guided local-only AI model setup (OS Keychain, never uploaded to cloud)")
    model_sub = p_model.add_subparsers(dest="model_action", required=True)
    p_m_setup = model_sub.add_parser("setup", help="Interactive 3-step guided model setup")
    p_m_setup.add_argument("--provider", default=None)
    p_m_setup.add_argument("--api-key", dest="api_key", default=None)
    p_m_setup.add_argument("--base-url", dest="base_url", default=None)
    p_m_setup.add_argument("--model", default=None)
    p_m_setup.add_argument("--no-test", dest="no_test", action="store_true")
    model_sub.add_parser("list", help="List locally configured models")
    p_m_test = model_sub.add_parser("test", help="Test a locally configured model connection")
    p_m_test.add_argument("--provider", default=None)
    p_m_rm = model_sub.add_parser("remove", help="Remove a locally configured model (or all if omitted)")
    p_m_rm.add_argument("provider", nargs="?", default=None)

    # 3. agent
    p_agent = sub.add_parser("agent", help="Local ReAct self-diagnosis and self-repair Edge Agent (`doctor` or free-form goal)")
    p_agent.add_argument("query", nargs="*", help="Problem description or `doctor` for full runtime health check")
    p_agent.add_argument("--fix", action="store_true", help="Allow repairs during `doctor` inspection")
    p_agent.add_argument("--readonly", action="store_true", help="Force read-only diagnosis (no Tier 1/2 repairs)")
    p_agent.add_argument("--no-shell", action="store_true", help="Disable Tier 2 `run_local_command` escape hatch")
    p_agent.add_argument("--yes", action="store_true", help="Auto-approve local Tier 2 commands in trusted terminal")
    p_agent.add_argument("--max-steps", type=int, default=8, help="Maximum local ReAct reasoning steps (2-12)")

    # 3. policy
    p_pol = sub.add_parser("policy", help="Configure local-only host access policy (`ask | workspace | global`)")
    pol_sub = p_pol.add_subparsers(dest="policy_action", required=True)
    p_pol_mode = pol_sub.add_parser("mode", help="Set local policy mode (`ask | workspace | global`)")
    p_pol_mode.add_argument("mode", choices=["ask", "workspace", "global"])
    p_pol_add = pol_sub.add_parser("add", help="Authorize a local workspace root directory")
    p_pol_add.add_argument("path")
    p_pol_add.add_argument("--alias", default=None)
    p_pol_rm = pol_sub.add_parser("remove", help="Remove an authorized workspace root or alias")
    p_pol_rm.add_argument("target")
    pol_sub.add_parser("status", help="Display current local policy mode and authorized roots")
    for action in ("grant-repository", "revoke-repository"):
        grant = pol_sub.add_parser(action, help="Locally grant/revoke one repository URL and disclosure scope")
        grant.add_argument("url")
        grant.add_argument("--scope", choices=["evidence_card", "source"], default="evidence_card")
        grant.add_argument("--path", default=None, help="Pin source disclosure to this local directory (for local projects without Git origin)")
        grant.add_argument("--yes", action="store_true", help="Confirm local access and disclosure to the paired server")

    # 4. research
    p_res = sub.add_parser("research", help="Docker-free fast/deep repository & heterogeneous document research")
    p_res.add_argument("target", help="Local repository path or trusted Git URL")
    p_res.add_argument("--attach", action="append", default=[], help="Attach .pptx/.pdf/.xlsx/.ipynb/.parquet/.sqlite/.md")
    p_res.add_argument("--deep", action="store_true", help="Run BYOK OpenAI-compatible deep architectural synthesis")
    p_res.add_argument("--push", action="store_true", help="Push redacted ProjectCard v1 thick evidence pack to cloud")
    p_res.add_argument("--yes", dest="confirm_push", action="store_true", default=False)
    p_res.add_argument("--allow-excerpts", action="store_true", default=False)
    p_res.add_argument("--export-card", dest="export_card", nargs="?", const="project-card.v1.json", default=None)

    # 5. plugin
    p_plug = sub.add_parser("plugin", help="Manage Tier-C zero-cloud local plugins")
    plug_sub = p_plug.add_subparsers(dest="plugin_action", required=True)
    p_plug_add = plug_sub.add_parser("add", help="Register a local plugin directory containing plugin.json")
    p_plug_add.add_argument("path")
    p_plug_rm = plug_sub.add_parser("remove", help="Unregister a local plugin by ID")
    p_plug_rm.add_argument("plugin_id")
    plug_sub.add_parser("list", help="List registered Tier-C local plugins")
    p_plug_en = plug_sub.add_parser("enable", help="Enable a local plugin")
    p_plug_en.add_argument("plugin_id")
    p_plug_dis = plug_sub.add_parser("disable", help="Disable a local plugin")
    p_plug_dis.add_argument("plugin_id")

    # 6. byok
    p_byok = sub.add_parser("byok", help="Manage OpenAI-compatible BYOK keys (`set | status | sync | clear`)")
    p_byok.add_argument("byok_action", choices=["set", "status", "sync", "clear"])
    p_byok.add_argument("provider_pos", nargs="?", default=None)
    p_byok.add_argument("--provider", dest="provider_opt", default=None)
    p_byok.add_argument("--base-url", default="")
    p_byok.add_argument("--model", default="")
    p_byok.add_argument("--api-key", dest="api_key", default=None, help=argparse.SUPPRESS)

    # 7. mcp
    p_mcp = sub.add_parser("mcp", help="Install `.mcp.json` for Claude Code / Cursor or serve stdio MCP bridge")
    mcp_sub = p_mcp.add_subparsers(dest="mcp_action", required=True)
    p_mcp_inst = mcp_sub.add_parser("install", help="Write `.mcp.json` for Claude Code or Cursor")
    p_mcp_inst.add_argument("--client", choices=["claude", "cursor"], default="claude")
    p_mcp_inst.add_argument("--target", default=None)
    mcp_sub.add_parser("serve", help="Run stdio MCP server")

    # 8. selfhost
    p_sh = sub.add_parser("selfhost", help="Self-hosted T2 loopback lifecycle (`up | down | status`)")
    sh_sub = p_sh.add_subparsers(dest="selfhost_action", required=True)
    p_sh_up = sh_sub.add_parser("up", help="Start self-hosted stack, pair host daemon, and open onboarding")
    p_sh_up.add_argument("--url", default="http://127.0.0.1:8000")
    p_sh_up.add_argument("--web-url", default=None)
    p_sh_up.add_argument("--code", default=None)
    p_sh_up.add_argument("--name", default=None)
    p_sh_up.add_argument("--env-file", default=None)
    p_sh_up.add_argument("--project-dir", default=None)
    p_sh_up.add_argument("--hardened", action="store_true")
    p_sh_up.add_argument("--no-agent", dest="start_agent", action="store_false", default=True)
    p_sh_up.add_argument("--open-browser", dest="open_browser", action="store_true", default=True)
    p_sh_up.add_argument("--no-browser", dest="open_browser", action="store_false")
    p_sh_up.add_argument("--wait-seconds", type=float, default=60.0)
    p_sh_down = sh_sub.add_parser("down", help="Stop self-hosted Docker Compose stack")
    p_sh_down.add_argument("--env-file", default=None)
    p_sh_down.add_argument("--project-dir", default=None)
    p_sh_down.add_argument("--volumes", action="store_true")
    p_sh_status = sh_sub.add_parser("status", help="Inspect self-hosted readiness and pairing status")
    p_sh_status.add_argument("--url", default="http://127.0.0.1:8000")
    p_sh_status.add_argument("--web-url", default=None)
    p_sh_status.add_argument("--env-file", default=None)
    p_sh_status.add_argument("--project-dir", default=None)

    p_cur = sub.add_parser("curriculum", help="Import, generate, update, or collaborate on interactive curriculum lessons")
    cur_sub = p_cur.add_subparsers(dest="curriculum_action", required=True)
    p_cur_imp = cur_sub.add_parser("import", help="Idempotently import lesson JSON file or folder into workspace")
    p_cur_imp.add_argument("path", help="Path to a curriculum .json file or directory of .json files")
    p_cur_imp.add_argument("--server", default=None, help="Override InterviewBuddy server URL")
    p_cur_imp.add_argument("--workspace", default=None, help="Optional X-Workspace slug")
    p_cur_imp.add_argument("--token", default=None, help="Optional auth/device bearer token")

    p_cur_gen = cur_sub.add_parser("generate", help="Generate a new interactive curriculum lesson")
    p_cur_gen.add_argument("topic", help="Topic or module title to author")
    p_cur_gen.add_argument("--external-key", default=None)
    p_cur_gen.add_argument("--repo", default=None, help="Authorized repo alias or source_repo name")
    p_cur_gen.add_argument("--repo-path", default=None, help="Explicit local repo directory (used with --local)")
    p_cur_gen.add_argument("--runner", default="builtin", help="builtin | codex | claude | deepseek_harness | mcp_pull | task_pack | cloud_concept")
    p_cur_gen.add_argument("--format", dest="content_format", choices=["markdown", "html_explorable"], default=None, help="Output format: markdown | html_explorable")
    p_cur_gen.add_argument("--instructions", default="", help="Extra authoring requirements")
    p_cur_gen.add_argument("--local", action="store_true", help="Run locally on this host without creating a cloud task")
    p_cur_gen.add_argument("--out", default=None, help="Optional output JSON file path (with --local)")
    p_cur_gen.add_argument("--server", default=None)
    p_cur_gen.add_argument("--workspace", default=None)
    p_cur_gen.add_argument("--token", default=None)

    p_cur_upd = cur_sub.add_parser("update", help="Incrementally update an existing curriculum lesson")
    p_cur_upd.add_argument("--note-id", type=int, default=None)
    p_cur_upd.add_argument("--external-key", default=None)
    p_cur_upd.add_argument("--lesson-file", default=None, help="Local lesson JSON file (with --local)")
    p_cur_upd.add_argument("--topic", default="")
    p_cur_upd.add_argument("--repo", default=None)
    p_cur_upd.add_argument("--repo-path", default=None)
    p_cur_upd.add_argument("--runner", default="builtin")
    p_cur_upd.add_argument("--format", dest="content_format", choices=["markdown", "html_explorable"], default=None)
    p_cur_upd.add_argument("--instructions", default="")
    p_cur_upd.add_argument("--local", action="store_true")
    p_cur_upd.add_argument("--out", default=None)
    p_cur_upd.add_argument("--server", default=None)
    p_cur_upd.add_argument("--workspace", default=None)
    p_cur_upd.add_argument("--token", default=None)

    p_cur_run = cur_sub.add_parser("runners", help="List or enable/disable local whitelisted CLI authoring runners")
    p_cur_run.add_argument("--enable", default=None, help="Enable a local CLI runner id (codex|claude|deepseek_harness)")
    p_cur_run.add_argument("--disable", default=None, help="Disable a local CLI runner id")

    p_cur_tasks = cur_sub.add_parser("tasks", help="List A2A curriculum authoring tasks from paired server")
    p_cur_tasks.add_argument("--status", default=None)

    p_cur_claim = cur_sub.add_parser("claim", help="Claim a queued A2A curriculum authoring task")
    p_cur_claim.add_argument("task_id", type=int)
    p_cur_claim.add_argument("--agent", default="cli_user")

    p_cur_sub = cur_sub.add_parser("submit", help="Verify locally and submit a curriculum JSON artifact to a task")
    p_cur_sub.add_argument("task_id", type=int)
    p_cur_sub.add_argument("path", help="Path to generated lesson JSON file")
    p_cur_sub.add_argument("--repo", default=None)
    return p


def _normalize_legacy_argv(raw_argv: Sequence[str]) -> tuple[list[str], str | None]:
    """Rewrite ergonomic short aliases (`up`, `reconnect`) & legacy (`grill`, `push`) while preserving CLI command groups."""
    tokens = list(raw_argv)
    idx = 0
    while idx < len(tokens):
        tok = tokens[idx]
        if tok == "--ib-home":
            idx += 2
            continue
        if tok.startswith("--ib-home="):
            idx += 1
            continue
        if tok.startswith("-"):
            idx += 1
            continue
        if tok in {"up", "reconnect"}:
            return tokens[:idx] + ["daemon", "start"] + tokens[idx + 1 :], None
        if tok == "grill":
            tokens[idx] = "research"
            return tokens, None
        if tok == "push":
            return tokens[:idx] + tokens[idx + 1 :], "legacy_push"
        break
    return tokens, None


def _run_legacy_push(rest_tokens: list[str], ib_home: Path) -> int:
    ap = argparse.ArgumentParser(prog="interviewbuddy push")
    ap.add_argument("--ib-home", default=None)
    ap.add_argument("card_path", nargs="?", default="project-card.v1.json")
    ap.add_argument("--yes", dest="confirm_push", action="store_true")
    p_args = ap.parse_args(rest_tokens)
    card = json.loads(Path(p_args.card_path).expanduser().resolve().read_text(encoding="utf-8"))
    server_url, tok, _kc = _load_auth(ib_home)
    if not tok:
        console.print("[red]Device not paired yet.[/red]")
        return 2
    res = push_project_card(
        card,
        server_url=server_url,
        device_token=tok,
        confirm_fn=lambda _prev: True if p_args.confirm_push else input("Push redacted ProjectCard? [y/N]: ").strip().lower() in ("y", "yes"),
    )
    console.print_json(data=res)
    return 0 if res.get("pushed") else 1


def main(argv: Sequence[str] | None = None, *, http_client: httpx.Client | None = None) -> int:
    raw_list = list(argv) if argv is not None else list(sys.argv[1:])
    norm_argv, mode = _normalize_legacy_argv(raw_list)
    if mode == "legacy_push":
        # Resolve --ib-home if passed before `push`
        ib_override: str | None = None
        for i, tok in enumerate(raw_list):
            if tok == "--ib-home" and i + 1 < len(raw_list):
                ib_override = raw_list[i + 1]
            elif tok.startswith("--ib-home="):
                ib_override = tok.split("=", 1)[1]
        return _run_legacy_push(norm_argv, ensure_ib_layout(ib_override))

    parser = build_parser()
    args = parser.parse_args(norm_argv)
    ib_home = ensure_ib_layout(args.ib_home)
    cmd = args.command
    if cmd == "pair":
        return _cmd_pair(args, ib_home, http_client=http_client)
    if cmd == "daemon":
        return _cmd_daemon(args, ib_home, http_client=http_client)
    if cmd == "model":
        return _cmd_model(args, ib_home, http_client=http_client)
    if cmd == "agent":
        return _cmd_agent(args, ib_home, http_client=http_client)
    if cmd == "policy":
        return _cmd_policy(args, ib_home)
    if cmd == "research":
        return _cmd_research(args, ib_home, http_client=http_client)
    if cmd == "plugin":
        return _cmd_plugin(args, ib_home)
    if cmd == "byok":
        return _cmd_byok(args, ib_home, http_client=http_client)
    if cmd == "mcp":
        return _cmd_mcp(args, ib_home)
    if cmd == "selfhost":
        return _cmd_selfhost(args, ib_home)
    if cmd == "curriculum":
        return _cmd_curriculum(args, ib_home, http_client=http_client)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
